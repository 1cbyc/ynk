from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError

from ynk.config import get_youtube_session_file
from ynk.core.adapter import (
    AdapterError,
    AuthenticationError,
    LoginRequiredError,
    NotFoundError,
    PrivateProfileError,
    ProfileNotFoundError,
    RateLimitError,
)
from ynk.core.models import MediaItem, ProfileInfo, Source, VideoQuality, VideoVariant
from ynk.core.transcoder import ffmpeg_available

logger = logging.getLogger("ynk.youtube_adapter")

YOUTUBE_BASE_URL = "https://www.youtube.com"
_PLAYLIST_PREFIX = "playlist:"
_YOUTUBE_REQUIRED_COOKIE_KEYS = ("SAPISID", "SID", "LOGIN_INFO", "__Secure-3PAPISID")


class _SilentLogger:
    def debug(self, msg: str) -> None:
        del msg

    def warning(self, msg: str) -> None:
        del msg

    def error(self, msg: str) -> None:
        logger.debug("yt-dlp error: %s", msg)


class YouTubeAdapter:
    def __init__(
        self,
        session_username: str | None = None,
        *,
        ydl_factory: Callable[[dict[str, Any]], Any] | None = None,
        http_session: requests.Session | None = None,
    ) -> None:
        self._ydl_factory = ydl_factory or yt_dlp.YoutubeDL
        self._session = http_session or requests.Session()
        self._username: str | None = None
        self._cookie_file: Path | None = None
        if session_username:
            self.load_session(session_username)

    def get_logged_in_user(self) -> str | None:
        return self._username

    def load_session(self, username: str, session_file: Path | None = None) -> bool:
        clean = username.strip().lstrip("@").lower()
        target_file = session_file or get_youtube_session_file(clean)
        if not target_file.exists():
            return False
        self._username = clean
        self._cookie_file = target_file
        return True

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        clean_cookies = {str(k): str(v) for k, v in cookies.items() if k and v is not None}
        if not any(clean_cookies.get(k) for k in _YOUTUBE_REQUIRED_COOKIE_KEYS):
            raise AuthenticationError(
                "Browser cookies are missing an active YouTube session "
                "(`SAPISID` / `SID` / `LOGIN_INFO`)."
            )
        resolved = (username or "").strip().lstrip("@").lower() or "youtube-user"
        target_file = session_file or get_youtube_session_file(resolved)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        _write_netscape_cookies(target_file, clean_cookies)
        with contextlib.suppress(OSError):
            os.chmod(target_file, 0o600)
        self._username = resolved
        self._cookie_file = target_file
        return resolved

    def logout(self, target: str | Path | None = None) -> None:
        session_file: Path | None = None
        if isinstance(target, Path):
            session_file = target
        else:
            clean = (target or self._username or "").strip().lstrip("@").lower()
            if clean:
                session_file = get_youtube_session_file(clean)
        if session_file is not None and session_file.exists():
            session_file.unlink()
        self._username = None
        self._cookie_file = None

    def get_profile(self, target_value: str) -> ProfileInfo:
        url = _target_to_profile_url(target_value)
        opts = self._base_ydl_opts(extract_flat="in_playlist", playlistend=1)
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            self._translate_exception(exc)
            raise

        if not isinstance(info, dict):
            raise ProfileNotFoundError(f"YouTube channel or playlist '{target_value}' not found.")

        handle = _extract_channel_slug(info, fallback=target_value)
        full_name = str(info.get("channel") or info.get("uploader") or info.get("title") or handle)
        count = _to_int(info.get("playlist_count")) or len(info.get("entries") or [])
        thumb = _extract_thumbnail(info)
        return ProfileInfo(
            username=handle,
            full_name=full_name,
            profile_pic_url=thumb,
            media_count=count,
            is_private=False,
            followed_by_viewer=False,
            platform="youtube",
        )

    def iter_profile_media(
        self,
        target_value: str,
        sources: Iterable[Source] | None = None,
    ) -> Iterator[MediaItem]:
        del sources
        url = _target_to_profile_url(target_value)
        opts = self._base_ydl_opts(extract_flat="in_playlist")
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            self._translate_exception(exc)
            raise

        if not isinstance(info, dict):
            return

        fallback_user = _extract_channel_slug(info, fallback=target_value)
        entries = info.get("entries")
        if not isinstance(entries, list):
            return

        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            item = _media_item_from_info(entry, fallback_username=fallback_user)
            if item is None or item.shortcode in seen:
                continue
            seen.add(item.shortcode)
            yield item

    def get_post_media(self, video_id: str, username: str | None = None) -> list[MediaItem]:
        del username
        url = f"{YOUTUBE_BASE_URL}/watch?v={video_id.strip()}"
        opts = self._base_ydl_opts(noplaylist=True)
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            self._translate_exception(exc)
            raise

        if not isinstance(info, dict):
            raise NotFoundError(f"YouTube video '{video_id}' not found.")

        item = _media_item_from_info(info, fallback_username="youtube", fallback_id=video_id)
        return [item] if item is not None else []

    def download_media(
        self,
        item: MediaItem,
        dest_path: Path,
        *,
        quality: VideoQuality = VideoQuality.BEST,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        has_ffmpeg = ffmpeg_available()
        if quality == VideoQuality.MP3 and not has_ffmpeg:
            raise AdapterError(
                "MP3 conversion requires ffmpeg on your PATH. "
                "Install ffmpeg (e.g. `brew install ffmpeg` or `apt install ffmpeg`)."
            )

        with tempfile.TemporaryDirectory(prefix="ynk-yt-", dir=str(dest_path.parent)) as tmp_dir:
            tmp_root = Path(tmp_dir)
            outtmpl = str(tmp_root / "media.%(ext)s")

            def _progress_hook(status: dict[str, Any]) -> None:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("Download cancelled.")
                if on_progress is None:
                    return
                if status.get("status") == "downloading":
                    downloaded = _to_int(status.get("downloaded_bytes")) or 0
                    total = _to_int(status.get("total_bytes")) or _to_int(
                        status.get("total_bytes_estimate")
                    )
                    on_progress(downloaded, total)

            opts = self._base_ydl_opts(
                noplaylist=True,
                outtmpl=outtmpl,
                format=_format_selector(quality, has_ffmpeg=has_ffmpeg),
                progress_hooks=[_progress_hook],
            )
            if quality == VideoQuality.MP3:
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            elif has_ffmpeg:
                opts["merge_output_format"] = "mp4"

            watch_url = item.post_url or f"{YOUTUBE_BASE_URL}/watch?v={item.shortcode}"
            try:
                with self._ydl_factory(opts) as ydl:
                    ydl.download([watch_url])
            except DownloadCancelled:
                return 0
            except Exception as exc:
                self._translate_exception(exc)
                raise

            if cancel_event is not None and cancel_event.is_set():
                return 0

            produced = _pick_downloaded_file(tmp_root, expect_mp3=(quality == VideoQuality.MP3))
            if produced is None:
                raise AdapterError(
                    f"YouTube download produced no output file for {item.shortcode}."
                )
            shutil.move(str(produced), str(dest_path))
            return dest_path.stat().st_size

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        try:
            response = self._session.get(url, stream=True, timeout=60.0)
            if response.status_code == 429:
                raise RateLimitError("YouTube returned HTTP 429 (rate limited).")
            if response.status_code == 401:
                raise LoginRequiredError("YouTube returned HTTP 401 (login required).")
            if response.status_code == 404:
                raise NotFoundError("YouTube media asset returned HTTP 404.")
            response.raise_for_status()
            total_header = response.headers.get("Content-Length")
            total_bytes = int(total_header) if total_header and total_header.isdigit() else None
            written = 0
            with dest_path.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=65536):
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    if chunk:
                        handle.write(chunk)
                        written += len(chunk)
                        if on_progress is not None:
                            on_progress(written, total_bytes)
            return written
        except AdapterError:
            raise
        except requests.RequestException as exc:
            raise AdapterError(f"YouTube download failed: {exc}") from exc

    def _base_ydl_opts(self, **extra: Any) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "logger": _SilentLogger(),
            "ignoreerrors": False,
        }
        js_runtimes: dict[str, dict[str, str]] = {}
        for runtime in ("deno", "node", "bun"):
            if shutil.which(runtime):
                js_runtimes[runtime] = {}
        if js_runtimes:
            opts["js_runtimes"] = js_runtimes
            opts["remote_components"] = ["ejs:github"]
        if self._cookie_file is not None and self._cookie_file.exists():
            opts["cookiefile"] = str(self._cookie_file)
        opts.update(extra)
        return opts

    def _translate_exception(self, exc: Exception) -> None:
        if isinstance(exc, AdapterError):
            raise exc
        msg = str(exc)
        lower = msg.lower()
        if any(
            tok in lower
            for tok in ("429", "too many requests", "not a bot", "confirm you’re not a bot")
        ):
            raise RateLimitError(
                "YouTube is rate-limiting requests. Wait a few minutes or import your browser "
                "session with `ynk login --platform youtube --from-browser auto`."
            ) from exc
        if any(
            tok in lower
            for tok in (
                "sign in to confirm your age",
                "members-only",
                "join this channel",
                "login required",
                "cookies",
            )
        ):
            raise LoginRequiredError(
                "YouTube requires login for this video. "
                "Run `ynk login --platform youtube --from-browser auto`."
            ) from exc
        if "private video" in lower or "this video is private" in lower:
            raise PrivateProfileError("YouTube video or playlist is private.") from exc
        if any(
            tok in lower
            for tok in (
                "video unavailable",
                "not exist",
                "404",
                "does not exist",
                "removed by the uploader",
            )
        ):
            raise ProfileNotFoundError("YouTube video, channel, or playlist not found.") from exc
        if isinstance(exc, DownloadError):
            raise AdapterError(msg) from exc
        raise AdapterError(msg) from exc


