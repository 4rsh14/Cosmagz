"""Append-only audit log repository (insert + read only)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import AdminAction


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def record(
        self,
        admin_telegram_id: int,
        action: str,
        *,
        target_user_id: int | None = None,
        previous_value: str | None = None,
        new_value: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AdminAction:
        entry = AdminAction(
            admin_telegram_id=admin_telegram_id,
            target_user_id=target_user_id,
            action=action,
            previous_value=previous_value,
            new_value=new_value,
            details=details,
            created_at=utcnow(),
        )
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def list_recent(self, limit: int = 50) -> list[AdminAction]:
        stmt = select(AdminAction).order_by(AdminAction.id.desc()).limit(limit)
        result = await self.session.scalars(stmt)
        return list(result.all())
