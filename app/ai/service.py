"""AIService — generation orchestration: routing, input clamping, retries,
structured request logging. The Telegram layer never talks to providers.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.prompts.builder import PromptBuilder
from app.ai.providers.base import ChatMessage, GenerationResult, GenerateOptions, ToolCall
from app.ai.router import ModelRouter
from app.config.app_config import BotAppConfig
from app.config.settings import Settings
from app.database.base import session_scope
from app.database.repositories.bundle import Repositories
from app.exceptions import ProviderError, ProviderTimeoutError
from app.utils.logging_setup import get_logger
from app.utils.text import estimate_tokens

logger = get_logger(__name__)

_SUPER_ADMIN_TOOLS = {
    "admin_bash_execute",
    "super_admin_manage_user",
    "list_active_chats",
    "get_bot_stats",
    "check_host_status",
}

_GROUP_ADMIN_MODERATION_TOOLS = {
    "moderate_chat_member",
    "manage_chat",
    "inspect_chat_members",
    "get_chat_info",
    "send_poll",
    "manage_forum_topic",
    "purge_messages",
    "delete_message",
    "group_settings",
    "customize_group_settings",
    "manage_channel",
    "copy_or_forward_message",
    "read_chat_history",
}

_MEDIA_TOOLS = {
    "get_user_profile_photos",
    "send_photo",
    "transcribe_voice",
    "generate_image",
    "send_voice_response",
}

_ADMIN_MODERATION_KEYWORDS = (
    "بن", "میوت", "سنجاق", "پین", "اخراج", "ادمین", "لینک", "بیو", "تایتل",
    "اطلاعات گروه", "انپین", "آنپین", "تاپیک", "نظرسنجی", "کوییز", "کوئیز",
    "پاکسازی", "حذف پیام", "پاک", "حذف", "دیلیت", "پاک کن", "حذف کن", "پاکش کن",
    "تنظیمات گروه", "خروج", "لفت", "اعضا", "رتبه",
    "خوشامد", "خوش‌آمد", "ولکام", "خداحافظی", "کانال", "پست",
    "پیام", "چت", "خلاصه", "گفتن", "بحث", "صحبت", "تاریخچه", "سابقه", "گپ",
    "سکوت", "ساکت", "خفه", "بی‌صدا", "بی صدا", "ساکتش کن", "سکوتش کن", "میوتش کن",
    "کیکش کن", "بندازش بیرون", "بیرونش کن", "سایلنت", "سایلنتش کن",
    "ban", "mute", "unmute", "pin", "unpin", "kick", "admin", "poll", "topic", "leave", "purge",
    "delete", "del", "history", "recent", "messages", "summary", "welcome", "farewell", "channel", "post",
    "silence", "shutup", "silent",
)

_BASH_KEYWORDS = (
    "bash", "shell", "دستور", "ترمینال", "کامند", "سرور", "هاست", "پورت", "سرویس",
    "لاگ", "دیسک", "رم", "سیستم", "داکر", "ریستارت", "فرایند", "پروسس", "اجرا کن",
    "exec", "terminal", "command", "run", "systemctl", "docker", "disk", "log", "ps", "kill", "status", "uptime",
)

_MEDIA_KEYWORDS = (
    "عکس", "پروفایل", "تصویر", "نقاشی", "طراحی", "بکش", "بساز", "صدا", "ویس", "بگو", "بخون",
    "photo", "pic", "image", "draw", "paint", "imagine", "voice", "audio", "speech", "tts",
)

_SIMPLE_GREETINGS = {
    "سلام", "درود", "سلام علیک", "سلام کسمگز", "خوبی", "چطوری", "صبح بخیر",
    "عصر بخیر", "شب بخیر", "مرسی", "ممنون", "تشکر", "دستت درد نکنه", "دمت گرم",
    "hi", "hello", "hey", "yo",
}

_QUERY_HINT_KEYWORDS = (
    "؟", "?", "دلار", "نرخ", "قیمت", "ارز", "طلا", "سکه", "تتر", "بیت",
    "هوا", "آب و هوا", "سرچ", "جستجو", "کیه", "چیه", "چنده", "چرا", "کجا",
    "چگونه", "کد", "پایتون", "لینوکس", "خبر", "جدید", "search", "price", "weather",
)


def _format_tool_action_label(name: str) -> str:
    labels = {
        "web_search": "در حال وب‌سرچ و جستجوی آنلاین",
        "web_fetch": "در حال استخراج و مطالعه صفحه وب",
        "generate_image": "در حال پردازش و تولید تصویر",
        "prices": "در حال استعلام نرخ‌های زنده بازار",
        "weather": "در حال دریافت وضعیت آب‌وهوا",
        "wiki": "در حال جستجو در دانشنامه",
        "transcribe_voice": "در حال تبدیل پیام صوتی به متن",
        "calculator": "در حال محاسبه دقیق ریاضی",
        "manage_user_memory": "در حال به‌روزرسانی حافظه کاربر",
        "scheduled_tasks": "در حال مدیریت تسک‌های زمان‌بندی‌شده",
        "discipline_user": "در حال اعمال قوانین انضباطی",
    }
    return labels.get(name, f"در حال اجرای ابزار {name}")


class AIService:
    def __init__(
        self,
        router: ModelRouter,
        builder: PromptBuilder,
        settings: Settings,
        bot_cfg: BotAppConfig,
        sessionmaker: async_sessionmaker | None = None,
        notifier: Any = None,
        tools: Any = None,
    ) -> None:
        self._router = router
        self._builder = builder
        self._settings = settings
        self._bot_cfg = bot_cfg
        self._sessionmaker = sessionmaker
        self._notifier = notifier
        self._tools = tools

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        if isinstance(exc, ProviderTimeoutError):
            return True
        if isinstance(exc, (httpx.ConnectError, httpx.ReadError, httpx.NetworkError)):
            return True
        if isinstance(exc, ProviderError):
            msg = str(exc).lower()
            if "429" in msg or "500" in msg or "502" in msg or "503" in msg or "504" in msg:
                return True
        return False

    async def _execute_single_generate(
        self,
        *,
        provider,
        model: str,
        messages: list[ChatMessage],
        options: GenerateOptions,
        request_id: str,
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        on_status_update: Any = None,
    ) -> GenerationResult:
        configured_retries = self._settings.llm_max_retries if isinstance(self._settings.llm_max_retries, int) else 0
        attempts = max(5, 1 + configured_retries)
        last_error: Exception | None = None

        for attempt in range(attempts):
            if attempt > 0 and on_status_update:
                try:
                    await on_status_update(f"⏳ پاسخ مدل طول کشید؛ تلاش مجدد ({attempt + 1} از {attempts})...")
                except Exception:
                    pass

            async def _notify_delayed() -> None:
                try:
                    await asyncio.sleep(30.0)
                    if on_status_update:
                        await on_status_update(
                            f"⏳ مدل هنوز پاسخی نداده، همچنان در حال پیگیری (تلاش {attempt + 1} از {attempts})..."
                        )
                except asyncio.CancelledError:
                    pass

            timer_task = asyncio.create_task(_notify_delayed())
            try:
                result = await provider.generate(messages, options)
            except Exception as exc:  # noqa: BLE001 — logged then re-raised as-is
                last_error = exc
                is_retryable = self._is_retryable_error(exc)
                retryable = is_retryable and (attempt + 1 < attempts)
                logger.warning(
                    "llm attempt failed",
                    extra={
                        "request_id": request_id,
                        "provider": provider.name,
                        "model": model,
                        "attempt": attempt + 1,
                        "error": str(exc)[:300],
                        "retrying": retryable,
                    },
                )
                if not retryable:
                    await self._log_request(
                        request_id,
                        user_telegram_id=user_telegram_id,
                        chat_id=chat_id,
                        provider=provider.name,
                        model=model,
                        latency_ms=None,
                        tokens_in=None,
                        tokens_out=None,
                        success=False,
                        error=str(exc)[:500],
                    )
                    if self._notifier is not None:
                        await self._notifier.notify_exception(
                            exc,
                            category=f"provider:{provider.name}",
                            context=f"model={model}; users will see an error message",
                        )
                    raise
                backoff_delay = min(0.5 * (2**attempt) + random.uniform(0, 0.3), 5.0)
                await asyncio.sleep(backoff_delay)
                continue
            finally:
                timer_task.cancel()
            return result

        raise last_error or Exception("generation failed")  # pragma: no cover

    def _filter_tools_for_request(
        self,
        active_tools: Any,
        messages: list[ChatMessage],
        user_telegram_id: int | None,
        chat_id: int | None,
        tool_metadata: dict[str, Any] | None,
    ) -> list[dict[str, Any]] | None:
        """Role- and intent-based tool gating to eliminate token bloat."""
        if active_tools is None:
            return None

        is_super = (
            user_telegram_id is not None
            and self._settings.admin_telegram_id is not None
            and int(user_telegram_id) == int(self._settings.admin_telegram_id)
        )

        all_schemas = active_tools.list_schemas()
        last_user_msg = next((m for m in reversed(messages) if m.role == "user"), None)
        user_text = (last_user_msg.content or "").strip().lower() if last_user_msg else ""
        has_image = bool(last_user_msg and (last_user_msg.image_base64 or last_user_msg.image_mime_type))
        chat_type = (tool_metadata or {}).get("chat_type") or ("private" if chat_id and chat_id > 0 else "group")

        is_simple_greeting = (
            len(user_text) < 18
            and any(user_text == g or user_text.startswith(g + " ") for g in _SIMPLE_GREETINGS)
            and not any(k in user_text for k in _QUERY_HINT_KEYWORDS)
            and not has_image
        )

        if is_simple_greeting and not is_super:
            schemas = [s for s in all_schemas if s.name == "set_message_reaction"]
            return [
                {
                    "type": "function",
                    "function": {"name": s.name, "description": s.description, "parameters": s.parameters},
                }
                for s in schemas
            ]

        needs_admin_tools = is_super or (
            chat_type != "private" and any(k in user_text for k in _ADMIN_MODERATION_KEYWORDS)
        )
        needs_media_tools = is_super or has_image or any(k in user_text for k in _MEDIA_KEYWORDS)
        needs_bash = is_super and any(k in user_text for k in _BASH_KEYWORDS)

        filtered_schemas = []
        for s in all_schemas:
            if s.name == "admin_bash_execute" and not needs_bash:
                continue
            if s.name in _SUPER_ADMIN_TOOLS and not is_super:
                continue
            if s.name in _GROUP_ADMIN_MODERATION_TOOLS and not needs_admin_tools:
                continue
            if s.name in _MEDIA_TOOLS and not needs_media_tools:
                continue
            filtered_schemas.append(s)

        if not filtered_schemas:
            return None

        return [
            {
                "type": "function",
                "function": {
                    "name": s.name,
                    "description": s.description,
                    "parameters": s.parameters,
                },
            }
            for s in filtered_schemas
        ]

    async def complete(
        self,
        *,
        plan,
        messages: list[ChatMessage],
        temperature: float = 0.7,
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        tools: Any = None,
        tool_metadata: dict[str, Any] | None = None,
        on_status_update: Any = None,
    ) -> GenerationResult:
        """Generate a completion under the plan's limits; log the outcome."""
        provider, model = self._router.route_for_plan(plan, user_telegram_id=user_telegram_id)
        active_tools = tools if tools is not None else self._tools

        tool_defs = self._filter_tools_for_request(
            active_tools=active_tools,
            messages=messages,
            user_telegram_id=user_telegram_id,
            chat_id=chat_id,
            tool_metadata=tool_metadata,
        )

        options = GenerateOptions(
            model=model,
            max_output_tokens=plan.max_output_tokens,
            temperature=temperature,
            timeout_seconds=self._settings.llm_timeout_seconds,
            tools=tool_defs,
        )

        request_id = str(uuid.uuid4())
        curr_messages = self._clamp_to_input_budget(messages, plan.max_input_tokens)

        total_tokens_in = 0
        total_tokens_out = 0
        total_latency_ms = 0
        max_tool_iterations = 5
        all_executed_tool_calls: list[ToolCall] = []
        final_result: GenerationResult | None = None

        for _iteration in range(max_tool_iterations):
            # When entering iteration >= 1, compact prior oversized tool outputs to avoid doubling context
            if _iteration > 0:
                from dataclasses import replace
                for idx, m in enumerate(curr_messages):
                    if m.role == "tool" and len(m.content) > 2000:
                        curr_messages[idx] = replace(m, content=m.content[:1900] + "... [خلاصه دور قبل]")
            elif on_status_update:
                try:
                    await on_status_update("🤔 کسمگز در حال تفکر و پردازش پاسخ...")
                except Exception:
                    pass

            result: GenerationResult | None = None
            try:
                result = await self._execute_single_generate(
                    provider=provider,
                    model=model,
                    messages=curr_messages,
                    options=options,
                    request_id=request_id,
                    user_telegram_id=user_telegram_id,
                    chat_id=chat_id,
                    on_status_update=on_status_update,
                )
            except Exception as primary_exc:
                fallbacks: list[tuple[Any, str]] = []
                if hasattr(self._router, "fallback_candidates_for_plan"):
                    fallbacks = self._router.fallback_candidates_for_plan(plan, provider.name)
                elif hasattr(self._router, "fallback_for_plan"):
                    single_fb = self._router.fallback_for_plan(plan, provider.name)
                    if single_fb:
                        fallbacks = [single_fb]

                fb_success = False
                for fb_provider, fb_model in fallbacks:
                    logger.warning(
                        "Primary LLM provider '%s' failed (%s); failing over to backup provider '%s' (model: %s)",
                        provider.name,
                        primary_exc,
                        fb_provider.name,
                        fb_model,
                    )
                    from dataclasses import replace

                    fb_options = replace(options, model=fb_model)
                    try:
                        result = await self._execute_single_generate(
                            provider=fb_provider,
                            model=fb_model,
                            messages=curr_messages,
                            options=fb_options,
                            request_id=request_id,
                            user_telegram_id=user_telegram_id,
                            chat_id=chat_id,
                            on_status_update=on_status_update,
                        )
                        provider = fb_provider
                        model = fb_model
                        options = fb_options
                        fb_success = True
                        break
                    except Exception as fb_exc:
                        logger.warning(
                            "Backup provider '%s' failed (%s); trying next available fallback...",
                            fb_provider.name,
                            fb_exc,
                        )
                        continue

                if not fb_success or result is None:
                    # If all fallbacks failed or none available, re-raise primary provider error
                    # so error tracking and user messaging reflect the root cause (e.g. timeout on primary)
                    raise primary_exc
            assert result is not None
            total_tokens_in += result.tokens_in
            total_tokens_out += result.tokens_out
            total_latency_ms += result.latency_ms
            final_result = result

            if not result.tool_calls or not active_tools:
                break

            if on_status_update:
                action_labels = [_format_tool_action_label(tc.name) for tc in result.tool_calls]
                action_text = " و ".join(action_labels)
                try:
                    await on_status_update(f"⚙️ {action_text}...")
                except Exception:
                    pass

            all_executed_tool_calls.extend(result.tool_calls)

            # Execute tool calls
            curr_messages.append(
                ChatMessage(
                    role="assistant",
                    content=result.content or "",
                    tool_calls=result.tool_calls,
                )
            )

            for tc in result.tool_calls:
                tool_inst = active_tools.get(tc.name)
                if tool_inst is None:
                    curr_messages.append(
                        ChatMessage(
                            role="tool",
                            content=f"Error: tool '{tc.name}' not found.",
                            name=tc.name,
                            tool_call_id=tc.id,
                        )
                    )
                    continue

                tool_timeout: float = 10.0
                try:
                    import inspect
                    sig = inspect.signature(tool_inst.execute)
                    exec_kwargs: dict[str, Any] = {
                        "arguments": tc.arguments if isinstance(tc.arguments, dict) else {},
                        "user_telegram_id": user_telegram_id,
                        "chat_id": chat_id,
                    }
                    if "metadata" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                        exec_kwargs["metadata"] = tool_metadata

                    raw_timeout = getattr(
                        tool_inst, "execution_timeout", getattr(tool_inst, "_timeout", 10.0)
                    )
                    try:
                        tool_timeout = float(raw_timeout)
                    except (ValueError, TypeError):
                        tool_timeout = 10.0
                    tool_timeout = max(0.1, tool_timeout)

                    tool_res = await asyncio.wait_for(tool_inst.execute(**exec_kwargs), timeout=tool_timeout)
                    tool_content = tool_res.content if tool_res.success else f"Error: {tool_res.content}"
                    if len(tool_content) > 4500:
                        tool_content = tool_content[:4400] + "\n...[متن طولانی توسط سیستم خلاصه شد]"
                except asyncio.TimeoutError:
                    logger.warning("tool execution timed out", extra={"tool": tc.name, "timeout": tool_timeout})
                    tool_content = f"Error: Tool '{tc.name}' execution timed out after {int(tool_timeout)}s."
                except Exception as exc:
                    logger.warning("tool execution error", extra={"tool": tc.name, "error": str(exc)[:200]})
                    tool_content = f"Error executing tool {tc.name}: {type(exc).__name__}: {str(exc)[:100]}"

                curr_messages.append(
                    ChatMessage(
                        role="tool",
                        content=tool_content,
                        name=tc.name,
                        tool_call_id=tc.id,
                    )
                )

            curr_messages = self._clamp_to_input_budget(curr_messages, plan.max_input_tokens)

        tools_executed = len(curr_messages) > len(messages)
        if final_result is not None and not (final_result.content or "").strip() and (final_result.tool_calls or tools_executed):
            # Force one final synthesis completion without tools so model produces text from tool outputs
            options_no_tools = GenerateOptions(
                model=options.model,
                max_output_tokens=options.max_output_tokens,
                temperature=options.temperature,
                timeout_seconds=options.timeout_seconds,
                tools=None,
            )
            synthesis_messages = list(curr_messages) + [
                ChatMessage(
                    role="user",
                    content="بر اساس نتایج و اطلاعات ابزارهای بالا، پاسخ کامل، جامع و نهایی را به زبان فارسی برای کاربر بنویس.",
                )
            ]
            try:
                synthesis_result = await self._execute_single_generate(
                    provider=provider,
                    model=model,
                    messages=synthesis_messages,
                    options=options_no_tools,
                    request_id=request_id,
                    user_telegram_id=user_telegram_id,
                    chat_id=chat_id,
                )
                total_tokens_in += synthesis_result.tokens_in
                total_tokens_out += synthesis_result.tokens_out
                total_latency_ms += synthesis_result.latency_ms
                if (synthesis_result.content or "").strip():
                    final_result = synthesis_result
                elif synthesis_result.thinking and synthesis_result.thinking.strip():
                    from dataclasses import replace
                    final_result = replace(synthesis_result, content=synthesis_result.thinking.strip())
            except Exception as exc:
                logger.warning("synthesis completion failed: %s", exc)

            tool_calls_to_report = all_executed_tool_calls if all_executed_tool_calls else (final_result.tool_calls if final_result else None)

            # If model synthesis still produced empty text, synthesize directly from tool outputs
            if not (final_result.content or "").strip() and tools_executed:
                tool_lines = []
                for m in curr_messages:
                    if m.role == "tool" and m.content:
                        tool_lines.append(m.content)
                if tool_lines:
                    final_result = GenerationResult(
                        content="\n\n".join(tool_lines),
                        provider=provider.name,
                        model=model,
                        tokens_in=total_tokens_in,
                        tokens_out=total_tokens_out,
                        latency_ms=total_latency_ms,
                        tool_calls=tool_calls_to_report,
                        thinking=None,
                        raw_details=None,
                    )

        if final_result is None:
            raise Exception("generation failed")

        cached_tokens = getattr(final_result, "cached_tokens", 0)
        tool_calls_to_report = all_executed_tool_calls if all_executed_tool_calls else final_result.tool_calls
        result = GenerationResult(
            content=final_result.content,
            provider=provider.name,
            model=final_result.model,
            tokens_in=total_tokens_in,
            tokens_out=total_tokens_out,
            latency_ms=total_latency_ms,
            cached_tokens=cached_tokens,
            tool_calls=tool_calls_to_report,
            thinking=final_result.thinking,
            raw_details=final_result.raw_details,
        )

        logger.info(
            "llm request ok",
            extra={
                "request_id": request_id,
                "user_telegram_id": user_telegram_id,
                "chat_id": chat_id,
                "provider": provider.name,
                "model": result.model,
                "latency_ms": result.latency_ms,
                "tokens_in": result.tokens_in,
                "tokens_out": result.tokens_out,
                "cached_tokens": cached_tokens,
                "tool_call_count": len(all_executed_tool_calls) if all_executed_tool_calls else (len(final_result.tool_calls or []) if final_result else 0),
                "tools_attached_count": len(options.tools or []),
            },
        )
        if total_tokens_in > 12000:
            logger.warning(
                "HIGH_TOKEN_ALERT: request %s consumed %d input tokens (threshold: 12000) [provider=%s, model=%s, tools=%d]",
                request_id,
                total_tokens_in,
                provider.name,
                result.model,
                len(options.tools or []),
            )
        await self._log_request(
            request_id,
            user_telegram_id=user_telegram_id,
            chat_id=chat_id,
            provider=provider.name,
            model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            success=True,
            error=None,
        )
        return result

    @staticmethod
    def _clamp_to_input_budget(messages: list[ChatMessage], max_input_tokens: int) -> list[ChatMessage]:
        """Drop oldest history messages while over the plan's input budget,

        preserving system instructions and the current active user/tool exchange.
        """
        total = sum(estimate_tokens(m.content) for m in messages)
        if total <= max_input_tokens or len(messages) <= 1:
            return messages

        kept = list(messages)

        from dataclasses import replace

        # Truncate oversized tool message contents if excessively long
        for idx, m in enumerate(kept):
            if m.role == "tool" and m.content and len(m.content) > 4500:
                kept[idx] = replace(m, content=m.content[:4400] + "\n...[متن طولانی توسط سیستم خلاصه شد]")

        total = sum(estimate_tokens(m.content) for m in kept)
        if total <= max_input_tokens:
            return kept

        # Identify the active turn (from the last user message onwards)
        last_user_idx = -1
        for idx in range(len(kept) - 1, -1, -1):
            if kept[idx].role == "user":
                last_user_idx = idx
                break

        # Prune only past history prior to the current user message (index 1 to last_user_idx - 1)
        while total > max_input_tokens and last_user_idx > 1:
            dropped = kept.pop(1)
            last_user_idx -= 1
            total -= estimate_tokens(dropped.content)

        return kept

    async def _log_request(self, request_id: str, **fields) -> None:
        if self._sessionmaker is None:
            return
        try:
            async with session_scope(self._sessionmaker) as session:
                repos = Repositories(session)
                await repos.request_logs.record(request_id, **fields)
        except Exception:  # noqa: BLE001 — logging must never break requests
            logger.exception("failed to persist request log")

    async def close(self) -> None:
        await self._router.close()