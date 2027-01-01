"""Scheduled Tasks & Cron Service for Cosmagz.

Allows users to configure periodic actions (e.g. world news every 6 hours,
weather every morning, crypto alerts) executed automatically in background.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import html
import re
from typing import Any

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError

from app.ai.providers.base import ChatMessage
from app.bot.splitting import split_message
from app.database.base import session_scope, utcnow
from app.database.models.scheduled_task import ScheduledTask
from app.database.repositories.bundle import Repositories
from app.exceptions import QuotaExceededError
from app.subscriptions.quota import calculate_dynamic_quota_cost
from app.utils.date import gregorian_to_jalali
from app.utils.logging_setup import get_logger
from app.utils.text import extract_details_and_thinking

logger = get_logger("app.scheduler")


def parse_daily_time(time_str: str | None) -> tuple[int, int] | None:
    """Parse time string like '09:00', '9:30', '9', '21:00' (supports Persian/Arabic digits)."""
    if not time_str:
        return None
    # Normalize Persian / Arabic digits
    tr = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    clean = time_str.strip().translate(tr)
    match = re.match(r"^(\d{1,2})(?::(\d{1,2}))?$", clean)
    if not match:
        return None
    h = int(match.group(1))
    m = int(match.group(2) or 0)
    if 0 <= h <= 23 and 0 <= m <= 59:
        return h, m
    return None


def calculate_next_daily_run(time_str: str, now: datetime | None = None) -> datetime:
    """Calculate the next UTC run time for a daily schedule at target time in Iran (UTC+3:30)."""
    parsed = parse_daily_time(time_str) or (9, 0)
    target_h, target_m = parsed

    if now is None:
        now = utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    tz_iran = timezone(timedelta(hours=3, minutes=30))
    now_iran = now.astimezone(tz_iran)

    target_today_iran = now_iran.replace(
        hour=target_h, minute=target_m, second=0, microsecond=0
    )

    if now_iran < target_today_iran - timedelta(seconds=30):
        next_iran = target_today_iran
    else:
        next_iran = target_today_iran + timedelta(days=1)

    return next_iran.astimezone(timezone.utc)


def format_iran_datetime(dt: datetime | None) -> str:
    if dt is None:
        return "نامشخص"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    tz_iran = timezone(timedelta(hours=3, minutes=30))
    dt_iran = dt.astimezone(tz_iran)
    jy, jm, jd = gregorian_to_jalali(dt_iran.year, dt_iran.month, dt_iran.day)
    return f"{jy:04d}/{jm:02d}/{jd:02d} ساعت {dt_iran.strftime('%H:%M')}"


def format_interval_text(minutes: int, cron_expression: str | None = None) -> str:
    if cron_expression and cron_expression.startswith("daily:"):
        time_part = cron_expression.split("daily:", 1)[1]
        return f"هر روز ساعت {time_part} (به وقت ایران)"
    if minutes < 60:
        return f"هر {minutes} دقیقه"
    hours = minutes // 60
    rem = minutes % 60
    if rem == 0:
        if hours % 24 == 0:
            days = hours // 24
            return f"هر {days} روز"
        return f"هر {hours} ساعت"
    return f"هر {hours} ساعت و {rem} دقیقه"


def strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)


class SchedulerService:
    """Manages scheduled background tasks and periodic execution loop."""

    def __init__(self, sessionmaker, container: Any) -> None:
        self._sessionmaker = sessionmaker
        self._container = container
        self._loop_task: asyncio.Task | None = None
        self._check_interval_seconds = 60.0  # check every minute

    # ------------------------------------------------------------- lifecycle

    def start_scheduler_loop(self) -> None:
        """Start the background 1-minute ticker loop."""
        if self._loop_task is not None and not self._loop_task.done():
            return

        async def _loop() -> None:
            logger.info("scheduler background loop started (interval: %.1fs)", self._check_interval_seconds)
            while True:
                try:
                    await asyncio.sleep(self._check_interval_seconds)
                    executed = await self.tick()
                    if executed > 0:
                        logger.info("scheduler tick executed %d scheduled tasks", executed)
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.exception("scheduler tick unexpected error")

        self._loop_task = asyncio.create_task(_loop())

    async def stop(self) -> None:
        """Stop the scheduler background loop cleanly."""
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None
            logger.info("scheduler background loop stopped")

    # -------------------------------------------------------- task management

    async def schedule_task(
        self,
        *,
        telegram_user_id: int,
        chat_id: int,
        title: str,
        prompt: str,
        interval_minutes: int = 360,
        daily_time: str | None = None,
        cron_expression: str | None = None,
        include_last_response: bool = False,
        message_thread_id: int | None = None,
        max_runs: int | None = None,
        start_now: bool = False,
    ) -> ScheduledTask:
        """Create and persist a new scheduled task for a user."""
        title = title.strip() or "فعالیت زمان‌بندی‌شده"
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("متن دستور یا فعالیت برای زمان‌بندی نمی‌تواند خالی باشد.")

        # Detect if user requested continuity/context from previous run
        if not include_last_response:
            continuity_keywords = [
                "سری قبل", "دفعه قبل", "پاسخ قبلی", "گزارش قبلی", "تکراری نده",
                "تکراری نباشه", "تکراری نگید", "نسبت به قبل", "یادت باشه", "یادت بمونه",
                "تغییرات", "تحولات جدید", "اخبار جدید", "آپدیت نسبت به قبل", "حفظ کانتکست",
            ]
            lower_txt = f"{title} {prompt}".lower()
            if any(kw in lower_txt for kw in continuity_keywords):
                include_last_response = True

        now = utcnow()

        # Check daily time specification (e.g. "09:00", "14:30", "9")
        if daily_time:
            parsed = parse_daily_time(daily_time)
            if parsed is None:
                raise ValueError(
                    "فرمت ساعت روزانه نامعتبر است. لطفاً به صورت ساعت و دقیقه مانند '09:00' یا '14:30' وارد کنید."
                )
            time_normalized = f"{parsed[0]:02d}:{parsed[1]:02d}"
            cron_expression = f"daily:{time_normalized}"
            interval_minutes = 1440
            next_run_at = now if start_now else calculate_next_daily_run(time_normalized, now=now)
        else:
            # Minimum interval: 15 minutes to prevent spam / API depletion
            interval_minutes = max(15, int(interval_minutes))
            next_run_at = now if start_now else (now + timedelta(minutes=interval_minutes))

        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            active_count = await repos.scheduled_tasks.count_active_by_user(telegram_user_id)
            user = await repos.users.get_by_telegram_id(telegram_user_id)
            tier = user.subscription_tier if user else "FREE"
            max_allowed = 5 if tier == "FREE" else 15
            if active_count >= max_allowed:
                raise ValueError(
                    f"شما به سقف مجاز فعالیت‌های زمان‌بندی‌شده ({max_allowed} مورد فعال) رسیده‌اید. "
                    "لطفاً ابتدا کارهای قبلی را با /tasks یا /deltask لغو کنید."
                )

            task = await repos.scheduled_tasks.create(
                telegram_user_id=telegram_user_id,
                chat_id=chat_id,
                title=title[:250],
                prompt=prompt,
                next_run_at=next_run_at,
                interval_minutes=interval_minutes,
                cron_expression=cron_expression,
                include_last_response=include_last_response,
                message_thread_id=message_thread_id,
                max_runs=max_runs,
            )
            logger.info(
                "scheduled task #%d created for user %d (interval: %dm, cron: %s, next: %s)",
                task.id,
                telegram_user_id,
                interval_minutes,
                cron_expression,
                next_run_at.isoformat(),
            )
            return task

    async def list_tasks(
        self,
        telegram_user_id: int,
        *,
        chat_id: int | None = None,
        status: str | None = None,
    ) -> list[ScheduledTask]:
        """List tasks owned by a user."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.scheduled_tasks.list_by_user(
                telegram_user_id, chat_id=chat_id, status=status
            )

    async def get_task(self, task_id: int) -> ScheduledTask | None:
        """Fetch a task by ID."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            return await repos.scheduled_tasks.get(task_id)

    async def delete_task(
        self, task_id: int, *, telegram_user_id: int | None = None
    ) -> bool:
        """Cancel and delete a scheduled task."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            deleted = await repos.scheduled_tasks.delete(
                task_id, telegram_user_id=telegram_user_id
            )
            if deleted:
                logger.info("scheduled task #%d deleted (user: %s)", task_id, telegram_user_id)
            return deleted

    async def toggle_task(
        self, task_id: int, *, telegram_user_id: int | None = None
    ) -> ScheduledTask | None:
        """Toggle a task between active and paused."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            task = await repos.scheduled_tasks.get(task_id)
            if task is None:
                return None
            if telegram_user_id is not None and task.telegram_user_id != telegram_user_id:
                return None

            new_status = "paused" if task.status == "active" else "active"
            next_run = None
            if new_status == "active":
                next_run = utcnow() + timedelta(minutes=task.interval_minutes)
                task.next_run_at = next_run

            task.status = new_status
            task.updated_at = utcnow()
            await session.flush()
            logger.info("scheduled task #%d toggled to '%s'", task.id, new_status)
            return task

    async def toggle_task_context(
        self, task_id: int, *, telegram_user_id: int | None = None
    ) -> ScheduledTask | None:
        """Toggle include_last_response (context memory across runs) for a task."""
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            task = await repos.scheduled_tasks.get(task_id)
            if task is None:
                return None
            if telegram_user_id is not None and task.telegram_user_id != telegram_user_id:
                admin_id = getattr(self._container.settings, "admin_telegram_id", None)
                if admin_id is None or int(telegram_user_id) != int(admin_id):
                    return None

            new_val = not task.include_last_response
            task.include_last_response = new_val
            task.updated_at = utcnow()
            await session.flush()
            logger.info("scheduled task #%d include_last_response toggled to %s", task.id, new_val)
            return task

    async def run_task_now(
        self, task_id: int, *, telegram_user_id: int | None = None
    ) -> bool:
        """Force-run a scheduled task immediately."""
        task = await self.get_task(task_id)
        if task is None:
            return False
        if telegram_user_id is not None and task.telegram_user_id != telegram_user_id:
            # Check if user is super admin
            admin_id = getattr(self._container.settings, "admin_telegram_id", None)
            if admin_id is None or int(telegram_user_id) != int(admin_id):
                return False

        return await self.execute_task(task)

    # ------------------------------------------------------------- execution

    async def tick(self, now: datetime | None = None) -> int:
        """Find and execute all due scheduled tasks."""
        current_time = now or utcnow()
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            due_tasks = await repos.scheduled_tasks.get_due_tasks(current_time, limit=20)

        if not due_tasks:
            return 0

        executed = 0
        for task in due_tasks:
            try:
                success = await self.execute_task(task)
                if success:
                    executed += 1
            except Exception as exc:
                logger.error("unexpected error running scheduled task #%d: %s", task.id, exc)
        return executed

    async def execute_task(self, task: ScheduledTask) -> bool:
        """Execute a single scheduled task through AI generation and message delivery."""
        bot = getattr(getattr(self._container, "runtime", None), "bot", None)
        if bot is None:
            logger.warning("scheduler cannot execute task #%d: bot instance not ready", task.id)
            return False

        # 1. Resolve user and check access
        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            user = await repos.users.get_by_telegram_id(task.telegram_user_id)
            if user is None:
                logger.warning("user %d not found for task #%d, cancelling task", task.telegram_user_id, task.id)
                await repos.scheduled_tasks.update_status(task.id, "cancelled")
                return False

            if user.status == "BANNED":
                logger.info("user %d is banned, cancelling scheduled task #%d", task.telegram_user_id, task.id)
                await repos.scheduled_tasks.update_status(task.id, "cancelled")
                return False

        # 2. Quota check & reservation
        plan = self._container.plans.resolve(user.subscription_tier)
        reservation = None
        try:
            reservation = await self._container.quota.reserve(user, plan)
        except QuotaExceededError:
            logger.warning("quota exceeded for user %d on scheduled task #%d; skipping run", user.id, task.id)
            next_run = utcnow() + timedelta(minutes=max(15, task.interval_minutes))
            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                await repos.scheduled_tasks.record_run_failure(
                    task.id,
                    error="سهمیه پیام کاربر برای این دوره به پایان رسیده است",
                    next_run_at=next_run,
                    auto_cancel=False,
                )
            return False

        # 3. Assemble prompt & complete via AI
        try:
            chat_type = "private" if task.chat_id > 0 else "group"
            user_display = user.first_name or user.username or "کاربر"
            system_prompt = self._container.prompts.build_system_prompt(
                chat_type=chat_type,
                display_name_of_user=user_display,
                now_utc=utcnow(),
            )
            messages = [
                ChatMessage(role="system", content=system_prompt),
            ]

            if task.include_last_response and task.last_response:
                last_time_str = format_iran_datetime(task.last_run_at)
                prev_content = task.last_response.strip()
                if len(prev_content) > 3000:
                    prev_content = prev_content[:2950] + "\n...[ادامه گزارش قبلی خلاصه شد]"

                messages.append(ChatMessage(role="user", content=f"دستور فعالیت دوره‌ای: {task.prompt}"))
                messages.append(ChatMessage(role="assistant", content=prev_content))
                messages.append(ChatMessage(
                    role="user",
                    content=(
                        f"اکنون موعد اجرای دوره‌ی جدید است ({format_iran_datetime(utcnow())}).\n"
                        f"دستور: {task.prompt}\n\n"
                        f"نکات مهم برای پاسخ به این دوره:\n"
                        f"۱. در بالا پاسخ و گزارش دوره‌ی قبلی تو (مربوط به {last_time_str}) آمده است؛ آن را به عنوان کانتکست و مرجع در نظر بگیر.\n"
                        f"۲. از تکرار مجدد و بازگویی اخباری که در دوره‌ی قبلی اعلام کردی اکیداً خودداری کن.\n"
                        f"۳. تمرکزت را روی اخبار تازه، تغییرات، رویدادها و تحولات رخ‌داده از زمان گزارش قبلی تا همین لحظه بگذار و اگر نسبت به قبل تغییری ایجاد شده مقایسه کن.\n"
                        f"۴. اگر در این بازه اتفاق جدیدی نیفتاده یا تغییری نبوده، صادقانه و کوتاه بگو که تحول جدیدی نسبت به دفعه پیش ثبت نشده است."
                    ),
                ))
            else:
                task_instruction = (
                    f"این یک درخواست زمان‌بندی‌شده دوره‌ای از سوی کاربر است:\n"
                    f"عنوان: {task.title}\n"
                    f"دستور: {task.prompt}\n\n"
                    f"پاسخی کامل، موثق، خلاصه و متناسب با زمان حال تهیه کن. "
                    f"در صورت نیاز به آخرین اطلاعات روز یا قیمت‌ها، از ابزارهای آنلاین استفاده کن."
                )
                messages.append(ChatMessage(role="user", content=task_instruction))

            tool_metadata = {
                "chat_type": "private" if task.chat_id > 0 else "group",
                "message_thread_id": task.message_thread_id,
                "is_scheduled_task": True,
            }
            result = await self._container.ai.complete(
                plan=plan,
                messages=messages,
                user_telegram_id=task.telegram_user_id,
                chat_id=task.chat_id,
                tool_metadata=tool_metadata,
            )
        except Exception as exc:
            logger.exception("AI generation error for scheduled task #%d: %s", task.id, exc)
            if reservation is not None:
                try:
                    await self._container.quota.refund(reservation)
                except Exception:
                    pass

            # Fast retry on transient errors:
            # 1st & 2nd retry: wait 1 minute so the bot quickly tries again without forgetting
            # 3rd retry: wait 2 minutes, 4th retry: wait 5 minutes
            # After 4 failed retries, align to the next normal schedule or daily time
            consec = task.consecutive_failures + 1
            if consec <= 2:
                retry_delay = timedelta(minutes=1)
            elif consec == 3:
                retry_delay = timedelta(minutes=2)
            elif consec == 4:
                retry_delay = timedelta(minutes=5)
            else:
                if task.cron_expression and task.cron_expression.startswith("daily:"):
                    time_part = task.cron_expression.split("daily:", 1)[1]
                    retry_delay = calculate_next_daily_run(time_part, now=utcnow()) - utcnow()
                else:
                    retry_delay = timedelta(minutes=max(15, task.interval_minutes))

            next_run = utcnow() + retry_delay
            auto_cancel = (consec >= 10)

            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                await repos.scheduled_tasks.record_run_failure(
                    task.id,
                    error=f"خطای هوش مصنوعی: {str(exc)[:200]}",
                    next_run_at=None if auto_cancel else next_run,
                    auto_cancel=auto_cancel,
                )
            return False

        # 4. Quota recording & dynamic deduction
        if reservation is not None:
            try:
                await self._container.quota.add_tokens(reservation, result.tokens_in, result.tokens_out)
                extra_cost, _ = calculate_dynamic_quota_cost(
                    tokens_in=result.tokens_in,
                    tokens_out=result.tokens_out,
                    tool_calls=result.tool_calls,
                    max_total_cost=getattr(self._container.settings, "max_dynamic_quota_cost", 8),
                )
                if extra_cost > 0:
                    await self._container.quota.consume_additional(reservation, extra_cost)
            except Exception as exc:
                logger.warning("failed to update quota for scheduled task #%d: %s", task.id, exc)

        # 5. Message delivery to Telegram
        cleaned_content, _ = extract_details_and_thinking(result.content)
        if not cleaned_content.strip():
            cleaned_content = "پاسخی برای این فعالیت آماده نشد."

        header = f"⏰ <b>کسمگز — فعالیت زمان‌بندی‌شده:</b> {html.escape(task.title)}\n\n"
        full_text = header + cleaned_content
        chunks = split_message(full_text)

        send_kwargs: dict[str, Any] = {"chat_id": task.chat_id}
        if task.message_thread_id is not None:
            send_kwargs["message_thread_id"] = task.message_thread_id

        try:
            for chunk in chunks:
                try:
                    await bot.send_message(
                        text=chunk,
                        parse_mode=ParseMode.HTML,
                        **send_kwargs,
                    )
                except TelegramBadRequest as tb_exc:
                    logger.debug("HTML delivery failed for task #%d, falling back to plain text: %s", task.id, tb_exc)
                    await bot.send_message(
                        text=strip_html_tags(chunk),
                        parse_mode=None,
                        **send_kwargs,
                    )
        except TelegramForbiddenError as f_err:
            logger.warning("bot forbidden to message chat %d for task #%d (blocked?): %s", task.chat_id, task.id, f_err)
            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                await repos.scheduled_tasks.record_run_failure(
                    task.id,
                    error="دسترسی ربات مسدود است (بلاک شدن توسط کاربر یا خروج از گروه)",
                    next_run_at=None,
                    auto_cancel=True,
                )
            return False
        except TelegramAPIError as tg_err:
            logger.warning("Telegram API error delivering task #%d: %s", task.id, tg_err)
            consec = task.consecutive_failures + 1
            if consec <= 2:
                retry_delay = timedelta(minutes=1)
            elif consec <= 4:
                retry_delay = timedelta(minutes=3)
            else:
                if task.cron_expression and task.cron_expression.startswith("daily:"):
                    time_part = task.cron_expression.split("daily:", 1)[1]
                    retry_delay = calculate_next_daily_run(time_part, now=utcnow()) - utcnow()
                else:
                    retry_delay = timedelta(minutes=max(15, task.interval_minutes))

            next_run = utcnow() + retry_delay
            auto_cancel = (consec >= 10)
            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                await repos.scheduled_tasks.record_run_failure(
                    task.id,
                    error=f"خطای تلگرام: {str(tg_err)[:200]}",
                    next_run_at=None if auto_cancel else next_run,
                    auto_cancel=auto_cancel,
                )
            return False

        # 6. Success bookkeeping
        new_run_count = task.run_count + 1
        is_completed = bool(task.max_runs is not None and new_run_count >= task.max_runs)
        if is_completed:
            next_run = None
        elif task.cron_expression and task.cron_expression.startswith("daily:"):
            time_part = task.cron_expression.split("daily:", 1)[1]
            next_run = calculate_next_daily_run(time_part, now=utcnow())
        else:
            next_run = utcnow() + timedelta(minutes=max(15, task.interval_minutes))

        async with session_scope(self._sessionmaker) as session:
            repos = Repositories(session)
            await repos.scheduled_tasks.record_run_success(
                task.id,
                next_run_at=next_run,
                is_completed=is_completed,
                last_response=cleaned_content[:4000],
            )

        logger.info(
            "scheduled task #%d executed successfully (runs: %d, completed: %s)",
            task.id,
            new_run_count,
            is_completed,
        )
        return True


__all__ = ["SchedulerService", "format_iran_datetime", "format_interval_text"]
