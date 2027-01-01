"""Outer middleware: records every message into short-term context and keeps
user/group records fresh. Runs before all handlers; failures here must never
break the update flow.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import Chat, Message, User as TgUser

from app.database.models import MessageType
from app.services.container import Container
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

logger = get_logger(__name__)


def _display_name(user: TgUser | None) -> str | None:
    if user is None:
        return None
    return format_display_name(user.first_name, user.last_name)



class ContextRecorderMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        container: Container | None = data.get("container")
        if container is None or not isinstance(event, Message):
            return await handler(event, data)

        chat: Chat | None = event.chat or getattr(event, "guest_bot_caller_chat", None)
        if chat is None or chat.type == "channel":
            return await handler(event, data)

        tg_user: TgUser | None = event.from_user or getattr(event, "guest_bot_caller_user", None)
        if tg_user is not None and tg_user.is_bot:
            guard = getattr(container, "bot_guard", None)
            if guard is None:
                return None
            trigger_names = container.bot_cfg.identity.trigger_names if hasattr(container, "bot_cfg") else []
            cosmagz_id = getattr(container.runtime, "bot_id", None) if hasattr(container, "runtime") else None
            allowed, reason = guard.allow_bot_message(
                message=event,
                bot_user=tg_user,
                cosmagz_bot_id=cosmagz_id,
                trigger_names=trigger_names,
            )
            if not allowed:
                return None

        try:
            if tg_user is not None:
                user, _created = await container.users.ensure_user(
                    tg_user.id,
                    username=tg_user.username,
                    first_name=tg_user.first_name,
                    last_name=tg_user.last_name,
                )
                from app.database.models import UserStatus

                if user.status in (UserStatus.BANNED.value, UserStatus.DISABLED.value):
                    if chat.type != "private":
                        logger.info(
                            "dropped update from restricted user in group",
                            extra={"user_telegram_id": tg_user.id, "status": user.status},
                        )
                        return None

            if chat.type != "private":
                group, created = await container.groups.ensure_group(
                    chat.id, title=chat.title, chat_type=chat.type
                )
                if created and not group.bot_enabled:
                    admin_id = container.settings.admin_telegram_id
                    bot = container.runtime.bot or data.get("bot") or getattr(event, "bot", None)
                    if admin_id and bot:
                        import asyncio
                        from app.services.group_activation import send_group_activation_request
                        asyncio.create_task(
                            send_group_activation_request(
                                bot,
                                admin_telegram_id=int(admin_id),
                                chat_id=chat.id,
                                chat_title=chat.title,
                                chat_type=chat.type,
                                chat_username=chat.username,
                                inviter=tg_user,
                            )
                        )

            text = event.text or event.caption
            message_type = MessageType.TEXT.value
            if text and text.startswith("/"):
                message_type = MessageType.COMMAND.value
            elif not text:
                message_type = MessageType.OTHER.value

            meta: dict[str, Any] = {}
            if getattr(event, "message_thread_id", None):
                meta["message_thread_id"] = event.message_thread_id
            if getattr(event, "business_connection_id", None):
                meta["business_connection_id"] = event.business_connection_id

            await container.short_term.record(
                chat_id=chat.id,
                telegram_message_id=event.message_id,
                telegram_user_id=tg_user.id if tg_user is not None else None,
                username=tg_user.username if tg_user is not None else None,
                display_name=_display_name(tg_user),
                text=text,
                reply_to_message_id=(
                    event.reply_to_message.message_id if event.reply_to_message else None
                ),
                message_type=message_type,
                sent_at=event.date,
                meta=meta,
            )
        except Exception:  # noqa: BLE001 — recording is best-effort
            logger.exception("context recorder failure")

        return await handler(event, data)