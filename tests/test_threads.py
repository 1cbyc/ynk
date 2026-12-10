from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from ynk.config import Settings
from ynk.core.adapter import (
    LoginRequiredError,
    PrivateProfileError,
    ProfileNotFoundError,
    RateLimitError,
)
from ynk.core.archive import Archive
from ynk.core.browser_session import extract_threads_cookies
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
from ynk.core.threads_adapter import ThreadsAdapter
from ynk.tests.fixtures.fake_adapter import FakeAdapter
from ynk.web.hosted import IpRateLimiter
from ynk.web.server import create_app


class _StubResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        text: str = "",
        chunks: list[bytes] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.text = text
        self._chunks = chunks or []
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size: int = 65536) -> Any:
        del chunk_size
        yield from self._chunks


class _StubSession:
    def __init__(self, responses: dict[str, _StubResponse]) -> None:
        self._responses = responses
        self.headers: dict[str, str] = {}
        self.cookies = _StubCookies()
        self.requested_urls: list[str] = []

    def get(self, url: str, **_kwargs: Any) -> _StubResponse:
        self.requested_urls.append(url)
        if url in self._responses:
            return self._responses[url]
        return _StubResponse(status_code=404, text="Sorry, this page isn't available.")


class _StubCookies:
    def __init__(self) -> None:
        self._store: dict[tuple[str, str], str] = {}

    def set(self, name: str, value: str, domain: str = "", path: str = "/") -> None:
        del path
        self._store[(domain, name)] = value

    def clear(self) -> None:
        self._store.clear()


class _FakeThreadsAdapter:
    def __init__(self) -> None:
        self.logged_in_user: str | None = None
        self.profiles: dict[str, ProfileInfo] = {
            "zuck": ProfileInfo(
                username="zuck",
                full_name="Mark Zuckerberg",
                media_count=2,
                platform="threads",
            )
        }
        self.items: dict[str, list[MediaItem]] = {
            "THRD12345": [
                MediaItem(
                    shortcode="THRD12345",
                    slide=0,
                    username="zuck",
                    source=Source.THREADS,
                    video_url="https://cdn.threads.com/v/thrd12345_hd.mp4",
                    thumbnail_url="https://cdn.threads.com/t/thrd12345.jpg",
                    taken_at=datetime(2026, 2, 10, 12, 0, 0, tzinfo=timezone.utc),
                    duration=14.5,
                    caption="Launching new Threads features",
                    likes=900,
                    post_url="https://www.threads.com/@zuck/post/THRD12345",
                    width=1080,
                    height=1920,
                    variants=[
                        VideoVariant(
                            url="https://cdn.threads.com/v/thrd12345_hd.mp4",
                            width=1080,
                            height=1920,
                        ),
                        VideoVariant(
                            url="https://cdn.threads.com/v/thrd12345_720.mp4",
                            width=720,
                            height=1280,
                        ),
                    ],
                    platform="threads",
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
        self.logged_in_user = (username or "threads_demo").lower()
        return self.logged_in_user

    def logout(self, target: str | Path | None = None) -> None:
        del target
        self.logged_in_user = None

    def get_profile(self, username: str) -> ProfileInfo:
        if username not in self.profiles:
            raise ProfileNotFoundError(f"Threads profile '@{username}' not found.")
        return self.profiles[username]

    def iter_profile_media(
        self,
        username: str,
        sources: Any = None,
    ) -> Any:
        del sources
        for media_list in self.items.values():
            for item in media_list:
                if item.username == username:
                    yield item

    def get_post_media(self, shortcode: str, username: str | None = None) -> list[MediaItem]:
        del username
        return list(self.items.get(shortcode, []))

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Any = None,
        cancel_event: Any = None,
    ) -> int:
        del url, cancel_event
        data = b"FAKE_THREADS_MP4_STREAM"
        dest_path.write_bytes(data)
        if on_progress is not None:
            on_progress(len(data), len(data))
        return len(data)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://www.threads.com/@zuck/post/C9abcDEF123",
            Target(kind="post", value="C9abcDEF123", platform="threads", username="zuck"),
        ),
        (
            "https://threads.net/@NatGeo/post/D1xyz98765/?xmt=AQGz",
            Target(kind="post", value="D1xyz98765", platform="threads", username="natgeo"),
        ),
        (
            "https://www.threads.com/t/C9abcDEF123",
            Target(kind="post", value="C9abcDEF123", platform="threads"),
        ),
        (
            "threads.net/t/C9abcDEF123",
            Target(kind="post", value="C9abcDEF123", platform="threads"),
        ),
        (
            "https://www.threads.com/@zuck",
            Target(kind="profile", value="zuck", platform="threads"),
        ),
        (
            "https://www.threads.net/@zuck/media",
            Target(kind="profile", value="zuck", platform="threads"),
        ),
        (
            "threads.com/@mosseri",
            Target(kind="profile", value="mosseri", platform="threads"),
        ),
        (
            "threads:@zuck",
            Target(kind="profile", value="zuck", platform="threads"),
        ),
        (
            "threads:t/C9abcDEF123",
            Target(kind="post", value="C9abcDEF123", platform="threads"),
        ),
    ],
)
def test_resolve_threads_targets(raw: str, expected: Target) -> None:
    assert resolve_one(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "https://www.threads.com/",
        "https://www.threads.com/search",
        "https://www.threads.net/login",
        "https://www.threads.com/t/bad",
        "https://www.threads.com/@zuck/invalidtab",
        "threads:",
    ],
)
def test_resolve_threads_invalid(bad: str) -> None:
    with pytest.raises(ResolveError):
        resolve_one(bad)


