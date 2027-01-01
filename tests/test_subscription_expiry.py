"""Temporary subscription durations (codes 0/1/3/6/00) and expiry downgrade."""

from datetime import datetime, timedelta, timezone

import pytest

from app.admin.service import AdminService
from app.database.models import User
from app.exceptions import PlanNotFoundError
from app.users.service import UserService
from app.utils.cache import make_cache_registry

from tests.conftest import TEST_ADMIN_ID


async def seed_user(db, telegram_id: int = 424242) -> User:
    async with db() as session:
        user = User(telegram_user_id=telegram_id)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


@pytest.mark.asyncio
async def test_duration_code_sets_expiry(db, settings, container):
    await seed_user(db)
    change = await container.admin.set_plan(TEST_ADMIN_ID, 424242, "PRO", "0")
    assert change.new == "PRO"
    assert change.expires_at is not None
    remaining = change.expires_at - datetime.now(timezone.utc)
    assert timedelta(days=6) < remaining <= timedelta(days=7)


@pytest.mark.asyncio
async def test_all_codes_map_to_expected_days(db, settings, container):
    await seed_user(db)
    expected = {"0": 7, "1": 30, "3": 90, "6": 180}
    for code, days in expected.items():
        change = await container.admin.set_plan(TEST_ADMIN_ID, 424242, "PLUS", code)
        delta = change.expires_at - datetime.now(timezone.utc)
        assert timedelta(days=days - 1) < delta <= timedelta(days=days), f"code {code}"


@pytest.mark.asyncio
async def test_remove_code_00_reverts_to_free(db, settings, container):
    await seed_user(db)
    await container.admin.set_plan(TEST_ADMIN_ID, 424242, "ULTRA", "1")
    change = await container.admin.set_plan(TEST_ADMIN_ID, 424242, "00")
    user = await container.admin.require_target_exists(424242)
    assert change.new == "FREE"
    assert user.subscription_tier == "FREE"
    assert user.subscription_expires_at is None


@pytest.mark.asyncio
async def test_unknown_duration_code_rejected(db, settings, container):
    await seed_user(db)
    with pytest.raises(PlanNotFoundError):
        await container.admin.set_plan(TEST_ADMIN_ID, 424242, "PRO", "5")


@pytest.mark.asyncio
async def test_permanent_plan_has_no_expiry(db, settings, container):
    await seed_user(db)
    change = await container.admin.set_plan(TEST_ADMIN_ID, 424242, "ULTRA")
    assert change.expires_at is None


@pytest.mark.asyncio
async def test_expired_subscription_downgrades_on_ensure(db):
    svc = UserService(db, make_cache_registry())
    async with db() as session:
        user = User(
            telegram_user_id=777,
            subscription_tier="PRO",
            subscription_expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()

    loaded, _created = await svc.ensure_user(777)
    assert loaded.subscription_tier == "FREE"
    assert loaded.subscription_expires_at is None


@pytest.mark.asyncio
async def test_active_subscription_survives_ensure(db):
    svc = UserService(db, make_cache_registry())
    async with db() as session:
        user = User(
            telegram_user_id=888,
            subscription_tier="PLUS",
            subscription_expires_at=datetime.now(timezone.utc) + timedelta(days=10),
        )
        session.add(user)
        await session.commit()

    loaded, _created = await svc.ensure_user(888)
    assert loaded.subscription_tier == "PLUS"
    assert loaded.subscription_expires_at is not None
