"""Smart message delivery: thinking placeholder -> edit with answer -> reactions.

Delivers formatted answers using Telegram MarkdownV2 with entity-preserving
conversion and automatic fallback to plain text if Telegram rejects parsing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    ReactionTypeEmoji,
)

from app.utils.logging_setup import get_logger
from app.utils.markdown_to_html import md_to_telegram_html
from app.utils.markdown_v2 import MarkdownV2Converter, strip_markdown_v2
from app.utils.text import (
    sanitize_reaction_emoji,
    select_contextual_reaction,
    strip_thinking_blocks,
)

logger = get_logger(__name__)

THINKING_EMOJI = "\U0001f914"
SUCCESS_EMOJI = "\U0001f44d"

LINK_PREVIEW_OPTIONS = LinkPreviewOptions(
    is_disabled=False,
    prefer_small_media=True,
    show_above_text=False,
)


async def set_reaction(message: Message, emoji: str | None) -> None:
    try:
        reactions = [ReactionTypeEmoji(emoji=emoji)] if emoji else []
        await message.react(reactions)
    except Exception:
        pass


async def safe_edit(
    target: Message,
    text: str,
    parse_mode: ParseMode | None = ParseMode.MARKDOWN_V2,
    reply_markup: Any = None,
) -> Message:
    """Edit message with specified parse_mode; falls back to plain text on entity parse error."""
    try:
        return await target.edit_text(
            text,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
            link_preview_options=LINK_PREVIEW_OPTIONS,
        )
    except TelegramBadRequest as exc:
        msg = str(exc).lower()
        if "can't parse" in msg or "parse" in msg:
            plain_text = strip_markdown_v2(text)
            return await target.edit_text(
                plain_text,
                parse_mode=None,
                reply_markup=reply_markup,
                link_preview_options=LINK_PREVIEW_OPTIONS,
            )
        raise


async def safe_send(
    message: Message,
    text: str,
    parse_mode: ParseMode | None = ParseMode.MARKDOWN_V2,
) -> Message:
    """Send answer message; falls back to plain text on entity parse error."""
    try:
        return await message.answer(
            text,
            parse_mode=parse_mode,
            link_preview_options=LINK_PREVIEW_OPTIONS,
        )
    except TelegramBadRequest as exc:
        msg = str(exc).lower()
        if "can't parse" in msg or "parse" in msg:
            plain_text = strip_markdown_v2(text)
            return await message.answer(
                plain_text,
                parse_mode=None,
                link_preview_options=LINK_PREVIEW_OPTIONS,
            )
        raise


async def send_ephemeral(
    message: Message,
    text: str,
    *,
    delete_after: float = 15.0,
) -> None:
    try:
        sent = await message.reply(text)
    except TelegramBadRequest as exc:
        if "message to be replied not found" in str(exc).lower():
            try:
                sent = await message.answer(text)
            except Exception:
                return
        else:
            raise
    except Exception:
        return

    async def _cleanup() -> None:
        await asyncio.sleep(delete_after)
        try:
            await sent.delete()
        except Exception:
            pass

    asyncio.create_task(_cleanup())


_active_generation_tasks: dict[tuple[int, int], asyncio.Task] = {}
_active_generation_registrations: dict[tuple[int, int], tuple[int, asyncio.Task, Any]] = {}


def register_generation_task(
    chat_id: int, message_id: int, author_id: int, task: asyncio.Task, delivery: Any = None
) -> None:
    _active_generation_registrations[(chat_id, message_id)] = (author_id, task, delivery)


def unregister_generation_task(chat_id: int, message_id: int) -> None:
    _active_generation_registrations.pop((chat_id, message_id), None)


def get_generation_registration(
    chat_id: int, message_id: int
) -> tuple[int, asyncio.Task, Any] | None:
    return _active_generation_registrations.get((chat_id, message_id))


def cancel_active_generation(chat_id: int, draft_id: int) -> bool:
    task = _active_generation_tasks.pop((chat_id, draft_id), None)
    if task and not task.done():
        task.cancel()
        return True
    return False


class ThinkingDelivery:
    """Stateful delivery manager: displays thinking placeholder (or modern sendMessageDraft) and delivers answer."""

    def __init__(
        self,
        user_message: Message,
        *,
        thinking_text: str = THINKING_EMOJI,
        parse_mode: ParseMode | None = ParseMode.MARKDOWN_V2,
    ) -> None:
        self._user_msg = user_message
        self._thinking_text = thinking_text
        self._parse_mode = parse_mode
        self._placeholder: Message | None = None
        self._first_sent = False
        self._typing_task: asyncio.Task | None = None
        self._current_action: str = "typing"
        self._action_changed_event = asyncio.Event()
        self._last_status_edit_time: float = 0.0
        self._used_draft = False
        self._draft_id: int | None = None
        self._is_aborted = False
        self._cancelled_by_user = False

    def set_action(self, action: str) -> None:
        """Dynamically update Telegram chat action (typing, upload_photo, record_voice, etc.)."""
        if action != self._current_action:
            self._current_action = action
            self._action_changed_event.set()

    def mark_cancelled(self) -> None:
        self._is_aborted = True
        self._cancelled_by_user = True
        self._stop_typing()

    def _build_cancel_markup(self) -> InlineKeyboardMarkup | None:
        chat_id = getattr(self._user_msg.chat, "id", None)
        msg_id = getattr(self._user_msg, "message_id", None)
        if chat_id is None or msg_id is None:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="❌ لغو درخواست",
                        callback_data=f"cancel_gen:{chat_id}:{msg_id}",
                    )
                ]
            ]
        )

    async def update_status(self, text: str) -> None:
        """Update placeholder with intermediate status and retain cancel button."""
        if self._is_aborted or self._cancelled_by_user:
            return

        # Adaptive chat action matching based on status text or tool name
        low = text.lower()
        if any(k in low for k in ("تصویر", "عکس", "نقاشی", "طراحی", "draw", "photo", "image")):
            self.set_action("upload_photo")
        elif any(k in low for k in ("صوت", "صدا", "ویس", "voice", "audio", "tts")):
            self.set_action("record_voice")
        elif any(k in low for k in ("سند", "فایل", "صفحه وب", "document", "web_fetch")):
            self.set_action("upload_document")
        else:
            self.set_action("typing")

        if self._placeholder is not None and not self._first_sent:
            now = asyncio.get_event_loop().time()
            if (now - self._last_status_edit_time) >= 1.0 or self._last_status_edit_time == 0.0:
                try:
                    markup = self._build_cancel_markup()
                    await self._placeholder.edit_text(text, reply_markup=markup, parse_mode=None)
                    self._last_status_edit_time = now
                except Exception as exc:
                    logger.debug("failed to update thinking placeholder: %s", exc)

    async def _typing_worker(self) -> None:
        """Keep the Telegram chat action active continuously while waiting for LLM or tools."""
        try:
            while True:
                if self._user_msg.bot and self._user_msg.chat:
                    try:
                        await self._user_msg.bot.send_chat_action(
                            chat_id=self._user_msg.chat.id,
                            action=self._current_action,
                        )
                    except Exception:
                        pass
                self._action_changed_event.clear()
                try:
                    await asyncio.wait_for(self._action_changed_event.wait(), timeout=4.0)
                except (asyncio.TimeoutError, TimeoutError):
                    pass
        except asyncio.CancelledError:
            pass

    async def start(self) -> None:
        curr_task = asyncio.current_task()
        author_id = self._user_msg.from_user.id if self._user_msg.from_user else 0
        if curr_task and self._user_msg.chat:
            register_generation_task(
                self._user_msg.chat.id,
                self._user_msg.message_id,
                author_id,
                curr_task,
                self,
            )

        async def _safe_reply(text: str, reply_markup: Any = None) -> Message | None:
            try:
                return await self._user_msg.reply(text, reply_markup=reply_markup)
            except TelegramBadRequest as exc:
                if "message to be replied not found" in str(exc).lower():
                    try:
                        return await self._user_msg.answer(text, reply_markup=reply_markup)
                    except Exception as inner_exc:
                        logger.debug("fallback to answer failed after reply failed: %s", inner_exc)
                        return None
                raise

        bot = self._user_msg.bot
        chat = self._user_msg.chat
        if chat and chat.type == "private" and bot and hasattr(bot, "send_message_draft"):
            try:
                self._draft_id = (abs(hash(str(self._user_msg.message_id))) % 10000000) + 1
                await bot.send_message_draft(
                    chat_id=chat.id,
                    draft_id=self._draft_id,
                    message_thread_id=getattr(self._user_msg, "message_thread_id", None),
                    can_stop=True,
                )
                self._used_draft = True
                if curr_task:
                    _active_generation_tasks[(chat.id, self._draft_id)] = curr_task
            except Exception as exc:
                logger.debug("send_message_draft fallback to placeholder: %s", exc)
                self._placeholder = await _safe_reply(
                    self._thinking_text, reply_markup=self._build_cancel_markup()
                )
        else:
            self._placeholder = await _safe_reply(
                self._thinking_text, reply_markup=self._build_cancel_markup()
            )

        self._typing_task = asyncio.create_task(self._typing_worker())

    def _stop_typing(self) -> None:
        if self._typing_task is not None and not self._typing_task.done():
            self._typing_task.cancel()
            self._typing_task = None
        chat = getattr(self._user_msg, "chat", None)
        msg_id = getattr(self._user_msg, "message_id", None)
        if chat and msg_id is not None:
            unregister_generation_task(chat.id, msg_id)
        if self._used_draft and self._draft_id is not None and chat:
            _active_generation_tasks.pop((chat.id, self._draft_id), None)

    async def send(self, text: str) -> Message | None:
        if self._is_aborted or self._cancelled_by_user:
            return None
        self._stop_typing()
        cleaned = strip_thinking_blocks(text)
        if self._parse_mode == ParseMode.MARKDOWN_V2:
            formatted = MarkdownV2Converter.convert(cleaned)
        elif self._parse_mode == ParseMode.HTML:
            formatted = md_to_telegram_html(cleaned)
        else:
            formatted = cleaned

        if self._used_draft:
            return await safe_send(self._user_msg, formatted, parse_mode=self._parse_mode)

        if not self._first_sent and self._placeholder is not None:
            self._first_sent = True
            try:
                return await safe_edit(self._placeholder, formatted, self._parse_mode, reply_markup=None)
            except TelegramBadRequest:
                return await safe_send(self._user_msg, formatted, parse_mode=self._parse_mode)
        return await safe_send(self._user_msg, formatted, parse_mode=self._parse_mode)

    async def finalize(self, responded: bool, reaction_emoji: str | None = None) -> None:
        if self._is_aborted or self._cancelled_by_user:
            return
        self._stop_typing()
        if responded:
            emoji = reaction_emoji or self._default_reaction_emoji()
            await set_reaction(self._user_msg, emoji)
        else:
            await set_reaction(self._user_msg, None)
            if self._placeholder and not self._first_sent:
                try:
                    await self._placeholder.delete()
                except Exception:
                    pass

    def _default_reaction_emoji(self) -> str:
        text = getattr(self._user_msg, "text", None) or getattr(self._user_msg, "caption", None) or ""
        return select_contextual_reaction(text, "")

    async def abort(self) -> None:
        self._is_aborted = True
        self._stop_typing()
        await set_reaction(self._user_msg, None)
        if not self._cancelled_by_user and self._placeholder and not self._first_sent:
            try:
                await self._placeholder.delete()
                self._placeholder = None
            except Exception:
                pass


class GuestDelivery:
    """Delivery manager for Telegram Bot API 10.0 Guest Mode via answer_guest_query."""

    def __init__(
        self,
        guest_message: Message,
        *,
        parse_mode: ParseMode | None = ParseMode.MARKDOWN_V2,
    ) -> None:
        self._msg = guest_message
        self._parse_mode = parse_mode
        self._sent = False
        self._typing_task: asyncio.Task | None = None

    async def _typing_worker(self) -> None:
        try:
            while True:
                bot = self._msg.bot
                chat = self._msg.chat or getattr(self._msg, "guest_bot_caller_chat", None)
                if bot and chat:
                    try:
                        await bot.send_chat_action(
                            chat_id=chat.id,
                            action="typing",
                        )
                    except Exception:
                        pass
                await asyncio.sleep(4.5)
        except asyncio.CancelledError:
            pass

    async def start(self) -> None:
        self._typing_task = asyncio.create_task(self._typing_worker())

    def _stop_typing(self) -> None:
        if self._typing_task is not None and not self._typing_task.done():
            self._typing_task.cancel()
            self._typing_task = None

    async def send(self, text: str) -> Any:
        self._stop_typing()
        if self._sent:
            return None
        self._sent = True

        cleaned = strip_thinking_blocks(text)
        if self._parse_mode == ParseMode.MARKDOWN_V2:
            formatted = MarkdownV2Converter.convert(cleaned)
        elif self._parse_mode == ParseMode.HTML:
            formatted = md_to_telegram_html(cleaned)
        else:
            formatted = cleaned

        guest_query_id = getattr(self._msg, "guest_query_id", None)
        bot = self._msg.bot
        if not guest_query_id or not bot:
            return None

        import uuid
        from aiogram.types import InlineQueryResultArticle, InputTextMessageContent

        article = InlineQueryResultArticle(
            id=str(uuid.uuid4()),
            title="کسمگز",
            input_message_content=InputTextMessageContent(
                message_text=formatted,
                parse_mode=self._parse_mode,
            ),
        )

        try:
            return await bot.answer_guest_query(
                guest_query_id=guest_query_id,
                result=article,
            )
        except TelegramBadRequest as exc:
            msg = str(exc).lower()
            if "can't parse" in msg or "parse" in msg:
                plain = strip_markdown_v2(formatted) if self._parse_mode == ParseMode.MARKDOWN_V2 else cleaned
                plain_article = InlineQueryResultArticle(
                    id=str(uuid.uuid4()),
                    title="کسمگز",
                    input_message_content=InputTextMessageContent(
                        message_text=plain,
                        parse_mode=None,
                    ),
                )
                return await bot.answer_guest_query(
                    guest_query_id=guest_query_id,
                    result=plain_article,
                )
            raise

    async def finalize(self, responded: bool, reaction_emoji: str | None = None) -> None:
        self._stop_typing()

    async def abort(self) -> None:
        self._stop_typing()


class BusinessDelivery:
    """Delivery manager for Telegram Business (Secretary Mode)."""

    def __init__(
        self,
        message: Message,
        business_connection_id: str,
        *,
        parse_mode: ParseMode | None = ParseMode.MARKDOWN_V2,
    ) -> None:
        self._msg = message
        self._biz_conn_id = business_connection_id
        self._parse_mode = parse_mode
        self._typing_task: asyncio.Task | None = None

    async def _typing_worker(self) -> None:
        try:
            while True:
                if self._msg.bot:
                    try:
                        await self._msg.bot.send_chat_action(
                            chat_id=self._msg.chat.id,
                            action="typing",
                            business_connection_id=self._biz_conn_id,
                        )
                    except Exception:
                        pass
                await asyncio.sleep(4.5)
        except asyncio.CancelledError:
            pass

    async def start(self) -> None:
        self._typing_task = asyncio.create_task(self._typing_worker())

    def _stop_typing(self) -> None:
        if self._typing_task is not None and not self._typing_task.done():
            self._typing_task.cancel()
            self._typing_task = None

    async def send(self, text: str) -> Any:
        self._stop_typing()
        cleaned = strip_thinking_blocks(text)
        if self._parse_mode == ParseMode.MARKDOWN_V2:
            formatted = MarkdownV2Converter.convert(cleaned)
        elif self._parse_mode == ParseMode.HTML:
            formatted = md_to_telegram_html(cleaned)
        else:
            formatted = cleaned

        bot = self._msg.bot
        if not bot:
            return None

        try:
            return await bot.send_message(
                chat_id=self._msg.chat.id,
                text=formatted,
                business_connection_id=self._biz_conn_id,
                parse_mode=self._parse_mode,
            )
        except TelegramBadRequest as exc:
            msg = str(exc).lower()
            if "can't parse" in msg or "parse" in msg:
                plain = strip_markdown_v2(formatted) if self._parse_mode == ParseMode.MARKDOWN_V2 else cleaned
                return await bot.send_message(
                    chat_id=self._msg.chat.id,
                    text=plain,
                    business_connection_id=self._biz_conn_id,
                    parse_mode=None,
                )
            raise

    async def finalize(self, responded: bool, reaction_emoji: str | None = None) -> None:
        self._stop_typing()

    async def abort(self) -> None:
        self._stop_typing()


