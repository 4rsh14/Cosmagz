"""Feature Request and Idea Logging Tool.

Appends feature requests and user improvement suggestions to a persistent JSON
file (data/feature_suggestions.json) with automated ISO timestamps and metadata.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

_DEFAULT_FILE_PATH = Path("data") / "feature_suggestions.json"


class RecordSuggestionTool(Tool):
    """Tool to record user feature requests, suggestions, and ideas."""

    def __init__(self, container=None, *, file_path: Path | str | None = None) -> None:
        self._container = container
        if file_path is not None:
            self._file_path = Path(file_path)
        else:
            self._file_path = _DEFAULT_FILE_PATH
        self._lock = asyncio.Lock()

    def _resolve_path(self) -> Path:
        """Resolve absolute or project-relative path."""
        if self._file_path.is_absolute():
            return self._file_path
        project_root = Path(__file__).resolve().parent.parent.parent
        return project_root / self._file_path

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="record_suggestion",
            description=(
                "Record a user's feature request, improvement idea, or feedback into the bot's "
                "persistent suggestions database (data/feature_suggestions.json) with an automated ISO timestamp."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "feature_title": {
                        "type": "string",
                        "description": "Short, clear title of the proposed feature or idea.",
                    },
                    "description": {
                        "type": "string",
                        "description": "Detailed explanation of the request, user context, and expected behavior.",
                    },
                    "requested_by_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram user ID of the person making the suggestion.",
                    },
                    "requested_by_username": {
                        "type": "string",
                        "description": "Telegram username or display name of the user.",
                    },
                    "bot_notes": {
                        "type": "string",
                        "description": "Brief note by the bot on technical viability, potential value, or how to implement it.",
                    },
                },
                "required": ["feature_title", "description", "requested_by_user_id"],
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
        feature_title = (arguments.get("feature_title") or "").strip()
        description = (arguments.get("description") or "").strip()

        raw_user_id = arguments.get("requested_by_user_id") or user_telegram_id
        if raw_user_id is None:
            return ToolResult(
                success=False,
                content="requested_by_user_id is required to record a suggestion.",
            )

        try:
            req_user_id = int(raw_user_id)
        except (ValueError, TypeError):
            return ToolResult(
                success=False,
                content=f"Invalid requested_by_user_id: {raw_user_id}",
            )

        if not feature_title:
            return ToolResult(
                success=False,
                content="feature_title cannot be empty.",
            )

        if not description:
            return ToolResult(
                success=False,
                content="description cannot be empty.",
            )

        username = (arguments.get("requested_by_username") or "").strip()
        if not username and metadata:
            username = str(metadata.get("reply_to_username") or metadata.get("reply_to_display_name") or "")

        bot_notes = (arguments.get("bot_notes") or "").strip()

        timestamp = datetime.now(timezone.utc).isoformat()
        resolved_path = self._resolve_path()

        async with self._lock:
            try:
                # Ensure directory exists
                resolved_path.parent.mkdir(parents=True, exist_ok=True)

                suggestions: list[dict[str, Any]] = []
                if resolved_path.exists():
                    try:
                        with open(resolved_path, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            if isinstance(data, list):
                                suggestions = data
                    except Exception as read_err:
                        logger.warning(
                            "Could not parse existing suggestions file, starting fresh or backing up: %s",
                            read_err,
                        )
                        suggestions = []

                # Calculate next incremental ID
                existing_ids = [item.get("id", 0) for item in suggestions if isinstance(item, dict)]
                next_id = (max(existing_ids) + 1) if existing_ids else 1

                new_entry: dict[str, Any] = {
                    "id": next_id,
                    "timestamp": timestamp,
                    "feature_title": feature_title,
                    "description": description,
                    "requested_by_user_id": req_user_id,
                    "requested_by_username": username,
                    "bot_notes": bot_notes,
                }
                suggestions.append(new_entry)

                # Write to temp file then atomic replace
                tmp_path = resolved_path.with_suffix(".tmp")
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(suggestions, f, ensure_ascii=False, indent=2)
                tmp_path.replace(resolved_path)

                logger.info(
                    "Recorded new feature suggestion",
                    extra={
                        "id": next_id,
                        "feature_title": feature_title,
                        "user_id": req_user_id,
                    },
                )

                return ToolResult(
                    success=True,
                    content=(
                        f"پیشنهاد #{next_id} با عنوان «{feature_title}» با موفقیت ثبت شد.\n"
                        f"- شناسه کاربر: {req_user_id}\n"
                        f"- زمان ثبت: {timestamp}\n"
                        f"- فایل ذخیره: {resolved_path.name}"
                    ),
                    metadata={
                        "id": next_id,
                        "timestamp": timestamp,
                        "feature_title": feature_title,
                        "file_path": str(resolved_path),
                    },
                )
            except Exception as exc:
                logger.exception("Failed to write feature suggestion")
                return ToolResult(
                    success=False,
                    content=f"Error saving suggestion to disk: {type(exc).__name__}: {exc}",
                )
