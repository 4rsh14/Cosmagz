"""Web search tool with pluggable backends, caching, and source attribution.

Supported backends:
1. DuckDuckGo (zero-config default, privacy-friendly scraping of Lite/HTML)
2. SearXNG (JSON API for self-hosted or public instances)
3. Tavily (API-key based research search)
"""

from __future__ import annotations

import abc
import html
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.tools.base import DEFAULT_TOOL_HEADERS, DEFAULT_TOOL_TIMEOUT, Tool, ToolResult, ToolSchema
from app.tools.sanitization import sanitize_and_encapsulate_external_content
from app.utils.cache import TTLCache
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class SearchResult:
    """Normalized search result returned by any backend."""

    title: str
    url: str
    snippet: str
    source: str
    score: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class SearchBackend(abc.ABC):
    """Abstract contract for search providers."""

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Identifier for the backend."""
        raise NotImplementedError

    @abc.abstractmethod
    async def search(self, query: str, *, max_results: int = 7) -> list[SearchResult]:
        """Perform query discovery and return normalized items."""
        raise NotImplementedError

    async def aclose(self) -> None:
        """Close any open client sessions."""
        return None


def _clean_ddg_url(raw_url: str) -> str:
    """Extract destination URL from DuckDuckGo redirect link."""
    if "uddg=" in raw_url:
        match = re.search(r"uddg=([^&]+)", raw_url)
        if match:
            return urllib.parse.unquote(match.group(1))
    return raw_url


class DuckDuckGoBackend(SearchBackend):
    """Zero-config DuckDuckGo Lite & HTML backend."""

    def __init__(
        self,
        *,
        proxy_url: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        self._timeout = timeout_seconds
        self._client: httpx.AsyncClient | None = None

    @property
    def name(self) -> str:
        return "duckduckgo"

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            headers = dict(DEFAULT_TOOL_HEADERS)
            headers.update({
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": "https://lite.duckduckgo.com/",
            })
            limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
            self._client = httpx.AsyncClient(
                headers=headers,
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                proxy=self._proxy,
                follow_redirects=True,
                limits=limits,
            )
        return self._client

    async def search(self, query: str, *, max_results: int = 7) -> list[SearchResult]:
        client = await self._get_client()
        html_text = ""

        try:
            r = await client.get("https://lite.duckduckgo.com/lite/", params={"q": query})
            if r.status_code == 200:
                html_text = r.text
        except httpx.TimeoutException as exc:
            logger.debug("ddg lite request timed out: %s", exc)
        except httpx.HTTPStatusError as exc:
            logger.debug("ddg lite HTTP %s: %s", exc.response.status_code, exc)
        except httpx.RequestError as exc:
            logger.debug("ddg lite request error: %s", exc)
        except Exception as exc:
            logger.debug("ddg lite request failed: %s", exc)

        if not html_text:
            try:
                r = await client.get("https://html.duckduckgo.com/html/", params={"q": query})
                if r.status_code == 200:
                    html_text = r.text
            except httpx.TimeoutException as exc:
                logger.warning("ddg html request timed out: %s", exc)
            except httpx.HTTPStatusError as exc:
                logger.warning("ddg html HTTP %s: %s", exc.response.status_code, exc)
            except httpx.RequestError as exc:
                logger.warning("ddg html request error: %s", exc)
            except Exception as exc:
                logger.warning("ddg html request failed: %s", exc)

        if not html_text:
            return []

        results: list[SearchResult] = []

        # Parse DuckDuckGo results
        # Match result tables in lite version or divs in html version
        matches = re.findall(
            r'<a[^>]+href=[\x27"]([^\x27"]+)[\x27"][^>]+class=[\x27"]result-link[\x27"][^>]*>(.*?)</a>',
            html_text,
            re.IGNORECASE | re.DOTALL,
        ) or re.findall(
            r'<a[^>]+class=[\x27"]result-link[\x27"][^>]+href=[\x27"]([^\x27"]+)[\x27"][^>]*>(.*?)</a>',
            html_text,
            re.IGNORECASE | re.DOTALL,
        )

        # Snippet matches
        snippets = re.findall(
            r'<td[^>]+class=[\x27"]result-snippet[\x27"][^>]*>(.*?)</td>',
            html_text,
            re.IGNORECASE | re.DOTALL,
        )

        for idx, (raw_url, raw_title) in enumerate(matches):
            if len(results) >= max_results:
                break
            clean_title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
            clean_url = _clean_ddg_url(html.unescape(raw_url).strip())
            if not clean_title or not clean_url.startswith("http"):
                continue

            snippet = ""
            if idx < len(snippets):
                snippet = html.unescape(re.sub(r"<[^>]+>", "", snippets[idx])).strip()

            results.append(
                SearchResult(
                    title=clean_title,
                    url=clean_url,
                    snippet=snippet,
                    source=self.name,
                )
            )

        if not results:
            # Fallback regex for generic links
            generic_matches = re.findall(
                r'href="(https?://(?!lite\.duckduckgo|html\.duckduckgo)[^"]+)"[^>]*>(?:<[^>]+>)*([^<]{4,120})',
                html_text,
            )
            for raw_url, raw_title in generic_matches:
                if len(results) >= max_results:
                    break
                clean_title = html.unescape(raw_title).strip()
                if clean_title:
                    results.append(
                        SearchResult(
                            title=clean_title,
                            url=raw_url,
                            snippet="",
                            source=self.name,
                        )
                    )

        return results

    async def __aenter__(self) -> DuckDuckGoBackend:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None


class SearXNGBackend(SearchBackend):
    """SearXNG JSON API backend."""

    def __init__(
        self,
        *,
        base_url: str,
        categories: str = "general",
        language: str = "auto",
        proxy_url: str | None = None,
        timeout_seconds: float = 12.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._categories = categories
        self._language = language
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        self._timeout = timeout_seconds
        self._client: httpx.AsyncClient | None = None

    @property
    def name(self) -> str:
        return "searxng"

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                proxy=self._proxy,
                headers=DEFAULT_TOOL_HEADERS,
                limits=limits,
            )
        return self._client

    async def search(self, query: str, *, max_results: int = 7) -> list[SearchResult]:
        client = await self._get_client()
        params: dict[str, Any] = {
            "q": query,
            "format": "json",
            "categories": self._categories,
        }
        if self._language and self._language != "auto":
            params["language"] = self._language

        endpoint = f"{self._base_url}/search"
        try:
            response = await client.get(endpoint, params=params)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("searxng request timed out: %s", exc)
            return []
        except httpx.HTTPStatusError as exc:
            logger.warning("searxng HTTP %s: %s", exc.response.status_code, exc)
            return []
        except httpx.RequestError as exc:
            logger.warning("searxng request error: %s", exc)
            return []
        except Exception as exc:
            logger.warning("searxng unexpected request error: %s", exc)
            return []

        try:
            data = response.json()
        except Exception as exc:
            logger.warning("searxng JSON decode failed: %s", exc)
            return []

        raw_results = data.get("results", [])

        results: list[SearchResult] = []
        for item in raw_results[:max_results]:
            title = (item.get("title") or "").strip()
            url = (item.get("url") or "").strip()
            snippet = (item.get("content") or "").strip()
            if title and url.startswith("http"):
                results.append(
                    SearchResult(
                        title=title,
                        url=url,
                        snippet=snippet,
                        source=self.name,
                        score=item.get("score"),
                    )
                )
        return results

    async def __aenter__(self) -> SearXNGBackend:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None


class TavilyBackend(SearchBackend):
    """Tavily search API backend."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.tavily.com",
        search_depth: Literal["basic", "advanced"] = "basic",
        proxy_url: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._search_depth = search_depth
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        self._timeout = timeout_seconds
        self._client: httpx.AsyncClient | None = None

    @property
    def name(self) -> str:
        return "tavily"

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                proxy=self._proxy,
                headers={"Content-Type": "application/json"},
                limits=limits,
            )
        return self._client

    async def search(self, query: str, *, max_results: int = 7) -> list[SearchResult]:
        client = await self._get_client()
        payload = {
            "api_key": self._api_key,
            "query": query,
            "max_results": max_results,
            "search_depth": self._search_depth,
            "include_answer": False,
        }
        try:
            response = await client.post(f"{self._base_url}/search", json=payload)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("tavily request timed out: %s", exc)
            return []
        except httpx.HTTPStatusError as exc:
            logger.warning("tavily HTTP %s: %s", exc.response.status_code, exc)
            return []
        except httpx.RequestError as exc:
            logger.warning("tavily request error: %s", exc)
            return []
        except Exception as exc:
            logger.warning("tavily unexpected request error: %s", exc)
            return []

        try:
            data = response.json()
        except Exception as exc:
            logger.warning("tavily JSON decode failed: %s", exc)
            return []

        raw_results = data.get("results", [])

        results: list[SearchResult] = []
        for item in raw_results[:max_results]:
            title = (item.get("title") or "").strip()
            url = (item.get("url") or "").strip()
            snippet = (item.get("content") or "").strip()
            score = item.get("score")
            if title and url.startswith("http"):
                results.append(
                    SearchResult(
                        title=title,
                        url=url,
                        snippet=snippet,
                        source=self.name,
                        score=score,
                    )
                )
        return results

    async def __aenter__(self) -> TavilyBackend:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None


