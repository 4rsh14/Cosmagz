"""Web session persistence (server-side revocable sessions)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import WebSession


class WebSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        user_id: int,
        token_hash: str,
        csrf_token: str,
        expires_at: datetime,
        user_agent: str | None = None,
    ) -> WebSession:
        row = WebSession(
            user_id=user_id,
            token_hash=token_hash,
            csrf_token=csrf_token,
            expires_at=expires_at,
            user_agent=(user_agent or None) and user_agent[:255],
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_by_hash(self, token_hash: str) -> WebSession | None:
        stmt = select(WebSession).where(WebSession.token_hash == token_hash)
        result = await self.session.scalars(stmt)
        return result.one_or_none()

    async def touch(self, session_id: int, *, now: datetime | None = None) -> None:
        stmt = (
            update(WebSession)
            .where(WebSession.id == session_id)
            .values(last_seen_at=now or utcnow())
        )
        await self.session.execute(stmt)

    async def delete(self, session_id: int) -> bool:
        stmt = delete(WebSession).where(WebSession.id == session_id)
        res = await self.session.execute(stmt)
        return bool(res.rowcount and res.rowcount > 0)

    async def delete_expired(self, *, now: datetime | None = None, batch_size: int = 500) -> int:
        cutoff = now or utcnow()
        subquery = (
            select(WebSession.id)
            .where(WebSession.expires_at < cutoff)
            .order_by(WebSession.id)
            .limit(max(1, batch_size))
            .subquery()
        )
        stmt = delete(WebSession).where(WebSession.id.in_(select(subquery.c.id)))
        res = await self.session.execute(stmt)
        return int(res.rowcount or 0)
