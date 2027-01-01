"""Tests for welcome/farewell auto-delete system and channel management."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import Chat, Message, User

from app.services.welcome import (
    build_farewell_card,
    build_welcome_card,
    format_farewell_message,
    format_welcome_message,
    get_farewell_config,
    get_welcome_config,
    handle_left_chat_member,
    handle_new_chat_members,
    handle_welcome_callback,
    reset_welcome_state,
    schedule_message_deletion,
    set_farewell_config,
    set_welcome_config,
)
from app.tools.channel_tools import ChannelManagementTool


@pytest.fixture(autouse=True)
def clean_state():
    reset_welcome_state()
    yield
    reset_welcome_state()


def test_format_welcome_message_default():
    user = User(id=123, is_bot=False, first_name="Ali", username="ali_dev")
    text = format_welcome_message(None, [user], "توسعه‌دهندگان پایتون", "کسمگز")
    assert "خوش آمدید" in text
    assert 'href="tg://user?id=123"' in text
    assert "Ali" in text
    assert "توسعه‌دهندگان پایتون" in text
    assert "کسمگز" in text


def test_format_welcome_message_custom_template():
    user1 = User(id=101, is_bot=False, first_name="Reza", username="reza1")
    user2 = User(id=102, is_bot=False, first_name="Sara", username="sara2")
    template = "سلام {mention} عزیز، به گروه {title} خوش اومدی! آیدی تو: {id} و من {bot_name} هستم."
    text = format_welcome_message(template, [user1, user2], "تست گروه", "کسمگز")
    assert "Reza" in text
    assert "Sara" in text
    assert "تست گروه" in text
    assert "101, 102" in text
    assert "کسمگز" in text


def test_format_farewell_message():
    user = User(id=555, is_bot=False, first_name="Maryam", username="maryam")
    # Default
    default_text = format_farewell_message(None, user, "گروه تست", "کسمگز")
    assert "Maryam" in default_text
    assert "ترک کرد" in default_text

    # Custom
    custom_template = "خداحافظ {name} عزیز از گروه {title}!"
    custom_text = format_farewell_message(custom_template, user, "گروه تست", "کسمگز")
    assert custom_text == "خداحافظ Maryam عزیز از گروه گروه تست!"


@pytest.mark.asyncio
async def test_welcome_and_farewell_config_persistence(container):
    chat_id = -100987654321
    await container.groups.ensure_group(chat_id, title="گروه آزمایشی", chat_type="supergroup")

    # Initial default config
    cfg = await get_welcome_config(container, chat_id)
    assert cfg["enabled"] is True
    assert cfg["timer"] == 60  # Default 60 seconds auto-delete
    assert cfg["text"] is None

    # Update welcome config
    updated = await set_welcome_config(
        container, chat_id, {"enabled": True, "timer": 45, "text": "سلام {name} به {title}"}
    )
    assert updated["timer"] == 45
    assert updated["text"] == "سلام {name} به {title}"

    # Verify retrieval
    cfg2 = await get_welcome_config(container, chat_id)
    assert cfg2["timer"] == 45
    assert cfg2["text"] == "سلام {name} به {title}"

    # Update farewell config
    f_updated = await set_farewell_config(
        container, chat_id, {"enabled": True, "timer": 15, "text": "بای {name}"}
    )
    assert f_updated["enabled"] is True
    assert f_updated["timer"] == 15

    f_cfg = await get_farewell_config(container, chat_id)
    assert f_cfg["enabled"] is True
    assert f_cfg["timer"] == 15
    assert f_cfg["text"] == "بای {name}"


def test_build_welcome_and_farewell_cards():
    cfg = {"enabled": True, "timer": 60, "clean_previous": True, "text": None}
    text, markup = build_welcome_card(-1001, "گروه برنامه‌نویسان", cfg)
    assert "تنظیمات پیام خوش‌آمدگویی گروه:" in text
    assert "گروه برنامه‌نویسان" in text
    assert "۶۰ ثانیه" in text or "60 ثانیه" in text
    assert len(markup.inline_keyboard) == 3

    f_cfg = {"enabled": False, "timer": 30, "text": None}
    f_text, f_markup = build_farewell_card(-1001, "گروه برنامه‌نویسان", f_cfg)
    assert "تنظیمات پیام خداحافظی گروه:" in f_text
    assert "گروه برنامه‌نویسان" in f_text
    assert "۳۰ ثانیه" in f_text or "30 ثانیه" in f_text
    assert len(f_markup.inline_keyboard) == 3


@pytest.mark.asyncio
async def test_handle_new_chat_members_with_auto_delete(container):
    chat_id = -100223344
    await container.groups.ensure_group(chat_id, title="تیم توسعه", chat_type="supergroup")
    await set_welcome_config(container, chat_id, {"enabled": True, "timer": 30})

    mock_bot = AsyncMock()
    mock_sent_msg = MagicMock()
    mock_sent_msg.message_id = 9991
    mock_bot.send_message = AsyncMock(return_value=mock_sent_msg)

    chat = MagicMock()
    chat.id = chat_id
    chat.type = "supergroup"
    chat.title = "تیم توسعه"

    user = User(id=888, is_bot=False, first_name="Hossein")
    msg = MagicMock()
    msg.chat = chat
    msg.new_chat_members = [user]
    msg.bot = mock_bot
    msg.answer = AsyncMock(return_value=mock_sent_msg)

    await handle_new_chat_members(msg, container)
    assert msg.answer.call_count == 1
    call_args = msg.answer.call_args[0][0]
    assert "Hossein" in call_args
    assert "تیم توسعه" in call_args


@pytest.mark.asyncio
async def test_welcome_callback_toggle_and_timer(container):
    chat_id = -100554433
    await container.groups.ensure_group(chat_id, title="گروه تست", chat_type="supergroup")

    mock_bot = AsyncMock()
    mock_chat = MagicMock()
    mock_chat.title = "گروه تست"
    mock_bot.get_chat = AsyncMock(return_value=mock_chat)

    admin_id = container.settings.admin_telegram_id or 123456789
    cb = MagicMock()
    cb.from_user = User(id=admin_id, is_bot=False, first_name="Admin")
    cb.bot = mock_bot
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.answer = AsyncMock()

    # Toggle off
    cb.data = f"wlc:toggle:{chat_id}"
    await handle_welcome_callback(cb, container)
    cfg = await get_welcome_config(container, chat_id)
    assert cfg["enabled"] is False

    # Timer to 15s
    cb.data = f"wlc:timer:{chat_id}:15"
    await handle_welcome_callback(cb, container)
    cfg = await get_welcome_config(container, chat_id)
    assert cfg["timer"] == 15


@pytest.mark.asyncio
async def test_group_settings_tool_with_welcome_params(container):
    from app.tools.admin_tools import GroupSettingsTool

    chat_id = -100778899
    await container.groups.ensure_group(chat_id, title="گروه هوش مصنوعی", chat_type="supergroup")

    tool = GroupSettingsTool(container)
    admin_id = container.settings.admin_telegram_id or 123456789
    res = await tool.execute(
        arguments={
            "welcome_enabled": True,
            "welcome_timer": 40,
            "welcome_text": "درود {mention} خوش آمدید",
            "farewell_enabled": True,
            "farewell_timer": 20,
        },
        user_telegram_id=admin_id,
        chat_id=chat_id,
    )
    assert res.success is True
    assert "خوش‌آمدگویی timer: 40" in res.content

    w_cfg = await get_welcome_config(container, chat_id)
    assert w_cfg["timer"] == 40
    assert w_cfg["text"] == "درود {mention} خوش آمدید"

    f_cfg = await get_farewell_config(container, chat_id)
    assert f_cfg["enabled"] is True
    assert f_cfg["timer"] == 20


@pytest.mark.asyncio
async def test_channel_management_tool(container):
    mock_bot = AsyncMock()
    channel_tool = ChannelManagementTool(lambda: mock_bot, container)

    admin_id = container.settings.admin_telegram_id or 123456789

    # 1. Post message
    mock_sent = MagicMock()
    mock_sent.message_id = 1234
    mock_bot.send_message = AsyncMock(return_value=mock_sent)

    res_post = await channel_tool.execute(
        arguments={
            "action": "post_message",
            "channel": "@my_tech_channel",
            "text": "<b>اخبار فوری فناوری</b>\nنسخه جدید پایتون منتشر شد.",
        },
        user_telegram_id=admin_id,
    )
    assert res_post.success is True
    assert "1234" in res_post.content
    mock_bot.send_message.assert_called_once_with(
        chat_id="@my_tech_channel",
        text="<b>اخبار فوری فناوری</b>\nنسخه جدید پایتون منتشر شد.",
        parse_mode="HTML",
    )

    # 2. Get channel info
    mock_chat = MagicMock()
    mock_chat.id = -100123456789
    mock_chat.title = "کانال رسمی کسمگز"
    mock_chat.username = "cosmagz_channel"
    mock_chat.type = "channel"
    mock_chat.description = "اخبار و آموزش‌ها"
    mock_bot.get_chat = AsyncMock(return_value=mock_chat)
    mock_bot.get_chat_member_count = AsyncMock(return_value=4500)

    mock_me = MagicMock()
    mock_me.status = "administrator"
    mock_me.can_post_messages = True
    mock_me.can_edit_messages = True
    mock_me.can_delete_messages = True
    mock_me.can_pin_messages = True
    mock_bot.get_chat_member = AsyncMock(return_value=mock_me)

    res_info = await channel_tool.execute(
        arguments={"action": "get_channel_info", "channel": "@cosmagz_channel"},
        user_telegram_id=admin_id,
    )
    assert res_info.success is True
    assert "کانال رسمی کسمگز" in res_info.content
    assert "4,500" in res_info.content
    assert "ارسال پست (✅)" in res_info.content

    # 3. Pin message
    mock_bot.pin_chat_message = AsyncMock(return_value=True)
    res_pin = await channel_tool.execute(
        arguments={"action": "pin_message", "channel": "@cosmagz_channel", "message_id": 1234},
        user_telegram_id=admin_id,
    )
    assert res_pin.success is True
    assert "سنجاق شد" in res_pin.content
    mock_bot.pin_chat_message.assert_called_once_with(chat_id="@cosmagz_channel", message_id=1234)
