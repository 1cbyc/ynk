"""Rate limiting and retry backoff for ynk. Built by github.com/1cbyc."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable


class RateLimiter:
    """Enforces randomized delays between requests and exponential backoff."""

    def __init__(
        self,
        min_delay: float = 2.0,
        max_delay: float = 5.0,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.min_delay = max(0.0, min_delay)
        self.max_delay = max(self.min_delay, max_delay)
        self._sleep = sleep_fn or time.sleep
        self._lock = threading.Lock()
        self._last_request: float | None = None

    def wait(self, cancel_event: threading.Event | None = None) -> None:
        delay = random.uniform(self.min_delay, self.max_delay)
        if delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if self._last_request is not None:
                elapsed = now - self._last_request
                remaining = delay - elapsed
            else:
                remaining = 0.0
            self._last_request = now + max(0.0, remaining)
        if remaining > 0:
            self._interruptible_sleep(remaining, cancel_event)

    def backoff(
        self,
        attempt: int,
        base: float = 2.0,
        cap: float = 60.0,
        cancel_event: threading.Event | None = None,
    ) -> float:
        raw = min(cap, base * float(2 ** max(0, attempt)))
        jittered = float(raw * random.uniform(0.8, 1.2))
        self._interruptible_sleep(jittered, cancel_event)
        return jittered

    def _interruptible_sleep(
        self,
        seconds: float,
        cancel_event: threading.Event | None,
    ) -> None:
        if cancel_event is None:
            self._sleep(seconds)
            return
        cancel_event.wait(timeout=seconds)
