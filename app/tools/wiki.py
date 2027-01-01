"""Persian Wikipedia search tool with disambiguation handling, fallback, and clean truncation."""

from __future__ import annotations

import asyncio
import urllib.parse
from typing import Any

import httpx

from app.tools.base import DEFAULT_TOOL_HEADERS, DEFAULT_TOOL_LIMITS, Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

# Strict timeout for Wikipedia lookups
WIKI_TIMEOUT = httpx.Timeout(6.0, connect=3.0)

try:
    import wikipedia  # type: ignore[import-untyped]
except ImportError:
    wikipedia = None


class WikiTool(Tool):
    def __init__(self, *, proxy_url: str | None = None) -> None:
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="wikipedia",
            description=(
                "Search Persian Wikipedia (fa.wikipedia.org). Returns article title, summary, "
                "and canonical link. Handles disambiguation pages and redirects cleanly. "
                "Use when user asks for definitions, historical facts, or encyclopedic information."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The topic or subject to search on Wikipedia",
                    },
                },
                "required": ["query"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        query = arguments.get("query", "").strip()
        if not query:
            return ToolResult(success=False, content="Query parameter is required.")

        # 1. Try python library if available
        if wikipedia is not None:
            try:
                res = await asyncio.to_thread(self._lookup_via_library, query)
                if res is not None:
                    return res
            except Exception as lib_exc:
                logger.debug("Wikipedia library lookup failed, falling back to REST API: %s", lib_exc)

        # 2. Fallback to Persian Wikipedia API
        return await self._lookup_via_api(query)

    def _lookup_via_library(self, query: str) -> ToolResult | None:
        """Query via wikipedia python package with DisambiguationError handling."""
        if wikipedia is None:
            return None
        wikipedia.set_lang("fa")
        try:
            results = wikipedia.search(query)
            target = results[0] if results else query
            try:
                page = wikipedia.page(target, auto_suggest=False)
                summary = wikipedia.summary(target, auto_suggest=False)
            except getattr(wikipedia.exceptions, "DisambiguationError", Exception) as d_err:
                options = getattr(d_err, "options", [])
                if options:
                    target = options[0]
                    page = wikipedia.page(target, auto_suggest=False)
                    summary = wikipedia.summary(target, auto_suggest=False)
                else:
                    return None

            title = getattr(page, "title", target)
            url = getattr(page, "url", f"https://fa.wikipedia.org/wiki/{urllib.parse.quote(title)}")
            extract = (summary or "").strip()
            if len(extract) > 950:
                extract = extract[:950].rsplit(" ", 1)[0] + "..."

            parts: list[str] = [f"📚 *{title}*"]
            if extract:
                parts.append(extract)
            if url:
                parts.append(f"🔗 پیوند مقاله: {url}")
            return ToolResult(
                success=True,
                content="\n\n".join(parts),
                metadata={"title": title, "url": url},
            )
        except Exception as exc:
            logger.debug("Wikipedia python library error: %s", exc)
            return None

    async def _lookup_via_api(self, query: str) -> ToolResult:
        """Direct query to Persian Wikipedia API with disambiguation fallback."""
        try:
            async with httpx.AsyncClient(
                timeout=WIKI_TIMEOUT,
                headers=DEFAULT_TOOL_HEADERS,
                proxy=self._proxy,
                limits=DEFAULT_TOOL_LIMITS,
            ) as client:
                search_r = await client.get(
                    "https://fa.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": query,
                        "format": "json",
                        "srlimit": 5,
                    },
                )
                search_r.raise_for_status()
                search_data = search_r.json()

                hits = search_data.get("query", {}).get("search", [])
                if not hits:
                    return ToolResult(
                        success=False,
                        content=f"مقاله‌ای برای '{query}' در ویکی‌پدیا یافت نشد.",
                        metadata={"error": "Not found"},
                    )

                title = None
                summary_data = None

                # Find first non-disambiguation hit
                for hit in hits:
                    cand_title = hit["title"]
                    encoded_cand = urllib.parse.quote(cand_title.replace(" ", "_"))
                    try:
                        sum_r = await client.get(
                            f"https://fa.wikipedia.org/api/rest_v1/page/summary/{encoded_cand}"
                        )
                        if sum_r.status_code == 200:
                            data = sum_r.json()
                            desc = (data.get("description") or "").lower()
                            page_type = data.get("type", "")
                            # If disambiguation, try next hit unless it's the only one
                            if page_type == "disambiguation" or "صفحهٔ ابهام‌زدایی" in desc or "ابهام‌زدایی" in desc:
                                if len(hits) > 1 and cand_title != hits[-1]["title"]:
                                    continue
                            title = cand_title
                            summary_data = data
                            break
                    except Exception:
                        continue

                # If no hit resolved summary, use first hit
                if not title or not summary_data:
                    title = hits[0]["title"]
                    encoded_title = urllib.parse.quote(title.replace(" ", "_"))
                    sum_r = await client.get(
                        f"https://fa.wikipedia.org/api/rest_v1/page/summary/{encoded_title}"
                    )
                    sum_r.raise_for_status()
                    summary_data = sum_r.json()

        except httpx.TimeoutException:
            logger.warning("Wikipedia API lookup timed out", extra={"query": query})
            return ToolResult(
                success=False,
                content="خطا: پاسخ از دانشنامه ویکی‌پدیا در زمان مجاز دریافت نشد (Timeout).",
                metadata={"error": "Timeout"},
            )
        except Exception as exc:
            logger.warning("Wikipedia search failed: %s", exc)
            return ToolResult(
                success=False,
                content=f"خطا در جستجوی ویکی‌پدیا: {type(exc).__name__}",
                metadata={"error": str(exc)},
            )

        extract = (summary_data.get("extract") or "").strip()
        # Truncate cleanly to 800-1000 characters
        if len(extract) > 950:
            extract = extract[:950].rsplit(" ", 1)[0] + "..."

        encoded_title = urllib.parse.quote(title.replace(" ", "_"))
        link = (
            summary_data.get("content_urls", {})
            .get("desktop", {})
            .get("page", f"https://fa.wikipedia.org/wiki/{encoded_title}")
        )

        parts: list[str] = [f"📚 *{title}*"]
        if extract:
            parts.append(extract)
        if link:
            parts.append(f"🔗 پیوند مقاله: {link}")

        return ToolResult(
            success=True,
            content="\n\n".join(parts),
            metadata={"title": title, "url": link},
        )
