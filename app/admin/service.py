"""Admin service layer — all super-admin business logic lives here.

Telegram handlers are thin wrappers; a future web panel can call this class
directly. Every mutating method:
  1. validates the caller is the Super Admin (defense in depth),
  2. performs the change atomically,
  3. appends an immutable audit row in the same transaction.
Authorization is by Telegram USER ID only — never usernames.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.settings import Settings
from app.database.models import SubscriptionTier, User, UserStatus
from app.database.repositories.bundle import Repositories
from app.exceptions import ForbiddenError, PlanNotFoundError, UserNotFoundError
from app.utils.cache import CacheRegistry
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class TierChange:
    previous: str
    new: str
    expires_at: datetime | None = None


class AdminService:
    # Duration codes for temporary plans (days):
    #   0 = 1 week, 1 = 1 month, 3 = 3 months, 6 = 6 months
    # "00" removes the plan entirely (reverts to FREE).
    PLAN_DURATION_CODES = {"0": 7, "1": 30, "3": 90, "6": 180}
    REMOVE_PLAN_CODE = "00"
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        caches: CacheRegistry,
        settings: Settings,
        quota_service=None,
        memory_service=None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._cache = caches.get_cache("users")
        self._settings = settings
        self.quota = quota_service
        self.memory = memory_service

    # ------------------------------------------------------------ authorization

    def is_super_admin(self, telegram_user_id: int | None) -> bool:
        expected = self._settings.admin_telegram_id
        return expected is not None and telegram_user_id is not None and int(telegram_user_id) == int(expected)

    def assert_super_admin(self, telegram_user_id: int | None) -> None:
        """Central authorization check — Telegram USER ID is the only truth."""
        if not self.is_super_admin(telegram_user_id):
            expected = self._settings.admin_telegram_id
            if expected is None:
                logger.warning("admin action denied: ADMIN_TELEGRAM_ID not configured")
                raise ForbiddenError("super admin is not configured")
            logger.warning(
                "denied admin action",
                extra={"caller_telegram_id": telegram_user_id},
            )
            raise ForbiddenError("super admin only")


    # ------------------------------------------------------------------ actions

    async def set_plan(
        self,
        admin_telegram_id: int,
        target_telegram_user_id: int,
        tier: str,
        duration_code: str | None = None,
    ) -> TierChange:
        self.assert_super_admin(admin_telegram_id)
        tier = tier.strip().upper()

        # "00" -> remove plan entirely (revert to FREE, clear expiry).
        if tier == self.REMOVE_PLAN_CODE:
            tier = SubscriptionTier.FREE.value
            duration_code = None
        elif duration_code is not None and duration_code.strip() == self.REMOVE_PLAN_CODE:
            duration_code = None

        try:
            new_tier = SubscriptionTier(tier)
        except ValueError as exc:
            raise PlanNotFoundError(f"unknown tier '{tier}'") from exc

        expires_at: datetime | None = None
        if duration_code is not None and new_tier != SubscriptionTier.FREE:
            code = duration_code.strip()
            days = self.PLAN_DURATION_CODES.get(code)
            if days is None:
                raise PlanNotFoundError(
                    f"unknown duration code '{code}' "
                    "(valid: 0=1w, 1=1mo, 3=3mo, 6=6mo, 00=remove)"
                )
            expires_at = datetime.now(timezone.utc) + timedelta(days=days)

        async with self._sessionmaker() as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(target_telegram_user_id)
            if user is None:
                raise UserNotFoundError(str(target_telegram_user_id))
            previous = user.subscription_tier
            changed = previous != new_tier.value or expires_at != user.subscription_expires_at
            if changed:
                if new_tier == SubscriptionTier.FREE and expires_at is None:
                    # Plain FREE always clears any temporary subscription.
                    await repos.users.set_subscription(user.id, new_tier.value, None)
                else:
                    await repos.users.set_subscription(user.id, new_tier.value, expires_at)
                await repos.audit.record(
                    admin_telegram_id=int(admin_telegram_id),
                    action="set_plan",
                    target_user_id=target_telegram_user_id,
                    previous_value=previous,
                    new_value=(
                        f"{new_tier.value}@{expires_at.date().isoformat()}"
                        if expires_at
                        else new_tier.value
                    ),
                )
            else:
                # Keep expiry untouched when only re-setting the same tier.
                expires_at = user.subscription_expires_at
            await session.commit()
            telegram_id = user.telegram_user_id
        self._cache.invalidate(telegram_id)
        if changed:
            logger.info(
                "plan changed",
                extra={
                    "target_user_id": target_telegram_user_id,
                    "previous": previous,
                    "new": new_tier.value,
                    "expires_at": expires_at.isoformat() if expires_at else None,
                },
            )
        return TierChange(previous=previous, new=new_tier.value, expires_at=expires_at)

    async def get_user_info(self, admin_telegram_id: int, target_telegram_user_id: int) -> dict:
        self.assert_super_admin(admin_telegram_id)
        now = datetime.now(timezone.utc)
        daily_key = now.strftime("%Y-%m-%d")
        monthly_key = now.strftime("%Y-%m")
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(target_telegram_user_id)
            if user is None:
                raise UserNotFoundError(str(target_telegram_user_id))
            usage_daily = await repos.usage.get_usage(user.id, "daily", daily_key)
            usage_monthly = await repos.usage.get_usage(user.id, "monthly", monthly_key)
            info = {
                "telegram_user_id": user.telegram_user_id,
                "username": user.username,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "subscription_tier": user.subscription_tier,
                "status": user.status,
                "created_at": user.created_at,
                "last_seen_at": user.last_seen_at,
                "daily_requests": usage_daily.requests if usage_daily else 0,
                "monthly_requests": usage_monthly.requests if usage_monthly else 0,
                "monthly_tokens": usage_monthly.total_tokens if usage_monthly else 0,
            }
        if self.memory is not None:
            try:
                info["memory_count"] = await self.memory.count_user(target_telegram_user_id)
            except Exception:  # noqa: BLE001 — informational field only
                info["memory_count"] = None
        else:
            info["memory_count"] = None
        return info

    async def reset_quota(self, admin_telegram_id: int, target_telegram_user_id: int) -> bool:
        self.assert_super_admin(admin_telegram_id)
        user = await self.require_target_exists(target_telegram_user_id)
        changed = False
        if self.quota is not None:
            changed = await self.quota.reset_quota(user.id)
        await self._audit_only(
            admin_telegram_id,
            "reset_quota",
            target_telegram_user_id,
            new_value=f"changed={changed}",
        )
        return changed

    async def ban(self, admin_telegram_id: int, target_telegram_user_id: int) -> str:
        return await self._change_status(
            admin_telegram_id, target_telegram_user_id, UserStatus.BANNED, "ban"
        )

    async def unban(self, admin_telegram_id: int, target_telegram_user_id: int) -> str:
        return await self._change_status(
            admin_telegram_id, target_telegram_user_id, UserStatus.ACTIVE, "unban"
        )

    async def disable(self, admin_telegram_id: int, target_telegram_user_id: int) -> str:
        return await self._change_status(
            admin_telegram_id, target_telegram_user_id, UserStatus.DISABLED, "disable"
        )

    async def enable(self, admin_telegram_id: int, target_telegram_user_id: int) -> str:
        return await self._change_status(
            admin_telegram_id, target_telegram_user_id, UserStatus.ACTIVE, "enable"
        )

    async def reset_memory(self, admin_telegram_id: int, target_telegram_user_id: int) -> int:
        self.assert_super_admin(admin_telegram_id)
        if self.memory is None:
            from app.exceptions import CosmagzError

            raise CosmagzError("memory service unavailable")
        deleted = await self.memory.delete_all_for_target(target_telegram_user_id)
        await self._audit_only(
            admin_telegram_id,
            "reset_memory",
            target_telegram_user_id,
            new_value=str(deleted),
        )
        return deleted

    async def audit_recent(self, admin_telegram_id: int, limit: int = 20):
        self.assert_super_admin(admin_telegram_id)
        async with self._sessionmaker() as session:
            return await Repositories(session).audit.list_recent(limit)

    # ----------------------------------------------------------------- internal

    async def require_target_exists(self, telegram_user_id: int) -> User:
        async with self._sessionmaker() as session:
            user = await Repositories(session).users.get_by_telegram_id(telegram_user_id)
        if user is None:
            raise UserNotFoundError(str(telegram_user_id))
        return user

    async def _change_status(
        self,
        admin_telegram_id: int,
        target_telegram_user_id: int,
        new_status: UserStatus,
        action_name: str,
    ) -> str:
        self.assert_super_admin(admin_telegram_id)
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(target_telegram_user_id)
            if user is None:
                raise UserNotFoundError(str(target_telegram_user_id))
            previous = user.status
            changed = previous != new_status.value
            if changed:
                settings = dict(user.settings or {})
                if new_status == UserStatus.ACTIVE:
                    settings.pop("ban_until", None)
                    settings.pop("ban_reason", None)
                    settings.pop("banned_at", None)
                    settings["warnings"] = []
                    settings["warning_count"] = 0
                await repos.users.set_user_status_and_settings(user.id, new_status.value, settings)
                await repos.audit.record(
                    admin_telegram_id=int(admin_telegram_id),
                    action=action_name,
                    target_user_id=target_telegram_user_id,
                    previous_value=previous,
                    new_value=new_status.value,
                )
            await session.commit()
            telegram_id = user.telegram_user_id
        self._cache.invalidate(telegram_id)
        if changed:
            logger.info(
                "user status changed",
                extra={
                    "action": action_name,
                    "target_user_id": target_telegram_user_id,
                    "previous": previous,
                    "new": new_status.value,
                },
            )
        return previous

    async def _audit_only(
        self,
        admin_telegram_id: int,
        action: str,
        target_user_id: int,
        *,
        new_value: str | None = None,
    ) -> None:
        async with self._sessionmaker() as session:
            await Repositories(session).audit.record(
                admin_telegram_id=int(admin_telegram_id),
                action=action,
                target_user_id=target_user_id,
                new_value=new_value,
            )
            await session.commit()
