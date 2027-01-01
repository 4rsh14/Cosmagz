"""Atomic usage counters for quota enforcement.

Concurrency safety: consumption is a single conditional UPDATE — the row is
incremented only when the result stays within the limit. Two concurrent
requests can never both succeed past the limit, on SQLite and PostgreSQL.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import UsageRecord


DAILY = "daily"
MONTHLY = "monthly"
WEEKLY = "weekly"
BURST = "burst"


class UsageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _dialect_insert(self):
        bind = self.session.get_bind()
        if bind.dialect.name == "postgresql":
            return pg_insert(UsageRecord)
        return sqlite_insert(UsageRecord)

    async def _ensure_row(self, user_id: int, period_type: str, period_key: str) -> None:
        stmt = (
            self._dialect_insert()
            .values(
                user_id=user_id,
                period_type=period_type,
                period_key=period_key,
                requests=0,
                tokens_in=0,
                tokens_out=0,
                total_tokens=0,
            )
            .on_conflict_do_nothing(
                index_elements=["user_id", "period_type", "period_key"]
            )
        )
        await self.session.execute(stmt)

    async def try_consume(
        self, user_id: int, period_type: str, period_key: str, limit: int | None
    ) -> bool:
        """Atomically reserve ``limit``-guarded request(s). Returns success."""
        if limit is not None and limit <= 0:
            return False
        await self._ensure_row(user_id, period_type, period_key)
        conditions = [
            UsageRecord.user_id == user_id,
            UsageRecord.period_type == period_type,
            UsageRecord.period_key == period_key,
        ]
        values: dict[str, Any] = {"requests": UsageRecord.requests + 1}
        if limit is not None:
            conditions.append((UsageRecord.requests + 1) <= limit)
        stmt = update(UsageRecord).where(*conditions).values(**values)
        result = await self.session.execute(stmt)
        return bool(result.rowcount)

    async def refund(self, user_id: int, period_type: str, period_key: str, amount: int = 1) -> None:
        """Return reserved requests to the counter (floored at zero)."""
        if amount <= 0:
            return
        await self._ensure_row(user_id, period_type, period_key)
        stmt = (
            update(UsageRecord)
            .where(
                UsageRecord.user_id == user_id,
                UsageRecord.period_type == period_type,
                UsageRecord.period_key == period_key,
            )
            .values(requests=case((UsageRecord.requests >= amount, UsageRecord.requests - amount), else_=0))
        )
        await self.session.execute(stmt)

    async def consume_additional(
        self, user_id: int, period_type: str, period_key: str, amount: int = 1
    ) -> None:
        """Add extra consumed requests to the counter for heavy queries."""
        if amount <= 0:
            return
        await self._ensure_row(user_id, period_type, period_key)
        stmt = (
            update(UsageRecord)
            .where(
                UsageRecord.user_id == user_id,
                UsageRecord.period_type == period_type,
                UsageRecord.period_key == period_key,
            )
            .values(requests=UsageRecord.requests + amount)
        )
        await self.session.execute(stmt)

    async def add_token_row(
        self,
        user_id: int,
        period_type: str,
        period_key: str,
        tokens_in: int,
        tokens_out: int,
    ) -> None:
        """Record token usage on a single (period_type, period_key) row."""
        total = tokens_in + tokens_out
        await self._ensure_row(user_id, period_type, period_key)
        stmt = (
            update(UsageRecord)
            .where(
                UsageRecord.user_id == user_id,
                UsageRecord.period_type == period_type,
                UsageRecord.period_key == period_key,
            )
            .values(
                tokens_in=UsageRecord.tokens_in + tokens_in,
                tokens_out=UsageRecord.tokens_out + tokens_out,
                total_tokens=UsageRecord.total_tokens + total,
            )
        )
        await self.session.execute(stmt)

    async def get_usage(self, user_id: int, period_type: str, period_key: str) -> UsageRecord | None:
        stmt = select(UsageRecord).where(
            UsageRecord.user_id == user_id,
            UsageRecord.period_type == period_type,
            UsageRecord.period_key == period_key,
        )
        result = await self.session.scalars(stmt)
        return result.one_or_none()

    async def reset_all_for_user(self, user_id: int) -> bool:
        """Zero every usage counter row for a user (all windows/periods)."""
        stmt = (
            update(UsageRecord)
            .where(UsageRecord.user_id == user_id)
            .values(requests=0, tokens_in=0, tokens_out=0, total_tokens=0)
        )
        result = await self.session.execute(stmt)
        return bool(result.rowcount)

    # --- aggregates -------------------------------------------------------

    async def totals(self, period_type: str | None = MONTHLY) -> dict[str, int]:
        stmt = select(
            func.coalesce(func.sum(UsageRecord.requests), 0),
            func.coalesce(func.sum(UsageRecord.tokens_in), 0),
            func.coalesce(func.sum(UsageRecord.tokens_out), 0),
            func.coalesce(func.sum(UsageRecord.total_tokens), 0),
        )
        if period_type:
            stmt = stmt.where(UsageRecord.period_type == period_type)
        result = await self.session.execute(stmt)
        requests, tin, tout, ttotal = result.one()
        return {
            "requests": int(requests),
            "tokens_in": int(tin),
            "tokens_out": int(tout),
            "total_tokens": int(ttotal),
        }

    async def top_users_by_requests(
        self,
        limit: int = 10,
        period_type: str | None = MONTHLY,
        period_key: str | None = None,
    ) -> list[tuple[int, int]]:
        stmt = (
            select(UsageRecord.user_id, func.sum(UsageRecord.requests).label("req"))
            .group_by(UsageRecord.user_id)
            .order_by(func.sum(UsageRecord.requests).desc())
            .limit(limit)
        )
        if period_type:
            stmt = stmt.where(UsageRecord.period_type == period_type)
        if period_key:
            stmt = stmt.where(UsageRecord.period_key == period_key)
        result = await self.session.execute(stmt)
        return [(int(uid), int(req)) for uid, req in result.all()]
