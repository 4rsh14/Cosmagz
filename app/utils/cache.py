"""Tiny in-process TTL cache.

The database is ALWAYS the source of truth; this cache only absorbs hot-path
reads (subscription lookups, group settings, plan definitions). It is
intentionally process-local: a multi-instance deployment should replace it
with Redis, but v1 runs as a single polling process.
"""

from __future__ import annotations

import time
from typing import Any


class TTLCache:
    def __init__(self, ttl_seconds: float = 30.0, max_size: int = 4096) -> None:
        self._ttl = ttl_seconds
        self._max_size = max_size
        self._data: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at < time.monotonic():
            self._data.pop(key, None)
            return None
        return value

    def set(self, key: Any, value: Any, ttl_seconds: float | None = None) -> None:
        if len(self._data) >= self._max_size:
            self._purge_expired()
        if len(self._data) >= self._max_size:  # still full -> drop oldest insert order
            oldest = next(iter(self._data))
            self._data.pop(oldest, None)
        self._data[key] = ((time.monotonic() + (ttl_seconds or self._ttl)), value)

    def invalidate(self, key: Any) -> None:
        self._data.pop(key, None)

    def clear(self) -> None:
        self._data.clear()

    def _purge_expired(self) -> None:
        now = time.monotonic()
        expired = [k for k, (exp, _) in self._data.items() if exp < now]
        for key in expired:
            self._data.pop(key, None)


class CacheRegistry:
    """Named cache buckets shared across services."""

    def __init__(self) -> None:
        self._caches: dict[str, TTLCache] = {}

    def get_cache(self, name: str, ttl_seconds: float = 30.0) -> TTLCache:
        if name not in self._caches:
            self._caches[name] = TTLCache(ttl_seconds=ttl_seconds)
        return self._caches[name]


def make_cache_registry(default_ttl: float = 30.0) -> CacheRegistry:
    registry = CacheRegistry()
    # Warm the standard buckets so all services share identical TTLs.
    registry.get_cache("users", default_ttl)
    registry.get_cache("groups", default_ttl)
    registry.get_cache("plans", 300.0)
    return registry
