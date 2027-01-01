"""Key pool management for multi-key round-robin and rate limit/error tracking."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Sequence

from app.exceptions import ProviderError
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


def mask_key(key: str) -> str:
    """Mask an API key for safe logging."""
    if not key:
        return "<empty>"
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}...{key[-4:]}"


@dataclass
class KeyState:
    key: str
    cooldown_until: float = 0.0
    is_disabled: bool = False
    disabled_at: float = 0.0
    failure_count: int = 0
    total_calls: int = 0

    def is_available(self, now: float) -> bool:
        return not self.is_disabled and self.cooldown_until <= now


class KeyPool:
    def __init__(
        self,
        provider_name: str,
        keys: Sequence[str] | str | None = None,
        *,
        default_cooldown_seconds: float = 60.0,
    ) -> None:
        self._provider_name = provider_name
        self._default_cooldown_seconds = max(0.1, default_cooldown_seconds)
        self._lock = asyncio.Lock()
        self._index: int = 0

        parsed_keys: list[str] = []
        if isinstance(keys, str):
            parsed_keys = [k.strip() for k in keys.split(",") if k.strip()]
        elif keys:
            for item in keys:
                if isinstance(item, str):
                    for sub in item.split(","):
                        k_str = sub.strip()
                        if k_str:
                            parsed_keys.append(k_str)

        # Deduplicate while preserving order
        seen: set[str] = set()
        deduped: list[str] = []
        for k in parsed_keys:
            if k not in seen:
                seen.add(k)
                deduped.append(k)

        self._keys: list[KeyState] = [KeyState(key=k) for k in deduped]

    @property
    def has_keys(self) -> bool:
        return len(self._keys) > 0

    @property
    def total_keys(self) -> int:
        return len(self._keys)

    @property
    def all_keys(self) -> list[str]:
        return [k.key for k in self._keys]

    async def get_next_key(self) -> str | None:
        """Select next healthy key using round-robin.

        Returns None if no keys are configured.
        Raises ProviderError if all configured keys are disabled or in cooldown.
        """
        if not self._keys:
            return None

        async with self._lock:
            now = time.monotonic()
            n = len(self._keys)

            if all(k.is_disabled for k in self._keys):
                oldest_disabled = min((k.disabled_at for k in self._keys if k.disabled_at > 0), default=0.0)
                if oldest_disabled > 0 and (now - oldest_disabled) >= self._default_cooldown_seconds:
                    logger.warning(
                        "Auto-recovering disabled API keys after cooldown",
                        extra={"provider": self._provider_name},
                    )
                    for k in self._keys:
                        k.is_disabled = False
                        k.failure_count = 0
                        k.disabled_at = 0.0
                else:
                    raise ProviderError(
                        f"All API keys for provider '{self._provider_name}' are disabled / invalid (401/403)"
                    )

            for i in range(n):
                idx = (self._index + i) % n
                state = self._keys[idx]
                if state.is_available(now):
                    state.total_calls += 1
                    self._index = (idx + 1) % n
                    return state.key

            min_cooldown = min(
                (k.cooldown_until - now for k in self._keys if not k.is_disabled),
                default=self._default_cooldown_seconds,
            )
            retry_delay = max(0.1, min_cooldown)
            raise ProviderError(
                f"All API keys for provider '{self._provider_name}' are currently in cooldown (429); "
                f"retry after {retry_delay:.1f}s"
            )

    async def mark_rate_limited(self, key: str | None, retry_after: float | None = None) -> None:
        """Place a key on cooldown due to rate-limiting (HTTP 429)."""
        if not key:
            return

        async with self._lock:
            for state in self._keys:
                if state.key == key:
                    cooldown = retry_after if (retry_after is not None and retry_after > 0) else self._default_cooldown_seconds
                    state.cooldown_until = time.monotonic() + cooldown
                    state.failure_count += 1
                    logger.warning(
                        "API key marked rate limited",
                        extra={
                            "provider": self._provider_name,
                            "key": mask_key(key),
                            "cooldown_seconds": cooldown,
                            "failure_count": state.failure_count,
                        },
                    )
                    break

    async def mark_invalid(self, key: str | None) -> None:
        """Permanently disable an invalid / revoked key (HTTP 401/403)."""
        if not key:
            return

        async with self._lock:
            for state in self._keys:
                if state.key == key:
                    state.is_disabled = True
                    state.disabled_at = time.monotonic()
                    state.failure_count += 1
                    logger.error(
                        "API key marked invalid/disabled",
                        extra={
                            "provider": self._provider_name,
                            "key": mask_key(key),
                            "failure_count": state.failure_count,
                        },
                    )
                    break
