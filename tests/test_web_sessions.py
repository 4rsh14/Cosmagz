"""web_sessions repository: create/get/touch/delete/expiry."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.database.base import session_scope, utcnow
from app.database.repositories.bundle import Repositories


async def _make_user(sessionmaker, tg_id: int = 1001):
    async with session_scope(sessionmaker) as session:
        user, _ = await Repositories(session).users.get_or_create(tg_id, username="web")
        return user.id


async def _create(sessionmaker, user_id: int, token_hash: str, *, expires_in: timedelta = timedelta(days=30)):
    async with session_scope(sessionmaker) as session:
        row = await Repositories(session).web_sessions.create(
            user_id=user_id,
            token_hash=token_hash,
            csrf_token="csrf-token",
            expires_at=utcnow() + expires_in,
            user_agent="pytest-agent",
        )
        return row.id


async def test_create_and_get_roundtrip(db):
    user_id = await _make_user(db)
    row_id = await _create(db, user_id, "a" * 64)
    async with db() as session:
        row = await Repositories(session).web_sessions.get_by_hash("a" * 64)
        assert row is not None
        assert row.id == row_id
        assert row.user_id == user_id
        assert row.csrf_token == "csrf-token"
        assert row.user_agent == "pytest-agent"


async def test_wrong_hash_returns_none(db):
    user_id = await _make_user(db)
    await _create(db, user_id, "b" * 64)
    async with db() as session:
        assert await Repositories(session).web_sessions.get_by_hash("c" * 64) is None


async def test_token_hash_unique(db):
    user_id = await _make_user(db)
    await _create(db, user_id, "d" * 64)
    with pytest.raises(Exception):
        await _create(db, user_id, "d" * 64)


async def test_touch_updates_last_seen(db):
    user_id = await _make_user(db)
    row_id = await _create(db, user_id, "e" * 64)
    old = utcnow() - timedelta(hours=3)
    async with session_scope(db) as session:
        await Repositories(session).web_sessions.touch(row_id, now=old)
    async with session_scope(db) as session:
        await Repositories(session).web_sessions.touch(row_id)
    async with db() as session:
        row = await Repositories(session).web_sessions.get_by_hash("e" * 64)
        assert row.last_seen_at > old


async def test_delete_revokes(db):
    user_id = await _make_user(db)
    row_id = await _create(db, user_id, "f" * 64)
    async with session_scope(db) as session:
        assert await Repositories(session).web_sessions.delete(row_id) is True
    async with db() as session:
        assert await Repositories(session).web_sessions.get_by_hash("f" * 64) is None


async def test_delete_expired_only_removes_expired(db):
    user_id = await _make_user(db)
    await _create(db, user_id, "1" * 64, expires_in=timedelta(days=-1))
    await _create(db, user_id, "2" * 64, expires_in=timedelta(days=-2))
    await _create(db, user_id, "3" * 64, expires_in=timedelta(days=5))
    async with session_scope(db) as session:
        removed = await Repositories(session).web_sessions.delete_expired(batch_size=10)
    assert removed == 2
    async with db() as session:
        assert await Repositories(session).web_sessions.get_by_hash("3" * 64) is not None
        assert await Repositories(session).web_sessions.get_by_hash("1" * 64) is None


async def test_cascade_delete_with_user(db):
    user_id = await _make_user(db, tg_id=2002)
    await _create(db, user_id, "9" * 64)
    async with session_scope(db) as session:
        from app.database.models import User

        user = await session.get(User, user_id)
        await session.delete(user)
    async with db() as session:
        assert await Repositories(session).web_sessions.get_by_hash("9" * 64) is None
