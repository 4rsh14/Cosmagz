"""Safe web fetching tool with SSRF protection, content extraction, and Lightpanda browser support.

Fetches web content for the AI while blocking access to private/internal networks,
loopback, link-local, and cloud metadata services.
Supports automatic Lightpanda headless browser execution for dynamic/SPA pages with
graceful fallback to direct HTTP fetching.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.tools.base import DEFAULT_TOOL_HEADERS, DEFAULT_TOOL_TIMEOUT, Tool, ToolResult, ToolSchema
from app.tools.content_extractor import ContentExtractor
from app.tools.lightpanda_browser import BrowserFetchError, LightpandaBrowser
from app.tools.network_security import SSRFSecurityError, is_safe_url, safe_http_fetch
from app.tools.sanitization import sanitize_and_encapsulate_external_content
from app.utils.cache import TTLCache
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

_MAX_RESPONSE_BYTES = 1_000_000
_MAX_EXTRACTED_CHARS = 8000
_SPA_INDICATORS = [
    re.compile(r'<div[^>]+id=["\'](?:root|app|__next)["\'][^>]*>\s*</div>', re.IGNORECASE),
    re.compile(r"you need to enable javascript", re.IGNORECASE),
    re.compile(r"javascript is required", re.IGNORECASE),
]


class WebFetchTool(Tool):
    """Fetches and extracts clean readable content from public web pages."""

    execution_timeout: float = 20.0

    def __init__(
        self,
        *,
        timeout_seconds: float = 6.0,
        max_bytes: int = _MAX_RESPONSE_BYTES,
        max_chars: int = _MAX_EXTRACTED_CHARS,
        user_agent: str | None = None,
        proxy_url: str | None = None,
        cache: TTLCache | None = None,
        extractor: ContentExtractor | None = None,
        browser: LightpandaBrowser | None = None,
        tinyfish_api_key: str | None = None,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes
        self._user_agent = user_agent or DEFAULT_TOOL_HEADERS["User-Agent"]
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        self._cache = cache or TTLCache(ttl_seconds=3600.0, max_size=512)
        self._extractor = extractor or ContentExtractor(max_chars=max_chars)
        self._browser = browser
        self._tinyfish_api_key = tinyfish_api_key.strip() if tinyfish_api_key and tinyfish_api_key.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="web_fetch",
            description=(
                "Fetch, render, and read the readable content of a public web page URL. "
                "You MUST use this tool whenever a user provides a web link (URL) to read, inspect, analyze, or summarize, "
                "or when web search snippets lack sufficient detail to answer fully."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The HTTP(S) URL of the webpage to fetch and read",
                    },
                    "force_browser": {
                        "type": "boolean",
                        "description": "Force headless browser rendering for dynamic or SPA websites (default false)",
                    },
                },
                "required": ["url"],
            },
            requires_approval=False,
        )

    async def _fetch_via_tinyfish(self, url: str) -> str | None:
        """Fetch URL using TinyFish Fetch API (free 1000 requests/day, auto JS-rendering)."""
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                proxy=self._proxy,
                limits=limits,
                headers={
                    "X-API-Key": self._tinyfish_api_key or "",
                    "Content-Type": "application/json",
                },
            ) as client:
                resp = await client.post("https://api.fetch.tinyfish.ai", json={"urls": [url]})
                if resp.status_code == 200:
                    data = resp.json()
                    results = data.get("results", [])
                    if results and "text" in results[0]:
                        text = results[0]["text"]
                        max_c = getattr(self._extractor, "_max_chars", 8000)
                        if len(text) > max_c:
                            text = text[:max_c]
                        return text
        except httpx.TimeoutException as exc:
            logger.warning("tinyfish fetch timed out: %s", exc)
        except httpx.HTTPStatusError as exc:
            logger.warning("tinyfish fetch HTTP %s: %s", exc.response.status_code, exc)
        except httpx.RequestError as exc:
            logger.warning("tinyfish fetch network error: %s", exc)
        except Exception as exc:
            logger.warning("tinyfish fetch failed: %s", exc)
        return None

    def _is_spa_shell(self, html_text: str) -> bool:
        """Heuristic to detect if a page is an empty client-rendered JS shell."""
        if len(html_text) < 3000:
            for pattern in _SPA_INDICATORS:
                if pattern.search(html_text):
                    return True
        return False

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
    ) -> ToolResult:
        url = arguments.get("url", "").strip()
        force_browser = bool(arguments.get("force_browser", False))

        if not url:
            return ToolResult(success=False, content="URL parameter is required.")

        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return ToolResult(
                success=False,
                content=f"Only HTTP/HTTPS URLs are allowed (got: {parsed.scheme or 'none'}).",
            )

        if not is_safe_url(url):
            logger.warning(
                "SSRF blocked",
                extra={"url": url[:200], "user_telegram_id": user_telegram_id},
            )
            return ToolResult(
                success=False,
                content="Access to private, local, or restricted internal network addresses is forbidden.",
            )

        # Check Cache
        cache_key = f"{url}:{force_browser}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return ToolResult(
                success=True,
                content=cached,
                metadata={"url": url, "cached": True},
            )

        # 1. Try TinyFish Fetch if API key is provided and browser not forced
        if self._tinyfish_api_key and not force_browser:
            try:
                tf_text = await self._fetch_via_tinyfish(url)
                if tf_text:
                    wrapped = sanitize_and_encapsulate_external_content(
                        tf_text,
                        source_name="tinyfish_fetch",
                        origin_url=url,
                    )
                    self._cache.set(cache_key, wrapped)
                    return ToolResult(
                        success=True,
                        content=wrapped,
                        metadata={"url": url, "engine": "tinyfish", "cached": False},
                    )
            except Exception as exc:
                logger.warning("tinyfish fetch failed, falling back to HTTP: %s", exc)

        # 2. Try Lightpanda if forced or if available for browser execution
        if force_browser and self._browser is not None:
            try:
                available = await self._browser.is_available()
                if available:
                    logger.info("fetching via Lightpanda browser", extra={"url": url[:200]})
                    rendered_markdown = await self._browser.fetch(url, dump_format="markdown")
                    if rendered_markdown:
                        wrapped = sanitize_and_encapsulate_external_content(
                            rendered_markdown,
                            source_name="lightpanda_browser",
                            origin_url=url,
                        )
                        self._cache.set(cache_key, wrapped)
                        return ToolResult(
                            success=True,
                            content=wrapped,
                            metadata={"url": url, "engine": "lightpanda", "cached": False},
                        )
            except (BrowserFetchError, SSRFSecurityError, Exception) as exc:
                logger.warning("lightpanda browser fetch failed, falling back to HTTP: %s", exc)

        # 2. Lightweight HTTP Fetch
        headers = dict(DEFAULT_TOOL_HEADERS)
        headers["User-Agent"] = self._user_agent
        headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

        try:
            response = await safe_http_fetch(
                url,
                timeout_seconds=self._timeout,
                max_bytes=self._max_bytes,
                headers=headers,
                proxy_url=self._proxy,
            )
        except SSRFSecurityError as exc:
            logger.warning("SSRF blocked during fetch: %s", exc, extra={"url": url[:200]})
            return ToolResult(
                success=False,
                content="Access to private, local, or restricted addresses is blocked.",
            )
        except httpx.TimeoutException:
            return ToolResult(success=False, content=f"Request timed out after {self._timeout}s.")
        except httpx.HTTPStatusError as exc:
            return ToolResult(
                success=False,
                content=f"HTTP {exc.response.status_code}: {exc.response.reason_phrase or 'error'}",
            )
        except httpx.RequestError as exc:
            logger.warning("web_fetch HTTP request error", extra={"url": url[:200], "error": str(exc)[:200]})
            return ToolResult(success=False, content=f"Fetch network error: {type(exc).__name__}")
        except Exception as exc:
            logger.warning("web_fetch HTTP failed", extra={"url": url[:200], "error": str(exc)[:200]})
            return ToolResult(success=False, content=f"Fetch failed: {type(exc).__name__}")

        if response.status_code >= 400:
            return ToolResult(
                success=False,
                content=f"HTTP {response.status_code}: {response.reason_phrase or 'error'}",
            )

        content_type = (response.headers.get("content-type") or "").lower()
        if "text" not in content_type and "json" not in content_type and "xml" not in content_type and "html" not in content_type:
            return ToolResult(
                success=False,
                content=f"Non-text content type: {content_type or 'unknown'}. Only text pages are supported.",
            )

        raw_body = response.text

        # 3. If response looks like an empty SPA shell and Lightpanda is available, try Lightpanda
        if not force_browser and self._browser is not None and self._is_spa_shell(raw_body):
            try:
                available = await self._browser.is_available()
                if available:
                    logger.info("detected SPA shell, invoking Lightpanda", extra={"url": url[:200]})
                    rendered = await self._browser.fetch(url, dump_format="markdown")
                    if rendered and len(rendered) > len(raw_body):
                        wrapped = sanitize_and_encapsulate_external_content(
                            rendered,
                            source_name="lightpanda_browser_spa",
                            origin_url=url,
                        )
                        self._cache.set(cache_key, wrapped)
                        return ToolResult(
                            success=True,
                            content=wrapped,
                            metadata={"url": url, "engine": "lightpanda_spa", "cached": False},
                        )
            except Exception as exc:
                logger.debug("SPA Lightpanda fallback failed: %s", exc)

        # 4. Extract semantic text
        extracted = self._extractor.extract(raw_body, base_url=url)
        content_to_return = extracted.markdown if extracted.markdown else extracted.text
        if not content_to_return:
            content_to_return = "محتوای متنی قابل استخراجی در این صفحه یافت نشد."

        title_header = f"# {extracted.title}\n\n" if extracted.title else ""
        full_text = f"{title_header}{content_to_return}"

        wrapped = sanitize_and_encapsulate_external_content(
            full_text,
            source_name="web_fetch:http",
            origin_url=url,
        )

        self._cache.set(cache_key, wrapped)
        return ToolResult(
            success=True,
            content=wrapped,
            metadata={
                "url": url,
                "title": extracted.title,
                "status_code": response.status_code,
                "char_count": extracted.char_count,
                "truncated": extracted.truncated,
                "engine": "http",
                "cached": False,
            },
        )

    async def close(self) -> None:
        pass
