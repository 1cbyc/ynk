"""Hosted multi-tenant stateless public API for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import queue
import secrets
import shutil
import threading
import time
import zipfile
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from ynk.config import Settings
from ynk.core.adapter import InstagramAdapter
from ynk.core.archive import Archive
from ynk.core.downloader import DownloadEngine, JobControl
from ynk.core.events import EventBus, EventType, ProgressEvent
from ynk.core.models import DownloadOptions, JobStatus, Target
from ynk.core.ratelimit import RateLimiter
from ynk.core.resolver import ResolveError, resolve_many

logger = logging.getLogger("ynk.hosted")

MAX_TARGETS_PER_REQUEST = 1
MAX_VIDEOS_PER_JOB = 1
DEFAULT_PUBLIC_LIMIT = 1
JOB_TTL_SECONDS = 20 * 60
MAX_QUEUE_DEPTH = 15
MAX_TOTAL_BYTES = 500 * 1024 * 1024


class PublicDownloadRequest(BaseModel):
    inputs: str
    options: DownloadOptions = Field(default_factory=DownloadOptions)


class IpRateLimiter:
    def __init__(self, max_requests: int = 20, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, client_ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[client_ip]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False
            bucket.append(now)
            return True


@dataclass
class EphemeralJob:
    id: str
    token: str
    raw_input: str
    targets: list[Target]
    options: DownloadOptions
    work_dir: Path
    status: JobStatus = JobStatus.PENDING
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + JOB_TTL_SECONDS)
    finished_at: float | None = None
    found: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    total_bytes: int = 0
    current_file: str | None = None
    current_bytes: int = 0
    current_total_bytes: int | None = None
    speed_bps: float = 0.0
    error: str | None = None
    blocked_message: str | None = None
    control: JobControl = field(default_factory=JobControl)


def _format_hosted_error(raw_error: str | None) -> str | None:
    if not raw_error:
        return None
    lower = raw_error.lower()
    if "youtube" in lower:
        service = "YouTube"
    elif "threads" in lower:
        service = "Threads"
    elif "twitter" in lower or "x.com/" in lower or " x.com" in lower:
        service = "Twitter/X"
    else:
        service = "Instagram"
    if (
        "rate-limit" in lower
        or "rate limit" in lower
        or "http 429" in lower
        or "http error 429" in lower
        or "please wait" in lower
    ):
        return (
            f"{service} is currently rate-limiting the hosted server IP. "
            "Wait a few minutes or run `pip install ynk && ynk serve --open` locally."
        )
    if (
        "ynk login" in lower
        or "requires login" in lower
        or "login required" in lower
        or "http 401" in lower
        or "http error 401" in lower
    ):
        return (
            f"{service} blocked anonymous access from the hosted server IP (login required). "
            "Run `pip install ynk && ynk serve --open` locally to use your own IP and session."
        )
    return raw_error


def sanitize_public_options(options: DownloadOptions) -> DownloadOptions:
    requested_limit = options.limit if options.limit is not None else DEFAULT_PUBLIC_LIMIT
    clamped_limit = max(1, min(requested_limit, MAX_VIDEOS_PER_JOB))
    return DownloadOptions(
        posts=options.posts,
        reels=options.reels,
        stories=False,
        highlights=False,
        tagged=options.tagged,
        since=options.since,
        until=options.until,
        limit=clamped_limit,
        min_duration=options.min_duration,
        max_duration=options.max_duration,
        oldest_first=options.oldest_first,
        quality=options.quality,
        output_dir=None,
        template=None,
        metadata=False,
        thumbnails=False,
        dry_run=False,
    )


def _client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    if request.client is not None and request.client.host:
        return request.client.host
    return "unknown"


class HostedJobStore:
    def __init__(
        self,
        adapter: InstagramAdapter,
        settings: Settings,
        temp_root: Path,
        *,
        threads_adapter: Any | None = None,
        youtube_adapter: Any | None = None,
        twitter_adapter: Any | None = None,
        ttl_seconds: int = JOB_TTL_SECONDS,
    ) -> None:
        self._adapter = adapter
        self._threads_adapter = threads_adapter
        self._youtube_adapter = youtube_adapter
        self._twitter_adapter = twitter_adapter
        self._settings = settings
        self._temp_root = temp_root
        self._temp_root.mkdir(parents=True, exist_ok=True)
        self._ttl_seconds = ttl_seconds
        self._bus = EventBus()
        self._lock = threading.RLock()
        self._jobs: dict[str, EphemeralJob] = {}
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._bus.subscribe(self._on_event)
        self._worker = threading.Thread(
            target=self._worker_loop, name="ynk-hosted-worker", daemon=True
        )
        self._reaper = threading.Thread(
            target=self._reaper_loop, name="ynk-hosted-reaper", daemon=True
        )
        self._worker.start()
        self._reaper.start()

    @property
    def event_bus(self) -> EventBus:
        return self._bus

    def enqueue(
        self,
        raw_input: str,
        targets: list[Target],
        options: DownloadOptions,
    ) -> EphemeralJob:
        self.cleanup_expired()
        with self._lock:
            active = sum(
                1 for j in self._jobs.values() if j.status in {JobStatus.PENDING, JobStatus.RUNNING}
            )
            if active >= MAX_QUEUE_DEPTH:
                raise HTTPException(
                    status_code=503,
                    detail="Server queue is busy. Please try again in a minute or run ynk locally.",
                )

        if self._current_disk_usage() >= MAX_TOTAL_BYTES:
            self._evict_oldest_finished()

        job_id = secrets.token_hex(8)
        token = secrets.token_urlsafe(24)
        work_dir = self._temp_root / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        clean_opts = sanitize_public_options(options)
        now = time.time()
        job = EphemeralJob(
            id=job_id,
            token=token,
            raw_input=raw_input,
            targets=targets,
            options=clean_opts,
            work_dir=work_dir,
            created_at=now,
            expires_at=now + self._ttl_seconds,
        )
        with self._lock:
            self._jobs[job_id] = job
        self._queue.put(job_id)
        return job

    def get_authorized(self, job_id: str, token: str) -> EphemeralJob:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or not secrets.compare_digest(job.token, token):
            raise HTTPException(status_code=404, detail="Job not found or expired.")
        return job

    def cancel(self, job_id: str, token: str) -> bool:
        job = self.get_authorized(job_id, token)
        job.control.request_cancel()
        if job.status == JobStatus.PENDING:
            job.status = JobStatus.CANCELLED
            job.finished_at = time.time()
        return True

    def list_files(self, job: EphemeralJob) -> list[dict[str, Any]]:
        downloads_dir = job.work_dir / "downloads"
        if not downloads_dir.exists():
            return []
        files: list[dict[str, Any]] = []
        for path in sorted(downloads_dir.rglob("*")):
            if path.is_file() and path.suffix.lower() in {".mp4", ".mp3"}:
                files.append(
                    {
                        "name": path.name,
                        "size_bytes": path.stat().st_size,
                        "format": path.suffix.lower().lstrip("."),
                    }
                )
        return files

    def resolve_file(self, job: EphemeralJob, filename: str) -> Path:
        if (
            "/" in filename
            or "\\" in filename
            or ".." in filename
            or not filename.lower().endswith((".mp4", ".mp3"))
        ):
            raise HTTPException(status_code=400, detail="Invalid filename.")
        downloads_dir = (job.work_dir / "downloads").resolve()
        for candidate in downloads_dir.rglob("*"):
            if candidate.suffix.lower() in {".mp4", ".mp3"} and candidate.name == filename:
                resolved = candidate.resolve()
                try:
                    resolved.relative_to(downloads_dir)
                except ValueError as exc:
                    raise HTTPException(status_code=403, detail="Invalid file path.") from exc
                if resolved.is_file():
                    return resolved
        raise HTTPException(status_code=404, detail="File not found.")

    def build_bundle_zip(self, job: EphemeralJob) -> Path:
        downloads_dir = job.work_dir / "downloads"
        media_files = sorted(
            p
            for p in downloads_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in {".mp4", ".mp3"}
        )
        if not media_files:
            raise HTTPException(status_code=404, detail="No downloaded files available.")
        zip_path = job.work_dir / f"ynk-{job.id}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            seen_names: set[str] = set()
            for media_file in media_files:
                arcname = media_file.name
                if arcname in seen_names:
                    arcname = f"{media_file.parent.name}_{media_file.name}"
                seen_names.add(arcname)
                zf.write(media_file, arcname=arcname)
        return zip_path

    def serialize(self, job: EphemeralJob) -> dict[str, Any]:
        files = self.list_files(job)
        return {
            "id": job.id,
            "input": job.raw_input,
            "quality": job.options.quality.value,
            "status": job.status.value,
            "found": job.found,
            "downloaded": job.downloaded,
            "skipped": job.skipped,
            "failed": job.failed,
            "total_bytes": job.total_bytes,
            "current_file": job.current_file,
            "current_bytes": job.current_bytes,
            "current_total_bytes": job.current_total_bytes,
            "speed_bps": job.speed_bps,
            "error": _format_hosted_error(job.error),
            "blocked_message": _format_hosted_error(job.blocked_message),
            "expires_in_seconds": max(0, int(job.expires_at - time.time())),
            "files": files,
        }

    def cleanup_expired(self) -> None:
        now = time.time()
        to_remove: list[EphemeralJob] = []
        with self._lock:
            for jid, job in list(self._jobs.items()):
                is_terminal = job.status not in {JobStatus.PENDING, JobStatus.RUNNING}
                if is_terminal and job.expires_at <= now:
                    to_remove.append(self._jobs.pop(jid))
        for job in to_remove:
            shutil.rmtree(job.work_dir, ignore_errors=True)

    def shutdown(self) -> None:
        self._stop.set()
        self._queue.put(None)
        if self._worker.is_alive():
            self._worker.join(timeout=2.0)

    def _current_disk_usage(self) -> int:
        total = 0
        if not self._temp_root.exists():
            return 0
        for p in self._temp_root.rglob("*"):
            if p.is_file():
                with contextlib.suppress(OSError):
                    total += p.stat().st_size
        return total

    def _evict_oldest_finished(self) -> None:
        with self._lock:
            finished = sorted(
                (
                    j
                    for j in self._jobs.values()
                    if j.status not in {JobStatus.PENDING, JobStatus.RUNNING}
                ),
                key=lambda j: j.created_at,
            )
            for job in finished[: max(1, len(finished) // 2)]:
                self._jobs.pop(job.id, None)
                shutil.rmtree(job.work_dir, ignore_errors=True)

    def _on_event(self, event: ProgressEvent) -> None:
        if not event.job_id:
            return
        with self._lock:
            job = self._jobs.get(event.job_id)
            if job is None:
                return
            if event.type == EventType.ITEM_DISCOVERED:
                job.found += int(event.data.get("count", 0))
            elif event.type == EventType.ITEM_PROGRESS:
                if event.data.get("filename"):
                    job.current_file = str(event.data["filename"])
                job.current_bytes = int(event.data.get("bytes_downloaded", 0))
                tb = event.data.get("total_bytes")
                job.current_total_bytes = int(tb) if tb is not None else None
                job.speed_bps = float(event.data.get("speed_bps", 0.0))
            elif event.type == EventType.ITEM_DOWNLOADED:
                job.downloaded += 1
                job.total_bytes += int(event.data.get("bytes", 0))
                job.current_file = None
            elif event.type == EventType.ITEM_SKIPPED:
                job.skipped += 1
            elif event.type == EventType.ITEM_FAILED:
                job.failed += 1
                job.current_file = None
            elif event.type == EventType.BLOCKED:
                job.status = JobStatus.BLOCKED
                job.blocked_message = str(event.data.get("message", "Rate limited by Instagram."))

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_id is None:
                break
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None or job.status == JobStatus.CANCELLED:
                    continue
                job.status = JobStatus.RUNNING

            downloads_dir = job.work_dir / "downloads"
            downloads_dir.mkdir(parents=True, exist_ok=True)
            ephemeral_archive = Archive(job.work_dir / "job.db")
            ephemeral_settings = self._settings.model_copy(
                update={
                    "output_dir": downloads_dir,
                    "write_metadata": False,
                    "download_thumbnails": False,
                }
            )
            limiter = RateLimiter(
                ephemeral_settings.request_delay_min,
                ephemeral_settings.request_delay_max,
            )
            engine = DownloadEngine(
                self._adapter,
                ephemeral_archive,
                ephemeral_settings,
                threads_adapter=self._threads_adapter,
                youtube_adapter=self._youtube_adapter,
                twitter_adapter=self._twitter_adapter,
                event_bus=self._bus,
                rate_limiter=limiter,
            )
            try:
                summary = engine.run(
                    job.targets,
                    job.options,
                    job_id=job.id,
                    control=job.control,
                )
                with self._lock:
                    job.status = summary.status
                    job.found = summary.found
                    job.downloaded = summary.downloaded
                    job.skipped = summary.skipped
                    job.failed = summary.failed
                    job.total_bytes = summary.total_bytes
                    job.error = summary.error
                    job.current_file = None
                    job.finished_at = time.time()
                    job.expires_at = job.finished_at + self._ttl_seconds
            except Exception as exc:
                logger.exception("Hosted job %s crashed", job.id)
                with self._lock:
                    job.status = JobStatus.FAILED
                    job.error = str(exc)
                    job.finished_at = time.time()
            finally:
                ephemeral_archive.close()
                self._bus.emit(
                    ProgressEvent(
                        type=EventType.JOB_FINISHED,
                        job_id=job.id,
                        data={
                            "status": job.status.value,
                            "downloaded": job.downloaded,
                            "failed": job.failed,
                        },
                    )
                )

    def _reaper_loop(self) -> None:
        while not self._stop.wait(timeout=60.0):
            with contextlib.suppress(Exception):
                self.cleanup_expired()


def register_hosted_routes(
    app: FastAPI,
    *,
    store: HostedJobStore,
    adapter: InstagramAdapter,
    settings: Settings,
    threads_adapter: Any | None = None,
    youtube_adapter: Any | None = None,
    twitter_adapter: Any | None = None,
    preview_limiter: IpRateLimiter | None = None,
    download_limiter: IpRateLimiter | None = None,
) -> None:
    p_limiter = preview_limiter or IpRateLimiter(max_requests=20, window_seconds=60.0)
    d_limiter = download_limiter or IpRateLimiter(max_requests=6, window_seconds=600.0)

    def _extract_token(request: Request, token_query: str | None) -> str:
        tok = token_query or request.headers.get("x-job-token") or ""
        if not tok:
            raise HTTPException(status_code=401, detail="Missing job token.")
        return tok

    @app.post("/api/public/preview")
    async def api_public_preview(request: Request, body: PublicDownloadRequest) -> dict[str, Any]:
        ip = _client_ip(request)
        if not p_limiter.check(ip):
            raise HTTPException(
                status_code=429,
                detail="Too many preview requests. Wait a minute or run ynk locally.",
            )
        try:
            targets = resolve_many(body.inputs)
        except ResolveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(targets) > MAX_TARGETS_PER_REQUEST:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Hosted mode supports 1 target and 1 video per request. "
                    "Install ynk locally (`pip install ynk && ynk serve --open`) "
                    "for unlimited batch downloads with your own browser session."
                ),
            )
        clean_opts = sanitize_public_options(body.options)
        temp_db = Archive(store._temp_root / "_preview.db")
        try:
            engine = DownloadEngine(
                adapter,
                temp_db,
                settings,
                threads_adapter=threads_adapter,
                youtube_adapter=youtube_adapter,
                twitter_adapter=twitter_adapter,
                event_bus=store.event_bus,
                rate_limiter=RateLimiter(settings.request_delay_min, settings.request_delay_max),
            )
            previews = await asyncio.to_thread(engine.preview, targets, clean_opts)
        finally:
            temp_db.close()
        return {
            "targets": [
                {
                    "target": p.target.model_dump(mode="json"),
                    "profile": p.profile.model_dump(mode="json") if p.profile else None,
                    "counts_by_source": p.counts_by_source,
                    "total_videos": p.total_videos,
                    "error": _format_hosted_error(p.error),
                    "items": [
                        {
                            "platform": item.platform,
                            "shortcode": item.shortcode,
                            "slide": item.slide,
                            "username": item.username,
                            "source": item.source.value,
                            "taken_at": item.taken_at.isoformat(),
                            "duration": item.duration,
                            "width": item.width,
                            "height": item.height,
                            "caption": item.caption[:140],
                            "post_url": item.post_url,
                        }
                        for item in p.items
                    ],
                }
                for p in previews
            ],
            "limits": {
                "max_targets": MAX_TARGETS_PER_REQUEST,
                "max_videos": MAX_VIDEOS_PER_JOB,
            },
        }

    @app.post("/api/public/jobs")
    async def api_public_create_job(
        request: Request, body: PublicDownloadRequest
    ) -> dict[str, Any]:
        ip = _client_ip(request)
        if not d_limiter.check(ip):
            raise HTTPException(
                status_code=429,
                detail=(
                    "Rate limit reached for hosted downloads (6 jobs / 10 min). "
                    "Run `pip install ynk && ynk serve --open` locally for unlimited downloads."
                ),
            )
        try:
            targets = resolve_many(body.inputs)
        except ResolveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(targets) > MAX_TARGETS_PER_REQUEST:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Hosted mode supports 1 target and 1 video per job. "
                    "Run `pip install ynk && ynk serve --open` locally for unlimited downloads."
                ),
            )
        job = store.enqueue(body.inputs, targets, body.options)
        return {
            "job_id": job.id,
            "token": job.token,
            "expires_in_seconds": store._ttl_seconds,
            "max_videos": MAX_VIDEOS_PER_JOB,
        }

    @app.get("/api/public/jobs/{job_id}")
    async def api_public_get_job(
        job_id: str,
        request: Request,
        token: str | None = Query(default=None),
    ) -> dict[str, Any]:
        tok = _extract_token(request, token)
        job = store.get_authorized(job_id, tok)
        return store.serialize(job)

    @app.post("/api/public/jobs/{job_id}/cancel")
    async def api_public_cancel_job(
        job_id: str,
        request: Request,
        token: str | None = Query(default=None),
    ) -> dict[str, bool]:
        tok = _extract_token(request, token)
        store.cancel(job_id, tok)
        return {"ok": True}

    @app.get("/api/public/jobs/{job_id}/events")
    async def api_public_job_events(
        job_id: str,
        request: Request,
        token: str | None = Query(default=None),
    ) -> StreamingResponse:
        tok = _extract_token(request, token)
        job = store.get_authorized(job_id, tok)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[ProgressEvent] = asyncio.Queue()

        def _push(event: ProgressEvent) -> None:
            if event.job_id == job.id:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(q.put_nowait, event)

        unsub = store.event_bus.subscribe(_push)

        async def _stream() -> AsyncIterator[str]:
            try:
                initial = json.dumps(store.serialize(job))
                yield f"event: snapshot\ndata: {initial}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=15.0)
                        payload = json.dumps(event.model_dump(mode="json"))
                        yield f"event: {event.type.value}\ndata: {payload}\n\n"
                        if event.type == EventType.JOB_FINISHED:
                            final = json.dumps(store.serialize(job))
                            yield f"event: snapshot\ndata: {final}\n\n"
                            break
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                unsub()

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/public/jobs/{job_id}/files/{filename}")
    async def api_public_download_file(
        job_id: str,
        filename: str,
        request: Request,
        token: str | None = Query(default=None),
    ) -> FileResponse:
        tok = _extract_token(request, token)
        job = store.get_authorized(job_id, tok)
        file_path = store.resolve_file(job, filename)
        media_type = "audio/mpeg" if file_path.suffix.lower() == ".mp3" else "video/mp4"
        return FileResponse(
            path=file_path,
            media_type=media_type,
            filename=file_path.name,
        )

    @app.get("/api/public/jobs/{job_id}/bundle.zip")
    async def api_public_download_bundle(
        job_id: str,
        request: Request,
        token: str | None = Query(default=None),
    ) -> FileResponse:
        tok = _extract_token(request, token)
        job = store.get_authorized(job_id, tok)
        zip_path = await asyncio.to_thread(store.build_bundle_zip, job)
        return FileResponse(
            path=zip_path,
            media_type="application/zip",
            filename=f"ynk-{job.id}.zip",
        )
