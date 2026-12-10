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
from ynk.core.browser_session import extract_youtube_cookies
from ynk.core.downloader import DownloadEngine
from ynk.core.models import (
    DownloadOptions,
    MediaItem,
    ProfileInfo,
    Source,
    Target,
    VideoQuality,
    VideoVariant,
)
from ynk.core.ratelimit import RateLimiter
from ynk.core.resolver import ResolveError, resolve_many, resolve_one
from ynk.core.youtube_adapter import YouTubeAdapter
from ynk.tests.fixtures.fake_adapter import FakeAdapter
from ynk.web.hosted import IpRateLimiter
from ynk.web.server import create_app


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
        outtmpl = str(self.opts["outtmpl"])
        ext = "mp3" if self.opts.get("postprocessors") else "mp4"
        dest = Path(outtmpl.replace("%(ext)s", ext))
        dest.write_bytes(b"FAKE_YT_MEDIA_PAYLOAD")
        for hook in self.opts.get("progress_hooks", []):
            hook({"status": "downloading", "downloaded_bytes": 21, "total_bytes": 21})
        return 0


class _FakeYouTubeAdapter:
    def __init__(self) -> None:
        self.logged_in_user: str | None = None
        self.profiles: dict[str, ProfileInfo] = {
            "mkbhd": ProfileInfo(
                username="mkbhd",
                full_name="Marques Brownlee",
                media_count=2,
                platform="youtube",
            )
        }
        self.items: dict[str, list[MediaItem]] = {
            "dQw4w9WgXcQ": [
                MediaItem(
                    shortcode="dQw4w9WgXcQ",
                    slide=0,
                    username="mkbhd",
                    source=Source.YOUTUBE,
                    video_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    thumbnail_url="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
                    taken_at=datetime(2026, 2, 12, 18, 0, 0, tzinfo=timezone.utc),
                    duration=212.0,
                    caption="Reviewing the latest phone",
                    likes=50000,
                    views=1200000,
                    post_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    width=1920,
                    height=1080,
                    variants=[
                        VideoVariant(url="https://yt.example/1080.mp4", width=1920, height=1080),
                        VideoVariant(url="https://yt.example/720.mp4", width=1280, height=720),
                    ],
                    platform="youtube",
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
        self.logged_in_user = (username or "yt_demo").lower()
        return self.logged_in_user

    def logout(self, target: str | Path | None = None) -> None:
        del target
        self.logged_in_user = None

    def get_profile(self, target_value: str) -> ProfileInfo:
        if target_value not in self.profiles:
            raise ProfileNotFoundError(f"YouTube channel '{target_value}' not found.")
        return self.profiles[target_value]

    def iter_profile_media(self, target_value: str, sources: Any = None) -> Any:
        del sources
        for media_list in self.items.values():
            for item in media_list:
                if item.username == target_value:
                    yield item

    def get_post_media(self, video_id: str, username: str | None = None) -> list[MediaItem]:
        del username
        return list(self.items.get(video_id, []))

    def download_media(
        self,
        item: MediaItem,
        dest_path: Path,
        *,
        quality: VideoQuality = VideoQuality.BEST,
        on_progress: Any = None,
        cancel_event: Any = None,
    ) -> int:
        del item, quality, cancel_event
        data = b"FAKE_YOUTUBE_STREAM"
        dest_path.write_bytes(data)
        if on_progress is not None:
            on_progress(len(data), len(data))
        return len(data)

    def download_stream(
        self,
        url: str,
        dest_path: Path,
        on_progress: Any = None,
        cancel_event: Any = None,
    ) -> int:
        del url, cancel_event
        data = b"THUMB"
        dest_path.write_bytes(data)
        if on_progress is not None:
            on_progress(len(data), len(data))
        return len(data)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            Target(kind="post", value="dQw4w9WgXcQ", platform="youtube"),
        ),
        (
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s",
            Target(kind="post", value="dQw4w9WgXcQ", platform="youtube"),
        ),
        (
            "https://youtu.be/dQw4w9WgXcQ?si=abc",
            Target(kind="post", value="dQw4w9WgXcQ", platform="youtube"),
        ),
        (
            "https://www.youtube.com/shorts/jNQXAC9IVRw",
            Target(kind="post", value="jNQXAC9IVRw", platform="youtube"),
        ),
        (
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            Target(kind="post", value="dQw4w9WgXcQ", platform="youtube"),
        ),
        (
            "https://www.youtube.com/playlist?list=PL1234567890abcdef",
            Target(kind="profile", value="playlist:PL1234567890abcdef", platform="youtube"),
        ),
        (
            "https://www.youtube.com/@MKBHD",
            Target(kind="profile", value="mkbhd", platform="youtube"),
        ),
        (
            "https://www.youtube.com/@mkbhd/videos",
            Target(kind="profile", value="mkbhd", platform="youtube"),
        ),
        (
            "https://www.youtube.com/channel/UCBJycsmduvYEL83R_U4JriQ",
            Target(kind="profile", value="channel/UCBJycsmduvYEL83R_U4JriQ", platform="youtube"),
        ),
        (
            "youtu.be/dQw4w9WgXcQ",
            Target(kind="post", value="dQw4w9WgXcQ", platform="youtube"),
        ),
        (
            "youtube:@mkbhd",
            Target(kind="profile", value="mkbhd", platform="youtube"),
        ),
        (
            "yt:dQw4w9WgXcQ",
            Target(kind="post", value="dQw4w9WgXcQ", platform="youtube"),
        ),
    ],
)
def test_resolve_youtube_targets(raw: str, expected: Target) -> None:
    assert resolve_one(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "https://www.youtube.com/",
        "https://www.youtube.com/watch",
        "https://www.youtube.com/watch?v=short",
        "https://www.youtube.com/playlist",
        "https://www.youtube.com/results?search_query=cats",
        "https://youtu.be/bad",
        "youtube:",
    ],
)
def test_resolve_youtube_invalid(bad: str) -> None:
    with pytest.raises(ResolveError):
        resolve_one(bad)


