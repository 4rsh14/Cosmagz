"""Group persistence."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import Group


class GroupRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_chat_id(self, chat_id: int) -> Group | None:
        stmt = select(Group).where(Group.telegram_chat_id == chat_id)
        result = await self.session.scalars(stmt)
        return result.one_or_none()

    async def get_by_id(self, group_id: int) -> Group | None:
        return await self.session.get(Group, group_id)

    def _dialect_insert(self):
        bind = self.session.get_bind()
        if bind.dialect.name == "postgresql":
            return pg_insert(Group)
        return sqlite_insert(Group)

    async def upsert(
        self,
        chat_id: int,
        *,
        title: str | None = None,
        type: str = "group",
        default_bot_enabled: bool = True,
    ) -> tuple[Group, bool]:
        """Atomic get-or-create (fixes the SELECT-then-INSERT race).

        Inserts with ON CONFLICT DO NOTHING on telegram_chat_id; if no row
        came back, the row already existed (or a concurrent transaction just
        created it) so we re-select it. Semantics are unchanged: an existing
        group's title is refreshed, ``created`` is True only when this call
        inserted the row.
        """
        stmt = (
            self._dialect_insert()
            .values(
                telegram_chat_id=chat_id,
                title=title,
                type=type,
                bot_enabled=default_bot_enabled,
            )
            .on_conflict_do_nothing(index_elements=["telegram_chat_id"])
            .returning(Group)
        )
        group = (await self.session.scalars(stmt)).one_or_none()
        if group is not None:
            return group, True
        group = await self.get_by_chat_id(chat_id)
        if group is None:  # pragma: no cover — concurrent insert won and committed
            raise RuntimeError(f"group {chat_id} vanished during upsert")
        if title and group.title != title:
            group.title = title
            group.updated_at = utcnow()
            await self.session.flush()
        return group, False

    async def set_enabled(self, group_id: int, enabled: bool) -> None:
        stmt = (
            update(Group)
            .where(Group.id == group_id)
            .values(bot_enabled=enabled, updated_at=utcnow())
        )
        await self.session.execute(stmt)

    async def enable_all(self) -> int:
        stmt = (
            update(Group)
            .where(Group.bot_enabled.is_(False))
            .values(bot_enabled=True, updated_at=utcnow())
        )
        res = await self.session.execute(stmt)
        return int(res.rowcount or 0)

    async def set_context_limit(self, group_id: int, limit: int | None) -> None:
        stmt = (
            update(Group)
            .where(Group.id == group_id)
            .values(context_limit=limit, updated_at=utcnow())
        )
        await self.session.execute(stmt)

    async def update_settings(self, group_id: int, settings: dict[str, Any]) -> None:
        stmt = (
            update(Group)
            .where(Group.id == group_id)
            .values(settings=settings, updated_at=utcnow())
        )
        await self.session.execute(stmt)

    async def count_all(self) -> int:
        stmt = select(func.count(Group.id))
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def count_by_type(self) -> dict[str, int]:
        stmt = select(Group.type, func.count(Group.id)).group_by(Group.type)
        rows = await self.session.execute(stmt)
        return {str(t or "group"): int(c) for t, c in rows.all()}

    async def list_chats(
        self, limit: int = 20, offset: int = 0, chat_type: str = "all"
    ) -> list[Group]:
        stmt = select(Group).order_by(Group.updated_at.desc())
        if chat_type and chat_type.lower() != "all":
            stmt = stmt.where(Group.type == chat_type.lower())
        stmt = stmt.offset(offset).limit(limit)
        result = await self.session.scalars(stmt)
        return list(result.all())
