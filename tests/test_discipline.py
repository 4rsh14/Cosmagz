"""Tests for autonomous user discipline & access moderation feature.

Validates:
1. English and Persian duration parsing (parse_duration_to_seconds)
2. UserService warning, suspension, pardon, and automatic ban expiry
3. DisciplineUserTool execution (warn, suspend, pardon, check, permission checks)
4. Pipeline handling of banned users (private notice vs group silence)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import pytest

from app.database.models import User, UserStatus
from app.tools.discipline import DisciplineUserTool, parse_duration_to_seconds
from app.bot.pipeline import run_chat_pipeline
from tests.conftest import TEST_ADMIN_ID
from tests.helpers import make_incoming


# ---------------------------------------------------------------------------
# 1. Duration parsing tests
# ---------------------------------------------------------------------------


def test_parse_duration_to_seconds_english():
    assert parse_duration_to_seconds("30m") == 1800
    assert parse_duration_to_seconds("1h") == 3600
    assert parse_duration_to_seconds("6h") == 21600
    assert parse_duration_to_seconds("1d") == 86400
    assert parse_duration_to_seconds("3 days") == 3 * 86400
    assert parse_duration_to_seconds("1w") == 7 * 86400
    assert parse_duration_to_seconds("permanent") >= 365 * 86400
    assert parse_duration_to_seconds("forever") >= 365 * 86400
    assert parse_duration_to_seconds(None) == 3600
    assert parse_duration_to_seconds(7200) == 7200


def test_parse_duration_to_seconds_persian():
    assert parse_duration_to_seconds("۲ ساعت") == 7200
    assert parse_duration_to_seconds("یک روز") == 86400
    assert parse_duration_to_seconds("۳۰ دقیقه") == 1800
    assert parse_duration_to_seconds("دائمی") >= 365 * 86400
    assert parse_duration_to_seconds("همیشگی") >= 365 * 86400


# ---------------------------------------------------------------------------
# 2. UserService discipline methods & automatic ban expiry tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_service_warn_and_pardon(container):
    user_id = 111222333
    user, _ = await container.users.ensure_user(user_id, username="badguy")

    # Warn 1
    w1 = await container.users.record_warning(user_id, "فحاشی رکیک")
    assert w1["warning_count"] == 1
    assert w1["reason"] == "فحاشی رکیک"

    # Warn 2
    w2 = await container.users.record_warning(user_id, "اسپم شدید")
    assert w2["warning_count"] == 2

    info = await container.users.get_discipline_info(user_id)
    assert info["warning_count"] == 2
    assert len(info["warnings"]) == 2

    # Pardon
    p = await container.users.pardon_user(user_id)
    assert p["status"] == UserStatus.ACTIVE.value
    assert p["warning_count"] == 0

    info_after = await container.users.get_discipline_info(user_id)
    assert info_after["warning_count"] == 0
    assert info_after["warnings"] == []


@pytest.mark.asyncio
async def test_user_service_suspension_and_automatic_expiry(container):
    user_id = 444555666
    user, _ = await container.users.ensure_user(user_id, username="troublemaker")

    # Suspend for 2 hours
    res = await container.users.suspend_user(user_id, duration_seconds=7200, reason="اصرار بر آزار سادیستی")
    assert res["status"] == UserStatus.BANNED.value
    assert res["is_permanent"] is False
    assert res["ban_until"] is not None

    refreshed = await container.users.require_user(user_id)
    assert refreshed.status == UserStatus.BANNED.value

    # Format notice
    notice = container.users.format_ban_notice(refreshed)
    assert "مسدود است" in notice
    assert "اصرار بر آزار سادیستی" in notice

    # Simulate ban time expiration by setting ban_until to past
    async with container.sessionmaker() as session:
        from app.database.repositories.bundle import Repositories
        past_time = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        u = await Repositories(session).users.get_by_telegram_id(user_id)
        settings = dict(u.settings or {})
        settings["ban_until"] = past_time
        await Repositories(session).users.set_user_status_and_settings(u.id, UserStatus.BANNED.value, settings)
        await session.commit()
    container.users._cache.invalidate(user_id)

    # Calling ensure_user should automatically unban the user
    recovered, _ = await container.users.ensure_user(user_id)
    assert recovered.status == UserStatus.ACTIVE.value
    assert "ban_until" not in (recovered.settings or {})


# ---------------------------------------------------------------------------
# 3. DisciplineUserTool execution tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_discipline_tool_warn_and_suspend(container):
    tool = DisciplineUserTool(container)
    target_id = 777888999
    await container.users.ensure_user(target_id, username="troll")

    # 1. Warn target (caller is self/interacting user)
    res_warn = await tool.execute(
        arguments={"action": "warn", "reason": "شوخی نامتعارف و عبور از خط قرمز"},
        user_telegram_id=target_id,
    )
    assert res_warn.success is True
    assert "اخطار شماره 1 از" in res_warn.content

    # 2. Check
    res_check = await tool.execute(
        arguments={"action": "check"},
        user_telegram_id=target_id,
    )
    assert res_check.success is True
    assert "تعداد اخطارها: 1 از" in res_check.content

    # 3. Suspend
    res_suspend = await tool.execute(
        arguments={"action": "suspend", "duration": "1d", "reason": "تکرار تخلف"},
        user_telegram_id=target_id,
    )
    assert res_suspend.success is True
    assert "مسدود شد (BANNED)" in res_suspend.content

    u = await container.users.require_user(target_id)
    assert u.status == UserStatus.BANNED.value

    # 4. Pardon
    res_pardon = await tool.execute(
        arguments={"action": "pardon"},
        user_telegram_id=target_id,
    )
    assert res_pardon.success is True
    assert "فعال (ACTIVE)" in res_pardon.content


@pytest.mark.asyncio
async def test_discipline_tool_security_guards(container):
    tool = DisciplineUserTool(container)
    attacker_id = 12345
    innocent_id = 67890
    await container.users.ensure_user(attacker_id)
    await container.users.ensure_user(innocent_id)

    # Non-admin attempting to ban another user via injection
    res_unauth = await tool.execute(
        arguments={"action": "suspend", "target_user_id": innocent_id, "duration": "1h"},
        user_telegram_id=attacker_id,
    )
    assert res_unauth.success is False
    assert "دسترسی غیرمجاز" in res_unauth.content

    # Attempting to ban the super admin
    res_admin_guard = await tool.execute(
        arguments={"action": "suspend", "target_user_id": int(TEST_ADMIN_ID)},
        user_telegram_id=int(TEST_ADMIN_ID),
    )
    assert res_admin_guard.success is False
    assert "مدیر ارشد" in res_admin_guard.content


# ---------------------------------------------------------------------------
# 4. Pipeline integration: private ban notice vs group silence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pipeline_banned_user_in_private_receives_notice(container):
    banned_id = 99887766
    await container.users.ensure_user(banned_id, username="bannedguy")
    await container.users.suspend_user(banned_id, duration_seconds=3600, reason="اسپم شدید")

    # In private chat, the banned user should get an informative notice without calling LLM
    incoming_pv = make_incoming(
        sender_tg_id=banned_id,
        chat_id=banned_id,
        chat_type="private",
        text="سلام ربات",
    )
    parts: list[str] = []

    async def collect_send(text: str):
        parts.append(text)

    outcome = await run_chat_pipeline(container, incoming_pv, collect_send)
    assert outcome.reason == "banned"
    assert len(parts) == 1
    assert "مسدود است" in parts[0]
    assert "اسپم شدید" in parts[0]
    assert container.fake_provider.calls == []

    # In group chat, the banned user should be completely ignored (silent)
    incoming_grp = make_incoming(
        sender_tg_id=banned_id,
        chat_id=-100999999,
        chat_type="supergroup",
        text="کسمگز سلام",
    )
    parts_grp: list[str] = []

    async def collect_send_grp(text: str):
        parts_grp.append(text)

    outcome_grp = await run_chat_pipeline(container, incoming_grp, collect_send_grp)
    assert outcome_grp.reason == "banned"
    assert parts_grp == []
    assert container.fake_provider.calls == []
