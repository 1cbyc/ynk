from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from ynk.core.adapter import (
    LoginRequiredError,
    NotFoundError,
    PrivateProfileError,
    TwoFactorRequiredError,
)
from ynk.core.models import MediaItem, ProfileInfo, Source


class FakeAdapter:
    """In-memory fake InstagramAdapter for unit and API tests."""

    def __init__(self, profile_items: dict[str, list[MediaItem]] | None = None) -> None:
        self.logged_in: bool = False
        self.username: str | None = None
        self.profiles: dict[str, ProfileInfo] = {}
        self.profile_media: dict[str, list[MediaItem]] = {}
        if profile_items:
            for uname, items in profile_items.items():
                self.profile_media[uname] = list(items)
                self.profiles[uname] = ProfileInfo(
                    username=uname,
                    full_name=uname.title(),
                    media_count=len(items),
                )
        self.post_media: dict[str, list[MediaItem]] = {}
        self.fail_urls: dict[str, list[Exception]] = {}
        self.payloads: dict[str, bytes] = {}
        self.require_2fa: bool = False
        self.valid_2fa_code: str = "123456"
        self.download_calls: list[str] = []

    def get_logged_in_user(self) -> str | None:
        return self.username if self.logged_in else None

    def is_logged_in(self) -> bool:
        return self.logged_in

    def logged_in_username(self) -> str | None:
        return self.username if self.logged_in else None

    def load_session(self, username: str, session_file: Path | None = None) -> None:
        if session_file is not None and not session_file.exists():
            raise LoginRequiredError("Missing session file")
        self.logged_in = True
        self.username = username

    def login(self, username: str, password: str, session_file: Path | None = None) -> None:
        if not password:
            raise LoginRequiredError("Invalid password")
        if self.require_2fa:
            raise TwoFactorRequiredError("2FA required")
        if session_file is not None:
            session_file.parent.mkdir(parents=True, exist_ok=True)
            session_file.write_text("fake-session", encoding="utf-8")
        self.logged_in = True
        self.username = username

    def complete_2fa(self, username: str, code: str, session_file: Path | None = None) -> None:
        if code != self.valid_2fa_code:
            raise LoginRequiredError("Invalid 2FA code")
        if session_file is not None:
            session_file.parent.mkdir(parents=True, exist_ok=True)
            session_file.write_text("fake-session", encoding="utf-8")
        self.logged_in = True
        self.username = username

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        if not cookies.get("sessionid") or not cookies.get("csrftoken"):
            raise LoginRequiredError("Missing required Instagram session cookies")
        raw_user = username or cookies.get("ds_user_id") or "browseruser"
        resolved = raw_user.strip().lstrip("@").lower()
        if session_file is not None:
            session_file.parent.mkdir(parents=True, exist_ok=True)
            session_file.write_text("fake-browser-session", encoding="utf-8")
        self.logged_in = True
        self.username = resolved
        return resolved

    def logout(self, session_file: Path | None = None) -> None:
        self.logged_in = False
        self.username = None
        if session_file is not None and session_file.exists():
            session_file.unlink()

    def get_profile(self, username: str) -> ProfileInfo:
        if username not in self.profiles:
            raise NotFoundError(f"Profile {username} not found")
        return self.profiles[username]

    def iter_profile_media(
        self,
        username: str,
        sources: set[Source],
    ) -> Iterator[MediaItem]:
        profile = self.get_profile(username)
        if profile.is_private and not profile.followed_by_viewer:
            raise PrivateProfileError(f"Profile @{username} is private")
        if (Source.STORIES in sources or Source.HIGHLIGHTS in sources) and not self.logged_in:
            raise LoginRequiredError("Login required for stories/highlights")
        for item in self.profile_media.get(username, []):
            if item.source in sources:
                yield item

    def get_post_media(self, shortcode: str) -> list[MediaItem]:
        if shortcode not in self.post_media:
            raise NotFoundError(f"Post {shortcode} not found")
        return list(self.post_media[shortcode])

    def download_stream(
        self,
        url: str,
        dest: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        self.download_calls.append(url)
        if url in self.fail_urls and self.fail_urls[url]:
            exc = self.fail_urls[url].pop(0)
            dest.write_bytes(b"partial")
            raise exc
        data = self.payloads.get(url, b"fake-mp4-bytes")
        dest.write_bytes(data)
        if on_progress is not None:
            on_progress(len(data), len(data))
        return len(data)
