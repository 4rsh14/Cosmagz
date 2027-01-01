import asyncio
from unittest.mock import AsyncMock, MagicMock
import pytest
from aiogram.types import CallbackQuery, Message, User, Chat

from app.bot.delivery import (
    ThinkingDelivery,
    register_generation_task,
    unregister_generation_task,
    get_generation_registration,
)
from app.bot.handlers.public import on_cancel_generation_button
from app.ai.key_pool import KeyPool, KeyState
from app.exceptions import ProviderError, ProviderTimeoutError


@pytest.mark.asyncio
async def test_thinking_delivery_cancel_markup_and_status():
    user = User(id=12345, is_bot=False, first_name="Test")
    chat = Chat(id=-100123, type="supergroup")
    msg = MagicMock(spec=Message)
    msg.from_user = user
    msg.chat = chat
    msg.message_id = 999
    msg.reply = AsyncMock()

    placeholder_msg = MagicMock(spec=Message)
    placeholder_msg.edit_text = AsyncMock()
    msg.reply.return_value = placeholder_msg

    delivery = ThinkingDelivery(msg)
    markup = delivery._build_cancel_markup()
    assert markup is not None
    assert markup.inline_keyboard[0][0].text == "❌ لغو درخواست"
    assert markup.inline_keyboard[0][0].callback_data == "cancel_gen:-100123:999"

    # Start delivery
    await delivery.start()
    assert msg.reply.called
    assert get_generation_registration(-100123, 999) is not None

    # Update status
    await delivery.update_status("🔍 در حال جستجوی اینترنت...")
    placeholder_msg.edit_text.assert_called_with(
        "🔍 در حال جستجوی اینترنت...",
        reply_markup=markup,
        parse_mode=None,
    )

    # Stop / cleanup
    delivery._stop_typing()
    assert get_generation_registration(-100123, 999) is None


@pytest.mark.asyncio
async def test_thinking_delivery_fallback_when_message_deleted():
    from aiogram.exceptions import TelegramBadRequest

    user = User(id=12345, is_bot=False, first_name="Test")
    chat = Chat(id=-100123, type="supergroup")
    msg = MagicMock(spec=Message)
    msg.from_user = user
    msg.chat = chat
    msg.message_id = 999
    msg.reply = AsyncMock(
        side_effect=TelegramBadRequest(
            method="sendMessage", message="Bad Request: message to be replied not found"
        )
    )

    placeholder_msg = MagicMock(spec=Message)
    placeholder_msg.edit_text = AsyncMock()
    msg.answer = AsyncMock(return_value=placeholder_msg)

    delivery = ThinkingDelivery(msg)
    await delivery.start()

    # Verify fallback to answer was called
    assert msg.reply.called
    assert msg.answer.called
    assert delivery._placeholder == placeholder_msg

    delivery._stop_typing()


@pytest.mark.asyncio
async def test_thinking_delivery_graceful_when_answer_also_fails():
    from aiogram.exceptions import TelegramBadRequest

    user = User(id=12345, is_bot=False, first_name="Test")
    chat = Chat(id=-100123, type="supergroup")
    msg = MagicMock(spec=Message)
    msg.from_user = user
    msg.chat = chat
    msg.message_id = 999
    msg.reply = AsyncMock(
        side_effect=TelegramBadRequest(
            method="sendMessage", message="Bad Request: message to be replied not found"
        )
    )
    msg.answer = AsyncMock(
        side_effect=TelegramBadRequest(
            method="sendMessage", message="Bad Request: chat not found"
        )
    )

    delivery = ThinkingDelivery(msg)
    # Must not raise an unhandled exception
    await delivery.start()
    assert delivery._placeholder is None

    delivery._stop_typing()


