"""Telegram native Bot API tools for autonomous AI agent execution.

Provides native Telegram capabilities:
1. Chat & Group Management: get_chat_info, manage_chat (set_title, set_description, create_invite_link, leave)
2. Permissions & Member Inspection: inspect_chat_members (get_member, get_admins)
3. Interactive & Engagement: set_message_reaction, send_poll, copy_or_forward_message
4. Forum Topics: manage_forum_topic (create, close, reopen, edit)
5. Profile & Media: get_user_profile_photos, send_photo
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    InputChecklist,
    InputChecklistTask,
    ReactionTypeCustomEmoji,
    ReactionTypeEmoji,
    ReactionTypePaid,
)
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.database.base import session_scope
from app.database.repositories.bundle import Repositories
from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name
from app.utils.user_resolver import resolve_target_user

logger = get_logger(__name__)


def _is_caller_admin_or_super(
    user_telegram_id: int | None,
    chat_id: int | None,
    container: Any,
    member_status: str | None = None,
) -> bool:
    """Check whether caller is super admin or group admin."""
    if user_telegram_id is None:
        return False
    if container is not None and hasattr(container, "admin") and container.admin.is_super_admin(user_telegram_id):
        return True
    return member_status in ("creator", "administrator")


class ChatInfoTool(Tool):
    """Tool to inspect full details of a Telegram chat or group."""

    def __init__(self, bot_getter: Callable[[], Bot | None], container: Any = None) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="get_chat_info",
            description=(
                "Get full details and metadata of a Telegram chat or group (title, username, description/bio, "
                "member count, invite link, chat type). Use when asked about chat/group info or status."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional Telegram chat ID. Defaults to the current chat.",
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
        if target_chat is None:
            return ToolResult(success=False, content="chat_id is required.")

        # Chat boundary check
        if chat_id and target_chat != chat_id:
            is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
            if not is_super:
                return ToolResult(success=False, content="دسترسی غیرمجاز: امکان مشاهده مشخصات سایر گروه‌ها وجود ندارد.")

        try:
            chat = await bot.get_chat(target_chat)
            member_count = "نامشخص"
            try:
                count = await bot.get_chat_member_count(target_chat)
                member_count = str(count)
            except Exception:
                pass

            title = chat.title or chat.full_name or "بدون عنوان"
            username = f"@{chat.username}" if chat.username else "ندارد"
            desc = chat.description or chat.bio or "ندارد"
            invite = chat.invite_link or "ندارد"

            info_text = (
                f"📋 مشخصات چت/گروه:\n"
                f"• عنوان: {title}\n"
                f"• شناسه چت: {chat.id}\n"
                f"• نوع: {chat.type}\n"
                f"• نام کاربری: {username}\n"
                f"• تعداد اعضا: {member_count}\n"
                f"• توضیحات / بیو: {desc}\n"
                f"• لینک دعوت: {invite}"
            )
            return ToolResult(success=True, content=info_text)
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در دریافت اطلاعات چت: {exc.message}")
        except Exception as exc:
            logger.warning("get_chat_info failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در دریافت اطلاعات چت: {str(exc)[:150]}")


class ManageChatTool(Tool):
    """Tool to edit chat/group properties or leave chat."""

    def __init__(self, bot_getter: Callable[[], Bot | None], container: Any = None) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="manage_chat",
            description=(
                "Manage Telegram chat and group properties: change group title (set_title), "
                "change group description/bio (set_description), create an invite link (create_invite_link), "
                "or make the bot leave the chat (leave). Requires group admin or super admin privileges."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["set_title", "set_description", "create_invite_link", "leave"],
                        "description": "Action to perform on the chat.",
                    },
                    "title": {
                        "type": "string",
                        "description": "New title for the group (for set_title, max 128 characters).",
                    },
                    "description": {
                        "type": "string",
                        "description": "New description/bio for the group (for set_description, max 255 characters).",
                    },
                    "invite_name": {
                        "type": "string",
                        "description": "Optional name label for the invite link (for create_invite_link).",
                    },
                    "expire_hours": {
                        "type": "integer",
                        "description": "Number of hours until invite link expires (optional).",
                    },
                    "member_limit": {
                        "type": "integer",
                        "description": "Maximum number of users that can join using this link (optional, 1-99999).",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional Telegram chat ID. Defaults to current chat.",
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        action = (arguments.get("action") or "").strip().lower()

        # Permission check
        is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
        if not is_super:
            if target_chat != chat_id:
                return ToolResult(success=False, content="دسترسی غیرمجاز: مدیر فقط در چت فعلی مجاز به اجرای این عملیات است.")
            try:
                member = await bot.get_chat_member(chat_id, user_telegram_id)
                if getattr(member, "status", "") not in ("administrator", "creator"):
                    return ToolResult(success=False, content="دسترسی غیرمجاز: این عملیات فقط توسط مدیران یا مالک گروه قابل انجام است.")
            except Exception as exc:
                return ToolResult(success=False, content=f"خطا در بررسی دسترسی کاربر: {str(exc)[:100]}")

        try:
            if action == "set_title":
                title = (arguments.get("title") or "").strip()
                if not title:
                    return ToolResult(success=False, content="عنوان جدید گروه (title) الزامی است.")
                await bot.set_chat_title(chat_id=target_chat, title=title[:128])
                return ToolResult(success=True, content=f"عنوان گروه با موفقیت به «{title[:128]}» تغییر یافت.")

            elif action == "set_description":
                desc = (arguments.get("description") or "").strip()
                await bot.set_chat_description(chat_id=target_chat, description=desc[:255])
                return ToolResult(success=True, content="توضیحات و بیوگرافی گروه با موفقیت به‌روزرسانی شد.")

            elif action == "create_invite_link":
                name = arguments.get("invite_name")
                expire_hours = arguments.get("expire_hours")
                expire_date = None
                if expire_hours and isinstance(expire_hours, (int, float)) and expire_hours > 0:
                    expire_date = datetime.now(timezone.utc) + timedelta(hours=float(expire_hours))
                member_limit = arguments.get("member_limit")
                if member_limit is not None:
                    member_limit = max(1, min(99999, int(member_limit)))

                link = await bot.create_chat_invite_link(
                    chat_id=target_chat,
                    name=name,
                    expire_date=expire_date,
                    member_limit=member_limit,
                )
                return ToolResult(success=True, content=f"لینک دعوت با موفقیت ساخته شد:\n{link.invite_link}")

            elif action == "leave":
                await bot.leave_chat(chat_id=target_chat)
                return ToolResult(success=True, content="ربات با موفقیت طبق دستور از گروه خارج شد.")

            return ToolResult(success=False, content=f"عملیات ناشناخته '{action}'.")

        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام (احتمالاً ربات دسترسی لازم را ندارد): {exc.message}")
        except Exception as exc:
            logger.warning("manage_chat failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در اجرای عملیات مدیریت چت: {str(exc)[:150]}")


class InspectChatMembersTool(Tool):
    """Tool to inspect users and list administrators in a chat."""

    def __init__(self, bot_getter: Callable[[], Bot | None], container: Any = None) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="inspect_chat_members",
            description=(
                "Inspect user status and permissions in the current chat: check a specific user's rank/rights (get_member) "
                "or list all administrators and their custom titles (get_admins)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["get_member", "get_admins"],
                        "description": "Action: 'get_member' to inspect a specific user, 'get_admins' to list administrators.",
                    },
                    "target_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram user ID to inspect (for get_member). If user replied to someone, use that ID.",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional chat ID. Defaults to current chat.",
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        action = (arguments.get("action") or "").strip().lower()

        # Chat boundary check
        if target_chat != chat_id:
            is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
            if not is_super:
                return ToolResult(success=False, content="دسترسی غیرمجاز: مشاهده اطلاعات اعضا فقط برای چت فعلی مجاز است.")

        try:
            if action == "get_member":
                target_raw = arguments.get("target_user_id") or arguments.get("user") or arguments.get("query")
                reply_to_uid = metadata.get("reply_to_user_id") or metadata.get("target_user_id") if metadata else None
                sessionmaker = getattr(self._container, "sessionmaker", None)
                bot_id = getattr(bot, "id", None)

                target_id = await resolve_target_user(
                    chat_id=target_chat,
                    query=target_raw,
                    reply_to_user_id=reply_to_uid,
                    sessionmaker=sessionmaker,
                    bot_id=bot_id,
                )
                if not target_id:
                    target_id = user_telegram_id
                if not target_id:
                    return ToolResult(success=False, content="شناسه کاربر هدف (target_user_id) مشخص نشده است.")

                member = await bot.get_chat_member(target_chat, int(target_id))
                u = member.user
                name = format_display_name(u.first_name, u.last_name) or u.full_name
                username = f"@{u.username}" if u.username else "ندارد"
                status_fa = {
                    "creator": "مالک / سازنده گروه",
                    "administrator": "مدیر (Administrator)",
                    "member": "عضو عادی",
                    "restricted": "محدود شده / بی‌صدا",
                    "left": "ترک‌کرده / خارج‌شده",
                    "kicked": "مسدود شده (Ban)",
                }.get(member.status, member.status)

                custom_title = getattr(member, "custom_title", None) or "ندارد"
                res_lines = [
                    f"👤 اطلاعات عضو در گروه:",
                    f"• نام: {name}",
                    f"• شناسه: {u.id}",
                    f"• یوزرنیم: {username}",
                    f"• وضعیت/رتبه: {status_fa}",
                    f"• عنوان سفارشی: {custom_title}",
                ]
                return ToolResult(success=True, content="\n".join(res_lines), metadata={"user_id": u.id, "status": member.status})

            elif action == "get_admins":
                admins = await bot.get_chat_administrators(target_chat)
                lines = [f"🛡️ لیست مدیران چت ({len(admins)} نفر):"]
                for i, adm in enumerate(admins, 1):
                    u = adm.user
                    name = format_display_name(u.first_name, u.last_name) or u.full_name
                    username = f"@{u.username}" if u.username else ""
                    role = "مالک" if adm.status == "creator" else "مدیر"
                    custom_title = getattr(adm, "custom_title", None)
                    tag = f" ({custom_title})" if custom_title else ""
                    lines.append(f"{i}. {name} {username} [ID: {u.id}] — {role}{tag}")
                return ToolResult(success=True, content="\n".join(lines), metadata={"admin_count": len(admins)})

            return ToolResult(success=False, content=f"عملیات ناشناخته '{action}'.")

        except TelegramBadRequest as exc:
            logger.warning("inspect_chat_members bad request: %s", exc)
            return ToolResult(success=False, content=f"خطای تلگرام: کاربر یا چت مورد نظر یافت نشد ({exc})", metadata={"error": str(exc)})
        except TelegramForbiddenError as exc:
            logger.warning("inspect_chat_members forbidden: %s", exc)
            return ToolResult(success=False, content="ربات دسترسی لازم برای مشاهده اعضا یا مدیران این گروه را ندارد.", metadata={"error": str(exc)})
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام: {str(exc)}", metadata={"error": str(exc)})
        except Exception as exc:
            logger.warning("inspect_chat_members failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در بررسی اعضای چت: {str(exc)[:150]}", metadata={"error": str(exc)})


class MessageReactionTool(Tool):
    """Tool to react with emoji, custom emoji, or paid reactions to Telegram messages."""

    def __init__(self, bot_getter: Callable[[], Bot | None]) -> None:
        self._bot_getter = bot_getter

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="set_message_reaction",
            description=(
                "React to a Telegram message with an emoji (e.g. 👍, 🔥, ❤️, 😂, 👏, 🎉, ⚡, 🤯, 🤝, etc.), "
                "custom emoji, or Telegram Stars paid reaction. Pass empty string to remove reaction."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "emoji": {
                        "type": "string",
                        "description": "Emoji to react with (e.g. 👍, 🔥, 😂, ❤️, 👏, 🎉, ⚡). Empty string removes existing reaction.",
                    },
                    "reaction_type": {
                        "type": "string",
                        "enum": ["emoji", "custom_emoji", "paid"],
                        "description": "Type of reaction: emoji (default), custom_emoji, or paid (Telegram Stars).",
                    },
                    "custom_emoji_id": {
                        "type": "string",
                        "description": "Unique identifier of the custom emoji (when reaction_type is custom_emoji).",
                    },
                    "is_paid": {
                        "type": "boolean",
                        "description": "Whether this is a paid Telegram Stars reaction.",
                    },
                    "message_id": {
                        "type": "integer",
                        "description": "Message ID to react to. Defaults to replied message or current incoming message.",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional chat ID. Defaults to current chat.",
                    },
                },
                "required": [],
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        msg_id = arguments.get("message_id")
        if not msg_id and metadata:
            msg_id = metadata.get("reply_to_message_id") or metadata.get("incoming_message_id")
        if not msg_id:
            return ToolResult(success=False, content="شناسه پیام (message_id) برای ثبت ری‌اکشن الزامی است.")

        from app.utils.text import sanitize_reaction_emoji

        raw_emoji = (arguments.get("emoji") or "").strip()
        reaction_type = (arguments.get("reaction_type") or "").strip().lower()
        custom_emoji_id = arguments.get("custom_emoji_id")
        is_paid = arguments.get("is_paid")
        is_paid_val = bool(is_paid) if not isinstance(is_paid, str) else is_paid.lower() in ("true", "1", "yes")

        if is_paid_val or reaction_type == "paid" or raw_emoji.lower() in ("paid", "star") or raw_emoji == "⭐":
            reactions = [ReactionTypePaid()]
            status_desc = "ری‌اکشن ستاره‌ای (Paid Reaction)"
        elif custom_emoji_id:
            reactions = [ReactionTypeCustomEmoji(custom_emoji_id=str(custom_emoji_id))]
            status_desc = f"ری‌اکشن کاستوم ایموجی ({custom_emoji_id})"
        elif reaction_type == "custom_emoji" and raw_emoji:
            reactions = [ReactionTypeCustomEmoji(custom_emoji_id=str(raw_emoji))]
            status_desc = f"ری‌اکشن کاستوم ایموجی ({raw_emoji})"
        elif raw_emoji:
            sanitized = sanitize_reaction_emoji(raw_emoji) or raw_emoji
            reactions = [ReactionTypeEmoji(emoji=sanitized)] if sanitized else []
            status_desc = f"ری‌اکشن {raw_emoji}"
        else:
            reactions = []
            status_desc = ""

        try:
            await bot.set_message_reaction(
                chat_id=target_chat,
                message_id=int(msg_id),
                reaction=reactions,
            )
            status_text = f"{status_desc} با موفقیت روی پیام ثبت شد." if reactions else "ری‌اکشن از پیام برداشته شد."
            return ToolResult(success=True, content=status_text)
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در ثبت ری‌اکشن: {exc.message}")
        except Exception as exc:
            logger.warning("set_message_reaction failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در ثبت ری‌اکشن: {str(exc)[:150]}")


class SendPollTool(Tool):
    """Tool to create and send native Telegram polls and quizzes."""

    def __init__(self, bot_getter: Callable[[], Bot | None]) -> None:
        self._bot_getter = bot_getter

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="send_poll",
            description=(
                "Create and send a native Telegram poll or quiz in the current chat. "
                "Supports regular polls and quizzes with explanation."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "Poll question text (max 300 characters).",
                    },
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of 2 to 10 choices/options for the poll (each max 100 characters).",
                    },
                    "is_anonymous": {
                        "type": "boolean",
                        "description": "Whether votes are anonymous. Defaults to true.",
                    },
                    "poll_type": {
                        "type": "string",
                        "enum": ["regular", "quiz"],
                        "description": "Poll type: 'regular' for voting or 'quiz' for educational questions. Defaults to 'regular'.",
                    },
                    "correct_option_id": {
                        "type": "integer",
                        "description": "0-based index of correct option (required if poll_type is quiz).",
                    },
                    "explanation": {
                        "type": "string",
                        "description": "Explanation shown when a user selects wrong answer in quiz mode (max 200 chars).",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional chat ID. Defaults to current chat.",
                    },
                },
                "required": ["question", "options"],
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        question = (arguments.get("question") or "").strip()
        options = arguments.get("options") or []
        if not question or not isinstance(options, list) or len(options) < 2:
            return ToolResult(success=False, content="صورت سوال (question) و حداقل ۲ گزینه پاسخ (options) الزامی است.")

        clean_options = [str(opt).strip()[:100] for opt in options[:10] if str(opt).strip()]
        if len(clean_options) < 2:
            return ToolResult(success=False, content="حداقل ۲ گزینه معتبر الزامی است.")

        poll_type = arguments.get("poll_type", "regular").lower()
        if poll_type not in ("regular", "quiz"):
            poll_type = "regular"

        is_anonymous = bool(arguments.get("is_anonymous", True))
        correct_option_id = arguments.get("correct_option_id")
        explanation = arguments.get("explanation")

        poll_kwargs: dict[str, Any] = {
            "chat_id": target_chat,
            "question": question[:300],
            "options": clean_options,
            "is_anonymous": is_anonymous,
            "type": poll_type,
        }
        if poll_type == "quiz" and correct_option_id is not None:
            # aiogram 3.27+ prefers correct_option_ids (list); the singular
            # correct_option_id is deprecated but still accepted.
            poll_kwargs["correct_option_ids"] = [int(correct_option_id)]
            if explanation:
                poll_kwargs["explanation"] = str(explanation)[:200]

        thread_id = metadata.get("message_thread_id") if metadata else None
        if thread_id:
            poll_kwargs["message_thread_id"] = thread_id

        try:
            msg = await bot.send_poll(**poll_kwargs)
            return ToolResult(success=True, content=f"نظرسنجی با موفقیت در چت ارسال شد (شناسه پیام: {msg.message_id}).")
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در ارسال نظرسنجی: {exc.message}")
        except Exception as exc:
            logger.warning("send_poll failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در ارسال نظرسنجی: {str(exc)[:150]}")


class ForumTopicTool(Tool):
    """Tool to manage topics in Telegram forum supergroups."""

    def __init__(self, bot_getter: Callable[[], Bot | None], container: Any = None) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="manage_forum_topic",
            description=(
                "Manage forum topics in Telegram supergroups with topics/forum enabled: "
                "create a new topic (create), close a topic (close), reopen a topic (reopen), or edit topic name (edit). "
                "Requires group admin or super admin rights."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "close", "reopen", "edit"],
                        "description": "Topic action to perform.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Topic name (required for create and edit, max 128 characters).",
                    },
                    "message_thread_id": {
                        "type": "integer",
                        "description": "Topic thread ID (required for close, reopen, and edit).",
                    },
                    "icon_color": {
                        "type": "integer",
                        "description": "Color of topic icon in RGB format (for create, optional).",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional chat ID. Defaults to current chat.",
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        action = (arguments.get("action") or "").strip().lower()

        is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
        if not is_super:
            if target_chat != chat_id:
                return ToolResult(success=False, content="دسترسی غیرمجاز: مدیریت تاپیک فقط در چت فعلی مجاز است.")
            try:
                member = await bot.get_chat_member(chat_id, user_telegram_id)
                if getattr(member, "status", "") not in ("administrator", "creator"):
                    return ToolResult(success=False, content="دسترسی غیرمجاز: فقط مدیران گروه مجاز به مدیریت تاپیک‌ها هستند.")
            except Exception as exc:
                return ToolResult(success=False, content=f"خطا در بررسی دسترسی: {str(exc)[:100]}")

        thread_id = arguments.get("message_thread_id")
        if not thread_id and metadata:
            thread_id = metadata.get("message_thread_id")

        try:
            if action == "create":
                name = (arguments.get("name") or "").strip()
                if not name:
                    return ToolResult(success=False, content="نام تاپیک (name) برای ساخت تاپیک الزامی است.")
                icon_color = arguments.get("icon_color")
                topic = await bot.create_forum_topic(
                    chat_id=target_chat,
                    name=name[:128],
                    icon_color=int(icon_color) if icon_color is not None else None,
                )
                return ToolResult(
                    success=True,
                    content=f"تاپیک جدید با عنوان «{topic.name}» و شناسه {topic.message_thread_id} با موفقیت ایجاد شد.",
                )

            if not thread_id:
                return ToolResult(success=False, content="شناسه تاپیک (message_thread_id) برای این عملیات الزامی است.")
            t_id = int(thread_id)

            if action == "close":
                await bot.close_forum_topic(chat_id=target_chat, message_thread_id=t_id)
                return ToolResult(success=True, content=f"تاپیک با شناسه {t_id} با موفقیت بسته شد.")

            elif action == "reopen":
                await bot.reopen_forum_topic(chat_id=target_chat, message_thread_id=t_id)
                return ToolResult(success=True, content=f"تاپیک با شناسه {t_id} با موفقیت مجدداً باز شد.")

            elif action == "edit":
                name = (arguments.get("name") or "").strip()
                if not name:
                    return ToolResult(success=False, content="نام جدید تاپیک (name) الزامی است.")
                await bot.edit_forum_topic(chat_id=target_chat, message_thread_id=t_id, name=name[:128])
                return ToolResult(success=True, content=f"نام تاپیک {t_id} با موفقیت به «{name[:128]}» تغییر یافت.")

            return ToolResult(success=False, content=f"عملیات ناشناخته '{action}'.")

        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در مدیریت تاپیک: {exc.message}")
        except Exception as exc:
            logger.warning("manage_forum_topic failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در مدیریت تاپیک: {str(exc)[:150]}")


class UserProfilePhotosTool(Tool):
    """Tool to inspect profile photos of a Telegram user."""

    def __init__(self, bot_getter: Callable[[], Bot | None]) -> None:
        self._bot_getter = bot_getter

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="get_user_profile_photos",
            description="Get profile photos count and largest photo file IDs of a Telegram user.",
            parameters={
                "type": "object",
                "properties": {
                    "target_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram user ID. Defaults to replied user or current user.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max photos to inspect (1-10, default 3).",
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

        target_user = arguments.get("target_user_id")
        if not target_user and metadata:
            target_user = metadata.get("reply_to_user_id") or metadata.get("target_user_id")
        if not target_user:
            target_user = user_telegram_id
        if not target_user:
            return ToolResult(success=False, content="شناسه کاربر مشخص نیست.")

        limit = max(1, min(10, int(arguments.get("limit", 3))))

        try:
            photos = await bot.get_user_profile_photos(user_id=int(target_user), limit=limit)
            if not photos.photos:
                return ToolResult(success=True, content=f"کاربر {target_user} هیچ عکس پروفایل عمومی ندارد.")

            lines = [f"📸 کاربر {target_user} در مجموع {photos.total_count} عکس پروفایل دارد:"]
            for i, photo_sizes in enumerate(photos.photos, 1):
                largest = photo_sizes[-1]
                lines.append(f"• عکس {i}: ابعاد {largest.width}x{largest.height} (file_id: {largest.file_id})")
            return ToolResult(success=True, content="\n".join(lines))
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در دریافت عکس پروفایل: {exc.message}")
        except Exception as exc:
            logger.warning("get_user_profile_photos failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در دریافت عکس پروفایل: {str(exc)[:150]}")


class SendPhotoTool(Tool):
    """Tool to send photos/images to Telegram chats."""

    def __init__(self, bot_getter: Callable[[], Bot | None]) -> None:
        self._bot_getter = bot_getter

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="send_photo",
            description="Send an image/photo to the current Telegram chat using a URL or file ID, with optional caption.",
            parameters={
                "type": "object",
                "properties": {
                    "photo": {
                        "type": "string",
                        "description": "Image URL (http/https) or Telegram photo file_id.",
                    },
                    "caption": {
                        "type": "string",
                        "description": "Optional caption for the photo (max 1024 characters).",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional chat ID. Defaults to current chat.",
                    },
                },
                "required": ["photo"],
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        photo = (arguments.get("photo") or "").strip()
        if not photo:
            return ToolResult(success=False, content="آدرس تصویر یا شناسه فایل (photo) الزامی است.")

        caption = arguments.get("caption")
        thread_id = metadata.get("message_thread_id") if metadata else None

        send_kwargs: dict[str, Any] = {
            "chat_id": target_chat,
            "photo": photo,
            "caption": str(caption)[:1024] if caption else None,
        }
        if thread_id:
            send_kwargs["message_thread_id"] = thread_id

        try:
            msg = await bot.send_photo(**send_kwargs)
            return ToolResult(success=True, content=f"تصویر با موفقیت در چت ارسال شد (شناسه پیام: {msg.message_id}).")
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در ارسال عکس: {exc.message}")
        except Exception as exc:
            logger.warning("send_photo failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در ارسال عکس: {str(exc)[:150]}")


class CopyOrForwardMessageTool(Tool):
    """Tool to copy or forward a message across or within Telegram chats."""

    def __init__(self, bot_getter: Callable[[], Bot | None], container: Any = None) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="copy_or_forward_message",
            description="Copy or forward a message in Telegram (either within the chat or between chats).",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["copy", "forward"],
                        "description": "'copy' sends content without forward header; 'forward' includes original sender header.",
                    },
                    "message_id": {
                        "type": "integer",
                        "description": "Telegram message ID to copy/forward. Defaults to replied message ID.",
                    },
                    "from_chat_id": {
                        "type": "integer",
                        "description": "Source chat ID. Defaults to current chat.",
                    },
                    "to_chat_id": {
                        "type": "integer",
                        "description": "Destination chat ID. Defaults to current chat.",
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        action = (arguments.get("action") or "copy").strip().lower()
        from_chat = arguments.get("from_chat_id") or chat_id
        to_chat = arguments.get("to_chat_id") or chat_id
        msg_id = arguments.get("message_id")
        if not msg_id and metadata:
            msg_id = metadata.get("reply_to_message_id") or metadata.get("incoming_message_id")

        if not msg_id:
            return ToolResult(success=False, content="شناسه پیام (message_id) برای کپی یا فوروارد الزامی است.")

        # Chat boundary check
        is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
        if not is_super and (from_chat != chat_id or to_chat != chat_id):
            return ToolResult(success=False, content="دسترسی غیرمجاز: کپی یا فوروارد فقط در چت فعلی مجاز است.")

        try:
            if action == "forward":
                msg = await bot.forward_message(chat_id=to_chat, from_chat_id=from_chat, message_id=int(msg_id))
                return ToolResult(success=True, content=f"پیام با موفقیت فوروارد شد (شناسه پیام جدید: {msg.message_id}).")
            else:
                msg = await bot.copy_message(chat_id=to_chat, from_chat_id=from_chat, message_id=int(msg_id))
                return ToolResult(success=True, content=f"پیام با موفقیت کپی و ارسال شد (شناسه پیام جدید: {msg.message_id}).")
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در کپی/فوروارد: {exc.message}")
        except Exception as exc:
            logger.warning("copy_or_forward_message failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در کپی یا فوروارد: {str(exc)[:150]}")


class ReadChatHistoryTool(Tool):
    """Tool to read deeper historical messages in the chat on demand (up to 100 messages)."""

    def __init__(self, sessionmaker: async_sessionmaker, container: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="read_chat_history",
            description=(
                "Read deeper past messages in the current chat or group on demand (up to 100 recent messages). "
                "Use when user asks to summarize recent discussions, check what people said earlier, find past messages, or review recent chat activity."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Number of recent messages to read (10 to 100, default 30).",
                    },
                    "query": {
                        "type": "string",
                        "description": "Optional search keyword to filter messages by topic or content.",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional chat ID. Defaults to current chat.",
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
        target_chat = arguments.get("chat_id") or chat_id
        if target_chat is None:
            return ToolResult(success=False, content="شناسه چت (chat_id) مشخص نیست.")

        # Chat boundary check
        is_super = user_telegram_id is not None and self._container is not None and self._container.admin.is_super_admin(user_telegram_id)
        if not is_super and target_chat != chat_id:
            return ToolResult(success=False, content="دسترسی غیرمجاز: مطالعه تاریخچه سایر چت‌ها امکان‌پذیر نیست.")

        raw_limit = arguments.get("limit", 30)
        try:
            limit = max(5, min(100, int(raw_limit)))
        except (ValueError, TypeError):
            limit = 30

        query = (arguments.get("query") or "").strip().lower()

        try:
            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                messages = await repos.messages.get_recent(target_chat, limit)

            if not messages:
                return ToolResult(success=True, content="هیچ پیامی در تاریخچه این چت ثبت نشده است.")

            lines = []
            structured_messages = []
            for m in messages:
                text = (m.text or "").strip()
                if not text:
                    continue
                if query and query not in text.lower():
                    continue

                user_id = m.telegram_user_id
                sender_name = m.display_name or (f"@{m.username}" if m.username else "کاربر")
                username_str = m.username or ""

                date_val = getattr(m, "sent_at", None) or getattr(m, "created_at", None)
                date_str = date_val.strftime("%Y-%m-%d %H:%M:%S") if date_val else ""
                time_str = date_val.strftime("%H:%M") if date_val else ""

                structured_messages.append({
                    "message_id": m.telegram_message_id,
                    "user_id": user_id,
                    "sender_name": sender_name,
                    "username": username_str,
                    "text": text,
                    "date": date_str,
                })

                prefix = f"[{time_str}] " if time_str else ""
                uid_tag = f"[ID: {user_id}] " if user_id else ""
                handle_tag = f" (@{username_str})" if username_str else ""
                lines.append(f"{prefix}{uid_tag}{sender_name}{handle_tag}: {text[:150]}")

            if not lines:
                return ToolResult(
                    success=True,
                    content=f"پیامی مطابق با عبارت «{query}» در {limit} پیام اخیر یافت نشد.",
                    metadata={"messages": []},
                )

            header = f"📜 متن {len(lines)} پیام اخیر چت:\n"
            content = header + "\n".join(lines)
            if len(content) > 3000:
                content = content[:2900] + "\n...[ادامه پیام‌ها خلاصه شد]"
            return ToolResult(
                success=True,
                content=content,
                metadata={"messages": structured_messages, "count": len(structured_messages)},
            )
        except Exception as exc:
            logger.warning("read_chat_history failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در مطالعه تاریخچه چت: {str(exc)[:150]}")


class SendChecklistTool(Tool):
    """Tool to create and send interactive Telegram checklists (InputChecklist)."""

    def __init__(self, bot_getter: Callable[[], Bot | None] | Bot) -> None:
        if callable(bot_getter):
            self._bot_getter = bot_getter
        else:
            self._bot_getter = lambda: bot_getter

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="send_checklist",
            description="Send an interactive checklist to a Telegram chat or business connection.",
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Title of the checklist.",
                    },
                    "tasks": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of task descriptions for the checklist.",
                    },
                    "others_can_add_tasks": {
                        "type": "boolean",
                        "description": "Whether other chat members can add tasks to the checklist. Defaults to true.",
                        "default": True,
                    },
                    "others_can_mark_tasks_as_done": {
                        "type": "boolean",
                        "description": "Whether other chat members can check off tasks. Defaults to true.",
                        "default": True,
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Optional target chat ID. Defaults to current chat.",
                    },
                    "business_connection_id": {
                        "type": "string",
                        "description": "Optional Telegram Business connection ID.",
                    },
                },
                "required": ["title", "tasks"],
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
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        title = (arguments.get("title") or "").strip()
        tasks_raw = arguments.get("tasks") or []
        if not title:
            return ToolResult(success=False, content="عنوان چک‌لیست (title) الزامی است.")
        if not tasks_raw or not isinstance(tasks_raw, list):
            return ToolResult(success=False, content="لیست وظایف چک‌لیست (tasks) باید حداقل شامل ۱ مورد باشد.")

        target_chat = arguments.get("chat_id") or chat_id
        others_can_add = arguments.get("others_can_add_tasks", True)
        if others_can_add is None:
            others_can_add = True
        others_can_mark = arguments.get("others_can_mark_tasks_as_done", True)
        if others_can_mark is None:
            others_can_mark = True

        task_objects: list[InputChecklistTask] = []
        for idx, item in enumerate(tasks_raw):
            if isinstance(item, dict):
                tid = int(item.get("id", idx + 1))
                text = str(item.get("text", "")).strip()
            else:
                tid = idx + 1
                text = str(item).strip()
            if text:
                task_objects.append(InputChecklistTask(id=tid, text=text))

        if not task_objects:
            return ToolResult(success=False, content="هیچ تسک معتبری در لیست وظایف ارائه نشد.")

        checklist = InputChecklist(
            title=title,
            tasks=task_objects,
            others_can_add_tasks=others_can_add,
            others_can_mark_tasks_as_done=others_can_mark,
        )

        try:
            conn_id = arguments.get("business_connection_id") or (metadata and metadata.get("business_connection_id"))
            if conn_id:
                sent_msg = await bot.send_checklist(
                    business_connection_id=str(conn_id),
                    chat_id=target_chat,
                    checklist=checklist,
                )
            else:
                try:
                    sent_msg = await bot.send_checklist(
                        chat_id=target_chat,
                        checklist=checklist,
                    )
                except TypeError:
                    sent_msg = await bot.send_checklist(
                        business_connection_id="",
                        chat_id=target_chat,
                        checklist=checklist,
                    )
            msg_id = getattr(sent_msg, "message_id", None)
            return ToolResult(
                success=True,
                content=f"چک‌لیست «{title}» با {len(task_objects)} وظیفه با موفقیت ایجاد شد.",
                metadata={"message_id": msg_id, "tasks_count": len(task_objects), "checklist": checklist},
            )
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در ارسال چک‌لیست: {exc.message}")
        except Exception as exc:
            logger.warning("send_checklist failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در ایجاد چک‌لیست: {str(exc)[:150]}")


class ChatBoostsTool(Tool):
    """Tool to inspect Telegram Chat Boosts status and boosts applied by a specific user."""

    def __init__(self, bot_getter: Callable[[], Bot | None] | Bot, container: Any = None) -> None:
        if callable(bot_getter):
            self._bot_getter = bot_getter
        else:
            self._bot_getter = lambda: bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="chat_boosts",
            description="Inspect Telegram Chat Boosts status and boosts applied by a user to a channel or supergroup.",
            parameters={
                "type": "object",
                "properties": {
                    "user_id": {
                        "type": ["integer", "string"],
                        "description": "User ID or username to check boosts for. Defaults to current caller.",
                    },
                    "chat_id": {
                        "type": "integer",
                        "description": "Target chat ID (channel or supergroup). Defaults to current chat.",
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
        if bot is None or chat_id is None:
            return ToolResult(success=False, content="Bot instance or chat_id is unavailable.")

        target_chat = arguments.get("chat_id") or chat_id
        raw_user = arguments.get("user_id")
        if raw_user is None:
            raw_user = user_telegram_id
        if not raw_user:
            return ToolResult(success=False, content="شناسه کاربر (user_id) برای بررسی بوست الزامی است.")

        target_user_id: int | None = None
        if isinstance(raw_user, int):
            target_user_id = raw_user
        elif isinstance(raw_user, str):
            cleaned = raw_user.strip()
            if cleaned.lstrip("-").isdigit():
                target_user_id = int(cleaned)
            elif self._container is not None and chat_id is not None:
                try:
                    res = await resolve_target_user(
                        chat_id=chat_id,
                        query=cleaned,
                        sessionmaker=getattr(self._container, "sessionmaker", None),
                    )
                    if res:
                        target_user_id = res
                except Exception:
                    pass

        if target_user_id is None:
            try:
                target_user_id = int(raw_user)
            except (ValueError, TypeError):
                return ToolResult(success=False, content=f"امکان تشخیص شناسه کاربری «{raw_user}» وجود ندارد.")

        if self._container is not None and target_chat != chat_id:
            if not _is_caller_admin_or_super(user_telegram_id, chat_id, self._container):
                return ToolResult(success=False, content="دسترسی غیرمجاز: امکان بررسی بوست سایر چت‌ها وجود ندارد.")

        try:
            boosts_obj = await bot.get_user_chat_boosts(chat_id=target_chat, user_id=target_user_id)
            boosts_list = getattr(boosts_obj, "boosts", []) or []
            count = len(boosts_list)
            if count == 0:
                return ToolResult(
                    success=True,
                    content=f"کاربر {target_user_id} هیچ بوستی روی چت {target_chat} ثبت نکرده است.",
                    metadata={"user_id": target_user_id, "chat_id": target_chat, "boost_count": 0, "boosts": []},
                )

            lines = [f"🚀 کاربر {target_user_id} دارای {count} بوست در این چت است:"]
            details = []
            for b in boosts_list:
                bid = getattr(b, "boost_id", "-")
                exp_dt = getattr(b, "expiration_date", "-")
                source = getattr(b, "source", None)
                source_type = getattr(source, "source", type(source).__name__ if source else "unknown")
                lines.append(f"• بوست `{bid}` | نوع: {source_type} | انقضا: {exp_dt}")
                details.append({"boost_id": bid, "source": source_type, "expiration": str(exp_dt)})

            return ToolResult(
                success=True,
                content="\n".join(lines),
                metadata={"user_id": target_user_id, "chat_id": target_chat, "boost_count": count, "boosts": details},
            )
        except TelegramAPIError as exc:
            return ToolResult(success=False, content=f"خطای تلگرام در بررسی بوست چت: {exc.message}")
        except Exception as exc:
            logger.warning("get_user_chat_boosts failed: %s", exc)
            return ToolResult(success=False, content=f"خطا در بررسی بوست چت: {str(exc)[:150]}")
