"""Quota system tests: availability, exhaustion, concurrency, reset, refund."""

import asyncio

import pytest

from app.config.app_config import PlanDefinition, RateLimitConfig
from app.database.base import utcnow
from app.database.models import User
from app.exceptions import QuotaExceededError
from app.subscriptions.quota import QuotaService


def plan(monthly: int | None, daily: int | None = None) -> PlanDefinition:
    return PlanDefinition(
        tier="T", monthly_message_limit=monthly, daily_message_limit=daily,
        max_context_messages=10, max_memory_items=5, max_input_tokens=100,
        max_output_tokens=50, provider="fake", model="m",
        rate_limit=RateLimitConfig(per_second=None, per_minute=None),
    )


def burst_plan(
    burst: int | None,
    weekly: int | None = None,
    window_hours: int = 5,
) -> PlanDefinition:
    return PlanDefinition(
        tier="B", burst_message_limit=burst, burst_window_hours=window_hours,
        weekly_message_limit=weekly, monthly_message_limit=None,
        daily_message_limit=None,
        max_context_messages=10, max_memory_items=5, max_input_tokens=100,
        max_output_tokens=50, provider="fake", model="m",
        rate_limit=RateLimitConfig(per_second=None, per_minute=None),
    )


_user_id_seq = 42


async def make_user(db, tg_id: int | None = None) -> User:
    global _user_id_seq
    if tg_id is None:
        _user_id_seq += 1
        tg_id = _user_id_seq
    async with db() as session:
        user = User(telegram_user_id=tg_id)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


@pytest.mark.asyncio
async def test_quota_available_allows_requests(db):
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=3, daily=None)
    for _ in range(3):
        await quota.reserve(user, p)
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p)


@pytest.mark.asyncio
async def test_daily_quota_exhaustion(db):
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=100, daily=2)
    await quota.reserve(user, p)
    await quota.reserve(user, p)
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p)


@pytest.mark.asyncio
async def test_monthly_exhaustion_refunds_daily_reservation(db):
    """When monthly is full, the daily counter must not leak upward."""
    quota = QuotaService(db)
    user = await make_user(db)
    # Fill monthly to exactly 10/10 via a generous-daily plan.
    filler = plan(monthly=10, daily=100)
    for _ in range(10):
        await quota.reserve(user, filler)
    # Now a tight daily plan: reserve succeeds (daily 0->1) but monthly is capped.
    tight = plan(monthly=10, daily=2)
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, tight)
    usage = await quota.usage_snapshot(user.id)
    # Tight's own daily increment was refunded; filler dailies remain untouched.
    assert usage["daily"]["requests"] == 10
    assert usage["monthly"]["requests"] == 10


@pytest.mark.asyncio
async def test_concurrent_reservations_never_exceed_limit(db):
    """12 concurrent reservations against a limit of 5 -> exactly 5 succeed."""
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=5, daily=None)

    results = await asyncio.gather(
        *[quota.reserve(user, p) for _ in range(12)], return_exceptions=True
    )
    ok = [r for r in results if not isinstance(r, Exception)]
    exceeded = [r for r in results if isinstance(r, QuotaExceededError)]
    assert len(ok) == 5
    assert len(exceeded) == 7
    usage = await quota.usage_snapshot(user.id)
    assert usage["monthly"]["requests"] == 5


@pytest.mark.asyncio
async def test_refund_restores_capacity(db):
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=1, daily=None)
    reservation = await quota.reserve(user, p)
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p)
    await quota.refund(reservation)
    second = await quota.reserve(user, p)
    assert second.daily_key == reservation.daily_key


@pytest.mark.asyncio
async def test_reset_quota_zeroes_counters(db):
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=2, daily=2)
    await quota.reserve(user, p)
    assert (await quota.usage_snapshot(user.id))["monthly"]["requests"] == 1
    assert await quota.reset_quota(user.id) is True
    usage = await quota.usage_snapshot(user.id)
    assert usage["monthly"]["requests"] == 0
    assert usage["daily"]["requests"] == 0
    # Capacity restored.
    await quota.reserve(user, p)


@pytest.mark.asyncio
async def test_token_accounting(db):
    quota = QuotaService(db)
    user = await make_user(db)
    reservation = await quota.reserve(user, plan(monthly=None, daily=None))
    await quota.add_tokens(reservation, tokens_in=100, tokens_out=30)
    usage = await quota.usage_snapshot(user.id)
    assert usage["monthly"]["tokens_in"] == 100
    assert usage["monthly"]["tokens_out"] == 30


@pytest.mark.asyncio
async def test_unlimited_plan_never_blocks(db):
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=None, daily=None)
    for _ in range(20):
        await quota.reserve(user, p)


@pytest.mark.asyncio
async def test_burst_window_exhaustion(db):
    quota = QuotaService(db)
    user = await make_user(db)
    p = burst_plan(burst=3, weekly=None)
    for _ in range(3):
        await quota.reserve(user, p)
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p)


@pytest.mark.asyncio
async def test_weekly_limit_enforced_across_bursts(db):
    """Weekly cap applies even when each 5h burst window is far from full."""
    from datetime import datetime, timedelta, timezone

    quota = QuotaService(db)
    user = await make_user(db)
    p = burst_plan(burst=2, weekly=4)
    start = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
    # Two separate burst blocks (far apart), 2 requests each -> weekly = 4.
    for offset_h in (0, 24):
        for i in range(2):
            await quota.reserve(user, p, now=start + timedelta(hours=offset_h, minutes=i))
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p, now=start + timedelta(hours=48))



@pytest.mark.asyncio
async def test_burst_refund_keeps_weekly_consistent(db):
    """A failed reservation must not leak into the weekly counter."""
    quota = QuotaService(db)
    user = await make_user(db)
    p = burst_plan(burst=1, weekly=5)
    await quota.reserve(user, p)
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p)  # burst full -> whole reservation rolled back
    usage = await quota.usage_snapshot(user.id)
    assert usage["weekly"]["requests"] == 1  # only the successful one counts


@pytest.mark.asyncio
async def test_consume_additional_heavy_request(db):
    """A heavy request deducts additional quota units on all active windows."""
    quota = QuotaService(db)
    user = await make_user(db)
    p = plan(monthly=4, daily=2)

    # Base reservation: 1 request consumed
    reservation = await quota.reserve(user, p)
    usage = await quota.usage_snapshot(user.id)
    assert usage["daily"]["requests"] == 1
    assert usage["monthly"]["requests"] == 1

    # Heavy request burned 1 extra quota unit
    await quota.consume_additional(reservation, 1)
    usage_after = await quota.usage_snapshot(user.id)
    assert usage_after["daily"]["requests"] == 2
    assert usage_after["monthly"]["requests"] == 2

    # Now daily limit of 2 is fully exhausted -> next reservation fails
    with pytest.raises(QuotaExceededError):
        await quota.reserve(user, p)


