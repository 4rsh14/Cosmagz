"""JSON chat API for the web UI.

Handlers are plain async functions ``(container, request)`` so tests can call
them without a live HTTP server; :mod:`app.web.server` only wires routes.

Web chat shares the bot's private-chat conversation (`chat_id` is the user's
`telegram_user_id`) and therefore its history and quota. The pipeline does
not record the incoming user message (the aiogram middleware does that for
Telegram), so it is recorded here first.
"""

from __future__ import annotations

import asyncio
import secrets
from types import SimpleNamespace

from aiohttp import web

from app.bot.pipeline import Incoming, run_chat_pipeline
from app.database.base import session_scope
from app.database.models import Message, MessageType, User
from app.database.repositories.bundle import Repositories
from app.exceptions import (
    CosmagzError,
    QuotaExceededError,
    RateLimitExceededError,
)
from app.utils.logging_setup import get_logger
from app.utils.text import format_display_name
from app.web.auth import (
    clear_session_cookie,
    cookie_secure,
    csrf_valid,
    json_error,
    resolve_session,
)

logger = get_logger(__name__)

MAX_TEXT_LENGTH = 4000
# Synthetic Telegram message ids are negative so they can never collide with
# real (positive) Telegram ids in the shared private chat. telegram_message_id
# is a 32-bit INTEGER column on PostgreSQL, so every generated id must stay
# within [-2^31, 2^31).
_BOT_ID_BASE = 1_000_000_000
_BOT_SEED_MOD = 10_000_000
_PLACEHOLDER_SPAN = 600_000_000
_PLACEHOLDER_BASE = 1_400_000_000


async def require_session(container, request: web.Request):
    resolved = await resolve_session(container, request)
    if resolved is None:
        raise json_error(401, {"error": "unauthorized"})
    user, row = resolved
    return user, row


async def require_csrf_session(container, request: web.Request):
    user, row = await require_session(container, request)
    if not csrf_valid(row, request):
        raise json_error(403, {"error": "csrf_failed"})
    return user, row


def _display_name(user: User) -> str | None:
    return format_display_name(user.first_name, user.last_name, fallback=user.username)


async def record_user_message(container, user: User, text: str) -> Message:
    """Persist the incoming user text with a synthetic negative message id.

    The placeholder id exists only inside the transaction: after the flush we
    know the row id and rewrite it to ``-row.id``.
    """
    chat_id = user.telegram_user_id
    message_type = (
        MessageType.COMMAND.value if text.startswith("/") else MessageType.TEXT.value
    )
    async with session_scope(container.sessionmaker) as session:
        repos = Repositories(session)
        row = None
        for _ in range(3):
            placeholder = -(_PLACEHOLDER_BASE + secrets.randbelow(_PLACEHOLDER_SPAN))
            row = await repos.messages.add(
                chat_id=chat_id,
                telegram_message_id=placeholder,
                telegram_user_id=user.telegram_user_id,
                username=user.username,
                display_name=_display_name(user),
                text=text,
                message_type=message_type,
            )
            if row is not None:
                break
        if row is None:  # pragma: no cover - placeholder collision is ~impossible
            raise CosmagzError("could not record web message")
        row.telegram_message_id = -row.id
        await session.flush()
    return row


class ReplyCapture:
    """``send`` callable for the pipeline: collects parts, returns fake ids."""

    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.parts: list[str] = []
        self._counter = 0

    async def __call__(self, text: str):
        self._counter += 1
        # seed % _BOT_SEED_MOD keeps the id below -2^31; the pipeline uses the
        # returned id for its reply rows, so it must be int32-safe.
        message_id = -(
            _BOT_ID_BASE + (self.seed % _BOT_SEED_MOD) * 100 + self._counter
        )
        self.parts.append(text)
        return SimpleNamespace(message_id=message_id)

    @property
    def reply(self) -> str:
        return "\n\n".join(self.parts)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def handle_me(container, request: web.Request) -> web.Response:
    user, row = await require_session(container, request)
    plan = container.plans.resolve(user.subscription_tier)
    quota = await container.quota.usage_snapshot(
        user.id, burst_window_hours=plan.burst_window_hours
    )
    return web.json_response(
        {
            "user": {
                "id": user.telegram_user_id,
                "first_name": user.first_name,
                "username": user.username,
                "tier": user.subscription_tier,
                "expires_at": (
                    user.subscription_expires_at.isoformat()
                    if user.subscription_expires_at
                    else None
                ),
            },
            "csrf": row.csrf_token,
            "quota": quota,
        }
    )


