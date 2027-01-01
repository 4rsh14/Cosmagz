"""Long-term memory persistence (scopes: USER / GROUP / GLOBAL)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import Memory, MemoryScope


class MemoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        scope: str,
        owner_id: int | None,
        content: str,
        *,
        importance: float = 0.5,
        source: str = "auto",
        memory_key: str | None = None,
    ) -> Memory:
        memory = Memory(
            scope=MemoryScope(scope).value,
            owner_id=owner_id if scope != MemoryScope.GLOBAL.value else None,
            content=content,
            importance=max(0.0, min(1.0, importance)),
            source=source,
            memory_key=memory_key,
        )
        self.session.add(memory)
        await self.session.flush()
        return memory

    async def get_by_id(self, memory_id: int) -> Memory | None:
        return await self.session.get(Memory, memory_id)

    async def list_active(
        self, scope: str, owner_id: int | None = None
    ) -> list[Memory]:
        """All active memories for one scope+owner (GLOBAL ignores owner)."""
        stmt = select(Memory).where(
            Memory.scope == scope,
            Memory.active.is_(True),
        )
        if scope == MemoryScope.USER.value or scope == MemoryScope.GROUP.value:
            stmt = stmt.where(Memory.owner_id == owner_id)
        else:
            stmt = stmt.where(Memory.owner_id.is_(None))
        stmt = stmt.order_by(Memory.importance.desc(), Memory.id)
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def update_content(
        self,
        memory_id: int,
        *,
        content: str | None = None,
        importance: float | None = None,
        memory_key: str | None = None,
    ) -> Memory | None:
        values: dict[str, Any] = {"updated_at": utcnow()}
        if content is not None:
            values["content"] = content
        if importance is not None:
            values["importance"] = max(0.0, min(1.0, importance))
        if memory_key is not None:
            values["memory_key"] = memory_key
        stmt = update(Memory).where(Memory.id == memory_id).values(**values)
        await self.session.execute(stmt)
        return await self.get_by_id(memory_id)

    async def soft_delete(self, memory_id: int) -> bool:
        stmt = (
            update(Memory)
            .where(Memory.id == memory_id)
            .values(active=False, updated_at=utcnow())
        )
        result = await self.session.execute(stmt)
        return bool(result.rowcount)

    async def soft_delete_many(self, memory_ids: list[int]) -> int:
        if not memory_ids:
            return 0
        stmt = (
            update(Memory)
            .where(Memory.id.in_(memory_ids))
            .values(active=False, updated_at=utcnow())
        )
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)

    async def delete_all(self, scope: str, owner_id: int | None = None) -> int:
        """Soft-delete every active memory in a scope (user /forget_me)."""
        stmt = (
            update(Memory)
            .where(Memory.scope == scope, Memory.active.is_(True))
            .values(active=False, updated_at=utcnow())
        )
        if scope == MemoryScope.GLOBAL.value:
            stmt = stmt.where(Memory.owner_id.is_(None))
        else:
            stmt = stmt.where(Memory.owner_id == owner_id)
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)

    async def count_active(self, scope: str, owner_id: int | None = None) -> int:
        stmt = select(func.count(Memory.id)).where(
            Memory.scope == scope, Memory.active.is_(True)
        )
        if scope == MemoryScope.GLOBAL.value:
            stmt = stmt.where(Memory.owner_id.is_(None))
        else:
            stmt = stmt.where(Memory.owner_id == owner_id)
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def count_all_by_scope(self) -> dict[str, int]:
        stmt = (
            select(Memory.scope, func.count(Memory.id))
            .where(Memory.active.is_(True))
            .group_by(Memory.scope)
        )
        rows = await self.session.execute(stmt)
        return {scope: int(count) for scope, count in rows.all()}