def test_resolve_many_mixes_all_three_platforms() -> None:
    targets = resolve_many("mkbhd threads:@mkbhd youtube:@mkbhd")
    assert [t.platform for t in targets] == ["instagram", "threads", "youtube"]


def test_youtube_adapter_extraction_download_and_errors(tmp_path: Path) -> None:
    responses: dict[str, Any] = {
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ": {
            "id": "dQw4w9WgXcQ",
            "title": "Sample Video",
            "uploader_id": "@samplechannel",
            "upload_date": "20260201",
            "duration": 95.0,
            "like_count": 100,
            "view_count": 5000,
            "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "formats": [
                {"url": "https://yt/720.mp4", "vcodec": "avc1", "width": 1280, "height": 720},
                {"url": "https://yt/1080.mp4", "vcodec": "avc1", "width": 1920, "height": 1080},
            ],
        },
        "https://www.youtube.com/@samplechannel/videos": {
            "channel": "Sample Channel",
            "uploader_id": "@samplechannel",
            "playlist_count": 1,
            "entries": [
                {
                    "id": "dQw4w9WgXcQ",
                    "title": "Sample Video",
                    "duration": 95.0,
                    "timestamp": 1738368000,
                }
            ],
        },
        "https://www.youtube.com/watch?v=botblocked1": RuntimeError(
            "Sign in to confirm you're not a bot"
        ),
        "https://www.youtube.com/watch?v=agegated123": RuntimeError(
            "Sign in to confirm your age"
        ),
        "https://www.youtube.com/watch?v=privatevid1": RuntimeError("This video is private"),
        "https://www.youtube.com/watch?v=missingvid1": RuntimeError("Video unavailable"),
    }

    adapter = YouTubeAdapter(ydl_factory=lambda opts: _FakeYdl(opts, responses))

    profile = adapter.get_profile("samplechannel")
    assert profile.username == "samplechannel"
    assert profile.platform == "youtube"

    items = adapter.get_post_media("dQw4w9WgXcQ")
    assert len(items) == 1
    assert items[0].width == 1920
    assert items[0].height == 1080
    assert items[0].source == Source.YOUTUBE
    assert items[0].platform == "youtube"

    chan_items = list(adapter.iter_profile_media("samplechannel"))
    assert len(chan_items) == 1

    out_mp4 = tmp_path / "video.mp4"
    written = adapter.download_media(items[0], out_mp4, quality=VideoQuality.P720)
    assert written == len(b"FAKE_YT_MEDIA_PAYLOAD")
    assert out_mp4.is_file()

    with pytest.raises(RateLimitError):
        adapter.get_post_media("botblocked1")
    with pytest.raises(LoginRequiredError):
        adapter.get_post_media("agegated123")
    with pytest.raises(PrivateProfileError):
        adapter.get_post_media("privatevid1")
    with pytest.raises(ProfileNotFoundError):
        adapter.get_post_media("missingvid1")


