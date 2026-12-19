"""Twitter/X adapter for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import yt_dlp
from yt_dlp.utils import DownloadError

from ynk.config import get_twitter_session_file
from ynk.core.adapter import (
    AdapterError,
    AuthenticationError,
    LoginRequiredError,
    NotFoundError,
    ProfileNotFoundError,
    RateLimitError,
)
from ynk.core.models import MediaItem, ProfileInfo, Source, VideoVariant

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

_TWEET_ID_RE = re.compile(r"^\d{10,20}$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,50}$")


class _SilentLogger:
    def debug(self, msg: str) -> None:
        del msg

    def warning(self, msg: str) -> None:
        del msg

    def error(self, msg: str) -> None:
        logger.debug("yt-dlp error: %s", msg)


class TwitterAdapter:
    """Twitter/X video adapter.

    Single-tweet video download uses yt-dlp's Twitter extractor.
    Session cookies (``auth_token`` + ``ct0``) unlock restricted content.
    Profile iteration is not supported by Twitter's public web interface
    without an API key; this adapter only supports single-tweet URLs.
    """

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
        self._cookie_file: Path | None = None
        if session_username:
            self.load_session(session_username)

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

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
            if not all(k in cookies for k in _TWITTER_REQUIRED_COOKIES):
                return False
            self._apply_cookies({str(k): str(v) for k, v in cookies.items()})
            self._username = clean
            # write a Netscape cookie file for yt-dlp
            self._cookie_file = self._write_netscape_cookies(cookies)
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
        missing = [k for k in _TWITTER_REQUIRED_COOKIES if k not in clean_cookies]
        if missing:
            raise AuthenticationError(
                f"Browser cookies are missing Twitter session keys: {', '.join(missing)}. "
                "Make sure you are logged in to x.com in your browser."
            )
        clean_hint = (username or "").strip().lstrip("@").lower()
        resolved = clean_hint or self._verify_cookies(clean_cookies) or "twitter-user"
        self._apply_cookies(clean_cookies)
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
        if self._cookie_file is not None:
            with contextlib.suppress(OSError):
                self._cookie_file.unlink()
            self._cookie_file = None
        self._username = None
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
            followed_by_viewer=self._username is not None,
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
        opts = self._base_ydl_opts()
        opts.update(
            {
                "extract_flat": True,
                "playlistend": 50,
            }
        )
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except DownloadError as exc:
            msg = str(exc).lower()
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
            # entries from extract_flat carry minimal data; fetch each one
            entry_url = entry.get("url") or entry.get("webpage_url") or ""
            if not entry_url:
                continue
            full_info = self._yt_dlp_info(entry_url)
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
        """Download a video URL to dest_path, returning bytes written."""
        try:
            resp = self._session.get(url, stream=True, timeout=max(20.0, 60.0))
            if resp.status_code == 429:
                raise RateLimitError("Twitter returned HTTP 429 (rate limited).")
            if resp.status_code == 401:
                raise LoginRequiredError("Twitter returned HTTP 401 (login required).")
            if resp.status_code == 404:
                raise NotFoundError("Twitter media asset returned HTTP 404.")
            resp.raise_for_status()
            total_header = resp.headers.get("Content-Length")
            total_bytes = int(total_header) if total_header and total_header.isdigit() else None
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

    def download_tweet_video(
        self,
        tweet_url: str,
        dest_path: Path,
        quality: str = "best",
        cancel_event: threading.Event | None = None,
    ) -> int:
        """Download a tweet's video directly via yt-dlp into dest_path."""
        opts = self._base_ydl_opts()
        format_str = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
        if quality == "720p":
            format_str = "bestvideo[height<=720][ext=mp4]+bestaudio/best[height<=720]"
        elif quality == "480p":
            format_str = "bestvideo[height<=480][ext=mp4]+bestaudio/best[height<=480]"
        elif quality == "360p":
            format_str = "bestvideo[height<=360][ext=mp4]+bestaudio/best[height<=360]"

        opts.update(
            {
                "format": format_str,
                "outtmpl": str(dest_path.with_suffix("")),
                "merge_output_format": "mp4",
                "noplaylist": True,
            }
        )

        written_ref: list[int] = [0]

        def _progress_hook(d: dict[str, Any]) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadError("Cancelled by user")
            if d.get("status") == "downloading":
                written_ref[0] = int(d.get("downloaded_bytes") or 0)

        opts["progress_hooks"] = [_progress_hook]

        try:
            with self._ydl_factory(opts) as ydl:
                ydl.download([tweet_url])
        except DownloadError as exc:
            msg = str(exc).lower()
            if "login" in msg or "authenticate" in msg or "403" in msg:
                raise LoginRequiredError(
                    "Twitter requires a logged-in session to download this video. "
                    "Run `ynk login --platform twitter --from-browser auto`."
                ) from exc
            if "not found" in msg or "404" in msg:
                raise NotFoundError(f"Tweet video not found: {tweet_url}") from exc
            raise AdapterError(f"Twitter download failed: {exc}") from exc

        return written_ref[0]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _base_ydl_opts(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "logger": _SilentLogger(),
            "socket_timeout": 30,
        }
        if self._cookie_file is not None and self._cookie_file.exists():
            opts["cookiefile"] = str(self._cookie_file)
        return opts

    def _yt_dlp_info(self, url: str) -> dict[str, Any] | None:
        opts = self._base_ydl_opts()
        opts["noplaylist"] = True
        try:
            with self._ydl_factory(opts) as ydl:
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
        payload = {"username": username, "cookies": cookies}
        target_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(target_file, 0o600)
        self._username = username
        self._cookie_file = self._write_netscape_cookies(cookies)

    def _write_netscape_cookies(self, cookies: dict[str, str]) -> Path:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".txt",
            prefix="ynk_twitter_cookies_",
            delete=False,
            encoding="utf-8",
        ) as tmp:
            tmp.write("# Netscape HTTP Cookie File\n")
            for name, value in cookies.items():
                for domain in (".x.com", ".twitter.com"):
                    tmp.write(f"{domain}\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n")
            cookie_path = Path(tmp.name)
        with contextlib.suppress(OSError):
            os.chmod(cookie_path, 0o600)
        return cookie_path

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
            continue  # audio-only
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
