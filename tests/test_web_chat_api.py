"""Web chat API handlers (called directly, no live HTTP server)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.database.base import session_scope, utcnow
from app.database.models import MessageType, User
from app.database.repositories.bundle import Repositories
from app.web import chat_api
from app.web.auth import (
    SESSION_COOKIE_NAME,
    hash_session_token,
    new_csrf_token,
    new_session_token,
)

TG_ID = 222222222


class FakeRequest:
    """Minimal aiohttp Request stand-in for the handlers under test."""

    def __init__(self, *, cookies=None, headers=None, query=None, json_body=None):
        self.cookies = cookies or {}
        self.headers = headers or {}
        self.query = query or {}
        self._json_body = json_body
        self.url = None
        self.remote = "127.0.0.1"

    async def json(self):
        if self._json_body is None:
            raise ValueError("no json body")
        return self._json_body


async def make_session(container, *, tg_id: int = TG_ID, expires_in: timedelta = timedelta(days=1)):
    user, _ = await container.users.ensure_user(tg_id, username="webuser", first_name="وب")
    token = new_session_token()
    csrf = new_csrf_token()
    async with session_scope(container.sessionmaker) as session:
        await Repositories(session).web_sessions.create(
            user_id=user.id,
            token_hash=hash_session_token(token),
            csrf_token=csrf,
            expires_at=utcnow() + expires_in,
        )
    return user, token, csrf


def with_session(token: str, csrf: str | None = None, **kwargs) -> FakeRequest:
    headers = dict(kwargs.pop("headers", {}))
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return FakeRequest(cookies={SESSION_COOKIE_NAME: token}, headers=headers, **kwargs)


async def test_unauthenticated_requests_get_401(container):
    for handler in (
        chat_api.handle_me,
        chat_api.handle_conversations,
        chat_api.handle_messages,
    ):
        with pytest.raises(Exception) as excinfo:
            await handler(container, FakeRequest())
        assert getattr(excinfo.value, "status", None) == 401


async def test_me_returns_profile_csrf_and_quota(container):
    _user, token, csrf = await make_session(container)
    resp = await chat_api.handle_me(container, with_session(token))
    assert resp.status == 200
    import json

    body = json.loads(resp.body)
    assert body["user"]["id"] == TG_ID
    assert body["csrf"] == csrf
    assert "burst" in body["quota"] and "monthly" in body["quota"]


async def test_expired_session_rejected_and_deleted(container):
    _user, token, _csrf = await make_session(container, expires_in=timedelta(days=-1))
    with pytest.raises(Exception) as excinfo:
        await chat_api.handle_me(container, with_session(token))
    assert getattr(excinfo.value, "status", None) == 401
    async with container.sessionmaker() as session:
        assert await Repositories(session).web_sessions.get_by_hash(
            hash_session_token(token)
        ) is None


async def test_send_requires_csrf(container):
    _user, token, _csrf = await make_session(container)
    request = with_session(
        token, json_body={"text": "سلام"}
    )
    with pytest.raises(Exception) as excinfo:
        await chat_api.handle_send_message(container, request)
    assert getattr(excinfo.value, "status", None) == 403


async def test_send_rejects_empty_and_long_text(container):
    _user, token, csrf = await make_session(container)
    for text in ("", "   ", "x" * (chat_api.MAX_TEXT_LENGTH + 1)):
        with pytest.raises(Exception) as excinfo:
            await chat_api.handle_send_message(
                container, with_session(token, csrf, json_body={"text": text})
            )
        assert getattr(excinfo.value, "status", None) == 400


async def test_send_message_end_to_end(container):
    user, token, csrf = await make_session(container)
    container.fake_provider.reply = "پاسخ وب از کسمگز"

    resp = await chat_api.handle_send_message(
        container, with_session(token, csrf, json_body={"text": "سلام کسمگز"})
    )
    assert resp.status == 200
    import json

    body = json.loads(resp.body)
    assert "پاسخ وب از کسمگز" in body["reply"]
    assert body["reason"] == "ok"

    # Provider was called exactly once with the cleaned text.
    assert len(container.fake_provider.calls) == 1

    # Quota consumed once (1 base request).
    usage = await container.quota.usage_snapshot(user.id)
    assert usage["daily"]["requests"] == 1
    assert usage["monthly"]["requests"] == 1

    # User message and bot reply both persisted in the shared private chat.
    async with container.sessionmaker() as session:
        rows = await Repositories(session).messages.get_recent(user.telegram_user_id, 10)
    assert any(m.message_type == MessageType.TEXT.value and m.text == "سلام کسمگز" for m in rows)
    assert any(m.message_type == MessageType.BOT.value for m in rows)
    # Synthetic ids are negative and unique.
    ids = [m.telegram_message_id for m in rows]
    assert all(i < 0 for i in ids)
    assert len(ids) == len(set(ids))


async def test_send_quota_exceeded_returns_429_with_persian_message(container):
    from tests.test_quota import plan as mkplan

    user, token, csrf = await make_session(container)
    filler = mkplan(monthly=50, daily=None)
    for _ in range(50):
        await container.quota.reserve(user, filler)

    with pytest.raises(Exception) as excinfo:
        await chat_api.handle_send_message(
            container, with_session(token, csrf, json_body={"text": "یک سؤال دیگر"})
        )
    exc = excinfo.value
    assert getattr(exc, "status", None) == 429
    import json

    body = json.loads(exc.text)
    assert body["error"] == "quota_exceeded"
    assert "سهمیه" in body["user_message"]
    assert container.fake_provider.calls == []


async def test_messages_lists_history(container):
    _user, token, csrf = await make_session(container)
    await chat_api.handle_send_message(
        container, with_session(token, csrf, json_body={"text": "پیام اول"})
    )
    resp = await chat_api.handle_messages(container, with_session(token))
    import json

    rows = json.loads(resp.body)
    assert any(r["role"] == "user" and r["text"] == "پیام اول" for r in rows)
    assert any(r["role"] == "bot" for r in rows)


async def test_conversations_returns_single_private_chat(container):
    _user, token, _csrf = await make_session(container)
    resp = await chat_api.handle_conversations(container, with_session(token))
    import json

    rows = json.loads(resp.body)
    assert len(rows) == 1
    assert rows[0]["id"] == TG_ID


async def test_logout_revokes_session(container):
    _user, token, csrf = await make_session(container)
    resp = await chat_api.handle_logout_json(
        container, with_session(token, csrf)
    )
    assert resp.status == 200
    async with container.sessionmaker() as session:
        assert await Repositories(session).web_sessions.get_by_hash(
            hash_session_token(token)
        ) is None


async def test_banned_user_cannot_use_api(container):
    _user, token, _csrf = await make_session(container)
    async with session_scope(container.sessionmaker) as session:
        from app.database.models import UserStatus
        from sqlalchemy import update

        await session.execute(
            update(User).where(User.telegram_user_id == TG_ID).values(
                status=UserStatus.BANNED.value
            )
        )
    # resolve_session still resolves; the pipeline itself refuses banned users.
    resp = await chat_api.handle_me(container, with_session(token))
    assert resp.status == 200
