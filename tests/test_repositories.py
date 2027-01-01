"""Comprehensive tests for modernized repositories using SQLAlchemy 2.1."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app.database.base import Base, make_async_engine, make_sessionmaker, session_scope
from app.database.models import SubscriptionTier, UserStatus
from app.database.repositories.bundle import Repositories


@pytest.mark.asyncio
async def test_all_repositories(tmp_path: Path):
    """Test full operations on all 8 repositories."""
    db_file = tmp_path / "repos_all.db"
    engine = make_async_engine(f"sqlite+aiosqlite:///{db_file}")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sessionmaker = make_sessionmaker(engine)

    try:
        async with session_scope(sessionmaker) as session:
            repos = Repositories(session)

            # 1. Users Repository
            user, created = await repos.users.get_or_create(
                telegram_user_id=12345,
                username="bob",
                first_name="Bob",
            )
            assert created is True
            assert user.telegram_user_id == 12345

            # Idempotent get_or_create with update
            user_again, created_again = await repos.users.get_or_create(
                telegram_user_id=12345,
                first_name="Bobby",
            )
            assert created_again is False
            assert user_again.first_name == "Bobby"

            by_tg = await repos.users.get_by_telegram_id(12345)
            assert by_tg is not None
            assert by_tg.id == user.id

            await repos.users.set_tier(user.id, SubscriptionTier.ULTRA.value)
            await repos.users.set_status(user.id, UserStatus.ACTIVE.value)
            now = datetime.now(timezone.utc)
            await repos.users.set_subscription(user.id, SubscriptionTier.ULTRA.value, now)
            await repos.users.touch_last_seen(user.id)
            await repos.users.update_settings(user.id, {"beta_access": True})

            count_u = await repos.users.count_all()
            assert count_u == 1
            tiers = await repos.users.count_by_tier()
            assert tiers.get("ULTRA") == 1

            # 2. Groups Repository
            group, grp_created = await repos.groups.upsert(
                -100555,
                title="Super Dev Chat",
                type="supergroup",
            )
            assert grp_created is True
            assert group.telegram_chat_id == -100555

            by_chat = await repos.groups.get_by_chat_id(-100555)
            assert by_chat is not None
            assert by_chat.id == group.id

            await repos.groups.set_enabled(group.id, True)
            await repos.groups.set_context_limit(group.id, 60)
            await repos.groups.update_settings(group.id, {"slow_mode": False})
            assert await repos.groups.count_all() == 1
            type_counts = await repos.groups.count_by_type()
            assert type_counts.get("supergroup") == 1
            chats = await repos.groups.list_chats(limit=10)
            assert len(chats) == 1

            # 3. Messages Repository
            m1 = await repos.messages.add(
                chat_id=-100555,
                telegram_message_id=101,
                telegram_user_id=12345,
                username="bob",
                text="Message One",
            )
            assert m1 is not None
            assert m1.telegram_message_id == 101

            m2 = await repos.messages.add(
                chat_id=-100555,
                telegram_message_id=102,
                telegram_user_id=12345,
                username="bob",
                text="Message Two",
            )
            assert m2 is not None

            # Duplicate should be silently ignored (returns None)
            m_dup = await repos.messages.add(
                chat_id=-100555,
                telegram_message_id=101,
                text="Duplicate",
            )
            assert m_dup is None

            recent = await repos.messages.get_recent(-100555, limit=5)
            assert len(recent) == 2
            assert recent[0].telegram_message_id == 101
            assert recent[1].telegram_message_id == 102

            by_tg_ids = await repos.messages.get_by_telegram_ids(-100555, [101, 102])
            assert len(by_tg_ids) == 2

            user_msgs = await repos.messages.get_recent_by_user(-100555, 12345, limit=5)
            assert len(user_msgs) == 2

            assert await repos.messages.count_all() == 2

            # Prune
            pruned = await repos.messages.prune_keep_latest(-100555, keep=1)
            assert pruned == 1
            deleted = await repos.messages.delete_by_telegram_ids(-100555, [102])
            assert deleted == 1
            assert await repos.messages.count_all() == 0

            # 4. Memories Repository
            mem = await repos.memories.create(
                scope="USER",
                owner_id=user.id,
                content="Likes FastAPI and async Python",
                memory_key="code_pref",
                importance=0.85,
            )
            assert mem.id is not None
            mem_lookup = await repos.memories.get_by_id(mem.id)
            assert mem_lookup is not None

            active_list = await repos.memories.list_active("USER", user.id)
            assert len(active_list) == 1

            upd_mem = await repos.memories.update_content(mem.id, content="Likes FastAPI, Litestar, and async Python")
            assert upd_mem is not None
            assert "Litestar" in upd_mem.content

            assert await repos.memories.count_active("USER", user.id) == 1
            scope_counts = await repos.memories.count_all_by_scope()
            assert scope_counts.get("USER") == 1

            assert await repos.memories.soft_delete(mem.id) is True
            assert await repos.memories.count_active("USER", user.id) == 0

            # 5. Usage Repository
            ok = await repos.usage.try_consume(user.id, "daily", "2026-10-25", limit=5)
            assert ok is True
            await repos.usage.consume_additional(user.id, "daily", "2026-10-25", amount=2)
            await repos.usage.refund(user.id, "daily", "2026-10-25", amount=1)
            await repos.usage.add_token_row(user.id, "daily", "2026-10-25", tokens_in=50, tokens_out=25)

            rec = await repos.usage.get_usage(user.id, "daily", "2026-10-25")
            assert rec is not None
            assert rec.requests == 2
            assert rec.tokens_in == 50
            assert rec.tokens_out == 25
            assert rec.total_tokens == 75

            totals = await repos.usage.totals("daily")
            assert totals["requests"] == 2
            assert totals["total_tokens"] == 75

            top = await repos.usage.top_users_by_requests(limit=5, period_type="daily")
            assert len(top) == 1
            assert top[0] == (user.id, 2)

            assert await repos.usage.reset_all_for_user(user.id) is True
            rec_after = await repos.usage.get_usage(user.id, "daily", "2026-10-25")
            assert rec_after is not None
            assert rec_after.requests == 0
            assert rec_after.total_tokens == 0

            # 6. Scheduled Tasks Repository
            task = await repos.scheduled_tasks.create(
                telegram_user_id=12345,
                chat_id=-100555,
                title="Status ping",
                prompt="Check service uptime",
                next_run_at=datetime.now(timezone.utc),
            )
            assert task.id is not None
            t_get = await repos.scheduled_tasks.get(task.id)
            assert t_get is not None
            assert t_get.title == "Status ping"

            user_tasks = await repos.scheduled_tasks.list_by_user(12345)
            assert len(user_tasks) == 1
            assert await repos.scheduled_tasks.count_active_by_user(12345) == 1

            due = await repos.scheduled_tasks.get_due_tasks(datetime.now(timezone.utc))
            assert len(due) == 1

            await repos.scheduled_tasks.record_run_success(
                task.id,
                next_run_at=datetime.now(timezone.utc),
                last_response="All systems green",
            )
            await repos.scheduled_tasks.record_run_failure(
                task.id,
                error="Timeout connecting to external service",
                next_run_at=None,
            )
            assert await repos.scheduled_tasks.update_status(task.id, "paused", telegram_user_id=12345) is True
            assert await repos.scheduled_tasks.set_include_last_response(task.id, True, telegram_user_id=12345) is True
            assert await repos.scheduled_tasks.delete(task.id, telegram_user_id=12345) is True

            # 7. Audit Repository
            audit_entry = await repos.audit.record(
                admin_telegram_id=999,
                action="UPDATE_CONFIG",
                target_user_id=user.id,
                previous_value="old_val",
                new_value="new_val",
                details={"scope": "global"},
            )
            assert audit_entry.id is not None
            recent_audit = await repos.audit.list_recent(limit=5)
            assert len(recent_audit) == 1
            assert recent_audit[0].action == "UPDATE_CONFIG"

            # 8. Request Logs Repository
            rlog = await repos.request_logs.record(
                request_id="req-test-999",
                user_telegram_id=12345,
                chat_id=-100555,
                provider="gemini",
                model="gemini-1.5-pro",
                latency_ms=180,
                tokens_in=300,
                tokens_out=150,
                success=True,
            )
            assert rlog.id is not None
            counts = await repos.request_logs.counts()
            assert counts["total"] == 1
            assert counts["successful"] == 1
            assert counts["failed"] == 0

            lstats = await repos.request_logs.latency_stats()
            assert lstats["avg_ms"] == 180.0

            breakdown = await repos.request_logs.model_breakdown(limit=5)
            assert len(breakdown) == 1
            assert breakdown[0]["provider"] == "gemini"
    finally:
        await engine.dispose()
