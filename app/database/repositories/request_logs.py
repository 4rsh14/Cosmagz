"""AI request logging (structured observability rows)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import RequestLog


class RequestLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        request_id: str,
        *,
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        provider: str | None = None,
        model: str | None = None,
        latency_ms: int | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        success: bool = False,
        error: str | None = None,
    ) -> RequestLog:
        entry = RequestLog(
            request_id=request_id,
            user_telegram_id=user_telegram_id,
            chat_id=chat_id,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            success=success,
            error=(error or None),
            created_at=utcnow(),
        )
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def prune_older_than(self, cutoff: datetime, batch_size: int = 500) -> int:
        """Delete logs older than ``cutoff`` in one bounded batch.

        Returns rows deleted. Callers loop with a total cap so no single
        transaction deletes unbounded rows (important on PostgreSQL).
        """
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        subquery = (
            select(RequestLog.id)
            .where(RequestLog.created_at < cutoff)
            .order_by(RequestLog.id)
            .limit(batch_size)
            .subquery()
        )
        stmt = delete(RequestLog).where(RequestLog.id.in_(select(subquery.c.id)))
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)

    async def counts(self) -> dict[str, int]:
        stmt = select(
            func.count(RequestLog.id),
            func.coalesce(func.sum(case((RequestLog.success.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(case((RequestLog.success.is_(False), 1), else_=0)), 0),
        )
        result = await self.session.execute(stmt)
        total, ok, failed = result.one()
        return {"total": int(total), "successful": int(ok), "failed": int(failed)}

    async def latency_stats(self) -> dict[str, Any]:
        stmt = select(
            func.avg(RequestLog.latency_ms),
            func.max(RequestLog.latency_ms),
            func.min(RequestLog.latency_ms),
        ).where(RequestLog.latency_ms.is_not(None))
        result = await self.session.execute(stmt)
        avg_lat, max_lat, min_lat = result.one()
        return {
            "avg_ms": round(float(avg_lat or 0), 1),
            "max_ms": int(max_lat or 0),
            "min_ms": int(min_lat or 0),
        }

    async def model_breakdown(self, limit: int = 5) -> list[dict[str, Any]]:
        stmt = (
            select(
                RequestLog.provider,
                RequestLog.model,
                func.count(RequestLog.id).label("requests"),
                func.coalesce(func.sum(RequestLog.tokens_in), 0).label("tokens_in"),
                func.coalesce(func.sum(RequestLog.tokens_out), 0).label("tokens_out"),
            )
            .group_by(RequestLog.provider, RequestLog.model)
            .order_by(func.count(RequestLog.id).desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [
            {
                "provider": row.provider or "unknown",
                "model": row.model or "unknown",
                "requests": int(row.requests or 0),
                "tokens_in": int(row.tokens_in or 0),
                "tokens_out": int(row.tokens_out or 0),
            }
            for row in result.all()
        ]
