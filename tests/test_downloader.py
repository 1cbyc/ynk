from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from ynk.config import Settings
from ynk.core.adapter import RateLimitError
from ynk.core.archive import Archive
from ynk.core.downloader import DownloadEngine, render_filename
from ynk.core.events import EventBus, EventType, ProgressEvent
from ynk.core.models import (
    DownloadOptions,
    JobStatus,
    MediaItem,
    ProfileInfo,
    Source,
    Target,
    VideoQuality,
)
from ynk.core.ratelimit import RateLimiter


class FakeAdapter:
    def __init__(
        self,
        *,
        profile_items: dict[str, list[MediaItem]] | None = None,
        post_items: dict[str, list[MediaItem]] | None = None,
        fail_urls: dict[str, int] | None = None,
        block_on_url: str | None = None,
    ) -> None:
        self.profile_items = profile_items or {}
        self.post_items = post_items or {}
        self.fail_urls = dict(fail_urls or {})
        self.block_on_url = block_on_url
        self._user: str | None = None
        self.download_calls: list[str] = []

    def is_logged_in(self) -> bool:
        return self._user is not None

    def logged_in_username(self) -> str | None:
        return self._user

    def load_session(self, username: str, session_file: Path) -> None:
        self._user = username

    def login(self, username: str, password: str, session_file: Path) -> None:
        self._user = username

    def complete_2fa(self, username: str, code: str, session_file: Path) -> None:
        self._user = username

    def logout(self, session_file: Path | None = None) -> None:
        self._user = None

    def get_profile(self, username: str) -> ProfileInfo:
        items = self.profile_items.get(username, [])
        return ProfileInfo(username=username, full_name=username.title(), media_count=len(items))

    def iter_profile_media(self, username: str, sources: set[Source]) -> Iterator[MediaItem]:
        for item in self.profile_items.get(username, []):
            if item.source in sources:
                yield item

    def get_post_media(self, shortcode: str) -> list[MediaItem]:
        return list(self.post_items.get(shortcode, []))

    def download_stream(
        self,
        url: str,
        dest: Path,
        on_progress: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        self.download_calls.append(url)
        if self.block_on_url and url == self.block_on_url:
            raise RateLimitError("Instagram is rate-limiting. Wait 10 min or log in.")
        remaining_fails = self.fail_urls.get(url, 0)
        if remaining_fails > 0:
            self.fail_urls[url] = remaining_fails - 1
            dest.write_bytes(b"partial")
            raise RuntimeError("transient network error")
        payload = f"video-bytes:{url}".encode()
        dest.write_bytes(payload)
        if on_progress is not None:
            on_progress(len(payload), len(payload))
        return len(payload)


def _item(
    shortcode: str,
    *,
    slide: int = 0,
    source: Source = Source.POSTS,
    day: int = 10,
    duration: float | None = 15.0,
    is_carousel: bool = False,
) -> MediaItem:
    return MediaItem(
        shortcode=shortcode,
        slide=slide,
        username="natgeo",
        source=source,
        video_url=f"https://cdn.example/{shortcode}_{slide}.mp4",
        taken_at=datetime(2026, 1, day, 12, 0, 0, tzinfo=timezone.utc),
        duration=duration,
        caption="Wildlife clip",
        is_carousel=is_carousel,
    )


def _engine(
    tmp_path: Path, adapter: FakeAdapter
) -> tuple[DownloadEngine, Archive, list[ProgressEvent]]:
    archive = Archive(tmp_path / "ynk.db")
    settings = Settings(output_dir=tmp_path / "downloads")
    bus = EventBus()
    events: list[ProgressEvent] = []
    bus.subscribe(events.append)
    limiter = RateLimiter(min_delay=0.0, max_delay=0.0, sleep_fn=lambda _: None)
    return (
        DownloadEngine(adapter, archive, settings, event_bus=bus, rate_limiter=limiter),
        archive,
        events,
    )


def test_dedup_posts_and_reels_and_skip_existing(tmp_path: Path) -> None:
    adapter = FakeAdapter(
        profile_items={
            "natgeo": [
                _item("REEL1", source=Source.POSTS, day=12),
                _item("REEL1", source=Source.REELS, day=12),
                _item("CARO1", slide=1, source=Source.POSTS, day=11, is_carousel=True),
                _item("CARO1", slide=3, source=Source.POSTS, day=11, is_carousel=True),
            ]
        }
    )
    engine, archive, _ = _engine(tmp_path, adapter)
    try:
        summary = engine.run(
            [Target(kind="profile", value="natgeo")], DownloadOptions(metadata=True)
        )
        assert summary.found == 3
        assert summary.downloaded == 3
        assert summary.skipped == 0
        assert summary.failed == 0

        summary2 = engine.run([Target(kind="profile", value="natgeo")], DownloadOptions())
        assert summary2.found == 3
        assert summary2.downloaded == 0
        assert summary2.skipped == 3
    finally:
        archive.close()


def test_filters_date_duration_and_limit(tmp_path: Path) -> None:
    adapter = FakeAdapter(
        profile_items={
            "natgeo": [
                _item("V1", day=5, duration=5.0),
                _item("V2", day=10, duration=20.0),
                _item("V3", day=15, duration=45.0),
                _item("V4", day=20, duration=120.0),
            ]
        }
    )
    engine, archive, _ = _engine(tmp_path, adapter)
    try:
        opts = DownloadOptions(
            since=date(2026, 1, 8),
            until=date(2026, 1, 18),
            min_duration=10.0,
            max_duration=60.0,
            limit=1,
            oldest_first=True,
        )
        summary = engine.run([Target(kind="profile", value="natgeo")], opts)
        assert summary.found == 1
        assert summary.downloaded == 1
        assert archive.has_downloaded("V2", 0)
        assert not archive.has_downloaded("V3", 0)
    finally:
        archive.close()


def test_retries_part_cleanup_and_failure_isolation(tmp_path: Path) -> None:
    flaky = _item("FLAKY1", day=10)
    always_bad = _item("BAD1", day=11)
    good = _item("GOOD1", day=12)
    adapter = FakeAdapter(
        profile_items={"natgeo": [flaky, always_bad, good]},
        fail_urls={
            flaky.video_url: 2,
            always_bad.video_url: 5,
        },
    )
    engine, archive, _ = _engine(tmp_path, adapter)
    try:
        summary = engine.run([Target(kind="profile", value="natgeo")], DownloadOptions())
        assert summary.status == JobStatus.PARTIAL
        assert summary.downloaded == 2
        assert summary.failed == 1
        assert archive.has_downloaded("FLAKY1", 0)
        assert archive.has_downloaded("GOOD1", 0)
        assert not archive.has_downloaded("BAD1", 0)
        part_files = list((tmp_path / "downloads").rglob("*.part"))
        assert part_files == []
    finally:
        archive.close()


def test_blocked_pauses_job_and_emits_event(tmp_path: Path) -> None:
    first = _item("OK1", day=12)
    second = _item("BLK1", day=11)
    adapter = FakeAdapter(
        profile_items={"natgeo": [first, second]},
        block_on_url=second.video_url,
    )
    engine, archive, events = _engine(tmp_path, adapter)
    try:
        summary = engine.run([Target(kind="profile", value="natgeo")], DownloadOptions())
        assert summary.blocked is True
        assert summary.status == JobStatus.BLOCKED
        assert summary.downloaded == 1
        assert any(e.type == EventType.BLOCKED for e in events)
    finally:
        archive.close()


def test_quality_filenames_and_mp3_transcode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _item("QUAL99", day=14)
    assert (
        render_filename(item, "{date}_{shortcode}", VideoQuality.BEST)
        == "2026-01-14_120000_QUAL99.mp4"
    )
    assert (
        render_filename(item, "{date}_{shortcode}", VideoQuality.P480)
        == "2026-01-14_120000_QUAL99_480p.mp4"
    )
    assert (
        render_filename(item, "{date}_{shortcode}", VideoQuality.MP3)
        == "2026-01-14_120000_QUAL99.mp3"
    )

    def fake_transcode(src_path: Path, dest_path: Path, quality: VideoQuality) -> int:
        assert src_path.exists()
        assert quality == VideoQuality.MP3
        payload = b"ID3-fake-mp3"
        dest_path.write_bytes(payload)
        return len(payload)

    monkeypatch.setattr("ynk.core.downloader.transcode_media", fake_transcode)

    adapter = FakeAdapter(profile_items={"natgeo": [item]})
    engine, archive, _ = _engine(tmp_path, adapter)
    try:
        hd = engine.run(
            [Target(kind="profile", value="natgeo")],
            DownloadOptions(quality=VideoQuality.BEST),
        )
        assert hd.downloaded == 1
        assert (
            tmp_path / "downloads" / "natgeo" / "posts" / "2026-01-14_120000_QUAL99.mp4"
        ).exists()

        mp3 = engine.run(
            [Target(kind="profile", value="natgeo")],
            DownloadOptions(quality=VideoQuality.MP3),
        )
        assert mp3.downloaded == 1
        assert mp3.skipped == 0
        mp3_file = tmp_path / "downloads" / "natgeo" / "posts" / "2026-01-14_120000_QUAL99.mp3"
        assert mp3_file.exists()
        assert mp3_file.read_bytes() == b"ID3-fake-mp3"
    finally:
        archive.close()
