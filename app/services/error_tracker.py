"""Centralized Error Tracking, Logging, and Alerting Service for کسمگز (cosmagz).

Provides:
- Unique error ID generation (e.g., ERR-A1B2C3D4)
- Structured persistent JSONL error logging (logs/errors.jsonl)
- Human-readable crash reports (logs/crash_reports.log)
- Immediate admin alerts with error ID, user context, and traceback
- Clear user-facing error messages containing the trackable error ID
- Error lookup API for admin inspection
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import traceback
import uuid
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from app.services.admin_notifier import AdminNotifier

logger = logging.getLogger(__name__)

# Rotation keeps error files bounded on long-running deployments (e.g. Render,
# where the disk is ephemeral and small). Overridable via env for tuning.
_DEFAULT_MAX_ERROR_LOG_BYTES = 5 * 1024 * 1024   # 5 MB per file
_DEFAULT_ERROR_LOG_BACKUPS = 2                   # errors.jsonl.1 ... .2
_DEFAULT_MAX_CRASH_LOG_BYTES = 2 * 1024 * 1024   # 2 MB per file
_DEFAULT_CRASH_LOG_BACKUPS = 2


def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


class ErrorTracker:
    """Service to track, persist, and notify about application errors."""

    def __init__(
        self,
        log_dir: str | Path = "logs",
        notifier: AdminNotifier | None = None,
        *,
        max_error_log_bytes: int | None = None,
        error_log_backups: int | None = None,
        max_crash_log_bytes: int | None = None,
        crash_log_backups: int | None = None,
    ) -> None:
        self._log_dir = Path(log_dir)
        self._notifier = notifier
        self._errors_jsonl = self._log_dir / "errors.jsonl"
        self._crash_log = self._log_dir / "crash_reports.log"
        self._lock = asyncio.Lock()

        self._error_handler = RotatingFileHandler(
            self._errors_jsonl,
            maxBytes=max_error_log_bytes
            if max_error_log_bytes is not None
            else _int_env("ERROR_LOG_MAX_BYTES", _DEFAULT_MAX_ERROR_LOG_BYTES),
            backupCount=error_log_backups
            if error_log_backups is not None
            else _int_env("ERROR_LOG_BACKUPS", _DEFAULT_ERROR_LOG_BACKUPS),
            encoding="utf-8",
            delay=True,
        )
        self._error_handler.setFormatter(logging.Formatter("%(message)s"))
        self._crash_handler = RotatingFileHandler(
            self._crash_log,
            maxBytes=max_crash_log_bytes
            if max_crash_log_bytes is not None
            else _int_env("CRASH_LOG_MAX_BYTES", _DEFAULT_MAX_CRASH_LOG_BYTES),
            backupCount=crash_log_backups
            if crash_log_backups is not None
            else _int_env("CRASH_LOG_BACKUPS", _DEFAULT_CRASH_LOG_BACKUPS),
            encoding="utf-8",
            delay=True,
        )
        self._crash_handler.setFormatter(logging.Formatter("%(message)s"))

    def _ensure_dir(self) -> None:
        try:
            self._log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    @staticmethod
    def generate_error_id() -> str:
        """Generate a short, unique, readable error ID."""
        return f"ERR-{uuid.uuid4().hex[:8].upper()}"

    def format_user_message(self, error_id: str) -> str:
        """Friendly user message referencing the trackable error ID."""
        return (
            "⚠️ متأسفانه در پردازش درخواست شما خطایی رخ داد.\n\n"
            f"🔍 کد پیگیری خطا: `{error_id}`\n"
            "ℹ️ این مشکل به همراه جزئیات برای بررسی به مدیر سیستم گزارش شد. "
            "لطفاً کمی بعد دوباره تلاش کنید."
        )

    async def capture_exception(
        self,
        exc: BaseException,
        *,
        user_id: int | None = None,
        username: str | None = None,
        display_name: str | None = None,
        chat_id: int | None = None,
        chat_title: str | None = None,
        chat_type: str | None = None,
        user_text: str | None = None,
        category: str = "pipeline_error",
        extra: dict[str, Any] | None = None,
        notify_admin: bool = True,
    ) -> str:
        """Record an error, persist to files, send admin alert, and return error_id."""
        error_id = self.generate_error_id()
        now_utc = datetime.now(timezone.utc).isoformat()
        exc_type = type(exc).__name__
        exc_msg = str(exc)
        tb_str = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))

        # Locate file and line of origin
        tb_frames = traceback.extract_tb(exc.__traceback__)
        origin = f"{tb_frames[-1].filename}:{tb_frames[-1].lineno}" if tb_frames else "unknown"

        record: dict[str, Any] = {
            "error_id": error_id,
            "timestamp": now_utc,
            "exception_type": exc_type,
            "exception_message": exc_msg,
            "origin": origin,
            "category": category,
            "user_id": user_id,
            "username": username,
            "display_name": display_name,
            "chat_id": chat_id,
            "chat_title": chat_title,
            "chat_type": chat_type,
            "user_text": user_text,
            "extra": extra or {},
            "traceback": tb_str,
        }

        # 1. Structured log entry in standard logger
        logger.error(
            "Captured error [%s] %s: %s (at %s)",
            error_id,
            exc_type,
            exc_msg,
            origin,
            extra={"error_id": error_id, "user_id": user_id, "chat_id": chat_id},
        )

        # 2. Persist to logs/errors.jsonl and logs/crash_reports.log
        self._ensure_dir()
        async with self._lock:
            try:
                # Rotating handlers keep both files bounded on disk.
                self._error_handler.emit(
                    logging.LogRecord(
                        name=logger.name, level=logging.ERROR, pathname=__file__,
                        lineno=0, msg=json.dumps(record, ensure_ascii=False),
                        args=(), exc_info=None,
                    )
                )

                # Human-readable crash report
                user_label = f"{display_name or 'Unknown'} (@{username or 'no_user'}) [ID: {user_id or 'none'}]"
                chat_label = f"{chat_title or 'Private'} [ID: {chat_id or 'none'}]"
                report_block = (
                    f"\n{'='*75}\n"
                    f"ERROR ID: {error_id} | TIME: {now_utc}\n"
                    f"USER: {user_label} | CHAT: {chat_label}\n"
                    f"MESSAGE: {user_text or '(none)'}\n"
                    f"ERROR: {exc_type}: {exc_msg} (at {origin})\n"
                    f"{'-'*75}\n"
                    f"TRACEBACK:\n{tb_str}"
                    f"{'='*75}\n"
                )
                self._crash_handler.emit(
                    logging.LogRecord(
                        name=logger.name, level=logging.ERROR, pathname=__file__,
                        lineno=0, msg=report_block, args=(), exc_info=None,
                    )
                )
            except Exception as write_err:
                logger.warning("Failed to write to error log file: %s", write_err)

        # 3. Send admin alert
        if notify_admin and self._notifier is not None and self._notifier.configured:
            admin_msg = (
                f"🚨 گزارش خطای سیستم کسمگز\n"
                f"🆔 کد پیگیری: `{error_id}`\n"
                f"👤 کاربر: {display_name or 'نامشخص'} (@{username or 'ندارد'}) `[{user_id or '؟'}]`\n"
                f"💬 چت: {chat_title or 'خصوصی'} `[{chat_id or '؟'}]`\n"
            )
            if user_text:
                preview = (user_text[:180] + "...") if len(user_text) > 180 else user_text
                admin_msg += f"📝 پیام: «{preview}»\n"
            admin_msg += (
                f"❌ نوع خطا: `{exc_type}`\n"
                f"⚠️ پیام خطا: {exc_msg[:250]}\n"
                f"📍 مبدأ: `{origin}`\n"
                f"⏱ زمان: {now_utc}\n\n"
                f"📄 لاگ کامل با کد `{error_id}` در فایل `logs/errors.jsonl` ثبت شد."
            )
            try:
                await self._notifier.notify(
                    admin_msg,
                    category=f"err_{error_id}",
                    force=True,
                )
            except Exception as notify_err:
                logger.warning("Failed to send admin error notification: %s", notify_err)

        return error_id

    def get_error(self, error_id: str) -> dict[str, Any] | None:
        """Find a recorded error by its ID."""
        clean_id = error_id.strip().upper()
        if not clean_id.startswith("ERR-"):
            clean_id = f"ERR-{clean_id}"

        if not self._errors_jsonl.exists():
            return None

        try:
            with open(self._errors_jsonl, "r", encoding="utf-8") as f:
                for line in reversed(f.readlines()):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                        if data.get("error_id") == clean_id:
                            return data
                    except json.JSONDecodeError:
                        continue
        except Exception as exc:
            logger.warning("Failed to read errors file: %s", exc)
        return None

    def list_recent_errors(self, limit: int = 5) -> list[dict[str, Any]]:
        """List the most recent recorded errors."""
        if not self._errors_jsonl.exists():
            return []

        results: list[dict[str, Any]] = []
        try:
            with open(self._errors_jsonl, "r", encoding="utf-8") as f:
                lines = [line.strip() for line in f if line.strip()]
                for line in reversed(lines[-limit * 2:]):
                    try:
                        data = json.loads(line)
                        results.append(data)
                        if len(results) >= limit:
                            break
                    except json.JSONDecodeError:
                        continue
        except Exception as exc:
            logger.warning("Failed to list recent errors: %s", exc)
        return results
