"""Tests verifying modern stack compliance:
- SQLAlchemy 2.1+ async engine, sessionmaker, session_scope, and 2.0-style queries
- Alembic 1.20+ async migrations with aiosqlite 0.22+
- HTTPX 0.28+ async client, timeout configuration, and mock transport
- Pydantic 2.13+ / pydantic-settings 2.16+ / python-dotenv 1.2+ configuration validation
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings, load_dotenv_if_present
from app.database.base import Base, make_async_engine, make_sessionmaker, session_scope
from app.database.models import User, UserStatus, SubscriptionTier
from app.main import run_migrations


@pytest.mark.asyncio
async def test_sqlalchemy_21_engine_and_sqlite_pragmas(tmp_path: Path):
    """Test SQLAlchemy 2.1 async engine with aiosqlite and WAL/busy_timeout pragmas."""
    db_file = tmp_path / "pragmas.db"
    engine = make_async_engine(f"sqlite+aiosqlite:///{db_file}")

    try:
        async with engine.connect() as conn:
            # Query pragmas
            journal = await conn.scalar(text("PRAGMA journal_mode"))
            busy = await conn.scalar(text("PRAGMA busy_timeout"))
            sync = await conn.scalar(text("PRAGMA synchronous"))
            foreign_keys = await conn.scalar(text("PRAGMA foreign_keys"))

            assert journal.lower() == "wal"
            assert int(busy) == 60000
            # synchronous NORMAL is 1 in SQLite
            assert int(sync) in (1, 2)
            assert int(foreign_keys) == 1
    finally:
        await engine.dispose()


def test_utc_datetime_type_attributes():
    """Verify UTCDateTime TypeDecorator uses SQLAlchemy 2.1 conventions."""
    from datetime import datetime
    from app.database.types import UTCDateTime

    t = UTCDateTime()
    assert t.cache_ok is True
    assert t.python_type is datetime


@pytest.mark.asyncio
async def test_sqlalchemy_21_session_scope_commit_and_rollback(tmp_path: Path):
    """Verify modern SQLAlchemy 2.1 async sessionmaker and transactional session_scope."""
    db_file = tmp_path / "session_scope.db"
    engine = make_async_engine(f"sqlite+aiosqlite:///{db_file}")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sessionmaker = make_sessionmaker(engine)

    try:
        # 1. Successful commit
        async with session_scope(sessionmaker) as session:
            user = User(
                telegram_user_id=987654321,
                username="modern_user",
                first_name="Modern",
                subscription_tier=SubscriptionTier.PRO.value,
                status=UserStatus.ACTIVE.value,
            )
            session.add(user)

        # Verify saved via modern select() and scalars()
        async with sessionmaker() as session:
            stmt = select(User).where(User.telegram_user_id == 987654321)
            result = await session.execute(stmt)
            saved_user = result.scalar_one_or_none()
            assert saved_user is not None
            assert saved_user.username == "modern_user"
            assert saved_user.subscription_tier == "PRO"

        # 2. Rollback on exception
        with pytest.raises(RuntimeError, match="Simulated failure"):
            async with session_scope(sessionmaker) as session:
                user_fail = User(
                    telegram_user_id=123456789,
                    username="rollback_user",
                )
                session.add(user_fail)
                raise RuntimeError("Simulated failure")

        # Verify rollback worked
        async with sessionmaker() as session:
            stmt = select(User).where(User.telegram_user_id == 123456789)
            result = await session.execute(stmt)
            assert result.scalar_one_or_none() is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_alembic_120_async_migrations_execution(tmp_path: Path, monkeypatch):
    """Verify Alembic 1.20+ async migrations run cleanly against a fresh aiosqlite database."""
    db_file = tmp_path / "alembic_fresh.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    settings = SimpleNamespace(database_url=db_url)

    # Migrations are explicit now (AUTO_MIGRATE opt-in); enable for this test.
    monkeypatch.setenv("AUTO_MIGRATE", "1")
    await run_migrations(settings)

    # Inspect the migrated database using SQLAlchemy 2.1
    engine = make_async_engine(db_url)
    try:
        async with engine.connect() as conn:
            # alembic_version table must exist
            version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert version is not None
            # f3b4c5d6e7a8 is the latest migration revision
            assert version == "f3b4c5d6e7a8"

            # Check that scheduled_tasks table exists and has last_response column
            res = await conn.execute(text("PRAGMA table_info(scheduled_tasks)"))
            cols = [row[1] for row in res.fetchall()]
            assert "last_response" in cols
            assert "include_last_response" in cols

            # Check that users table exists and has subscription_expires_at
            res_users = await conn.execute(text("PRAGMA table_info(users)"))
            cols_users = [row[1] for row in res_users.fetchall()]
            assert "subscription_expires_at" in cols_users
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_httpx_028_async_client_patterns():
    """Verify modern HTTPX 0.28+ async client features (MockTransport, Timeout, status handling)."""
    async def mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json", "X-Custom-Header": "httpx-0.28"},
                json={
                    "choices": [{"message": {"role": "assistant", "content": "Modern HTTPX 0.28"}}]
                },
            )
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("Timeout triggered", request=request)
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(mock_handler)
    timeout = httpx.Timeout(5.0, connect=2.0)

    async with httpx.AsyncClient(transport=transport, timeout=timeout, base_url="https://api.fake.local") as client:
        # Successful request
        resp = await client.post("/v1/chat/completions", json={"prompt": "hello"})
        assert resp.status_code == 200
        assert resp.headers["X-Custom-Header"] == "httpx-0.28"
        data = resp.json()
        assert data["choices"][0]["message"]["content"] == "Modern HTTPX 0.28"

        # Timeout handling
        with pytest.raises(httpx.TimeoutException):
            await client.get("/timeout")

        # 404 response
        resp_404 = await client.get("/nonexistent")
        assert resp_404.status_code == 404


def test_pydantic_213_settings_and_dotenv_modern_patterns(tmp_path: Path):
    """Verify Pydantic 2.13+ model validation and python-dotenv 1.2+ loader."""
    custom_env = tmp_path / "test_modern.env"
    custom_env.write_text(
        "TELEGRAM_BOT_TOKEN=999999:TEST_MODERN_TOKEN\n"
        "DATABASE_URL=sqlite+aiosqlite:///./data/modern.db\n"
        "LLM_TIMEOUT_SECONDS=12.5\n",
        encoding="utf-8",
    )

    loaded = load_dotenv_if_present(custom_env, override=True)
    assert loaded is True

    settings = Settings(_env_file=str(custom_env))
    assert settings.telegram_bot_token == "999999:TEST_MODERN_TOKEN"
    assert settings.database_url == "sqlite+aiosqlite:///./data/modern.db"
    assert settings.llm_timeout_seconds == 12.5

    # Test Pydantic v2 model_dump and model_validate
    dumped = settings.model_dump()
    assert dumped["telegram_bot_token"] == "999999:TEST_MODERN_TOKEN"
    assert dumped["llm_timeout_seconds"] == 12.5

    re_validated = Settings.model_validate(dumped)
    assert re_validated.telegram_bot_token == settings.telegram_bot_token
    assert re_validated.llm_timeout_seconds == settings.llm_timeout_seconds


@pytest.mark.asyncio
async def test_modernized_repositories_patterns(tmp_path: Path):
    """Exercise modernized SQLAlchemy 2.1 query and execution patterns on all repositories."""
    from datetime import datetime, timezone
    from app.database.repositories.bundle import Repositories

    db_file = tmp_path / "repos_modern.db"
    engine = make_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sessionmaker = make_sessionmaker(engine)
    async with session_scope(sessionmaker) as session:
        repos = Repositories(session)

        # 1. Users
        user, created = await repos.users.get_or_create(telegram_user_id=123, username="testuser")
        assert created is True
        assert user.telegram_user_id == 123
        user2, created2 = await repos.users.get_or_create(telegram_user_id=123, username="testuser_updated")
        assert created2 is False
        assert user2.username == "testuser_updated"

        by_id = await repos.users.get_by_id(user.id)
        assert by_id is not None
        assert by_id.id == user.id

        await repos.users.set_tier(user.id, "PRO")
        await repos.users.set_status(user.id, "ACTIVE")
        await repos.users.touch_last_seen(user.id)
        await repos.users.update_settings(user.id, {"theme": "dark"})
        await repos.users.set_subscription(user.id, "PRO", datetime.now(timezone.utc))

        assert await repos.users.count_all() == 1
        assert await repos.users.count_active_since(datetime(2020, 1, 1, tzinfo=timezone.utc)) == 1
        tier_counts = await repos.users.count_by_tier()
        assert tier_counts.get("PRO") == 1

        # 2. Groups
        grp, grp_created = await repos.groups.upsert(-1001, title="Test Group", type="supergroup")
        assert grp_created is True
        assert grp.telegram_chat_id == -1001
        grp_lookup = await repos.groups.get_by_id(grp.id)
        assert grp_lookup is not None
        assert grp_lookup.id == grp.id
        await repos.groups.set_enabled(grp.id, False)
        assert await repos.groups.enable_all() == 1
        await repos.groups.set_context_limit(grp.id, 50)
        await repos.groups.update_settings(grp.id, {"lang": "en"})
        assert await repos.groups.count_all() == 1
        type_counts = await repos.groups.count_by_type()
        assert type_counts.get("supergroup") == 1
        chats = await repos.groups.list_chats(limit=10)
        assert len(chats) == 1

        # 3. Messages
        msg = await repos.messages.add(-1001, 1, text="Hello 1", telegram_user_id=123)
        assert msg is not None
        assert msg.text == "Hello 1"
        # Duplicate should return None due to on_conflict_do_nothing
        dup_msg = await repos.messages.add(-1001, 1, text="Hello 1 Dup")
        assert dup_msg is None

        msg2 = await repos.messages.add(-1001, 2, text="Hello 2", telegram_user_id=123)
        assert msg2 is not None

        recent = await repos.messages.get_recent(-1001, limit=10)
        assert len(recent) == 2
        assert recent[0].telegram_message_id == 1
        assert recent[1].telegram_message_id == 2

        by_ids = await repos.messages.get_by_telegram_ids(-1001, [1, 2])
        assert len(by_ids) == 2

        recent_user = await repos.messages.get_recent_by_user(-1001, 123, limit=10)
        assert len(recent_user) == 2

        assert await repos.messages.count_all() == 2
        assert await repos.messages.count_since(datetime(2020, 1, 1, tzinfo=timezone.utc)) == 2

        # Prune keep latest 1
        pruned = await repos.messages.prune_keep_latest(-1001, keep=1)
        assert pruned == 1
        # Delete by ids
        deleted = await repos.messages.delete_by_telegram_ids(-1001, [2])
        assert deleted == 1
        assert await repos.messages.prune_all_chats(keep_per_chat=10) == 0

        # 4. Memories
        mem = await repos.memories.create("USER", user.id, "Likes dark chocolate", importance=0.8)
        assert mem is not None
        active_mems = await repos.memories.list_active("USER", user.id)
        assert len(active_mems) == 1
        assert active_mems[0].content == "Likes dark chocolate"

        updated_mem = await repos.memories.update_content(mem.id, content="Likes 85% chocolate")
        assert updated_mem is not None
        assert updated_mem.content == "Likes 85% chocolate"

        assert await repos.memories.count_active("USER", user.id) == 1
        mem_counts = await repos.memories.count_all_by_scope()
        assert mem_counts.get("USER") == 1

        soft_del_ok = await repos.memories.soft_delete(mem.id)
        assert soft_del_ok is True
        assert await repos.memories.count_active("USER", user.id) == 0

        # Memory delete_all
        mem2 = await repos.memories.create("USER", user.id, "Second memory")
        del_count = await repos.memories.delete_all("USER", user.id)
        assert del_count == 1

        # 5. Usage
        assert await repos.usage.try_consume(user.id, "monthly", "2026-10", limit=10) is True
        await repos.usage.consume_additional(user.id, "monthly", "2026-10", amount=2)
        await repos.usage.refund(user.id, "monthly", "2026-10", amount=1)
        await repos.usage.add_token_row(user.id, "monthly", "2026-10", 100, 50)

        usage = await repos.usage.get_usage(user.id, "monthly", "2026-10")
        assert usage is not None
        assert usage.requests == 2
        assert usage.tokens_in == 100
        assert usage.tokens_out == 50
        assert usage.total_tokens == 150

        totals = await repos.usage.totals("monthly")
        assert totals["requests"] == 2
        assert totals["total_tokens"] == 150

        top = await repos.usage.top_users_by_requests(limit=5, period_type="monthly")
        assert len(top) == 1
        assert top[0] == (user.id, 2)

        reset_ok = await repos.usage.reset_all_for_user(user.id)
        assert reset_ok is True

        # 6. Scheduled Tasks
        task = await repos.scheduled_tasks.create(
            telegram_user_id=123,
            chat_id=-1001,
            title="Morning reminder",
            prompt="Good morning!",
            next_run_at=datetime.now(timezone.utc),
        )
        assert task is not None
        task_lookup = await repos.scheduled_tasks.get(task.id)
        assert task_lookup is not None
        assert task_lookup.id == task.id

        tasks = await repos.scheduled_tasks.list_by_user(123)
        assert len(tasks) == 1

        assert await repos.scheduled_tasks.count_active_by_user(123) == 1

        due = await repos.scheduled_tasks.get_due_tasks(datetime.now(timezone.utc))
        assert len(due) == 1

        await repos.scheduled_tasks.record_run_success(task.id, next_run_at=datetime.now(timezone.utc), last_response="Done")
        await repos.scheduled_tasks.record_run_failure(task.id, error="Rate limited", next_run_at=None)
        assert await repos.scheduled_tasks.update_status(task.id, "active", telegram_user_id=123) is True
        assert await repos.scheduled_tasks.set_include_last_response(task.id, True, telegram_user_id=123) is True
        assert await repos.scheduled_tasks.delete(task.id, telegram_user_id=123) is True

        # 7. Audit
        admin_act = await repos.audit.record(
            admin_telegram_id=999,
            action="BAN_USER",
            target_user_id=user.id,
            previous_value="ACTIVE",
            new_value="BANNED",
            details={"reason": "Spam"},
        )
        assert admin_act is not None
        recent_audit = await repos.audit.list_recent(limit=5)
        assert len(recent_audit) == 1
        assert recent_audit[0].action == "BAN_USER"

        # 8. Request Logs
        log = await repos.request_logs.record(
            request_id="req-test-123",
            user_telegram_id=123,
            chat_id=-1001,
            provider="openai",
            model="gpt-4o",
            latency_ms=250,
            tokens_in=50,
            tokens_out=20,
            success=True,
        )
        assert log is not None
        counts = await repos.request_logs.counts()
        assert counts["total"] == 1
        assert counts["successful"] == 1
        assert counts["failed"] == 0

        lstats = await repos.request_logs.latency_stats()
        assert lstats["avg_ms"] == 250.0
        assert lstats["max_ms"] == 250
        assert lstats["min_ms"] == 250

        breakdown = await repos.request_logs.model_breakdown(limit=5)
        assert len(breakdown) == 1
        assert breakdown[0]["provider"] == "openai"
        assert breakdown[0]["model"] == "gpt-4o"
        assert breakdown[0]["requests"] == 1

