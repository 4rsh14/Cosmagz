"""Tests for cache utilities."""

import time
import pytest
from app.utils.cache import TTLCache, CacheRegistry, make_cache_registry


def test_ttl_cache_basic_and_expiration():
    cache = TTLCache(ttl_seconds=0.1, max_size=10)
    cache.set("k1", "v1")
    assert cache.get("k1") == "v1"
    time.sleep(0.15)
    assert cache.get("k1") is None


def test_ttl_cache_lru_eviction():
    cache = TTLCache(ttl_seconds=60.0, max_size=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("c", 3)  # Evicts "a"
    assert cache.get("a") is None
    assert cache.get("b") == 2
    assert cache.get("c") == 3


def test_ttl_cache_invalidate_and_clear():
    cache = TTLCache(ttl_seconds=60.0, max_size=10)
    cache.set("k1", "v1")
    cache.set("k2", "v2")
    cache.invalidate("k1")
    assert cache.get("k1") is None
    assert cache.get("k2") == "v2"
    cache.clear()
    assert cache.get("k2") is None


def test_cache_registry():
    registry = make_cache_registry(default_ttl=30.0)
    c1 = registry.get_cache("users")
    c2 = registry.get_cache("users")
    assert c1 is c2
    c1.set(123, "alice")
    assert c2.get(123) == "alice"
    c1.clear()
    assert c2.get(123) is None