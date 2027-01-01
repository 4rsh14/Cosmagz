"""Base classes for the generic tool architecture.

Tools are pluggable capabilities that can be invoked by the AI or triggered
by user commands. Each tool defines its schema, permissions, and execution
logic independently.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

DEFAULT_TOOL_TIMEOUT = httpx.Timeout(6.0, connect=3.0)
DEFAULT_TOOL_LIMITS = httpx.Limits(max_keepalive_connections=20, max_connections=50)
DEFAULT_TOOL_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "fa,en-US,en;q=0.9",
}


def create_tool_client(
    *,
    timeout: float | httpx.Timeout = DEFAULT_TOOL_TIMEOUT,
    proxy_url: str | None = None,
    limits: httpx.Limits = DEFAULT_TOOL_LIMITS,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = False,
    base_url: str = "",
) -> httpx.AsyncClient:
    """Create a configured httpx.AsyncClient with standard timeout, proxy, and connection limits."""
    clean_proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None
    timeout_obj = (
        timeout if isinstance(timeout, httpx.Timeout)
        else httpx.Timeout(timeout, connect=min(5.0, timeout))
    )
    req_headers = dict(DEFAULT_TOOL_HEADERS)
    if headers:
        req_headers.update(headers)
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout_obj,
        proxy=clean_proxy,
        limits=limits,
        headers=req_headers,
        follow_redirects=follow_redirects,
    )


@dataclass(frozen=True)
class ToolResult:

    """Outcome of a tool invocation."""

    success: bool
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert result to standard JSON-serializable dictionary."""
        if self.success:
            return {
                "success": True,
                "data": self.content,
                "metadata": self.metadata,
            }
        return {
            "success": False,
            "error": self.content,
            "metadata": self.metadata,
        }

    def __getitem__(self, item: str) -> Any:
        return self.to_dict()[item]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


@dataclass(frozen=True)
class ToolSchema:
    """JSON-schema-like description exposed to the LLM or UI."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
    requires_approval: bool = False


class Tool(ABC):
    """Contract every tool must satisfy."""

    execution_timeout: float = 10.0  # default execution timeout in seconds

    @property
    @abstractmethod
    def schema(self) -> ToolSchema:
        raise NotImplementedError

    @abstractmethod
    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        raise NotImplementedError

    async def close(self) -> None:
        return None


class ToolRegistry:
    """Central registry for all available tools."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.schema.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list_schemas(self) -> list[ToolSchema]:
        return [t.schema for t in self._tools.values()]

    async def close_all(self) -> None:
        for tool in self._tools.values():
            await tool.close()
        self._tools.clear()
