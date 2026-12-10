from __future__ import annotations

import contextlib
import html
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from ynk.config import get_threads_session_file
from ynk.core.adapter import (
    AdapterError,
    AuthenticationError,
    LoginRequiredError,
    NotFoundError,
    PrivateProfileError,
    ProfileNotFoundError,
    RateLimitError,
)
from ynk.core.models import MediaItem, ProfileInfo, Source, VideoVariant

logger = logging.getLogger("ynk.threads_adapter")

THREADS_BASE_URL = "https://www.threads.com"
THREADS_APP_ID = "238260118697367"

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}

_JSON_SCRIPT_RE = re.compile(
    r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_META_TAG_RE = re.compile(r"<meta\s+[^>]*>", re.IGNORECASE)
_META_ATTR_RE = re.compile(r'([a-zA-Z0-9_:-]+)\s*=\s*["\']([^"\']*)["\']')
_LSD_TOKEN_RE = re.compile(r'"LSD"\s*,\s*\[\]\s*,\s*\{\s*"token"\s*:\s*"([^"]+)"')
_NOT_FOUND_MARKERS = (
    "sorry, this page isn't available",
    "page not found",
    "this page is not available",
)
_LOGIN_WALL_MARKERS = (
    "log in to threads",
    "sign in to threads",
)


class ThreadsAdapter:
    def __init__(
        self,
        session_username: str | None = None,
        *,
        http_session: requests.Session | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._session = http_session or requests.Session()
        self._session.headers.update(_DEFAULT_HEADERS)
        self._timeout = timeout
        self._username: str | None = None
        if session_username:
            self.load_session(session_username)

    def get_logged_in_user(self) -> str | None:
        return self._username

    def load_session(self, username: str, session_file: Path | None = None) -> bool:
        clean = username.strip().lstrip("@").lower()
        target_file = session_file or get_threads_session_file(clean)
        if not target_file.exists():
            return False
        try:
            payload = json.loads(target_file.read_text(encoding="utf-8"))
            cookies = payload.get("cookies") if isinstance(payload, dict) else None
            if not isinstance(cookies, dict) or not cookies:
                return False
            self._apply_cookies({str(k): str(v) for k, v in cookies.items()})
            self._username = clean
            return True
        except Exception as exc:
            logger.warning("Failed to load Threads session for %s: %s", clean, exc)
            return False

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        clean_cookies = {str(k): str(v) for k, v in cookies.items() if k and v is not None}
        if not clean_cookies.get("sessionid") or not clean_cookies.get("csrftoken"):
            raise AuthenticationError(
                "Browser cookies are missing an active Threads session "
                "(`sessionid` / `csrftoken`)."
            )
        clean_hint = (username or "").strip().lstrip("@").lower()
        resolved = clean_hint or self._verify_cookies(clean_cookies)
        if not resolved:
            resolved = clean_cookies.get("ds_user_id") or "threads-user"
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
                session_file = get_threads_session_file(clean)
        if session_file is not None and session_file.exists():
            session_file.unlink()
        self._username = None
        self._session.cookies.clear()

    def get_profile(self, username: str) -> ProfileInfo:
        clean = username.strip().lstrip("@").lower()
        html_text = self._fetch_html(f"{THREADS_BASE_URL}/@{clean}")
        payloads = _extract_json_scripts(html_text)
        profile = _extract_profile_from_payloads(payloads, clean)
        if profile is None:
            meta = _extract_meta_tags(html_text)
            og_title = meta.get("og:title", "")
            if _looks_not_found(html_text) or not og_title:
                raise ProfileNotFoundError(f"Threads profile '@{clean}' not found.")
            full_name = og_title.split("(@")[0].strip() if "(@" in og_title else og_title
            profile = ProfileInfo(
                username=clean,
                full_name=full_name,
                profile_pic_url=meta.get("og:image") or None,
                media_count=0,
                is_private=False,
                followed_by_viewer=False,
                platform="threads",
            )
        if profile.is_private and not profile.followed_by_viewer and not self._username:
            raise PrivateProfileError(
                f"Threads profile '@{clean}' is private. Log in with "
                "`ynk login --platform threads --from-browser auto` to continue."
            )
        return profile

    def iter_profile_media(
        self,
        username: str,
        sources: Iterable[Source] | None = None,
    ) -> Iterator[MediaItem]:
        del sources
        clean = username.strip().lstrip("@").lower()
        html_text = self._fetch_html(f"{THREADS_BASE_URL}/@{clean}")
        payloads = _extract_json_scripts(html_text)
        profile = _extract_profile_from_payloads(payloads, clean)
        if (
            profile is not None
            and profile.is_private
            and not profile.followed_by_viewer
            and not self._username
        ):
            raise PrivateProfileError(
                f"Threads profile '@{clean}' is private. Log in with "
                "`ynk login --platform threads --from-browser auto` to continue."
            )

        posts = _extract_posts_from_payloads(payloads)
        seen: set[tuple[str, int]] = set()
        for post in posts:
            owner = _extract_post_username(post) or clean
            if owner != clean:
                continue
            for item in _media_items_from_post(post, fallback_username=clean):
                key = (item.shortcode, item.slide)
                if key in seen:
                    continue
                seen.add(key)
                yield item

    def get_post_media(self, shortcode: str, username: str | None = None) -> list[MediaItem]:
        code = shortcode.strip()
        url = (
            f"{THREADS_BASE_URL}/@{username.strip().lstrip('@').lower()}/post/{code}"
            if username
            else f"{THREADS_BASE_URL}/t/{code}"
        )
        html_text = self._fetch_html(url)
        payloads = _extract_json_scripts(html_text)
        posts = _extract_posts_from_payloads(payloads)

        matching = [post for post in posts if str(post.get("code") or "") == code]
        ordered = matching if matching else posts[:1]
        items: list[MediaItem] = []
        seen: set[tuple[str, int]] = set()
        for post in ordered:
            for item in _media_items_from_post(
                post,
                fallback_username=(username or "threads").lstrip("@").lower(),
                fallback_shortcode=code,
            ):
                key = (item.shortcode, item.slide)
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)

        if items:
            return items

        og_item = _media_item_from_og_meta(html_text, code, username)
        if og_item is not None:
            return [og_item]

        if _looks_not_found(html_text):
            raise NotFoundError(f"Threads post '{code}' not found.")
        return []

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        try:
            response = self._session.get(url, stream=True, timeout=max(self._timeout, 60.0))
            if response.status_code == 429:
                raise RateLimitError("Threads returned HTTP 429 (rate limited).")
            if response.status_code == 401:
                raise LoginRequiredError("Threads returned HTTP 401 (login required).")
            if response.status_code == 404:
                raise NotFoundError("Threads media asset returned HTTP 404.")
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
            raise AdapterError(f"Threads download failed: {exc}") from exc

    def _apply_cookies(self, cookies: dict[str, str]) -> None:
        self._session.cookies.clear()
        for domain in (".threads.com", ".threads.net"):
            for name, value in cookies.items():
                self._session.cookies.set(name, value, domain=domain, path="/")

    def _save_session(
        self,
        username: str,
        cookies: dict[str, str],
        session_file: Path | None = None,
    ) -> None:
        target_file = session_file or get_threads_session_file(username)
        target_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"username": username, "cookies": cookies}
        target_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(target_file, 0o600)
        self._username = username

    def _verify_cookies(self, cookies: dict[str, str]) -> str | None:
        probe = requests.Session()
        probe.headers.update(_DEFAULT_HEADERS)
        for domain in (".threads.com", ".threads.net"):
            for name, value in cookies.items():
                probe.cookies.set(name, value, domain=domain, path="/")
        try:
            resp = probe.get(f"{THREADS_BASE_URL}/", timeout=15.0, allow_redirects=True)
            if resp.status_code in (401, 403):
                raise AuthenticationError(
                    "Threads rejected the imported browser session (expired or logged out)."
                )
            text = resp.text or ""
            match = re.search(
                r'"viewer"\s*:\s*\{[^}]*"username"\s*:\s*"([A-Za-z0-9._]{1,30})"',
                text,
            )
            if match:
                return match.group(1).lower()
            user_match = re.search(
                r'"username"\s*:\s*"([A-Za-z0-9._]{1,30})"[^}]*"is_logged_in"\s*:\s*true',
                text,
            )
            if user_match:
                return user_match.group(1).lower()
        except AdapterError:
            raise
        except requests.RequestException:
            return None
        return None

    def _fetch_html(self, url: str) -> str:
        try:
            response = self._session.get(url, timeout=self._timeout, allow_redirects=True)
        except requests.RequestException as exc:
            raise AdapterError(f"Could not reach Threads ({url}): {exc}") from exc

        if response.status_code == 429:
            raise RateLimitError(
                "Threads is rate-limiting requests. Wait a few minutes or import a browser session."
            )
        if response.status_code == 401:
            raise LoginRequiredError(
                "Threads requires login for this request. "
                "Run `ynk login --platform threads --from-browser auto`."
            )
        if response.status_code == 404:
            raise ProfileNotFoundError("Profile or post not found on Threads.")
        if response.status_code >= 400:
            raise AdapterError(f"Threads returned HTTP {response.status_code} for {url}.")

        text = response.text or ""
        if _looks_not_found(text):
            raise ProfileNotFoundError("Profile or post not found on Threads.")
        if _looks_login_wall(text) and not _extract_json_scripts(text):
            raise LoginRequiredError(
                "Threads requires login for this page. "
                "Run `ynk login --platform threads --from-browser auto`."
            )
        return text


