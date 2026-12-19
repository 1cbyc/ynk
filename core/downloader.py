"""Download engine for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ynk.config import DEFAULT_TEMPLATE, Settings
from ynk.core.adapter import (
    AdapterError,
    InstagramAdapter,
    LoginRequiredError,
    PrivateProfileError,
    RateLimitError,
)
from ynk.core.archive import Archive
from ynk.core.events import EventBus, EventType, ProgressEvent
from ynk.core.models import (
    DownloadOptions,
    ItemStatus,
    JobStatus,
    MediaItem,
    ProfileInfo,
    Source,
    Target,
    TargetPreview,
    VideoQuality,
)
from ynk.core.ratelimit import RateLimiter
from ynk.core.threads_adapter import ThreadsAdapter
from ynk.core.transcoder import select_stream_url, transcode_media
from ynk.core.twitter_adapter import TwitterAdapter
from ynk.core.youtube_adapter import YouTubeAdapter

logger = logging.getLogger("ynk.downloader")

_INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RE = re.compile(r"\s+")
MAX_RETRIES = 5


class JobControl:
    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._unpaused = threading.Event()
        self._unpaused.set()

    def request_cancel(self) -> None:
        self._cancel.set()
        self._unpaused.set()

    def request_pause(self) -> None:
        self._unpaused.clear()

    def request_resume(self) -> None:
        self._unpaused.set()

    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def wait_if_paused(self) -> bool:
        while not self._unpaused.is_set():
            if self._cancel.is_set():
                return False
            self._unpaused.wait(timeout=0.2)
        return not self._cancel.is_set()

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel


@dataclass
class RunSummary:
    status: JobStatus = JobStatus.COMPLETED
    found: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    total_bytes: int = 0
    blocked: bool = False
    cancelled: bool = False
    error: str | None = None


def sanitize_filename(name: str, max_len: int = 120) -> str:
    cleaned = _INVALID_FILENAME_RE.sub("_", name)
    cleaned = _WHITESPACE_RE.sub("_", cleaned).strip(" ._")
    if not cleaned:
        cleaned = "untitled"
    return cleaned[:max_len]


def render_filename(
    item: MediaItem,
    template: str,
    quality: VideoQuality = VideoQuality.BEST,
) -> str:
    slide_str = f"_slide{item.slide}" if item.is_carousel and item.slide > 0 else ""
    caption_short = sanitize_filename(item.caption[:40], max_len=40) if item.caption else ""
    date_str = item.taken_at.strftime("%Y-%m-%d_%H%M%S")

    rendered = template.format(
        username=sanitize_filename(item.username, max_len=40),
        shortcode=sanitize_filename(item.shortcode, max_len=64),
        date=date_str,
        source=item.source.value,
        slide=slide_str,
        caption_short=caption_short,
    )
    rendered = sanitize_filename(rendered, max_len=170)
    if rendered.lower().endswith((".mp4", ".mp3")):
        rendered = rendered[:-4]
    if quality == VideoQuality.MP3:
        return f"{rendered}.mp3"
    if quality != VideoQuality.BEST:
        return f"{rendered}_{quality.value}.mp4"
    return f"{rendered}.mp4"


def build_output_path(
    item: MediaItem,
    base_dir: Path,
    template: str,
    quality: VideoQuality = VideoQuality.BEST,
) -> Path:
    user_dir = base_dir / sanitize_filename(item.username, max_len=60)
    if item.source == Source.HIGHLIGHTS:
        title = sanitize_filename(item.highlight_title or "highlight", max_len=60)
        source_dir = user_dir / "highlights" / title
    else:
        source_dir = user_dir / item.source.value
    return source_dir / render_filename(item, template, quality)


def selected_sources(options: DownloadOptions) -> set[Source]:
    sources: set[Source] = set()
    if options.posts:
        sources.add(Source.POSTS)
    if options.reels:
        sources.add(Source.REELS)
    if options.stories:
        sources.add(Source.STORIES)
    if options.highlights:
        sources.add(Source.HIGHLIGHTS)
    if options.tagged:
        sources.add(Source.TAGGED)
    return sources


def deduplicate_items(items: list[MediaItem]) -> list[MediaItem]:
    seen: set[tuple[str, int]] = set()
    result: list[MediaItem] = []
    for item in items:
        key = (item.shortcode, item.slide)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _matches_filters(item: MediaItem, options: DownloadOptions) -> bool:
    item_date = item.taken_at.date()
    if options.since is not None and item_date < options.since:
        return False
    if options.until is not None and item_date > options.until:
        return False
    if (
        options.min_duration is not None
        and item.duration is not None
        and item.duration < options.min_duration
    ):
        return False
    return not (
        options.max_duration is not None
        and item.duration is not None
        and item.duration > options.max_duration
    )


def filter_and_sort_items(items: list[MediaItem], options: DownloadOptions) -> list[MediaItem]:
    filtered = [item for item in items if _matches_filters(item, options)]
    filtered.sort(key=lambda x: x.taken_at, reverse=not options.oldest_first)
    if options.limit is not None:
        filtered = filtered[: options.limit]
    return filtered


class DownloadEngine:
    def __init__(
        self,
        adapter: InstagramAdapter,
        archive: Archive,
        settings: Settings,
        *,
        threads_adapter: Any | None = None,
        youtube_adapter: Any | None = None,
        twitter_adapter: Any | None = None,
        event_bus: EventBus | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self.adapter = adapter
        self.threads_adapter: Any | None = threads_adapter
        self.youtube_adapter: Any | None = youtube_adapter
        self.twitter_adapter: Any | None = twitter_adapter
        self.archive = archive
        self.settings = settings
        self.events = event_bus or EventBus()
        self.limiter = rate_limiter or RateLimiter(
            settings.request_delay_min,
            settings.request_delay_max,
        )

    def _adapter_for_platform(self, platform: str) -> Any:
        if platform == "threads":
            if self.threads_adapter is None:
                self.threads_adapter = ThreadsAdapter()
            return self.threads_adapter
        if platform == "youtube":
            if self.youtube_adapter is None:
                self.youtube_adapter = YouTubeAdapter()
            return self.youtube_adapter
        if platform == "twitter":
            if self.twitter_adapter is None:
                self.twitter_adapter = TwitterAdapter()
            return self.twitter_adapter
        return self.adapter

    def preview(self, targets: list[Target], options: DownloadOptions) -> list[TargetPreview]:
        previews: list[TargetPreview] = []
        sources = selected_sources(options)
        for target in targets:
            active_adapter = self._adapter_for_platform(target.platform)
            try:
                profile: ProfileInfo | None = None
                if target.kind == "profile":
                    profile = active_adapter.get_profile(target.value)
                    target_sources = _sources_for_platform(target.platform, sources)
                    raw_items = list(
                        active_adapter.iter_profile_media(target.value, target_sources)
                    )
                elif target.platform in {"threads", "twitter"}:
                    raw_items = active_adapter.get_post_media(
                        target.value, username=target.username
                    )
                else:
                    raw_items = active_adapter.get_post_media(target.value)
                items = filter_and_sort_items(deduplicate_items(raw_items), options)
                counts: dict[str, int] = {}
                for item in items:
                    counts[item.source.value] = counts.get(item.source.value, 0) + 1
                previews.append(
                    TargetPreview(
                        target=target,
                        profile=profile,
                        counts_by_source=counts,
                        total_videos=len(items),
                        items=items,
                    )
                )
            except (PrivateProfileError, LoginRequiredError, RateLimitError, AdapterError) as exc:
                previews.append(TargetPreview(target=target, error=str(exc)))
        return previews

    def run(
        self,
        targets: list[Target],
        options: DownloadOptions,
        *,
        job_id: str | None = None,
        control: JobControl | None = None,
        pause_event: threading.Event | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RunSummary:
        ctrl = control or JobControl()
        if cancel_event is not None and cancel_event.is_set():
            ctrl.request_cancel()
        if pause_event is not None and pause_event.is_set():
            ctrl.request_pause()

        summary = RunSummary()
        base_dir = (options.output_dir or self.settings.output_dir).expanduser()
        template = options.template or self.settings.filename_template or DEFAULT_TEMPLATE
        write_meta = options.metadata or self.settings.write_metadata
        get_thumbs = options.thumbnails or self.settings.download_thumbnails
        sources = selected_sources(options)

        self._emit(EventType.JOB_STARTED, job_id, targets=[t.model_dump() for t in targets])

        for target in targets:
            if not self._check_continue(ctrl, cancel_event):
                summary.cancelled = True
                break

            self._emit(EventType.TARGET_STARTED, job_id, target=target.model_dump())
            try:
                for item in self._iter_target_items(target, sources, options):
                    if not self._check_continue(ctrl, cancel_event):
                        summary.cancelled = True
                        break

                    summary.found += 1
                    self._emit(EventType.ITEM_DISCOVERED, job_id, target=target.value, count=1)

                    dest = build_output_path(item, base_dir, template, options.quality)
                    already_present = (
                        self.archive.has_downloaded(item.shortcode, item.slide) or dest.exists()
                        if options.quality == VideoQuality.BEST
                        else dest.exists()
                    )
                    if already_present:
                        summary.skipped += 1
                        self._emit(
                            EventType.ITEM_SKIPPED,
                            job_id,
                            shortcode=item.shortcode,
                            slide=item.slide,
                            filename=dest.name,
                        )
                        continue

                    try:
                        num_bytes = self._download_with_retries(
                            item,
                            dest,
                            quality=options.quality,
                            job_id=job_id,
                            ctrl=ctrl,
                            cancel_event=cancel_event,
                        )
                    except (RateLimitError, LoginRequiredError):
                        raise
                    except Exception as exc:
                        logger.error("Failed %s (slide %d): %s", item.shortcode, item.slide, exc)
                        self.archive.record_item(
                            shortcode=item.shortcode,
                            slide=item.slide,
                            username=item.username,
                            source=item.source.value,
                            path=str(dest),
                            size_bytes=0,
                            taken_at=item.taken_at.isoformat(),
                            status=ItemStatus.FAILED,
                        )
                        summary.failed += 1
                        self._emit(
                            EventType.ITEM_FAILED,
                            job_id,
                            shortcode=item.shortcode,
                            slide=item.slide,
                            error=str(exc),
                        )
                        continue

                    if not self._check_continue(ctrl, cancel_event):
                        summary.cancelled = True
                        break

                    if write_meta:
                        _write_metadata_sidecar(item, dest)
                    if get_thumbs and item.thumbnail_url:
                        _download_thumbnail(
                            self._adapter_for_platform(item.platform),
                            item.thumbnail_url,
                            dest.with_suffix(".jpg"),
                        )

                    self.archive.record_item(
                        shortcode=item.shortcode,
                        slide=item.slide,
                        username=item.username,
                        source=item.source.value,
                        path=str(dest),
                        size_bytes=num_bytes,
                        taken_at=item.taken_at.isoformat(),
                        status=ItemStatus.DOWNLOADED,
                    )
                    summary.downloaded += 1
                    summary.total_bytes += num_bytes
                    self._emit(
                        EventType.ITEM_DOWNLOADED,
                        job_id,
                        shortcode=item.shortcode,
                        slide=item.slide,
                        filename=dest.name,
                        bytes=num_bytes,
                    )
            except (RateLimitError, LoginRequiredError) as exc:
                summary.blocked = True
                summary.error = str(exc)
                summary.status = JobStatus.BLOCKED
                self._emit(EventType.BLOCKED, job_id, message=str(exc))
                return summary
            except (PrivateProfileError, AdapterError) as exc:
                logger.warning("Target %s failed: %s", target.value, exc)
                summary.error = str(exc)
                summary.failed += 1
                continue

        if summary.cancelled:
            summary.status = JobStatus.CANCELLED
        elif summary.failed > 0 and summary.downloaded > 0:
            summary.status = JobStatus.PARTIAL
        elif summary.failed > 0 or summary.error:
            summary.status = JobStatus.FAILED
        else:
            summary.status = JobStatus.COMPLETED

        self._emit(
            EventType.JOB_FINISHED,
            job_id,
            status=summary.status.value,
            found=summary.found,
            downloaded=summary.downloaded,
            skipped=summary.skipped,
            failed=summary.failed,
            total_bytes=summary.total_bytes,
        )
        return summary

    def _iter_target_items(
        self,
        target: Target,
        sources: set[Source],
        options: DownloadOptions,
    ) -> Iterator[MediaItem]:
        active_adapter = self._adapter_for_platform(target.platform)
        target_sources = _sources_for_platform(target.platform, sources)

        if target.kind == "profile" and not options.oldest_first:
            seen: set[tuple[str, int]] = set()
            yielded = 0
            for item in active_adapter.iter_profile_media(target.value, target_sources):
                key = (item.shortcode, item.slide)
                if key in seen:
                    continue
                seen.add(key)
                if not _matches_filters(item, options):
                    continue
                yield item
                yielded += 1
                if options.limit is not None and yielded >= options.limit:
                    break
            return

        if target.kind == "profile":
            raw_items = list(active_adapter.iter_profile_media(target.value, target_sources))
        elif target.platform in {"threads", "twitter"}:
            raw_items = active_adapter.get_post_media(target.value, username=target.username)
        else:
            raw_items = active_adapter.get_post_media(target.value)
        yield from filter_and_sort_items(deduplicate_items(raw_items), options)

    def _download_with_retries(
        self,
        item: MediaItem,
        dest: Path,
        *,
        quality: VideoQuality = VideoQuality.BEST,
        job_id: str | None,
        ctrl: JobControl,
        cancel_event: threading.Event | None,
    ) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        stream_url, needs_transcode = select_stream_url(item, quality)
        part_path = (
            dest.with_suffix(".source.part")
            if needs_transcode
            else dest.with_suffix(dest.suffix + ".part")
        )
        last_error: Exception | None = None

        for attempt in range(MAX_RETRIES):
            self.limiter.wait(cancel_event or ctrl.cancel_event)
            start = time.monotonic()

            def _on_progress(downloaded: int, total: int | None, _start: float = start) -> None:
                elapsed = max(0.001, time.monotonic() - _start)
                self._emit(
                    EventType.ITEM_PROGRESS,
                    job_id,
                    shortcode=item.shortcode,
                    filename=dest.name,
                    downloaded_bytes=downloaded,
                    total_bytes=total,
                    speed_bps=downloaded / elapsed,
                )

            try:
                active_adapter = self._adapter_for_platform(item.platform)
                if hasattr(active_adapter, "download_media"):
                    written = active_adapter.download_media(
                        item,
                        dest,
                        quality=quality,
                        on_progress=_on_progress,
                        cancel_event=cancel_event or ctrl.cancel_event,
                    )
                    if not self._check_continue(ctrl, cancel_event):
                        if dest.exists():
                            dest.unlink()
                        return 0
                    return int(written)
                written = active_adapter.download_stream(
                    stream_url,
                    part_path,
                    on_progress=_on_progress,
                    cancel_event=cancel_event or ctrl.cancel_event,
                )
                if not self._check_continue(ctrl, cancel_event):
                    if part_path.exists():
                        part_path.unlink()
                    return 0
                if needs_transcode:
                    final_bytes = transcode_media(part_path, dest, quality)
                    if part_path.exists():
                        part_path.unlink()
                    return final_bytes
                part_path.replace(dest)
                return written
            except (RateLimitError, LoginRequiredError):
                if part_path.exists():
                    part_path.unlink()
                raise
            except Exception as exc:
                if part_path.exists():
                    part_path.unlink()
                last_error = exc
                if attempt + 1 < MAX_RETRIES:
                    self.limiter.backoff(attempt, cancel_event=cancel_event or ctrl.cancel_event)

        assert last_error is not None
        raise last_error

    def _check_continue(
        self,
        ctrl: JobControl,
        cancel_event: threading.Event | None,
    ) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return False
        return ctrl.wait_if_paused()

    def _emit(self, event_type: EventType, job_id: str | None, **data: Any) -> None:
        self.events.emit(ProgressEvent(type=event_type, job_id=job_id, data=data))


def _sources_for_platform(platform: str, sources: set[Source]) -> set[Source]:
    if platform == "threads":
        return {Source.THREADS}
    if platform == "youtube":
        return {Source.YOUTUBE}
    if platform == "twitter":
        return {Source.TWITTER}
    return sources


def _write_metadata_sidecar(item: MediaItem, video_path: Path) -> None:
    meta_path = video_path.with_suffix(".json")
    payload = {
        "platform": item.platform,
        "shortcode": item.shortcode,
        "slide": item.slide,
        "username": item.username,
        "source": item.source.value,
        "caption": item.caption,
        "taken_at": item.taken_at.isoformat(),
        "likes": item.likes,
        "views": item.views,
        "duration": item.duration,
        "url": item.post_url,
    }
    meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _download_thumbnail(adapter: InstagramAdapter, url: str, dest: Path) -> None:
    part = dest.with_suffix(".jpg.part")
    try:
        adapter.download_stream(url, part)
        part.replace(dest)
    except Exception as exc:
        logger.debug("Thumbnail download failed for %s: %s", dest.name, exc)
        if part.exists():
            part.unlink()
