"""Scheduled tasks persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base import utcnow
from app.database.models.scheduled_task import ScheduledTask


class ScheduledTaskRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, task_id: int) -> ScheduledTask | None:
        return await self.session.get(ScheduledTask, task_id)

    async def create(
        self,
        *,
        telegram_user_id: int,
        chat_id: int,
        title: str,
        prompt: str,
        next_run_at: datetime,
        interval_minutes: int = 360,
        cron_expression: str | None = None,
        include_last_response: bool = False,
        message_thread_id: int | None = None,
        max_runs: int | None = None,
    ) -> ScheduledTask:
        task = ScheduledTask(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
            title=title.strip(),
            prompt=prompt.strip(),
            interval_minutes=max(15, interval_minutes),
            cron_expression=cron_expression,
            include_last_response=include_last_response,
            status="active",
            next_run_at=next_run_at,
            max_runs=max_runs,
        )
        self.session.add(task)
        await self.session.flush()
        return task

    async def list_by_user(
        self,
        telegram_user_id: int,
        *,
        chat_id: int | None = None,
        status: str | None = None,
    ) -> list[ScheduledTask]:
        stmt = select(ScheduledTask).where(ScheduledTask.telegram_user_id == telegram_user_id)
        if chat_id is not None:
            stmt = stmt.where(ScheduledTask.chat_id == chat_id)
        if status is not None:
            stmt = stmt.where(ScheduledTask.status == status)
        stmt = stmt.order_by(ScheduledTask.created_at.desc())
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def count_active_by_user(self, telegram_user_id: int) -> int:
        stmt = (
            select(func.count(ScheduledTask.id))
            .where(
                ScheduledTask.telegram_user_id == telegram_user_id,
                ScheduledTask.status == "active",
            )
        )
        result = await self.session.execute(stmt)
        return int(result.scalar_one_or_none() or 0)

    async def get_due_tasks(self, now: datetime, limit: int = 50) -> list[ScheduledTask]:
        stmt = (
            select(ScheduledTask)
            .where(
                ScheduledTask.status == "active",
                ScheduledTask.next_run_at <= now,
            )
            .order_by(ScheduledTask.next_run_at.asc())
            .limit(limit)
        )
        result = await self.session.scalars(stmt)
        return list(result.all())

    async def record_run_success(
        self,
        task_id: int,
        *,
        next_run_at: datetime | None,
        is_completed: bool = False,
        last_response: str | None = None,
    ) -> None:
        new_status = "completed" if is_completed else "active"
        values: dict[str, Any] = {
            "last_run_at": utcnow(),
            "last_status": "success",
            "last_error": None,
            "consecutive_failures": 0,
            "run_count": ScheduledTask.run_count + 1,
            "status": new_status,
            "updated_at": utcnow(),
        }
        if next_run_at is not None:
            values["next_run_at"] = next_run_at
        if last_response is not None:
            values["last_response"] = last_response

        stmt = (
            update(ScheduledTask)
            .where(ScheduledTask.id == task_id)
            .values(**values)
        )
        await self.session.execute(stmt)

    async def record_run_failure(
        self,
        task_id: int,
        *,
        error: str,
        next_run_at: datetime | None,
        auto_cancel: bool = False,
    ) -> None:
        values: dict[str, Any] = {
            "last_run_at": utcnow(),
            "last_status": "failed",
            "last_error": error[:500],
            "consecutive_failures": ScheduledTask.consecutive_failures + 1,
            "updated_at": utcnow(),
        }
        if auto_cancel:
            values["status"] = "cancelled"
        if next_run_at is not None:
            values["next_run_at"] = next_run_at

        stmt = (
            update(ScheduledTask)
            .where(ScheduledTask.id == task_id)
            .values(**values)
        )
        await self.session.execute(stmt)

    async def update_status(
        self,
        task_id: int,
        status: str,
        *,
        telegram_user_id: int | None = None,
    ) -> bool:
        stmt = update(ScheduledTask).where(ScheduledTask.id == task_id)
        if telegram_user_id is not None:
            stmt = stmt.where(ScheduledTask.telegram_user_id == telegram_user_id)
        stmt = stmt.values(status=status, updated_at=utcnow())
        res = await self.session.execute(stmt)
        return bool(res.rowcount and res.rowcount > 0)

    async def set_include_last_response(
        self,
        task_id: int,
        enabled: bool,
        *,
        telegram_user_id: int | None = None,
    ) -> bool:
        stmt = update(ScheduledTask).where(ScheduledTask.id == task_id)
        if telegram_user_id is not None:
            stmt = stmt.where(ScheduledTask.telegram_user_id == telegram_user_id)
        stmt = stmt.values(include_last_response=enabled, updated_at=utcnow())
        res = await self.session.execute(stmt)
        return bool(res.rowcount and res.rowcount > 0)

    async def prune_terminal_older_than(
        self, cutoff: datetime, batch_size: int = 500
    ) -> int:
        """Delete old completed/cancelled tasks in one bounded batch.

        Only terminal states are pruned; active/paused tasks are never
        touched. ``updated_at`` is the retention clock (last activity).
        """
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        subquery = (
            select(ScheduledTask.id)
            .where(
                ScheduledTask.status.in_(["completed", "cancelled"]),
                ScheduledTask.updated_at < cutoff,
            )
            .order_by(ScheduledTask.id)
            .limit(batch_size)
            .subquery()
        )
        stmt = delete(ScheduledTask).where(
            ScheduledTask.id.in_(select(subquery.c.id))
        )
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)

    async def delete(
        self,
        task_id: int,
        *,
        telegram_user_id: int | None = None,
    ) -> bool:
        stmt = delete(ScheduledTask).where(ScheduledTask.id == task_id)
        if telegram_user_id is not None:
            stmt = stmt.where(ScheduledTask.telegram_user_id == telegram_user_id)
        res = await self.session.execute(stmt)
        return bool(res.rowcount and res.rowcount > 0)
