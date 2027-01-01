"""Unit tests for native Telegram Bot API tools:
1. get_chat_info (ChatInfoTool)
2. manage_chat (ManageChatTool)
3. inspect_chat_members (InspectChatMembersTool)
4. set_message_reaction (MessageReactionTool)
5. send_poll (SendPollTool)
6. manage_forum_topic (ForumTopicTool)
7. get_user_profile_photos (UserProfilePhotosTool)
8. send_photo (SendPhotoTool)
9. copy_or_forward_message (CopyOrForwardMessageTool)
10. moderate_chat_member unpin & unpin_all
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
import pytest

from app.tools.admin_tools import ModerationTool
from app.tools.telegram_tools import (
    ChatInfoTool,
    CopyOrForwardMessageTool,
    ForumTopicTool,
    InspectChatMembersTool,
    ManageChatTool,
    MessageReactionTool,
    SendPhotoTool,
    SendPollTool,
    UserProfilePhotosTool,
)


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.get_chat = AsyncMock()
    bot.get_chat_member_count = AsyncMock(return_value=42)
    bot.set_chat_title = AsyncMock()
    bot.set_chat_description = AsyncMock()
    bot.create_chat_invite_link = AsyncMock()
    bot.leave_chat = AsyncMock()
    bot.get_chat_member = AsyncMock()
    bot.get_chat_administrators = AsyncMock()
    bot.set_message_reaction = AsyncMock()
    bot.send_poll = AsyncMock()
    bot.create_forum_topic = AsyncMock()
    bot.close_forum_topic = AsyncMock()
    bot.reopen_forum_topic = AsyncMock()
    bot.edit_forum_topic = AsyncMock()
    bot.get_user_profile_photos = AsyncMock()
    bot.send_photo = AsyncMock()
    bot.copy_message = AsyncMock()
    bot.forward_message = AsyncMock()
    bot.pin_chat_message = AsyncMock()
    bot.unpin_chat_message = AsyncMock()
    bot.unpin_all_chat_messages = AsyncMock()
    return bot


@pytest.fixture
def mock_container():
    container = MagicMock()
    container.admin = MagicMock()
    container.admin.is_super_admin.side_effect = lambda uid: uid == 999999
    return container


# ---------------------------------------------------------------------------
# 1. get_chat_info
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_chat_info_success(mock_bot, mock_container):
    mock_chat = MagicMock()
    mock_chat.id = -100123
    mock_chat.title = "گروه تست"
    mock_chat.full_name = "گروه تست"
    mock_chat.type = "supergroup"
    mock_chat.username = "test_group"
    mock_chat.description = "توضیحات تست"
    mock_chat.invite_link = "https://t.me/+abc"
    mock_bot.get_chat.return_value = mock_chat

    tool = ChatInfoTool(lambda: mock_bot, mock_container)
    res = await tool.execute(arguments={}, user_telegram_id=123, chat_id=-100123)

    assert res.success is True
    assert "گروه تست" in res.content
    assert "-100123" in res.content
    assert "42" in res.content
    assert "@test_group" in res.content


@pytest.mark.asyncio
async def test_get_chat_info_boundary_check(mock_bot, mock_container):
    tool = ChatInfoTool(lambda: mock_bot, mock_container)
    # Regular user querying another chat ID
    res = await tool.execute(arguments={"chat_id": -100999}, user_telegram_id=123, chat_id=-100123)
    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content


# ---------------------------------------------------------------------------
# 2. manage_chat
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_manage_chat_unauthorized(mock_bot, mock_container):
    mock_member = MagicMock()
    mock_member.status = "member"
    mock_bot.get_chat_member.return_value = mock_member

    tool = ManageChatTool(lambda: mock_bot, mock_container)
    res = await tool.execute(arguments={"action": "set_title", "title": "عنوان جدید"}, user_telegram_id=123, chat_id=-100123)
    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content


@pytest.mark.asyncio
async def test_manage_chat_admin_actions(mock_bot, mock_container):
    # Super admin caller
    tool = ManageChatTool(lambda: mock_bot, mock_container)

    # set_title
    res_title = await tool.execute(arguments={"action": "set_title", "title": "عنوان نو"}, user_telegram_id=999999, chat_id=-100123)
    assert res_title.success is True
    mock_bot.set_chat_title.assert_called_once_with(chat_id=-100123, title="عنوان نو")

    # set_description
    res_desc = await tool.execute(arguments={"action": "set_description", "description": "بیو نو"}, user_telegram_id=999999, chat_id=-100123)
    assert res_desc.success is True
    mock_bot.set_chat_description.assert_called_once_with(chat_id=-100123, description="بیو نو")

    # create_invite_link
    mock_link = MagicMock()
    mock_link.invite_link = "https://t.me/+join123"
    mock_bot.create_chat_invite_link.return_value = mock_link

    res_link = await tool.execute(arguments={"action": "create_invite_link", "invite_name": "لینک جدید", "expire_hours": 12, "member_limit": 10}, user_telegram_id=999999, chat_id=-100123)
    assert res_link.success is True
    assert "https://t.me/+join123" in res_link.content

    # leave
    res_leave = await tool.execute(arguments={"action": "leave"}, user_telegram_id=999999, chat_id=-100123)
    assert res_leave.success is True
    mock_bot.leave_chat.assert_called_once_with(chat_id=-100123)


# ---------------------------------------------------------------------------
# 3. inspect_chat_members
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_inspect_chat_members(mock_bot, mock_container):
    mock_user = MagicMock(id=555, first_name="Ali", last_name="Reza", username="alireza", full_name="Ali Reza")
    mock_member = MagicMock(user=mock_user, status="administrator", custom_title="معاون")
    mock_bot.get_chat_member.return_value = mock_member

    tool = InspectChatMembersTool(lambda: mock_bot, mock_container)
    res = await tool.execute(arguments={"action": "get_member", "target_user_id": 555}, user_telegram_id=123, chat_id=-100123)
    assert res.success is True
    assert "Ali Reza" in res.content
    assert "@alireza" in res.content
    assert "مدیر" in res.content
    assert "معاون" in res.content

    # get_admins
    mock_admin_user = MagicMock(id=999, first_name="Boss", last_name=None, username="boss", full_name="Boss")
    mock_admin = MagicMock(user=mock_admin_user, status="creator", custom_title="مالک اصلی")
    mock_bot.get_chat_administrators.return_value = [mock_admin]

    res_admins = await tool.execute(arguments={"action": "get_admins"}, user_telegram_id=123, chat_id=-100123)
    assert res_admins.success is True
    assert "Boss" in res_admins.content
    assert "مالک اصلی" in res_admins.content


# ---------------------------------------------------------------------------
# 4. set_message_reaction
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_set_message_reaction(mock_bot):
    tool = MessageReactionTool(lambda: mock_bot)

    # Set emoji reaction
    res = await tool.execute(arguments={"emoji": "🔥", "message_id": 100}, user_telegram_id=123, chat_id=-100123)
    assert res.success is True
    assert "🔥" in res.content
    mock_bot.set_message_reaction.assert_called_once()
    args, kwargs = mock_bot.set_message_reaction.call_args
    assert kwargs["chat_id"] == -100123
    assert kwargs["message_id"] == 100
    assert kwargs["reaction"][0].emoji == "🔥"

    # Remove reaction
    res_clear = await tool.execute(arguments={"emoji": "", "message_id": 100}, user_telegram_id=123, chat_id=-100123)
    assert res_clear.success is True
    assert "برداشته شد" in res_clear.content


# ---------------------------------------------------------------------------
# 5. send_poll
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_poll(mock_bot):
    tool = SendPollTool(lambda: mock_bot)
    mock_msg = MagicMock(message_id=777)
    mock_bot.send_poll.return_value = mock_msg

    res = await tool.execute(
        arguments={
            "question": "کدام زبان برنامه‌نویسی بهتر است؟",
            "options": ["پایتون", "راست", "تایپ‌اسکریپت"],
            "poll_type": "regular",
            "is_anonymous": True,
        },
        user_telegram_id=123,
        chat_id=-100123,
    )
    assert res.success is True
    assert "777" in res.content
    mock_bot.send_poll.assert_called_once()
    kwargs = mock_bot.send_poll.call_args[1]
    assert kwargs["question"] == "کدام زبان برنامه‌نویسی بهتر است؟"
    assert len(kwargs["options"]) == 3
    assert kwargs["type"] == "regular"


# ---------------------------------------------------------------------------
# 6. manage_forum_topic
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_manage_forum_topic(mock_bot, mock_container):
    tool = ForumTopicTool(lambda: mock_bot, mock_container)
    mock_topic = MagicMock(message_thread_id=456, name="بحث هوش مصنوعی")
    mock_bot.create_forum_topic.return_value = mock_topic

    # create (by super admin)
    res_create = await tool.execute(
        arguments={"action": "create", "name": "بحث هوش مصنوعی"},
        user_telegram_id=999999,
        chat_id=-100123,
    )
    assert res_create.success is True
    assert "بحث هوش مصنوعی" in res_create.content
    assert "456" in res_create.content
    mock_bot.create_forum_topic.assert_called_once_with(chat_id=-100123, name="بحث هوش مصنوعی", icon_color=None)

    # close
    res_close = await tool.execute(
        arguments={"action": "close", "message_thread_id": 456},
        user_telegram_id=999999,
        chat_id=-100123,
    )
    assert res_close.success is True
    mock_bot.close_forum_topic.assert_called_once_with(chat_id=-100123, message_thread_id=456)


# ---------------------------------------------------------------------------
# 7. get_user_profile_photos & send_photo
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_user_profile_photos(mock_bot):
    tool = UserProfilePhotosTool(lambda: mock_bot)
    mock_photo = MagicMock(width=640, height=640, file_id="file_abc123")
    mock_result = MagicMock(total_count=1, photos=[[mock_photo]])
    mock_bot.get_user_profile_photos.return_value = mock_result

    res = await tool.execute(arguments={"target_user_id": 12345}, user_telegram_id=123, chat_id=-100123)
    assert res.success is True
    assert "file_abc123" in res.content
    assert "640x640" in res.content


@pytest.mark.asyncio
async def test_send_photo(mock_bot):
    tool = SendPhotoTool(lambda: mock_bot)
    mock_msg = MagicMock(message_id=888)
    mock_bot.send_photo.return_value = mock_msg

    res = await tool.execute(
        arguments={"photo": "https://example.com/pic.png", "caption": "تصویر تستی"},
        user_telegram_id=123,
        chat_id=-100123,
    )
    assert res.success is True
    assert "888" in res.content
    mock_bot.send_photo.assert_called_once_with(
        chat_id=-100123,
        photo="https://example.com/pic.png",
        caption="تصویر تستی",
    )


# ---------------------------------------------------------------------------
# 8. copy_or_forward_message
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_copy_or_forward_message(mock_bot, mock_container):
    tool = CopyOrForwardMessageTool(lambda: mock_bot, mock_container)
    mock_msg = MagicMock(message_id=999)
    mock_bot.copy_message.return_value = mock_msg
    mock_bot.forward_message.return_value = mock_msg

    res_copy = await tool.execute(
        arguments={"action": "copy", "message_id": 123},
        user_telegram_id=123,
        chat_id=-100123,
    )
    assert res_copy.success is True
    assert "999" in res_copy.content
    mock_bot.copy_message.assert_called_once_with(chat_id=-100123, from_chat_id=-100123, message_id=123)

    res_fwd = await tool.execute(
        arguments={"action": "forward", "message_id": 123},
        user_telegram_id=123,
        chat_id=-100123,
    )
    assert res_fwd.success is True
    mock_bot.forward_message.assert_called_once_with(chat_id=-100123, from_chat_id=-100123, message_id=123)


# ---------------------------------------------------------------------------
# 9. moderate_chat_member unpin & unpin_all
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_moderation_unpin_actions(mock_bot, mock_container):
    tool = ModerationTool(lambda: mock_bot, mock_container)

    # unpin single message
    res_unpin = await tool.execute(
        arguments={"action": "unpin", "message_id": 55},
        user_telegram_id=999999,
        chat_id=-100123,
    )
    assert res_unpin.success is True
    mock_bot.unpin_chat_message.assert_called_once_with(chat_id=-100123, message_id=55)

    # unpin all messages
    res_unpin_all = await tool.execute(
        arguments={"action": "unpin_all"},
        user_telegram_id=999999,
        chat_id=-100123,
    )
    assert res_unpin_all.success is True
    mock_bot.unpin_all_chat_messages.assert_called_once_with(chat_id=-100123)


# ---------------------------------------------------------------------------
# 10. read_chat_history
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_read_chat_history(mock_container):
    from unittest.mock import patch
    from app.tools.telegram_tools import ReadChatHistoryTool

    mock_msg1 = MagicMock(display_name="سارا", username="sara", text="سلام به همگی", created_at=None)
    mock_msg2 = MagicMock(display_name="علی", username="ali", text="سلام، پایتون ۳.۱۴ عالیه", created_at=None)

    mock_session = MagicMock()
    mock_sessionmaker = MagicMock(return_value=mock_session)

    with patch("app.tools.telegram_tools.Repositories") as mock_repos_cls:
        mock_repos = MagicMock()
        mock_repos.messages.get_recent = AsyncMock(return_value=[mock_msg1, mock_msg2])
        mock_repos_cls.return_value = mock_repos

        tool = ReadChatHistoryTool(mock_sessionmaker, mock_container)
        res = await tool.execute(arguments={"limit": 50}, user_telegram_id=123, chat_id=-100123)

        assert res.success is True
        assert "سارا" in res.content
        assert "پایتون" in res.content

        # Query filter
        res_filter = await tool.execute(arguments={"limit": 50, "query": "پایتون"}, user_telegram_id=123, chat_id=-100123)
        assert res_filter.success is True
        assert "علی" in res_filter.content
        assert "همگی" not in res_filter.content
