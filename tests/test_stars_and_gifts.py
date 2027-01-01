"""Unit tests for Telegram Stars & Gifts native tools and admin commands."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    Chat,
    Gift,
    Gifts,
    OwnedGiftRegular,
    OwnedGifts,
    OwnedGiftUnique,
    StarAmount,
    StarTransaction,
    StarTransactions,
    Sticker,
    TransactionPartnerFragment,
    TransactionPartnerUser,
    UniqueGift,
    User,
)

from app.bot.handlers.admin import cmd_gifts, cmd_stars
from app.tools.stars_tools import TelegramGiftsTool, TelegramStarsTool


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.get_my_star_balance = AsyncMock()
    bot.get_star_transactions = AsyncMock()
    bot.refund_star_payment = AsyncMock()
    bot.get_available_gifts = AsyncMock()
    bot.get_user_gifts = AsyncMock()
    bot.send_gift = AsyncMock()
    bot.get_chat_member = AsyncMock()
    return bot


@pytest.fixture
def mock_container():
    container = MagicMock()
    container.admin.is_super_admin = MagicMock(return_value=False)
    container.settings.admin_telegram_id = 999999
    return container


# ==============================================================================
# TelegramStarsTool Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_stars_tool_schema():
    tool = TelegramStarsTool(bot_getter=MagicMock())
    schema = tool.schema
    assert schema.name == "telegram_stars"
    assert "get_balance" in schema.parameters["properties"]["action"]["enum"]
    assert "get_transactions" in schema.parameters["properties"]["action"]["enum"]
    assert "refund_payment" in schema.parameters["properties"]["action"]["enum"]


@pytest.mark.asyncio
async def test_stars_tool_get_balance(mock_bot, mock_container):
    mock_bot.get_my_star_balance.return_value = StarAmount(amount=2500, nanostar_amount=500000)
    tool = TelegramStarsTool(bot_getter=lambda: mock_bot, container=mock_container)

    res = await tool.execute(arguments={"action": "get_balance"}, user_telegram_id=12345)
    assert res.success is True
    assert "2,500 ستاره" in res.content
    assert "500,000" in res.content
    assert res.metadata["amount"] == 2500
    assert res.metadata["nanostar_amount"] == 500000


@pytest.mark.asyncio
async def test_stars_tool_get_transactions_permission_denied(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = False
    mock_bot.get_chat_member.return_value = MagicMock(status="member")
    tool = TelegramStarsTool(bot_getter=lambda: mock_bot, container=mock_container)

    res = await tool.execute(
        arguments={"action": "get_transactions"},
        user_telegram_id=12345,
        chat_id=-100123,
    )
    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content
    mock_bot.get_star_transactions.assert_not_called()


@pytest.mark.asyncio
async def test_stars_tool_get_transactions_allowed_super_admin(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = True
    user = User(id=111, is_bot=False, first_name="Ali")
    tx1 = StarTransaction(
        id="tx_1",
        amount=100,
        nanostar_amount=None,
        date=datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc),
        source=TransactionPartnerUser(type="user", transaction_type="user", user=user, invoice_payload="sub_pro"),
        receiver=None,
    )
    tx2 = StarTransaction(
        id="tx_2",
        amount=50,
        nanostar_amount=None,
        date=datetime(2025, 1, 2, 12, 0, tzinfo=timezone.utc),
        source=None,
        receiver=TransactionPartnerFragment(type="fragment"),
    )
    mock_bot.get_star_transactions.return_value = StarTransactions(transactions=[tx1, tx2])

    tool = TelegramStarsTool(bot_getter=lambda: mock_bot, container=mock_container)
    res = await tool.execute(
        arguments={"action": "get_transactions", "limit": 5},
        user_telegram_id=999999,
    )
    assert res.success is True
    assert "دریافتی" in res.content
    assert "پرداختی" in res.content
    assert "Ali" in res.content
    assert "Fragment" in res.content
    assert len(res.metadata["transactions"]) == 2


@pytest.mark.asyncio
async def test_stars_tool_refund_payment_success(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = True
    mock_bot.refund_star_payment.return_value = True
    tool = TelegramStarsTool(bot_getter=lambda: mock_bot, container=mock_container)

    res = await tool.execute(
        arguments={"action": "refund_payment", "user_id": 12345, "charge_id": "ch_xyz123"},
        user_telegram_id=999999,
    )
    assert res.success is True
    assert "با موفقیت استرداد شد" in res.content
    mock_bot.refund_star_payment.assert_awaited_once_with(
        user_id=12345,
        telegram_payment_charge_id="ch_xyz123",
    )


@pytest.mark.asyncio
async def test_stars_tool_refund_validation(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = True
    tool = TelegramStarsTool(bot_getter=lambda: mock_bot, container=mock_container)

    # Missing user_id
    res1 = await tool.execute(
        arguments={"action": "refund_payment", "charge_id": "ch_123"},
        user_telegram_id=999999,
    )
    assert res1.success is False
    assert "شناسه کاربری" in res1.content

    # Missing charge_id
    res2 = await tool.execute(
        arguments={"action": "refund_payment", "user_id": 12345},
        user_telegram_id=999999,
    )
    assert res2.success is False
    assert "شناسه پرداخت" in res2.content


@pytest.mark.asyncio
async def test_stars_tool_error_handling(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = True
    mock_bot.refund_star_payment.side_effect = TelegramBadRequest(
        method="RefundStarPayment",
        message="CHARGE_ALREADY_REFUNDED",
    )
    tool = TelegramStarsTool(bot_getter=lambda: mock_bot, container=mock_container)

    res = await tool.execute(
        arguments={"action": "refund_payment", "user_id": 123, "charge_id": "ch_123"},
        user_telegram_id=999999,
    )
    assert res.success is False
    assert "CHARGE_ALREADY_REFUNDED" in res.content


# ==============================================================================
# TelegramGiftsTool Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_gifts_tool_schema():
    tool = TelegramGiftsTool(bot_getter=MagicMock())
    schema = tool.schema
    assert schema.name == "telegram_gifts"
    assert "get_available_gifts" in schema.parameters["properties"]["action"]["enum"]
    assert "get_user_gifts" in schema.parameters["properties"]["action"]["enum"]
    assert "send_gift" in schema.parameters["properties"]["action"]["enum"]


@pytest.mark.asyncio
async def test_gifts_tool_get_available_gifts(mock_bot, mock_container):
    sticker = Sticker(
        file_id="s_123",
        file_unique_id="su_123",
        type="regular",
        width=512,
        height=512,
        is_animated=False,
        is_video=False,
        emoji="🎁",
    )
    gift1 = Gift(
        id="gift_001",
        sticker=sticker,
        star_count=50,
        remaining_count=1000,
        total_count=5000,
        upgrade_star_count=20,
    )
    gift2 = Gift(
        id="gift_002",
        sticker=sticker,
        star_count=15,
        remaining_count=None,
        total_count=None,
    )
    mock_bot.get_available_gifts.return_value = Gifts(gifts=[gift1, gift2])
    tool = TelegramGiftsTool(bot_getter=lambda: mock_bot, container=mock_container)

    res = await tool.execute(arguments={"action": "get_available_gifts"})
    assert res.success is True
    assert "gift_001" in res.content
    assert "50 ستاره" in res.content
    assert "1,000 از 5,000" in res.content
    assert "gift_002" in res.content
    assert "نامحدود" in res.content
    assert len(res.metadata["gifts"]) == 2


@pytest.mark.asyncio
async def test_gifts_tool_get_user_gifts(mock_bot, mock_container):
    sender = User(id=777, is_bot=False, first_name="Sara")
    sticker = Sticker(
        file_id="s_123",
        file_unique_id="su_123",
        type="regular",
        width=512,
        height=512,
        is_animated=False,
        is_video=False,
        emoji="🌹",
    )
    reg_gift = Gift(id="rose_01", sticker=sticker, star_count=10)
    owned_reg = OwnedGiftRegular(
        type="regular",
        gift=reg_gift,
        send_date=1700000000,
        sender_user=sender,
        text="Happy Birthday!",
    )
    owned_unique = OwnedGiftUnique.model_construct(
        type="unique",
        gift=UniqueGift.model_construct(gift_id="ug_1", base_name="Golden Star", name="Star #12", number=12),
        send_date=1700000001,
        sender_user=sender,
    )
    mock_bot.get_user_gifts.return_value = OwnedGifts(total_count=2, gifts=[owned_reg, owned_unique])
    tool = TelegramGiftsTool(bot_getter=lambda: mock_bot, container=mock_container)

    res = await tool.execute(arguments={"action": "get_user_gifts", "user_id": 12345})
    assert res.success is True
    assert "rose_01" in res.content
    assert "Happy Birthday!" in res.content
    assert "Star #12" in res.content
    assert len(res.metadata["gifts"]) == 2


@pytest.mark.asyncio
async def test_gifts_tool_send_gift_permission_and_execution(mock_bot, mock_container):
    tool = TelegramGiftsTool(bot_getter=lambda: mock_bot, container=mock_container)

    # Denied for regular user
    mock_container.admin.is_super_admin.return_value = False
    res_denied = await tool.execute(
        arguments={"action": "send_gift", "user_id": 555, "gift_id": "gift_01"},
        user_telegram_id=123,
    )
    assert res_denied.success is False
    assert "دسترسی غیرمجاز" in res_denied.content

    # Allowed for super admin
    mock_container.admin.is_super_admin.return_value = True
    mock_bot.send_gift.return_value = True
    res_allowed = await tool.execute(
        arguments={"action": "send_gift", "user_id": 555, "gift_id": "gift_01", "text": "تبریک"},
        user_telegram_id=999999,
    )
    assert res_allowed.success is True
    assert "با موفقیت" in res_allowed.content
    mock_bot.send_gift.assert_awaited_once_with(
        user_id=555,
        gift_id="gift_01",
        text="تبریک",
    )


# ==============================================================================
# Admin Handlers (/stars, /starbalance, /gifts) Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_cmd_stars_non_admin(mock_container):
    mock_container.admin.is_super_admin.return_value = False
    message = MagicMock()
    message.from_user.id = 12345
    message.answer = AsyncMock()

    await cmd_stars(message, MagicMock(), mock_container)
    message.answer.assert_awaited_once()
    assert "فقط برای مدیر ارشد" in message.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_cmd_stars_success(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = True
    message = MagicMock()
    message.bot = mock_bot
    message.from_user.id = 999999
    message.answer = AsyncMock()

    mock_bot.get_my_star_balance.return_value = StarAmount(amount=1500, nanostar_amount=None)
    user = User(id=888, is_bot=False, first_name="Reza")
    tx = StarTransaction(
        id="tx_abc",
        amount=50,
        nanostar_amount=None,
        date=datetime(2025, 2, 1, 10, 0, tzinfo=timezone.utc),
        source=TransactionPartnerUser(type="user", transaction_type="user", user=user, invoice_payload="sub_plus"),
        receiver=None,
    )
    mock_bot.get_star_transactions.return_value = StarTransactions(transactions=[tx])

    await cmd_stars(message, MagicMock(), mock_container)
    message.answer.assert_awaited_once()
    content = message.answer.call_args[0][0]
    assert "1,500" in content
    assert "Reza" in content
    assert "sub_plus" in content
    assert message.answer.call_args[1].get("parse_mode") == "HTML"


@pytest.mark.asyncio
async def test_cmd_gifts_success(mock_bot, mock_container):
    mock_container.admin.is_super_admin.return_value = True
    message = MagicMock()
    message.bot = mock_bot
    message.from_user.id = 999999
    message.answer = AsyncMock()

    sticker = Sticker(
        file_id="s_1",
        file_unique_id="su_1",
        type="regular",
        width=512,
        height=512,
        is_animated=False,
        is_video=False,
        emoji="🎉",
        set_name="PartyPack",
    )
    g = Gift(id="g_100", sticker=sticker, star_count=25, remaining_count=50, total_count=100)
    mock_bot.get_available_gifts.return_value = Gifts(gifts=[g])

    await cmd_gifts(message, MagicMock(), mock_container)
    message.answer.assert_awaited_once()
    content = message.answer.call_args[0][0]
    assert "g_100" in content
    assert "25 ستاره" in content
    assert "50 از 100" in content
    assert message.answer.call_args[1].get("parse_mode") == "HTML"
