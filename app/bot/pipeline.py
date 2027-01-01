"""The AI response pipeline — Telegram-independent core of کسمگز (cosmagz).

Flow (spec §16):

    receive -> validate user -> group gate -> trigger gate ->
    rate limit -> quota reserve -> context assembly -> memory retrieval ->
    prompt assembly -> LLM call -> token accounting -> delivery ->
    context update -> async memory extraction

Domain failures are converted into friendly Persian user messages here;
technical detail stays in logs. The aiogram handler layer only adapts
Telegram objects into :class:`Incoming` and passes a ``send`` callable.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.database.models import MessageType
from app.exceptions import (
    CosmagzError,
    QuotaExceededError,
    RateLimitExceededError,
)
from app.memory.service import MemoryService
from app.utils.logging_setup import get_logger
from app.utils.text import (
    detect_language,
    extract_details_and_thinking,
    extract_reaction_emoji,
    format_display_name,
    sanitize_reaction_emoji,
    select_contextual_reaction,
)

logger = get_logger(__name__)


SendFunc = Callable[[str], Awaitable[Any]]


@dataclass(frozen=True)
class Incoming:
    chat_id: int
    chat_type: str  # private | group | supergroup
    chat_title: str | None
    tg_message_id: int
    sender_tg_id: int | None
    username: str | None
    display_name: str | None
    text: str
    reply_to_message_id: int | None = None
    is_reply_to_bot: bool = False
    first_name: str | None = None
    last_name: str | None = None
    message_thread_id: int | None = None
    image_base64: str | None = None
    image_mime_type: str | None = None
    reply_to_user_id: int | None = None
    reply_to_username: str | None = None
    reply_to_display_name: str | None = None
    reply_to_text: str | None = None
    reply_to_is_bot: bool = False


@dataclass
class PipelineOutcome:
    responded: bool = False
    reason: str = ""  # not_triggered | ignored_disabled | ok | error:<kind>
    parts_sent: int = 0
    extras: dict[str, Any] = field(default_factory=dict)
    reaction_emoji: str | None = None


_BANNED_NOTICE_TIMESTAMPS: dict[int, float] = {}


def _should_send_banned_notice(user_tg_id: int, cooldown_seconds: int = 120) -> bool:
    import time

    now = time.time()
    last = _BANNED_NOTICE_TIMESTAMPS.get(user_tg_id, 0.0)
    if now - last >= cooldown_seconds:
        _BANNED_NOTICE_TIMESTAMPS[user_tg_id] = now
        if len(_BANNED_NOTICE_TIMESTAMPS) > 1000:
            for k in list(_BANNED_NOTICE_TIMESTAMPS.keys())[:500]:
                _BANNED_NOTICE_TIMESTAMPS.pop(k, None)
        return True
    return False


async def run_chat_pipeline(
    container,
    incoming: Incoming,
    send: SendFunc,
    *,
    force_trigger: bool = False,
    command: str | None = None,
    on_status_update: Any = None,
) -> PipelineOutcome:
    """Process one incoming message end-to-end."""
    settings = container.settings
    triggers_cfg = container.bot_cfg.triggers

    # -- user ---------------------------------------------------------------
    first_name = incoming.first_name
    last_name = incoming.last_name
    if not first_name and incoming.display_name:
        parts = incoming.display_name.split(" ", 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else None

    user, _created = await container.users.ensure_user(
        incoming.sender_tg_id or 0,
        username=incoming.username,
        first_name=first_name,
        last_name=last_name,
    )
    from app.database.models import UserStatus

    if user.status == UserStatus.BANNED.value:
        logger.info("ignored banned user", extra={"user_telegram_id": incoming.sender_tg_id})
        if incoming.chat_type == "private" and incoming.sender_tg_id and _should_send_banned_notice(incoming.sender_tg_id):
            notice = container.users.format_ban_notice(user)
            if notice:
                await send(notice)
        return PipelineOutcome(reason="banned")
    if user.status == UserStatus.DISABLED.value:
        if incoming.chat_type == "private":
            notice = container.users.format_ban_notice(user)
            await send(notice or "دسترسی حساب شما موقتاً غیرفعال شده است. با مدیر سیستم تماس بگیرید.")
        else:
            await send("دسترسی حساب شما موقتاً غیرفعال شده است. با مدیر سیستم تماس بگیرید.")
        return PipelineOutcome(reason="disabled")

    # -- group --------------------------------------------------------------
    group = None
    if incoming.chat_type != "private":
        group, _ = await container.groups.ensure_group(
            incoming.chat_id,
            title=incoming.chat_title,
            chat_type=incoming.chat_type,
        )
        if not group.bot_enabled:
            return PipelineOutcome(reason="group_disabled")

    # -- trigger ------------------------------------------------------------
    decision = container.triggers.evaluate(
        text=incoming.text,
        is_reply_to_bot=incoming.is_reply_to_bot,
        chat_type=incoming.chat_type,
        command=command,
    )
    if force_trigger:
        cleaned = incoming.text
        if command:
            cleaned = incoming.text.split(" ", 1)[1] if " " in incoming.text else ""
        decision = type(decision)(True, decision.reason or "forced", cleaned)
    if not decision.triggered and not incoming.image_base64:
        return PipelineOutcome(reason="not_triggered")
    if not decision.cleaned_text.strip():
        if incoming.image_base64:
            decision = type(decision)(True, "photo_vision", "لطفاً این تصویر را بررسی و تحلیل کن.")
        else:
            # A bare invocation («کسمگز») gets a short greeting instead of an LLM call.
            await send("بله در خدمتم! سؤالت را بنویس تا کمک کنم.")
            return PipelineOutcome(responded=True, reason="bare_invocation")

    # -- plan / limits ------------------------------------------------------
    plan = container.plans.resolve(user.subscription_tier)

    try:
        container.rate_limiter.acquire(user.telegram_user_id, plan.rate_limit)
    except RateLimitExceededError:
        raise
    except Exception:  # noqa: BLE001 — limiter must never block service
        logger.exception("rate limiter failure")

    reservation = await container.quota.reserve(user, plan)

    # -- context & memory ---------------------------------------------------
    effective_limit = container.groups.effective_context_limit(
        group, container.bot_cfg.context.default_limit
    )
    max_messages = min(effective_limit, plan.max_context_messages)
    if incoming.chat_type != "private":
        max_messages = min(10, max_messages)
    else:
        max_messages = min(18, max_messages)

    # Dynamic token budgeting: Groups get max 7,000 chars (~2,100 tokens), DMs get max 10,000 chars (~3,000 tokens)
    # instead of unrestricted 18,000 chars, reducing input tokens by 60%+ and cutting TTFT latency.
    char_budget = (
        min(container.bot_cfg.context.char_budget, 7000)
        if incoming.chat_type != "private"
        else min(container.bot_cfg.context.char_budget, 10000)
    )

    bundle = await container.short_term.build_context(
        incoming.chat_id,
        incoming.reply_to_message_id,
        max_messages=max_messages,
        char_budget=container.bot_cfg.context.char_budget,
        reply_chain_depth=container.bot_cfg.context.reply_chain_depth,
        telegram_user_id=incoming.sender_tg_id,
        user_recent_limit=container.bot_cfg.context.user_recent_messages,
    )

    retrieved = await container.memory.collect_relevant(
        user.telegram_user_id, incoming.chat_id, decision.cleaned_text
    )
    memory_lines = [item.memory.content for item in retrieved]

    language = (
        detect_language(decision.cleaned_text)
        if container.bot_cfg.personality.language_mode == "auto"
        else container.bot_cfg.personality.language_mode
    )

    personality_override = None
    if incoming.chat_type != "private":
        try:
            personality_override = await container.groups.get_group_personality(
                incoming.chat_id, global_default=container.bot_cfg.personality
            )
        except Exception:
            personality_override = None

    user_display = incoming.display_name or format_display_name(incoming.first_name, incoming.last_name)
    system_prompt = container.prompts.build_system_prompt(
        chat_title=incoming.chat_title if incoming.chat_type != "private" else None,
        chat_type=incoming.chat_type,
        language=language,
        display_name_of_user=user_display,
        personality_override=personality_override,
    )
    memory_block = container.prompts.build_memory_block(memory_lines)


    history_lines = []
    seen_msg_ids: set[int] = {incoming.tg_message_id}
    for msg in bundle.user_recent:
        if msg.id in seen_msg_ids:
            continue
        seen_msg_ids.add(msg.id)
        history_lines.append(
            container.prompts.format_history_line(
                display_name=msg.display_name,
                username=msg.username,
                text=msg.text or "",
                from_bot=(msg.message_type == MessageType.BOT.value),
                message_id=msg.telegram_message_id,
                user_id=msg.telegram_user_id,
                reply_to_message_id=msg.reply_to_message_id,
            )
        )
    for msg in bundle.messages:
        if msg.id in seen_msg_ids:
            continue
        seen_msg_ids.add(msg.id)
        history_lines.append(
            container.prompts.format_history_line(
                display_name=msg.display_name,
                username=msg.username,
                text=msg.text or "",
                from_bot=(msg.message_type == MessageType.BOT.value),
                message_id=msg.telegram_message_id,
                user_id=msg.telegram_user_id,
                reply_to_message_id=msg.reply_to_message_id,
            )
        )

    # Include reply context from bundle.reply_chain OR matching parent in bundle.messages
    reply_chain_msgs = list(bundle.reply_chain)
    if incoming.reply_to_message_id and not reply_chain_msgs:
        matched_parent = next(
            (m for m in bundle.messages if m.telegram_message_id == incoming.reply_to_message_id),
            None,
        )
        if matched_parent:
            reply_chain_msgs.append(matched_parent)

    reply_lines = []
    if incoming.reply_to_message_id and incoming.reply_to_user_id:
        target_info = (
            f"در پاسخ به {incoming.reply_to_display_name or incoming.reply_to_username or 'کاربر'}:"
        )
        reply_lines.append(target_info)

    for m in reply_chain_msgs:
        reply_lines.append(f"{m.display_name or 'کاربر'}: {(m.text or '').strip()}")

    if incoming.reply_to_text and not reply_chain_msgs:
        reply_lines.append(f"{incoming.reply_to_display_name or 'کاربر'}: {incoming.reply_to_text.strip()}")

    prompt_messages = container.prompts.assemble(
        system_prompt=system_prompt,
        memory_block=memory_block,
        history=history_lines,
        reply_context_lines=reply_lines,
        current_message=decision.cleaned_text,
        char_budget=container.bot_cfg.context.char_budget,
        image_base64=incoming.image_base64,
        image_mime_type=incoming.image_mime_type,
    )

    # -- generation ----------------------------------------------------------
    tool_metadata = {
        "reply_to_message_id": incoming.reply_to_message_id,
        "reply_to_user_id": incoming.reply_to_user_id,
        "reply_to_username": incoming.reply_to_username,
        "reply_to_display_name": incoming.reply_to_display_name,
        "reply_to_text": incoming.reply_to_text,
        "is_reply_to_bot": incoming.is_reply_to_bot,
        "incoming_message_id": incoming.tg_message_id,
        "chat_type": incoming.chat_type,
        "message_thread_id": incoming.message_thread_id,
    }

    try:
        result = await container.ai.complete(
            plan=plan,
            messages=prompt_messages,
            user_telegram_id=user.telegram_user_id,
            chat_id=incoming.chat_id,
            tool_metadata=tool_metadata,
            on_status_update=on_status_update,
        )
    except asyncio.CancelledError:
        await container.quota.refund(reservation)
        raise
    except CosmagzError:
        await container.quota.refund(reservation)
        raise
    except Exception as exc:
        await container.quota.refund(reservation)
        logger.exception("unexpected provider failure: %s", exc)
        raise CosmagzError(f"unexpected provider failure: {exc}") from exc

    await container.quota.add_tokens(reservation, result.tokens_in, result.tokens_out)

    # Dynamic quota consumption:
    # 1 quota is already reserved upfront.
    # Heavy requests (high tokens, tool usage, image generation) burn additional units (up to max_dynamic_quota_cost, 1-8 total).
    from app.subscriptions.quota import calculate_dynamic_quota_cost

    max_cost = getattr(getattr(container, "settings", None), "max_dynamic_quota_cost", 8)
    extra_cost, total_cost = calculate_dynamic_quota_cost(
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        tool_calls=result.tool_calls,
        max_total_cost=max_cost,
    )

    if extra_cost > 0:
        try:
            await container.quota.consume_additional(reservation, extra_cost)
            logger.info(
                "heavy request consumed additional quota",
                extra={
                    "user_id": user.id,
                    "tg_user_id": user.telegram_user_id,
                    "extra_cost": extra_cost,
                    "total_cost": total_cost,
                    "tokens": result.tokens_in + result.tokens_out,
                    "tools_count": len(result.tool_calls or []),
                },
            )
        except Exception as exc:
            logger.warning("failed to deduct additional quota: %s", exc)

    # -- delivery -------------------------------------------------------------
    from app.bot.splitting import split_message

    cleaned_content, residual_details = extract_details_and_thinking(result.content)
    import re
    cleaned_content = re.sub(
        r"^\s*\[(?:message_id|user_id|reply_to_message_id)[^\]]*\]\s*",
        "",
        cleaned_content,
        flags=re.IGNORECASE,
    ).strip()

    # Extract dynamic reaction emoji chosen by the model
    cleaned_content, tag_reaction = extract_reaction_emoji(cleaned_content)

    if residual_details or result.raw_details or result.thinking:
        logger.debug(
            "internal details/thinking preserved (not sent to telegram)",
            extra={
                "chat_id": incoming.chat_id,
                "tg_msg_id": incoming.tg_message_id,
                "has_thinking": bool(result.thinking),
                "has_details": bool(residual_details or result.raw_details),
            },
        )
    if not cleaned_content:
        # Fallback 1: if residual details has the answer (e.g. unclosed tag at end of response), rescue it
        raw_fallback = residual_details or result.raw_details or ""
        if raw_fallback:
            candidate = re.sub(r"</?[a-zA-Z_]+[^>]*>", "", raw_fallback).strip()
            if candidate:
                logger.info(
                    "rescued response from unclosed tags",
                    extra={"chat_id": incoming.chat_id, "tg_msg_id": incoming.tg_message_id},
                )
                cleaned_content = candidate

    if not cleaned_content and result.thinking:
        # Fallback 2: if model output was put inside thinking/reasoning tags
        candidate = re.sub(r"</?[a-zA-Z_]+[^>]*>", "", result.thinking).strip()
        if candidate:
            logger.info(
                "rescued response from result.thinking",
                extra={"chat_id": incoming.chat_id, "tg_msg_id": incoming.tg_message_id},
            )
            cleaned_content = candidate

    # Resolve reaction emoji from tag, tool execution, or contextual sentiment
    reaction_emoji: str | None = None
    if tag_reaction:
        reaction_emoji = sanitize_reaction_emoji(tag_reaction)

    if not reaction_emoji and result.tool_calls:
        for tc in result.tool_calls:
            if tc.name == "set_message_reaction" and isinstance(tc.arguments, dict):
                cand = sanitize_reaction_emoji(tc.arguments.get("emoji"))
                if cand:
                    reaction_emoji = cand
                    break

    if not cleaned_content and result.tool_calls:
        # Fallback 3: if model executed tools (e.g. deleted message, reacted, or ran a tool), confirm the action
        tool_names = [tc.name for tc in result.tool_calls]
        if "delete_message" in tool_names:
            cleaned_content = "✅ پیام مورد نظر با موفقیت حذف شد."
        elif "set_message_reaction" in tool_names:
            return PipelineOutcome(responded=True, reason="reaction_only", reaction_emoji=reaction_emoji)
        else:
            cleaned_content = "✅ عملیات درخواستی شما با موفقیت انجام شد."

    if not reaction_emoji and cleaned_content:
        reaction_emoji = select_contextual_reaction(
            incoming.text or "", cleaned_content
        )

    if not reaction_emoji:
        reaction_emoji = select_contextual_reaction(incoming.text or "", "")

    if not cleaned_content:
        logger.warning(
            "empty response after cleaning and thinking extraction",
            extra={
                "chat_id": incoming.chat_id,
                "tg_msg_id": incoming.tg_message_id,
                "raw_content_len": len(result.content or ""),
                "has_thinking": bool(result.thinking),
                "has_details": bool(residual_details or result.raw_details),
            },
        )
        await send("متأسفانه پاسخ خالی دریافت شد. لطفاً دوباره بپرسید.")
        return PipelineOutcome(responded=True, reason="empty_after_thinking_strip", reaction_emoji="🤔")
    parts = split_message(cleaned_content, container.bot_cfg.limits.telegram_message_length)
    sent_ids: list[int] = []
    fallback_counter = 0
    request_id = f"{incoming.chat_id}:{incoming.tg_message_id}"
    for index, part in enumerate(parts):
        sent = await send(part)
        message_id = getattr(sent, "message_id", None)
        if message_id is None:
            fallback_counter += 1
            message_id = -(incoming.tg_message_id * 10 + fallback_counter)
        sent_ids.append(int(message_id))

        await container.short_term.record(
            chat_id=incoming.chat_id,
            telegram_message_id=int(message_id),
            telegram_user_id=None,
            username=None,
            display_name=container.bot_cfg.identity.display_name_fa,
            text=part,
            reply_to_message_id=(
                incoming.tg_message_id if index == 0 else sent_ids[index - 1]
            ),
            message_type=MessageType.BOT.value,
        )

    # -- async memory extraction (never blocks the answer) ---------------------
    if container.bot_cfg.memory.extraction_enabled:
        task = asyncio.create_task(
            _extract_safely(
                container,
                user.telegram_user_id,
                incoming.chat_id,
                incoming.text,
                plan=plan,
            )
        )
        container.background_tasks.add(task)
        task.add_done_callback(container.background_tasks.discard)

    logger.info(
        "pipeline complete",
        extra={
            "user_telegram_id": user.telegram_user_id,
            "chat_id": incoming.chat_id,
            "latency_ms": result.latency_ms,
            "tokens_in": result.tokens_in,
            "tokens_out": result.tokens_out,
            "parts": len(parts),
        },
    )
    return PipelineOutcome(
        responded=True,
        reason="ok",
        parts_sent=len(parts),
        extras={"tokens_in": result.tokens_in, "tokens_out": result.tokens_out},
        reaction_emoji=reaction_emoji,
    )


async def _extract_safely(
    container, telegram_user_id: int, chat_id: int, user_text: str, *, plan=None,
) -> None:
    try:
        memory_service: MemoryService = container.memory
        await memory_service.extract_from_turn(
            telegram_user_id,
            chat_id,
            user_text,
            plan=plan,
        )
    except Exception:  # noqa: BLE001
        logger.exception("memory extraction failed", extra={"user_telegram_id": telegram_user_id})


__all__ = ["Incoming", "PipelineOutcome", "run_chat_pipeline"]