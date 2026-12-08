from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EventType(str, Enum):
    JOB_STARTED = "job_started"
    TARGET_STARTED = "target_started"
    ITEM_DISCOVERED = "item_discovered"
    ITEM_PROGRESS = "item_progress"
    ITEM_DOWNLOADED = "item_downloaded"
    ITEM_SKIPPED = "item_skipped"
    ITEM_FAILED = "item_failed"
    BLOCKED = "blocked"
    PAUSED = "paused"
    RESUMED = "resumed"
    CANCELLED = "cancelled"
    JOB_FINISHED = "job_finished"
    LOG = "log"


class ProgressEvent(BaseModel):
    type: EventType
    job_id: str | None = None
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    data: dict[str, Any] = Field(default_factory=dict)


EventHandler = Callable[[ProgressEvent], None]


class EventBus:
    """Thread-safe publish/subscribe event bus for CLI and web SSE."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[EventHandler] = []

    def subscribe(self, handler: EventHandler) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._subscribers:
                    self._subscribers.remove(handler)

        return unsubscribe

    def emit(self, event: ProgressEvent) -> None:
        with self._lock:
            handlers = list(self._subscribers)
        for handler in handlers:
            handler(event)
