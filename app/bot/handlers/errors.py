"""Centralized error formatting: friendly Persian messages for users,
trackable error IDs, persistent crash logging, and instant admin alerts.
"""

from __future__ import annotations

import asyncio
from aiogram import Router
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import ErrorEvent, Message

from app.bot.delivery import send_ephemeral, set_reaction
from app.exceptions import (
    ConfigurationError,
    CosmagzError,
    EmptyResponseError,
    ModelUnavailableError,
    ProviderError,
    ProviderTimeoutError,
    QuotaExceededError,
    RateLimitExceededError,
    UserNotFoundError,
)
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name

logger = get_logger(__name__)
router = Router(name="errors")


async def _answer(message: Message | None, text: str, *, delete_after: float | None = None) -> None:
    if message is None:
        return
    try:
        if delete_after is not None:
            await send_ephemeral(message, text, delete_after=delete_after)
        else:
            try:
                await message.reply(text)
            except TelegramBadRequest as exc:
                if "message to be replied not found" in str(exc).lower():
                    await message.answer(text)
                else:
                    raise
    except TelegramAPIError:
        logger.warning("failed to deliver error message to chat")


@router.errors()
async def on_error(event: ErrorEvent, container=None) -> bool:
    exception = event.exception
    message: Message | None = None
    if isinstance(event.update.message, Message):
        message = event.update.message
    elif isinstance(event.update.edited_message, Message):  # type: ignore[attr-defined]
        message = event.update.edited_message  # type: ignore[assignment]

    # 1. Expected client rate limits & quotas (no crash report needed)
    if isinstance(exception, asyncio.CancelledError):
        return True
    if isinstance(exception, RateLimitExceededError):
        seconds = max(1, int(getattr(exception, "retry_after", 1)))
        if message is not None:
            await set_reaction(message, "⏳")
        await _answer(message, f"⏳ کمی آرام‌تر! حدود {seconds} ثانیه دیگر دوباره امتحان کن.", delete_after=15.0)
        return True

    if isinstance(exception, QuotaExceededError):
        if message is not None:
            await set_reaction(message, "😔")
        await _answer(message, exception.user_message, delete_after=30.0)
        return True

    if isinstance(exception, TelegramForbiddenError):
        logger.info("bot blocked/kicked; skipping update")
        return True

    if isinstance(exception, TelegramBadRequest):
        msg_str = str(exception).lower()
        if "message to be replied not found" in msg_str:
            logger.info("message to be replied not found (message was deleted); skipping update")
            return True

    if isinstance(exception, TelegramRetryAfter):
        retry_after = int(getattr(exception, "retry_after", 1))
        logger.warning("telegram flood control", extra={"retry_after": retry_after})
        return True

    if isinstance(exception, UserNotFoundError):
        await _answer(message, exception.user_message)
        return True

    # 2. Extract context safely for error tracking
    from_user = getattr(message, "from_user", None)
    user_id = getattr(from_user, "id", None) if from_user else None
    username = getattr(from_user, "username", None) if from_user else None
    first_name = getattr(from_user, "first_name", None) if from_user else None
    last_name = getattr(from_user, "last_name", None) if from_user else None
    display_name = format_display_name(first_name, last_name) if from_user else None

    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None) if chat else None
    chat_title = getattr(chat, "title", None) if chat else None
    chat_type = getattr(chat, "type", None) if chat else None
    user_text = getattr(message, "text", None) or getattr(message, "caption", None)

    # 3. Log and track unexpected or operational errors
    tracker = getattr(container, "error_tracker", None) if container is not None else None
    error_id = None

    from app.services.error_tracker import ErrorTracker

    if isinstance(tracker, ErrorTracker):
        try:
            error_id = await tracker.capture_exception(
                exception,
                user_id=user_id,
                username=username,
                display_name=display_name,
                chat_id=chat_id,
                chat_title=chat_title,
                chat_type=chat_type,
                user_text=user_text,
                category=type(exception).__name__,
                notify_admin=True,
            )
        except Exception as track_err:
            logger.exception("error_tracker.capture_exception failed: %s", track_err)
    else:
        # Fallback to direct notifier if error_tracker is not initialized
        notifier = getattr(container, "notifier", None) if container is not None else None
        if notifier is not None and hasattr(notifier, "notify_exception"):
            try:
                res = notifier.notify_exception(
                    exception,
                    category="unhandled",
                    context=f"chat_id={chat_id or '?'}",
                )
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass

    if message is not None:
        try:
            await set_reaction(message, "❌")
        except Exception:
            pass

    # 4. Formulate user-facing message with error ID
    if isinstance(exception, ProviderTimeoutError):
        base_msg = "⌛ پاسخ‌گیری از سرویس هوش مصنوعی طول کشید. لطفاً دوباره تلاش کن."
    elif isinstance(exception, (ModelUnavailableError, EmptyResponseError, ProviderError)):
        base_msg = "🤖 سرویس هوش مصنوعی موقتاً در دسترس نیست. چند لحظه بعد دوباره امتحان کن."
    elif isinstance(exception, TelegramBadRequest):
        base_msg = "ارسال پیام ناموفق بود؛ پیام را کوتاه‌تر کنید."
    elif isinstance(exception, CosmagzError):
        base_msg = exception.user_message
    else:
        base_msg = "متأسفانه مشکلی غیرمنتظره پیش آمد. جزئیات برای مدیران ثبت شد."

    if error_id:
        user_msg = (
            f"{base_msg}\n\n"
            f"🔍 کد پیگیری خطا: `{error_id}`\n"
            "ℹ️ این مشکل به همراه گزارش فنی به مدیر سیستم ارسال شد."
        )
    else:
        user_msg = base_msg

    await _answer(message, user_msg)
    return True