def test_calculate_dynamic_quota_cost():
    from app.ai.providers.base import ToolCall
    from app.subscriptions.quota import calculate_dynamic_quota_cost

    # 1. Normal short conversation: < 1200 tokens, 0 tools -> 1 quota (0 extra)
    extra, total = calculate_dynamic_quota_cost(tokens_in=300, tokens_out=200, tool_calls=[])
    assert extra == 0
    assert total == 1

    # 2. Token brackets (0 tools)
    # Tier 1: 1200 - 2499 -> extra 1, total 2
    extra, total = calculate_dynamic_quota_cost(tokens_in=1000, tokens_out=500)
    assert extra == 1
    assert total == 2

    # Tier 2: 2500 - 4499 -> extra 2, total 3
    extra, total = calculate_dynamic_quota_cost(tokens_in=1500, tokens_out=1500)
    assert extra == 2
    assert total == 3

    # Tier 3: 4500 - 6999 -> extra 3, total 4
    extra, total = calculate_dynamic_quota_cost(tokens_in=3000, tokens_out=2000)
    assert extra == 3
    assert total == 4

    # Tier 4: 7000 - 9999 -> extra 4, total 5
    extra, total = calculate_dynamic_quota_cost(tokens_in=4000, tokens_out=4000)
    assert extra == 4
    assert total == 5

    # Tier 5: 10000+ -> extra 5, total 6
    extra, total = calculate_dynamic_quota_cost(tokens_in=6000, tokens_out=5000)
    assert extra == 5
    assert total == 6

    # 3. Tool execution costs (with low tokens)
    # 1 tool -> extra 1, total 2
    t1 = [ToolCall(id="1", name="web_search", arguments={})]
    extra, total = calculate_dynamic_quota_cost(tokens_in=100, tokens_out=100, tool_calls=t1)
    assert extra == 1
    assert total == 2

    # 2 tools -> extra 2, total 3
    t2 = t1 + [ToolCall(id="2", name="crypto_price", arguments={})]
    extra, total = calculate_dynamic_quota_cost(tokens_in=100, tokens_out=100, tool_calls=t2)
    assert extra == 2
    assert total == 3

    # 3 tools -> extra 3, total 4
    t3 = t2 + [ToolCall(id="3", name="weather", arguments={})]
    extra, total = calculate_dynamic_quota_cost(tokens_in=100, tokens_out=100, tool_calls=t3)
    assert extra == 3
    assert total == 4

    # 4 tools -> extra 4, total 5
    t4 = t3 + [ToolCall(id="4", name="wikipedia", arguments={})]
    extra, total = calculate_dynamic_quota_cost(tokens_in=100, tokens_out=100, tool_calls=t4)
    assert extra == 4
    assert total == 5

    # 4. Image generation (+4 tool cost)
    t_img = [ToolCall(id="img", name="generate_image", arguments={})]
    extra, total = calculate_dynamic_quota_cost(tokens_in=200, tokens_out=200, tool_calls=t_img)
    assert extra == 4
    assert total == 5

    # 5. Combined heavy workload: 7500 tokens (extra 4) + 2 tools (extra 2) -> extra 6, total 7
    extra, total = calculate_dynamic_quota_cost(tokens_in=4000, tokens_out=3500, tool_calls=t2)
    assert extra == 6
    assert total == 7

    # 6. Maximum load hitting the default cap of 8:
    # 10500 tokens (extra 5) + 3 tools (extra 3) -> 8 extra -> capped at 7 extra, total 8
    extra, total = calculate_dynamic_quota_cost(tokens_in=6000, tokens_out=4500, tool_calls=t3)
    assert extra == 7
    assert total == 8

    # 7. Custom cap support
    extra, total = calculate_dynamic_quota_cost(
        tokens_in=6000, tokens_out=4500, tool_calls=t3, max_total_cost=10
    )
    assert extra == 8
    assert total == 9


@pytest.mark.asyncio
async def test_free_and_ultra_bypass_weekly_limits(db):
    """ULTRA still bypasses weekly limits, but FREE enforces daily and weekly limits."""
    quota = QuotaService(db)

    # ULTRA plan with weekly=1 and burst=10 -> bypasses weekly limit
    ultra_user = await make_user(db)
    ultra_p = PlanDefinition(
        tier="ULTRA",
        burst_message_limit=10,
        burst_window_hours=5,
        weekly_message_limit=1,  # Should be bypassed
        monthly_message_limit=None,
        daily_message_limit=None,
        max_context_messages=10,
        max_memory_items=5,
        max_input_tokens=100,
        max_output_tokens=50,
        provider="fake",
        model="m",
        rate_limit=RateLimitConfig(per_second=None, per_minute=None),
    )
    for _ in range(3):
        await quota.reserve(ultra_user, ultra_p)

    # FREE plan enforces weekly limit
    free_user = await make_user(db)
    free_p = PlanDefinition(
        tier="FREE",
        burst_message_limit=10,
        burst_window_hours=5,
        weekly_message_limit=2,  # Enforced
        monthly_message_limit=None,
        daily_message_limit=None,
        max_context_messages=10,
        max_memory_items=5,
        max_input_tokens=100,
        max_output_tokens=50,
        provider="fake",
        model="m",
        rate_limit=RateLimitConfig(per_second=None, per_minute=None),
    )
    await quota.reserve(free_user, free_p)
    await quota.reserve(free_user, free_p)
    with pytest.raises(QuotaExceededError) as exc_weekly:
        await quota.reserve(free_user, free_p)
    assert exc_weekly.value.period_type == "weekly"

    # FREE plan enforces daily limit
    free_daily_user = await make_user(db)
    free_daily_p = PlanDefinition(
        tier="FREE",
        burst_message_limit=10,
        burst_window_hours=5,
        weekly_message_limit=10,
        monthly_message_limit=None,
        daily_message_limit=2,  # Enforced
        max_context_messages=10,
        max_memory_items=5,
        max_input_tokens=100,
        max_output_tokens=50,
        provider="fake",
        model="m",
        rate_limit=RateLimitConfig(per_second=None, per_minute=None),
    )
    await quota.reserve(free_daily_user, free_daily_p)
    await quota.reserve(free_daily_user, free_daily_p)
    with pytest.raises(QuotaExceededError) as exc_daily:
        await quota.reserve(free_daily_user, free_daily_p)
    assert exc_daily.value.period_type == "daily"