@pytest.mark.asyncio
async def test_cancel_generation_callback_handler():
    container = MagicMock()
    container.admin.is_super_admin.return_value = False

    # Simulate an active running task
    async def _long_task():
        await asyncio.sleep(100)

    task = asyncio.create_task(_long_task())
    register_generation_task(-100888, 777, 12345, task)

    # 1. Unauthorized user tries to cancel
    cb_unauth = MagicMock(spec=CallbackQuery)
    cb_unauth.data = "cancel_gen:-100888:777"
    cb_unauth.from_user = User(id=99999, is_bot=False, first_name="Troll")
    cb_unauth.answer = AsyncMock()
    await on_cancel_generation_button(cb_unauth, container)
    assert not task.cancelled()
    cb_unauth.answer.assert_called_with(
        "تنها نویسنده پیام یا مدیر می‌تواند این درخواست را لغو کند.", show_alert=True
    )

    # 2. Author cancels
    cb_author = MagicMock(spec=CallbackQuery)
    cb_author.data = "cancel_gen:-100888:777"
    cb_author.from_user = User(id=12345, is_bot=False, first_name="Author")
    cb_author.answer = AsyncMock()
    cb_author.message = MagicMock(spec=Message)
    cb_author.message.edit_text = AsyncMock()

    await on_cancel_generation_button(cb_author, container)
    await asyncio.sleep(0)
    assert task.cancelled()
    cb_author.answer.assert_called_with("درخواست لغو شد.")
    cb_author.message.edit_text.assert_called_with("❌ درخواست لغو شد.", reply_markup=None)


@pytest.mark.asyncio
async def test_thinking_delivery_ignores_calls_after_cancellation():
    msg = MagicMock(spec=Message)
    msg.reply = AsyncMock()
    msg.answer = AsyncMock()
    delivery = ThinkingDelivery(msg)
    delivery.mark_cancelled()

    assert await delivery.send("تست نباید فرستاده شود") is None
    assert msg.reply.call_count == 0
    assert msg.answer.call_count == 0


@pytest.mark.asyncio
async def test_cmd_plans_returns_donation_info():
    from app.bot.handlers.public import cmd_plans
    msg = MagicMock(spec=Message)
    msg.from_user = User(id=123456789, is_bot=False, first_name="Arshia")
    msg.answer = AsyncMock()

    await cmd_plans(msg)
    assert msg.answer.called
    text = msg.answer.call_args[0][0]
    assert "daramet.com/qvkem" in text
    assert "Pro" in text
    assert "Plus" in text
    assert "Ultra" in text
    assert "123456789" in text


@pytest.mark.asyncio
async def test_thinking_delivery_sets_dynamic_emoji_reaction():
    from aiogram.types import ReactionTypeEmoji

    msg = MagicMock(spec=Message)
    msg.react = AsyncMock()
    msg.text = "یک شوخی خیلی خنده دار ههههه"
    delivery = ThinkingDelivery(msg)

    # 1. With explicit dynamic emoji passed from model
    await delivery.finalize(True, "🔥")
    assert msg.react.called
    args = msg.react.call_args[0][0]
    assert len(args) == 1
    assert isinstance(args[0], ReactionTypeEmoji)
    assert args[0].emoji == "🔥"

    # 2. Without explicit emoji, fallback chooses contextual emoji based on text
    msg.react.reset_mock()
    delivery2 = ThinkingDelivery(msg)
    await delivery2.finalize(True, None)
    assert msg.react.called
    args2 = msg.react.call_args[0][0]
    assert len(args2) == 1
    assert args2[0].emoji == "😂"

    # 3. On unresponded / failure, removes reaction
    msg.react.reset_mock()
    delivery3 = ThinkingDelivery(msg)
    await delivery3.finalize(False)
    assert msg.react.called
    args3 = msg.react.call_args[0][0]
    assert args3 == []


@pytest.mark.asyncio
async def test_key_pool_auto_recovery():
    pool = KeyPool("test_provider", ["test-key-1"], default_cooldown_seconds=0.1)
    await pool.mark_invalid("test-key-1")
    assert pool._keys[0].is_disabled is True

    # Immediate call should fail
    with pytest.raises(ProviderError) as exc_info:
        await pool.get_next_key()
    assert "disabled / invalid" in str(exc_info.value)

    # After cooldown, should auto-recover
    await asyncio.sleep(0.15)
    key = await pool.get_next_key()
    assert key == "test-key-1"
    assert pool._keys[0].is_disabled is False
