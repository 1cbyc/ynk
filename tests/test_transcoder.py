from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from ynk.core.models import MediaItem, Source, VideoQuality, VideoVariant
from ynk.core.transcoder import select_stream_url, transcode_media


def _sample_item(
    *,
    width: int | None = 1080,
    height: int | None = 1920,
    variants: list[VideoVariant] | None = None,
) -> MediaItem:
    return MediaItem(
        shortcode="QUAL01",
        slide=0,
        username="natgeo",
        source=Source.REELS,
        video_url="https://cdn.example/original_1080.mp4",
        taken_at=datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc),
        width=width,
        height=height,
        variants=variants or [],
    )


def test_select_stream_url_picks_matching_native_variant() -> None:
    item = _sample_item(
        variants=[
            VideoVariant(url="https://cdn.example/v_720.mp4", width=720, height=1280),
            VideoVariant(url="https://cdn.example/v_480.mp4", width=480, height=852),
        ]
    )
    url, needs_transcode = select_stream_url(item, VideoQuality.P480)
    assert url == "https://cdn.example/v_480.mp4"
    assert needs_transcode is False


def test_select_stream_url_skips_transcode_when_source_not_larger() -> None:
    item = _sample_item(width=480, height=852)
    url, needs_transcode = select_stream_url(item, VideoQuality.P720)
    assert url == item.video_url
    assert needs_transcode is False


def test_select_stream_url_requires_transcode_for_downscale_and_mp3() -> None:
    item = _sample_item(width=1080, height=1920)
    url_360, needs_360 = select_stream_url(item, VideoQuality.P360)
    assert url_360 == item.video_url
    assert needs_360 is True

    url_mp3, needs_mp3 = select_stream_url(item, VideoQuality.MP3)
    assert url_mp3 == item.video_url
    assert needs_mp3 is True

    url_best, needs_best = select_stream_url(item, VideoQuality.BEST)
    assert url_best == item.video_url
    assert needs_best is False


def test_transcode_media_missing_ffmpeg_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ynk.core.transcoder.shutil.which", lambda _: None)
    src = tmp_path / "in.mp4"
    src.write_bytes(b"source-video")
    with pytest.raises(RuntimeError, match="ffmpeg is required"):
        transcode_media(src, tmp_path / "out.mp3", VideoQuality.MP3)


def test_transcode_media_invokes_ffmpeg_for_mp3_and_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ynk.core.transcoder.shutil.which", lambda _: "/usr/bin/ffmpeg")
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        Path(cmd[-1]).write_bytes(b"converted-media")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("ynk.core.transcoder.subprocess.run", fake_run)

    src = tmp_path / "in.mp4"
    src.write_bytes(b"source-video")

    mp3_dest = tmp_path / "clip.mp3"
    size_mp3 = transcode_media(src, mp3_dest, VideoQuality.MP3)
    assert size_mp3 == len(b"converted-media")
    assert mp3_dest.exists()
    assert "-vn" in commands[0]
    assert "libmp3lame" in commands[0]

    mp4_dest = tmp_path / "clip_480p.mp4"
    size_mp4 = transcode_media(src, mp4_dest, VideoQuality.P480)
    assert size_mp4 == len(b"converted-media")
    assert mp4_dest.exists()
    assert "libx264" in commands[1]
    assert "yuv420p" in commands[1]
    assert any("480" in arg for arg in commands[1])
