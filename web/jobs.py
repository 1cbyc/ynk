"""Background job queue for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ynk.config import Settings
from ynk.core.adapter import InstagramAdapter
from ynk.core.archive import Archive
from ynk.core.downloader import DownloadEngine, JobControl
from ynk.core.events import EventBus, EventType, ProgressEvent
from ynk.core.models import DownloadOptions, JobRecord, JobStatus, Target
from ynk.core.ratelimit import RateLimiter

_TERMINAL_STATUSES = {
    JobStatus.COMPLETED,
    JobStatus.PARTIAL,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
}


@dataclass
class LiveJob:
    record: JobRecord
    targets: list[Target]
    options: DownloadOptions
    control: JobControl = field(default_factory=JobControl)
    current_file: str = ""
    current_downloaded_bytes: int = 0
    current_total_bytes: int | None = None
    speed_bps: float = 0.0
    total_bytes: int = 0


class JobManager:
    def __init__(
        self,
        adapter: InstagramAdapter,
        archive: Archive,
        settings: Settings,
        event_bus: EventBus,
        *,
        threads_adapter: Any | None = None,
        youtube_adapter: Any | None = None,
        twitter_adapter: Any | None = None,
    ) -> None:
        self._adapter = adapter
        self._threads_adapter = threads_adapter
        self._youtube_adapter = youtube_adapter
        self._twitter_adapter = twitter_adapter
        self._archive = archive
        self._settings = settings
        self._bus = event_bus
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._jobs: dict[str, LiveJob] = {}
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run_loop, name="ynk-worker", daemon=True)
        self._worker.start()

    def update_settings(self, settings: Settings) -> None:
        with self._lock:
            self._settings = settings

    def enqueue(
        self,
        raw_input: str,
        targets: list[Target],
        options: DownloadOptions,
    ) -> JobRecord:
        job_id = uuid.uuid4().hex[:12]
        record = JobRecord(
            id=job_id,
            input=raw_input,
            options_json=options.model_dump_json(),
            status=JobStatus.PENDING,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._archive.create_job(record)
        live = LiveJob(record=record, targets=targets, options=options)
        with self._lock:
            self._jobs[job_id] = live
        self._queue.put(job_id)
        return record

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._serialize_live(j) for j in reversed(list(self._jobs.values()))]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            live = self._jobs.get(job_id)
            if live is not None:
                return self._serialize_live(live)
        rec = self._archive.get_job(job_id)
        return rec.model_dump(mode="json") if rec is not None else None

    def pause(self, job_id: str) -> bool:
        with self._lock:
            live = self._jobs.get(job_id)
            if live is None or live.record.status not in (JobStatus.PENDING, JobStatus.RUNNING):
                return False
            live.control.request_pause()
            live.record.status = JobStatus.PAUSED
            self._archive.update_job(job_id, status=JobStatus.PAUSED)
        self._bus.emit(ProgressEvent(type=EventType.PAUSED, job_id=job_id))
        return True

    def resume(self, job_id: str) -> bool:
        with self._lock:
            live = self._jobs.get(job_id)
            if live is None or live.record.status not in (JobStatus.PAUSED, JobStatus.BLOCKED):
                return False
            live.control.request_resume()
            live.record.status = JobStatus.RUNNING
            live.record.error = None
            self._archive.update_job(job_id, status=JobStatus.RUNNING, error=None)
        self._bus.emit(ProgressEvent(type=EventType.RESUMED, job_id=job_id))
        return True

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            live = self._jobs.get(job_id)
            if live is None or live.record.status in _TERMINAL_STATUSES:
                return False
            live.control.request_cancel()
            live.record.status = JobStatus.CANCELLED
            live.record.finished_at = datetime.now(timezone.utc).isoformat()
            self._archive.update_job(
                job_id,
                status=JobStatus.CANCELLED,
                finished_at=live.record.finished_at,
            )
        self._bus.emit(ProgressEvent(type=EventType.CANCELLED, job_id=job_id))
        return True

    def clear_finished(self) -> int:
        with self._lock:
            finished_ids = [
                jid for jid, live in self._jobs.items() if live.record.status in _TERMINAL_STATUSES
            ]
            for jid in finished_ids:
                del self._jobs[jid]
            return len(finished_ids)

    def shutdown(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        with self._lock:
            for live in self._jobs.values():
                live.control.request_cancel()
        self._queue.put(None)
        self._worker.join(timeout=2.0)

    def _serialize_live(self, live: LiveJob) -> dict[str, Any]:
        data = live.record.model_dump(mode="json")
        data["current_file"] = live.current_file
        data["current_downloaded_bytes"] = live.current_downloaded_bytes
        data["current_total_bytes"] = live.current_total_bytes
        data["speed_bps"] = live.speed_bps
        data["total_bytes"] = live.total_bytes
        return data

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            job_id = self._queue.get()
            if job_id is None:
                break
            with self._lock:
                live = self._jobs.get(job_id)
                settings = self._settings
                if live is None or live.control.is_cancelled():
                    continue
                if live.record.status != JobStatus.PAUSED:
                    live.record.status = JobStatus.RUNNING
                    self._archive.update_job(job_id, status=JobStatus.RUNNING)

            def _track(event: ProgressEvent, current_live: LiveJob = live) -> None:
                if event.job_id != current_live.record.id:
                    return
                with self._lock:
                    if event.type == EventType.ITEM_DISCOVERED:
                        current_live.record.found += int(event.data.get("count", 0))
                    elif event.type == EventType.ITEM_PROGRESS:
                        current_live.current_file = str(event.data.get("filename", ""))
                        current_live.current_downloaded_bytes = int(
                            event.data.get("downloaded_bytes", 0)
                        )
                        raw_total = event.data.get("total_bytes")
                        current_live.current_total_bytes = (
                            int(raw_total) if raw_total is not None else None
                        )
                        current_live.speed_bps = float(event.data.get("speed_bps", 0.0))
                    elif event.type == EventType.ITEM_DOWNLOADED:
                        current_live.record.downloaded += 1
                        current_live.total_bytes += int(event.data.get("bytes", 0))
                        current_live.current_downloaded_bytes = 0
                        current_live.current_total_bytes = None
                    elif event.type == EventType.ITEM_SKIPPED:
                        current_live.record.skipped += 1
                    elif event.type == EventType.ITEM_FAILED:
                        current_live.record.failed += 1
                    elif event.type == EventType.BLOCKED:
                        current_live.record.status = JobStatus.BLOCKED
                        current_live.record.error = str(event.data.get("message", ""))

            unsub = self._bus.subscribe(_track)
            try:
                limiter = RateLimiter(settings.request_delay_min, settings.request_delay_max)
                engine = DownloadEngine(
                    self._adapter,
                    self._archive,
                    settings,
                    threads_adapter=self._threads_adapter,
                    youtube_adapter=self._youtube_adapter,
                    twitter_adapter=self._twitter_adapter,
                    event_bus=self._bus,
                    rate_limiter=limiter,
                )
                summary = engine.run(
                    live.targets,
                    live.options,
                    job_id=job_id,
                    control=live.control,
                )
            finally:
                unsub()

            if summary.blocked:
                status = JobStatus.BLOCKED
            elif summary.cancelled:
                status = JobStatus.CANCELLED
            elif summary.failed > 0 and summary.downloaded > 0:
                status = JobStatus.PARTIAL
            elif summary.failed > 0 or summary.error:
                status = JobStatus.FAILED
            else:
                status = JobStatus.COMPLETED

            finished_at = datetime.now(timezone.utc).isoformat()
            with self._lock:
                live.record.status = status
                live.record.finished_at = finished_at
                live.record.found = summary.found
                live.record.downloaded = summary.downloaded
                live.record.skipped = summary.skipped
                live.record.failed = summary.failed
                live.record.error = summary.error
                live.total_bytes = summary.total_bytes
                live.current_file = ""
                live.current_downloaded_bytes = 0
                live.current_total_bytes = None
                live.speed_bps = 0.0

            self._archive.update_job(
                job_id,
                status=status,
                finished_at=finished_at,
                found=summary.found,
                downloaded=summary.downloaded,
                skipped=summary.skipped,
                failed=summary.failed,
                error=summary.error,
            )
