"""Admin and Moderation tools for autonomous AI agent execution.

Provides high-level actions that allow the LLM to perform administrative tasks
(e.g., delete messages, ban/mute/kick users in group chats, set subscription plans,
change group personality or context limits, inspect user info, reset quota) when
instructed in natural Persian or English.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ChatPermissions

from app.database.models import SubscriptionTier, UserStatus
from app.exceptions import ForbiddenError, PlanNotFoundError, UserNotFoundError
from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name
from app.utils.user_resolver import resolve_target_user

logger = get_logger(__name__)

_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}
_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")


def parse_duration_to_seconds(raw: str | int | None) -> int:
    if raw is None:
        return 365 * 86400
    if isinstance(raw, int):
        return raw
    s = str(raw).strip().lower().translate(_PERSIAN_DIGITS)
    if s in ("forever", "permanent", "always", "همیشگی", "دائمی", "دائم"):
        return 365 * 86400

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
        return 365 * 86400
    val = int(m.group(1))
    unit = (m.group(2) or "m").lower()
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
    return val * 60


class DeleteMessageTool(Tool):
    """Tool to delete messages from Telegram chats."""

    def __init__(self, bot_getter, container=None) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="delete_message",
            description=(
                "Delete a message in the current chat. Use this when a user or admin asks to delete, "
                "clean up, or remove a message (e.g. 'این پیامو پاک کن', 'پیام قبلیتو پاک کن', 'حذفش کن', 'پاک کن'). "
                "Pass message_id if known, or omit to delete the replied message or the bot's latest message."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "integer",
                        "description": "Optional Telegram message ID to delete. Defaults to replied message ID or bot's last sent message.",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional Telegram chat/group ID. Defaults to current chat.",
                    },
                },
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
        bot = self._bot_getter()
        if bot is None:
            return ToolResult(success=False, content="Bot instance is unavailable.")
        target_chat = arguments.get("chat_id") or chat_id
        msg_id = arguments.get("message_id")
        if not msg_id and metadata:
            msg_id = metadata.get("reply_to_message_id")

        if not msg_id and target_chat and self._container is not None and hasattr(self._container, "short_term"):
            try:
                bundle = await self._container.short_term.build_context(target_chat, None, max_messages=10)
                bot_msgs = [m for m in reversed(bundle.messages) if getattr(m, "message_type", None) == "bot"]
                if bot_msgs:
                    msg_id = bot_msgs[0].telegram_message_id
            except Exception:
                pass

        if not target_chat or not msg_id:
            return ToolResult(success=False, content="chat_id and message_id are required (پیامی برای حذف پیدا نشد).")

        # Chat boundary check
        if chat_id and target_chat != chat_id:
            is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
            if not is_super:
                return ToolResult(success=False, content="دسترسی غیرمجاز: مدیر گروه فقط مجاز به اجرای عملیات در گروه فعلی است.")

        # Permission check: super admin or chat admin
        if user_telegram_id is not None and self._container is not None:
            is_super = self._container.admin.is_super_admin(user_telegram_id)
            if not is_super and target_chat:
                try:
                    member = await bot.get_chat_member(target_chat, user_telegram_id)
                    if getattr(member, "status", "") not in ("administrator", "creator"):
                        return ToolResult(success=False, content="دسترسی غیرمجاز: فقط مدیران گروه مجاز به حذف پیام هستند.")
                except Exception:
                    return ToolResult(success=False, content="دسترسی غیرمجاز یا عدم امکان بررسی دسترسی در گروه.")

        try:
            msg_id_int = int(msg_id)
            await bot.delete_message(chat_id=target_chat, message_id=msg_id_int)
            if self._container is not None and hasattr(self._container, "short_term"):
                try:
                    await self._container.short_term.delete_messages(target_chat, [msg_id_int])
                except Exception:
                    pass
            return ToolResult(success=True, content=f"پیام شماره {msg_id_int} با موفقیت حذف شد.")
        except Exception as exc:
            logger.warning("delete_message tool failed", extra={"error": str(exc)[:200]})
            return ToolResult(success=False, content=f"خطا در حذف پیام: {str(exc)[:150]}")


class ModerationTool(Tool):
    """Tool to perform group moderation actions (ban, unban, mute, unmute, kick, pin)."""

    def __init__(self, bot_getter, container) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="moderate_chat_member",
            description=(
                "Perform Telegram group moderation actions on members in the current group: mute (سکوت/بی‌صدا), "
                "unmute (رفع سکوت), kick (اخراج), group_ban (بن از گروه), group_unban (رفع مسدودیت در گروه), "
                "pin, unpin, or unpin_all messages. Caller must be super admin or group admin. "
                "Use this tool immediately and without hesitation when a group admin or super admin issues a group moderation command "
                "(e.g. 'سکوت', 'میوت', 'ساکتش کن', 'اخراج', 'بندازش بیرون', 'بن کن', 'پین کن'). "
                "This tool affects the user IN THE CURRENT TELEGRAM GROUP ONLY (it does not affect their bot access)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["kick", "mute", "unmute", "group_ban", "group_unban", "pin", "unpin", "unpin_all"],
                        "description": "Moderation action: 'mute' (سکوت), 'unmute', 'kick' (اخراج), 'group_ban' (بن از گروه), 'group_unban', 'pin', 'unpin', 'unpin_all'.",
                    },
                    "target_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram ID of target user (required for kick/mute/unmute/ban/unban). Defaults to replied-to user.",
                    },
                    "duration": {
                        "type": "string",
                        "description": "Mute duration string like '30m', '2h', '1d', 'permanent' or in Persian like '۲ ساعت', 'یک روز'.",
                    },
                    "message_id": {
                        "type": "integer",
                        "description": "Message ID (required for pin action, optional for unpin).",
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
        bot = self._bot_getter()
        if bot is None or chat_id is None:
            return ToolResult(success=False, content="Bot instance or chat_id unavailable.")

        action = arguments.get("action", "").strip().lower()
        if action in ("mute", "silence", "سکوت", "ساکت", "بی‌صدا", "بی صدا", "سایلنت"):
            action = "mute"
        elif action in ("unmute", "unsilence", "رفع سکوت", "حذف سکوت"):
            action = "unmute"
        elif action in ("kick", "اخراج", "کیک", "بنداز بیرون", "بندازش بیرون"):
            action = "kick"
        elif action in ("group_ban", "ban", "gban", "بن", "مسدود", "بن گپ"):
            action = "group_ban"
        elif action in ("group_unban", "unban", "gunban", "رفع مسدودیت", "آنبن", "انبَن"):
            action = "group_unban"

        target_raw = arguments.get("target_user_id") or arguments.get("user") or arguments.get("query")
        reply_to_uid = metadata.get("reply_to_user_id") if metadata else None

        duration_str = arguments.get("duration")
        message_id = arguments.get("message_id")
        if not message_id and metadata and action == "pin":
            message_id = metadata.get("reply_to_message_id")

        # Verify permissions
        is_super = user_telegram_id is not None and self._container.admin.is_super_admin(user_telegram_id)
        if not is_super:
            try:
                member = await bot.get_chat_member(chat_id, user_telegram_id)
                if getattr(member, "status", "") not in ("administrator", "creator"):
                    return ToolResult(success=False, content="دسترسی غیرمجاز: فقط مدیران گروه یا مدیر ارشد مجاز هستند.")
            except Exception as exc:
                return ToolResult(success=False, content=f"خطا در بررسی دسترسی: {str(exc)[:100]}")

        try:
            if action == "pin":
                if not message_id:
                    return ToolResult(success=False, content="شناسه پیام (message_id) برای سنجاق الزامی است.")
                await bot.pin_chat_message(chat_id=chat_id, message_id=int(message_id))
                return ToolResult(success=True, content="پیام با موفقیت در گروه سنجاق شد.")

            elif action == "unpin":
                if message_id:
                    await bot.unpin_chat_message(chat_id=chat_id, message_id=int(message_id))
                    return ToolResult(success=True, content=f"پیام {message_id} با موفقیت از سنجاق برداشته شد.")
                await bot.unpin_chat_message(chat_id=chat_id)
                return ToolResult(success=True, content="آخرین پیام سنجاق‌شده با موفقیت برداشته شد.")

            elif action == "unpin_all":
                await bot.unpin_all_chat_messages(chat_id=chat_id)
                return ToolResult(success=True, content="تمام پیام‌های سنجاق‌شده در گروه با موفقیت برداشته شدند.")

            sessionmaker = getattr(self._container, "sessionmaker", None)
            bot_id = getattr(bot, "id", None)
            target_id = await resolve_target_user(
                chat_id=chat_id,
                query=target_raw,
                reply_to_user_id=reply_to_uid,
                sessionmaker=sessionmaker,
                bot_id=bot_id,
            )

            if not target_id:
                return ToolResult(
                    success=False,
                    content="شناسه کاربر هدف (target_user_id) برای این عملیات الزامی است و شناسایی نشد.",
                    metadata={"error": "Target user could not be resolved"},
                )

            # Safety Guard: Explicitly forbid moderation actions targeting the bot itself
            if bot_id is not None and target_id == bot_id:
                return ToolResult(
                    success=False,
                    content="Cannot perform moderation action on the bot itself",
                    metadata={"error": "Cannot perform moderation action on the bot itself"},
                )

            if action == "kick":
                until = int((datetime.now(timezone.utc) + timedelta(minutes=1)).timestamp())
                await bot.ban_chat_member(chat_id=chat_id, user_id=target_id, until_date=until)
                await bot.unban_chat_member(chat_id=chat_id, user_id=target_id, only_if_banned=True)
                return ToolResult(success=True, content=f"کاربر {target_id} با موفقیت از گروه اخراج شد.")

            elif action == "mute":
                secs = parse_duration_to_seconds(duration_str)
                until = int((datetime.now(timezone.utc) + timedelta(seconds=secs)).timestamp())
                permissions = ChatPermissions(
                    can_send_messages=False,
                    can_send_audios=False,
                    can_send_documents=False,
                    can_send_photos=False,
                    can_send_videos=False,
                    can_send_video_notes=False,
                    can_send_voice_notes=False,
                    can_send_polls=False,
                    can_add_web_page_previews=False,
                )
                await bot.restrict_chat_member(
                    chat_id=chat_id,
                    user_id=target_id,
                    permissions=permissions,
                    until_date=until,
                )
                if secs < 3600:
                    mins = secs // 60
                    dur_text = f"{mins} دقیقه"
                elif secs < 86400:
                    hrs = secs // 3600
                    dur_text = f"{hrs} ساعت"
                elif secs < 300 * 86400:
                    days = secs // 86400
                    dur_text = f"{days} روز"
                else:
                    dur_text = "همیشگی"
                return ToolResult(success=True, content=f"کاربر {target_id} با موفقیت در این گروه به مدت {dur_text} بی‌صدا (سکوت) شد.")

            elif action == "unmute":
                await bot.unban_chat_member(chat_id=chat_id, user_id=target_id, only_if_banned=True)
                return ToolResult(success=True, content=f"بی‌صدایی و محدودیت کاربر {target_id} در گروه برداشته شد.")

            elif action in ("group_ban", "ban"):
                far = int((datetime.now(timezone.utc) + timedelta(days=1095)).timestamp())
                await bot.ban_chat_member(chat_id=chat_id, user_id=target_id, until_date=far)
                return ToolResult(success=True, content=f"کاربر {target_id} با موفقیت از گروه مسدود (بن) شد.")

            elif action in ("group_unban", "unban"):
                await bot.unban_chat_member(chat_id=chat_id, user_id=target_id, only_if_banned=True)
                return ToolResult(success=True, content=f"مسدودیت کاربر {target_id} در گروه برداشته شد.")

            else:
                return ToolResult(success=False, content=f"عملیات ناشناخته '{action}'.")

        except TelegramBadRequest as exc:
            err_msg = str(exc).lower().replace(" ", "_")
            logger.warning("TelegramBadRequest in moderation", extra={"action": action, "error": str(exc)})
            if "user_is_an_admin" in err_msg or "user_is_an_administrator" in err_msg or "cant_remove_chat_owner" in err_msg or "userisanadmin" in err_msg:
                msg = "امکان اعمال محدودیت روی مدیر یا مالک گروه وجود ندارد (کاربر هدف ادمین است)."
            elif "not_enough_rights" in err_msg or "chat_admin_required" in err_msg or "need_administrator_rights" in err_msg:
                msg = "ربات دسترسی لازم (ادمین با اختیارات مدیریت اعضا) را در این گروه ندارد."
            elif "user_not_found" in err_msg or "participant_id_invalid" in err_msg:
                msg = "کاربر مورد نظر در این گروه یافت نشد."
            else:
                msg = f"خطای تلگرام در اجرای دستور: {str(exc)}"
            return ToolResult(success=False, content=msg, metadata={"error": str(exc)})
        except TelegramForbiddenError as exc:
            logger.warning("TelegramForbiddenError in moderation", extra={"action": action, "error": str(exc)})
            return ToolResult(success=False, content="ربات دسترسی به این گروه ندارد یا مسدود شده است.", metadata={"error": str(exc)})
        except TelegramAPIError as exc:
            logger.warning("TelegramAPIError in moderation", extra={"action": action, "error": str(exc)})
            return ToolResult(success=False, content=f"خطای سرویس تلگرام: {str(exc)}", metadata={"error": str(exc)})
        except Exception as exc:
            logger.warning("moderation tool action failed", extra={"action": action, "error": str(exc)[:200]})
            return ToolResult(success=False, content=f"خطا در اجرای عملیات مدیریت: {str(exc)[:150]}", metadata={"error": str(exc)})


class SuperAdminTool(Tool):
    """Tool for super admin account and subscription management."""

    def __init__(self, container) -> None:
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="super_admin_manage_user",
            description=(
                "Super-admin tool to manage user subscriptions, status, and quotas bot-wide. "
                "Actions: set_plan (tier: FREE, PRO, PLUS, ULTRA with duration '0'=1w, '1'=1mo, '3'=3mo, '6'=6mo, '00'=remove), "
                "bot_ban (ban user from using bot everywhere), bot_unban, bot_disable, bot_enable, reset_quota, reset_memory, get_info."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "set_plan",
                            "bot_ban",
                            "bot_unban",
                            "bot_disable",
                            "bot_enable",
                            "reset_quota",
                            "reset_memory",
                            "get_info",
                        ],
                        "description": "The administrative action to perform.",
                    },
                    "target_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram user ID.",
                    },
                    "tier": {
                        "type": "string",
                        "enum": ["FREE", "PRO", "PLUS", "ULTRA"],
                        "description": "Subscription tier (for set_plan).",
                    },
                    "duration_code": {
                        "type": "string",
                        "description": "Duration code: '0'=1w, '1'=1mo, '3'=3mo, '6'=6mo, '00'=remove/revert, or none for permanent.",
                    },
                },
                "required": ["action", "target_user_id"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
    ) -> ToolResult:
        if user_telegram_id is None or not self._container.admin.is_super_admin(user_telegram_id):
            return ToolResult(success=False, content="دسترسی غیرمجاز: این ابزار فقط مخصوص سوپرادمین (مدیر ارشد) است.")

        action = arguments.get("action", "").strip().lower()
        target_id = arguments.get("target_user_id")
        if not target_id:
            return ToolResult(success=False, content="شناسه کاربر هدف (target_user_id) الزامی است.")
        target_tg_id = int(target_id)

        try:
            admin_svc = self._container.admin
            if action == "set_plan":
                tier = (arguments.get("tier") or "FREE").strip().upper()
                dur = arguments.get("duration_code")
                # Parse natural duration if passed as string like "1 month"
                if dur and not str(dur).isdigit() and str(dur) != "00":
                    dur_map = {"1w": "0", "1m": "1", "1 month": "1", "3m": "3", "3 months": "3", "6m": "6", "6 months": "6"}
                    dur = dur_map.get(str(dur).lower(), dur)
                change = await admin_svc.set_plan(user_telegram_id, target_tg_id, tier, str(dur) if dur else None)
                exp_str = f" تا تاریخ {change.expires_at.date().isoformat()}" if change.expires_at else " (دائمی)"
                return ToolResult(
                    success=True,
                    content=f"پلن اشتراک کاربر {target_tg_id} با موفقیت از {change.previous} به {change.new}{exp_str} تغییر یافت.",
                )

            elif action == "bot_ban":
                prev = await admin_svc.ban(user_telegram_id, target_tg_id)
                return ToolResult(success=True, content=f"کاربر {target_tg_id} در کل ربات مسدود (BANNED) شد.")

            elif action == "bot_unban":
                prev = await admin_svc.unban(user_telegram_id, target_tg_id)
                return ToolResult(success=True, content=f"کاربر {target_tg_id} در ربات رفع مسدودیت (ACTIVE) شد.")

            elif action == "bot_disable":
                prev = await admin_svc.disable(user_telegram_id, target_tg_id)
                return ToolResult(success=True, content=f"حساب کاربر {target_tg_id} غیرفعال (DISABLED) شد.")

            elif action == "bot_enable":
                prev = await admin_svc.enable(user_telegram_id, target_tg_id)
                return ToolResult(success=True, content=f"حساب کاربر {target_tg_id} فعال (ACTIVE) شد.")

            elif action == "reset_quota":
                changed = await admin_svc.reset_quota(user_telegram_id, target_tg_id)
                return ToolResult(success=True, content=f"سهمیه کاربر {target_tg_id} بازنشانی و صفر شد.")

            elif action == "reset_memory":
                deleted = await admin_svc.reset_memory(user_telegram_id, target_tg_id)
                return ToolResult(success=True, content=f"{deleted} حافظه ذخیره شده برای کاربر {target_tg_id} پاک شد.")

            elif action == "get_info":
                info = await admin_svc.get_user_info(user_telegram_id, target_tg_id)
                return ToolResult(
                    success=True,
                    content=(
                        f"اطلاعات کاربر:\n"
                        f"آیدی: {info['telegram_user_id']}\n"
                        f"یوزرنیم: @{info['username'] or '-'}\n"
                        f"اشتراک: {info['subscription_tier']}\n"
                        f"وضعیت: {info['status']}\n"
                        f"درخواست امروز: {info['daily_requests']} | این ماه: {info['monthly_requests']}\n"
                        f"توکن این ماه: {info['monthly_tokens']:,}"
                    ),
                )
            else:
                return ToolResult(success=False, content=f"عملیات ناشناخته: {action}")

        except Exception as exc:
            logger.warning("super_admin tool failed", extra={"action": action, "error": str(exc)[:200]})
            return ToolResult(success=False, content=f"خطا در اجرای عملیات سوپرادمین: {str(exc)[:150]}")


class GroupSettingsTool(Tool):
    """Tool to configure group-level personality, tone, emoji usage, and context limit."""

    def __init__(self, container) -> None:
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="customize_group_settings",
            description=(
                "Customize group settings and personality for this group. Allows group admins or super admin "
                "to adjust bot tone ('friendly', 'neutral', 'formal', 'rude', 'nerd', 'funny', 'sarcastic', 'serious'), "
                "emoji usage ('default', 'none', 'low', 'high', 'abundant'), humor, formality, response length, "
                "custom style instructions, or context limit."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "tone": {
                        "type": "string",
                        "enum": ["friendly", "neutral", "formal", "rude", "nerd", "funny", "sarcastic", "serious"],
                        "description": "Bot tone in this group (e.g., 'nerd', 'rude', 'friendly', 'sarcastic').",
                    },
                    "emoji_usage": {
                        "type": "string",
                        "enum": ["default", "none", "low", "high", "abundant"],
                        "description": "Level of emojis used in responses (e.g. 'none' for zero emojis, 'high'/'abundant' for more).",
                    },
                    "humor": {
                        "type": "string",
                        "enum": ["none", "low", "medium", "high"],
                        "description": "Humor level.",
                    },
                    "formality": {
                        "type": "string",
                        "enum": ["casual", "polite", "formal"],
                        "description": "Formality level.",
                    },
                    "response_length": {
                        "type": "string",
                        "enum": ["concise", "balanced", "detailed"],
                        "description": "Length of bot answers.",
                    },
                    "custom_style_instructions": {
                        "type": "string",
                        "description": "Specific persona instructions for this group (e.g. 'حرفه‌ای و فنی صحبت کن و از اصطلاحات کامپیوتری استفاده کن').",
                    },
                    "context_limit": {
                        "type": "integer",
                        "description": "Number of recent group messages kept in context (1..200).",
                    },
                    "welcome_enabled": {
                        "type": "boolean",
                        "description": "Enable or disable welcome greeting message for new members in this group.",
                    },
                    "welcome_timer": {
                        "type": "integer",
                        "description": "Auto-delete delay for welcome messages in seconds (e.g. 30, 60, 120, or 0 for never delete).",
                    },
                    "welcome_text": {
                        "type": "string",
                        "description": "Custom welcome message template. Can include {name}, {mention}, {username}, {title}, {bot_name}.",
                    },
                    "farewell_enabled": {
                        "type": "boolean",
                        "description": "Enable or disable farewell message when a member leaves the group.",
                    },
                    "farewell_timer": {
                        "type": "integer",
                        "description": "Auto-delete delay for farewell message in seconds.",
                    },
                    "farewell_text": {
                        "type": "string",
                        "description": "Custom farewell message template.",
                    },
                },
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
    ) -> ToolResult:
        if chat_id is None:
            return ToolResult(success=False, content="این ابزار فقط درون گروه‌ها قابل اجراست.")

        # Check authorization
        is_super = user_telegram_id is not None and self._container.admin.is_super_admin(user_telegram_id)
        if not is_super:
            bot = self._container.runtime_bot_getter() if hasattr(self._container, "runtime_bot_getter") else None
            if bot and user_telegram_id:
                try:
                    member = await bot.get_chat_member(chat_id, user_telegram_id)
                    if getattr(member, "status", "") not in ("administrator", "creator"):
                        return ToolResult(success=False, content="فقط مدیران این گروه یا مدیر ارشد اجازه تغییر تنظیمات دارند.")
                except Exception as exc:
                    return ToolResult(success=False, content=f"خطا در اعتبارسنجی دسترسی مدیر گروه: {str(exc)[:100]}")

        changes = []
        try:
            # Handle context limit if provided
            if "context_limit" in arguments and arguments["context_limit"] is not None:
                ctx = max(1, min(int(arguments["context_limit"]), 200))
                await self._container.groups.set_context_limit(chat_id, ctx)
                changes.append(f"محدودیت کانتکست: {ctx}")

            # Handle personality fields
            personality_fields = {
                k: arguments[k]
                for k in (
                    "tone",
                    "emoji_usage",
                    "humor",
                    "formality",
                    "response_length",
                    "custom_style_instructions",
                )
                if k in arguments and arguments[k] is not None
            }

            if personality_fields:
                updated_p = await self._container.groups.set_group_personality(chat_id, personality_fields)
                for k, v in personality_fields.items():
                    changes.append(f"{k}: {v}")

            # Handle welcome settings
            welcome_updates = {}
            if "welcome_enabled" in arguments and arguments["welcome_enabled"] is not None:
                welcome_updates["enabled"] = bool(arguments["welcome_enabled"])
            if "welcome_timer" in arguments and arguments["welcome_timer"] is not None:
                welcome_updates["timer"] = max(0, int(arguments["welcome_timer"]))
            if "welcome_text" in arguments and arguments["welcome_text"] is not None:
                welcome_updates["text"] = str(arguments["welcome_text"]).strip() or None

            if welcome_updates:
                from app.services.welcome import set_welcome_config
                await set_welcome_config(self._container, chat_id, welcome_updates)
                for k, v in welcome_updates.items():
                    changes.append(f"خوش‌آمدگویی {k}: {v}")

            # Handle farewell settings
            farewell_updates = {}
            if "farewell_enabled" in arguments and arguments["farewell_enabled"] is not None:
                farewell_updates["enabled"] = bool(arguments["farewell_enabled"])
            if "farewell_timer" in arguments and arguments["farewell_timer"] is not None:
                farewell_updates["timer"] = max(0, int(arguments["farewell_timer"]))
            if "farewell_text" in arguments and arguments["farewell_text"] is not None:
                farewell_updates["text"] = str(arguments["farewell_text"]).strip() or None

            if farewell_updates:
                from app.services.welcome import set_farewell_config
                await set_farewell_config(self._container, chat_id, farewell_updates)
                for k, v in farewell_updates.items():
                    changes.append(f"خداحافظی {k}: {v}")

            if not changes:
                return ToolResult(success=False, content="هیچ تنظیمی برای تغییر ارسال نشد.")

            summary = "، ".join(changes)
            return ToolResult(success=True, content=f"تنظیمات و شخصیت کسمگز برای این گروه با موفقیت به‌روزرسانی شد ({summary}).")

        except Exception as exc:
            logger.warning("customize_group_settings failed", extra={"error": str(exc)[:200]})
            return ToolResult(success=False, content=f"خطا در ثبت تنظیمات شخصیت گروه: {str(exc)[:150]}")


class PurgeMessagesTool(Tool):
    """Tool to delete recent messages in bulk from Telegram chat."""

    def __init__(self, bot_getter, container) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="purge_messages",
            description=(
                "Delete recent messages from a Telegram chat (up to 100). "
                "Only authorized group administrators or super-admins can execute this."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "count": {
                        "type": "integer",
                        "description": "Number of recent messages to delete (1 to 100).",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional Telegram chat ID. Defaults to current chat.",
                    },
                },
                "required": ["count"],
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
        bot = self._bot_getter()
        if bot is None:
            return ToolResult(success=False, content="Bot instance is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        if not target_chat:
            return ToolResult(success=False, content="chat_id is required.")

        raw_count = arguments.get("count", 1)
        try:
            count = max(1, min(int(raw_count), 100))
        except (ValueError, TypeError):
            return ToolResult(success=False, content="پارامتر count باید عدد صحیح معتبر باشد.")

        # Chat boundary check: only super-admin can target another chat
        if chat_id and target_chat != chat_id:
            is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
            if not is_super:
                return ToolResult(success=False, content="دسترسی غیرمجاز: مدیر گروه فقط مجاز به اجرای عملیات در گروه فعلی است.")

        # Permission check: super-admin or group admin
        if user_telegram_id is not None and self._container is not None:
            is_super = self._container.admin.is_super_admin(user_telegram_id)
            if not is_super:
                try:
                    member = await bot.get_chat_member(target_chat, user_telegram_id)
                    if getattr(member, "status", "") not in ("administrator", "creator"):
                        return ToolResult(success=False, content="دسترسی غیرمجاز: فقط مدیران گروه مجاز به پاکسازی پیام‌ها هستند.")
                    can_del = getattr(member, "can_delete_messages", True)
                    if getattr(member, "status", "") == "administrator" and not can_del:
                        return ToolResult(success=False, content="دسترسی غیرمجاز: شما اجازه حذف پیام در این گروه را ندارید.")
                except Exception as exc:
                    return ToolResult(success=False, content=f"خطا در بررسی دسترسی مدیر گروه: {str(exc)[:100]}")

        # Fetch recent messages from database
        message_ids: list[int] = []
        if self._container is not None:
            async with self._container.sessionmaker() as session:
                from app.database.repositories.bundle import Repositories
                repos = Repositories(session)
                recent_msgs = await repos.messages.get_recent(target_chat, count + 2)
                incoming_mid = metadata.get("incoming_message_id") if metadata else None
                message_ids = [
                    m.telegram_message_id for m in recent_msgs
                    if incoming_mid is None or m.telegram_message_id != incoming_mid
                ][-count:]

        # If not enough messages found in DB, fallback to relative range from incoming_message_id
        if not message_ids and metadata and metadata.get("incoming_message_id"):
            incoming_mid = metadata["incoming_message_id"]
            message_ids = [incoming_mid - i for i in range(1, count + 1) if incoming_mid - i > 0]

        if not message_ids:
            return ToolResult(success=False, content="هیچ پیامی برای حذف در تاریخچه اخیر این گفتگو یافت نشد.")

        deleted_count = 0
        failed_count = 0
        errors: list[str] = []

        # Attempt native bulk deletion first (aiogram Bot.delete_messages)
        bulk_succeeded = False
        if hasattr(bot, "delete_messages"):
            try:
                res = await bot.delete_messages(chat_id=target_chat, message_ids=message_ids)
                if res is True or res is None:
                    deleted_count = len(message_ids)
                    bulk_succeeded = True
            except Exception as exc:
                logger.info("bulk deleteMessages failed, falling back to sequential delete", extra={"error": str(exc)[:200]})
                errors.append(f"bulk_fallback: {str(exc)[:80]}")

        # Fallback to sequential deletion if bulk failed
        if not bulk_succeeded:
            for mid in message_ids:
                try:
                    await bot.delete_message(chat_id=target_chat, message_id=mid)
                    deleted_count += 1
                except Exception as exc:
                    failed_count += 1
                    err_msg = str(exc)[:80]
                    if err_msg not in errors:
                        errors.append(err_msg)

        # Clean up database records
        if deleted_count > 0 and self._container is not None and hasattr(self._container, "short_term"):
            try:
                await self._container.short_term.delete_messages(target_chat, message_ids[:deleted_count])
            except Exception:
                pass

        success = deleted_count > 0
        summary = f"تعداد {deleted_count} پیام با موفقیت از گفت‌وگو حذف شد."
        if failed_count > 0:
            summary += f" ({failed_count} پیام به دلیل محدودیت تلگرام حذف نشد)."

        return ToolResult(
            success=success,
            content=summary,
            metadata={
                "deleted_count": deleted_count,
                "failed_count": failed_count,
                "errors": errors,
                "chat_id": target_chat,
            },
        )


class GetBotStatsTool(Tool):
    """Tool to retrieve bot operational metrics and performance statistics."""

    def __init__(self, container) -> None:
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="get_bot_stats",
            description=(
                "Get comprehensive bot usage and operational statistics (users, groups, "
                "requests, tokens, latency, active models). Accessible to super-admin."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["global", "chat"],
                        "description": "Scope of stats: 'global' for whole system (admin only) or 'chat' for current chat.",
                    },
                },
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
        is_super = (
            user_telegram_id is not None
            and self._container.settings.admin_telegram_id is not None
            and int(user_telegram_id) == int(self._container.settings.admin_telegram_id)
        )
        scope = arguments.get("scope", "global")
        if not is_super and scope == "global":
            scope = "chat"

        if scope == "global" and is_super:
            snapshot = await self._container.metrics.full_snapshot()
            by_plan = ", ".join(f"{k}: {v}" for k, v in sorted(snapshot.get("usage_by_plan", {}).items())) or "-"
            by_group_type = ", ".join(f"{k}: {v}" for k, v in sorted(snapshot.get("groups_by_type", {}).items())) or "-"
            lat = snapshot.get("latency", {})
            lat_str = f"میانگین {lat.get('avg_ms', 0)}ms (حداکثر {lat.get('max_ms', 0)}ms)" if lat else "-"

            models_lines = []
            for m in snapshot.get("models", []):
                models_lines.append(f"  • {m['provider']}/{m['model']}: {m['requests']} req ({m['tokens_in']+m['tokens_out']:,} tokens)")
            models_summary = "\n".join(models_lines) if models_lines else "  -"

            content = (
                "📊 **آمار جامع سیستم (کسمگز)**\n\n"
                f"👥 **کاربران:**\n"
                f"• کل کاربران ثبت‌شده: {snapshot['total_users']}\n"
                f"• کاربران فعال ۲۴ ساعت اخیر: {snapshot.get('active_users_24h', '-')}\n"
                f"• کاربران فعال ۷ روز اخیر: {snapshot['active_users_7d']}\n"
                f"• توزیع پلن‌ها: {by_plan}\n\n"
                f"💬 **گفت‌وگوها و گروه‌ها:**\n"
                f"• کل گروه‌های ثبت‌شده: {snapshot['total_groups']}\n"
                f"• تفکیک نوع: {by_group_type}\n"
                f"• پیام‌های پردازش‌شده کل: {snapshot['messages_processed']:,}\n"
                f"• پیام‌های پردازش‌شده امروز: {snapshot.get('messages_today', '-')}\n\n"
                f"⚡ **عملکرد هوش مصنوعی:**\n"
                f"• کل درخواست‌های AI: {snapshot['ai_requests']}\n"
                f"• موفق: {snapshot['successful_requests']} | ناموفق: {snapshot['failed_requests']}\n"
                f"• توکن کل مصرفی: {snapshot['total_tokens']:,} (ورودی: {snapshot['tokens_in']:,} | خروجی: {snapshot['tokens_out']:,})\n"
                f"• تاخیر پاسخ (Latency): {lat_str}\n\n"
                f"🤖 **مدل‌ها و سرویس‌دهنده‌ها:**\n{models_summary}"
            )
            return ToolResult(success=True, content=content, metadata=snapshot)

        # Chat-specific stats
        if chat_id is None:
            return ToolResult(success=False, content="شناسه چت برای نمایش آمار گفت‌وگو در دسترس نیست.")

        group = await self._container.groups.get_by_chat_id(chat_id)
        if group is None:
            return ToolResult(success=False, content="اطلاعات این گروه یافت نشد.")

        async with self._container.sessionmaker() as session:
            from sqlalchemy import func, select
            from app.database.models import Message
            res = await session.execute(
                select(func.count(Message.id)).where(Message.chat_id == chat_id)
            )
            chat_msg_count = int(res.scalar_one() or 0)

        content = (
            f"📊 **آمار گفت‌وگوی جاری:**\n"
            f"• نام: {group.title or 'ناشناس'}\n"
            f"• نوع گفت‌وگو: {group.type}\n"
            f"• وضعیت ربات: {'فعال ✅' if group.bot_enabled else 'غیرفعال ❌'}\n"
            f"• محدودیت کانتکست: {group.context_limit or 'پیش‌فرض'}\n"
            f"• پیام‌های ثبت‌شده در تاریخچه: {chat_msg_count}\n"
        )
        return ToolResult(success=True, content=content, metadata={"chat_id": chat_id, "messages": chat_msg_count})


class ListActiveChatsTool(Tool):
    """Tool to list active chats tracked by the bot in the database."""

    def __init__(self, container) -> None:
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="list_active_chats",
            description=(
                "List groups, supergroups, and chats tracked by the bot in the database. "
                "Only authorized super-administrators can use this tool."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of chats to return (1 to 100, default 20).",
                    },
                    "chat_type": {
                        "type": "string",
                        "enum": ["all", "group", "supergroup", "channel", "private"],
                        "description": "Filter by chat type.",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Offset for pagination.",
                    },
                },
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
        is_super = (
            user_telegram_id is not None
            and self._container.settings.admin_telegram_id is not None
            and int(user_telegram_id) == int(self._container.settings.admin_telegram_id)
        )
        if not is_super:
            return ToolResult(success=False, content="دسترسی غیرمجاز: فقط مدیر ارشد سیستم مجاز به مشاهده فهرست گفت‌وگوها است.")

        raw_limit = arguments.get("limit", 20)
        try:
            limit = max(1, min(int(raw_limit), 100))
        except (ValueError, TypeError):
            limit = 20

        raw_offset = arguments.get("offset", 0)
        try:
            offset = max(0, int(raw_offset))
        except (ValueError, TypeError):
            offset = 0

        chat_type = str(arguments.get("chat_type", "all")).lower()
        chats = await self._container.groups.list_chats(limit=limit, offset=offset, chat_type=chat_type)

        if not chats:
            return ToolResult(success=True, content="هیچ گفت‌وگویی مطابق با معیارها یافت نشد.", metadata={"chats": []})

        lines = [f"📋 **فهرست گفت‌وگوهای ثبت‌شده (تعداد: {len(chats)})**:\n"]
        chat_data = []
        for g in chats:
            status_icon = "🟢" if g.bot_enabled else "🔴"
            dt = g.updated_at.strftime("%Y-%m-%d %H:%M") if hasattr(g.updated_at, "strftime") else "-"
            lines.append(f"{status_icon} **{g.title or 'بدون عنوان'}** | نوع: `{g.type}` | آیدی: `{g.telegram_chat_id}` | آخرین فعالیت: {dt}")
            chat_data.append({
                "chat_id": g.telegram_chat_id,
                "title": g.title,
                "type": g.type,
                "bot_enabled": g.bot_enabled,
                "updated_at": str(g.updated_at),
            })

        return ToolResult(success=True, content="\n".join(lines), metadata={"chats": chat_data, "limit": limit, "offset": offset})
