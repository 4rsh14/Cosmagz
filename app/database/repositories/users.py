"""User persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models import SubscriptionTier, User, UserStatus


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_telegram_id(self, telegram_user_id: int) -> User | None:
        stmt = select(User).where(User.telegram_user_id == telegram_user_id)
        result = await self.session.scalars(stmt)
        return result.one_or_none()

    async def get_by_id(self, user_id: int) -> User | None:
        return await self.session.get(User, user_id)

    async def create(
        self,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> User:
        user = User(
            telegram_user_id=telegram_user_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
        )
        self.session.add(user)
        await self.session.flush()
        return user

    async def get_or_create(
        self,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> tuple[User, bool]:
        user = await self.get_by_telegram_id(telegram_user_id)
        if user is not None:
            changed = False
            if username and user.username != username:
                user.username = username
                changed = True
            if first_name and user.first_name != first_name:
                user.first_name = first_name
                changed = True
            if last_name and user.last_name != last_name:
                user.last_name = last_name
                changed = True
            if changed:
                await self.session.flush()
            return user, False
        user = await self.create(
            telegram_user_id, username=username, first_name=first_name, last_name=last_name
        )
        return user, True

    async def touch_last_seen(self, user_id: int) -> None:
        stmt = update(User).where(User.id == user_id).values(last_seen_at=utcnow())
        await self.session.execute(stmt)

    async def set_tier(self, user_id: int, tier: str) -> None:
        value = SubscriptionTier(tier.upper()).value
        stmt = update(User).where(User.id == user_id).values(subscription_tier=value)
        await self.session.execute(stmt)

    async def set_subscription(self, user_id: int, tier: str, expires_at: datetime | None) -> None:
        """Set tier and its optional expiry in one atomic update."""
        value = SubscriptionTier(tier.upper()).value
        stmt = (
            update(User)
            .where(User.id == user_id)
            .values(subscription_tier=value, subscription_expires_at=expires_at)
        )
        await self.session.execute(stmt)

    async def set_status(self, user_id: int, status: str) -> None:
        value = UserStatus(status.upper()).value
        stmt = update(User).where(User.id == user_id).values(status=value)
        await self.session.execute(stmt)

    async def set_user_status_and_settings(
        self, user_id: int, status: str, settings: dict[str, Any]
    ) -> None:
        value = UserStatus(status.upper()).value
        stmt = (
            update(User)
            .where(User.id == user_id)
            .values(status=value, settings=settings)
        )
        await self.session.execute(stmt)

    async def update_settings(self, user_id: int, settings: dict[str, Any]) -> None:
        stmt = update(User).where(User.id == user_id).values(settings=settings)
        await self.session.execute(stmt)

    async def count_all(self) -> int:
        stmt = select(func.count(User.id))
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def count_active_since(self, since: datetime) -> int:
        stmt = select(func.count(User.id)).where(User.last_seen_at >= since)
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def count_by_tier(self) -> dict[str, int]:
        stmt = select(User.subscription_tier, func.count(User.id)).group_by(
            User.subscription_tier
        )
        rows = await self.session.execute(stmt)
        return {tier: int(count) for tier, count in rows.all()}
