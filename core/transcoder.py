"""Video resolution scaling and MP3 extraction for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from ynk.core.models import MediaItem, VideoQuality

_QUALITY_SHORT_EDGE: dict[VideoQuality, int] = {
    VideoQuality.P720: 720,
    VideoQuality.P480: 480,
    VideoQuality.P360: 360,
}


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def select_stream_url(item: MediaItem, quality: VideoQuality) -> tuple[str, bool]:
    if quality == VideoQuality.BEST:
        return item.video_url, False
    if quality == VideoQuality.MP3:
        return item.video_url, True

    target_edge = _QUALITY_SHORT_EDGE.get(quality)
    if target_edge is None:
        return item.video_url, False

    best_match_url: str | None = None
    best_diff: int | None = None
    for variant in item.variants:
        if variant.width and variant.height:
            short_edge = min(variant.width, variant.height)
            diff = abs(short_edge - target_edge)
            if diff <= 60 and (best_diff is None or diff < best_diff):
                best_diff = diff
                best_match_url = variant.url
    if best_match_url is not None:
        return best_match_url, False

    if item.width and item.height:
        source_short = min(item.width, item.height)
        if source_short <= target_edge:
            return item.video_url, False

    return item.video_url, True


def transcode_media(src_path: Path, dest_path: Path, quality: VideoQuality) -> int:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            f"ffmpeg is required to export {quality.value}. "
            "Install ffmpeg or select Original HD (best) quality."
        )

    tmp_out = dest_path.with_suffix(f".converting{dest_path.suffix}")
    try:
        if quality == VideoQuality.MP3:
            cmd = [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(src_path),
                "-vn",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                str(tmp_out),
            ]
        else:
            edge = _QUALITY_SHORT_EDGE[quality]
            vf = (
                f"scale='if(lt(iw,ih),min({edge},iw),-2)':"
                f"'if(lt(iw,ih),-2,min({edge},ih))'"
            )
            cmd = [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(src_path),
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                str(tmp_out),
            ]

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
        if proc.returncode != 0 or not tmp_out.exists():
            stderr = (proc.stderr or "").strip()
            raise RuntimeError(stderr or f"ffmpeg failed with exit code {proc.returncode}")

        tmp_out.replace(dest_path)
        return dest_path.stat().st_size
    finally:
        if tmp_out.exists():
            tmp_out.unlink()
