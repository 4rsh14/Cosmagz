"""Fast-ACK Webhook handler and background update dispatcher for Telegram bots.

Decouples Telegram's HTTP webhook response cycle (instant 200 OK) from the
LLM generation and tool execution pipeline to completely eliminate retry loops.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import Update

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


async def process_update_detached(
    dispatcher: Dispatcher,
    bot: Bot,
    update: Update,
    container: Any | None = None,
) -> None:
    """Execute update processing in a supervised background task outside webhook request cycle."""
    try:
        await dispatcher.feed_update(bot, update)
    except asyncio.CancelledError:
        logger.debug("background update processing cancelled", extra={"update_id": update.update_id})
    except Exception as exc:
        logger.error(
            "unhandled error in background update processing",
            extra={"update_id": update.update_id, "error": str(exc)},
            exc_info=True,
        )


def dispatch_update_fast_ack(
    dispatcher: Dispatcher,
    bot: Bot,
    update: Update,
    container: Any | None = None,
) -> None:
    """Create a tracked detached background task for the update and immediately return."""
    task = asyncio.create_task(
        process_update_detached(dispatcher, bot, update, container),
        name=f"update_{update.update_id}",
    )
    if container is not None and hasattr(container, "background_tasks"):
        container.background_tasks.add(task)
        task.add_done_callback(container.background_tasks.discard)


async def handle_aiohttp_webhook(
    request: Any,
    *,
    dispatcher: Dispatcher,
    bot: Bot,
    secret_token: str | None = None,
    container: Any | None = None,
) -> Any:
    """aiohttp web handler with Fast-ACK."""
    from aiohttp import web

    if secret_token:
        received = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
        if received != secret_token:
            logger.warning("invalid webhook secret token received")
            return web.Response(status=403, text="Forbidden")

    try:
        data = await request.json()
        update = Update.model_validate(data, context={"bot": bot})
    except Exception as exc:
        logger.warning("failed to parse incoming webhook update: %s", exc)
        return web.Response(status=400, text="Bad Request")

    # Fast-ACK: Spawn detached task and return 200 OK immediately
    dispatch_update_fast_ack(dispatcher, bot, update, container)
    return web.Response(status=200, text="OK")