def _looks_not_found(html_text: str) -> bool:
    lower = html_text[:6000].lower()
    return any(marker in lower for marker in _NOT_FOUND_MARKERS)


def _looks_login_wall(html_text: str) -> bool:
    lower = html_text[:6000].lower()
    return any(marker in lower for marker in _LOGIN_WALL_MARKERS)


def _extract_lsd_token(html_text: str) -> str | None:
    match = _LSD_TOKEN_RE.search(html_text)
    return match.group(1) if match else None


def _extract_json_scripts(html_text: str) -> list[Any]:
    payloads: list[Any] = []
    for match in _JSON_SCRIPT_RE.finditer(html_text):
        raw = match.group(1).strip()
        if not raw or not (raw.startswith("{") or raw.startswith("[")):
            continue
        try:
            payloads.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return payloads


def _extract_meta_tags(html_text: str) -> dict[str, str]:
    tags: dict[str, str] = {}
    for match in _META_TAG_RE.finditer(html_text):
        attrs = {k.lower(): html.unescape(v) for k, v in _META_ATTR_RE.findall(match.group(0))}
        key = attrs.get("property") or attrs.get("name")
        content = attrs.get("content")
        if key and content:
            tags[key.lower()] = content
    return tags


def _walk_dicts(node: Any) -> Iterator[dict[str, Any]]:
    stack: list[Any] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            yield current
            for value in current.values():
                if isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(current, list):
            for value in reversed(current):
                if isinstance(value, (dict, list)):
                    stack.append(value)


