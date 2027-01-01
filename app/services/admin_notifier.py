"""Operational alerts to the super admin via Telegram DM.

Deliberately independent from aiogram/SQLAlchemy so it still works when the
bot fails during startup or loses database access. Uses aiohttp directly and
honours TELEGRAM_PROXY_URL. Notifications are throttled per category so a
flapping provider cannot flood the admin.
"""

from __future__ import annotations

import time
from typing import Any

import aiohttp

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

_DEFAULT_THROTTLE_SECONDS = 60.0
_MAX_TEXT = 3500


class AdminNotifier:
    def __init__(
        self,
        bot_token: str | None,
        admin_telegram_id: int | None,
        proxy_url: str | None = None,
        *,
        enabled: bool = True,
        throttle_seconds: float = _DEFAULT_THROTTLE_SECONDS,
    ) -> None:
        self._token = bot_token or ""
        self._admin_id = admin_telegram_id
        self._proxy = proxy_url
        self._enabled = enabled and bool(self._token) and self._admin_id is not None
        self._throttle = throttle_seconds
        self._last_sent: dict[str, float] = {}

    @property
    def configured(self) -> bool:
        return self._enabled

    def _should_send(self, category: str) -> bool:
        now = time.monotonic()
        last = self._last_sent.get(category, 0.0)
        if now - last < self._throttle:
            return False
        self._last_sent[category] = now
        return True

    async def notify(
        self,
        text: str,
        *,
        category: str = "general",
        force: bool = False,
    ) -> bool:
        """Send an alert; returns True when a message was actually sent."""
        if not self._enabled:
            return False
        if not force and not self._should_send(category):
            return False
        payload: dict[str, Any] = {
            "chat_id": self._admin_id,
            "text": f"⚠️ کسمگز — {category}\n\n{text[:_MAX_TEXT]}",
            "parse_mode": "",
        }
        connector = None
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            if self._proxy:
                from aiohttp_socks import ProxyConnector

                connector = ProxyConnector.from_url(self._proxy)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                url = f"https://api.telegram.org/bot{self._token}/sendMessage"
                async with session.post(url, json=payload) as response:
                    if response.status != 200:
                        body = (await response.text())[:200]
                        logger.warning(
                            "admin notification failed",
                            extra={"status": response.status, "body": body},
                        )
                        return False
            return True
        except Exception as exc:  # noqa: BLE001 — never let alerts crash the app
            logger.warning("admin notification error: %s", exc)
            return False

    async def notify_exception(
        self,
        exc: BaseException,
        *,
        category: str = "error",
        context: str = "",
        force: bool = False,
    ) -> bool:
        head = f"{type(exc).__name__}: {exc}"
        text = f"Context: {context}\n{head}" if context else head
        return await self.notify(text, category=category, force=force)
