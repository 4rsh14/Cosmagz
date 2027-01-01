"""Tests for centralized ErrorTracker, error handlers, and admin alert flow."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import Chat, Message, User

from app.ai.providers.base import ChatMessage
from app.ai.service import AIService
from app.bot.handlers.admin import on_admin_error_lookup, on_admin_recent_errors
from app.bot.handlers.errors import on_error
from app.exceptions import CosmagzError, QuotaExceededError, RateLimitExceededError
from app.services.error_tracker import ErrorTracker


@pytest.mark.asyncio
async def test_clamp_to_input_budget_with_oversized_frozen_tool_message():
    """Verify that truncation of long tool messages does not crash with FrozenInstanceError."""
    long_content = "x" * 6000
    tool_msg = ChatMessage(role="tool", content=long_content, name="check_host_status")
    messages = [
        ChatMessage(role="system", content="sys"),
        ChatMessage(role="user", content="hello"),
        tool_msg,
    ]

    # Should not raise FrozenInstanceError!
    clamped = AIService._clamp_to_input_budget(messages, max_input_tokens=1000)
    tool_res = next(m for m in clamped if m.role == "tool")
    assert len(tool_res.content) < 5000
    assert "متن طولانی" in tool_res.content


@pytest.mark.asyncio
async def test_error_tracker_capture_and_lookup(tmp_path: Path):
    mock_notifier = MagicMock()
    mock_notifier.configured = True
    mock_notifier.notify = AsyncMock(return_value=True)

    tracker = ErrorTracker(log_dir=tmp_path, notifier=mock_notifier)

    try:
        raise ValueError("test exception for tracking")
    except ValueError as exc:
        err_id = await tracker.capture_exception(
            exc,
            user_id=123456,
            username="test_user",
            display_name="Test User",
            chat_id=-100999,
            chat_title="Test Chat",
            chat_type="group",
            user_text="test message prompt",
            category="test_category",
        )

    assert err_id.startswith("ERR-")
    assert len(err_id) >= 12

    # Check that error is in errors.jsonl
    jsonl_file = tmp_path / "errors.jsonl"
    assert jsonl_file.exists()

    with open(jsonl_file, "r", encoding="utf-8") as f:
        lines = f.readlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["error_id"] == err_id
        assert record["exception_type"] == "ValueError"
        assert record["exception_message"] == "test exception for tracking"
        assert record["user_id"] == 123456
        assert record["chat_id"] == -100999
        assert "traceback" in record

    # Check crash_reports.log
    crash_log = tmp_path / "crash_reports.log"
    assert crash_log.exists()
    content = crash_log.read_text(encoding="utf-8")
    assert err_id in content
    assert "ValueError: test exception for tracking" in content

    # Check admin notification
    mock_notifier.notify.assert_awaited_once()
    notify_call_args = mock_notifier.notify.call_args
    notify_text = notify_call_args[0][0]
    assert err_id in notify_text
    assert "123456" in notify_text
    assert "ValueError" in notify_text

    # Check lookup by ID
    fetched = tracker.get_error(err_id)
    assert fetched is not None
    assert fetched["error_id"] == err_id

    # Check list recent errors
    recent = tracker.list_recent_errors(limit=5)
    assert len(recent) == 1
    assert recent[0]["error_id"] == err_id


@pytest.mark.asyncio
async def test_on_error_handler_with_tracker(tmp_path: Path):
    mock_notifier = MagicMock()
    mock_notifier.configured = True
    mock_notifier.notify = AsyncMock(return_value=True)

    tracker = ErrorTracker(log_dir=tmp_path, notifier=mock_notifier)

    mock_container = MagicMock()
    mock_container.error_tracker = tracker

    mock_user = User(id=111, is_bot=False, first_name="Ali", username="ali_test")
    mock_chat = Chat(id=-100222, type="group", title="My Group")
    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = mock_user
    mock_msg.chat = mock_chat
    mock_msg.text = "کسمگز چی شد؟"
    mock_msg.reply = AsyncMock()

    mock_event = MagicMock()
    mock_event.update.message = mock_msg
    mock_event.exception = CosmagzError("LLM crashed unexpectedly")

    with patch("app.bot.handlers.errors.set_reaction", new=AsyncMock()) as mock_react:
        handled = await on_error(mock_event, container=mock_container)
        assert handled is True
        mock_react.assert_awaited_once_with(mock_msg, "❌")

    mock_msg.reply.assert_awaited_once()
    reply_text = mock_msg.reply.call_args[0][0]
    assert "کد پیگیری خطا" in reply_text
    assert "ERR-" in reply_text


@pytest.mark.asyncio
async def test_admin_error_commands(tmp_path: Path):
    tracker = ErrorTracker(log_dir=tmp_path)
    try:
        raise RuntimeError("database unreachable mock")
    except RuntimeError as exc:
        err_id = await tracker.capture_exception(
            exc,
            user_id=123,
            username="arsh",
            display_name="Arshia",
            chat_id=-100,
            chat_title="Main Group",
            user_text="test command",
            notify_admin=False,
        )

    mock_container = MagicMock()
    mock_container.error_tracker = tracker
    mock_container.admin.is_super_admin.return_value = True

    mock_msg = MagicMock(spec=Message)
    mock_msg.from_user = User(id=999, is_bot=False, first_name="Admin")
    mock_msg.answer = AsyncMock()

    # /error ERR-XXXX
    mock_cmd = MagicMock()
    mock_cmd.args = err_id
    await on_admin_error_lookup(mock_msg, mock_cmd, mock_container)
    mock_msg.answer.assert_awaited_once()
    answer_text = mock_msg.answer.call_args[0][0]
    assert err_id in answer_text
    assert "database unreachable mock" in answer_text

    # /errors
    mock_msg.answer.reset_mock()
    mock_cmd.args = "5"
    await on_admin_recent_errors(mock_msg, mock_cmd, mock_container)
    mock_msg.answer.assert_awaited_once()
    errors_text = mock_msg.answer.call_args[0][0]
    assert err_id in errors_text
