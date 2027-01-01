"""Fast network/ping check tool for host reachability and latency.

Performs quick HTTP HEAD/GET checks (timeout=4s) and DNS resolution to verify
if a given domain or URL is reachable and responding.
"""

from __future__ import annotations

import asyncio
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from app.tools.base import DEFAULT_TOOL_HEADERS, DEFAULT_TOOL_LIMITS, Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class CheckHostStatusTool(Tool):
    """Tool to quickly verify if a host, domain, or URL is reachable and responding."""

    def __init__(self, *, proxy_url: str | None = None) -> None:
        self._proxy_url = proxy_url.strip() if proxy_url and proxy_url.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="check_host_status",
            description=(
                "Fast network/ping check to determine whether a host, domain, or website is reachable. "
                "Performs an HTTP request (HEAD/GET with 4s timeout) and measures latency and HTTP status code."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Domain name or URL to check, e.g. 'digiato.com', 'zoomit.ir', or 'https://google.com'.",
                    },
                },
                "required": ["target"],
            },
        )

    @staticmethod
    def _parse_target(raw_target: str) -> tuple[str, str, str]:
        """Normalize user input into (url, hostname, display_target)."""
        target = raw_target.strip().strip("'\"")
        if not target:
            return "", "", ""

        if not target.startswith(("http://", "https://")):
            url = f"https://{target}"
            hostname = target.split("/")[0].split(":")[0]
        else:
            url = target
            parsed = urlparse(target)
            hostname = parsed.hostname or target

        return url, hostname, target

    async def _resolve_ip(self, hostname: str) -> str | None:
        """Resolve hostname to IP address asynchronously."""
        try:
            loop = asyncio.get_running_loop()
            addr_info = await loop.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
            if addr_info and len(addr_info[0]) >= 5 and len(addr_info[0][4]) >= 1:
                return str(addr_info[0][4][0])
        except Exception:
            return None
        return None

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        raw_target = arguments.get("target") or ""
        if isinstance(raw_target, str):
            raw_target = raw_target.strip()
        else:
            raw_target = str(raw_target).strip()

        if not raw_target:
            return ToolResult(success=False, content="Target domain or URL cannot be empty.")

        url, hostname, display_target = self._parse_target(raw_target)
        if not url:
            return ToolResult(success=False, content="Invalid target provided.")

        timeout = httpx.Timeout(4.0, connect=3.0)
        resolved_ip = await self._resolve_ip(hostname)

        # Attempt HTTP HEAD first, falling back to GET if needed
        start_time = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=True,
                headers=DEFAULT_TOOL_HEADERS,
                proxy=self._proxy_url,
                verify=False,
                limits=DEFAULT_TOOL_LIMITS,
            ) as client:
                response = None
                try:
                    response = await client.head(url)
                    # If server rejects HEAD (e.g., 405 Method Not Allowed or 403), fall back to GET
                    if response.status_code in (405, 403, 501):
                        response = await client.get(url)
                except (httpx.RequestError, httpx.HTTPStatusError):
                    # If initial HTTPS failed and scheme wasn't explicitly specified, try HTTP
                    if not raw_target.startswith(("http://", "https://")) and url.startswith("https://"):
                        http_url = f"http://{display_target}"
                        try:
                            response = await client.head(http_url)
                            if response.status_code in (405, 403, 501):
                                response = await client.get(http_url)
                            url = http_url
                        except Exception:
                            raise
                    else:
                        # Try GET if HEAD had protocol issues
                        response = await client.get(url)

                latency_ms = int((time.monotonic() - start_time) * 1000)
                status_code = response.status_code
                reason = response.reason_phrase
                server = response.headers.get("server", "unknown")
                final_url = str(response.url)

                lines = [
                    f"Host Status Check for '{display_target}':",
                    "- Reachable: Yes",
                    f"- HTTP Status: {status_code} {reason}",
                    f"- Latency: {latency_ms} ms",
                    f"- Target URL: {final_url}",
                ]
                if resolved_ip:
                    lines.append(f"- Resolved IP: {resolved_ip}")
                if server and server != "unknown":
                    lines.append(f"- Server: {server}")

                return ToolResult(
                    success=True,
                    content="\n".join(lines),
                    metadata={
                        "target": display_target,
                        "reachable": True,
                        "status_code": status_code,
                        "latency_ms": latency_ms,
                        "final_url": final_url,
                        "resolved_ip": resolved_ip,
                        "server": server,
                    },
                )

        except httpx.TimeoutException:
            latency_ms = int((time.monotonic() - start_time) * 1000)
            lines = [
                f"Host Status Check for '{display_target}':",
                "- Reachable: No",
                "- Error: Request timed out after 4 seconds (Host did not respond)",
                f"- Latency: >{latency_ms} ms",
            ]
            if resolved_ip:
                lines.append(f"- Resolved IP: {resolved_ip}")

            return ToolResult(
                success=False,
                content="\n".join(lines),
                metadata={
                    "target": display_target,
                    "reachable": False,
                    "error": "timeout",
                    "latency_ms": latency_ms,
                    "resolved_ip": resolved_ip,
                },
            )

        except httpx.ConnectError as exc:
            latency_ms = int((time.monotonic() - start_time) * 1000)
            lines = [
                f"Host Status Check for '{display_target}':",
                "- Reachable: No",
                f"- Error: Connection failed ({exc.__class__.__name__})",
                f"- Latency: {latency_ms} ms",
            ]
            if resolved_ip:
                lines.append(f"- Resolved IP: {resolved_ip}")

            return ToolResult(
                success=False,
                content="\n".join(lines),
                metadata={
                    "target": display_target,
                    "reachable": False,
                    "error": "connect_error",
                    "latency_ms": latency_ms,
                    "resolved_ip": resolved_ip,
                },
            )

        except Exception as exc:
            latency_ms = int((time.monotonic() - start_time) * 1000)
            lines = [
                f"Host Status Check for '{display_target}':",
                "- Reachable: No",
                f"- Error: {type(exc).__name__}: {exc}",
                f"- Latency: {latency_ms} ms",
            ]
            if resolved_ip:
                lines.append(f"- Resolved IP: {resolved_ip}")

            return ToolResult(
                success=False,
                content="\n".join(lines),
                metadata={
                    "target": display_target,
                    "reachable": False,
                    "error": str(exc),
                    "latency_ms": latency_ms,
                    "resolved_ip": resolved_ip,
                },
            )
