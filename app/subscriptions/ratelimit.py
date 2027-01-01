"""Short-term per-user rate limiting (in-process sliding windows).

Subscription quotas limit total volume; this limits burstiness (spam, double
taps). Single-process by design — a multi-instance deployment should swap in
a Redis-backed implementation behind the same interface.
"""

from __future__ import annotations

import threading
import time
from collections import deque

from app.config.app_config import RateLimitConfig
from app.exceptions import RateLimitExceededError

_MAX_TRACKED_USERS = 50_000


class SlidingWindowLimiter:
    """Thread-safe sliding window counter."""

    def __init__(self, window_seconds: float) -> None:
        self._window = window_seconds
        self._events: dict[int, deque[float]] = {}
        self._lock = threading.Lock()

    def try_acquire(self, key: int, limit: int) -> float | None:
        """Atomically check+record; returns wait seconds if over limit."""
        now = time.monotonic()
        with self._lock:
            events = self._events.setdefault(key, deque())
            cutoff = now - self._window
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= max(1, limit):
                retry_after = events[0] + self._window - now
                return max(0.05, retry_after)
            events.append(now)
            if len(self._events) > _MAX_TRACKED_USERS:
                stale = [k for k, q in self._events.items() if not q or q[0] <= cutoff]
                for k in stale:
                    del self._events[k]
            return None

    def reset(self, key: int) -> None:
        with self._lock:
            self._events.pop(key, None)


class RateLimiter:
    """Per-user limiter combining per-second and per-minute plan windows."""

    def __init__(self) -> None:
        self._per_second = SlidingWindowLimiter(1.0)
        self._per_minute = SlidingWindowLimiter(60.0)

    def acquire(self, telegram_user_id: int, rate_limit: RateLimitConfig) -> None:
        """Raises RateLimitExceededError when either window is exceeded."""
        if rate_limit.per_second is not None:
            wait = self._per_second.try_acquire(telegram_user_id, rate_limit.per_second)
            if wait is not None:
                raise RateLimitExceededError(wait)
        if rate_limit.per_minute is not None:
            wait = self._per_minute.try_acquire(telegram_user_id, rate_limit.per_minute)
            if wait is not None:
                raise RateLimitExceededError(wait)

    def reset_user(self, telegram_user_id: int) -> None:
        self._per_second.reset(telegram_user_id)
        self._per_minute.reset(telegram_user_id)
