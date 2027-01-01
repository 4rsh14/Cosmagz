"""OpenAI-compatible chat-completions provider.

Works with OpenAI, local servers (LM Studio / llama.cpp / freellmapi proxies),
Groq, DeepSeek, and any other endpoint implementing POST /chat/completions.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from app.ai.key_pool import KeyPool
from app.ai.providers.base import (
    ChatMessage,
    GenerationResult,
    GenerateOptions,
    LLMProvider,
    ToolCall,
)
from app.exceptions import (
    EmptyResponseError,
    InvalidProviderResponseError,
    ModelUnavailableError,
    ProviderError,
    ProviderTimeoutError,
)
from app.utils.logging_setup import get_logger
from app.utils.text import estimate_tokens, extract_details_and_thinking

logger = get_logger(__name__)

_MODEL_ERROR_MARKERS = ("model not found", "model_not_found", "does not exist", "not found", "invalid model")


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        name: str,
        base_url: str,
        api_keys: list[str] | str | None = None,
        *,
        cooldown_seconds: float = 60.0,
        timeout_seconds: float = 60.0,
        proxy_url: str | None = None,
        api_key: str | None = None,  # Backward compatibility
    ) -> None:
        self.name = name
        self._base_url = base_url.rstrip("/")
        keys = api_keys if api_keys is not None else api_key
        self._key_pool = KeyPool(name, keys, default_cooldown_seconds=cooldown_seconds)
        headers = {"Content-Type": "application/json"}
        self._default_timeout = timeout_seconds
        timeout = httpx.Timeout(timeout_seconds, connect=min(15.0, timeout_seconds))
        proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=timeout,
            proxy=proxy,
            trust_env=bool(proxy),
            limits=limits,
        )

    async def generate(
        self, messages: list[ChatMessage], options: GenerateOptions
    ) -> GenerationResult:
        formatted_messages: list[dict[str, Any]] = []
        for m in messages:
            if m.image_base64:
                mime = m.image_mime_type or "image/jpeg"
                content_parts: list[dict[str, Any]] = [
                    {"type": "text", "text": m.content or "Please analyze this image."}
                ]
                content_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{m.image_base64}"},
                    }
                )
                msg_dict: dict[str, Any] = {"role": m.role, "content": content_parts}
            else:
                msg_dict = {"role": m.role, "content": m.content}
            if m.tool_call_id:
                msg_dict["tool_call_id"] = m.tool_call_id
            if m.name:
                msg_dict["name"] = m.name
            if m.tool_calls:
                msg_dict["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False)
                            if isinstance(tc.arguments, dict)
                            else str(tc.arguments),
                        },
                    }
                    for tc in m.tool_calls
                ]
            formatted_messages.append(msg_dict)

        payload: dict[str, Any] = {
            "model": options.model,
            "messages": formatted_messages,
            "max_tokens": options.max_output_tokens,
            "temperature": options.temperature,
            "stream": False,
        }
        if options.tools:
            payload["tools"] = options.tools

        current_key = await self._key_pool.get_next_key()
        req_headers: dict[str, str] = {}
        if current_key:
            req_headers["Authorization"] = f"Bearer {current_key}"

        started = time.monotonic()
        t_sec = options.timeout_seconds if options.timeout_seconds is not None else self._default_timeout
        req_timeout = httpx.Timeout(t_sec, connect=min(15.0, t_sec))
        try:
            response = await self._client.post(
                "/chat/completions", json=payload, headers=req_headers, timeout=req_timeout
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(f"{self.name} request timed out") from exc
        except httpx.HTTPStatusError as exc:
            raise ProviderError(f"{self.name} HTTP error ({exc.response.status_code}): {exc}") from exc
        except httpx.RequestError as exc:
            raise ProviderError(f"{self.name} network error: {exc}") from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        return await self._parse_response(response, options, latency_ms, current_key=current_key)

    @staticmethod
    def _parse_sse_text(text: str, default_model: str) -> dict[str, Any]:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls_map: dict[int, dict[str, Any]] = {}
        model = None
        finish_reason = None
        usage: dict[str, Any] = {}

        for line in text.splitlines():
            line = line.strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if "model" in chunk and chunk["model"]:
                model = chunk["model"]
            if "usage" in chunk and isinstance(chunk["usage"], dict):
                usage = chunk["usage"]

            if "error" in chunk:
                err_data = chunk["error"]
                err_msg = err_data.get("message") if isinstance(err_data, dict) else str(err_data)
                raise ProviderError(f"upstream error in stream: {err_msg}")

            pf = chunk.get("promptFeedback") or (chunk.get("response") or {}).get("promptFeedback")
            if isinstance(pf, dict) and pf.get("blockReason"):
                content_parts.append("متأسفانه نمی‌توانم به این درخواست پاسخ دهم؛ این پیام با قوانین محتوایی و فیلترهای ایمنی مدل هوش مصنوعی مغایرت دارد.")
                break

            choices = chunk.get("choices", [])
            if not choices or not isinstance(choices, list):
                continue
            choice = choices[0]
            if not isinstance(choice, dict):
                continue

            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]

            delta = choice.get("delta") or choice.get("message") or {}
            if not isinstance(delta, dict):
                continue

            if delta.get("content"):
                content_parts.append(str(delta["content"]))
            if delta.get("reasoning_content"):
                reasoning_parts.append(str(delta["reasoning_content"]))
            elif delta.get("reasoning"):
                reasoning_parts.append(str(delta["reasoning"]))

            tool_calls = delta.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    idx = int(tc.get("index", len(tool_calls_map)))
                    if idx not in tool_calls_map:
                        fn = tc.get("function") or {}
                        tool_calls_map[idx] = {
                            "id": str(tc.get("id") or ""),
                            "type": str(tc.get("type") or "function"),
                            "name": str(fn.get("name") or "") if isinstance(fn, dict) else "",
                            "args_parts": [],
                        }
                    else:
                        if tc.get("id"):
                            tool_calls_map[idx]["id"] = str(tc["id"])
                        fn = tc.get("function")
                        if isinstance(fn, dict) and fn.get("name"):
                            tool_calls_map[idx]["name"] = str(fn["name"])

                    fn = tc.get("function")
                    if isinstance(fn, dict):
                        args_chunk = fn.get("arguments")
                        if args_chunk:
                            tool_calls_map[idx]["args_parts"].append(str(args_chunk))

        final_tool_calls: list[dict[str, Any]] = []
        for idx in sorted(tool_calls_map.keys()):
            item = tool_calls_map[idx]
            final_tool_calls.append({
                "id": item["id"] or f"call_{idx}",
                "type": item["type"],
                "function": {
                    "name": item["name"],
                    "arguments": "".join(item["args_parts"]),
                },
            })

        return {
            "model": model or default_model,
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "".join(content_parts),
                    "tool_calls": final_tool_calls if final_tool_calls else None,
                    "reasoning_content": "".join(reasoning_parts) or None,
                },
                "finish_reason": finish_reason,
            }],
            "usage": usage,
        }

    async def _parse_response(
        self,
        response: httpx.Response,
        options: GenerateOptions,
        latency_ms: int,
        current_key: str | None = None,
    ) -> GenerationResult:
        if response.status_code == 401 or response.status_code == 403:
            body = response.text[:300]
            lowered = body.lower()
            if (
                any(marker in lowered for marker in _MODEL_ERROR_MARKERS)
                or "model_not_allowed" in lowered
                or "not allowed for this key" in lowered
                or "model" in lowered and "not allowed" in lowered
            ):
                raise ModelUnavailableError(f"model '{options.model}' not allowed: {body}")
            if current_key:
                await self._key_pool.mark_invalid(current_key)
            raise ProviderError(f"authentication failed ({response.status_code})")
        if response.status_code == 404:
            raise ModelUnavailableError(f"model '{options.model}' not found (404)")
        if response.status_code == 429:
            retry_after_sec = None
            retry_header = response.headers.get("Retry-After")
            if retry_header:
                try:
                    retry_after_sec = float(retry_header)
                except (ValueError, TypeError):
                    pass
            if current_key:
                await self._key_pool.mark_rate_limited(current_key, retry_after=retry_after_sec)
            raise ProviderError("upstream rate limited (429)")
        if response.status_code >= 400:
            body = response.text[:300]
            lowered = body.lower()
            if any(marker in lowered for marker in _MODEL_ERROR_MARKERS):
                raise ModelUnavailableError(f"model '{options.model}' rejected: {body}")
            raise ProviderError(f"HTTP {response.status_code}: {body}")

        is_sse = (
            "text/event-stream" in response.headers.get("content-type", "").lower()
            or response.text.lstrip().startswith("data:")
        )
        if is_sse:
            data = self._parse_sse_text(response.text, default_model=options.model)
        else:
            try:
                data = response.json()
            except ValueError as exc:
                raise InvalidProviderResponseError(
                    f"non-JSON response: {response.text[:300]}"
                ) from exc

        # Handle 9Router/OpenAI-compatible error objects returned with HTTP 200
        err_obj = data.get("error")
        if err_obj:
            if isinstance(err_obj, dict):
                err_msg = err_obj.get("message") or str(err_obj)
            else:
                err_msg = str(err_obj)
            raise ProviderError(f"upstream error: {err_msg}")

        # Handle Gemini / 9Router promptFeedback (safety block)
        prompt_feedback = data.get("promptFeedback") or (data.get("response") or {}).get("promptFeedback")
        if isinstance(prompt_feedback, dict) and prompt_feedback.get("blockReason"):
            block_reason = prompt_feedback.get("blockReason")
            logger.warning(
                "model blocked prompt for safety/policy",
                extra={"block_reason": block_reason, "model": options.model},
            )
            refusal_content = "متأسفانه نمی‌توانم به این درخواست پاسخ دهم؛ این پیام با قوانین محتوایی و فیلترهای ایمنی مدل هوش مصنوعی مغایرت دارد."
            return GenerationResult(
                content=refusal_content,
                provider=self.name,
                model=str(data.get("model") or options.model),
                tokens_in=int((data.get("usageMetadata") or {}).get("promptTokenCount") or 1),
                tokens_out=estimate_tokens(refusal_content),
                latency_ms=latency_ms,
                tool_calls=None,
            )

        # Handle Gemini candidates safety finishReason
        candidates = data.get("candidates") or (data.get("response") or {}).get("candidates")
        if isinstance(candidates, list) and candidates:
            first_c = candidates[0]
            finish_reason = first_c.get("finishReason")
            if finish_reason in ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT"):
                refusal_content = "متأسفانه نمی‌توانم به این درخواست پاسخ دهم؛ محتوای تولیدشده توسط فیلترهای ایمنی مدل مسدود شد."
                return GenerationResult(
                    content=refusal_content,
                    provider=self.name,
                    model=str(data.get("model") or options.model),
                    tokens_in=1,
                    tokens_out=estimate_tokens(refusal_content),
                    latency_ms=latency_ms,
                    tool_calls=None,
                )

        # Handle Azure / OpenAI content moderation filter results
        prompt_filters = data.get("prompt_filter_results")
        if isinstance(prompt_filters, list) and prompt_filters:
            refusal_content = "متأسفانه این درخواست با خط‌مشی محتوایی سیستم مغایرت دارد و مسدود شد."
            return GenerationResult(
                content=refusal_content,
                provider=self.name,
                model=str(data.get("model") or options.model),
                tokens_in=1,
                tokens_out=estimate_tokens(refusal_content),
                latency_ms=latency_ms,
                tool_calls=None,
            )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise InvalidProviderResponseError(
                f"missing 'choices' in response: {json.dumps(data, ensure_ascii=False)[:300]}"
            )
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = (message or {}).get("content") or ""
        reasoning = (message or {}).get("reasoning_content") or (message or {}).get("reasoning") or ""

        # Extract tool calls if returned by model
        raw_tool_calls = (message or {}).get("tool_calls")
        parsed_tool_calls: list[ToolCall] | None = None
        if isinstance(raw_tool_calls, list) and raw_tool_calls:
            parsed_tool_calls = []
            for rtc in raw_tool_calls:
                if not isinstance(rtc, dict):
                    continue
                tc_id = str(rtc.get("id") or "")
                fn = rtc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                fn_args = fn.get("arguments") or {}
                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except Exception:
                        fn_args = {"raw": fn_args}
                parsed_tool_calls.append(
                    ToolCall(id=tc_id, name=fn_name, arguments=fn_args if isinstance(fn_args, dict) else {})
                )

        thinking_out: str | None = str(reasoning).strip() if reasoning and str(reasoning).strip() else None

        if not parsed_tool_calls:
            if not isinstance(content, str) or not content.strip():
                raise EmptyResponseError("empty completion content")

            content, extracted_details = extract_details_and_thinking(content)
            if not content and extracted_details:
                import re
                inner_text = re.sub(r"</?[a-zA-Z_]+[^>]*>", "", extracted_details).strip()
                if inner_text:
                    content = inner_text
                    logger.info("rescued response from inside thinking tags", extra={"model": options.model})
            if not content:
                raise EmptyResponseError("empty completion content after removing thinking blocks")
        else:
            if isinstance(content, str):
                content, extracted_details = extract_details_and_thinking(content)
            else:
                content, extracted_details = "", None

        usage = data.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens") or 0) or 1
        tokens_out = int(usage.get("completion_tokens") or 0) or estimate_tokens(content)
        prompt_details = usage.get("prompt_tokens_details") or {}
        cached_tokens = int(prompt_details.get("cached_tokens") or usage.get("cached_tokens") or 0)
        return GenerationResult(
            content=content,
            provider=self.name,
            model=str(data.get("model") or options.model),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
            cached_tokens=cached_tokens,
            tool_calls=parsed_tool_calls,
            thinking=thinking_out,
            raw_details=extracted_details,
        )

    async def __aenter__(self) -> OpenAICompatibleProvider:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if hasattr(self, "_client") and not self._client.is_closed:
            await self._client.aclose()