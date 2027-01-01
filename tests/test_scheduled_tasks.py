"""Tests for Scheduled Tasks & Cron Service."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from app.database.base import session_scope, utcnow
from app.database.models import User
from app.database.repositories.bundle import Repositories
from app.scheduler.service import SchedulerService, format_interval_text, format_iran_datetime
from app.tools.base import ToolResult
from app.tools.scheduled_tasks import ManageScheduledTasksTool


async def make_test_user(db, tg_id: int = 123456) -> User:
    async with session_scope(db) as session:
        repos = Repositories(session)
        user, _ = await repos.users.get_or_create(
            tg_id, username="testuser", first_name="Test"
        )
        return user


# ---------------------------------------------------------------------------
# 1. Repository Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scheduled_task_repository_crud(db):
    user = await make_test_user(db, 999111)

    async with session_scope(db) as session:
        repos = Repositories(session)
        now = utcnow()
        task = await repos.scheduled_tasks.create(
            telegram_user_id=user.telegram_user_id,
            chat_id=123,
            title="اخبار روز",
            prompt="اخبار روز را بگو",
            next_run_at=now,
            interval_minutes=360,
        )
        assert task.id is not None
        assert task.status == "active"
        assert task.interval_minutes == 360
        task_id = task.id

    async with session_scope(db) as session:
        repos = Repositories(session)
        fetched = await repos.scheduled_tasks.get(task_id)
        assert fetched is not None
        assert fetched.title == "اخبار روز"

        count = await repos.scheduled_tasks.count_active_by_user(user.telegram_user_id)
        assert count == 1

        # Record success
        next_run = now + timedelta(hours=6)
        await repos.scheduled_tasks.record_run_success(task_id, next_run_at=next_run)

    async with session_scope(db) as session:
        repos = Repositories(session)
        updated = await repos.scheduled_tasks.get(task_id)
        assert updated.run_count == 1
        assert updated.last_status == "success"

        # Update status
        await repos.scheduled_tasks.update_status(task_id, "paused")
        paused = await repos.scheduled_tasks.get(task_id)
        assert paused.status == "paused"

        # Delete
        deleted = await repos.scheduled_tasks.delete(task_id)
        assert deleted is True

        deleted_again = await repos.scheduled_tasks.get(task_id)
        assert deleted_again is None


@pytest.mark.asyncio
async def test_scheduled_task_due_query(db):
    user = await make_test_user(db, 999222)
    now = utcnow()

    async with session_scope(db) as session:
        repos = Repositories(session)
        # 1. Due task (past)
        await repos.scheduled_tasks.create(
            telegram_user_id=user.telegram_user_id,
            chat_id=10,
            title="تسک فوری",
            prompt="تست",
            next_run_at=now - timedelta(minutes=5),
            interval_minutes=60,
        )
        # 2. Future task
        await repos.scheduled_tasks.create(
            telegram_user_id=user.telegram_user_id,
            chat_id=10,
            title="تسک آینده",
            prompt="تست",
            next_run_at=now + timedelta(hours=2),
            interval_minutes=60,
        )

        due = await repos.scheduled_tasks.get_due_tasks(now)
        assert len(due) == 1
        assert due[0].title == "تسک فوری"


# ---------------------------------------------------------------------------
# 2. Scheduler Service Logic & Execution
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scheduler_service_validation(container):
    user = await make_test_user(container.sessionmaker, 888001)
    scheduler = container.scheduler

    # Minimum interval enforcement (passed 5 mins -> clamped to 15 mins)
    task = await scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="تست بازه",
        prompt="سلام",
        interval_minutes=5,
    )
    assert task.interval_minutes == 15

    # Empty prompt rejection
    with pytest.raises(ValueError, match="نمی‌تواند خالی باشد"):
        await scheduler.schedule_task(
            telegram_user_id=user.telegram_user_id,
            chat_id=user.telegram_user_id,
            title="تست",
            prompt="   ",
        )


@pytest.mark.asyncio
async def test_scheduler_service_execution(container):
    user = await make_test_user(container.sessionmaker, 888002)
    scheduler = container.scheduler

    mock_bot = AsyncMock()
    container.runtime.bot = mock_bot

    task = await scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="اخبار تکنولوژی",
        prompt="آخرین اخبار تکنولوژی را بگو",
        interval_minutes=60,
        start_now=True,
    )

    # Force tick execution
    ran = await scheduler.tick()
    assert ran == 1

    # Verify bot.send_message was invoked with the formatted header
    assert mock_bot.send_message.called
    sent_text = mock_bot.send_message.call_args.kwargs["text"]
    assert "فعالیت زمان‌بندی‌شده" in sent_text
    assert "اخبار تکنولوژی" in sent_text

    # Verify task state in database
    t = await scheduler.get_task(task.id)
    assert t.run_count == 1
    assert t.last_status == "success"
    assert t.next_run_at > utcnow()


@pytest.mark.asyncio
async def test_scheduler_auto_cancel_on_forbidden(container):
    user = await make_test_user(container.sessionmaker, 888003)
    scheduler = container.scheduler

    mock_bot = AsyncMock()
    mock_bot.send_message.side_effect = TelegramForbiddenError(
        method="sendMessage", message="Forbidden: bot was blocked by the user"
    )
    container.runtime.bot = mock_bot

    task = await scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="تسک مسدود",
        prompt="تست",
        interval_minutes=60,
        start_now=True,
    )

    success = await scheduler.execute_task(task)
    assert success is False

    # Task should be auto-cancelled
    t = await scheduler.get_task(task.id)
    assert t.status == "cancelled"
    assert "دسترسی ربات مسدود است" in (t.last_error or "")


# ---------------------------------------------------------------------------
# 3. AI Tool: ManageScheduledTasksTool
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_manage_scheduled_tasks_tool(container):
    user = await make_test_user(container.sessionmaker, 888004)
    tool = container.tools.get("manage_scheduled_tasks")
    assert tool is not None

    # 1. Action: create with interval_hours=6
    res = await tool.execute(
        arguments={
            "action": "create",
            "title": "اخبار ۶ ساعته",
            "prompt": "اخبار مهم جهان",
            "interval_hours": 6,
        },
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res.success is True
    assert "فعالیت زمان‌بندی‌شده با موفقیت ایجاد و فعال شد" in res.content
    task_id = res.metadata["task_id"]

    # 2. Action: list
    res_list = await tool.execute(
        arguments={"action": "list"},
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res_list.success is True
    assert "اخبار ۶ ساعته" in res_list.content
    assert f"#{task_id}" in res_list.content

    # 3. Action: toggle
    res_toggle = await tool.execute(
        arguments={"action": "toggle", "task_id": task_id},
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res_toggle.success is True
    assert "متوقف شد" in res_toggle.content

    # 4. Action: delete
    res_del = await tool.execute(
        arguments={"action": "delete", "task_id": task_id},
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res_del.success is True
    assert "با موفقیت لغو و حذف شد" in res_del.content


# ---------------------------------------------------------------------------
# 4. Telegram Commands (/tasks, /deltask, /runtask)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_telegram_tasks_commands(container):
    from aiogram.filters import CommandObject
    from app.bot.handlers.public import cmd_deltask, cmd_runtask, cmd_tasks

    user = await make_test_user(container.sessionmaker, 888005)
    mock_msg = AsyncMock()
    mock_msg.from_user.id = user.telegram_user_id
    mock_msg.chat.id = user.telegram_user_id

    # 1. /tasks when empty
    await cmd_tasks(mock_msg, container)
    assert "هیچ فعالیت دوره‌ای یا زمان‌بندی‌شده‌ای" in mock_msg.answer.call_args[0][0]

    # Create task
    task = await container.scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="تسک تستی دستورات",
        prompt="گزارش روزانه",
        interval_minutes=120,
    )

    # 2. /tasks with task
    await cmd_tasks(mock_msg, container)
    tasks_reply = mock_msg.answer.call_args[0][0]
    assert "تسک تستی دستورات" in tasks_reply
    assert f"/deltask {task.id}" in tasks_reply

    # 3. /deltask
    cmd_obj = CommandObject(prefix="/", command="deltask", args=str(task.id))
    await cmd_deltask(mock_msg, cmd_obj, container)
    del_reply = mock_msg.answer.call_args[0][0]
    assert f"#{task.id} با موفقیت لغو و حذف شد" in del_reply

    # Verify deleted
    t = await container.scheduler.get_task(task.id)
    assert t is None


# ---------------------------------------------------------------------------
# 5. Daily Time Scheduling & Fast Retry Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scheduler_daily_time_scheduling(container):
    from app.scheduler.service import calculate_next_daily_run, parse_daily_time

    # 1. Test parser
    assert parse_daily_time("09:00") == (9, 0)
    assert parse_daily_time("9:30") == (9, 30)
    assert parse_daily_time("۹:۴۵") == (9, 45)  # Persian digits
    assert parse_daily_time("14") == (14, 0)
    assert parse_daily_time("invalid") is None

    # 2. Test calculate_next_daily_run
    fixed_now_utc = datetime(2026, 10, 18, 5, 0, 0, tzinfo=timezone.utc)
    # 5:00 UTC = 8:30 Iran time (UTC+3:30). Target 09:00 is in 30 minutes!
    next_run = calculate_next_daily_run("09:00", now=fixed_now_utc)
    # Expected: 2026-10-18 05:30:00 UTC (9:00 Iran time)
    assert next_run == datetime(2026, 10, 18, 5, 30, 0, tzinfo=timezone.utc)

    # 3. Schedule task with daily_time="09:00"
    user = await make_test_user(container.sessionmaker, 888006)
    task = await container.scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="اخبار صبحگاهی",
        prompt="اخبار روزانه صبح",
        daily_time="09:00",
    )
    assert task.cron_expression == "daily:09:00"
    assert task.interval_minutes == 1440
    int_str = format_interval_text(task.interval_minutes, task.cron_expression)
    assert "هر روز ساعت 09:00" in int_str


@pytest.mark.asyncio
async def test_scheduler_fast_retry_on_failure(container):
    user = await make_test_user(container.sessionmaker, 888007)
    scheduler = container.scheduler

    mock_bot = AsyncMock()
    container.runtime.bot = mock_bot

    task = await scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="تسک با خطای موقت",
        prompt="ارسال اطلاعات",
        interval_minutes=360,
        start_now=True,
    )

    # Simulate AI failure on first execution
    with patch.object(container.ai, "complete", side_effect=RuntimeError("temporary provider timeout")):
        success = await scheduler.execute_task(task)
        assert success is False

    # Verify task was NOT pushed by 6 hours, but scheduled for fast retry in ~1 minute!
    t_after_fail = await scheduler.get_task(task.id)
    assert t_after_fail.consecutive_failures == 1
    assert t_after_fail.status == "active"
    time_diff = (t_after_fail.next_run_at.replace(tzinfo=timezone.utc) - utcnow()).total_seconds()
    # Should be around 60 seconds (1 minute), definitely < 120 seconds!
    assert 40 <= time_diff <= 80

    # Simulate recovery on second attempt
    success_recovery = await scheduler.execute_task(t_after_fail)
    assert success_recovery is True

    t_recovered = await scheduler.get_task(task.id)
    assert t_recovered.consecutive_failures == 0
    assert t_recovered.run_count == 1
    assert t_recovered.last_status == "success"


@pytest.mark.asyncio
async def test_scheduler_title_formatting(container):
    tool = container.tools.get("manage_scheduled_tasks")
    user = await make_test_user(container.sessionmaker, 888008)

    # Very long title should cleanly truncate with ...
    long_title = "گزارش جامع و کامل از بازارهای مالی جهانی و ارزهای دیجیتال و نرخ طلا و سکه در بازار تهران امروز"
    res = await tool.execute(
        arguments={
            "action": "create",
            "title": long_title,
            "prompt": "اخبار بازارها",
            "daily_time": "09:00",
        },
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res.success is True
    task_id = res.metadata["task_id"]
    task = await container.scheduler.get_task(task_id)
    assert len(task.title) <= 100
    assert task.title.endswith("...")


# ---------------------------------------------------------------------------
# 6. Previous Response Context & Continuity Tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scheduler_previous_response_context_injection(container):
    user = await make_test_user(container.sessionmaker, 888009)
    scheduler = container.scheduler

    mock_bot = AsyncMock()
    container.runtime.bot = mock_bot

    task = await scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="اخبار تکنولوژی با حافظه",
        prompt="اخبار روز تکنولوژی رو بگو",
        interval_minutes=360,
        include_last_response=True,
    )

    # First run without last_response
    with patch.object(container.ai, "complete") as mock_complete:
        from app.ai.providers.base import GenerationResult
        mock_complete.return_value = GenerationResult(
            content="پاسخ دوره اول: پایتون ۳.۱۵ منتشر شد.",
            provider="fake",
            model="fake",
            tokens_in=50,
            tokens_out=30,
            latency_ms=100,
        )
        ok = await scheduler.execute_task(task)
        assert ok is True

        # First run: only system + user message
        msgs = mock_complete.call_args.kwargs["messages"]
        assert len(msgs) == 2
        assert msgs[0].role == "system"
        assert msgs[1].role == "user"

    # Verify last_response was saved in database
    t1 = await scheduler.get_task(task.id)
    assert t1.last_response == "پاسخ دوره اول: پایتون ۳.۱۵ منتشر شد."

    # Second run with last_response present
    with patch.object(container.ai, "complete") as mock_complete:
        mock_complete.return_value = GenerationResult(
            content="پاسخ دوره دوم: اوبونتو ۲۶.۱۰ هم منتشر شد.",
            provider="fake",
            model="fake",
            tokens_in=80,
            tokens_out=40,
            latency_ms=100,
        )
        ok2 = await scheduler.execute_task(t1)
        assert ok2 is True

        # Second run: must contain system, user(prompt), assistant(prev_content), user(delta instructions)
        msgs2 = mock_complete.call_args.kwargs["messages"]
        assert len(msgs2) == 4
        assert msgs2[0].role == "system"
        assert msgs2[1].role == "user"
        assert msgs2[2].role == "assistant"
        assert "پاسخ دوره اول: پایتون ۳.۱۵ منتشر شد." in msgs2[2].content
        assert msgs2[3].role == "user"
        assert "پاسخ و گزارش دوره‌ی قبلی تو" in msgs2[3].content
        assert "از تکرار مجدد و بازگویی اخباری که در دوره‌ی قبلی اعلام کردی اکیداً خودداری کن" in msgs2[3].content

    # Verify last_response was updated to round 2
    t2 = await scheduler.get_task(task.id)
    assert t2.last_response == "پاسخ دوره دوم: اوبونتو ۲۶.۱۰ هم منتشر شد."


@pytest.mark.asyncio
async def test_tool_context_mode_auto_detection_and_toggle(container):
    tool = container.tools.get("manage_scheduled_tasks")
    user = await make_test_user(container.sessionmaker, 888010)

    # 1. Auto-detection via Persian keyword "سری قبل یادت باشه"
    res = await tool.execute(
        arguments={
            "action": "create",
            "title": "اخبار با پیگیری",
            "prompt": "اخبار هوش مصنوعی، حواست باشه سری قبل چی گفتی تکراری نده",
            "interval_hours": 6,
        },
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res.success is True
    task_id = res.metadata["task_id"]
    t = await container.scheduler.get_task(task_id)
    assert t.include_last_response is True

    # 2. Toggle via tool action "context_mode"
    res_toggle = await tool.execute(
        arguments={"action": "context_mode", "task_id": task_id},
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res_toggle.success is True
    assert "غیرفعال شد" in res_toggle.content
    t_off = await container.scheduler.get_task(task_id)
    assert t_off.include_last_response is False

    # 3. Toggle back
    res_toggle_on = await tool.execute(
        arguments={"action": "context_mode", "task_id": task_id},
        user_telegram_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
    )
    assert res_toggle_on.success is True
    assert "فعال شد 🔄" in res_toggle_on.content
    t_on = await container.scheduler.get_task(task_id)
    assert t_on.include_last_response is True


@pytest.mark.asyncio
async def test_telegram_cmd_task_context(container):
    from aiogram.filters import CommandObject
    from app.bot.handlers.public import cmd_task_context

    user = await make_test_user(container.sessionmaker, 888011)
    task = await container.scheduler.schedule_task(
        telegram_user_id=user.telegram_user_id,
        chat_id=user.telegram_user_id,
        title="تسک آزمایشی دستور کانتکست",
        prompt="ارسال وضعیت سرور",
        interval_minutes=180,
        include_last_response=False,
    )

    mock_msg = AsyncMock()
    mock_msg.from_user.id = user.telegram_user_id
    mock_msg.chat.id = user.telegram_user_id

    # Toggle ON via /taskcontext
    cmd_obj = CommandObject(prefix="/", command="taskcontext", args=str(task.id))
    await cmd_task_context(mock_msg, cmd_obj, container)
    reply = mock_msg.answer.call_args[0][0]
    assert "فعال شد 🔄" in reply

    t_on = await container.scheduler.get_task(task.id)
    assert t_on.include_last_response is True

    # Toggle OFF via /taskcontext
    await cmd_task_context(mock_msg, cmd_obj, container)
    reply_off = mock_msg.answer.call_args[0][0]
    assert "غیرفعال شد" in reply_off

    t_off = await container.scheduler.get_task(task.id)
    assert t_off.include_last_response is False