def _extract_profile_from_payloads(payloads: list[Any], username: str) -> ProfileInfo | None:
    target = username.lower()
    best: ProfileInfo | None = None
    for payload in payloads:
        for obj in _walk_dicts(payload):
            raw_username = obj.get("username")
            if not isinstance(raw_username, str) or raw_username.lower() != target:
                continue
            if not any(
                k in obj
                for k in ("full_name", "profile_pic_url", "is_private", "follower_count", "pk")
            ):
                continue
            is_private = bool(obj.get("is_private") or obj.get("text_post_app_is_private"))
            friendship = obj.get("friendship_status")
            followed = (
                bool(friendship.get("following")) if isinstance(friendship, dict) else False
            )
            media_count_raw = obj.get("media_count") or obj.get("text_post_app_media_count") or 0
            try:
                media_count = int(media_count_raw)
            except (TypeError, ValueError):
                media_count = 0
            pic = obj.get("hd_profile_pic_url_info", {})
            pic_url = (
                str(pic.get("url"))
                if isinstance(pic, dict) and pic.get("url")
                else (str(obj["profile_pic_url"]) if obj.get("profile_pic_url") else None)
            )
            candidate = ProfileInfo(
                username=raw_username.lower(),
                full_name=str(obj.get("full_name") or ""),
                profile_pic_url=pic_url,
                media_count=media_count,
                is_private=is_private,
                followed_by_viewer=followed,
                platform="threads",
            )
            if best is None or (candidate.full_name and not best.full_name):
                best = candidate
    return best


def _extract_posts_from_payloads(payloads: list[Any]) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for payload in payloads:
        for obj in _walk_dicts(payload):
            candidate = obj.get("post") if isinstance(obj.get("post"), dict) else obj
            if not isinstance(candidate, dict):
                continue
            code = candidate.get("code")
            if not isinstance(code, str) or not code:
                continue
            if not (candidate.get("video_versions") or candidate.get("carousel_media")):
                continue
            if code in seen_codes:
                continue
            seen_codes.add(code)
            posts.append(candidate)
    return posts


def _extract_post_username(post: dict[str, Any]) -> str | None:
    user = post.get("user")
    if isinstance(user, dict) and isinstance(user.get("username"), str):
        return user["username"].strip().lstrip("@").lower()
    return None


def _extract_variants(media: dict[str, Any]) -> list[VideoVariant]:
    raw_versions = media.get("video_versions")
    if not isinstance(raw_versions, list):
        return []
    variants: list[VideoVariant] = []
    seen_urls: set[str] = set()
    for entry in raw_versions:
        if not isinstance(entry, dict) or not entry.get("url"):
            continue
        url = str(entry["url"])
        if url in seen_urls:
            continue
        seen_urls.add(url)
        width = _to_int(entry.get("width"))
        height = _to_int(entry.get("height"))
        variants.append(VideoVariant(url=url, width=width, height=height))
    variants.sort(key=lambda v: (v.width or 0) * (v.height or 0), reverse=True)
    return variants


