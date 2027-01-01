"""Comprehensive unit tests for aiogram 3.31 / Telegram Bot API 10.3 capabilities:
1. TelegramStarsTool: get_balance, get_transactions, refund_payment
2. TelegramGiftsTool: get_available_gifts, get_user_gifts, send_gift
3. SendChecklistTool: creating InputChecklist with task items
4. MessageReactionTool: ReactionTypePaid, ReactionTypeCustomEmoji, standard ReactionTypeEmoji
5. ChatBoostsTool: get_user_chat_boosts
6. Admin command handlers: /stars and /gifts in app.bot.handlers.admin
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import CommandObject
from aiogram.types import (
    Chat,
    ChatBoost,
    ChatBoostSourcePremium,
    Gift,
    Gifts,
    InputChecklist,
    InputChecklistTask,
    Message,
    OwnedGiftRegular,
    OwnedGifts,
    ReactionTypeCustomEmoji,
    ReactionTypeEmoji,
    ReactionTypePaid,
    StarAmount,
    StarTransaction,
    StarTransactions,
    Sticker,
    User,
    UserChatBoosts,
)

from app.bot.handlers.admin import cmd_gifts, cmd_stars
from app.tools.stars_tools import TelegramGiftsTool, TelegramStarsTool
from app.tools.telegram_tools import (
    ChatBoostsTool,
    MessageReactionTool,
    SendChecklistTool,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.get_my_star_balance = AsyncMock()
    bot.get_star_transactions = AsyncMock()
    bot.refund_star_payment = AsyncMock()
    bot.get_available_gifts = AsyncMock()
    bot.get_user_gifts = AsyncMock()
    bot.send_gift = AsyncMock()
    bot.send_checklist = AsyncMock()
    bot.set_message_reaction = AsyncMock()
    bot.get_user_chat_boosts = AsyncMock()
    bot.get_chat_member = AsyncMock()
    return bot


@pytest.fixture
def mock_container():
    container = MagicMock()
    container.admin = MagicMock()
    container.admin.is_super_admin.side_effect = lambda uid: uid == 999999
    container.settings = MagicMock()
    container.settings.admin_telegram_id = 999999
    container.runtime_bot_getter = MagicMock()
    return container


# ---------------------------------------------------------------------------
# 1. TelegramStarsTool Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_telegram_stars_get_balance(mock_bot):
    mock_bot.get_my_star_balance.return_value = StarAmount(amount=1250, nanostar_amount=500000)

    tool = TelegramStarsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_balance"})

    assert res.success is True
    assert "1,250" in res.content
    assert res.metadata["amount"] == 1250
    assert res.metadata["nanostar_amount"] == 500000
    mock_bot.get_my_star_balance.assert_awaited_once()


@pytest.mark.asyncio
async def test_telegram_stars_get_transactions_with_data(mock_bot):
    now = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
    mock_tx1 = MagicMock(spec=StarTransaction)
    mock_tx1.id = "tx_star_001"
    mock_tx1.amount = 100
    mock_tx1.nanostar_amount = 0
    mock_tx1.date = now
    mock_partner1 = MagicMock()
    mock_partner1.type = "user"
    mock_partner1.user = MagicMock(full_name="Arshia", username="arsh", id=123)
    mock_partner1.invoice_payload = None
    mock_tx1.source = mock_partner1
    mock_tx1.receiver = None

    mock_tx2 = MagicMock(spec=StarTransaction)
    mock_tx2.id = "tx_star_002"
    mock_tx2.amount = -50
    mock_tx2.nanostar_amount = 0
    mock_tx2.date = now
    mock_partner2 = MagicMock()
    mock_partner2.type = "user"
    mock_partner2.user = MagicMock(full_name="Bob", username="bob", id=456)
    mock_partner2.invoice_payload = None
    mock_tx2.source = None
    mock_tx2.receiver = mock_partner2
    mock_bot.get_star_transactions.return_value = StarTransactions(transactions=[mock_tx1, mock_tx2])

    tool = TelegramStarsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_transactions", "limit": 5})

    assert res.success is True
    assert "tx_star_001" in res.content
    assert "tx_star_002" in res.content
    assert len(res.metadata["transactions"]) == 2
    mock_bot.get_star_transactions.assert_awaited_once_with(offset=None, limit=5)


@pytest.mark.asyncio
async def test_telegram_stars_get_transactions_empty(mock_bot):
    mock_bot.get_star_transactions.return_value = StarTransactions(transactions=[])

    tool = TelegramStarsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_transactions"})

    assert res.success is True
    assert "هیچ تراکنش" in res.content
    assert res.metadata["transactions"] == []


@pytest.mark.asyncio
async def test_telegram_stars_refund_payment_success(mock_bot):
    mock_bot.refund_star_payment.return_value = True

    tool = TelegramStarsTool(lambda: mock_bot)
    res = await tool.execute(
        arguments={
            "action": "refund_payment",
            "user_id": 98765,
            "charge_id": "ch_telegram_charge_abc",
        }
    )

    assert res.success is True
    assert "با موفقیت استرداد شد" in res.content
    assert res.metadata["refunded"] is True
    mock_bot.refund_star_payment.assert_awaited_once_with(
        user_id=98765,
        telegram_payment_charge_id="ch_telegram_charge_abc",
    )


@pytest.mark.asyncio
async def test_telegram_stars_refund_payment_missing_params(mock_bot):
    tool = TelegramStarsTool(lambda: mock_bot)

    # Missing charge_id
    res1 = await tool.execute(arguments={"action": "refund_payment", "user_id": 98765})
    assert res1.success is False
    assert "الزامی است" in res1.content

    # Missing user_id
    res2 = await tool.execute(arguments={"action": "refund_payment", "charge_id": "ch_xyz"})
    assert res2.success is False
    assert "الزامی است" in res2.content


@pytest.mark.asyncio
async def test_telegram_stars_invalid_action(mock_bot):
    tool = TelegramStarsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "invalid_subcommand"})
    assert res.success is False
    assert "عملیات نامعتبر" in res.content


@pytest.mark.asyncio
async def test_telegram_stars_api_error_handling(mock_bot):
    mock_bot.get_my_star_balance.side_effect = TelegramBadRequest(
        method="getMyStarBalance", message="ACCESS_DENIED"
    )
    tool = TelegramStarsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_balance"})
    assert res.success is False
    assert "ACCESS_DENIED" in res.content or "خطا" in res.content


# ---------------------------------------------------------------------------
# 2. TelegramGiftsTool Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_telegram_gifts_get_available_gifts(mock_bot):
    mock_sticker = MagicMock(spec=Sticker)
    mock_sticker.emoji = "🎁"
    mock_sticker.set_name = "HolidaySet"

    mock_gift1 = MagicMock(spec=Gift)
    mock_gift1.id = "gift_snowflake_99"
    mock_gift1.sticker = mock_sticker
    mock_gift1.star_count = 50
    mock_gift1.total_count = 1000
    mock_gift1.remaining_count = 450
    mock_gift1.upgrade_star_count = 25

    mock_bot.get_available_gifts.return_value = Gifts(gifts=[mock_gift1])

    tool = TelegramGiftsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_available_gifts"})

    assert res.success is True
    assert "gift_snowflake_99" in res.content
    assert "50" in res.content
    assert len(res.metadata["gifts"]) == 1
    assert res.metadata["gifts"][0]["id"] == "gift_snowflake_99"
    mock_bot.get_available_gifts.assert_awaited_once()


@pytest.mark.asyncio
async def test_telegram_gifts_get_available_gifts_empty(mock_bot):
    mock_bot.get_available_gifts.return_value = Gifts(gifts=[])

    tool = TelegramGiftsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_available_gifts"})

    assert res.success is True
    assert "هیچ هدیه‌ای" in res.content or "هیچ گیفتی" in res.content
    assert res.metadata["gifts"] == []


@pytest.mark.asyncio
async def test_telegram_gifts_get_user_gifts(mock_bot):
    mock_gift_def = MagicMock(id="g_sparkle_01", star_count=10)
    mock_gift_def.sticker = MagicMock(emoji="✨")
    mock_owned = MagicMock(spec=OwnedGiftRegular)
    mock_owned.gift = mock_gift_def
    mock_owned.sender_user = MagicMock(id=888, full_name="Sender")
    mock_owned.text = "Happy New Year!"
    mock_owned.owned_gift_id = "og_123"
    mock_owned.type = "regular"

    mock_bot.get_user_gifts.return_value = OwnedGifts(total_count=1, gifts=[mock_owned])

    tool = TelegramGiftsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_user_gifts", "user_id": 55555})

    assert res.success is True
    assert "55555" in res.content
    assert res.metadata["total_count"] == 1
    mock_bot.get_user_gifts.assert_awaited_once_with(user_id=55555)


@pytest.mark.asyncio
async def test_telegram_gifts_send_gift_success(mock_bot):
    mock_bot.send_gift.return_value = True

    tool = TelegramGiftsTool(lambda: mock_bot)
    res = await tool.execute(
        arguments={
            "action": "send_gift",
            "user_id": 77777,
            "gift_id": "gift_sparkle_99",
            "text": "Congratulations!",
        }
    )

    assert res.success is True
    assert "با موفقیت" in res.content
    assert res.metadata["sent"] is True
    mock_bot.send_gift.assert_awaited_once_with(
        user_id=77777,
        gift_id="gift_sparkle_99",
        text="Congratulations!",
    )


@pytest.mark.asyncio
async def test_telegram_gifts_send_gift_missing_params(mock_bot):
    tool = TelegramGiftsTool(lambda: mock_bot)

    # Missing gift_id
    res1 = await tool.execute(arguments={"action": "send_gift", "user_id": 77777})
    assert res1.success is False
    assert "الزامی است" in res1.content

    # Missing user_id
    res2 = await tool.execute(arguments={"action": "send_gift", "gift_id": "gift_sparkle_99"})
    assert res2.success is False
    assert "الزامی است" in res2.content


@pytest.mark.asyncio
async def test_telegram_gifts_api_error_handling(mock_bot):
    mock_bot.get_available_gifts.side_effect = TelegramAPIError(
        method="getAvailableGifts", message="BOT_STARS_DISABLED"
    )
    tool = TelegramGiftsTool(lambda: mock_bot)
    res = await tool.execute(arguments={"action": "get_available_gifts"})
    assert res.success is False
    assert "BOT_STARS_DISABLED" in res.content or "خطا" in res.content


# ---------------------------------------------------------------------------
# 3. SendChecklistTool Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_checklist_with_string_tasks(mock_bot):
    mock_sent_msg = MagicMock(spec=Message)
    mock_sent_msg.message_id = 90210
    mock_bot.send_checklist.return_value = mock_sent_msg

    tool = SendChecklistTool(lambda: mock_bot)
    res = await tool.execute(
        arguments={
            "title": "چک‌لیست راه‌اندازی سرور",
            "tasks": ["نصب پایتون ۳.۱۱", "تنظیم متغیرهای محیطی", "اجرای مایگریشن"],
            "chat_id": -100199999999,
            "business_connection_id": "conn_biz_456",
            "others_can_add_tasks": True,
            "others_can_mark_tasks_as_done": True,
        },
        chat_id=-100199999999,
    )

    assert res.success is True
    assert "چک‌لیست راه‌اندازی سرور" in res.content
    assert res.metadata["message_id"] == 90210
    assert res.metadata["tasks_count"] == 3

    mock_bot.send_checklist.assert_awaited_once()
    call_kwargs = mock_bot.send_checklist.call_args.kwargs
    assert call_kwargs["chat_id"] == -100199999999
    assert call_kwargs["business_connection_id"] == "conn_biz_456"

    checklist = call_kwargs["checklist"]
    assert isinstance(checklist, InputChecklist)
    assert checklist.title == "چک‌لیست راه‌اندازی سرور"
    assert checklist.others_can_add_tasks is True
    assert checklist.others_can_mark_tasks_as_done is True
    assert len(checklist.tasks) == 3

    for idx, t in enumerate(checklist.tasks, 1):
        assert isinstance(t, InputChecklistTask)
        assert t.id == idx
    assert checklist.tasks[0].text == "نصب پایتون ۳.۱۱"
    assert checklist.tasks[1].text == "تنظیم متغیرهای محیطی"
    assert checklist.tasks[2].text == "اجرای مایگریشن"


@pytest.mark.asyncio
async def test_send_checklist_with_dict_tasks(mock_bot):
    mock_sent_msg = MagicMock(message_id=777)
    mock_bot.send_checklist.return_value = mock_sent_msg

    tool = SendChecklistTool(lambda: mock_bot)
    res = await tool.execute(
        arguments={
            "title": "Sprint Tasks",
            "tasks": [
                {"id": 10, "text": "Feature A"},
                {"id": 20, "text": "Feature B"},
            ],
        },
        chat_id=-100123456,
    )

    assert res.success is True
    call_kwargs = mock_bot.send_checklist.call_args.kwargs
    checklist = call_kwargs["checklist"]
    assert checklist.tasks[0].id == 10
    assert checklist.tasks[0].text == "Feature A"
    assert checklist.tasks[1].id == 20
    assert checklist.tasks[1].text == "Feature B"


@pytest.mark.asyncio
async def test_send_checklist_validation_errors(mock_bot):
    tool = SendChecklistTool(lambda: mock_bot)

    # Empty title
    res1 = await tool.execute(arguments={"title": "", "tasks": ["Task 1"]}, chat_id=-100)
    assert res1.success is False
    assert "عنوان چک‌لیست" in res1.content

    # Empty tasks
    res2 = await tool.execute(arguments={"title": "Test Title", "tasks": []}, chat_id=-100)
    assert res2.success is False
    assert "لیست وظایف" in res2.content


# ---------------------------------------------------------------------------
# 4. MessageReactionTool Tests (aiogram 3.31 Reaction Types)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_message_reaction_standard_emoji(mock_bot):
    tool = MessageReactionTool(lambda: mock_bot)

    res = await tool.execute(
        arguments={"emoji": "🔥", "message_id": 100},
        chat_id=-100123,
    )

    assert res.success is True
    mock_bot.set_message_reaction.assert_awaited_once()
    call_kwargs = mock_bot.set_message_reaction.call_args.kwargs
    assert call_kwargs["chat_id"] == -100123
    assert call_kwargs["message_id"] == 100

    reactions = call_kwargs["reaction"]
    assert len(reactions) == 1
    assert isinstance(reactions[0], ReactionTypeEmoji)
    assert reactions[0].emoji == "🔥"


@pytest.mark.asyncio
async def test_message_reaction_paid_stars(mock_bot):
    tool = MessageReactionTool(lambda: mock_bot)

    # Via reaction_type="paid"
    res1 = await tool.execute(
        arguments={"reaction_type": "paid", "message_id": 101},
        chat_id=-100123,
    )
    assert res1.success is True
    reactions1 = mock_bot.set_message_reaction.call_args.kwargs["reaction"]
    assert len(reactions1) == 1
    assert isinstance(reactions1[0], ReactionTypePaid)

    mock_bot.set_message_reaction.reset_mock()

    # Via is_paid=True
    res2 = await tool.execute(
        arguments={"is_paid": True, "message_id": 102},
        chat_id=-100123,
    )
    assert res2.success is True
    reactions2 = mock_bot.set_message_reaction.call_args.kwargs["reaction"]
    assert len(reactions2) == 1
    assert isinstance(reactions2[0], ReactionTypePaid)


@pytest.mark.asyncio
async def test_message_reaction_custom_emoji(mock_bot):
    tool = MessageReactionTool(lambda: mock_bot)

    res = await tool.execute(
        arguments={
            "custom_emoji_id": "5368324170671202288",
            "message_id": 103,
        },
        chat_id=-100123,
    )

    assert res.success is True
    reactions = mock_bot.set_message_reaction.call_args.kwargs["reaction"]
    assert len(reactions) == 1
    assert isinstance(reactions[0], ReactionTypeCustomEmoji)
    assert reactions[0].custom_emoji_id == "5368324170671202288"


@pytest.mark.asyncio
async def test_message_reaction_clear_reaction(mock_bot):
    tool = MessageReactionTool(lambda: mock_bot)

    res = await tool.execute(
        arguments={"emoji": "", "message_id": 104},
        chat_id=-100123,
    )

    assert res.success is True
    assert "برداشته شد" in res.content
    reactions = mock_bot.set_message_reaction.call_args.kwargs["reaction"]
    assert reactions == []


# ---------------------------------------------------------------------------
# 5. ChatBoostsTool Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_chat_boosts_with_boosts(mock_bot, mock_container):
    now = datetime(2026, 10, 25, tzinfo=timezone.utc)
    mock_boost = MagicMock(spec=ChatBoost)
    mock_boost.boost_id = "boost_abc_123"
    mock_boost.add_date = now
    mock_boost.expiration_date = now
    mock_source = MagicMock(spec=ChatBoostSourcePremium)
    mock_source.source = "premium"
    mock_boost.source = mock_source

    mock_bot.get_user_chat_boosts.return_value = UserChatBoosts(boosts=[mock_boost])

    tool = ChatBoostsTool(lambda: mock_bot, mock_container)
    res = await tool.execute(
        arguments={"user_id": 44444, "chat_id": -100111111111},
        user_telegram_id=44444,
        chat_id=-100111111111,
    )

    assert res.success is True
    assert "boost_abc_123" in res.content
    assert res.metadata["boost_count"] == 1
    mock_bot.get_user_chat_boosts.assert_awaited_once_with(
        chat_id=-100111111111,
        user_id=44444,
    )


@pytest.mark.asyncio
async def test_chat_boosts_zero_boosts(mock_bot, mock_container):
    mock_bot.get_user_chat_boosts.return_value = UserChatBoosts(boosts=[])

    tool = ChatBoostsTool(lambda: mock_bot, mock_container)
    res = await tool.execute(
        arguments={"user_id": 44444},
        user_telegram_id=44444,
        chat_id=-100111111111,
    )

    assert res.success is True
    assert "هیچ بوستی" in res.content
    assert res.metadata["boost_count"] == 0


@pytest.mark.asyncio
async def test_chat_boosts_unauthorized_cross_chat(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = False
    mock_member = MagicMock(status="member")
    mock_bot.get_chat_member.return_value = mock_member

    tool = ChatBoostsTool(lambda: mock_bot, mock_container)
    # Regular user trying to inspect a different chat
    res = await tool.execute(
        arguments={"user_id": 12345, "chat_id": -100999999999},
        user_telegram_id=12345,
        chat_id=-100111111111,
    )

    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content


# ---------------------------------------------------------------------------
# 6. Admin Command Handlers: /stars and /gifts in admin.py
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cmd_stars_non_admin_rejected(mock_container):
    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = User(id=11111, is_bot=False, first_name="RegularUser")
    mock_msg.answer = AsyncMock()

    mock_cmd = CommandObject(prefix="/", command="stars", args="")

    await cmd_stars(mock_msg, mock_cmd, mock_container)

    mock_msg.answer.assert_awaited_once()
    assert "⛔ این دستور فقط برای مدیر ارشد است." in mock_msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_cmd_stars_super_admin_balance(mock_bot, mock_container):
    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = User(id=999999, is_bot=False, first_name="SuperAdmin")
    mock_msg.bot = mock_bot
    mock_msg.answer = AsyncMock()

    mock_bot.get_my_star_balance.return_value = StarAmount(amount=5000, nanostar_amount=0)
    mock_bot.get_star_transactions.return_value = StarTransactions(transactions=[])

    mock_cmd = CommandObject(prefix="/", command="stars", args="")

    await cmd_stars(mock_msg, mock_cmd, mock_container)

    mock_bot.get_my_star_balance.assert_awaited_once()
    mock_bot.get_star_transactions.assert_awaited_once_with(limit=5)
    mock_msg.answer.assert_awaited_once()

    text = mock_msg.answer.call_args[0][0]
    assert "5,000" in text
    assert "Telegram Stars" in text


@pytest.mark.asyncio
async def test_cmd_stars_super_admin_with_transactions(mock_bot, mock_container):
    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = User(id=999999, is_bot=False, first_name="SuperAdmin")
    mock_msg.bot = mock_bot
    mock_msg.answer = AsyncMock()

    now = datetime(2026, 10, 25, 15, 30, tzinfo=timezone.utc)
    mock_tx = MagicMock(spec=StarTransaction)
    mock_tx.id = "tx_12345"
    mock_tx.amount = 250
    mock_tx.nanostar_amount = 0
    mock_tx.date = now
    mock_partner = MagicMock()
    mock_partner.type = "user"
    mock_partner.user = MagicMock(full_name="Subscriber", username="sub", id=333)
    mock_partner.invoice_payload = None
    mock_tx.source = mock_partner
    mock_tx.receiver = None

    mock_bot.get_my_star_balance.return_value = StarAmount(amount=250, nanostar_amount=0)
    mock_bot.get_star_transactions.return_value = StarTransactions(transactions=[mock_tx])

    mock_cmd = CommandObject(prefix="/", command="stars", args="")

    await cmd_stars(mock_msg, mock_cmd, mock_container)

    mock_msg.answer.assert_awaited_once()
    text = mock_msg.answer.call_args[0][0]
    assert "Subscriber" in text
    assert "250" in text


@pytest.mark.asyncio
async def test_cmd_gifts_non_admin_rejected(mock_container):
    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = User(id=11111, is_bot=False, first_name="RegularUser")
    mock_msg.answer = AsyncMock()

    mock_cmd = CommandObject(prefix="/", command="gifts", args="")

    await cmd_gifts(mock_msg, mock_cmd, mock_container)

    mock_msg.answer.assert_awaited_once()
    assert "⛔ این دستور فقط برای مدیر ارشد است." in mock_msg.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_cmd_gifts_super_admin_available(mock_bot, mock_container):
    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = User(id=999999, is_bot=False, first_name="SuperAdmin")
    mock_msg.bot = mock_bot
    mock_msg.answer = AsyncMock()

    mock_sticker = MagicMock(spec=Sticker)
    mock_sticker.emoji = "🌟"
    mock_sticker.set_name = "StarsPack"

    mock_gift = MagicMock(spec=Gift)
    mock_gift.id = "gift_golden_star_01"
    mock_gift.sticker = mock_sticker
    mock_gift.star_count = 75
    mock_gift.total_count = 500
    mock_gift.remaining_count = 120
    mock_gift.upgrade_star_count = 15

    mock_bot.get_available_gifts.return_value = Gifts(gifts=[mock_gift])

    mock_cmd = CommandObject(prefix="/", command="gifts", args="")

    await cmd_gifts(mock_msg, mock_cmd, mock_container)

    mock_bot.get_available_gifts.assert_awaited_once()
    mock_msg.answer.assert_awaited_once()

    text = mock_msg.answer.call_args[0][0]
    assert "gift_golden_star_01" in text
    assert "75" in text
    assert "120 از 500" in text
