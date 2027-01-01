"""Lightpanda headless browser runner.

Provides integration with Lightpanda (https://lightpanda.io), a headless browser
built in Zig for AI agents and automation.

Supports:
1. CLI invocation: `lightpanda fetch --dump markdown <url>`
2. WSL execution on Windows if configured
3. Remote or local CDP endpoint verification
4. Safe process lifecycle management, timeouts, and process-group cleanup
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import sys
from typing import Any, Literal

from app.tools.network_security import SSRFSecurityError, is_safe_url
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

_DEFAULT_TIMEOUT_SECONDS = 20.0
_MAX_STDOUT_BYTES = 2_000_000  # 2MB cap


class BrowserFetchError(Exception):
    """Raised when Lightpanda browser fetch fails or is unavailable."""


class LightpandaBrowser:
    """Lightweight runner for the Lightpanda headless browser."""

    def __init__(
        self,
        *,
        cli_path: str = "lightpanda",
        cdp_url: str | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        use_wsl_on_windows: bool = False,
    ) -> None:
        self._cli_path = cli_path
        self._cdp_url = cdp_url.strip() if cdp_url and cdp_url.strip() else None
        self._timeout = timeout_seconds
        self._use_wsl = use_wsl_on_windows and sys.platform == "win32"

    async def is_available(self) -> bool:
        """Check if Lightpanda is available via CLI or CDP."""
        # 1. Direct binary on PATH or absolute path
        if shutil.which(self._cli_path) is not None:
            return True

        # 2. Check WSL if enabled
        if self._use_wsl and shutil.which("wsl") is not None:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "wsl", "which", self._cli_path,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
                if proc.returncode == 0 and stdout.strip():
                    return True
            except Exception:
                pass

        # 3. Check CDP URL
        if self._cdp_url:
            return True

        return False

    def _build_command(self, url: str, dump_format: str) -> list[str]:
        base_args = [self._cli_path, "fetch", "--dump", dump_format, "--log-level", "error", "--", url]
        if self._use_wsl:
            return ["wsl"] + base_args
        return base_args

    async def fetch(
        self,
        url: str,
        *,
        dump_format: Literal["markdown", "html"] = "markdown",
    ) -> str:
        """Fetch and render a URL using Lightpanda, returning dumped Markdown or HTML.

        Raises:
            SSRFSecurityError: If the URL fails SSRF safety checks.
            BrowserFetchError: If Lightpanda is not installed, times out, or fails.
        """
        clean_url = url.strip()
        if not is_safe_url(clean_url):
            raise SSRFSecurityError(f"URL '{clean_url}' failed SSRF safety checks.")

        available = await self.is_available()
        if not available:
            raise BrowserFetchError("Lightpanda browser is not available on this host.")

        cmd = self._build_command(clean_url, dump_format)

        kwargs: dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if sys.platform != "win32":
            kwargs["start_new_session"] = True

        try:
            proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)
        except FileNotFoundError as exc:
            raise BrowserFetchError(f"Lightpanda executable '{self._cli_path}' not found: {exc}") from exc
        except Exception as exc:
            raise BrowserFetchError(f"Failed to spawn Lightpanda: {exc}") from exc

        try:
            stdout_data, stderr_data = await asyncio.wait_for(
                proc.communicate(),
                timeout=self._timeout,
            )
        except asyncio.TimeoutError:
            self._kill_process(proc)
            await proc.wait()
            raise BrowserFetchError(f"Lightpanda fetch timed out after {self._timeout}s")
        except Exception:
            self._kill_process(proc)
            await proc.wait()
            raise

        if proc.returncode != 0:
            err_msg = stderr_data.decode("utf-8", errors="replace").strip()
            raise BrowserFetchError(f"Lightpanda exited with code {proc.returncode}: {err_msg[:200]}")

        output = stdout_data[:_MAX_STDOUT_BYTES].decode("utf-8", errors="replace").strip()
        return output

    @staticmethod
    def _kill_process(proc: asyncio.subprocess.Process) -> None:
        try:
            if sys.platform != "win32":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass
