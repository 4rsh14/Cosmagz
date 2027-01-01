"""Permission tests: super admin, fake admins, audit logging."""

import pytest

from app.admin.service import AdminService
from app.database.models import User, UserStatus
from app.exceptions import ForbiddenError, PlanNotFoundError, UserNotFoundError
from app.database.repositories.bundle import Repositories

from tests.conftest import TEST_ADMIN_ID


async def seed_user(db, telegram_id: int = 555555) -> User:
    async with db() as session:
        user = User(telegram_user_id=telegram_id)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


def make_admin(db, settings, container) -> AdminService:
    # container already wires AdminService; reuse it for realism.
    return container.admin


@pytest.mark.asyncio
async def test_super_admin_authorized(db, settings, container):
    admin = make_admin(db, settings, container)
    admin.assert_super_admin(TEST_ADMIN_ID)  # no exception


@pytest.mark.asyncio
async def test_fake_admin_denied(db, settings, container):
    admin = make_admin(db, settings, container)
    with pytest.raises(ForbiddenError):
        admin.assert_super_admin(999999)
    with pytest.raises(ForbiddenError):
        admin.assert_super_admin(None)


@pytest.mark.asyncio
async def test_unconfigured_admin_denies_everyone(settings):
    from app.utils.cache import make_cache_registry

    unconfigured = settings.model_copy(update={"admin_telegram_id": None})
    svc = AdminService(None, make_cache_registry(), unconfigured)
    with pytest.raises(ForbiddenError):
        svc.assert_super_admin(TEST_ADMIN_ID)


@pytest.mark.asyncio
async def test_setplan_changes_tier_and_audits(db, settings, container):
    await seed_user(db)
    admin = make_admin(db, settings, container)
    change = await admin.set_plan(TEST_ADMIN_ID, 555555, "pro")
    assert change.previous == "FREE"
    assert change.new == "PRO"
    user = await admin.require_target_exists(555555)
    assert user.subscription_tier == "PRO"

    async with db() as session:
        entries = await Repositories(session).audit.list_recent()
    assert any(
        e.action == "set_plan" and e.previous_value == "FREE" and e.new_value == "PRO"
        for e in entries
    )


@pytest.mark.asyncio
async def test_setplan_fake_admin_denied_and_no_change(db, settings, container):
    await seed_user(db)
    admin = make_admin(db, settings, container)
    with pytest.raises(ForbiddenError):
        await admin.set_plan(999999, 555555, "ULTRA")
    user = await admin.require_target_exists(555555)
    assert user.subscription_tier == "FREE"


@pytest.mark.asyncio
async def test_setplan_invalid_tier(db, settings, container):
    await seed_user(db)
    admin = make_admin(db, settings, container)
    with pytest.raises(PlanNotFoundError):
        await admin.set_plan(TEST_ADMIN_ID, 555555, "diamond")


@pytest.mark.asyncio
async def test_setplan_unknown_target(db, settings, container):
    admin = make_admin(db, settings, container)
    with pytest.raises(UserNotFoundError):
        await admin.set_plan(TEST_ADMIN_ID, 31337, "PRO")


@pytest.mark.asyncio
async def test_ban_unban_disable_enable_flow_with_audit(db, settings, container):
    await seed_user(db)
    admin = make_admin(db, settings, container)

    assert await admin.ban(TEST_ADMIN_ID, 555555) == "ACTIVE"
    assert (await admin.require_target_exists(555555)).status == UserStatus.BANNED.value

    await admin.unban(TEST_ADMIN_ID, 555555)
    assert (await admin.require_target_exists(555555)).status == UserStatus.ACTIVE.value

    await admin.disable(TEST_ADMIN_ID, 555555)
    assert (await admin.require_target_exists(555555)).status == UserStatus.DISABLED.value

    await admin.enable(TEST_ADMIN_ID, 555555)
    assert (await admin.require_target_exists(555555)).status == UserStatus.ACTIVE.value

    async with db() as session:
        entries = await Repositories(session).audit.list_recent(limit=10)
    actions = [e.action for e in entries]
    for expected in ("ban", "unban", "disable", "enable"):
        assert expected in actions


@pytest.mark.asyncio
async def test_status_commands_require_admin(db, settings, container):
    await seed_user(db)
    admin = make_admin(db, settings, container)
    with pytest.raises(ForbiddenError):
        await admin.ban(424242, 555555)


@pytest.mark.asyncio
async def test_get_user_info_requires_admin(db, settings, container):
    await seed_user(db)
    admin = make_admin(db, settings, container)
    info = await admin.get_user_info(TEST_ADMIN_ID, 555555)
    assert info["subscription_tier"] == "FREE"
    with pytest.raises(ForbiddenError):
        await admin.get_user_info(1337, 555555)


@pytest.mark.asyncio
async def test_reset_quota_via_admin(db, settings, container):
    user = await seed_user(db)
    reservation_plan = __import__(
        "tests.test_quota", fromlist=["plan"]
    ).plan(monthly=1)
    await container.quota.reserve(user, reservation_plan)
    changed = await container.admin.reset_quota(TEST_ADMIN_ID, 555555)
    assert changed is True
    usage = await container.quota.usage_snapshot(user.id)
    assert usage["monthly"]["requests"] == 0


@pytest.mark.asyncio
async def test_username_is_never_authorization():
    """Documenting the invariant: only numeric Telegram IDs authorize."""
    from app.bot.handlers.admin import _parse_user_id

    assert _parse_user_id("@some_admin") is None
    assert _parse_user_id("not-a-number") is None
    assert _parse_user_id("123456") == 123456
