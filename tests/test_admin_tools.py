"""Unit and integration tests for Admin Tools, Moderation Tools, Group Settings,
and Pipeline SuperAdmin / Personality Customization.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.bot.pipeline import run_chat_pipeline
from app.config.app_config import PersonalityConfig
from app.database.models import User, UserStatus
from app.exceptions import ForbiddenError, PlanNotFoundError, UserNotFoundError
from app.tools.admin_tools import (
    DeleteMessageTool,
    GroupSettingsTool,
    ModerationTool,
    SuperAdminTool,
    parse_duration_to_seconds,
)
from app.tools.base import ToolRegistry
from app.ai.providers.base import ChatMessage, GenerationResult, ToolCall
from tests.conftest import TEST_ADMIN_ID
from tests.helpers import make_incoming
from tests.test_permissions import seed_user


# Helper to collect pipeline send calls
async def collect_send(parts: list[str]):
    counter = {"n": 0}

    async def send(text: str):
        counter["n"] += 1

        class Sent:
            message_id = 5000 + counter["n"]

        parts.append(text)
        return Sent()

    return send


# ==============================================================================
# 1. DeleteMessageTool Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_delete_message_tool_success():
    bot = AsyncMock()
    bot.delete_message = AsyncMock(return_value=True)
    tool = DeleteMessageTool(bot_getter=lambda: bot)

    # Valid deletion with chat_id in arguments
    result = await tool.execute(
        arguments={"message_id": 12345, "chat_id": -100111},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-100111,
    )
    assert result.success is True
    assert "12345" in result.content
    bot.delete_message.assert_awaited_once_with(chat_id=-100111, message_id=12345)

    # Valid deletion relying on default chat_id parameter
    bot.delete_message.reset_mock()
    result_default_chat = await tool.execute(
        arguments={"message_id": 67890},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-100222,
    )
    assert result_default_chat.success is True
    bot.delete_message.assert_awaited_once_with(chat_id=-100222, message_id=67890)


@pytest.mark.asyncio
async def test_delete_message_tool_missing_id():
    bot = AsyncMock()
    tool = DeleteMessageTool(bot_getter=lambda: bot)

    # Missing message_id
    result = await tool.execute(
        arguments={},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-100111,
    )
    assert result.success is False
    assert "required" in result.content.lower() or "الزامی" in result.content

    # Missing chat_id (neither in arguments nor in context)
    result_no_chat = await tool.execute(
        arguments={"message_id": 123},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=None,
    )
    assert result_no_chat.success is False


@pytest.mark.asyncio
async def test_delete_message_tool_bot_error_and_unavailable():
    # Bot is None
    tool_no_bot = DeleteMessageTool(bot_getter=lambda: None)
    res_no_bot = await tool_no_bot.execute(
        arguments={"message_id": 123},
        chat_id=-100111,
    )
    assert res_no_bot.success is False
    assert "unavailable" in res_no_bot.content.lower()

    # Bot delete_message raises exception
    bot = AsyncMock()
    bot.delete_message.side_effect = Exception("Telegram API error: message not found")
    tool = DeleteMessageTool(bot_getter=lambda: bot)

    result = await tool.execute(
        arguments={"message_id": 12345},
        chat_id=-100111,
    )
    assert result.success is False
    assert "خطا در حذف پیام" in result.content


# ==============================================================================
# 2. ModerationTool Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_moderation_tool_duration_parser():
    assert parse_duration_to_seconds(None) == 365 * 86400
    assert parse_duration_to_seconds(60) == 60
    assert parse_duration_to_seconds("forever") == 365 * 86400
    assert parse_duration_to_seconds("همیشگی") == 365 * 86400
    assert parse_duration_to_seconds("دائمی") == 365 * 86400
    assert parse_duration_to_seconds("30m") == 30 * 60
    assert parse_duration_to_seconds("2h") == 2 * 3600
    assert parse_duration_to_seconds("3d") == 3 * 86400
    assert parse_duration_to_seconds("۲ ساعت") == 2 * 3600
    assert parse_duration_to_seconds("یک روز") == 86400
    assert parse_duration_to_seconds("۳۰ دقیقه") == 1800
    assert parse_duration_to_seconds("invalid") == 365 * 86400


@pytest.mark.asyncio
async def test_moderation_tool_actions_by_superadmin(container):
    bot = AsyncMock()
    bot.ban_chat_member = AsyncMock(return_value=True)
    bot.unban_chat_member = AsyncMock(return_value=True)
    bot.restrict_chat_member = AsyncMock(return_value=True)
    bot.pin_chat_message = AsyncMock(return_value=True)

    tool = ModerationTool(bot_getter=lambda: bot, container=container)
    target_id = 987654
    chat_id = -1001234567890

    # 1. Kick
    res_kick = await tool.execute(
        arguments={"action": "kick", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_kick.success is True
    assert "اخراج" in res_kick.content
    bot.ban_chat_member.assert_awaited()
    bot.unban_chat_member.assert_awaited()

    # 2. Mute (custom duration)
    res_mute = await tool.execute(
        arguments={"action": "mute", "target_user_id": target_id, "duration": "30m"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_mute.success is True
    assert "بی‌صدا" in res_mute.content
    bot.restrict_chat_member.assert_awaited()

    # 2b. Mute with Persian action alias "سکوت" and Persian duration "۲ ساعت" via reply metadata
    res_sokoot = await tool.execute(
        arguments={"action": "سکوت", "duration": "۲ ساعت"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
        metadata={"reply_to_user_id": target_id},
    )
    assert res_sokoot.success is True
    assert "سکوت" in res_sokoot.content or "بی‌صدا" in res_sokoot.content
    assert "۲ ساعت" in res_sokoot.content or "2 ساعت" in res_sokoot.content

    # 3. Unmute
    res_unmute = await tool.execute(
        arguments={"action": "unmute", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_unmute.success is True
    assert "محدودیت" in res_unmute.content

    # 4. Group Ban (gban)
    res_ban = await tool.execute(
        arguments={"action": "group_ban", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_ban.success is True
    assert "مسدود (بن)" in res_ban.content

    # 5. Group Unban (gunban)
    res_unban = await tool.execute(
        arguments={"action": "group_unban", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_unban.success is True
    assert "مسدودیت" in res_unban.content

    # 6. Pin message
    res_pin = await tool.execute(
        arguments={"action": "pin", "message_id": 999},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_pin.success is True
    assert "سنجاق" in res_pin.content
    bot.pin_chat_message.assert_awaited_with(chat_id=chat_id, message_id=999)


@pytest.mark.asyncio
async def test_moderation_tool_admin_checks(container):
    bot = AsyncMock()
    tool = ModerationTool(bot_getter=lambda: bot, container=container)
    chat_id = -1001234567890
    regular_user_id = 222333444

    # Regular user who is not a group admin
    mock_member = MagicMock()
    mock_member.status = "member"
    bot.get_chat_member = AsyncMock(return_value=mock_member)

    res_denied = await tool.execute(
        arguments={"action": "kick", "target_user_id": 5555},
        user_telegram_id=regular_user_id,
        chat_id=chat_id,
    )
    assert res_denied.success is False
    assert "دسترسی غیرمجاز" in res_denied.content

    # Group administrator (status="administrator") allowed
    mock_admin = MagicMock()
    mock_admin.status = "administrator"
    bot.get_chat_member = AsyncMock(return_value=mock_admin)
    bot.ban_chat_member = AsyncMock(return_value=True)
    bot.unban_chat_member = AsyncMock(return_value=True)

    res_admin_ok = await tool.execute(
        arguments={"action": "kick", "target_user_id": 5555},
        user_telegram_id=regular_user_id,
        chat_id=chat_id,
    )
    assert res_admin_ok.success is True

    # Unknown / missing parameters
    res_no_target = await tool.execute(
        arguments={"action": "kick"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_no_target.success is False

    res_no_pin_id = await tool.execute(
        arguments={"action": "pin"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_no_pin_id.success is False

    res_invalid_action = await tool.execute(
        arguments={"action": "unknown_action", "target_user_id": 5555},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res_invalid_action.success is False


# ==============================================================================
# 3. SuperAdminTool Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_super_admin_tool_all_actions(db, container):
    target_id = 777888
    await seed_user(db, target_id)
    tool = SuperAdminTool(container)

    # 1. set_plan
    res_plan = await tool.execute(
        arguments={"action": "set_plan", "target_user_id": target_id, "tier": "PRO", "duration_code": "1"},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_plan.success is True
    assert "PRO" in res_plan.content
    user = await container.admin.require_target_exists(target_id)
    assert user.subscription_tier == "PRO"
    assert user.subscription_expires_at is not None

    # 2. bot_ban
    res_ban = await tool.execute(
        arguments={"action": "bot_ban", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_ban.success is True
    assert "BANNED" in res_ban.content
    user = await container.admin.require_target_exists(target_id)
    assert user.status == UserStatus.BANNED.value

    # 3. bot_unban
    res_unban = await tool.execute(
        arguments={"action": "bot_unban", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_unban.success is True
    assert "ACTIVE" in res_unban.content
    user = await container.admin.require_target_exists(target_id)
    assert user.status == UserStatus.ACTIVE.value

    # 4. bot_disable
    res_disable = await tool.execute(
        arguments={"action": "bot_disable", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_disable.success is True
    assert "DISABLED" in res_disable.content
    user = await container.admin.require_target_exists(target_id)
    assert user.status == UserStatus.DISABLED.value

    # 5. bot_enable
    res_enable = await tool.execute(
        arguments={"action": "bot_enable", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_enable.success is True
    assert "ACTIVE" in res_enable.content
    user = await container.admin.require_target_exists(target_id)
    assert user.status == UserStatus.ACTIVE.value

    # 6. reset_quota
    res_quota = await tool.execute(
        arguments={"action": "reset_quota", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_quota.success is True
    assert "بازنشانی" in res_quota.content

    # 7. reset_memory
    await container.memory.remember(target_id, "User likes Python", importance=0.9)
    res_mem = await tool.execute(
        arguments={"action": "reset_memory", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_mem.success is True
    assert "پاک شد" in res_mem.content
    memories = await container.memory.list_user_memories(target_id)
    assert len(memories) == 0

    # 8. get_info
    res_info = await tool.execute(
        arguments={"action": "get_info", "target_user_id": target_id},
        user_telegram_id=TEST_ADMIN_ID,
    )
    assert res_info.success is True
    assert str(target_id) in res_info.content
    assert "PRO" in res_info.content


@pytest.mark.asyncio
async def test_super_admin_tool_non_superadmin_forbidden(db, container):
    target_id = 777888
    await seed_user(db, target_id)
    tool = SuperAdminTool(container)

    # Calling with non-admin user ID
    res = await tool.execute(
        arguments={"action": "bot_ban", "target_user_id": target_id},
        user_telegram_id=999999999,
    )
    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content

    # Calling with None user ID
    res_none = await tool.execute(
        arguments={"action": "bot_ban", "target_user_id": target_id},
        user_telegram_id=None,
    )
    assert res_none.success is False
    assert "دسترسی غیرمجاز" in res_none.content


# ==============================================================================
# 4. GroupSettingsTool Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_group_settings_tool_customization(db, container):
    chat_id = -1005555555555
    await container.groups.ensure_group(chat_id, title="گروه هوش مصنوعی", chat_type="supergroup")

    tool = GroupSettingsTool(container)

    # Super admin modifies tone, emoji_usage, custom_style_instructions, and context_limit
    res = await tool.execute(
        arguments={
            "tone": "nerd",
            "emoji_usage": "none",
            "custom_style_instructions": "همیشه از اصطلاحات تخصصی کامپیوتر و لینوکس استفاده کن.",
            "context_limit": 45,
        },
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res.success is True
    assert "nerd" in res.content
    assert "none" in res.content

    # Verify database state
    group = await container.groups.get_by_chat_id(chat_id)
    assert group.context_limit == 45

    personality = await container.groups.get_group_personality(chat_id, global_default=container.bot_cfg.personality)
    assert personality.tone == "nerd"
    assert personality.emoji_usage == "none"
    assert "اصطلاحات تخصصی" in personality.custom_style_instructions


@pytest.mark.asyncio
async def test_group_settings_tool_permissions(db, container):
    chat_id = -1005555555555
    await container.groups.ensure_group(chat_id, title="گروه هوش مصنوعی", chat_type="supergroup")

    bot = AsyncMock()
    container.runtime.bot = bot
    tool = GroupSettingsTool(container)

    # Non-admin user in group
    mock_member = MagicMock()
    mock_member.status = "member"
    bot.get_chat_member = AsyncMock(return_value=mock_member)

    res_denied = await tool.execute(
        arguments={"tone": "rude"},
        user_telegram_id=333444,
        chat_id=chat_id,
    )
    assert res_denied.success is False
    assert "فقط مدیران" in res_denied.content

    # Executing outside a group (chat_id=None)
    res_no_chat = await tool.execute(
        arguments={"tone": "rude"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=None,
    )
    assert res_no_chat.success is False
    assert "درون گروه‌ها" in res_no_chat.content


# ==============================================================================
# 5. Pipeline SuperAdmin Integration Test
# ==============================================================================

@pytest.mark.asyncio
async def test_pipeline_super_admin_tool_invocation(db, container):
    """Test super admin sending a natural language command that invokes SuperAdminTool via LLM."""
    target_id = 666777
    await seed_user(db, target_id)

    # Setup tool registry in container
    tool_registry = ToolRegistry()
    tool_registry.register(SuperAdminTool(container))
    tool_registry.register(DeleteMessageTool(container.runtime_bot_getter))
    tool_registry.register(ModerationTool(container.runtime_bot_getter, container))
    tool_registry.register(GroupSettingsTool(container))
    container.tools = tool_registry
    container.ai._tools = tool_registry

    # Fake LLM provider that simulates function calling for super admin
    class SuperAdminFakeProvider:
        name = "fake"

        def __init__(self):
            self.calls = 0

        async def generate(self, messages, options):
            self.calls += 1
            if self.calls == 1:
                # LLM decides to call super_admin_manage_user tool
                return GenerationResult(
                    content="",
                    provider="fake",
                    model=options.model,
                    tokens_in=30,
                    tokens_out=15,
                    latency_ms=20,
                    tool_calls=[
                        ToolCall(
                            id="call_admin_1",
                            name="super_admin_manage_user",
                            arguments={"action": "set_plan", "target_user_id": target_id, "tier": "ULTRA"},
                        )
                    ],
                )
            else:
                # LLM summarizes tool execution result to admin
                tool_msg = next((m for m in messages if m.role == "tool"), None)
                assert tool_msg is not None
                assert "ULTRA" in tool_msg.content
                return GenerationResult(
                    content="پلن کاربر با موفقیت به ULTRA ارتقا یافت.",
                    provider="fake",
                    model=options.model,
                    tokens_in=40,
                    tokens_out=20,
                    latency_ms=25,
                )

    fake_prov = SuperAdminFakeProvider()
    container.ai._router.register("fake", fake_prov)

    incoming = make_incoming(
        sender_tg_id=TEST_ADMIN_ID,
        text="کسمگز پلن کاربر 666777 رو بکن الترا",
        tg_message_id=501,
    )
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))

    assert outcome.responded is True
    assert outcome.reason == "ok"
    assert any("ULTRA" in p or "ارتقا یافت" in p for p in parts)

    # Verify user plan updated in database
    target_user = await container.admin.require_target_exists(target_id)
    assert target_user.subscription_tier == "ULTRA"


# ==============================================================================
# 6. Group Personality Customization & PromptBuilder Test
# ==============================================================================

@pytest.mark.asyncio
async def test_group_personality_customization_prompt_builder(db, container):
    """Test group personality overrides being correctly applied in PromptBuilder and pipeline."""
    chat_id = -100999888777
    await container.groups.ensure_group(chat_id, title="گروه گیک‌ها", chat_type="supergroup")

    # Set group personality overrides
    await container.groups.set_group_personality(
        chat_id,
        {
            "tone": "nerd",
            "emoji_usage": "none",
            "humor": "high",
            "custom_style_instructions": "حتماً پاسخ‌ها را با اصطلاحات شبکه و لینوکس توضیح بده.",
        },
    )

    # 1. Verify get_group_personality merges with global default
    group_p = await container.groups.get_group_personality(chat_id, global_default=container.bot_cfg.personality)
    assert group_p.tone == "nerd"
    assert group_p.emoji_usage == "none"
    assert group_p.humor == "high"
    assert "لینوکس" in group_p.custom_style_instructions

    # 2. Verify PromptBuilder.build_system_prompt produces the customized prompt
    sys_prompt = container.prompts.build_system_prompt(
        chat_title="گروه گیک‌ها",
        chat_type="supergroup",
        language="fa",
        personality_override=group_p,
    )
    # Check tone description
    assert "geeky" in sys_prompt or "خوره" in sys_prompt
    # Check emoji description
    assert "DO NOT use any emojis" in sys_prompt
    # Check custom style instructions
    assert "اصطلاحات شبکه و لینوکس" in sys_prompt

    # 3. Verify pipeline applies group personality override into LLM messages
    incoming = make_incoming(
        chat_id=chat_id,
        chat_title="گروه گیک‌ها",
        text="کسمگز پروتکل BGP چطور کار میکنه؟",
        tg_message_id=601,
    )
    parts: list[str] = []
    outcome = await run_chat_pipeline(container, incoming, await collect_send(parts))

    assert outcome.responded is True
    # Verify the system message generated in container.fake_provider
    call_messages, _options = container.fake_provider.calls[-1]
    system_msg = next((m for m in call_messages if m.role == "system"), None)
    assert system_msg is not None
    assert "DO NOT use any emojis" in system_msg.content
    assert "اصطلاحات شبکه و لینوکس" in system_msg.content
