"""Quota enforcement built on atomic conditional counter updates.

Flow per request:
    reserve()  -> atomically bumps the request counters of every active
                  window (burst / weekly / daily / monthly) only if the
                  result stays within the plan limits (concurrency-safe)
    add_tokens -> records actual token usage after the LLM call
    refund()   -> returns a reserved request when the pipeline fails before
                  any meaningful consumption (e.g. provider outage)

Windows:
    burst   — N requests per aligned UTC block of ``burst_window_hours``
              (key encodes the window size, e.g. "5h:12345")
    weekly  — ISO week, resets Monday 00:00 UTC ("2026-W35")
    daily   — UTC calendar day ("2026-08-25")
    monthly — UTC calendar month ("2026-08")  [legacy, kept for stats]
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.app_config import PlanDefinition
from app.database.base import session_scope, utcnow
from app.database.models import User
from app.database.repositories.bundle import Repositories
from app.database.repositories.usage import BURST, DAILY, MONTHLY, WEEKLY
from app.exceptions import QuotaExceededError


@dataclass(frozen=True)
class Reservation:
    user_id: int  # internal DB id
    daily_key: str
    monthly_key: str
    windows: tuple[tuple[str, str], ...] = ()  # all consumed (type, key) pairs

    @property
    def weekly_key(self) -> str | None:
        for ptype, key in self.windows:
            if ptype == WEEKLY:
                return key
        return None

    @property
    def burst_key(self) -> str | None:
        for ptype, key in self.windows:
            if ptype == BURST:
                return key
        return None


class QuotaService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    # ------------------------------------------------------------------ keys

    @staticmethod
    def _daily_key(now: datetime) -> str:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return now.strftime("%Y-%m-%d")

    @staticmethod
    def _monthly_key(now: datetime) -> str:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return now.strftime("%Y-%m")

    @staticmethod
    def _weekly_key(now: datetime) -> str:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        iso_year, iso_week, _ = now.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"

    @staticmethod
    def _burst_key(now: datetime, window_hours: int) -> str:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        block = int(now.timestamp()) // (window_hours * 3600)
        return f"{window_hours}h:{block}"

    @staticmethod
    def _burst_reset_seconds(now: datetime, window_hours: int = 5) -> int:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        window_secs = max(1, window_hours) * 3600
        current_ts = int(now.timestamp())
        next_block_ts = ((current_ts // window_secs) + 1) * window_secs
        return max(1, next_block_ts - current_ts)

    @staticmethod
    def _weekly_reset_seconds(now: datetime) -> int:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        days_ahead = 7 - now.weekday()
        next_monday = (now + timedelta(days=days_ahead)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return max(1, int((next_monday - now).total_seconds()))

    @staticmethod
    def _daily_reset_seconds(now: datetime) -> int:
        now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        next_day = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return max(1, int((next_day - now).total_seconds()))

    @classmethod
    def format_remaining_time(cls, seconds: int) -> str:
        if seconds <= 0:
            return "چند لحظه"
        days = seconds // 86400
        rem_after_days = seconds % 86400
        hours = rem_after_days // 3600
        minutes = (rem_after_days % 3600) // 60
        if days > 0 and hours > 0:
            return f"{days} روز و {hours} ساعت"
        elif days > 0:
            return f"{days} روز"
        elif hours > 0 and minutes > 0:
            return f"{hours} ساعت و {minutes} دقیقه"
        elif hours > 0:
            return f"{hours} ساعت"
        elif minutes > 0:
            return f"{minutes} دقیقه"
        else:
            return f"{max(1, seconds)} ثانیه"

    @classmethod
    def build_quota_exceeded_message(
        cls,
        period_type: str,
        remaining_seconds: int,
        tier_name: str = "FREE",
    ) -> str:
        time_text = cls.format_remaining_time(remaining_seconds)
        if period_type == BURST:
            window_title = "۵ ساعته"
        elif period_type == WEEKLY:
            window_title = "هفتگی"
        elif period_type == DAILY:
            window_title = "روزانه"
        else:
            window_title = "جاری"

        return (
            f"⚠️ سهمیه {window_title} شما به پایان رسیده است!\n\n"
            f"⏳ زمان باقیمانده تا شارژ مجدد سهمیه: حدود {time_text} دیگر.\n\n"
            "برای ادامه گفتگو و افزایش سقف درخواست‌ها، می‌توانید اشتراک خود را ارتقا دهید:\n"
            "🔗 https://daramet.com/qvkem\n\n"
            "💎 تعرفه پلن‌های اشتراک کسمگز:\n"
            "🔹 پلن Pro (۱۰۰ پیام در ۵ ساعت):\n"
            "• ۱ هفته: ۵۰،۰۰۰ تومان | ۱ ماه: ۱۵۰،۰۰۰ تومان | ۳ ماه: ۳۷۵،۰۰۰ تومان\n\n"
            "🔹 پلن Plus (۲۵۰ پیام در ۵ ساعت):\n"
            "• ۱ هفته: ۱۳۰،۰۰۰ تومان | ۱ ماه: ۳۹۰،۰۰۰ تومان | ۳ ماه: ۹۷۵،۰۰۰ تومان\n\n"
            "🔹 پلن Ultra (۵۰۰ پیام در ۵ ساعت - بدون لیمیت هفتگی):\n"
            "• ۱ هفته: ۲۵۰،۰۰۰ تومان | ۱ ماه: ۷۵۰،۰۰۰ تومان | ۳ ماه: ۱،۸۷۵،۰۰۰ تومان\n\n"
            "📌 نکته بسیار مهم: موقع پرداخت حتماً آیدی تلگرام خودت را در توضیحات بنویس تا اشتراکت فعال بشه."
        )

    @classmethod
    def _keys(cls, now: datetime) -> tuple[str, str]:
        """Legacy (daily, monthly) pair — kept for compatibility."""
        return cls._daily_key(now), cls._monthly_key(now)

    # --------------------------------------------------------------- reserve

    async def reserve(self, user: User, plan: PlanDefinition, *, now: datetime | None = None) -> Reservation:
        """Reserve one AI request; raises QuotaExceededError when exhausted.

        Every window with a limit is enforced; windows without a limit are
        still recorded so /stats can show usage. On exhaustion all earlier
        reservations in this call are rolled back.
        """
        moment = now or utcnow()
        daily_key = self._daily_key(moment)
        monthly_key = self._monthly_key(moment)
        weekly_key = self._weekly_key(moment)

        tier_name = (getattr(plan, "tier", "") or getattr(user, "subscription_tier", "")).upper()
        # Only ULTRA bypasses weekly and daily limits completely; FREE, PRO, and PLUS retain limits if defined.
        effective_weekly_limit = None if tier_name == "ULTRA" else plan.weekly_message_limit
        effective_daily_limit = None if tier_name == "ULTRA" else plan.daily_message_limit

        # Ordered smallest-window first so refunds are trivial.
        active_windows: list[tuple[str, str, int | None]] = []
        if plan.burst_message_limit is not None:  # always recorded for stats
            active_windows.append(
                (BURST, self._burst_key(moment, plan.burst_window_hours), plan.burst_message_limit)
            )
        active_windows.append((WEEKLY, weekly_key, effective_weekly_limit))
        active_windows.append((DAILY, daily_key, effective_daily_limit))
        active_windows.append((MONTHLY, monthly_key, plan.monthly_message_limit))

        user_id = user.id
        consumed: list[tuple[str, str]] = []

        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            failed_window: tuple[str, str, int | None] | None = None
            try:
                for ptype, key, limit in active_windows:
                    ok = await repos.usage.try_consume(user_id, ptype, key, limit)
                    if not ok:
                        failed_window = (ptype, key, limit)
                        if ptype == BURST:
                            rem = self._burst_reset_seconds(moment, plan.burst_window_hours)
                        elif ptype == WEEKLY:
                            rem = self._weekly_reset_seconds(moment)
                        elif ptype == DAILY:
                            rem = self._daily_reset_seconds(moment)
                        else:
                            rem = 3600
                        msg = self.build_quota_exceeded_message(ptype, rem, tier_name)
                        raise QuotaExceededError(
                            f"{ptype} quota exceeded",
                            user_message=msg,
                            retry_after_seconds=rem,
                            period_type=ptype,
                        )
                    consumed.append((ptype, key))
            except QuotaExceededError:
                # Roll back everything already consumed in this reservation.
                for ptype, key in reversed(consumed):
                    await repos.usage.refund(user_id, ptype, key)
                raise

        return Reservation(
            user_id=user_id,
            daily_key=daily_key,
            monthly_key=monthly_key,
            windows=tuple(consumed),
        )

    async def check_quota(
        self, user: User, plan: PlanDefinition, *, now: datetime | None = None
    ) -> tuple[bool, str | None, int | None]:
        """Check whether user has quota available on all active windows.

        Returns: (is_available, error_message_if_exceeded, remaining_seconds).
        """
        moment = now or utcnow()
        tier_name = (getattr(plan, "tier", "") or getattr(user, "subscription_tier", "")).upper()
        effective_weekly_limit = None if tier_name == "ULTRA" else plan.weekly_message_limit
        effective_daily_limit = None if tier_name == "ULTRA" else plan.daily_message_limit

        active_windows: list[tuple[str, str, int | None]] = []
        if plan.burst_message_limit is not None:
            active_windows.append(
                (BURST, self._burst_key(moment, plan.burst_window_hours), plan.burst_message_limit)
            )
        active_windows.append((WEEKLY, self._weekly_key(moment), effective_weekly_limit))
        active_windows.append((DAILY, self._daily_key(moment), effective_daily_limit))
        active_windows.append((MONTHLY, self._monthly_key(moment), plan.monthly_message_limit))

        async with self._sessionmaker() as session:
            repos = Repositories(session)
            for ptype, key, limit in active_windows:
                if limit is not None:
                    usage = await repos.usage.get_usage(user.id, ptype, key)
                    current_reqs = usage.requests if usage else 0
                    if current_reqs >= limit:
                        if ptype == BURST:
                            rem = self._burst_reset_seconds(moment, plan.burst_window_hours)
                        elif ptype == WEEKLY:
                            rem = self._weekly_reset_seconds(moment)
                        elif ptype == DAILY:
                            rem = self._daily_reset_seconds(moment)
                        else:
                            rem = 3600
                        msg = self.build_quota_exceeded_message(ptype, rem, tier_name)
                        return False, msg, rem

        return True, None, None

    # ---------------------------------------------------------------- refund

    async def refund(self, reservation: Reservation) -> None:
        """Revert a failed request's reservation on every consumed counter."""
        windows = reservation.windows or ((DAILY, reservation.daily_key), (MONTHLY, reservation.monthly_key))
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            for ptype, key in windows:
                await repos.usage.refund(reservation.user_id, ptype, key)

    # ------------------------------------------------------------ add_tokens

    async def add_tokens(self, reservation: Reservation, tokens_in: int, tokens_out: int) -> None:
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            targets = list(reservation.windows) if reservation.windows else [
                (DAILY, reservation.daily_key), (MONTHLY, reservation.monthly_key),
            ]
            for ptype, key in targets:
                await repos.usage.add_token_row(
                    reservation.user_id, ptype, key, tokens_in, tokens_out,
                )

    async def consume_additional(self, reservation: Reservation, additional_amount: int) -> None:
        """Deduct additional quota units for heavy / multi-tool requests."""
        if additional_amount <= 0:
            return
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            targets = list(reservation.windows) if reservation.windows else [
                (DAILY, reservation.daily_key), (MONTHLY, reservation.monthly_key),
            ]
            for ptype, key in targets:
                await repos.usage.consume_additional(
                    reservation.user_id, ptype, key, amount=additional_amount,
                )

    # --------------------------------------------------------------- reports

    async def usage_snapshot(self, user_id: int, *, burst_window_hours: int = 5) -> dict:
        moment = utcnow()
        burst_key = self._burst_key(moment, burst_window_hours)
        weekly_key = self._weekly_key(moment)
        daily_key, monthly_key = self._keys(moment)
        async with self._sessionmaker() as session:
            repos = Repositories(session)
            daily = await repos.usage.get_usage(user_id, DAILY, daily_key)
            monthly = await repos.usage.get_usage(user_id, MONTHLY, monthly_key)
            weekly = await repos.usage.get_usage(user_id, WEEKLY, weekly_key)
            burst = await repos.usage.get_usage(user_id, BURST, burst_key)
            return {
                "daily": {
                    "key": daily_key,
                    "requests": daily.requests if daily else 0,
                    "total_tokens": daily.total_tokens if daily else 0,
                },
                "monthly": {
                    "key": monthly_key,
                    "requests": monthly.requests if monthly else 0,
                    "tokens_in": monthly.tokens_in if monthly else 0,
                    "tokens_out": monthly.tokens_out if monthly else 0,
                },
                "weekly": {
                    "key": weekly_key,
                    "requests": weekly.requests if weekly else 0,
                },
                "burst": {
                    "key": burst_key,
                    "window_hours": burst_window_hours,
                    "requests": burst.requests if burst else 0,
                },
            }

    # ----------------------------------------------------------------- reset

    async def reset_quota(self, user_id: int) -> bool:
        """Zero out ALL usage counters for a user (super-admin action)."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.usage.reset_all_for_user(user_id)


def calculate_dynamic_quota_cost(
    tokens_in: int = 0,
    tokens_out: int = 0,
    tool_calls: list[Any] | None = None,
    *,
    max_total_cost: int = 8,
) -> tuple[int, int]:
    """Calculate dynamic quota units to deduct for an LLM response.

    The base reservation covers 1 unit upfront.
    Returns:
        (extra_cost, total_cost):
            extra_cost: additional quota units to deduct via `consume_additional` (0 to max_total_cost - 1)
            total_cost: total quota units consumed (1 to max_total_cost)
    """
    total_tokens = max(0, tokens_in) + max(0, tokens_out)
    tools = tool_calls or []
    tool_count = len(tools)

    # 1. Token consumption brackets:
    # Aggressively scale for heavy prompts, long research, and massive responses
    if total_tokens >= 10000:
        token_extra = 5
    elif total_tokens >= 7000:
        token_extra = 4
    elif total_tokens >= 4500:
        token_extra = 3
    elif total_tokens >= 2500:
        token_extra = 2
    elif total_tokens >= 1200:
        token_extra = 1
    else:
        token_extra = 0

    # 2. Tool execution costs:
    # Tool execution incurs multi-turn round-trips to the LLM and network/compute costs.
    has_image_gen = any(
        getattr(tc, "name", None) == "generate_image"
        or (isinstance(tc, dict) and tc.get("name") == "generate_image")
        for tc in tools
    )

    tool_extra = 0
    if has_image_gen:
        # Image generation is a heavy GPU diffusion workload
        tool_extra += 4

    std_tools = (tool_count - 1) if has_image_gen else tool_count
    if std_tools >= 4:
        tool_extra += 4
    elif std_tools >= 3:
        tool_extra += 3
    elif std_tools >= 2:
        tool_extra += 2
    elif std_tools >= 1:
        tool_extra += 1

    max_extra = max(0, max_total_cost - 1)
    extra_cost = min(token_extra + tool_extra, max_extra)
    total_cost = 1 + extra_cost
    return extra_cost, total_cost


__all__ = ["QuotaService", "Reservation", "calculate_dynamic_quota_cost"]
