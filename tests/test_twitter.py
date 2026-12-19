"""Tests for Twitter/X adapter, resolver, download engine, and extension support."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from ynk.config import Settings
from ynk.core.adapter import (
    LoginRequiredError,
    NotFoundError,
    ProfileNotFoundError,
    RateLimitError,
)
from ynk.core.archive import Archive
from ynk.core.browser_session import extract_twitter_cookies
from ynk.core.downloader import DownloadEngine
from ynk.core.models import (
    DownloadOptions,
    MediaItem,
    ProfileInfo,
    Source,
    Target,
    VideoVariant,
)
from ynk.core.ratelimit import RateLimiter
from ynk.core.resolver import ResolveError, resolve_many, resolve_one
from ynk.core.twitter_adapter import TwitterAdapter
from ynk.tests.fixtures.fake_adapter import FakeAdapter
from ynk.web.server import create_app

# ---------------------------------------------------------------------------
# Minimal yt-dlp double
# ---------------------------------------------------------------------------


class _FakeYdl:
    def __init__(self, opts: dict[str, Any], responses: dict[str, Any]) -> None:
        self.opts = opts
        self.responses = responses

    def __enter__(self) -> _FakeYdl:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def extract_info(self, url: str, download: bool = False) -> Any:
        del download
        value = self.responses.get(url)
        if isinstance(value, Exception):
            raise value
        return value

    def download(self, urls: list[str]) -> int:
        del urls
        dest = Path(str(self.opts["outtmpl"]))
        dest.write_bytes(b"FAKE_TWEET_VIDEO")
        for hook in self.opts.get("progress_hooks", []):
            hook({"status": "downloading", "downloaded_bytes": 16, "total_bytes": 16})
        return 0


# ---------------------------------------------------------------------------
# Fake adapter for DownloadEngine tests
# ---------------------------------------------------------------------------


class _FakeTwitterAdapter:
    def __init__(self) -> None:
        self.logged_in_user: str | None = None
        self._profiles: dict[str, ProfileInfo] = {
            "elonmusk": ProfileInfo(
                username="elonmusk",
                full_name="Elon Musk",
                media_count=0,
                platform="twitter",
            )
        }
        self._items: dict[str, list[MediaItem]] = {
            "1234567890123456789": [
                MediaItem(
                    shortcode="1234567890123456789",
                    slide=0,
                    username="elonmusk",
                    source=Source.TWITTER,
                    video_url="https://video.twimg.com/ext_tw_video/sample.mp4",
                    thumbnail_url="https://pbs.twimg.com/ext_tw_video_thumb/sample/pu/img/sample.jpg",
                    taken_at=datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc),
                    duration=15.0,
                    caption="Sample tweet with video",
                    likes=1000,
                    views=50000,
                    post_url="https://x.com/elonmusk/status/1234567890123456789",
                    width=1280,
                    height=720,
                    variants=[
                        VideoVariant(
                            url="https://video.twimg.com/ext_tw_video/sample.mp4",
                            width=1280,
                            height=720,
                        )
                    ],
                    platform="twitter",
                )
            ]
        }

    def get_logged_in_user(self) -> str | None:
        return self.logged_in_user

    def import_cookies(
        self,
        cookies: dict[str, str],
        username: str | None = None,
        session_file: Path | None = None,
    ) -> str:
        del cookies, session_file
        self.logged_in_user = (username or "tw_demo").lower()
        return self.logged_in_user

    def logout(self, target: str | Path | None = None) -> None:
        del target
        self.logged_in_user = None

    def get_profile(self, username: str) -> ProfileInfo:
        clean = username.strip().lstrip("@").lower()
        if clean not in self._profiles:
            raise ProfileNotFoundError(f"Twitter profile '@{clean}' not found.")
        return self._profiles[clean]

    def iter_profile_media(self, username: str, sources: Any = None) -> Any:
        del sources
        clean = username.strip().lstrip("@").lower()
        for items in self._items.values():
            for item in items:
                if item.username == clean:
                    yield item

    def get_post_media(self, tweet_id: str, username: str | None = None) -> list[MediaItem]:
        del username
        return list(self._items.get(tweet_id.strip(), []))

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Any = None,
        cancel_event: Any = None,
    ) -> int:
        del url, cancel_event
        data = b"FAKE_TWEET_VIDEO"
        dest_path.write_bytes(data)
        if on_progress is not None:
            on_progress(len(data), len(data))
        return len(data)


# ---------------------------------------------------------------------------
# Resolver tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://x.com/elonmusk/status/1234567890123456789",
            Target(
                kind="post",
                value="1234567890123456789",
                platform="twitter",
                username="elonmusk",
            ),
        ),
        (
            "https://twitter.com/elonmusk/status/1234567890123456789",
            Target(
                kind="post",
                value="1234567890123456789",
                platform="twitter",
                username="elonmusk",
            ),
        ),
        (
            "https://www.x.com/elonmusk/status/1234567890123456789",
            Target(
                kind="post",
                value="1234567890123456789",
                platform="twitter",
                username="elonmusk",
            ),
        ),
        (
            "x.com/elonmusk/status/1234567890123456789",
            Target(
                kind="post",
                value="1234567890123456789",
                platform="twitter",
                username="elonmusk",
            ),
        ),
        (
            "https://x.com/i/web/status/1234567890123456789",
            Target(kind="post", value="1234567890123456789", platform="twitter"),
        ),
        (
            "https://x.com/elonmusk",
            Target(kind="profile", value="elonmusk", platform="twitter"),
        ),
        (
            "twitter:elonmusk",
            Target(kind="profile", value="elonmusk", platform="twitter"),
        ),
        (
            "twitter:@elonmusk",
            Target(kind="profile", value="elonmusk", platform="twitter"),
        ),
        (
            "x:elonmusk",
            Target(kind="profile", value="elonmusk", platform="twitter"),
        ),
    ],
)
def test_resolve_twitter_targets(raw: str, expected: Target) -> None:
    assert resolve_one(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "https://x.com/",
        "https://x.com/login",
        "https://x.com/settings",
        "https://x.com/home",
        "https://x.com/i/web/status/short",   # tweet ID too short
        "twitter:",
    ],
)
def test_resolve_twitter_invalid(bad: str) -> None:
    with pytest.raises(ResolveError):
        resolve_one(bad)


def test_resolve_many_includes_twitter() -> None:
    targets = resolve_many("mkbhd threads:@mkbhd youtube:@mkbhd twitter:elonmusk")
    platforms = [t.platform for t in targets]
    assert platforms == ["instagram", "threads", "youtube", "twitter"]


# ---------------------------------------------------------------------------
# Adapter unit tests (using yt-dlp double)
# ---------------------------------------------------------------------------


def test_twitter_adapter_post_media_and_errors(tmp_path: Path) -> None:
    tweet_id = "1234567890123456789"
    tweet_url = f"https://x.com/elonmusk/status/{tweet_id}"

    responses: dict[str, Any] = {
        tweet_url: {
            "id": tweet_id,
            "title": "Sample tweet with video",
            "uploader_id": "elonmusk",
            "timestamp": 1748779200,
            "duration": 15.0,
            "like_count": 1000,
            "view_count": 50000,
            "thumbnail": "https://pbs.twimg.com/sample.jpg",
            "webpage_url": tweet_url,
            "formats": [
                {
                    "url": "https://video.twimg.com/720.mp4",
                    "vcodec": "h264",
                    "width": 1280,
                    "height": 720,
                },
                {
                    "url": "https://video.twimg.com/360.mp4",
                    "vcodec": "h264",
                    "width": 640,
                    "height": 360,
                },
            ],
        },
        "https://x.com/elonmusk/status/9999999999999999999": RuntimeError(
            "This Tweet is not available"
        ),
        "https://x.com/elonmusk/status/8888888888888888888": RuntimeError(
            "Login required to view this content"
        ),
        "https://x.com/elonmusk/status/7777777777777777777": RuntimeError(
            "HTTP Error 429: Too Many Requests"
        ),
    }

    adapter = TwitterAdapter(ydl_factory=lambda opts: _FakeYdl(opts, responses))

    items = adapter.get_post_media(tweet_id, username="elonmusk")
    assert len(items) == 1
    item = items[0]
    assert item.shortcode == tweet_id
    assert item.username == "elonmusk"
    assert item.source == Source.TWITTER
    assert item.platform == "twitter"
    assert item.width == 1280
    assert item.height == 720
    assert len(item.variants) == 2
    # best variant should be first (highest resolution)
    assert item.variants[0].height == 720
    assert item.likes == 1000
    assert item.views == 50000

    with pytest.raises(NotFoundError):
        adapter.get_post_media("9999999999999999999", username="elonmusk")
    with pytest.raises(LoginRequiredError):
        adapter.get_post_media("8888888888888888888", username="elonmusk")
    with pytest.raises(RateLimitError):
        adapter.get_post_media("7777777777777777777", username="elonmusk")


def test_twitter_adapter_session_persistence(tmp_path: Path) -> None:
    session_file = tmp_path / "twitter-session-tester.json"
    adapter = TwitterAdapter()
    resolved = adapter.import_cookies(
        {"auth_token": "tok123", "ct0": "csrf456", "other": "val"},
        username="tester",
        session_file=session_file,
    )
    assert resolved == "tester"
    assert session_file.exists()
    payload = json.loads(session_file.read_text(encoding="utf-8"))
    assert payload["username"] == "tester"
    assert payload["cookies"]["auth_token"] == "tok123"

    reloaded = TwitterAdapter()
    assert reloaded.load_session("tester", session_file=session_file) is True
    assert reloaded.get_logged_in_user() == "tester"
    reloaded.logout(session_file)
    assert not session_file.exists()
    assert reloaded.get_logged_in_user() is None


def test_twitter_adapter_import_cookies_missing_keys() -> None:
    from ynk.core.adapter import AuthenticationError

    adapter = TwitterAdapter()
    with pytest.raises(AuthenticationError, match="auth_token"):
        adapter.import_cookies({"ct0": "only_csrf"})


# ---------------------------------------------------------------------------
# Cookie extraction
# ---------------------------------------------------------------------------


def test_twitter_cookie_extraction_from_file(tmp_path: Path) -> None:
    import time

    future = int(time.time()) + 3600
    cookie_txt = tmp_path / "tw_cookies.txt"
    cookie_txt.write_text(
        "\n".join(
            [
                "# Netscape HTTP Cookie File",
                f".x.com\tTRUE\t/\tTRUE\t{future}\tauth_token\ttok-abc",
                f".x.com\tTRUE\t/\tTRUE\t{future}\tct0\tcsrf-xyz",
            ]
        ),
        encoding="utf-8",
    )
    source, cookies = extract_twitter_cookies(cookie_file=cookie_txt)
    assert source == "cookies-file"
    assert cookies["auth_token"] == "tok-abc"
    assert cookies["ct0"] == "csrf-xyz"


# ---------------------------------------------------------------------------
# DownloadEngine integration
# ---------------------------------------------------------------------------


def test_download_engine_supports_twitter(tmp_path: Path) -> None:
    fake_ig = FakeAdapter()
    fake_tw = _FakeTwitterAdapter()
    archive = Archive(tmp_path / "ynk.db")
    settings = Settings(
        output_dir=tmp_path / "downloads",
        request_delay_min=0.5,
        request_delay_max=0.5,
    )
    engine = DownloadEngine(
        fake_ig,
        archive,
        settings,
        twitter_adapter=fake_tw,
        rate_limiter=RateLimiter(0.0, 0.0),
    )
    summary = engine.run(
        [Target(kind="post", value="1234567890123456789", platform="twitter", username="elonmusk")],
        DownloadOptions(metadata=True),
    )
    assert summary.downloaded == 1
    assert summary.failed == 0

    saved = (
        tmp_path
        / "downloads"
        / "elonmusk"
        / "twitter"
        / "2026-06-01_120000_1234567890123456789.mp4"
    )
    assert saved.is_file()
    meta = json.loads(saved.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["platform"] == "twitter"
    assert meta["source"] == "twitter"
    assert archive.list_downloaded_profile_targets() == [("twitter", "elonmusk")]
    archive.close()


def test_download_engine_twitter_profile(tmp_path: Path) -> None:
    fake_ig = FakeAdapter()
    fake_tw = _FakeTwitterAdapter()
    archive = Archive(tmp_path / "ynk.db")
    settings = Settings(
        output_dir=tmp_path / "downloads",
        request_delay_min=0.5,
        request_delay_max=0.5,
    )
    engine = DownloadEngine(
        fake_ig,
        archive,
        settings,
        twitter_adapter=fake_tw,
        rate_limiter=RateLimiter(0.0, 0.0),
    )
    summary = engine.run(
        [Target(kind="profile", value="elonmusk", platform="twitter")],
        DownloadOptions(),
    )
    assert summary.downloaded >= 1
    assert summary.failed == 0
    archive.close()


# ---------------------------------------------------------------------------
# Web API integration
# ---------------------------------------------------------------------------


def test_web_api_supports_twitter(tmp_path: Path) -> None:

    fake_ig = FakeAdapter()
    fake_tw = _FakeTwitterAdapter()
    settings = Settings(output_dir=tmp_path / "downloads")
    app = create_app(
        adapter=fake_ig,
        twitter_adapter=fake_tw,
        archive=Archive(tmp_path / "api.db"),
        settings=settings,
        csrf_token="tok-tw",
    )
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert "twitter" in health["platforms"]

        preview = client.post(
            "/api/preview",
            json={"inputs": "https://x.com/elonmusk/status/1234567890123456789"},
            headers={"X-YNK-Token": "tok-tw"},
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["targets"][0]["target"]["platform"] == "twitter"
        assert body["targets"][0]["total_videos"] == 1


# ---------------------------------------------------------------------------
# Extension / frontend tests
# ---------------------------------------------------------------------------


def test_extension_manifests_support_twitter() -> None:
    root = Path(__file__).resolve().parent.parent / "extension"
    for manifest_name in ("manifest.json", "manifest.firefox.json"):
        data = json.loads((root / manifest_name).read_text(encoding="utf-8"))
        matches = data["content_scripts"][0]["matches"]
        assert "https://x.com/*" in matches
        assert "https://twitter.com/*" in matches
        assert "https://x.com/*" in data["host_permissions"]
        assert "https://twitter.com/*" in data["host_permissions"]


def test_target_js_parses_twitter_urls() -> None:
    root = Path(__file__).resolve().parent.parent / "extension"
    js_check = (
        "const t = require('./extension/lib/target.js');"
        # tweet with username
        "const a = t.parseSupportedUrl('https://x.com/elonmusk/status/1234567890123456789');"
        # tweet via twitter.com
        "const b = t.parseSupportedUrl('https://twitter.com/elonmusk/status/1234567890123456789');"
        # /i/web/status/ path
        "const c = t.parseSupportedUrl('https://x.com/i/web/status/1234567890123456789');"
        # profile page
        "const d = t.parseSupportedUrl('https://x.com/elonmusk');"
        # non-twitter URL should still parse as instagram/etc
        "const e = t.parseSupportedUrl('https://www.instagram.com/p/ABCDE12345/');"
        "const f = t.parseSupportedUrl('https://x.com/login');"
        "console.log(JSON.stringify({a, b, c, d, e, f}));"
    )
    proc = subprocess.run(
        ["node", "-e", js_check],
        cwd=root.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)

    assert parsed["a"]["platform"] == "twitter"
    assert parsed["a"]["kind"] == "post"
    assert parsed["a"]["value"] == "1234567890123456789"
    assert parsed["a"]["buttonLabel"] == "Download tweet video"

    assert parsed["b"]["platform"] == "twitter"
    assert parsed["b"]["value"] == "1234567890123456789"

    assert parsed["c"]["platform"] == "twitter"
    assert parsed["c"]["kind"] == "post"
    assert parsed["c"]["value"] == "1234567890123456789"

    assert parsed["d"]["platform"] == "twitter"
    assert parsed["d"]["kind"] == "profile"
    assert parsed["d"]["value"] == "elonmusk"

    assert parsed["e"] is not None  # instagram still works
    assert parsed["e"]["kind"] == "post"

    assert parsed["f"] is None  # reserved path → null
