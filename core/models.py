from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

Platform = Literal["instagram", "threads", "youtube", "twitter"]


class Source(str, Enum):
    POSTS = "posts"
    REELS = "reels"
    STORIES = "stories"
    HIGHLIGHTS = "highlights"
    TAGGED = "tagged"
    THREADS = "threads"
    YOUTUBE = "youtube"
    TWITTER = "twitter"


class VideoQuality(str, Enum):
    BEST = "best"
    P720 = "720p"
    P480 = "480p"
    P360 = "360p"
    MP3 = "mp3"


class VideoVariant(BaseModel):
    url: str
    width: int | None = None
    height: int | None = None


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ItemStatus(str, Enum):
    DOWNLOADED = "downloaded"
    SKIPPED = "skipped"
    FAILED = "failed"


class Target(BaseModel):
    kind: Literal["profile", "post"]
    value: str
    platform: Platform = "instagram"
    username: str | None = None


class ProfileInfo(BaseModel):
    username: str
    full_name: str = ""
    profile_pic_url: str | None = None
    media_count: int = 0
    is_private: bool = False
    followed_by_viewer: bool = False
    platform: Platform = "instagram"


class MediaItem(BaseModel):
    shortcode: str
    slide: int = 0
    username: str
    source: Source
    video_url: str
    thumbnail_url: str | None = None
    taken_at: datetime
    duration: float | None = None
    caption: str = ""
    likes: int | None = None
    views: int | None = None
    highlight_title: str | None = None
    post_url: str = ""
    is_carousel: bool = False
    width: int | None = None
    height: int | None = None
    variants: list[VideoVariant] = Field(default_factory=list)
    platform: Platform = "instagram"


class DownloadOptions(BaseModel):
    posts: bool = True
    reels: bool = True
    stories: bool = False
    highlights: bool = False
    tagged: bool = False
    since: date | None = None
    until: date | None = None
    limit: int | None = Field(default=None, ge=1)
    min_duration: float | None = Field(default=None, ge=0.0)
    max_duration: float | None = Field(default=None, ge=0.0)
    oldest_first: bool = False
    quality: VideoQuality = VideoQuality.BEST
    output_dir: Path | None = None
    template: str | None = None
    metadata: bool = False
    thumbnails: bool = False
    dry_run: bool = False


class ArchivedItem(BaseModel):
    shortcode: str
    slide: int
    username: str
    source: str
    path: str
    bytes: int
    taken_at: str
    downloaded_at: str
    status: str


class JobRecord(BaseModel):
    id: str
    input: str
    options_json: str
    status: JobStatus
    created_at: str
    finished_at: str | None = None
    found: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    error: str | None = None


class TargetPreview(BaseModel):
    target: Target
    profile: ProfileInfo | None = None
    counts_by_source: dict[str, int] = Field(default_factory=dict)
    total_videos: int = 0
    items: list[MediaItem] = Field(default_factory=list)
    error: str | None = None
