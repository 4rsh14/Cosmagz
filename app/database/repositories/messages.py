"""Short-term context message persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import Message


class MessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _dialect_insert(self):
        bind = self.session.get_bind()
        if bind.dialect.name == "postgresql":
            return pg_insert(Message)
        return sqlite_insert(Message)

    async def add(
        self,
        chat_id: int,
        telegram_message_id: int,
        *,
        telegram_user_id: int | None = None,
        username: str | None = None,
        display_name: str | None = None,
        text: str | None = None,
        reply_to_message_id: int | None = None,
        message_type: str = "text",
        sent_at: datetime | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Message | None:
        """Insert a context message. Returns the row, or None on duplicates."""
        stmt = (
            self._dialect_insert()
            .values(
                chat_id=chat_id,
                telegram_message_id=telegram_message_id,
                telegram_user_id=telegram_user_id,
                username=username,
                display_name=display_name,
                text=text,
                sent_at=sent_at or utcnow(),
                reply_to_message_id=reply_to_message_id,
                message_type=message_type,
                meta=meta or {},
            )
            .on_conflict_do_nothing(
                index_elements=["chat_id", "telegram_message_id"]
            )
            .returning(Message)
        )
        result = await self.session.scalars(stmt)
        return result.one_or_none()

    async def get_recent(self, chat_id: int, limit: int) -> list[Message]:
        """Most recent ``limit`` messages ordered oldest-first."""
        stmt = (
            select(Message)
            .where(Message.chat_id == chat_id)
            .order_by(Message.id.desc())
            .limit(limit)
        )
        result = await self.session.scalars(stmt)
        rows = list(result.all())
        rows.reverse()
        return rows

    async def get_by_telegram_ids(
        self, chat_id: int, telegram_message_ids: list[int]
    ) -> dict[int, Message]:
        if not telegram_message_ids:
            return {}
        stmt = select(Message).where(
            Message.chat_id == chat_id,
            Message.telegram_message_id.in_(telegram_message_ids),
        )
        result = await self.session.scalars(stmt)
        return {msg.telegram_message_id: msg for msg in result.all()}

    async def prune_keep_latest(self, chat_id: int, keep: int) -> int:
        """Delete all but the newest ``keep`` messages for a chat."""
        subquery = (
            select(Message.id)
            .where(Message.chat_id == chat_id)
            .order_by(Message.id.desc())
            .limit(keep)
        )
        stmt = delete(Message).where(
            Message.chat_id == chat_id, Message.id.not_in(subquery)
        )
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)

    async def prune_all_chats(self, keep_per_chat: int) -> int:
        """Retention across every chat; run periodically."""
        stmt = select(Message.chat_id).distinct()
        result = await self.session.scalars(stmt)
        chat_ids = list(result.all())
        total = 0
        for chat_id in chat_ids:
            total += await self.prune_keep_latest(chat_id, keep_per_chat)
        return total

    async def get_recent_by_user(
        self, chat_id: int, telegram_user_id: int, limit: int
    ) -> list[Message]:
        """Most recent ``limit`` messages from a specific user in a chat."""
        stmt = (
            select(Message)
            .where(
                Message.chat_id == chat_id,
                Message.telegram_user_id == telegram_user_id,
            )
            .order_by(Message.id.desc())
            .limit(limit)
        )
        result = await self.session.scalars(stmt)
        rows = list(result.all())
        rows.reverse()
        return rows

    async def count_all(self) -> int:
        stmt = select(func.count(Message.id))
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def count_since(self, since: datetime) -> int:
        stmt = select(func.count(Message.id)).where(Message.sent_at >= since)
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def delete_by_telegram_ids(
        self, chat_id: int, telegram_message_ids: list[int]
    ) -> int:
        if not telegram_message_ids:
            return 0
        stmt = delete(Message).where(
            Message.chat_id == chat_id,
            Message.telegram_message_id.in_(telegram_message_ids),
        )
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)
