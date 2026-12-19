"""FastAPI local web server for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ynk import __version__
from ynk.config import (
    Settings,
    get_db_path,
    get_session_file,
    get_threads_session_file,
    get_twitter_session_file,
    get_youtube_session_file,
    load_settings,
    save_settings,
    setup_logging,
)
from ynk.core.adapter import (
    AdapterError,
    InstagramAdapter,
    InstaloaderAdapter,
    TwoFactorRequiredError,
)
from ynk.core.archive import Archive
from ynk.core.browser_session import (
    BrowserSessionError,
    detect_browsers,
    extract_instagram_cookies,
    extract_threads_cookies,
    extract_twitter_cookies,
    extract_youtube_cookies,
)
from ynk.core.downloader import DownloadEngine
from ynk.core.events import EventBus, ProgressEvent
from ynk.core.models import DownloadOptions, Platform, VideoQuality
from ynk.core.ratelimit import RateLimiter
from ynk.core.resolver import ResolveError, resolve_many
from ynk.core.threads_adapter import ThreadsAdapter
from ynk.core.transcoder import ffmpeg_available
from ynk.core.twitter_adapter import TwitterAdapter
from ynk.core.youtube_adapter import YouTubeAdapter
from ynk.web.hosted import HostedJobStore, IpRateLimiter, register_hosted_routes
from ynk.web.jobs import JobManager

STATIC_DIR = Path(__file__).parent / "static"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_ALLOWED_ORIGINS = ["https://ynk.nsisong.com"]
DEFAULT_DOCS_USERNAME = "admin"
DOCS_PATHS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
_EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")
_MOZ_EXTENSION_ID_RE = re.compile(r"^[a-zA-Z0-9-]+$")
_EXTENSION_ORIGIN_REGEX = r"^(chrome-extension://[a-p]{32}|moz-extension://[a-zA-Z0-9-]+)$"
_EXTENSION_SCHEMES = {"chrome-extension", "moz-extension"}


def _is_extension_origin(origin: str) -> bool:
    parsed = urlparse(origin)
    if parsed.scheme not in _EXTENSION_SCHEMES:
        return False
    host = parsed.hostname or ""
    if parsed.scheme == "chrome-extension":
        return bool(_EXTENSION_ID_RE.match(host))
    return bool(_MOZ_EXTENSION_ID_RE.match(host))


class PreviewRequest(BaseModel):
    inputs: str
    options: DownloadOptions = Field(default_factory=DownloadOptions)


class CreateJobRequest(BaseModel):
    inputs: str
    options: DownloadOptions = Field(default_factory=DownloadOptions)


class LoginRequest(BaseModel):
    username: str
    password: str


class BrowserLoginRequest(BaseModel):
    browser: str = "auto"
    username: str | None = None
    platform: Platform = "instagram"


class TwoFactorRequest(BaseModel):
    code: str


class OpenFolderRequest(BaseModel):
    path: str | None = None


class SettingsUpdateRequest(BaseModel):
    output_dir: str | None = None
    filename_template: str | None = None
    request_delay_min: float | None = None
    request_delay_max: float | None = None
    write_metadata: bool | None = None
    download_thumbnails: bool | None = None


def _parse_allowed_origins(override: list[str] | None) -> list[str]:
    if override is not None:
        return override
    raw = os.environ.get("YNK_ALLOWED_ORIGINS", "")
    parsed = [item.strip().rstrip("/") for item in raw.split(",") if item.strip()]
    return parsed or list(DEFAULT_ALLOWED_ORIGINS)


def _check_docs_basic_auth(
    auth_header: str | None,
    expected_user: str,
    expected_password: str,
) -> bool:
    if not auth_header:
        return False
    scheme, _, encoded = auth_header.partition(" ")
    if scheme.lower() != "basic" or not encoded.strip():
        return False
    try:
        decoded = base64.b64decode(encoded.strip()).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    provided_user, sep, provided_password = decoded.partition(":")
    if not sep:
        return False
    user_ok = secrets.compare_digest(provided_user, expected_user)
    pass_ok = secrets.compare_digest(provided_password, expected_password)
    return user_ok and pass_ok


def create_app(
    *,
    adapter: InstagramAdapter | None = None,
    threads_adapter: Any | None = None,
    youtube_adapter: Any | None = None,
    twitter_adapter: Any | None = None,
    archive: Archive | None = None,
    settings: Settings | None = None,
    csrf_token: str | None = None,
    hosted_mode: bool | None = None,
    allowed_origins: list[str] | None = None,
    hosted_tmp_dir: Path | None = None,
    hosted_preview_limiter: IpRateLimiter | None = None,
    hosted_download_limiter: IpRateLimiter | None = None,
    docs_password: str | None = None,
    docs_username: str | None = None,
) -> FastAPI:
    setup_logging()
    is_hosted = (
        hosted_mode
        if hosted_mode is not None
        else os.environ.get("YNK_HOSTED_MODE", "").lower() in {"1", "true", "yes"}
    )
    resolved_docs_password = (
        docs_password
        if docs_password is not None
        else (os.environ.get("YNK_DOCS_PASSWORD", "").strip() or None)
    )
    env_docs_user = os.environ.get("YNK_DOCS_USERNAME", DEFAULT_DOCS_USERNAME).strip()
    resolved_docs_username = (
        docs_username if docs_username is not None else (env_docs_user or DEFAULT_DOCS_USERNAME)
    )
    enable_docs = (not is_hosted) or (resolved_docs_password is not None)
    origins = _parse_allowed_origins(allowed_origins)
    token = csrf_token or secrets.token_urlsafe(32)
    current_settings = settings or load_settings()
    owns_archive = archive is None
    db = archive or Archive(get_db_path())

    if adapter is None:
        real_adapter = InstaloaderAdapter()
        if current_settings.active_session_user:
            sf = get_session_file(current_settings.active_session_user)
            if sf.exists():
                with contextlib.suppress(AdapterError):
                    real_adapter.load_session(current_settings.active_session_user, sf)
        active_adapter: InstagramAdapter = real_adapter
    else:
        active_adapter = adapter

    if threads_adapter is None:
        real_threads = ThreadsAdapter()
        if current_settings.active_threads_session_user:
            tsf = get_threads_session_file(current_settings.active_threads_session_user)
            if tsf.exists():
                with contextlib.suppress(AdapterError):
                    real_threads.load_session(current_settings.active_threads_session_user, tsf)
        active_threads_adapter: Any = real_threads
    else:
        active_threads_adapter = threads_adapter

    if youtube_adapter is None:
        real_youtube = YouTubeAdapter()
        if current_settings.active_youtube_session_user:
            ysf = get_youtube_session_file(current_settings.active_youtube_session_user)
            if ysf.exists():
                with contextlib.suppress(AdapterError):
                    real_youtube.load_session(current_settings.active_youtube_session_user, ysf)
        active_youtube_adapter: Any = real_youtube
    else:
        active_youtube_adapter = youtube_adapter

    if twitter_adapter is None:
        real_twitter = TwitterAdapter()
        if current_settings.active_twitter_session_user:
            twsf = get_twitter_session_file(current_settings.active_twitter_session_user)
            if twsf.exists():
                with contextlib.suppress(AdapterError):
                    real_twitter.load_session(current_settings.active_twitter_session_user, twsf)
        active_twitter_adapter: Any = real_twitter
    else:
        active_twitter_adapter = twitter_adapter

    bus = EventBus()
    job_manager = JobManager(
        active_adapter,
        db,
        current_settings,
        bus,
        threads_adapter=active_threads_adapter,
        youtube_adapter=active_youtube_adapter,
        twitter_adapter=active_twitter_adapter,
    )
    hosted_store: HostedJobStore | None = None
    if is_hosted:
        tmp_root = hosted_tmp_dir or Path(
            os.environ.get("YNK_HOSTED_TMP_DIR", str(Path(tempfile.gettempdir()) / "ynk-hosted"))
        )
        hosted_store = HostedJobStore(
            active_adapter,
            current_settings,
            tmp_root,
            threads_adapter=active_threads_adapter,
            youtube_adapter=active_youtube_adapter,
            twitter_adapter=active_twitter_adapter,
        )

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if hosted_store is not None:
                hosted_store.shutdown()
            job_manager.shutdown()
            if owns_archive:
                db.close()

    app = FastAPI(
        title="ynk",
        version=__version__,
        lifespan=_lifespan,
        docs_url="/docs" if enable_docs else None,
        redoc_url="/redoc" if enable_docs else None,
        openapi_url="/openapi.json" if enable_docs else None,
    )

    if is_hosted:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_origin_regex=_EXTENSION_ORIGIN_REGEX,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Content-Type", "X-Job-Token"],
        )
    else:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[],
            allow_origin_regex=_EXTENSION_ORIGIN_REGEX,
            allow_credentials=False,
            allow_methods=["GET", "POST", "PUT", "OPTIONS"],
            allow_headers=["Content-Type", "X-YNK-Token"],
        )

    app.state.token = token
    app.state.settings = current_settings
    app.state.archive = db
    app.state.adapter = active_adapter
    app.state.threads_adapter = active_threads_adapter
    app.state.youtube_adapter = active_youtube_adapter
    app.state.twitter_adapter = active_twitter_adapter
    app.state.event_bus = bus
    app.state.job_manager = job_manager
    app.state.hosted_mode = is_hosted
    app.state.hosted_store = hosted_store
    app.state.pending_2fa_user = None

    @app.middleware("http")
    async def _csrf_and_origin_guard(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if (
            resolved_docs_password is not None
            and path in DOCS_PATHS
            and not _check_docs_basic_auth(
                request.headers.get("authorization"),
                resolved_docs_username,
                resolved_docs_password,
            )
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "Authentication required."},
                headers={
                    "WWW-Authenticate": 'Basic realm="ynk API Docs"',
                    "Cache-Control": "no-store",
                },
            )
        if is_hosted:
            if request.method == "OPTIONS":
                response_opt: Response = await call_next(request)
                return response_opt
            if path.startswith("/api/") and not (
                path == "/api/health" or path.startswith("/api/public/")
            ):
                return JSONResponse(
                    status_code=403,
                    content={
                        "detail": (
                            "Disabled in hosted mode. Run `pip install ynk && ynk serve --open` "
                            "locally for private sessions, settings, and local archives."
                        )
                    },
                )
            if path.startswith("/api/public/") and request.method in {
                "POST",
                "PUT",
                "PATCH",
                "DELETE",
            }:
                hosted_origin = (request.headers.get("origin") or "").rstrip("/")
                if (
                    hosted_origin
                    and hosted_origin not in origins
                    and not _is_extension_origin(hosted_origin)
                ):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-origin request blocked."},
                    )
            response_hosted: Response = await call_next(request)
            return response_hosted

        if path.startswith("/api/") and request.method in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        }:
            origin = request.headers.get("origin")
            if origin:
                parsed = urlparse(origin)
                request_host = request.url.hostname
                if (
                    parsed.hostname not in LOCAL_HOSTS
                    and parsed.hostname != request_host
                    and not _is_extension_origin(origin)
                ):
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-origin request blocked."},
                    )
            req_token = request.headers.get("x-ynk-token")
            if not req_token or not secrets.compare_digest(req_token, app.state.token):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Missing or invalid CSRF token."},
                )
        response: Response = await call_next(request)
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index() -> Response:
        if is_hosted:
            return JSONResponse(
                {
                    "service": "ynk-api",
                    "version": __version__,
                    "mode": "hosted",
                    "docs": "https://ynk.nsisong.com",
                    "health": "/api/health",
                }
            )
        html_path = STATIC_DIR / "index.html"
        if not html_path.exists():
            return HTMLResponse("<h1>ynk</h1>", status_code=200)
        html = html_path.read_text(encoding="utf-8")
        html = html.replace("__YNK_TOKEN__", app.state.token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "mode": "hosted" if is_hosted else "local",
            "ffmpeg": ffmpeg_available(),
            "qualities": [q.value for q in VideoQuality],
            "platforms": ["instagram", "threads", "youtube", "twitter"],
        }

    if is_hosted and hosted_store is not None:
        register_hosted_routes(
            app,
            store=hosted_store,
            adapter=active_adapter,
            settings=current_settings,
            threads_adapter=active_threads_adapter,
            youtube_adapter=active_youtube_adapter,
            twitter_adapter=active_twitter_adapter,
            preview_limiter=hosted_preview_limiter,
            download_limiter=hosted_download_limiter,
        )

    @app.post("/api/preview")
    async def api_preview(body: PreviewRequest) -> dict[str, Any]:
        try:
            targets = resolve_many(body.inputs)
        except ResolveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cur: Settings = app.state.settings
        engine = DownloadEngine(
            app.state.adapter,
            app.state.archive,
            cur,
            threads_adapter=app.state.threads_adapter,
            youtube_adapter=app.state.youtube_adapter,
            twitter_adapter=app.state.twitter_adapter,
            event_bus=app.state.event_bus,
            rate_limiter=RateLimiter(cur.request_delay_min, cur.request_delay_max),
        )
        previews = await asyncio.to_thread(engine.preview, targets, body.options)
        return {"targets": [p.model_dump(mode="json") for p in previews]}

    @app.post("/api/jobs")
    async def api_create_job(body: CreateJobRequest) -> dict[str, str]:
        try:
            targets = resolve_many(body.inputs)
        except ResolveError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record = app.state.job_manager.enqueue(body.inputs, targets, body.options)
        return {"job_id": record.id}

    @app.get("/api/jobs")
    async def api_list_jobs() -> dict[str, Any]:
        return {"jobs": app.state.job_manager.list_jobs()}

    @app.post("/api/jobs/clear-finished")
    async def api_clear_finished_jobs() -> dict[str, int]:
        cleared: int = app.state.job_manager.clear_finished()
        return {"cleared": cleared}

    @app.get("/api/jobs/{job_id}")
    async def api_get_job(job_id: str) -> dict[str, Any]:
        job: dict[str, Any] | None = app.state.job_manager.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return job

    @app.post("/api/jobs/{job_id}/pause")
    async def api_pause_job(job_id: str) -> dict[str, bool]:
        if not app.state.job_manager.pause(job_id):
            raise HTTPException(status_code=404, detail="Job cannot be paused.")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/resume")
    async def api_resume_job(job_id: str) -> dict[str, bool]:
        if not app.state.job_manager.resume(job_id):
            raise HTTPException(status_code=404, detail="Job cannot be resumed.")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/cancel")
    async def api_cancel_job(job_id: str) -> dict[str, bool]:
        if not app.state.job_manager.cancel(job_id):
            raise HTTPException(status_code=404, detail="Job cannot be cancelled.")
        return {"ok": True}

    @app.get("/api/events")
    async def api_events(request: Request) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[ProgressEvent] = asyncio.Queue()

        def _push(event: ProgressEvent) -> None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(q.put_nowait, event)

        unsub = app.state.event_bus.subscribe(_push)

        async def _stream() -> AsyncIterator[str]:
            try:
                yield "event: connected\ndata: {}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=15.0)
                        payload = json.dumps(event.model_dump(mode="json"))
                        yield f"event: {event.type.value}\ndata: {payload}\n\n"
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

    @app.get("/api/history")
    async def api_history(limit: int = 20) -> dict[str, Any]:
        jobs = app.state.archive.list_jobs(limit=max(1, min(limit, 200)))
        return {"jobs": [j.model_dump(mode="json") for j in jobs]}

    @app.get("/api/session")
    async def api_session() -> dict[str, Any]:
        active: InstagramAdapter = app.state.adapter
        username = active.get_logged_in_user()
        threads_user = app.state.threads_adapter.get_logged_in_user()
        youtube_user = app.state.youtube_adapter.get_logged_in_user()
        twitter_user = app.state.twitter_adapter.get_logged_in_user()
        return {
            "logged_in": username is not None,
            "username": username,
            "threads": {
                "logged_in": threads_user is not None,
                "username": threads_user,
            },
            "youtube": {
                "logged_in": youtube_user is not None,
                "username": youtube_user,
            },
            "twitter": {
                "logged_in": twitter_user is not None,
                "username": twitter_user,
            },
        }

    @app.get("/api/session/browsers")
    async def api_session_browsers() -> dict[str, Any]:
        browsers = await asyncio.to_thread(detect_browsers)
        return {"browsers": browsers}

    @app.post("/api/login/browser")
    async def api_login_browser(body: BrowserLoginRequest) -> dict[str, Any]:
        clean_hint = body.username.strip().lstrip("@").lower() if body.username else None
        if body.platform == "threads":
            extractor = extract_threads_cookies
            target_adapter: Any = app.state.threads_adapter
        elif body.platform == "youtube":
            extractor = extract_youtube_cookies
            target_adapter = app.state.youtube_adapter
        elif body.platform == "twitter":
            extractor = extract_twitter_cookies
            target_adapter = app.state.twitter_adapter
        else:
            extractor = extract_instagram_cookies
            target_adapter = app.state.adapter
        try:
            source, extracted = await asyncio.to_thread(extractor, body.browser)
            resolved_user = await asyncio.to_thread(
                target_adapter.import_cookies,
                extracted,
                clean_hint,
            )
        except BrowserSessionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except AdapterError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        cur: Settings = app.state.settings
        if body.platform == "threads":
            cur.active_threads_session_user = resolved_user
        elif body.platform == "youtube":
            cur.active_youtube_session_user = resolved_user
        elif body.platform == "twitter":
            cur.active_twitter_session_user = resolved_user
        else:
            app.state.pending_2fa_user = None
            cur.active_session_user = resolved_user
        save_settings(cur)
        return {
            "ok": True,
            "platform": body.platform,
            "username": resolved_user,
            "browser": source,
        }

    @app.post("/api/login")
    async def api_login(body: LoginRequest) -> dict[str, Any]:
        clean_user = body.username.strip().lstrip("@").lower()
        if not clean_user or not body.password:
            raise HTTPException(status_code=400, detail="Username and password are required.")
        session_file = get_session_file(clean_user)
        try:
            await asyncio.to_thread(
                app.state.adapter.login, clean_user, body.password, session_file
            )
        except TwoFactorRequiredError:
            app.state.pending_2fa_user = clean_user
            return {"ok": False, "needs_2fa": True}
        except AdapterError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        app.state.pending_2fa_user = None
        cur: Settings = app.state.settings
        cur.active_session_user = clean_user
        save_settings(cur)
        return {"ok": True, "username": clean_user}

    @app.post("/api/login/2fa")
    async def api_login_2fa(body: TwoFactorRequest) -> dict[str, Any]:
        pending_user: str | None = app.state.pending_2fa_user
        if not pending_user:
            raise HTTPException(status_code=400, detail="No pending 2FA login.")
        session_file = get_session_file(pending_user)
        try:
            await asyncio.to_thread(
                app.state.adapter.complete_2fa, pending_user, body.code.strip(), session_file
            )
        except AdapterError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        app.state.pending_2fa_user = None
        cur: Settings = app.state.settings
        cur.active_session_user = pending_user
        save_settings(cur)
        return {"ok": True, "username": pending_user}

    @app.post("/api/logout")
    async def api_logout(platform: str = "instagram") -> dict[str, bool]:
        cur: Settings = app.state.settings
        target_platform = platform.strip().lower()
        if target_platform in {"instagram", "all"}:
            session_file = (
                get_session_file(cur.active_session_user) if cur.active_session_user else None
            )
            app.state.adapter.logout(session_file)
            cur.active_session_user = None
        if target_platform in {"threads", "all"}:
            t_session_file = (
                get_threads_session_file(cur.active_threads_session_user)
                if cur.active_threads_session_user
                else None
            )
            app.state.threads_adapter.logout(t_session_file)
            cur.active_threads_session_user = None
        if target_platform in {"youtube", "all"}:
            y_session_file = (
                get_youtube_session_file(cur.active_youtube_session_user)
                if cur.active_youtube_session_user
                else None
            )
            app.state.youtube_adapter.logout(y_session_file)
            cur.active_youtube_session_user = None
        if target_platform in {"twitter", "all"}:
            tw_session_file = (
                get_twitter_session_file(cur.active_twitter_session_user)
                if cur.active_twitter_session_user
                else None
            )
            app.state.twitter_adapter.logout(tw_session_file)
            cur.active_twitter_session_user = None
        save_settings(cur)
        return {"ok": True}

    @app.get("/api/settings")
    async def api_get_settings() -> dict[str, Any]:
        cur: Settings = app.state.settings
        return cur.model_dump(mode="json")

    @app.put("/api/settings")
    async def api_put_settings(body: SettingsUpdateRequest) -> dict[str, Any]:
        cur: Settings = app.state.settings
        data = cur.model_dump()
        for key, value in body.model_dump(exclude_none=True).items():
            data[key] = value
        try:
            updated = Settings.model_validate(data)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if (
            body.request_delay_min is not None
            and body.request_delay_max is not None
            and updated.request_delay_min > updated.request_delay_max
        ):
            raise HTTPException(
                status_code=400,
                detail="Minimum delay cannot be greater than maximum delay.",
            )
        app.state.settings = updated
        app.state.job_manager.update_settings(updated)
        save_settings(updated)
        return updated.model_dump(mode="json")

    @app.post("/api/open-folder")
    async def api_open_folder(body: OpenFolderRequest) -> dict[str, bool]:
        cur: Settings = app.state.settings
        base = cur.output_dir.expanduser().resolve()
        raw_path = body.path.strip() if body.path else ""
        target = Path(raw_path).expanduser().resolve() if raw_path else base
        if not target.is_relative_to(base):
            raise HTTPException(
                status_code=400,
                detail="Path must be inside the configured output directory.",
            )
        target.mkdir(parents=True, exist_ok=True)
        _open_in_file_manager(target)
        return {"ok": True}

    if not is_hosted and STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    return app


def create_hosted_app() -> FastAPI:
    return create_app(hosted_mode=True)


def _open_in_file_manager(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    elif os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])
