"""Compatibility tests for aiogram >= 3.31.0, loader, and middleware."""

from __future__ import annotations

from datetime import datetime, timezone
import pytest
from unittest.mock import AsyncMock, MagicMock

import aiogram
from aiogram.enums import ParseMode
from aiogram.types import Chat, Message, User

from app.bot.loader import build_bot, build_dispatcher, register_error_handler, setup_bot_commands
from app.bot.middleware import ContextRecorderMiddleware
from app.config.settings import Settings
from app.database.base import Base
from app.services.container import Container


def test_aiogram_version():
    """Verify installed aiogram version satisfies >= 3.31.0."""
    parts = [int(p) for p in aiogram.__version__.split(".")[:3] if p.isdigit()]
    assert parts >= [3, 31, 0], f"Expected aiogram >= 3.31.0, got {aiogram.__version__}"


def test_build_bot():
    """Verify build_bot creates a Bot with DefaultBotProperties."""
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        database_url="sqlite+aiosqlite:///:memory:",
    )
    container = Container.build(settings)
    bot = build_bot(container)
    assert bot.token == "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
    assert bot.default.parse_mode == ParseMode.HTML


def test_build_bot_with_proxy():
    """Verify build_bot handles proxy configuration."""
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        telegram_proxy_url="socks5://127.0.0.1:1080",
        database_url="sqlite+aiosqlite:///:memory:",
    )
    container = Container.build(settings)
    bot = build_bot(container)
    assert bot.session is not None


def test_build_dispatcher():
    """Verify build_dispatcher attaches middlewares and routers."""
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        database_url="sqlite+aiosqlite:///:memory:",
    )
    container = Container.build(settings)
    dp = build_dispatcher(container)
    assert dp["container"] is container

    # Check that outer middlewares are registered
    assert len(dp.message.outer_middleware) >= 1
    assert len(dp.guest_message.outer_middleware) >= 1
    assert len(dp.business_message.outer_middleware) >= 1

    # Check resolved update types
    used_types = dp.resolve_used_update_types()
    assert "message" in used_types
    assert "guest_message" in used_types
    assert "business_message" in used_types
    assert "callback_query" in used_types


@pytest.mark.asyncio
async def test_context_recorder_middleware_flow():
    """Verify ContextRecorderMiddleware processes message and records context."""
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        database_url="sqlite+aiosqlite:///:memory:",
    )
    container = Container.build(settings)
    async with container.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    middleware = ContextRecorderMiddleware()
    msg = Message(
        message_id=42,
        date=datetime.now(timezone.utc),
        chat=Chat(id=-100123456789, type="supergroup", title="Test Group"),
        from_user=User(id=9999, is_bot=False, first_name="Ali", username="ali_dev"),
        text="سلام ربات",
    )

    handled = False

    async def dummy_handler(event, data):
        nonlocal handled
        handled = True
        return "ok"

    res = await middleware(dummy_handler, msg, {"container": container})
    assert handled is True
    assert res == "ok"

    # Verify context recorded in short-term buffer
    bundle = await container.short_term.build_context(-100123456789, None, max_messages=5)
    assert len(bundle.messages) == 1
    assert bundle.messages[0].text == "سلام ربات"
    assert bundle.messages[0].telegram_user_id == 9999

    await container.aclose()


@pytest.mark.asyncio
async def test_setup_bot_commands():
    """Verify setup_bot_commands invokes Telegram API methods properly."""
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        admin_telegram_id=12345,
        database_url="sqlite+aiosqlite:///:memory:",
    )
    container = Container.build(settings)
    mock_bot = MagicMock()
    mock_bot.set_my_commands = AsyncMock()
    mock_bot.set_my_description = AsyncMock()
    mock_bot.set_my_short_description = AsyncMock()

    await setup_bot_commands(mock_bot, container)
    assert mock_bot.set_my_commands.await_count >= 2
    assert mock_bot.set_my_description.await_count == 1
    assert mock_bot.set_my_short_description.await_count == 1
