"""Autonomous tool for managing user scheduled tasks and recurring cron jobs."""

from __future__ import annotations

from typing import Any

from app.database.models.scheduled_task import ScheduledTask
from app.scheduler.service import format_interval_text, format_iran_datetime
from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger("app.tools.scheduled_tasks")


class ManageScheduledTasksTool(Tool):
    """Tool exposing background task scheduling and management to the LLM."""

    def __init__(self, scheduler_service: Any) -> None:
        self._scheduler = scheduler_service

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="manage_scheduled_tasks",
            description=(
                "Manage periodic scheduled tasks and cron jobs for users. "
                "Use when the user asks the bot to do something at recurring intervals or set a timer/reminder "
                "(e.g. 'هر ۶ ساعت اخبار جهان بفرست', 'هر ۲ ساعت قیمت بیت‌کوین رو بده', 'هر روز وضعیت آب و هوا رو بفرست'), "
                "or when they want to list, pause, or cancel their scheduled tasks. "
                "Actions: 'create', 'list', 'delete', 'toggle'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "list", "delete", "toggle", "context_mode"],
                        "description": "The action: 'create' new scheduled task, 'list' current tasks, 'delete' a task, 'toggle' (pause/resume), or 'context_mode' (toggle including previous run in context).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Short descriptive title for the task (e.g. 'اخبار جهان هر ۶ ساعت' or 'وضعیت آب‌وهوا هر روز ساعت ۹'). Can be up to 100 characters.",
                    },
                    "prompt": {
                        "type": "string",
                        "description": "The prompt or instruction that the bot will execute periodically (e.g. 'مهم‌ترین اخبار موثق جهان در ۶ ساعت گذشته را به صورت خلاصه و دسته‌بندی‌شده گزارش کن').",
                    },
                    "daily_time": {
                        "type": "string",
                        "description": "Specific daily time in HH:MM format (Iran time UTC+3:30), e.g. '09:00' (every day at 9 AM), '14:30', '21:00'. If set, the task runs every day at this exact hour.",
                    },
                    "interval_minutes": {
                        "type": "integer",
                        "description": "Interval in minutes between runs (minimum 15, default 360 for 6 hours). Common values: 60 (1 hour), 120 (2 hours), 360 (6 hours), 720 (12 hours), 1440 (24 hours/daily).",
                    },
                    "interval_hours": {
                        "type": "number",
                        "description": "Interval in hours (alternative to interval_minutes, e.g. 6 for 6 hours, 2 for 2 hours, 24 for 1 day).",
                    },
                    "include_last_run": {
                        "type": "boolean",
                        "description": "If true, the bot will include the output of the previous execution in context during subsequent runs, allowing it to avoid repeating old news or compare changes with the previous run. Set to true whenever the user asks for continuity or to remember/compare with the previous run.",
                    },
                    "task_id": {
                        "type": "integer",
                        "description": "Task ID to delete or toggle (required for delete and toggle).",
                    },
                    "max_runs": {
                        "type": "integer",
                        "description": "Optional max number of runs (set to 1 for a single delayed reminder, or omit for indefinite recurring).",
                    },
                    "run_immediately": {
                        "type": "boolean",
                        "description": "If true, also triggers an immediate execution right after scheduling (default false).",
                    },
                },
                "required": ["action"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        if user_telegram_id is None:
            return ToolResult(success=False, content="شناسه کاربری مشخص نیست.")

        action = (arguments.get("action") or "").strip().lower()
        target_chat_id = chat_id or user_telegram_id
        thread_id = (metadata or {}).get("message_thread_id")

        if action == "create":
            prompt = (arguments.get("prompt") or "").strip()
            if not prompt:
                return ToolResult(
                    success=False,
                    content="پارامتر 'prompt' (دستوری که ربات باید دوره‌ای انجام دهد) الزامی است.",
                )

            # Determine interval in minutes or daily time
            daily_time = (arguments.get("daily_time") or "").strip() or None
            interval_hours = arguments.get("interval_hours")
            interval_mins = arguments.get("interval_minutes")
            if interval_hours is not None:
                try:
                    interval_mins = int(float(interval_hours) * 60)
                except (ValueError, TypeError):
                    interval_mins = 360
            elif interval_mins is not None:
                try:
                    interval_mins = int(interval_mins)
                except (ValueError, TypeError):
                    interval_mins = 360
            else:
                interval_mins = 360

            # Title handling: if title <= 55 chars keep complete; if longer, cleanly cut at word boundary and add "..."
            raw_title = (arguments.get("title") or "").strip()
            if raw_title:
                if len(raw_title) > 55:
                    cut = raw_title[:52].rsplit(" ", 1)[0] if " " in raw_title[:52] else raw_title[:52]
                    title = cut + "..."
                else:
                    title = raw_title
            else:
                first_line = prompt.splitlines()[0].strip()
                if len(first_line) > 55:
                    cut = first_line[:52].rsplit(" ", 1)[0] if " " in first_line[:52] else first_line[:52]
                    title = cut + "..."
                else:
                    title = first_line

            max_runs = arguments.get("max_runs")
            if max_runs is not None:
                try:
                    max_runs = int(max_runs)
                except (ValueError, TypeError):
                    max_runs = None

            run_imm = bool(arguments.get("run_immediately", False))
            include_last_run = bool(arguments.get("include_last_run", False))

            try:
                task = await self._scheduler.schedule_task(
                    telegram_user_id=user_telegram_id,
                    chat_id=target_chat_id,
                    title=title,
                    prompt=prompt,
                    interval_minutes=interval_mins,
                    daily_time=daily_time,
                    include_last_response=include_last_run,
                    message_thread_id=thread_id,
                    max_runs=max_runs,
                    start_now=run_imm,
                )
            except Exception as exc:
                return ToolResult(success=False, content=f"خطا در ایجاد تسک زمان‌بندی‌شده: {exc}")

            first_run_str = format_iran_datetime(task.next_run_at)
            interval_str = format_interval_text(task.interval_minutes, task.cron_expression)
            runs_str = f"حداکثر {max_runs} بار" if max_runs else "نامحدود و دوره‌ای"
            ctx_str = "فعال 🔄 (پاسخ سری قبل در کانتکست قرار می‌گیرد)" if task.include_last_response else "غیرفعال"

            content = (
                f"فعالیت زمان‌بندی‌شده با موفقیت ایجاد و فعال شد:\n"
                f"• شناسه: #{task.id}\n"
                f"• عنوان: {task.title}\n"
                f"• بازه زمانی: {interval_str}\n"
                f"• دفعات اجرا: {runs_str}\n"
                f"• حافظه دوره قبلی: {ctx_str}\n"
                f"• زمان اجرای بعدی: {first_run_str}\n\n"
                f"کاربر می‌تواند با دستور /tasks یا ابزار مدیریت، آن را مشاهده یا لغو کند."
            )
            return ToolResult(
                success=True,
                content=content,
                metadata={"task_id": task.id, "action": "created"},
            )

        elif action == "list":
            tasks = await self._scheduler.list_tasks(user_telegram_id, chat_id=target_chat_id)
            if not tasks:
                return ToolResult(
                    success=True,
                    content="هیچ فعالیت زمان‌بندی‌شده‌ای برای شما در این چت ثبت نشده است.",
                )

            lines = ["لیست فعالیت‌های زمان‌بندی‌شده شما:"]
            for t in tasks:
                status_fa = {
                    "active": "🟢 فعال",
                    "paused": "⏸ متوقف‌شده",
                    "completed": "✅ تکمیل‌شده",
                    "cancelled": "🔴 لغوشده",
                }.get(t.status, t.status)
                next_str = format_iran_datetime(t.next_run_at) if t.status == "active" else "—"
                int_str = format_interval_text(t.interval_minutes, t.cron_expression)
                ctx_label = " | حافظه دوره قبل: فعال 🔄" if t.include_last_response else ""
                lines.append(
                    f"\n• #{t.id} {t.title}\n"
                    f"  وضعیت: {status_fa} | بازه: {int_str}{ctx_label} | دفعات اجرا شده: {t.run_count}\n"
                    f"  اجرای بعدی: {next_str}"
                )

            return ToolResult(success=True, content="\n".join(lines))

        elif action == "delete":
            task_id = arguments.get("task_id")
            if not task_id:
                return ToolResult(success=False, content="پارامتر 'task_id' برای حذف الزامی است.")
            try:
                task_id = int(task_id)
            except (ValueError, TypeError):
                return ToolResult(success=False, content="شناسه تسک نامعتبر است.")

            deleted = await self._scheduler.delete_task(task_id, telegram_user_id=user_telegram_id)
            if deleted:
                return ToolResult(
                    success=True,
                    content=f"فعالیت زمان‌بندی‌شده #{task_id} با موفقیت لغو و حذف شد.",
                )
            return ToolResult(
                success=False,
                content=f"فعالیتی با شناسه #{task_id} متعلق به شما یافت نشد.",
            )

        elif action == "toggle":
            task_id = arguments.get("task_id")
            if not task_id:
                return ToolResult(success=False, content="پارامتر 'task_id' برای تغییر وضعیت الزامی است.")
            try:
                task_id = int(task_id)
            except (ValueError, TypeError):
                return ToolResult(success=False, content="شناسه تسک نامعتبر است.")

            task = await self._scheduler.toggle_task(task_id, telegram_user_id=user_telegram_id)
            if task is not None:
                state_str = "فعال شد 🟢" if task.status == "active" else "متوقف شد ⏸"
                return ToolResult(
                    success=True,
                    content=f"وضعیت فعالیت #{task.id} به «{state_str}» تغییر یافت.",
                )
            return ToolResult(
                success=False,
                content=f"فعالیتی با شناسه #{task_id} متعلق به شما یافت نشد.",
            )

        elif action == "context_mode":
            task_id = arguments.get("task_id")
            if not task_id:
                return ToolResult(success=False, content="پارامتر 'task_id' برای تغییر وضعیت حافظه کانتکست الزامی است.")
            try:
                task_id = int(task_id)
            except (ValueError, TypeError):
                return ToolResult(success=False, content="شناسه تسک نامعتبر است.")

            task = await self._scheduler.toggle_task_context(task_id, telegram_user_id=user_telegram_id)
            if task is not None:
                state_str = "فعال شد 🔄 (پاسخ دوره قبل در کانتکست دفعات بعد خواهد بود)" if task.include_last_response else "غیرفعال شد ⚪"
                return ToolResult(
                    success=True,
                    content=f"حافظه دوره قبلی برای فعالیت #{task.id} {state_str}.",
                )
            return ToolResult(
                success=False,
                content=f"فعالیتی با شناسه #{task_id} متعلق به شما یافت نشد.",
            )

        return ToolResult(
            success=False,
            content=f"عملیات ناشناخته '{action}'. عملیات‌های مجاز: create, list, delete, toggle, context_mode.",
        )


__all__ = ["ManageScheduledTasksTool"]