class TinyFishBackend(SearchBackend):
    """TinyFish Search API backend (free, high-speed, zero-wallet-draw web search for agents)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.search.tinyfish.ai",
        proxy_url: str | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
        self._timeout = timeout_seconds
        self._client: httpx.AsyncClient | None = None

    @property
    def name(self) -> str:
        return "tinyfish"

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
                proxy=self._proxy,
                headers={
                    "X-API-Key": self._api_key,
                    "Accept": "application/json",
                },
                limits=limits,
            )
        return self._client

    async def search(self, query: str, *, max_results: int = 7) -> list[SearchResult]:
        client = await self._get_client()
        try:
            response = await client.get(self._base_url, params={"query": query})
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("tinyfish search timed out: %s", exc)
            return []
        except httpx.HTTPStatusError as exc:
            logger.warning("tinyfish search HTTP %s: %s", exc.response.status_code, exc)
            return []
        except httpx.RequestError as exc:
            logger.warning("tinyfish search request error: %s", exc)
            return []
        except Exception as exc:
            logger.warning("tinyfish search unexpected request error: %s", exc)
            return []

        try:
            data = response.json()
        except Exception as exc:
            logger.warning("tinyfish search JSON decode error: %s", exc)
            return []

        raw_results = data.get("results", [])

        results: list[SearchResult] = []
        for item in raw_results[:max_results]:
            title = (item.get("title") or item.get("site_name") or "").strip()
            url = (item.get("url") or "").strip()
            snippet = (item.get("snippet") or "").strip()
            if title and url.startswith("http"):
                results.append(
                    SearchResult(
                        title=title,
                        url=url,
                        snippet=snippet,
                        source=self.name,
                    )
                )
        return results

    async def __aenter__(self) -> TinyFishBackend:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None


class WebSearchTool(Tool):
    """Web search tool orchestrating multiple backends, caching, and source attribution."""

    def __init__(
        self,
        *,
        primary_backend: SearchBackend | None = None,
        fallback_backends: list[SearchBackend] | None = None,
        proxy_url: str | None = None,
        cache: TTLCache | None = None,
        rate_limit_per_minute: int = 30,
        max_results: int = 7,
    ) -> None:
        self._primary = primary_backend or DuckDuckGoBackend(proxy_url=proxy_url)
        self._fallbacks = fallback_backends or []
        self._cache = cache or TTLCache(ttl_seconds=1800.0, max_size=1024)
        self._rate_limit = rate_limit_per_minute
        self._max_results = max_results
        self._call_timestamps: list[float] = []

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="web_search",
            description=(
                "Search the live web for fresh information, news, documentation, or facts. "
                "Returns structured results with clickable titles, URLs, and contextual snippets."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query keywords (in Persian, English, or any language)",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": f"Maximum results to return (1-10, default {self._max_results})",
                        "minimum": 1,
                        "maximum": 10,
                    },
                },
                "required": ["query"],
            },
        )

    def _check_rate_limit(self) -> bool:
        now = time.time()
        self._call_timestamps = [t for t in self._call_timestamps if now - t < 60.0]
        if len(self._call_timestamps) >= self._rate_limit:
            return False
        self._call_timestamps.append(now)
        return True

    def _format_results(self, results: list[SearchResult], source_name: str) -> str:
        lines: list[str] = []
        for r in results:
            item = f"• [{r.title}]({r.url})"
            if r.snippet:
                item += f"\n  {r.snippet}"
            lines.append(item)
        body = "\n".join(lines)
        return sanitize_and_encapsulate_external_content(
            body,
            source_name=f"web_search:{source_name}",
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
    ) -> ToolResult:
        query = (arguments.get("query") or "").strip()
        if not query:
            return ToolResult(success=False, content="Query parameter is required.")

        limit = arguments.get("max_results", self._max_results)
        try:
            limit = max(1, min(10, int(limit)))
        except (ValueError, TypeError):
            limit = self._max_results

        # Check Cache
        cache_key = f"{query.casefold()}:{limit}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return ToolResult(
                success=True,
                content=cached,
                metadata={"query": query, "cached": True},
            )

        # Enforce rate limit
        if not self._check_rate_limit():
            return ToolResult(
                success=False,
                content="Search rate limit exceeded. Please wait a moment before searching again.",
                metadata={"rate_limited": True},
            )

        # Try Primary Backend
        results: list[SearchResult] = []
        source_used = self._primary.name
        try:
            results = await self._primary.search(query, max_results=limit)
        except Exception as exc:
            logger.warning(
                "primary search backend '%s' failed",
                self._primary.name,
                extra={"query": query, "error": str(exc)},
            )

        # If primary failed or empty, try fallbacks in order
        if not results:
            for fallback in self._fallbacks:
                try:
                    logger.info("trying search fallback: %s", fallback.name)
                    results = await fallback.search(query, max_results=limit)
                    if results:
                        source_used = fallback.name
                        break
                except Exception as exc:
                    logger.warning(
                        "fallback search backend '%s' failed",
                        fallback.name,
                        extra={"query": query, "error": str(exc)},
                    )

        if not results:
            return ToolResult(
                success=False,
                content="چیزی پیدا نشد (نتیجه‌ای برای جستجوی شما یافت نشد).",
                metadata={"query": query, "results_count": 0},
            )

        formatted = self._format_results(results, source_used)
        self._cache.set(cache_key, formatted)

        return ToolResult(
            success=True,
            content=formatted,
            metadata={
                "query": query,
                "backend": source_used,
                "results_count": len(results),
                "cached": False,
            },
        )

    async def close(self) -> None:
        await self._primary.aclose()
        for b in self._fallbacks:
            await b.aclose()
