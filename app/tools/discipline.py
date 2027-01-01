"""Autonomous Discipline & User Access Management Tool for Cosmagz.

Allows the bot itself (or administrators) to manage disruptive or abusive users:
1. warn: Issue 1st, 2nd, or 3rd strike warnings when serious red lines are violated.
2. suspend: Temporarily or permanently ban user from bot access for a chosen duration.
3. pardon: Clear warnings and lift suspension if user reformed or apologized.
4. check: Inspect discipline status and warning history.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.database.models import UserStatus
from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")


def parse_duration_to_seconds(raw: str | int | None) -> int:
    """Parse English and Persian duration strings to seconds."""
    if raw is None:
        return 3600
    if isinstance(raw, int):
        return raw
    s = str(raw).strip().lower().translate(_PERSIAN_DIGITS)
    if s in ("forever", "permanent", "always", "دائم", "دائمی", "همیشگی"):
        return 3650 * 86400

    word_map = {
        "یک": "1",
        "دو": "2",
        "سه": "3",
        "چهار": "4",
        "پنج": "5",
        "شش": "6",
        "هفت": "7",
        "هشت": "8",
        "نه": "9",
        "ده": "10",
    }
    for w, d in word_map.items():
        s = s.replace(w, d)

    m = re.search(
        r"(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|week|weeks|mo|month|months|دقیقه|ساعت|روز|هفته|ماه)?",
        s,
    )
    if not m:
        return 3600
    val = int(m.group(1))
    unit = (m.group(2) or "h").lower()
    if unit in ("m", "min", "mins", "minute", "minutes", "دقیقه"):
        return val * 60
    elif unit in ("h", "hr", "hrs", "hour", "hours", "ساعت"):
        return val * 3600
    elif unit in ("d", "day", "days", "روز"):
        return val * 86400
    elif unit in ("w", "week", "weeks", "هفته"):
        return val * 7 * 86400
    elif unit in ("mo", "month", "months", "ماه"):
        return val * 30 * 86400
    return val * 3600


class DisciplineUserTool(Tool):
    """Tool for autonomous user discipline and bot access moderation."""

    def __init__(self, container: Any) -> None:
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="discipline_user",
            description=(
                "Tool for bot-level discipline and access management: suspend or ban a user from USING COSMAGZ BOT ITSELF bot-wide, "
                "warn a user, or pardon a user. "
                "DO NOT use this tool for normal group moderation requests (e.g. when a group admin says 'سکوت' or 'اخراج' or 'میوت' in a group "
                "to mute or kick someone in Telegram — use moderate_chat_member for that). "
                "Use discipline_user ONLY when: "
                "1. Super Admin explicitly instructs to ban/suspend a user from accessing the bot itself (e.g. in private chat or saying 'از بات بنش کن' / 'دسترسی‌شو به خودت ببند'). "
                "2. The bot autonomously decides to warn or suspend a user who is directly abusing the bot, crossing extreme ethical red lines (CSAM, terrorism, relentless sadistic harassment), "
                "or committing deliberate token-maxing abuse / spamming (flooding the bot with massive useless prompts, repeating garbage characters, or attempting to exhaust server compute/tokens maliciously)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["warn", "suspend", "pardon", "check"],
                        "description": (
                            "Action to execute: 'warn' (issue 1st, 2nd, or 3rd strike warning), "
                            "'suspend' (temporarily or permanently ban user from using bot for chosen duration), "
                            "'pardon' (forgive user and clear all warnings/bans), "
                            "or 'check' (view warning/suspension status)."
                        ),
                    },
                    "target_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram ID of target user. Defaults to the current user you are talking to.",
                    },
                    "duration": {
                        "type": "string",
                        "description": (
                            "Duration of suspension if action is 'suspend' (e.g. '30m', '1h', '6h', '1d', '3d', '7d', 'permanent' "
                            "or in Persian e.g. '۲ ساعت', 'یک روز'). Default is '1h'."
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "description": "Clear explanation in Persian for why the warning or suspension is being applied.",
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
        if self._container is None:
            return ToolResult(success=False, content="Container unavailable.")

        action = arguments.get("action", "").strip().lower()
        target_id = arguments.get("target_user_id")

        if not target_id:
            target_id = user_telegram_id
        if not target_id and metadata:
            target_id = metadata.get("reply_to_user_id")

        if not target_id:
            return ToolResult(success=False, content="شناسه کاربر هدف (target_user_id) مشخص نیست.")

        target_tg_id = int(target_id)

        # Protect super admin from any disciplinary actions
        admin_id = getattr(self._container.settings, "admin_telegram_id", None)
        if admin_id and int(target_tg_id) == int(admin_id):
            return ToolResult(
                success=False,
                content="امکان اعمال محدودیت یا اخطار روی مدیر ارشد ربات وجود ندارد.",
            )

        # Authorization: if target differs from current sender, caller must be super-admin or group admin
        if user_telegram_id is not None and int(target_tg_id) != int(user_telegram_id):
            is_super = self._container.admin.is_super_admin(user_telegram_id)
            if not is_super:
                return ToolResult(
                    success=False,
                    content="دسترسی غیرمجاز: ربات فقط مجاز است روی کاربری که با او در تعامل است اقدام انضباطی اعمال کند.",
                )

        try:
            user_svc = self._container.users

            if action == "warn":
                reason = (arguments.get("reason") or "نقض قوانین رفتاری و عبور از خطوط قرمز").strip()
                res = await user_svc.record_warning(target_tg_id, reason)
                count = res["warning_count"]
                return ToolResult(
                    success=True,
                    content=(
                        f"اخطار شماره {count} از ۳ برای کاربر {target_tg_id} با موفقیت ثبت شد.\n"
                        f"دلیل: {reason}\n"
                        f"راهنما برای کسمگز: با لحن مردمی و صریح به کاربر اعلام کن که این اخطار چندمش است "
                        f"و در صورت تکرار دسترسی‌اش به ربات مسدود خواهد شد."
                    ),
                )

            elif action == "suspend":
                duration_str = str(arguments.get("duration") or "1h").strip()
                reason = (arguments.get("reason") or "تکرار رفتار مخرب و بی‌توجهی به اخطارها").strip()
                duration_sec = parse_duration_to_seconds(duration_str)
                res = await user_svc.suspend_user(target_tg_id, duration_sec, reason)
                until_str = res.get("ban_until") or "دائمی"
                dur_desc = "دائمی" if res.get("is_permanent") else duration_str

                return ToolResult(
                    success=True,
                    content=(
                        f"دسترسی کاربر {target_tg_id} به کسمگز با موفقیت مسدود شد (BANNED).\n"
                        f"مدت زمان مسدودسازی: {dur_desc} (تا {until_str})\n"
                        f"دلیل مسدودسازی: {reason}\n"
                        f"راهنما برای کسمگز: در پاسخت با لحن قاطع و کوتاه کار را تمام کن و به کاربر اعلام کن که دسترسی‌اش تا چه زمانی مسدود شده است."
                    ),
                )

            elif action == "pardon":
                res = await user_svc.pardon_user(target_tg_id)
                return ToolResult(
                    success=True,
                    content=(
                        f"کلیه اخطارها و محدودیت‌های کاربر {target_tg_id} پاک شد و حساب او مجدداً فعال (ACTIVE) گردید.\n"
                        f"راهنما برای کسمگز: به کاربر با لحن صمیمی و لوتی بگو بخشیده شد ولی حواسش به رفتارش باشد."
                    ),
                )

            elif action == "check":
                info = await user_svc.get_discipline_info(target_tg_id)
                warnings = info.get("warnings", [])
                lines = [f"- {w.get('timestamp')}: {w.get('reason')}" for w in warnings]
                w_text = "\n".join(lines) if lines else "بدون اخطار"
                return ToolResult(
                    success=True,
                    content=(
                        f"وضعیت انضباطی کاربر {target_tg_id}:\n"
                        f"وضعیت حساب: {info['status']}\n"
                        f"تعداد اخطارها: {info['warning_count']} از ۳\n"
                        f"سوابق اخطار:\n{w_text}\n"
                        f"زمان پایان مسدودیت: {info.get('ban_until') or 'ندارد'}\n"
                        f"دلیل مسدودیت: {info.get('ban_reason') or 'ندارد'}"
                    ),
                )

            else:
                return ToolResult(
                    success=False,
                    content=f"عملیات ناشناخته '{action}'. گزینه‌های مجاز: warn, suspend, pardon, check",
                )

        except Exception as exc:
            logger.exception("discipline_user tool failure", extra={"target_id": target_tg_id, "error": str(exc)})
            return ToolResult(success=False, content=f"خطا در اجرای اقدام انضباطی: {str(exc)[:150]}")
