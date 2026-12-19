"""Twitter/X adapter for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError

from ynk.config import get_twitter_session_file
from ynk.core.adapter import (
    AdapterError,
    AuthenticationError,
    LoginRequiredError,
    NotFoundError,
    ProfileNotFoundError,
    RateLimitError,
)
from ynk.core.models import MediaItem, ProfileInfo, Source, VideoQuality, VideoVariant
from ynk.core.transcoder import ffmpeg_available

logger = logging.getLogger("ynk.twitter_adapter")

TWITTER_BASE_URL = "https://x.com"
TWITTER_ALT_URL = "https://twitter.com"

_TWITTER_REQUIRED_COOKIES = ("auth_token", "ct0")

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_TWEET_ID_RE = re.compile(r"^\d{1,20}$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,50}$")


class _SilentLogger:
    def debug(self, msg: str) -> None:
        del msg

    def warning(self, msg: str) -> None:
        del msg

    def error(self, msg: str) -> None:
        logger.debug("yt-dlp error: %s", msg)


class TwitterAdapter:
    def __init__(
        self,
        session_username: str | None = None,
        *,
        ydl_factory: Callable[[dict[str, Any]], Any] | None = None,
        http_session: requests.Session | None = None,
    ) -> None:
        self._ydl_factory = ydl_factory or yt_dlp.YoutubeDL
        self._session = http_session or requests.Session()
        self._session.headers.update(_DEFAULT_HEADERS)
        self._username: str | None = None
        self._cookies: dict[str, str] = {}
        if session_username:
            self.load_session(session_username)

    def get_logged_in_user(self) -> str | None:
        return self._username

    def load_session(self, username: str, session_file: Path | None = None) -> bool:
        clean = username.strip().lstrip("@").lower()
        target_file = session_file or get_twitter_session_file(clean)
        if not target_file.exists():
            return False
        try:
            payload = json.loads(target_file.read_text(encoding="utf-8"))
            cookies = payload.get("cookies") if isinstance(payload, dict) else None
            if not isinstance(cookies, dict) or not cookies:
                return False
            if not all(bool(cookies.get(k)) for k in _TWITTER_REQUIRED_COOKIES):
                return False
            clean_cookies = {str(k): str(v) for k, v in cookies.items()}
            self._apply_cookies(clean_cookies)
            self._cookies = clean_cookies
            self._username = clean
            return True
        except Exception as exc:
            logger.warning("Failed to load Twitter session for %s: %s", clean, exc)
            return False

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        clean_cookies = {str(k): str(v) for k, v in cookies.items() if k and v is not None}
        missing = [k for k in _TWITTER_REQUIRED_COOKIES if not clean_cookies.get(k)]
        if missing:
            raise AuthenticationError(
                f"Browser cookies are missing Twitter session keys: {', '.join(missing)}. "
                "Make sure you are logged in to x.com in your browser."
            )
        clean_hint = (username or "").strip().lstrip("@").lower()
        resolved = clean_hint or self._verify_cookies(clean_cookies) or "twitter-user"
        self._apply_cookies(clean_cookies)
        self._cookies = clean_cookies
        self._save_session(resolved, clean_cookies, session_file)
        return resolved

    def logout(self, target: str | Path | None = None) -> None:
        session_file: Path | None = None
        if isinstance(target, Path):
            session_file = target
        else:
            clean = (target or self._username or "").strip().lstrip("@").lower()
            if clean:
                session_file = get_twitter_session_file(clean)
        if session_file is not None and session_file.exists():
            session_file.unlink()
        self._username = None
        self._cookies = {}
        self._session.cookies.clear()

    # ------------------------------------------------------------------
    # Profile
    # ------------------------------------------------------------------

    def get_profile(self, username: str) -> ProfileInfo:
        """Return minimal profile metadata scraped from the public x.com page."""
        clean = username.strip().lstrip("@").lower()
        try:
            resp = self._session.get(
                f"{TWITTER_BASE_URL}/{clean}",
                timeout=20.0,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise AdapterError(f"Could not reach x.com: {exc}") from exc

        if resp.status_code == 404:
            raise ProfileNotFoundError(f"Twitter profile '@{clean}' not found.")
        if resp.status_code == 429:
            raise RateLimitError("Twitter is rate-limiting requests.")
        if resp.status_code >= 400:
            raise AdapterError(f"Twitter returned HTTP {resp.status_code}.")

        text = resp.text or ""
        full_name = _scrape_og_title(text) or clean
        pic_url = _scrape_og_image(text)

        return ProfileInfo(
            username=clean,
            full_name=full_name,
            profile_pic_url=pic_url,
            media_count=0,
            is_private=False,
            followed_by_viewer=False,
            platform="twitter",
        )

    # ------------------------------------------------------------------
    # Single-tweet video
    # ------------------------------------------------------------------

    def get_post_media(self, tweet_id: str, username: str | None = None) -> list[MediaItem]:
        """Download metadata for a single tweet that contains video."""
        clean_id = tweet_id.strip()
        owner = (username or "twitter").strip().lstrip("@").lower()
        # Prefer canonical x.com URL; yt-dlp handles both twitter.com and x.com
        url = (
            f"{TWITTER_BASE_URL}/{owner}/status/{clean_id}"
            if owner != "twitter"
            else f"{TWITTER_BASE_URL}/i/web/status/{clean_id}"
        )
        info = self._yt_dlp_info(url)
        if info is None:
            raise NotFoundError(f"No video found in tweet {clean_id}.")

        return _media_items_from_info(info, tweet_id=clean_id, fallback_username=owner)

    # ------------------------------------------------------------------
    # Profile iteration (limited — public timeline only)
    # ------------------------------------------------------------------

    def iter_profile_media(self, username: str, sources: Any = None) -> Iterator[MediaItem]:
        """Yield video items from a user's public timeline via yt-dlp."""
        del sources
        clean = username.strip().lstrip("@").lower()
        url = f"{TWITTER_BASE_URL}/{clean}/media"
        try:
            with (
                self._ydl_opts_context(extract_flat=True, playlistend=50) as opts,
                self._ydl_factory(opts) as ydl,
            ):
                info = ydl.extract_info(url, download=False)
        except DownloadError as exc:
            msg = str(exc).lower()
            if "429" in msg or "too many requests" in msg or "rate limit" in msg:
                raise RateLimitError("Twitter/X is rate-limiting requests.") from exc
            if "login" in msg or "authenticate" in msg:
                raise LoginRequiredError(
                    f"Twitter requires login to list @{clean}'s videos. "
                    "Run `ynk login --platform twitter --from-browser auto`."
                ) from exc
            if "not found" in msg or "404" in msg:
                raise ProfileNotFoundError(f"Twitter profile '@{clean}' not found.") from exc
            raise AdapterError(f"Twitter profile fetch failed: {exc}") from exc

        if not isinstance(info, dict):
            return

        entries = info.get("entries") or []
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            tid = str(entry.get("id") or entry.get("url") or "")
            if not tid or tid in seen:
                continue
            seen.add(tid)
            entry_url = entry.get("url") or entry.get("webpage_url") or ""
            if not entry_url:
                continue
            try:
                full_info = self._yt_dlp_info(entry_url)
            except (RateLimitError, LoginRequiredError):
                raise
            except AdapterError as exc:
                logger.debug("Skipping failed tweet %s: %s", tid, exc)
                continue
            if full_info is None:
                continue
            items = _media_items_from_info(full_info, tweet_id=tid, fallback_username=clean)
            yield from items

    # ------------------------------------------------------------------
    # Actual download (streaming)
    # ------------------------------------------------------------------

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        try:
            with self._session.get(url, stream=True, timeout=60.0) as resp:
                if resp.status_code == 429:
                    raise RateLimitError("Twitter returned HTTP 429 (rate limited).")
                if resp.status_code == 401:
                    raise LoginRequiredError("Twitter returned HTTP 401 (login required).")
                if resp.status_code == 404:
                    raise NotFoundError("Twitter media asset returned HTTP 404.")
                resp.raise_for_status()
                total_header = resp.headers.get("Content-Length")
                total_bytes = (
                    int(total_header) if total_header and total_header.isdigit() else None
                )
                written = 0
                with dest_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        if chunk:
                            fh.write(chunk)
                            written += len(chunk)
                            if on_progress is not None:
                                on_progress(written, total_bytes)
                return written
        except AdapterError:
            raise
        except requests.RequestException as exc:
            raise AdapterError(f"Twitter download failed: {exc}") from exc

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

        with tempfile.TemporaryDirectory(prefix="ynk-tw-", dir=str(dest_path.parent)) as tmp_dir:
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

            extra: dict[str, Any] = {
                "noplaylist": True,
                "outtmpl": outtmpl,
                "format": _twitter_format_selector(quality, has_ffmpeg=has_ffmpeg),
                "progress_hooks": [_progress_hook],
            }
            if quality == VideoQuality.MP3:
                extra["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            elif has_ffmpeg:
                extra["merge_output_format"] = "mp4"

            tweet_url = item.post_url or f"{TWITTER_BASE_URL}/i/web/status/{item.shortcode}"
            try:
                with (
                    self._ydl_opts_context(**extra) as opts,
                    self._ydl_factory(opts) as ydl,
                ):
                    ydl.download([tweet_url])
            except DownloadCancelled:
                return 0
            except DownloadError as exc:
                msg = str(exc).lower()
                if "429" in msg or "too many requests" in msg or "rate limit" in msg:
                    raise RateLimitError("Twitter/X is rate-limiting requests.") from exc
                if "login" in msg or "authenticate" in msg or "403" in msg:
                    raise LoginRequiredError(
                        "Twitter requires a logged-in session to download this video. "
                        "Run `ynk login --platform twitter --from-browser auto`."
                    ) from exc
                if "not found" in msg or "404" in msg:
                    raise NotFoundError(f"Tweet video not found: {tweet_url}") from exc
                raise AdapterError(f"Twitter download failed: {exc}") from exc

            if cancel_event is not None and cancel_event.is_set():
                return 0

            produced = _pick_downloaded_file(tmp_root, expect_mp3=(quality == VideoQuality.MP3))
            if produced is None:
                raise AdapterError(
                    f"Twitter download produced no output file for {item.shortcode}."
                )
            shutil.move(str(produced), str(dest_path))
            return dest_path.stat().st_size

    def download_tweet_video(
        self,
        tweet_url: str,
        dest_path: Path,
        quality: str = "best",
        cancel_event: threading.Event | None = None,
    ) -> int:
        valid_qualities = {v.value for v in VideoQuality}
        q = VideoQuality(quality) if quality in valid_qualities else VideoQuality.BEST
        dummy = MediaItem(
            shortcode=dest_path.stem,
            slide=0,
            username="twitter",
            source=Source.TWITTER,
            video_url=tweet_url,
            taken_at=datetime.now(timezone.utc),
            post_url=tweet_url,
            platform="twitter",
        )
        return self.download_media(dummy, dest_path, quality=q, cancel_event=cancel_event)

    @contextlib.contextmanager
    def _ydl_opts_context(self, **extra: Any) -> Iterator[dict[str, Any]]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "logger": _SilentLogger(),
            "socket_timeout": 30,
        }
        opts.update(extra)
        if not self._cookies:
            yield opts
            return
        with tempfile.TemporaryDirectory(prefix="ynk-tw-cookies-") as tmp_dir:
            with contextlib.suppress(OSError):
                os.chmod(tmp_dir, 0o700)
            cookie_path = Path(tmp_dir) / "cookies.txt"
            fd = os.open(cookie_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("# Netscape HTTP Cookie File\n")
                for name, value in self._cookies.items():
                    for domain in (".x.com", ".twitter.com"):
                        handle.write(f"{domain}\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n")
            opts["cookiefile"] = str(cookie_path)
            yield opts

    def _yt_dlp_info(self, url: str) -> dict[str, Any] | None:
        try:
            with (
                self._ydl_opts_context(noplaylist=True) as opts,
                self._ydl_factory(opts) as ydl,
            ):
                info = ydl.extract_info(url, download=False)
        except AdapterError:
            raise
        except Exception as exc:
            msg = str(exc).lower()
            if "429" in msg or "too many requests" in msg or "rate limit" in msg:
                raise RateLimitError(
                    "Twitter/X is rate-limiting requests. Wait a few minutes or log in via "
                    "`ynk login --platform twitter --from-browser auto`."
                ) from exc
            if "login" in msg or "authenticate" in msg or "403" in msg:
                raise LoginRequiredError(
                    "Twitter requires a logged-in session for this content. "
                    "Run `ynk login --platform twitter --from-browser auto`."
                ) from exc
            if (
                "not found" in msg
                or "404" in msg
                or "unavailable" in msg
                or "not available" in msg
            ):
                return None
            raise AdapterError(f"Twitter info extraction failed: {exc}") from exc
        return info if isinstance(info, dict) else None

    def _apply_cookies(self, cookies: dict[str, str]) -> None:
        self._session.cookies.clear()
        for domain in (".x.com", ".twitter.com"):
            for name, value in cookies.items():
                self._session.cookies.set(name, value, domain=domain, path="/")

    def _save_session(
        self,
        username: str,
        cookies: dict[str, str],
        session_file: Path | None = None,
    ) -> None:
        target_file = session_file or get_twitter_session_file(username)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"username": username, "cookies": cookies}, indent=2)
        fd = os.open(target_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.chmod(target_file, 0o600)
        self._username = username

    def _verify_cookies(self, cookies: dict[str, str]) -> str | None:
        probe = requests.Session()
        probe.headers.update(_DEFAULT_HEADERS)
        for domain in (".x.com", ".twitter.com"):
            for name, value in cookies.items():
                probe.cookies.set(name, value, domain=domain, path="/")
        try:
            resp = probe.get(f"{TWITTER_BASE_URL}/home", timeout=15.0, allow_redirects=True)
            text = resp.text or ""
            match = re.search(r'"screen_name"\s*:\s*"([A-Za-z0-9_]{1,50})"', text)
            if match:
                return match.group(1).lower()
        except requests.RequestException:
            pass
        return None


# ------------------------------------------------------------------
# Parsing helpers
# ------------------------------------------------------------------

def _scrape_og_title(html_text: str) -> str | None:
    m = re.search(
        r'<meta\s+(?:property=["\']og:title["\']\s+content|content=[^>]+property=["\']og:title["\'])'
        r'[^>]*content=["\']([^"\']+)["\']',
        html_text,
        re.IGNORECASE,
    )
    if m:
        return m.group(1).strip()
    m = re.search(
        r'<meta\s+property=["\']og:title["\']\s+content=["\']([^"\']+)["\']',
        html_text,
        re.IGNORECASE,
    )
    return m.group(1).strip() if m else None


def _scrape_og_image(html_text: str) -> str | None:
    m = re.search(
        r'<meta\s+property=["\']og:image["\']\s+content=["\']([^"\']+)["\']',
        html_text,
        re.IGNORECASE,
    )
    return m.group(1) if m else None


def _media_items_from_info(
    info: dict[str, Any],
    *,
    tweet_id: str,
    fallback_username: str,
) -> list[MediaItem]:
    formats: list[dict[str, Any]] = info.get("formats") or []
    if not formats and not info.get("url"):
        return []

    uploader = (info.get("uploader_id") or info.get("uploader") or fallback_username or "")
    if isinstance(uploader, str):
        uploader = uploader.strip().lstrip("@").lower()
    owner = uploader or fallback_username

    ts_raw = info.get("timestamp")
    taken_at = (
        datetime.fromtimestamp(float(ts_raw), tz=timezone.utc)
        if isinstance(ts_raw, (int, float)) and ts_raw > 0
        else datetime.now(timezone.utc)
    )
    caption = str(info.get("description") or info.get("title") or "")
    likes = _to_int(info.get("like_count"))
    views = _to_int(info.get("view_count"))
    duration = _to_float(info.get("duration"))
    thumbnail = info.get("thumbnail")
    post_url = info.get("webpage_url") or f"{TWITTER_BASE_URL}/{owner}/status/{tweet_id}"

    # Build variants from format list
    variants: list[VideoVariant] = []
    seen_urls: set[str] = set()
    for fmt in formats:
        if not isinstance(fmt, dict):
            continue
        url = fmt.get("url") or ""
        if not url or url in seen_urls:
            continue
        vcodec = fmt.get("vcodec") or ""
        if vcodec == "none":
            continue
        protocol = str(fmt.get("protocol") or "").lower()
        if "m3u8" in protocol or url.split("?")[0].lower().endswith(".m3u8"):
            continue
        seen_urls.add(url)
        variants.append(
            VideoVariant(
                url=url,
                width=_to_int(fmt.get("width")),
                height=_to_int(fmt.get("height")),
            )
        )
    variants.sort(
        key=lambda v: (v.width or 0) * (v.height or 0),
        reverse=True,
    )

    if not variants:
        direct = info.get("url") or ""
        if not direct:
            return []
        variants = [VideoVariant(url=direct, width=None, height=None)]

    primary = variants[0]
    return [
        MediaItem(
            shortcode=tweet_id,
            slide=0,
            username=owner,
            source=Source.TWITTER,
            video_url=primary.url,
            thumbnail_url=thumbnail,
            taken_at=taken_at,
            duration=duration,
            caption=caption,
            likes=likes,
            views=views,
            post_url=post_url,
            is_carousel=False,
            width=primary.width,
            height=primary.height,
            variants=variants,
            platform="twitter",
        )
    ]


def _twitter_format_selector(quality: VideoQuality, *, has_ffmpeg: bool) -> str:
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