@pytest.mark.asyncio
async def test_free_plan_blocks_when_daily_or_weekly_limit_exceeded(db):
    """FREE tier blocks when daily limit (100) or weekly limit (300) is exceeded."""
    from app.config.app_config import load_plans_config
    from app.config.settings import Settings
    from app.database.models import UsageRecord

    settings = Settings(
        _env_file=None,
        telegram_bot_token="1:t",
        database_url="sqlite+aiosqlite://",
        llm_provider="local",
        default_model="m",
    )
    real_plans = load_plans_config(settings)
    free_plan = real_plans.get_plan("FREE")
    assert free_plan.daily_message_limit == 100
    assert free_plan.weekly_message_limit == 300
    assert free_plan.burst_message_limit == 30

    quota = QuotaService(db)
    now = utcnow()
    daily_key = QuotaService._daily_key(now)
    weekly_key = QuotaService._weekly_key(now)

    # 1. Assert FREE blocks when daily limit of 100 is exceeded
    daily_user = await make_user(db)
    async with db() as session:
        session.add(
            UsageRecord(
                user_id=daily_user.id,
                period_type="daily",
                period_key=daily_key,
                requests=100,
            )
        )
        await session.commit()

    with pytest.raises(QuotaExceededError) as exc_daily:
        await quota.reserve(daily_user, free_plan, now=now)
    assert exc_daily.value.period_type == "daily"
    assert "روزانه" in exc_daily.value.user_message

    # 2. Assert FREE blocks when weekly limit of 300 is exceeded
    weekly_user = await make_user(db)
    async with db() as session:
        session.add(
            UsageRecord(
                user_id=weekly_user.id,
                period_type="weekly",
                period_key=weekly_key,
                requests=300,
            )
        )
        await session.commit()

    with pytest.raises(QuotaExceededError) as exc_weekly:
        await quota.reserve(weekly_user, free_plan, now=now)
    assert exc_weekly.value.period_type == "weekly"
    assert "هفتگی" in exc_weekly.value.user_message

    # 3. Assert reservation succeeds when within limits (e.g. daily 99, weekly 299)
    fresh_user = await make_user(db)
    async with db() as session:
        session.add(
            UsageRecord(
                user_id=fresh_user.id,
                period_type="daily",
                period_key=daily_key,
                requests=99,
            )
        )
        session.add(
            UsageRecord(
                user_id=fresh_user.id,
                period_type="weekly",
                period_key=weekly_key,
                requests=299,
            )
        )
        await session.commit()

    res = await quota.reserve(fresh_user, free_plan, now=now)
    assert res is not None


@pytest.mark.asyncio
async def test_quota_exceeded_error_message_contains_remaining_time(db):
    """When burst quota is exhausted, exception message includes remaining time and upgrade link."""
    quota = QuotaService(db)
    user = await make_user(db)
    p = burst_plan(burst=1, weekly=None)

    await quota.reserve(user, p)
    with pytest.raises(QuotaExceededError) as exc_info:
        await quota.reserve(user, p)

    err = exc_info.value
    assert err.retry_after_seconds is not None
    assert err.retry_after_seconds > 0
    assert err.period_type == "burst"
    assert "سهمیه ۵ ساعته" in err.user_message
    assert "زمان باقیمانده" in err.user_message
    assert "daramet.com/qvkem" in err.user_message


