"""User lifecycle service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from app.database.base import utcnow
from app.database.models import SubscriptionTier, User, UserStatus
from app.database.repositories.bundle import Repositories
from app.exceptions import UserNotFoundError
from app.utils.cache import CacheRegistry
from app.utils.date import gregorian_to_jalali


class UserService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], caches: CacheRegistry) -> None:
        self._sessionmaker = sessionmaker
        self._cache = caches.get_cache("users")

    async def ensure_user(
        self,
        telegram_user_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> tuple[User, bool]:
        """Get-or-create + profile refresh + subscription expiry check."""
        try:
            async with self._sessionmaker() as session:
                repos = Repositories(session)
                user, created = await repos.users.get_or_create(
                    telegram_user_id,
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                )
                await repos.users.touch_last_seen(user.id)
                expired = self._consume_expiry(user)
                ban_expired = self._consume_ban_expiry(user)
                if expired or ban_expired:
                    flag_modified(user, "settings")
                await session.commit()
                if expired:
                    await repos.audit.record(
                        admin_telegram_id=0,  # 0 = automated (no human admin)
                        action="subscription_expired",
                        target_user_id=telegram_user_id,
                        previous_value=user.subscription_tier,
                        new_value=SubscriptionTier.FREE.value,
                    )
                    await session.commit()
                if ban_expired:
                    await repos.audit.record(
                        admin_telegram_id=0,
                        action="ban_expired",
                        target_user_id=telegram_user_id,
                        previous_value=UserStatus.BANNED.value,
                        new_value=UserStatus.ACTIVE.value,
                    )
                    await session.commit()
                if expired or ban_expired:
                    self._cache.invalidate(telegram_user_id)
                return user, created
        except IntegrityError:
            # Race condition under concurrent requests from the same new user
            async with self._sessionmaker() as session:
                repos = Repositories(session)
                user = await repos.users.get_by_telegram_id(telegram_user_id)
                if user is not None:
                    return user, False
                raise

    @staticmethod
    def _consume_expiry(user: User) -> bool:
        """Downgrade to FREE when a temporary tier has lapsed. Returns True on change."""
        expires_at = user.subscription_expires_at
        if expires_at is None or user.subscription_tier == SubscriptionTier.FREE.value:
            return False
        moment = utcnow()
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if moment >= expires_at:
            user.subscription_tier = SubscriptionTier.FREE.value
            user.subscription_expires_at = None
            return True
        return False

    @staticmethod
    def _consume_ban_expiry(user: User) -> bool:
        """Restores user to ACTIVE when a temporary suspension has lapsed."""
        if user.status not in (UserStatus.BANNED.value, UserStatus.DISABLED.value):
            return False
        settings = dict(user.settings or {})
        ban_until_raw = settings.get("ban_until")
        if not ban_until_raw:
            return False
        try:
            ban_until = datetime.fromisoformat(ban_until_raw)
            if ban_until.tzinfo is None:
                ban_until = ban_until.replace(tzinfo=timezone.utc)
            if utcnow() >= ban_until:
                user.status = UserStatus.ACTIVE.value
                settings.pop("ban_until", None)
                settings.pop("ban_reason", None)
                settings.pop("banned_at", None)
                user.settings = settings
                flag_modified(user, "settings")
                return True
        except Exception:
            pass
        return False

    async def get_by_telegram_id(self, telegram_user_id: int) -> User | None:
        cached = self._cache.get(telegram_user_id)
        if cached is not None:
            return cached
        async with self._sessionmaker() as session:
            user = await Repositories(session).users.get_by_telegram_id(telegram_user_id)
        if user is not None:
            self._cache.set(telegram_user_id, user)
        return user

    async def require_user(self, telegram_user_id: int) -> User:
        user = await self.get_by_telegram_id(telegram_user_id)
        if user is None:
            raise UserNotFoundError(f"no user record for {telegram_user_id}")
        return user

    @staticmethod
    def check_usable(user: User) -> None:
        """Raises for banned/disabled users."""
        status = user.status
        if status == UserStatus.BANNED.value:
            from app.exceptions import UserStateError

            raise UserStateError("user is banned")

    async def set_tier(self, user_id: int, tier: SubscriptionTier | str) -> None:
        value = tier.value if isinstance(tier, SubscriptionTier) else SubscriptionTier(tier.upper()).value
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            await repos.users.set_tier(user_id, value)
            await session.commit()
            user = await repos.users.get_by_id(user_id)
        if user is not None:
            self._cache.invalidate(user.telegram_user_id)

    async def set_status(self, user_id: int, status: UserStatus | str) -> None:
        value = status.value if isinstance(status, UserStatus) else UserStatus(status.upper()).value
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            await repos.users.set_status(user_id, value)
            await session.commit()
            user = await repos.users.get_by_id(user_id)
        if user is not None:
            self._cache.invalidate(user.telegram_user_id)

    async def record_warning(self, telegram_user_id: int, reason: str) -> dict:
        """Record a disciplinary warning against the user."""
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(telegram_user_id)
            if user is None:
                raise UserNotFoundError(f"no user record for {telegram_user_id}")
            settings = dict(user.settings or {})
            warnings = list(settings.get("warnings", []))
            warning_item = {
                "id": len(warnings) + 1,
                "timestamp": utcnow().isoformat(),
                "reason": reason,
            }
            warnings.append(warning_item)
            settings["warnings"] = warnings
            settings["warning_count"] = len(warnings)
            user.settings = settings
            flag_modified(user, "settings")
            await repos.audit.record(
                admin_telegram_id=0,
                action="discipline_warn",
                target_user_id=telegram_user_id,
                previous_value=str(len(warnings) - 1),
                new_value=str(len(warnings)),
            )
            await session.commit()
            self._cache.invalidate(telegram_user_id)
            return {
                "warning_count": len(warnings),
                "max_warnings": 3,
                "reason": reason,
                "status": user.status,
            }

    async def suspend_user(
        self,
        telegram_user_id: int,
        duration_seconds: int,
        reason: str,
    ) -> dict:
        """Temporarily or permanently suspend/ban the user from using the bot."""
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(telegram_user_id)
            if user is None:
                raise UserNotFoundError(f"no user record for {telegram_user_id}")
            settings = dict(user.settings or {})
            is_permanent = duration_seconds >= 365 * 86400
            ban_until = None if is_permanent else utcnow() + timedelta(seconds=duration_seconds)
            ban_until_iso = ban_until.isoformat() if ban_until else None

            settings["ban_until"] = ban_until_iso
            settings["ban_reason"] = reason
            settings["banned_at"] = utcnow().isoformat()
            user.settings = settings
            user.status = UserStatus.BANNED.value
            flag_modified(user, "settings")
            await repos.audit.record(
                admin_telegram_id=0,
                action="discipline_suspend",
                target_user_id=telegram_user_id,
                previous_value=user.status,
                new_value=f"BANNED({duration_seconds}s)",
            )
            await session.commit()
            self._cache.invalidate(telegram_user_id)
            return {
                "status": UserStatus.BANNED.value,
                "is_permanent": is_permanent,
                "ban_until": ban_until_iso,
                "duration_seconds": duration_seconds,
                "reason": reason,
            }

    async def pardon_user(self, telegram_user_id: int) -> dict:
        """Lift suspension and reset warning counts."""
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(telegram_user_id)
            if user is None:
                raise UserNotFoundError(f"no user record for {telegram_user_id}")
            settings = dict(user.settings or {})
            settings.pop("ban_until", None)
            settings.pop("ban_reason", None)
            settings.pop("banned_at", None)
            settings["warnings"] = []
            settings["warning_count"] = 0
            user.settings = settings
            user.status = UserStatus.ACTIVE.value
            flag_modified(user, "settings")
            await repos.audit.record(
                admin_telegram_id=0,
                action="discipline_pardon",
                target_user_id=telegram_user_id,
                previous_value=UserStatus.BANNED.value,
                new_value=UserStatus.ACTIVE.value,
            )
            await session.commit()
            self._cache.invalidate(telegram_user_id)
            return {
                "status": UserStatus.ACTIVE.value,
                "warning_count": 0,
            }

    async def get_discipline_info(self, telegram_user_id: int) -> dict:
        user = await self.get_by_telegram_id(telegram_user_id)
        if user is None:
            return {"warning_count": 0, "status": "UNKNOWN", "warnings": []}
        settings = user.settings or {}
        return {
            "status": user.status,
            "warning_count": settings.get("warning_count", 0),
            "warnings": settings.get("warnings", []),
            "ban_until": settings.get("ban_until"),
            "ban_reason": settings.get("ban_reason"),
        }

    @staticmethod
    def format_ban_notice(user: User) -> str | None:
        if user.status not in (UserStatus.BANNED.value, UserStatus.DISABLED.value):
            return None
        if user.status == UserStatus.DISABLED.value:
            return "دسترسی حساب شما موقتاً غیرفعال شده است. با مدیر سیستم تماس بگیرید."
        settings = user.settings or {}
        ban_until_raw = settings.get("ban_until")
        ban_reason = settings.get("ban_reason") or "نقض قوانین رفتاری و عبور از خطوط قرمز"
        if not ban_until_raw:
            return f"⛔️ دسترسی شما به کسمگز به دلیل «{ban_reason}» به صورت دائمی مسدود شده است."
        try:
            ban_until = datetime.fromisoformat(ban_until_raw)
            if ban_until.tzinfo is None:
                ban_until = ban_until.replace(tzinfo=timezone.utc)
            tz_iran = timezone(timedelta(hours=3, minutes=30))
            ban_iran = ban_until.astimezone(tz_iran)
            jy, jm, jd = gregorian_to_jalali(ban_iran.year, ban_iran.month, ban_iran.day)
            time_str = ban_iran.strftime("%H:%M")
            date_str = f"{jy}/{jm:02d}/{jd:02d}"
            return (
                f"⛔️ دسترسی شما به کسمگز به دلیل: «{ban_reason}» "
                f"تا تاریخ {date_str} (ساعت {time_str}) مسدود است."
            )
        except Exception:
            return f"⛔️ دسترسی شما به کسمگز به دلیل: «{ban_reason}» مسدود شده است."
