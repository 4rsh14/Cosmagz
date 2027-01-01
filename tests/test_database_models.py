"""Tests for modernized SQLAlchemy 2.1 declarative models."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import get_args, get_origin, get_type_hints

import pytest
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.orm import Mapped

import app.database.models as models_module
from app.database.base import Base, make_async_engine, make_sessionmaker, session_scope, utcnow
from app.database.models import (
    AdminAction,
    Group,
    Memory,
    MemoryScope,
    MemorySource,
    Message,
    MessageType,
    RequestLog,
    ScheduledTask,
    SubscriptionTier,
    UsageRecord,
    User,
    UserStatus,
)


def test_models_clean_export():
    """Verify that all models and enums are cleanly exported in __init__.py."""
    expected = {
        "AdminAction",
        "Group",
        "Memory",
        "MemoryScope",
        "MemorySource",
        "Message",
        "MessageType",
        "RequestLog",
        "ScheduledTask",
        "SubscriptionTier",
        "UsageRecord",
        "User",
        "UserStatus",
        "WebSession",
    }
    assert set(models_module.__all__) == expected
    for name in expected:
        assert hasattr(models_module, name)


def test_model_type_annotations():
    """Verify all declarative fields use explicit Mapped[T] types."""
    model_classes = [
        User,
        Group,
        Message,
        Memory,
        UsageRecord,
        ScheduledTask,
        AdminAction,
        RequestLog,
    ]

    for model_cls in model_classes:
        hints = get_type_hints(model_cls)
        raw_hints = model_cls.__annotations__
        for col_name, type_hint in hints.items():
            if col_name.startswith("_"):
                continue
            assert get_origin(type_hint) is Mapped, (
                f"{model_cls.__name__}.{col_name} is not Mapped[...]: {type_hint}"
            )
            inner_arg = get_args(type_hint)[0]
            # Must not be raw object or untyped dict
            assert inner_arg is not object, (
                f"{model_cls.__name__}.{col_name} has untyped Mapped[object]"
            )
            assert inner_arg is not dict, (
                f"{model_cls.__name__}.{col_name} has untyped Mapped[dict] instead of Mapped[dict[str, Any]]"
            )
            raw_hint = raw_hints[col_name]
            assert "Mapped[" in str(raw_hint), f"{model_cls.__name__}.{col_name} raw hint is {raw_hint}"


def test_table_args_and_naming_conventions():
    """Verify constraints and indices follow naming conventions."""
    # Message constraints and indices
    msg_table = Message.__table__
    constraint_names = {c.name for c in msg_table.constraints if c.name}
    assert "uq_messages_chat_tg_message" in constraint_names
    index_names = {idx.name for idx in msg_table.indexes}
    assert "ix_messages_chat_id_id" in index_names
    assert "ix_messages_chat_id" in index_names

    # Memory table
    mem_table = Memory.__table__
    mem_indices = {idx.name for idx in mem_table.indexes}
    assert "ix_memories_scope_owner_active" in mem_indices

    # Usage table
    usage_table = UsageRecord.__table__
    usage_constraints = {c.name for c in usage_table.constraints if c.name}
    assert "uq_usage_user_period" in usage_constraints
    usage_indices = {idx.name for idx in usage_table.indexes}
    assert "ix_usage_user_period" in usage_indices

    # ScheduledTask table
    task_table = ScheduledTask.__table__
    task_indices = {idx.name for idx in task_table.indexes}
    assert "ix_scheduled_tasks_status_next_run" in task_indices
    assert "ix_scheduled_tasks_user_chat" in task_indices

    # RequestLog table
    log_table = RequestLog.__table__
    log_indices = {idx.name for idx in log_table.indexes}
    assert "ix_request_logs_created_at" in log_indices


@pytest.mark.asyncio
async def test_full_roundtrip_all_models(tmp_path: Path):
    """Test full async CRUD roundtrip for every modernized model."""
    db_file = tmp_path / "models_test.db"
    engine = make_async_engine(f"sqlite+aiosqlite:///{db_file}")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sessionmaker = make_sessionmaker(engine)

    now = datetime(2026, 10, 25, 12, 0, 0, tzinfo=timezone.utc)

    try:
        async with session_scope(sessionmaker) as session:
            # 1. User
            user = User(
                telegram_user_id=111222333,
                username="alice",
                first_name="Alice",
                last_name="Smith",
                subscription_tier=SubscriptionTier.PLUS.value,
                subscription_expires_at=now,
                status=UserStatus.ACTIVE.value,
                settings={"language": "fa", "notifications": True},
            )
            session.add(user)
            await session.flush()

            # 2. Group
            group = Group(
                telegram_chat_id=-100987654321,
                title="AI Dev Group",
                type="supergroup",
                settings={"welcome": True},
                context_limit=40,
                bot_enabled=True,
            )
            session.add(group)
            await session.flush()

            # 3. Message
            msg = Message(
                chat_id=group.telegram_chat_id,
                telegram_message_id=42,
                telegram_user_id=user.telegram_user_id,
                username=user.username,
                display_name=user.first_name,
                text="Hello AI!",
                message_type=MessageType.TEXT.value,
                meta={"tokens": 5},
            )
            session.add(msg)

            # 4. Memory
            mem = Memory(
                scope=MemoryScope.USER.value,
                owner_id=user.telegram_user_id,
                content="Loves Python 3.14 and SQLAlchemy 2.1",
                memory_key="preferences",
                importance=0.9,
                source=MemorySource.USER.value,
                active=True,
            )
            session.add(mem)

            # 5. UsageRecord
            usage = UsageRecord(
                user_id=user.id,
                period_type="daily",
                period_key="2026-10-25",
                requests=10,
                tokens_in=500,
                tokens_out=250,
                total_tokens=750,
            )
            session.add(usage)

            # 6. ScheduledTask
            task = ScheduledTask(
                telegram_user_id=user.telegram_user_id,
                chat_id=group.telegram_chat_id,
                title="Daily Briefing",
                prompt="Summarize morning tech news",
                interval_minutes=1440,
                status="active",
                next_run_at=now,
                last_response="Yesterday summary",
                include_last_response=True,
            )
            session.add(task)

            # 7. AdminAction
            action = AdminAction(
                admin_telegram_id=999999,
                target_user_id=user.telegram_user_id,
                action="SET_TIER",
                previous_value="FREE",
                new_value="PLUS",
                details={"reason": "Promotion"},
            )
            session.add(action)

            # 8. RequestLog
            log = RequestLog(
                request_id="req-uuid-42",
                user_telegram_id=user.telegram_user_id,
                chat_id=group.telegram_chat_id,
                provider="anthropic",
                model="claude-3-5-sonnet",
                latency_ms=450,
                tokens_in=100,
                tokens_out=50,
                success=True,
            )
            session.add(log)

        # Verification in a separate session
        async with sessionmaker() as session:
            # Verify User
            u = (await session.execute(select(User).where(User.telegram_user_id == 111222333))).scalar_one()
            assert u.username == "alice"
            assert u.subscription_tier == "PLUS"
            assert u.settings == {"language": "fa", "notifications": True}
            assert isinstance(u.created_at, datetime)
            assert u.created_at.tzinfo == timezone.utc
            assert u.subscription_expires_at == now
            assert "<User id=" in repr(u)

            # Verify Group
            g = (await session.execute(select(Group).where(Group.telegram_chat_id == -100987654321))).scalar_one()
            assert g.title == "AI Dev Group"
            assert g.context_limit == 40
            assert g.bot_enabled is True
            assert "<Group id=" in repr(g)

            # Verify Message
            m = (await session.execute(select(Message).where(Message.telegram_message_id == 42))).scalar_one()
            assert m.text == "Hello AI!"
            assert m.meta == {"tokens": 5}
            assert "<Message chat=" in repr(m)

            # Verify Memory
            mem_db = (await session.execute(select(Memory).where(Memory.memory_key == "preferences"))).scalar_one()
            assert mem_db.importance == 0.9
            assert mem_db.scope == "USER"
            assert "<Memory scope=" in repr(mem_db)

            # Verify UsageRecord
            ur = (await session.execute(select(UsageRecord).where(UsageRecord.user_id == u.id))).scalar_one()
            assert ur.total_tokens == 750
            assert "<UsageRecord id=" in repr(ur)

            # Verify ScheduledTask
            st = (await session.execute(select(ScheduledTask).where(ScheduledTask.title == "Daily Briefing"))).scalar_one()
            assert st.interval_minutes == 1440
            assert st.include_last_response is True
            assert st.last_response == "Yesterday summary"
            assert "<ScheduledTask id=" in repr(st)

            # Verify AdminAction
            aa = (await session.execute(select(AdminAction).where(AdminAction.action == "SET_TIER"))).scalar_one()
            assert aa.new_value == "PLUS"
            assert aa.details == {"reason": "Promotion"}
            assert "<AdminAction admin=" in repr(aa)

            # Verify RequestLog
            rl = (await session.execute(select(RequestLog).where(RequestLog.request_id == "req-uuid-42"))).scalar_one()
            assert rl.latency_ms == 450
            assert rl.provider == "anthropic"
            assert "<RequestLog id=" in repr(rl)
    finally:
        await engine.dispose()