def test_resolve_many_preserves_distinct_platforms() -> None:
    targets = resolve_many("zuck https://www.threads.com/@zuck threads:@zuck")
    assert len(targets) == 2
    assert targets[0] == Target(kind="profile", value="zuck", platform="instagram")
    assert targets[1] == Target(kind="profile", value="zuck", platform="threads")


def test_threads_adapter_extracts_ssr_post_carousel_and_profile(tmp_path: Path) -> None:
    ssr_payload = {
        "require": [
            [
                "RelayPrefetchedStreamCache",
                "next",
                [],
                [
                    {
                        "data": {
                            "user": {
                                "pk": "42",
                                "username": "creator",
                                "full_name": "Creator Name",
                                "profile_pic_url": "https://cdn.threads.com/avatar.jpg",
                                "is_private": False,
                                "media_count": 3,
                            },
                            "thread_items": [
                                {
                                    "post": {
                                        "code": "VIDSINGLE1",
                                        "taken_at": 1739188800,
                                        "user": {"username": "creator"},
                                        "caption": {"text": "Single Threads clip"},
                                        "like_count": 120,
                                        "video_duration": 9.2,
                                        "original_width": 1080,
                                        "original_height": 1920,
                                        "image_versions2": {
                                            "candidates": [
                                                {
                                                    "url": "https://cdn.threads.com/thumb.jpg",
                                                    "width": 640,
                                                    "height": 1138,
                                                }
                                            ]
                                        },
                                        "video_versions": [
                                            {
                                                "url": "https://cdn.threads.com/v_480.mp4",
                                                "width": 480,
                                                "height": 854,
                                            },
                                            {
                                                "url": "https://cdn.threads.com/v_1080.mp4",
                                                "width": 1080,
                                                "height": 1920,
                                            },
                                        ],
                                    }
                                },
                                {
                                    "post": {
                                        "code": "CAROUSEL99",
                                        "taken_at": 1739189900,
                                        "user": {"username": "creator"},
                                        "caption": {"text": "Carousel with photo and video"},
                                        "carousel_media": [
                                            {
                                                "image_versions2": {
                                                    "candidates": [
                                                        {"url": "https://cdn.threads.com/p1.jpg"}
                                                    ]
                                                }
                                            },
                                            {
                                                "original_width": 720,
                                                "original_height": 1280,
                                                "video_versions": [
                                                    {
                                                        "url": "https://cdn.threads.com/slide2.mp4",
                                                        "width": 720,
                                                        "height": 1280,
                                                    }
                                                ],
                                            },
                                        ],
                                    }
                                },
                            ],
                        }
                    }
                ],
            ]
        ]
    }
    html_doc = (
        '<html><body><script type="application/json" data-sjs>'
        f"{json.dumps(ssr_payload)}</script></body></html>"
    )
    stub = _StubSession(
        {
            "https://www.threads.com/@creator": _StubResponse(text=html_doc),
            "https://www.threads.com/@creator/post/VIDSINGLE1": _StubResponse(text=html_doc),
            "https://www.threads.com/t/CAROUSEL99": _StubResponse(text=html_doc),
            "https://cdn.threads.com/v_1080.mp4": _StubResponse(
                chunks=[b"abc", b"defg"], headers={"Content-Length": "7"}
            ),
        }
    )
    adapter = ThreadsAdapter(http_session=stub)  # type: ignore[arg-type]

    profile = adapter.get_profile("creator")
    assert profile.username == "creator"
    assert profile.full_name == "Creator Name"
    assert profile.platform == "threads"

    single = adapter.get_post_media("VIDSINGLE1", username="creator")
    assert len(single) == 1
    assert single[0].video_url == "https://cdn.threads.com/v_1080.mp4"
    assert len(single[0].variants) == 2
    assert single[0].source == Source.THREADS
    assert single[0].platform == "threads"

    carousel = adapter.get_post_media("CAROUSEL99")
    assert len(carousel) == 1
    assert carousel[0].is_carousel is True
    assert carousel[0].slide == 2
    assert carousel[0].video_url == "https://cdn.threads.com/slide2.mp4"

    all_items = list(adapter.iter_profile_media("creator"))
    assert len(all_items) == 2

    out_file = tmp_path / "video.mp4"
    written = adapter.download_stream("https://cdn.threads.com/v_1080.mp4", out_file)
    assert written == 7
    assert out_file.read_bytes() == b"abcdefg"


