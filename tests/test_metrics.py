"""Tests for MetricsService snapshots."""

import pytest
from app.services.metrics import MetricsService
from app.database.models import User, Group, Message, RequestLog, MessageType, UsageRecord


@pytest.mark.asyncio
async def test_metrics_snapshots(db):
    metrics = MetricsService(db)
    
    # Empty snapshot
    snap = await metrics.snapshot()
    assert snap["total_users"] == 0
    assert snap["total_groups"] == 0
    assert snap["messages_processed"] == 0
    assert snap["ai_requests"] == 0
    assert snap["total_tokens"] == 0

    # Seed data
    async with db() as session:
        u1 = User(telegram_user_id=1001, username="alice", first_name="Alice", subscription_tier="PRO")
        u2 = User(telegram_user_id=1002, username="bob", first_name="Bob", subscription_tier="FREE")
        session.add_all([u1, u2])
        await session.flush()

        g1 = Group(telegram_chat_id=-1001, title="Test Group", type="supergroup")
        session.add(g1)
        m1 = Message(
            chat_id=-1001,
            telegram_message_id=1,
            telegram_user_id=1001,
            text="hello",
            message_type=MessageType.TEXT.value,
        )
        session.add(m1)
        r1 = RequestLog(
            request_id="req-1",
            user_telegram_id=1001,
            chat_id=-1001,
            provider="local",
            model="gpt-4o-mini",
            tokens_in=10,
            tokens_out=20,
            success=True,
        )
        r2 = RequestLog(
            request_id="req-2",
            user_telegram_id=1002,
            chat_id=-1001,
            provider="local",
            model="gpt-4o-mini",
            tokens_in=5,
            tokens_out=0,
            success=False,
            error="timeout",
        )
        session.add_all([r1, r2])

        u_rec = UsageRecord(
            user_id=u1.id,
            period_type="monthly",
            period_key="2026-08",
            requests=1,
            tokens_in=10,
            tokens_out=20,
            total_tokens=30,
        )
        session.add(u_rec)
        await session.commit()

    full_snap = await metrics.full_snapshot()
    assert full_snap["total_users"] == 2
    assert full_snap["total_groups"] == 1
    assert full_snap["messages_processed"] == 1
    assert full_snap["ai_requests"] == 2
    assert full_snap["successful_requests"] == 1
    assert full_snap["failed_requests"] == 1
    assert full_snap["total_tokens"] == 30
    assert full_snap["usage_by_plan"]["PRO"] == 1
    assert full_snap["usage_by_plan"]["FREE"] == 1

    # Verify top users and groups
    assert len(full_snap["top_active_users"]) >= 1
    top_user = full_snap["top_active_users"][0]
    assert top_user["telegram_user_id"] == 1001
    assert "Alice" in top_user["display_name"]
    assert top_user["requests"] == 1

    assert len(full_snap["top_active_groups"]) >= 1
    top_group = full_snap["top_active_groups"][0]
    assert top_group["chat_id"] == -1001
    assert top_group["title"] == "Test Group"
    assert top_group["requests"] == 2
