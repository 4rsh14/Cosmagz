"""Tests for error handler mapping in bot/handlers/errors.py."""

import pytest
from unittest.mock import AsyncMock, MagicMock
from aiogram.types import Message, Chat, User, Update
from aiogram.types.error_event import ErrorEvent

from app.bot.handlers.errors import on_error
from app.exceptions import (
    CosmagzError,
    QuotaExceededError,
    RateLimitExceededError,
    ProviderError,
    ProviderTimeoutError,
    ModelUnavailableError,
)


@pytest.mark.asyncio
async def test_error_handler_domain_exceptions():
    # Quota exceeded
    message = MagicMock(spec=Message)
    message.chat = MagicMock()
    message.chat.id = 12345
    message.answer = AsyncMock()
    message.reply = AsyncMock()
    event = ErrorEvent(update=Update(update_id=1, message=message), exception=QuotaExceededError())

    handled = await on_error(event)
    assert handled is True
    assert "سهمیه" in message.reply.call_args[0][0]

    # Rate limit exceeded
    message.reply.reset_mock()
    event = ErrorEvent(update=Update(update_id=2, message=message), exception=RateLimitExceededError(retry_after=4.2))
    handled = await on_error(event)
    assert handled is True
    assert "4" in message.reply.call_args[0][0]

    # Provider timeout
    message.reply.reset_mock()
    event = ErrorEvent(update=Update(update_id=3, message=message), exception=ProviderTimeoutError("slow"))
    handled = await on_error(event)
    assert handled is True
    assert "طول کشید" in message.reply.call_args[0][0]


@pytest.mark.asyncio
async def test_error_handler_unhandled_exception_calls_notifier():
    message = MagicMock(spec=Message)
    message.chat = MagicMock()
    message.chat.id = 12345
    message.answer = AsyncMock()
    message.reply = AsyncMock()
    container = MagicMock()
    container.notifier = MagicMock()
    container.notifier.notify_exception = AsyncMock()

    exc = ValueError("something broke completely")
    event = ErrorEvent(update=Update(update_id=4, message=message), exception=exc)

    handled = await on_error(event, container=container)
    assert handled is True
    assert "متأسفانه مشکلی" in message.reply.call_args[0][0]
    assert container.notifier.notify_exception.called


@pytest.mark.asyncio
async def test_error_handler_ignores_message_to_be_replied_not_found():
    from aiogram.exceptions import TelegramBadRequest

    message = MagicMock(spec=Message)
    message.chat = MagicMock()
    message.chat.id = 12345
    message.answer = AsyncMock()
    message.reply = AsyncMock()

    container = MagicMock()
    container.error_tracker = MagicMock()
    container.error_tracker.capture_exception = AsyncMock()

    exc = TelegramBadRequest(
        method="sendMessage",
        message="Bad Request: message to be replied not found",
    )
    event = ErrorEvent(update=Update(update_id=5, message=message), exception=exc)

    handled = await on_error(event, container=container)
    assert handled is True
    # Should not capture or reply
    assert not container.error_tracker.capture_exception.called
    assert not message.reply.called