def test_threads_adapter_og_fallback_and_errors() -> None:
    og_html = (
        '<html><head>'
        '<meta property="og:title" content="Demo (@demo) on Threads" />'
        '<meta property="og:description" content="Fallback caption" />'
        '<meta property="og:video:secure_url" '
        'content="https://cdn.threads.com/og.mp4?a=1&amp;b=2" />'
        '<meta property="og:video:width" content="720" />'
        '<meta property="og:video:height" content="1280" />'
        '</head></html>'
    )
    private_html = (
        '<script type="application/json">'
        + json.dumps({"username": "secret", "is_private": True, "full_name": "Secret"})
        + "</script>"
    )
    stub = _StubSession(
        {
            "https://www.threads.com/t/OGCODE123": _StubResponse(text=og_html),
            "https://www.threads.com/@secret": _StubResponse(text=private_html),
            "https://www.threads.com/@ratelimited": _StubResponse(status_code=429),
            "https://www.threads.com/@authwall": _StubResponse(status_code=401),
            "https://www.threads.com/@missing": _StubResponse(status_code=404),
        }
    )
    adapter = ThreadsAdapter(http_session=stub)  # type: ignore[arg-type]

    og_items = adapter.get_post_media("OGCODE123")
    assert len(og_items) == 1
    assert og_items[0].username == "demo"
    assert og_items[0].video_url == "https://cdn.threads.com/og.mp4?a=1&b=2"
    assert og_items[0].width == 720

    with pytest.raises(PrivateProfileError):
        adapter.get_profile("secret")
    with pytest.raises(RateLimitError):
        adapter.get_profile("ratelimited")
    with pytest.raises(LoginRequiredError):
        adapter.get_profile("authwall")
    with pytest.raises(ProfileNotFoundError):
        adapter.get_profile("missing")


def test_threads_session_persistence_and_cookie_extraction(tmp_path: Path) -> None:
    future = int(time.time()) + 3600
    cookie_txt = tmp_path / "threads_cookies.txt"
    cookie_txt.write_text(
        "\n".join(
            [
                "# Netscape HTTP Cookie File",
                f".threads.com\tTRUE\t/\tTRUE\t{future}\tsessionid\tthr-sess-123",
                f".threads.net\tTRUE\t/\tTRUE\t{future}\tcsrftoken\tthr-csrf-456",
            ]
        ),
        encoding="utf-8",
    )
    source, cookies = extract_threads_cookies(cookie_file=cookie_txt)
    assert source == "cookies-file"
    assert cookies["sessionid"] == "thr-sess-123"
    assert cookies["csrftoken"] == "thr-csrf-456"

    sqlite_db = tmp_path / "cookies.sqlite"
    conn = sqlite3.connect(sqlite_db)
    conn.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT, expiry INTEGER)")
    conn.executemany(
        "INSERT INTO moz_cookies VALUES (?, ?, ?, ?)",
        [
            (".threads.com", "sessionid", "ff-sess", future),
            (".threads.com", "csrftoken", "ff-csrf", future),
        ],
    )
    conn.commit()
    conn.close()

    ff_source, ff_cookies = extract_threads_cookies(cookie_file=sqlite_db)
    assert ff_source == "firefox-sqlite"
    assert ff_cookies["sessionid"] == "ff-sess"

    session_file = tmp_path / "threads-session-tester.json"
    adapter = ThreadsAdapter()
    resolved = adapter.import_cookies(cookies, username="tester", session_file=session_file)
    assert resolved == "tester"
    assert session_file.exists()

    reloaded = ThreadsAdapter()
    assert reloaded.load_session("tester", session_file=session_file) is True
    assert reloaded.get_logged_in_user() == "tester"
    reloaded.logout(session_file)
    assert not session_file.exists()