async def handle_conversations(container, request: web.Request) -> web.Response:
    user, _row = await require_session(container, request)
    async with container.sessionmaker() as session:
        recent = await Repositories(session).messages.get_recent(
            user.telegram_user_id, 1
        )
    last_at = recent[-1].sent_at.isoformat() if recent else None
    return web.json_response(
        [
            {
                "id": user.telegram_user_id,
                "title": _display_name(user) or "گفتگو",
                "last_message_at": last_at,
            }
        ]
    )


async def handle_messages(container, request: web.Request) -> web.Response:
    user, _row = await require_session(container, request)
    try:
        limit = int(request.query.get("limit", "50"))
    except ValueError:
        limit = 50
    limit = max(1, min(limit, 200))

    async with container.sessionmaker() as session:
        rows = await Repositories(session).messages.get_recent(
            user.telegram_user_id, limit
        )
    return web.json_response(
        [
            {
                "id": m.telegram_message_id,
                "role": "bot" if m.message_type == MessageType.BOT.value else "user",
                "text": m.text or "",
                "sent_at": m.sent_at.isoformat(),
            }
            for m in rows
        ]
    )


async def handle_send_message(container, request: web.Request) -> web.Response:
    user, _row = await require_csrf_session(container, request)

    try:
        body = await request.json()
    except Exception:
        raise json_error(400, {"error": "invalid_json"})
    text = (body or {}).get("text", "") if isinstance(body, dict) else ""
    if not isinstance(text, str):
        raise json_error(400, {"error": "invalid_text"})
    text = text.strip()
    if not text or len(text) > MAX_TEXT_LENGTH:
        raise json_error(
            400,
            {"error": "invalid_text", "max_length": MAX_TEXT_LENGTH},
        )

    user_row = await record_user_message(container, user, text)

    capture = ReplyCapture(seed=user_row.id)
    incoming = Incoming(
        chat_id=user.telegram_user_id,
        chat_type="private",
        chat_title=None,
        tg_message_id=user_row.telegram_message_id,
        sender_tg_id=user.telegram_user_id,
        username=user.username,
        display_name=_display_name(user),
        text=text,
        first_name=user.first_name,
        last_name=user.last_name,
    )

    try:
        outcome = await run_chat_pipeline(
            container, incoming, capture, force_trigger=True
        )
    except (QuotaExceededError, RateLimitExceededError) as exc:
        retry_after = getattr(exc, "retry_after_seconds", None) or getattr(
            exc, "retry_after", None
        )
        raise json_error(
            429,
            {
                "error": (
                    "quota_exceeded"
                    if isinstance(exc, QuotaExceededError)
                    else "rate_limited"
                ),
                "user_message": exc.user_message,
                "retry_after_seconds": int(retry_after) if retry_after else None,
            },
        )
    except asyncio.CancelledError:
        raise
    except CosmagzError as exc:
        logger.warning("web chat pipeline error: %s", exc)
        raise json_error(
            500, {"error": "pipeline_error", "user_message": exc.user_message}
        )
    except Exception:
        logger.exception("unexpected web chat failure")
        raise json_error(500, {"error": "internal_error"})

    plan = container.plans.resolve(user.subscription_tier)
    quota = await container.quota.usage_snapshot(
        user.id, burst_window_hours=plan.burst_window_hours
    )
    return web.json_response(
        {
            "reply": capture.reply,
            "reason": outcome.reason,
            "quota": quota,
        }
    )


async def handle_logout_json(container, request: web.Request) -> web.Response:
    user, row = await require_csrf_session(container, request)
    async with session_scope(container.sessionmaker) as session:
        await Repositories(session).web_sessions.delete(row.id)
    response = web.json_response({"ok": True})
    clear_session_cookie(response, secure=cookie_secure(request))
    return response


__all__ = [
    "MAX_TEXT_LENGTH",
    "ReplyCapture",
    "handle_conversations",
    "handle_logout_json",
    "handle_me",
    "handle_messages",
    "handle_send_message",
    "record_user_message",
    "require_csrf_session",
    "require_session",
]
