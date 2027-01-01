"""Transactional wrapper around the memory repository.

Enforces ownership rules at the data layer so no caller (handler, admin
service, future web panel) can bypass them.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy import or_, select

from app.database.base import session_scope
from app.database.models import Memory, MemoryScope, MemorySource
from app.database.repositories.bundle import Repositories
from app.exceptions import ForbiddenError


class LongTermStore:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def create(
        self,
        scope: str,
        owner_id: int | None,
        content: str,
        *,
        importance: float = 0.5,
        source: str = MemorySource.AUTO.value,
        memory_key: str | None = None,
    ) -> Memory:
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.memories.create(
                scope=scope,
                owner_id=owner_id,
                content=content,
                importance=importance,
                source=source,
                memory_key=memory_key,
            )

    async def list_active(self, scope: str, owner_id: int | None = None) -> list[Memory]:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            return await repos.memories.list_active(scope, owner_id)

    async def get_by_id(self, memory_id: int) -> Memory | None:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            return await repos.memories.get_by_id(memory_id)

    async def update(
        self,
        memory_id: int,
        *,
        content: str | None = None,
        importance: float | None = None,
    ) -> Memory | None:
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.memories.update_content(
                memory_id, content=content, importance=importance
            )

    async def find_by_keys(self, scope: str, owner_id: int | None, keys: list[str]) -> dict[str, Memory]:
        """Active memories whose memory_key exactly matches any given key."""
        if not keys:
            return {}

        async with self._sessionmaker() as session:
            stmt = select(Memory).where(
                Memory.scope == scope,
                Memory.active.is_(True),
                Memory.memory_key.in_(keys),
            )
            if scope == MemoryScope.USER.value or scope == MemoryScope.GROUP.value:
                stmt = stmt.where(Memory.owner_id == owner_id)
            else:
                stmt = stmt.where(Memory.owner_id.is_(None))
            rows = list((await session.execute(stmt)).scalars().all())
            return {m.memory_key: m for m in rows if m.memory_key}

    async def all_active_for_owner_scopes(
        self, telegram_user_id: int, chat_id: int | None
    ) -> list[Memory]:
        """User + Group(chat) + Global memories in one single session pass."""
        async with self._sessionmaker() as session:
            conditions = [
                (Memory.scope == MemoryScope.USER.value) & (Memory.owner_id == telegram_user_id),
                (Memory.scope == MemoryScope.GLOBAL.value) & Memory.owner_id.is_(None),
            ]
            if chat_id is not None:
                conditions.append(
                    (Memory.scope == MemoryScope.GROUP.value) & (Memory.owner_id == chat_id)
                )
            stmt = (
                select(Memory)
                .where(Memory.active.is_(True), or_(*conditions))
                .order_by(Memory.importance.desc(), Memory.created_at.desc())
            )
            return list((await session.execute(stmt)).scalars().all())

    async def soft_delete_owned(self, telegram_user_id: int, memory_id: int) -> bool:
        """Delete a memory ONLY if it belongs to the calling user."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            memory = await repos.memories.get_by_id(memory_id)
            if (
                memory is None
                or not memory.active
                or memory.scope != MemoryScope.USER.value
                or memory.owner_id != telegram_user_id
            ):
                raise ForbiddenError("memory does not belong to this user")
            return await repos.memories.soft_delete(memory_id)

    async def delete_all_user(self, telegram_user_id: int) -> int:
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.memories.delete_all(MemoryScope.USER.value, telegram_user_id)

    async def delete_all_group(self, chat_id: int) -> int:
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.memories.delete_all(MemoryScope.GROUP.value, chat_id)

    async def count_user(self, telegram_user_id: int) -> int:
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            return await repos.memories.count_active(MemoryScope.USER.value, telegram_user_id)

    async def evict_lowest_importance_auto(
        self, telegram_user_id: int
    ) -> Memory | None:
        """Soft-delete the weakest auto-sourced USER memory; returns it or None."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            actives = sorted(
                await repos.memories.list_active(MemoryScope.USER.value, telegram_user_id),
                key=lambda m: (float(m.importance), m.id),
            )
            autos = [m for m in actives if m.source == MemorySource.AUTO.value]
            if not autos:
                return None
            target = autos[0]
            await repos.memories.soft_delete(target.id)
            return target