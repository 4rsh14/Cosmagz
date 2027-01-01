"""Bot-to-Bot interaction guard with loop prevention and strict rate limiting.

Implements Telegram's official Loop Prevention Requirements for Bot-to-Bot mode:
1. Self-exclusion: Cosmagz never interacts with itself.
2. Explicit summon only: External bots can only trigger Cosmagz when explicitly mentioned or replied to.
3. Per-bot sliding rate limits: Maximum 3 requests per 60 seconds per external bot.
4. Chain depth termination: Maximum 3 consecutive bot turns in a reply thread.
5. Content deduplication: Suppress repeated messages from the same bot within 60 seconds.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from aiogram.types import Message, User as TgUser

from app.utils.cache import TTLCache
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class BotToBotGuard:
    def __init__(
        self,
        *,
        max_rate_per_minute: int = 3,
        max_chain_depth: int = 3,
        dedupe_window_seconds: float = 60.0,
    ) -> None:
        self._max_rate = max_rate_per_minute
        self._max_chain_depth = max_chain_depth
        self._rate_timestamps: dict[int, list[float]] = {}
        self._dedupe_cache = TTLCache(ttl_seconds=dedupe_window_seconds, max_size=1024)

    def allow_bot_message(
        self,
        message: Message,
        bot_user: TgUser,
        cosmagz_bot_id: int | None,
        *,
        trigger_names: list[str] | None = None,
    ) -> tuple[bool, str]:
        # 1. Never respond to Cosmagz itself
        if cosmagz_bot_id is not None and bot_user.id == cosmagz_bot_id:
            return False, "self_bot"

        text = (message.text or message.caption or "").strip()
        if not text:
            return False, "empty_bot_message"

        # 2. Check if Cosmagz is explicitly summoned
        is_reply_to_cosmagz = bool(
            message.reply_to_message
            and message.reply_to_message.from_user
            and cosmagz_bot_id is not None
            and message.reply_to_message.from_user.id == cosmagz_bot_id
        )

        lowered_text = text.lower()
        is_mentioned = False
        if trigger_names:
            for t_name in trigger_names:
                if t_name.lower() in lowered_text:
                    is_mentioned = True
                    break

        if not is_reply_to_cosmagz and not is_mentioned:
            return False, "not_summoned"

        # 3. Content deduplication
        text_hash = hashlib.sha256(f"{bot_user.id}:{text}".encode("utf-8")).hexdigest()
        if self._dedupe_cache.get(text_hash) is not None:
            logger.info("bot-to-bot deduplicated repeated message", extra={"external_bot_id": bot_user.id})
            return False, "duplicate"

        now = time.monotonic()

        # 4. Rate limiting per external bot
        timestamps = self._rate_timestamps.setdefault(bot_user.id, [])
        self._rate_timestamps[bot_user.id] = [t for t in timestamps if now - t < 60.0]
        if len(self._rate_timestamps[bot_user.id]) >= self._max_rate:
            logger.warning(
                "bot-to-bot rate limit exceeded",
                extra={"external_bot_id": bot_user.id, "username": bot_user.username},
            )
            return False, "rate_limited"
        self._rate_timestamps[bot_user.id].append(now)
        self._dedupe_cache.set(text_hash, True)

        # 5. Check reply chain depth if replied
        if message.reply_to_message:
            chain_depth = 1
            curr = message.reply_to_message
            while curr and getattr(curr, "reply_to_message", None) and chain_depth < 10:
                sender = curr.from_user
                if sender and sender.is_bot:
                    chain_depth += 1
                curr = curr.reply_to_message

            if chain_depth > self._max_chain_depth:
                logger.info(
                    "bot-to-bot chain depth limit reached, terminating loop",
                    extra={"chain_depth": chain_depth, "external_bot_id": bot_user.id},
                )
                return False, "chain_depth_exceeded"

        return True, "ok"