def _extract_thumbnail(media: dict[str, Any]) -> str | None:
    img = media.get("image_versions2")
    if isinstance(img, dict):
        candidates = img.get("candidates")
        if isinstance(candidates, list) and candidates:
            valid = [c for c in candidates if isinstance(c, dict) and c.get("url")]
            if valid:
                valid.sort(
                    key=lambda c: (_to_int(c.get("width")) or 0) * (_to_int(c.get("height")) or 0),
                    reverse=True,
                )
                return str(valid[0]["url"])
    return None


def _extract_caption(post: dict[str, Any]) -> str:
    caption = post.get("caption")
    if isinstance(caption, dict) and caption.get("text") is not None:
        return str(caption["text"])
    if isinstance(caption, str):
        return caption
    return ""


def _extract_taken_at(post: dict[str, Any]) -> datetime:
    raw = post.get("taken_at")
    if isinstance(raw, (int, float)) and raw > 0:
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    return datetime.now(timezone.utc)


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


def _media_items_from_post(
    post: dict[str, Any],
    *,
    fallback_username: str,
    fallback_shortcode: str | None = None,
) -> list[MediaItem]:
    shortcode = str(post.get("code") or fallback_shortcode or "")
    if not shortcode:
        return []
    owner = _extract_post_username(post) or fallback_username
    taken_at = _extract_taken_at(post)
    caption = _extract_caption(post)
    likes = _to_int(post.get("like_count"))
    post_url = f"{THREADS_BASE_URL}/@{owner}/post/{shortcode}"

    carousel = post.get("carousel_media")
    if isinstance(carousel, list) and carousel:
        items: list[MediaItem] = []
        for idx, slide_node in enumerate(carousel, start=1):
            if not isinstance(slide_node, dict):
                continue
            variants = _extract_variants(slide_node)
            if not variants:
                continue
            primary = variants[0]
            width = _to_int(slide_node.get("original_width")) or primary.width
            height = _to_int(slide_node.get("original_height")) or primary.height
            items.append(
                MediaItem(
                    shortcode=shortcode,
                    slide=idx,
                    username=owner,
                    source=Source.THREADS,
                    video_url=primary.url,
                    thumbnail_url=_extract_thumbnail(slide_node),
                    taken_at=taken_at,
                    duration=_to_float(slide_node.get("video_duration")),
                    caption=caption,
                    likes=likes,
                    views=None,
                    post_url=post_url,
                    is_carousel=True,
                    width=width,
                    height=height,
                    variants=variants,
                    platform="threads",
                )
            )
        return items

    variants = _extract_variants(post)
    if not variants:
        return []
    primary = variants[0]
    width = _to_int(post.get("original_width")) or primary.width
    height = _to_int(post.get("original_height")) or primary.height
    return [
        MediaItem(
            shortcode=shortcode,
            slide=0,
            username=owner,
            source=Source.THREADS,
            video_url=primary.url,
            thumbnail_url=_extract_thumbnail(post),
            taken_at=taken_at,
            duration=_to_float(post.get("video_duration")),
            caption=caption,
            likes=likes,
            views=None,
            post_url=post_url,
            is_carousel=False,
            width=width,
            height=height,
            variants=variants,
            platform="threads",
        )
    ]


def _media_item_from_og_meta(
    html_text: str,
    shortcode: str,
    username: str | None,
) -> MediaItem | None:
    meta = _extract_meta_tags(html_text)
    video_url = meta.get("og:video:secure_url") or meta.get("og:video")
    if not video_url:
        return None
    owner = (username or "").strip().lstrip("@").lower()
    if not owner:
        title = meta.get("og:title", "")
        handle_match = re.search(r"@([A-Za-z0-9._]{1,30})", title)
        owner = handle_match.group(1).lower() if handle_match else "threads"
    width = _to_int(meta.get("og:video:width"))
    height = _to_int(meta.get("og:video:height"))
    post_url = f"{THREADS_BASE_URL}/@{owner}/post/{shortcode}"
    return MediaItem(
        shortcode=shortcode,
        slide=0,
        username=owner,
        source=Source.THREADS,
        video_url=video_url,
        thumbnail_url=meta.get("og:image") or None,
        taken_at=datetime.now(timezone.utc),
        duration=None,
        caption=meta.get("og:description", ""),
        likes=None,
        views=None,
        post_url=post_url,
        is_carousel=False,
        width=width,
        height=height,
        variants=[VideoVariant(url=video_url, width=width, height=height)],
        platform="threads",
    )
