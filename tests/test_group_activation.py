"""Tests for group & channel activation approval workflow."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.database.models import Group
from app.services.group_activation import (
    get_or_create_chat_link,
    handle_group_activation_callback,
    reset_notified_chats,
    send_group_activation_request,
)


@pytest.mark.asyncio
async def test_ensure_group_with_require_approval(db):
    from app.groups.service import GroupService
    from app.utils.cache import make_cache_registry

    caches = make_cache_registry()
    service = GroupService(db, caches, require_admin_approval=True)

    group, created = await service.ensure_group(-100999888, title="گروه تست تایید", chat_type="supergroup")
    assert created is True
    assert group.bot_enabled is False

    # Existing group keeps its state
    group2, created2 = await service.ensure_group(-100999888, title="گروه تست تایید")
    assert created2 is False
    assert group2.bot_enabled is False

    # Enable and check
    await service.set_enabled(-100999888, True)
    group3 = await service.get_by_chat_id(-100999888)
    assert group3 is not None
    assert group3.bot_enabled is True


@pytest.mark.asyncio
async def test_get_or_create_chat_link():
    mock_bot = MagicMock()

    # 1. With username
    link1 = await get_or_create_chat_link(mock_bot, -100123, username="my_test_chat")
    assert link1 == "https://t.me/my_test_chat"

    # 2. Without username -> create invite link
    mock_invite = MagicMock(invite_link="https://t.me/+joinlink123")
    mock_bot.create_chat_invite_link = AsyncMock(return_value=mock_invite)
    link2 = await get_or_create_chat_link(mock_bot, -100123, username=None)
    assert link2 == "https://t.me/+joinlink123"

    # 3. Fallback to export
    mock_bot.create_chat_invite_link = AsyncMock(side_effect=Exception("No rights"))
    mock_bot.export_chat_invite_link = AsyncMock(return_value="https://t.me/+exportedlink")
    link3 = await get_or_create_chat_link(mock_bot, -100123, username=None)
    assert link3 == "https://t.me/+exportedlink"


@pytest.mark.asyncio
async def test_send_group_activation_request():
    reset_notified_chats()
    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()
    mock_bot.export_chat_invite_link = AsyncMock(return_value="https://t.me/+testlink")

    inviter = MagicMock(id=111, first_name="عرشیا", last_name=None, username="qvkem")

    sent = await send_group_activation_request(
        mock_bot,
        admin_telegram_id=999999,
        chat_id=-100555666,
        chat_title="گروه پایتون",
        chat_type="supergroup",
        chat_username="python_gp",
        inviter=inviter,
    )
    assert sent is True
    mock_bot.send_message.assert_called_once()
    call_args = mock_bot.send_message.call_args[1]
    assert call_args["chat_id"] == 999999
    assert "-100555666" in call_args["text"]
    assert "گروه پایتون" in call_args["text"]
    assert "عرشیا" in call_args["text"]
    assert "python_gp" in call_args["text"]
    assert call_args["reply_markup"] is not None

    # Deduplication test: sending again immediately returns False
    sent_again = await send_group_activation_request(
        mock_bot,
        admin_telegram_id=999999,
        chat_id=-100555666,
        chat_title="گروه پایتون",
        chat_type="supergroup",
    )
    assert sent_again is False


@pytest.mark.asyncio
async def test_handle_group_activation_callbacks(container):
    await container.groups.ensure_group(-100777, title="گروه آزمایشی", default_bot_enabled=False)

    mock_msg = MagicMock()
    mock_msg.html_text = "متن قبلی کارت تایید"
    mock_msg.edit_text = AsyncMock()

    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()
    mock_bot.leave_chat = AsyncMock()

    mock_callback = MagicMock()
    mock_callback.bot = mock_bot
    mock_callback.message = mock_msg
    mock_callback.answer = AsyncMock()

    # 1. Action: approve
    await handle_group_activation_callback(mock_callback, container, action="approve", chat_id=-100777)
    g_after = await container.groups.get_by_chat_id(-100777)
    assert g_after.bot_enabled is True
    mock_callback.answer.assert_called()
    mock_msg.edit_text.assert_called_once()
    mock_bot.send_message.assert_called_once()

    # 2. Action: reject
    await handle_group_activation_callback(mock_callback, container, action="reject", chat_id=-100777)
    g_rejected = await container.groups.get_by_chat_id(-100777)
    assert g_rejected.bot_enabled is False

    # 3. Action: leave
    await handle_group_activation_callback(mock_callback, container, action="leave", chat_id=-100777)
    g_left = await container.groups.get_by_chat_id(-100777)
    assert g_left.bot_enabled is False
    mock_bot.leave_chat.assert_called_once_with(-100777)


@pytest.mark.asyncio
async def test_group_approval_runtime_toggle_and_enable_all(container):
    # When approval is disabled (False)
    container.groups.set_require_approval(False)
    assert container.groups.require_approval is False

    g1, created1 = await container.groups.ensure_group(-100111222, title="گروه بدون تایید")
    assert created1 is True
    assert g1.bot_enabled is True

    # When approval is enabled (True)
    container.groups.set_require_approval(True)
    assert container.groups.require_approval is True

    g2, created2 = await container.groups.ensure_group(-100333444, title="گروه با تایید اجباری")
    assert created2 is True
    assert g2.bot_enabled is False

    # Test enable_all
    enabled_count = await container.groups.enable_all()
    assert enabled_count >= 1

    g2_reloaded = await container.groups.get_by_chat_id(-100333444)
    assert g2_reloaded is not None
    assert g2_reloaded.bot_enabled is True


@pytest.mark.asyncio
async def test_cmd_group_approval_handler(container, tmp_path):
    from aiogram.filters import CommandObject
    from app.bot.handlers.admin import cmd_group_approval, cmd_groupenable

    admin_id = container.settings.admin_telegram_id or 999999
    container.settings.admin_telegram_id = admin_id

    # Use a dummy config file so real config is not touched
    dummy_cfg = tmp_path / "bot.yaml"
    dummy_cfg.write_text("groups:\n  require_admin_approval: false\n", encoding="utf-8")
    original_cfg_file = container.settings.bot_config_file
    container.settings.bot_config_file = dummy_cfg

    try:
        mock_msg = MagicMock()
        mock_msg.from_user = MagicMock(id=admin_id)
        mock_msg.answer = AsyncMock()
        mock_msg.chat = MagicMock(type="private", id=admin_id)

        # 1. Query current status
        cmd_obj_status = CommandObject(prefix="/", command="groupapproval", args="")
        await cmd_group_approval(mock_msg, cmd_obj_status, container)
        assert mock_msg.answer.called
        assert "وضعیت سیستم تایید گروه‌های جدید" in mock_msg.answer.call_args[0][0]

        # 2. Turn off
        cmd_obj_off = CommandObject(prefix="/", command="groupapproval", args="off")
        await cmd_group_approval(mock_msg, cmd_obj_off, container)
        assert container.groups.require_approval is False
        assert "خاموش شد" in mock_msg.answer.call_args[0][0]

        # 3. Turn on
        cmd_obj_on = CommandObject(prefix="/", command="groupapproval", args="on")
        await cmd_group_approval(mock_msg, cmd_obj_on, container)
        assert container.groups.require_approval is True
        assert "فعال شد" in mock_msg.answer.call_args[0][0]

        # 4. cmd_groupenable all
        cmd_enable_all = CommandObject(prefix="/", command="groupenable", args="all")
        await cmd_groupenable(mock_msg, cmd_enable_all, container)
        assert "تمام گروه‌های غیرفعال" in mock_msg.answer.call_args[0][0]
    finally:
        container.settings.bot_config_file = original_cfg_file

