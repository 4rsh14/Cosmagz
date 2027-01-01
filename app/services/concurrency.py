"""Concurrency and locking service for Telegram chats and heavy tool executions."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class ConcurrencyManager:
    """Manages chat-level and user-level concurrency locks and debouncing to prevent tool spam and race conditions."""

    def __init__(self, default_timeout: float = 0.05, debounce_window_s: float = 0.5) -> None:
        self._default_timeout = default_timeout
        self._debounce_window_s = debounce_window_s
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._user_locks: dict[int, asyncio.Lock] = {}
        self._last_request_time: dict[int, float] = {}
        self._guard = asyncio.Lock()

    async def _get_chat_lock(self, chat_id: int) -> asyncio.Lock:
        async with self._guard:
            if chat_id not in self._chat_locks:
                self._chat_locks[chat_id] = asyncio.Lock()
            return self._chat_locks[chat_id]

    async def _get_user_lock(self, user_id: int) -> asyncio.Lock:
        async with self._guard:
            if user_id not in self._user_locks:
                self._user_locks[user_id] = asyncio.Lock()
            return self._user_locks[user_id]

    def is_chat_busy(self, chat_id: int) -> bool:
        lock = self._chat_locks.get(chat_id)
        return lock.locked() if lock is not None else False

    def is_user_busy(self, user_id: int) -> bool:
        lock = self._user_locks.get(user_id)
        return lock.locked() if lock is not None else False

    @asynccontextmanager
    async def try_acquire(
        self,
        chat_id: int,
        user_id: int | None = None,
        timeout: float | None = None,
    ) -> AsyncGenerator[bool, None]:
        """Try to acquire chat-level (and optional user-level) lock.

        Yields True if acquired, False if the chat/user already has a running generation or tool task.
        """
        acquire_timeout = timeout if timeout is not None else self._default_timeout
        now = time.monotonic()

        # Check debounce
        last_time = self._last_request_time.get(chat_id, 0.0)
        if (now - last_time) < self._debounce_window_s and self.is_chat_busy(chat_id):
            logger.debug("chat request debounced", extra={"chat_id": chat_id})
            yield False
            return

        chat_lock = await self._get_chat_lock(chat_id)
        chat_acquired = False
        user_lock = await self._get_user_lock(user_id) if user_id is not None else None
        user_acquired = False

        try:
            try:
                await asyncio.wait_for(chat_lock.acquire(), timeout=acquire_timeout)
                chat_acquired = True
            except (asyncio.TimeoutError, TimeoutError):
                chat_acquired = False

            if not chat_acquired:
                yield False
                return

            if user_lock is not None:
                try:
                    await asyncio.wait_for(user_lock.acquire(), timeout=acquire_timeout)
                    user_acquired = True
                except (asyncio.TimeoutError, TimeoutError):
                    user_acquired = False

                if not user_acquired:
                    yield False
                    return

            self._last_request_time[chat_id] = time.monotonic()
            yield True

        finally:
            if user_acquired and user_lock is not None:
                user_lock.release()
            if chat_acquired:
                chat_lock.release()

            # Periodic cleanup of unlocked entries to bound memory usage
            if len(self._chat_locks) > 2000:
                async with self._guard:
                    self._chat_locks = {
                        cid: lock for cid, lock in self._chat_locks.items() if lock.locked()
                    }
                    self._user_locks = {
                        uid: lock for uid, lock in self._user_locks.items() if lock.locked()
                    }
