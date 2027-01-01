"""Business Service — manages Telegram Business connections (Secretary Mode)."""

from __future__ import annotations

from typing import Any
from aiogram.types import BusinessConnection

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class BusinessService:
    """Maintains active Telegram Business connection state in-memory."""

    def __init__(self) -> None:
        self._connections: dict[str, dict[str, Any]] = {}
        self._user_connections: dict[int, str] = {}

    def update_connection(self, conn: BusinessConnection) -> None:
        conn_id = conn.id
        is_enabled = bool(getattr(conn, "is_enabled", False))
        user_id = conn.user.id if conn.user else 0

        if is_enabled:
            self._connections[conn_id] = {
                "id": conn_id,
                "user_id": user_id,
                "user_chat_id": conn.user_chat_id,
                "can_reply": bool(getattr(conn, "can_reply", True)),
                "is_enabled": True,
                "date": conn.date,
            }
            if user_id:
                self._user_connections[user_id] = conn_id
            logger.info("business connection established/updated", extra={"conn_id": conn_id, "user_id": user_id})
        else:
            self._connections.pop(conn_id, None)
            if user_id:
                self._user_connections.pop(user_id, None)
            logger.info("business connection disabled/removed", extra={"conn_id": conn_id, "user_id": user_id})

    def get_connection(self, conn_id: str) -> dict[str, Any] | None:
        return self._connections.get(conn_id)

    def can_reply(self, conn_id: str) -> bool:
        conn = self._connections.get(conn_id)
        if conn is None:
            # If not tracked yet, default to True (Telegram only sends business_message if active)
            return True
        return conn.get("can_reply", True)