def _target_to_profile_url(target_value: str) -> str:
    clean = target_value.strip()
    if clean.startswith(_PLAYLIST_PREFIX):
        pid = clean[len(_PLAYLIST_PREFIX) :]
        return f"{YOUTUBE_BASE_URL}/playlist?list={pid}"
    if clean.startswith(("channel/", "c/", "user/")):
        return f"{YOUTUBE_BASE_URL}/{clean}/videos"
    handle = clean.lstrip("@")
    return f"{YOUTUBE_BASE_URL}/@{handle}/videos"


def _format_selector(quality: VideoQuality, *, has_ffmpeg: bool) -> str:
    if quality == VideoQuality.MP3:
        return "bestaudio/best"
    if quality == VideoQuality.BEST:
        if has_ffmpeg:
            return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best"
        return "best[ext=mp4]/best"
    height = {"720p": 720, "480p": 480, "360p": 360}[quality.value]
    if has_ffmpeg:
        return (
            f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={height}]+bestaudio/"
            f"best[height<={height}][ext=mp4]/best[height<={height}]/best"
        )
    return f"best[height<={height}][ext=mp4]/best[height<={height}]/best"


def _pick_downloaded_file(root: Path, *, expect_mp3: bool) -> Path | None:
    files = [p for p in sorted(root.iterdir()) if p.is_file() and not p.name.endswith(".part")]
    if not files:
        return None
    if expect_mp3:
        for path in files:
            if path.suffix.lower() == ".mp3":
                return path
    for path in files:
        if path.suffix.lower() in {".mp4", ".m4v", ".mkv", ".webm"}:
            return path
    return files[0]


