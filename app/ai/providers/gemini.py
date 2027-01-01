"""Google Gemini provider (native v1beta generateContent REST API)."""

from __future__ import annotations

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
from app.utils.text import estimate_tokens, extract_details_and_thinking


class GeminiProvider(LLMProvider):
    def __init__(
        self,
        name: str,
        api_keys: list[str] | str | None = None,
        *,
        cooldown_seconds: float = 60.0,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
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
            headers=headers,
            timeout=timeout,
            proxy=proxy,
            limits=limits,
        )

    async def generate(
        self, messages: list[ChatMessage], options: GenerateOptions
    ) -> GenerationResult:
        system_parts = [m.content for m in messages if m.role == "system"]
        contents: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "system":
                continue
            if message.role == "tool":
                contents.append({
                    "role": "function",
                    "parts": [{
                        "functionResponse": {
                            "name": message.name or "",
                            "response": {"output": message.content},
                        }
                    }],
                })
            elif message.role == "assistant":
                parts: list[dict[str, Any]] = []
                if message.content:
                    parts.append({"text": message.content})
                if message.tool_calls:
                    for tc in message.tool_calls:
                        parts.append({
                            "functionCall": {
                                "name": tc.name,
                                "args": tc.arguments if isinstance(tc.arguments, dict) else {},
                            }
                        })
                if parts:
                    contents.append({"role": "model", "parts": parts})
            else:
                user_parts: list[dict[str, Any]] = []
                if message.image_base64:
                    mime = message.image_mime_type or "image/jpeg"
                    user_parts.append({
                        "inlineData": {
                            "mimeType": mime,
                            "data": message.image_base64,
                        }
                    })
                if message.content:
                    user_parts.append({"text": message.content})
                elif not user_parts:
                    user_parts.append({"text": "Please analyze this image."})
                contents.append({"role": "user", "parts": user_parts})

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": options.max_output_tokens,
                "temperature": options.temperature,
            },
        }
        if system_parts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n\n".join(system_parts)}]
            }

        if options.tools:
            function_declarations: list[dict[str, Any]] = []
            for t in options.tools:
                fn = t.get("function", {}) if isinstance(t, dict) else {}
                if fn.get("name"):
                    decl: dict[str, Any] = {
                        "name": fn["name"],
                        "description": fn.get("description", ""),
                    }
                    if "parameters" in fn and isinstance(fn["parameters"], dict):
                        decl["parameters"] = fn["parameters"]
                    function_declarations.append(decl)
            if function_declarations:
                payload["tools"] = [{"functionDeclarations": function_declarations}]

        current_key = await self._key_pool.get_next_key()
        req_headers: dict[str, str] = {}
        if current_key:
            req_headers["x-goog-api-key"] = current_key

        url = f"{self._base_url}/models/{options.model}:generateContent"
        started = time.monotonic()
        t_sec = options.timeout_seconds if options.timeout_seconds is not None else self._default_timeout
        req_timeout = httpx.Timeout(t_sec, connect=min(15.0, t_sec))
        try:
            response = await self._client.post(
                url, json=payload, headers=req_headers, timeout=req_timeout
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("gemini request timed out") from exc
        except httpx.HTTPStatusError as exc:
            raise ProviderError(f"gemini HTTP error ({exc.response.status_code}): {exc}") from exc
        except httpx.RequestError as exc:
            raise ProviderError(f"gemini network error: {exc}") from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        return await self._parse_response(
            response, options, messages, latency_ms, current_key=current_key
        )

    async def _parse_response(
        self,
        response: httpx.Response,
        options: GenerateOptions,
        messages: list[ChatMessage],
        latency_ms: int,
        current_key: str | None = None,
    ) -> GenerationResult:
        if response.status_code in (401, 403):
            if current_key:
                await self._key_pool.mark_invalid(current_key)
            raise ProviderError(f"gemini authentication failed ({response.status_code})")
        if response.status_code == 404:
            raise ModelUnavailableError(f"gemini model '{options.model}' not found (404)")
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
            raise ProviderError("gemini rate limited upstream (429)")
        if response.status_code >= 400:
            body = response.text[:300]
            if "model not found" in body.lower() or ("models/" in body.lower() and "not found" in body.lower()):
                raise ModelUnavailableError(f"gemini model rejected: {body}")
            raise ProviderError(f"gemini HTTP {response.status_code}: {body}")

        try:
            data = response.json()
        except ValueError as exc:
            raise InvalidProviderResponseError(f"non-JSON gemini response") from exc

        feedback = data.get("promptFeedback") or {}
        block_reason = feedback.get("blockReason")
        if block_reason:
            raise ProviderError(f"prompt blocked by safety filter: {block_reason}")

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise InvalidProviderResponseError("missing 'candidates' in gemini response")
        parts = ((candidates[0] or {}).get("content") or {}).get("parts")
        if not isinstance(parts, list):
            raise InvalidProviderResponseError("missing content parts in gemini candidate")
        text_chunks: list[str] = []
        parsed_tool_calls: list[ToolCall] | None = None
        for p in parts:
            if not isinstance(p, dict):
                continue
            if "functionCall" in p:
                fc = p["functionCall"]
                if not isinstance(fc, dict):
                    continue
                if parsed_tool_calls is None:
                    parsed_tool_calls = []
                parsed_tool_calls.append(
                    ToolCall(
                        id=f"call_{len(parsed_tool_calls)}",
                        name=str(fc.get("name") or ""),
                        arguments=fc.get("args") or {},
                    )
                )
            elif p.get("text"):
                if not p.get("thought"):
                    text_chunks.append(p.get("text", ""))

        content = "".join(text_chunks).strip()
        extracted_details: str | None = None
        if not parsed_tool_calls:
            content, extracted_details = extract_details_and_thinking(content)
            if not content:
                finish = candidates[0].get("finishReason")
                if finish and finish not in ("STOP", "MAX_TOKENS"):
                    raise ProviderError(f"gemini finished with reason {finish}")
                raise EmptyResponseError("empty gemini completion")
        else:
            if content:
                content, extracted_details = extract_details_and_thinking(content)
            else:
                content, extracted_details = "", None

        usage = data.get("usageMetadata") or {}
        tokens_in = int(usage.get("promptTokenCount") or 0) or sum(
            estimate_tokens(m.content) for m in messages
        )
        tokens_out = (
            int(usage.get("candidatesTokenCount") or 0) or estimate_tokens(content)
        )
        cached_tokens = int(usage.get("cachedContentTokenCount") or 0)
        return GenerationResult(
            content=content,
            provider=self.name,
            model=options.model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
            cached_tokens=cached_tokens,
            tool_calls=parsed_tool_calls,
            raw_details=extracted_details,
        )

    async def __aenter__(self) -> GeminiProvider:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def close(self) -> None:
        if hasattr(self, "_client") and not self._client.is_closed:
            await self._client.aclose()