def test_youtube_cookie_extraction_and_session_persistence(tmp_path: Path) -> None:
    future = int(time.time()) + 3600
    cookie_txt = tmp_path / "yt_cookies.txt"
    cookie_txt.write_text(
        "\n".join(
            [
                "# Netscape HTTP Cookie File",
                f".youtube.com\tTRUE\t/\tTRUE\t{future}\tSAPISID\tyt-sapisid-123",
                f".youtube.com\tTRUE\t/\tTRUE\t{future}\tSID\tyt-sid-456",
            ]
        ),
        encoding="utf-8",
    )
    source, cookies = extract_youtube_cookies(cookie_file=cookie_txt)
    assert source == "cookies-file"
    assert cookies["SAPISID"] == "yt-sapisid-123"

    sqlite_db = tmp_path / "cookies.sqlite"
    conn = sqlite3.connect(sqlite_db)
    conn.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT, expiry INTEGER)")
    conn.execute(
        "INSERT INTO moz_cookies VALUES (?, ?, ?, ?)",
        (".youtube.com", "LOGIN_INFO", "yt-login-info", future),
    )
    conn.commit()
    conn.close()
    ff_source, ff_cookies = extract_youtube_cookies(cookie_file=sqlite_db)
    assert ff_source == "firefox-sqlite"
    assert ff_cookies["LOGIN_INFO"] == "yt-login-info"

    session_file = tmp_path / "youtube-session-tester.txt"
    adapter = YouTubeAdapter()
    resolved = adapter.import_cookies(cookies, username="tester", session_file=session_file)
    assert resolved == "tester"
    assert session_file.exists()

    reloaded = YouTubeAdapter()
    assert reloaded.load_session("tester", session_file=session_file) is True
    assert reloaded.get_logged_in_user() == "tester"
    reloaded.logout(session_file)
    assert not session_file.exists()


def test_download_engine_and_apis_support_youtube(tmp_path: Path) -> None:
    fake_ig = FakeAdapter()
    fake_yt = _FakeYouTubeAdapter()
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
        youtube_adapter=fake_yt,
        rate_limiter=RateLimiter(0.0, 0.0),
    )
    summary = engine.run(
        [Target(kind="post", value="dQw4w9WgXcQ", platform="youtube")],
        DownloadOptions(metadata=True),
    )
    assert summary.downloaded == 1
    assert summary.failed == 0
    saved_mp4 = tmp_path / "downloads" / "mkbhd" / "youtube" / "2026-02-12_180000_dQw4w9WgXcQ.mp4"
    assert saved_mp4.is_file()
    meta = json.loads(saved_mp4.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["platform"] == "youtube"
    assert meta["source"] == "youtube"
    assert archive.list_downloaded_profile_targets() == [("youtube", "mkbhd")]
    archive.close()

    local_app = create_app(
        adapter=fake_ig,
        youtube_adapter=fake_yt,
        archive=Archive(tmp_path / "local.db"),
        settings=settings,
        csrf_token="tok-yt",
    )
    with TestClient(local_app) as client:
        health = client.get("/api/health").json()
        assert "youtube" in health["platforms"]

        preview = client.post(
            "/api/preview",
            json={"inputs": "https://youtu.be/dQw4w9WgXcQ"},
            headers={"X-YNK-Token": "tok-yt"},
        )
        assert preview.status_code == 200
        body = preview.json()
        assert body["targets"][0]["target"]["platform"] == "youtube"
        assert body["targets"][0]["total_videos"] == 1

    hosted_app = create_app(
        adapter=fake_ig,
        youtube_adapter=fake_yt,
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
            json={"inputs": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        assert resp.status_code == 200
        item = resp.json()["targets"][0]["items"][0]
        assert item["platform"] == "youtube"
        assert item["post_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_extension_manifests_and_target_parser_support_youtube() -> None:
    root = Path(__file__).resolve().parent.parent / "extension"
    for manifest_name in ("manifest.json", "manifest.firefox.json"):
        data = json.loads((root / manifest_name).read_text(encoding="utf-8"))
        matches = data["content_scripts"][0]["matches"]
        assert "https://www.youtube.com/*" in matches
        assert "https://youtu.be/*" in matches
        assert "https://www.youtube.com/*" in data["host_permissions"]
        assert "https://youtu.be/*" in data["host_permissions"]

    js_check = (
        "const t = require('./extension/lib/target.js');"
        "const a = t.parseSupportedUrl('https://www.youtube.com/watch?v=dQw4w9WgXcQ');"
        "const b = t.parseSupportedUrl('https://youtu.be/dQw4w9WgXcQ');"
        "const c = t.parseSupportedUrl('https://www.youtube.com/shorts/jNQXAC9IVRw');"
        "const d = t.parseSupportedUrl('https://www.youtube.com/@mkbhd/videos');"
        "const e = t.parseSupportedUrl('https://www.youtube.com/playlist?list=PL1234567890abcdef');"
        "console.log(JSON.stringify({a, b, c, d, e}));"
    )
    proc = subprocess.run(
        ["node", "-e", js_check],
        cwd=root.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert parsed["a"]["platform"] == "youtube"
    assert parsed["a"]["value"] == "dQw4w9WgXcQ"
    assert parsed["b"]["value"] == "dQw4w9WgXcQ"
    assert parsed["c"]["buttonLabel"] == "Download Short"
    assert parsed["d"]["kind"] == "profile"
    assert parsed["d"]["value"] == "mkbhd"
    assert parsed["e"]["value"] == "playlist:PL1234567890abcdef"