def test_download_engine_and_api_support_threads(tmp_path: Path) -> None:
    fake_ig = FakeAdapter()
    fake_threads = _FakeThreadsAdapter()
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
        threads_adapter=fake_threads,
        rate_limiter=RateLimiter(0.0, 0.0),
    )
    summary = engine.run(
        [Target(kind="post", value="THRD12345", platform="threads", username="zuck")],
        DownloadOptions(metadata=True),
    )
    assert summary.downloaded == 1
    assert summary.failed == 0
    saved_mp4 = tmp_path / "downloads" / "zuck" / "threads" / "2026-02-10_120000_THRD12345.mp4"
    assert saved_mp4.is_file()
    meta = json.loads(saved_mp4.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["platform"] == "threads"
    assert meta["source"] == "threads"
    assert archive.list_downloaded_profile_targets() == [("threads", "zuck")]
    archive.close()

    local_app = create_app(
        adapter=fake_ig,
        threads_adapter=fake_threads,
        archive=Archive(tmp_path / "local.db"),
        settings=settings,
        csrf_token="tok-threads",
    )
    with TestClient(local_app) as client:
        health = client.get("/api/health").json()
        assert "threads" in health["platforms"]

        preview = client.post(
            "/api/preview",
            json={"inputs": "https://www.threads.com/@zuck/post/THRD12345"},
            headers={"X-YNK-Token": "tok-threads"},
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["targets"][0]["target"]["platform"] == "threads"
        assert body["targets"][0]["total_videos"] == 1

    hosted_app = create_app(
        adapter=fake_ig,
        threads_adapter=fake_threads,
        archive=Archive(tmp_path / "hosted.db"),
        settings=settings,
        hosted_mode=True,
        hosted_tmp_dir=tmp_path / "hosted-tmp",
        hosted_preview_limiter=IpRateLimiter(max_requests=50, window_seconds=60.0),
        hosted_download_limiter=IpRateLimiter(max_requests=50, window_seconds=60.0),
    )
    with TestClient(hosted_app) as client:
        resp = client.post(
            "/api/public/preview",
            json={"inputs": "https://www.threads.net/@zuck/post/THRD12345"},
        )
        assert resp.status_code == 200
        item = resp.json()["targets"][0]["items"][0]
        assert item["platform"] == "threads"
        assert item["post_url"] == "https://www.threads.com/@zuck/post/THRD12345"


def test_extension_manifests_and_target_parser_support_threads() -> None:
    root = Path(__file__).resolve().parent.parent / "extension"
    for manifest_name in ("manifest.json", "manifest.firefox.json"):
        data = json.loads((root / manifest_name).read_text(encoding="utf-8"))
        matches = data["content_scripts"][0]["matches"]
        assert "https://www.threads.com/*" in matches
        assert "https://www.threads.net/*" in matches
        assert "https://www.threads.com/*" in data["host_permissions"]
        assert "https://www.threads.net/*" in data["host_permissions"]

    js_check = (
        "const t = require('./extension/lib/target.js');"
        "const a = t.parseSupportedUrl('https://www.threads.com/@zuck/post/C9abcDEF123');"
        "const b = t.parseSupportedUrl('https://threads.net/t/C9abcDEF123');"
        "const c = t.parseSupportedUrl('https://www.threads.com/@zuck/media');"
        "const d = t.parseSupportedUrl('https://www.threads.com/search');"
        "console.log(JSON.stringify({a, b, c, d}));"
    )
    proc = subprocess.run(
        ["node", "-e", js_check],
        cwd=root.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert parsed["a"]["platform"] == "threads"
    assert parsed["a"]["kind"] == "post"
    assert parsed["a"]["value"] == "C9abcDEF123"
    assert parsed["b"]["platform"] == "threads"
    assert parsed["b"]["kind"] == "post"
    assert parsed["c"]["platform"] == "threads"
    assert parsed["c"]["kind"] == "profile"
    assert parsed["c"]["value"] == "zuck"
    assert parsed["d"] is None
