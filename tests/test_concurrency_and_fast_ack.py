"""Tests for concurrency locking, Fast-ACK webhook decoupling, and adaptive chat actions."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.ai.prompts.builder import HistoryLine, PromptBuilder
from app.bot.delivery import ThinkingDelivery
from app.config.app_config import IdentityConfig, PersonalityConfig
from app.services.concurrency import ConcurrencyManager
from app.web.webhook import dispatch_update_fast_ack


@pytest.fixture
def identity():
    return IdentityConfig(
        name_en="cosmagz",
        display_name_fa="کسمگز",
        developer_en="Arshia (@qvkem)",
        developer_fa="عرشیا (@qvkem)",
    )


@pytest.fixture
def personality():
    return PersonalityConfig(
        tone="friendly",
        humor="medium",
        formality="casual",
        response_length="concise",
        language_mode="auto",
    )


@pytest.mark.asyncio
async def test_concurrency_manager_blocks_concurrent_tasks():
    manager = ConcurrencyManager(default_timeout=0.02, debounce_window_s=0.1)

    chat_id = -100999
    user_id = 12345

    # First task acquires the lock
    async with manager.try_acquire(chat_id, user_id=user_id) as acquired1:
        assert acquired1 is True
        assert manager.is_chat_busy(chat_id) is True
        assert manager.is_user_busy(user_id) is True

        # Second concurrent task attempts to acquire the lock for the same chat
        async with manager.try_acquire(chat_id, user_id=user_id) as acquired2:
            assert acquired2 is False

    # Once task1 finishes, lock is released and a new task can acquire
    assert manager.is_chat_busy(chat_id) is False
    assert manager.is_user_busy(user_id) is False

    async with manager.try_acquire(chat_id, user_id=user_id) as acquired3:
        assert acquired3 is True


@pytest.mark.asyncio
async def test_fast_ack_detached_dispatch():
    dp = MagicMock()
    dp.feed_update = AsyncMock()

    bot = MagicMock()
    update = MagicMock()
    update.update_id = 98765

    container = MagicMock()
    container.background_tasks = set()

    dispatch_update_fast_ack(dp, bot, update, container)

    # Let the background task run
    await asyncio.sleep(0.05)
    dp.feed_update.assert_called_once_with(bot, update)


@pytest.mark.asyncio
async def test_adaptive_chat_action_in_thinking_delivery():
    msg = MagicMock()
    msg.from_user = MagicMock(id=111)
    msg.chat = MagicMock(id=-100111)
    msg.message_id = 55
    msg.reply = AsyncMock()
    msg.bot = MagicMock()
    msg.bot.send_chat_action = AsyncMock()

    delivery = ThinkingDelivery(msg)
    assert delivery._current_action == "typing"

    # Status update with image keyword triggers upload_photo action
    await delivery.update_status("🎨 در حال تولید تصویر و تصویرسازی...")
    assert delivery._current_action == "upload_photo"

    # Status update with voice keyword triggers record_voice action
    await delivery.update_status("🎤 در حال پردازش صوت و تبدیل صدا به متن...")
    assert delivery._current_action == "record_voice"

    # Status update with web search keyword triggers typing action
    await delivery.update_status("🔍 در حال جستجوی وب...")
    assert delivery._current_action == "typing"

    delivery._stop_typing()


def test_noise_history_pruning_in_assemble(identity, personality):
    builder = PromptBuilder(identity, personality)

    history = [
        HistoryLine(role="user", content="علی: سلام کسمگز درباره هوش مصنوعی بگو"),
        HistoryLine(role="assistant", content="هوش مصنوعی شاخه‌ای از علوم کامپیوتر است."),
        HistoryLine(role="user", content="محمد: /draw cat in space"),  # Noise slash command
        HistoryLine(role="user", content="سارا: 👍"),  # Noise reaction emoji
        HistoryLine(role="user", content="رضا: مرسی"),  # Noise acknowledgment
        HistoryLine(role="user", content="علی: دیتابیس‌های گراف چطورین؟"),
    ]

    messages = builder.assemble(
        system_prompt="SYSTEM",
        memory_block="",
        history=history,
        reply_context_lines=[],
        current_message="کدومشون سریع‌تره؟",
        char_budget=5000,
    )

    joined = "\n".join(m.content for m in messages)
    # Substantive turns must be kept
    assert "هوش مصنوعی" in joined
    assert "دیتابیس‌های گراف" in joined

    # Noise turns must be pruned from context
    assert "/draw" not in joined
    assert "👍" not in joined
    assert "مرسی" not in joined
