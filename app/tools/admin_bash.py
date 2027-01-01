"""Admin bash execution tool for server terminal access.

Provides super-admin terminal execution capabilities via asyncio.create_subprocess_shell
with strict Telegram user ID verification and a 30-second timeout.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class AdminBashExecuteTool(Tool):
    """Tool to execute bash/shell commands on the host server (Super Admin only)."""

    def __init__(self, container=None, *, admin_telegram_id: int | None = None) -> None:
        self._container = container
        self._admin_telegram_id = admin_telegram_id

    def _is_super_admin(self, user_telegram_id: int | None) -> bool:
        if user_telegram_id is None:
            return False

        # 1. Check via Container AdminService if available
        if self._container is not None and hasattr(self._container, "admin"):
            return self._container.admin.is_super_admin(user_telegram_id)

        # 2. Check explicitly provided admin_telegram_id or container settings
        expected = self._admin_telegram_id
        if expected is None and self._container is not None and hasattr(self._container, "settings"):
            expected = getattr(self._container.settings, "admin_telegram_id", None)

        # 3. Fallback to environment variables
        if expected is None:
            raw = os.environ.get("SUPER_ADMIN_ID") or os.environ.get("ADMIN_TELEGRAM_ID")
            if raw and raw.strip():
                try:
                    expected = int(raw.strip())
                except ValueError:
                    expected = None

        if expected is not None:
            return int(user_telegram_id) == int(expected)

        return False

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="admin_bash_execute",
            description=(
                "Execute bash commands directly on the host server with a 30-second timeout. "
                "CRITICAL: Accessible ONLY to the Super Admin. Captures stdout, stderr, and return code."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The bash shell command to execute on the server.",
                    },
                },
                "required": ["command"],
            },
            requires_approval=True,
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Execute the command if caller is verified as Super Admin."""
        # Security / Authorization (CRITICAL)
        if user_telegram_id is None or not self._is_super_admin(user_telegram_id):
            logger.warning(
                "Unauthorized admin_bash_execute call attempt",
                extra={"user_telegram_id": user_telegram_id, "chat_id": chat_id},
            )
            return ToolResult(success=False, content="Access Denied: Super Admin only.")

        cmd = (arguments.get("command") or "").strip()
        if not cmd:
            return ToolResult(success=False, content="Command cannot be empty.")

        logger.info(
            "Executing bash command for super admin",
            extra={"user_telegram_id": user_telegram_id, "command": cmd[:120]},
        )

        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=30.0,
                )
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                return ToolResult(
                    success=False,
                    content="Command timed out after 30 seconds and was terminated.",
                    metadata={"command": cmd, "timeout": True},
                )

            return_code = proc.returncode
            stdout_str = stdout_bytes.decode("utf-8", errors="replace")
            stderr_str = stderr_bytes.decode("utf-8", errors="replace")

            # Output length guard to avoid blowing LLM context
            max_out_len = 8000
            if len(stdout_str) > max_out_len:
                stdout_str = stdout_str[:max_out_len] + "\n...[stdout truncated due to length]"
            if len(stderr_str) > max_out_len:
                stderr_str = stderr_str[:max_out_len] + "\n...[stderr truncated due to length]"

            lines = [f"Return code: {return_code}"]
            if stdout_str.strip():
                lines.append(f"stdout:\n{stdout_str.rstrip()}")
            if stderr_str.strip():
                lines.append(f"stderr:\n{stderr_str.rstrip()}")
            if not stdout_str.strip() and not stderr_str.strip():
                lines.append("(No output produced)")

            formatted_output = "\n".join(lines)
            return ToolResult(
                success=(return_code == 0),
                content=formatted_output,
                metadata={
                    "return_code": return_code,
                    "command": cmd,
                },
            )
        except Exception as exc:
            logger.exception("admin_bash_execute execution failed")
            return ToolResult(
                success=False,
                content=f"Error executing command: {type(exc).__name__}: {exc}",
                metadata={"command": cmd},
            )
