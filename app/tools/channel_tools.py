"""Channel and broadcast management tools for Telegram channels and supergroups."""

from __future__ import annotations

from typing import Any, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

from app.services.group_activation import get_or_create_chat_link
from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


def _parse_channel_target(raw: str | int | None) -> int | str | None:
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    if s.startswith("@"):
        return s
    if (s.startswith("-") and s[1:].isdigit()) or s.isdigit():
        return int(s)
    return s


class ChannelManagementTool(Tool):
    """Tool to publish posts and manage Telegram channels where the bot is an admin."""

    def __init__(
        self, bot_getter: Callable[[], Bot | None], container: Any = None
    ) -> None:
        self._bot_getter = bot_getter
        self._container = container

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="manage_channel",
            description=(
                "Manage Telegram channels and supergroups where the bot is an admin. "
                "Actions: 'post_message' (publish formatted text, news, or announcements to a channel), "
                "'get_channel_info' (inspect channel details, subscriber count, permissions), "
                "'create_invite_link' (create or export an invite link), "
                "'pin_message' (pin a post by message_id)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "post_message",
                            "get_channel_info",
                            "create_invite_link",
                            "pin_message",
                        ],
                        "description": "Channel action to perform.",
                    },
                    "channel": {
                        "type": "string",
                        "description": "Target channel username (e.g. '@mychannel') or numeric chat ID (e.g. '-100123456789').",
                    },
                    "text": {
                        "type": "string",
                        "description": "Message text to publish for 'post_message'. Supports HTML/Markdown formatting.",
                    },
                    "message_id": {
                        "type": "integer",
                        "description": "Telegram message ID for 'pin_message'.",
                    },
                },
                "required": ["action", "channel"],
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

        action = arguments.get("action")
        target = _parse_channel_target(arguments.get("channel"))
        if not target:
            return ToolResult(
                success=False,
                content="Target channel username or chat ID is required.",
            )

        # Check authorization: user must be super admin or admin of the target channel
        is_super = False
        if user_telegram_id and self._container is not None and hasattr(self._container, "admin"):
            is_super = self._container.admin.is_super_admin(user_telegram_id)

        if not is_super:
            if not user_telegram_id:
                return ToolResult(
                    success=False,
                    content="Unauthorized: user identity required for channel management.",
                )
            try:
                member = await bot.get_chat_member(target, user_telegram_id)
                if getattr(member, "status", "") not in ("creator", "administrator"):
                    return ToolResult(
                        success=False,
                        content="دسترسی غیرمجاز: فقط سازنده یا مدیران کانال اجازه مدیریت آن را دارند.",
                    )
            except Exception as exc:
                return ToolResult(
                    success=False,
                    content=f"امکان دسترسی به کانال {target} وجود ندارد یا ربات عضو آن نیست: {exc}",
                )

        try:
            if action == "post_message":
                text = (arguments.get("text") or "").strip()
                if not text:
                    return ToolResult(
                        success=False, content="متن پیام برای ارسال در کانال الزامی است."
                    )
                sent = await bot.send_message(chat_id=target, text=text, parse_mode="HTML")
                channel_repr = f"@{target.lstrip('@')}" if isinstance(target, str) and target.startswith("@") else str(target)
                return ToolResult(
                    success=True,
                    content=f"✅ پیام با موفقیت در کانال {channel_repr} منتشر شد (شناسه پیام: {sent.message_id}).",
                )

            elif action == "get_channel_info":
                chat = await bot.get_chat(target)
                count = await bot.get_chat_member_count(target)
                me = await bot.get_chat_member(target, bot.id)
                link = await get_or_create_chat_link(bot, chat.id, chat.username)

                can_post = getattr(me, "can_post_messages", False) or me.status == "creator"
                can_edit = getattr(me, "can_edit_messages", False) or me.status == "creator"
                can_delete = getattr(me, "can_delete_messages", False) or me.status == "creator"
                can_pin = getattr(me, "can_pin_messages", False) or me.status == "creator"

                info_lines = [
                    f"📢 اطلاعات کانال: {chat.title or 'بدون نام'}",
                    f"• شناسه عددی: {chat.id}",
                    f"• نام کاربری: @{chat.username}" if chat.username else "• نام کاربری: عمومی نیست",
                    f"• تعداد مشترکین: {count:,}",
                    f"• نوع: {chat.type}",
                    f"• توضیحات: {chat.description or 'ثبت نشده'}",
                    f"• لینک دعوت: {link or 'ناموجود'}",
                    f"• دسترسی‌های ربات: ارسال پست ({'✅' if can_post else '❌'})، ویرایش ({'✅' if can_edit else '❌'})، حذف ({'✅' if can_delete else '❌'})، سنجاق ({'✅' if can_pin else '❌'})",
                ]
                return ToolResult(success=True, content="\n".join(info_lines))

            elif action == "create_invite_link":
                chat = await bot.get_chat(target)
                link = await get_or_create_chat_link(bot, chat.id, chat.username)
                if link:
                    return ToolResult(
                        success=True, content=f"🔗 لینک کانال {target}:\n{link}"
                    )
                return ToolResult(
                    success=False,
                    content="امکان ساخت یا دریافت لینک دعوت وجود ندارد (دسترسی‌های ربات را بررسی کنید).",
                )

            elif action == "pin_message":
                msg_id = arguments.get("message_id")
                if not msg_id:
                    return ToolResult(
                        success=False,
                        content="message_id برای سنجاق کردن پیام الزامی است.",
                    )
                await bot.pin_chat_message(chat_id=target, message_id=int(msg_id))
                return ToolResult(
                    success=True, content=f"📌 پیام {msg_id} در کانال با موفقیت سنجاق شد."
                )

            return ToolResult(success=False, content=f"عملیات ناشناخته: {action}")

        except TelegramAPIError as exc:
            logger.warning("manage_channel API error: %s", exc)
            return ToolResult(
                success=False, content=f"خطای تلگرام در مدیریت کانال: {exc}"
            )
        except Exception as exc:
            logger.exception("manage_channel unexpected error")
            return ToolResult(success=False, content=f"خطا در اجرای عملیات کانال: {exc}")