def _extract_channel_slug(info: dict[str, Any], *, fallback: str) -> str:
    raw = (
        info.get("uploader_id")
        or info.get("channel_handle")
        or info.get("channel")
        or info.get("uploader")
        or fallback
    )
    text = str(raw or fallback).strip().lstrip("@").lower()
    text = re.sub(r"[^a-z0-9._-]+", "_", text).strip("_")
    return text or "youtube"


def _extract_thumbnail(info: dict[str, Any]) -> str | None:
    if info.get("thumbnail"):
        return str(info["thumbnail"])
    thumbs = info.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        valid = [t for t in thumbs if isinstance(t, dict) and t.get("url")]
        if valid:
            return str(valid[-1]["url"])
    return None


def _extract_taken_at(info: dict[str, Any]) -> datetime:
    ts = info.get("timestamp") or info.get("release_timestamp")
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc)
    upload_date = info.get("upload_date")
    if isinstance(upload_date, str) and len(upload_date) == 8 and upload_date.isdigit():
        with contextlib.suppress(ValueError):
            return datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _extract_variants(info: dict[str, Any]) -> list[VideoVariant]:
    formats = info.get("formats")
    if not isinstance(formats, list):
        return []
    variants: list[VideoVariant] = []
    seen_heights: set[tuple[int | None, int | None]] = set()
    for fmt in formats:
        if not isinstance(fmt, dict):
            continue
        url = fmt.get("url")
        vcodec = fmt.get("vcodec")
        if not url or vcodec == "none":
            continue
        width = _to_int(fmt.get("width"))
        height = _to_int(fmt.get("height"))
        if height is None:
            continue
        key = (width, height)
        if key in seen_heights:
            continue
        seen_heights.add(key)
        variants.append(VideoVariant(url=str(url), width=width, height=height))
    variants.sort(key=lambda v: (v.height or 0, v.width or 0), reverse=True)
    return variants


def _media_item_from_info(
    info: dict[str, Any],
    *,
    fallback_username: str,
    fallback_id: str | None = None,
) -> MediaItem | None:
    video_id = str(info.get("id") or fallback_id or "").strip()
    if not video_id:
        return None
    owner = _extract_channel_slug(info, fallback=fallback_username)
    watch_url = str(info.get("webpage_url") or f"{YOUTUBE_BASE_URL}/watch?v={video_id}")
    variants = _extract_variants(info)
    width = _to_int(info.get("width")) or (variants[0].width if variants else None)
    height = _to_int(info.get("height")) or (variants[0].height if variants else None)
    title = str(info.get("title") or "")
    return MediaItem(
        shortcode=video_id,
        slide=0,
        username=owner,
        source=Source.YOUTUBE,
        video_url=watch_url,
        thumbnail_url=_extract_thumbnail(info),
        taken_at=_extract_taken_at(info),
        duration=_to_float(info.get("duration")),
        caption=title,
        likes=_to_int(info.get("like_count")),
        views=_to_int(info.get("view_count")),
        post_url=watch_url,
        is_carousel=False,
        width=width,
        height=height,
        variants=variants,
        platform="youtube",
    )


def _write_netscape_cookies(dest: Path, cookies: dict[str, str]) -> None:
    expiry = int(time.time()) + 365 * 24 * 3600
    lines = ["# Netscape HTTP Cookie File"]
    for name, value in cookies.items():
        lines.append(f".youtube.com\tTRUE\t/\tTRUE\t{expiry}\t{name}\t{value}")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
