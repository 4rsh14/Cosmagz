"""Unit tests for AdminNotifier service (app.services.admin_notifier)."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.admin_notifier import AdminNotifier, _MAX_TEXT


class _FakeAsyncContextManager:
    def __init__(self, target):
        self._target = target

    async def __aenter__(self):
        return self._target

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


def _build_mock_session(status: int = 200, response_text: str = '{"ok": true}'):
    response = AsyncMock()
    response.status = status
    response.text = AsyncMock(return_value=response_text)

    session = AsyncMock()
    session.post = MagicMock(return_value=_FakeAsyncContextManager(response))
    session_cm = _FakeAsyncContextManager(session)
    return session, response, session_cm


@pytest.mark.asyncio
async def test_notify_sends_message_when_enabled_and_admin_id_set():
    session, response, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(bot_token="test_token_123", admin_telegram_id=98765, enabled=True)

    assert notifier.configured is True

    with patch("aiohttp.ClientSession", return_value=session_cm):
        result = await notifier.notify("Database connection restored", category="db")

    assert result is True
    session.post.assert_called_once()
    call_args, call_kwargs = session.post.call_args
    assert call_args[0] == "https://api.telegram.org/bottest_token_123/sendMessage"
    payload = call_kwargs["json"]
    assert payload["chat_id"] == 98765
    assert "Database connection restored" in payload["text"]
    assert "⚠️ کسمگز — db" in payload["text"]
    assert payload["parse_mode"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token", "admin_id", "enabled"),
    [
        ("token", 123, False),
        ("", 123, True),
        (None, 123, True),
        ("token", None, True),
        (None, None, True),
        ("", None, False),
    ],
)
async def test_notify_does_nothing_when_disabled_or_unconfigured(token, admin_id, enabled):
    notifier = AdminNotifier(bot_token=token, admin_telegram_id=admin_id, enabled=enabled)
    assert notifier.configured is False

    with patch("aiohttp.ClientSession") as mock_session_cls:
        result = await notifier.notify("Test alert message")

    assert result is False
    mock_session_cls.assert_not_called()


@pytest.mark.asyncio
async def test_throttling_second_call_within_cooldown_window_suppressed():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(
        bot_token="token",
        admin_telegram_id=123,
        throttle_seconds=60.0,
    )

    with patch("aiohttp.ClientSession", return_value=session_cm):
        first_send = await notifier.notify("First alert", category="flapping")
        second_send = await notifier.notify("Second alert", category="flapping")

    assert first_send is True
    assert second_send is False
    assert session.post.call_count == 1


@pytest.mark.asyncio
async def test_throttling_call_after_cooldown_expires_succeeds():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(
        bot_token="token",
        admin_telegram_id=123,
        throttle_seconds=30.0,
    )

    mock_monotonic_time = 100.0

    def fake_monotonic():
        return mock_monotonic_time

    with patch("aiohttp.ClientSession", return_value=session_cm), patch(
        "time.monotonic", side_effect=fake_monotonic
    ):
        first_send = await notifier.notify("Alert 1", category="service")
        assert first_send is True

        mock_monotonic_time = 110.0  # +10s, still in cooldown (< 30s)
        suppressed_send = await notifier.notify("Alert 2", category="service")
        assert suppressed_send is False

        mock_monotonic_time = 135.0  # +35s from first (> 30s), cooldown expired
        second_send = await notifier.notify("Alert 3", category="service")
        assert second_send is True

    assert session.post.call_count == 2


@pytest.mark.asyncio
async def test_force_flag_bypasses_throttle():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(
        bot_token="token",
        admin_telegram_id=123,
        throttle_seconds=60.0,
    )

    with patch("aiohttp.ClientSession", return_value=session_cm):
        res1 = await notifier.notify("Alert 1", category="critical")
        res2 = await notifier.notify("Urgent alert", category="critical", force=True)

    assert res1 is True
    assert res2 is True
    assert session.post.call_count == 2


@pytest.mark.asyncio
async def test_different_categories_have_independent_throttle_timers():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(
        bot_token="token",
        admin_telegram_id=123,
        throttle_seconds=60.0,
    )

    with patch("aiohttp.ClientSession", return_value=session_cm):
        res_cat1_a = await notifier.notify("Cat 1 msg 1", category="category_a")
        res_cat2_a = await notifier.notify("Cat 2 msg 1", category="category_b")
        res_cat1_b = await notifier.notify("Cat 1 msg 2", category="category_a")
        res_cat2_b = await notifier.notify("Cat 2 msg 2", category="category_b")

    assert res_cat1_a is True
    assert res_cat2_a is True
    assert res_cat1_b is False
    assert res_cat2_b is False
    assert session.post.call_count == 2


@pytest.mark.asyncio
async def test_notify_exception_formats_exception_info_correctly():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(bot_token="token", admin_telegram_id=123)

    exc = ValueError("Invalid provider payload")

    with patch("aiohttp.ClientSession", return_value=session_cm):
        result = await notifier.notify_exception(exc)

    assert result is True
    call_kwargs = session.post.call_args[1]
    payload_text = call_kwargs["json"]["text"]
    assert "⚠️ کسمگز — error" in payload_text
    assert "ValueError: Invalid provider payload" in payload_text


@pytest.mark.asyncio
async def test_notify_exception_includes_context_string_when_provided():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(bot_token="token", admin_telegram_id=123)

    exc = RuntimeError("Worker thread crashed")

    with patch("aiohttp.ClientSession", return_value=session_cm):
        result = await notifier.notify_exception(
            exc, category="worker", context="chat_id=12345 task=summarize", force=True
        )

    assert result is True
    call_kwargs = session.post.call_args[1]
    payload_text = call_kwargs["json"]["text"]
    assert "⚠️ کسمگز — worker" in payload_text
    assert "Context: chat_id=12345 task=summarize\nValueError" not in payload_text
    assert "Context: chat_id=12345 task=summarize\nRuntimeError: Worker thread crashed" in payload_text


@pytest.mark.asyncio
async def test_message_truncation_for_very_long_messages():
    session, _, session_cm = _build_mock_session(200)
    notifier = AdminNotifier(bot_token="token", admin_telegram_id=123)

    long_body = "A" * (_MAX_TEXT + 500)

    with patch("aiohttp.ClientSession", return_value=session_cm):
        result = await notifier.notify(long_body, category="overflow")

    assert result is True
    call_kwargs = session.post.call_args[1]
    payload_text = call_kwargs["json"]["text"]
    expected_header = "⚠️ کسمگز — overflow\n\n"
    assert payload_text.startswith(expected_header)
    assert payload_text == expected_header + ("A" * _MAX_TEXT)


@pytest.mark.asyncio
async def test_http_non_200_is_caught_and_logged(caplog):
    session, response, session_cm = _build_mock_session(502, "Bad Gateway from Cloudflare")
    notifier = AdminNotifier(bot_token="token", admin_telegram_id=123)

    with caplog.at_level(logging.WARNING), patch("aiohttp.ClientSession", return_value=session_cm):
        result = await notifier.notify("Some error occurred")

    assert result is False
    assert any("admin notification failed" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_http_exception_during_send_is_caught_and_logged(caplog):
    notifier = AdminNotifier(bot_token="token", admin_telegram_id=123)

    with caplog.at_level(logging.WARNING), patch(
        "aiohttp.ClientSession", side_effect=OSError("Network unreachable")
    ):
        result = await notifier.notify("Some critical crash")

    assert result is False
    assert any("admin notification error: Network unreachable" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_proxy_url_configures_proxy_connector():
    pytest.importorskip("aiohttp_socks")
    session, _, session_cm = _build_mock_session(200)
    proxy_url = "socks5://127.0.0.1:9050"
    notifier = AdminNotifier(
        bot_token="token",
        admin_telegram_id=123,
        proxy_url=proxy_url,
    )

    mock_connector = MagicMock()
    with patch(
        "aiohttp_socks.ProxyConnector.from_url", return_value=mock_connector
    ) as mock_from_url, patch(
        "aiohttp.ClientSession", return_value=session_cm
    ) as mock_session_cls:
        result = await notifier.notify("Test alert with proxy")

    assert result is True
    mock_from_url.assert_called_once_with(proxy_url)
    mock_session_cls.assert_called_once()
    call_kwargs = mock_session_cls.call_args[1]
    assert call_kwargs["connector"] == mock_connector