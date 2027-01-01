"""Long-term User Memory Management Tool.

Allows autonomous agents to save, update, delete, and inspect persistent
notes and facts about users with deduplication.
"""

from __future__ import annotations

from typing import Any

from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class ManageUserMemoryTool(Tool):
    """Tool to manage (save, delete, list) persistent long-term memory for a user."""

    def __init__(self, container: Any, name: str = "manage_user_memory") -> None:
        self._container = container
        self._name = name

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name=self._name,
            description=(
                "Manage persistent long-term memory for a user: save/update facts or preferences (save), "
                "delete outdated or incorrect memories by ID or keyword (delete), or list active memories (list). "
                "Ensures facts are remembered or forgotten appropriately without bloating context."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["save", "delete", "list"],
                        "description": "Action to perform: 'save' (default, to record a note), 'delete' (to remove a note), or 'list' (to inspect notes).",
                    },
                    "target_user_id": {
                        "type": "integer",
                        "description": "Numeric Telegram user ID to associate the memory with.",
                    },
                    "memory_note": {
                        "type": "string",
                        "description": "Concise factual statement, preference, or detail to remember (required for save).",
                    },
                    "memory_id": {
                        "type": "integer",
                        "description": "Specific memory ID to delete (for delete action).",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "Keyword or topic phrase to search and delete matching memories (for delete action).",
                    },
                },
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
        raw_uid = arguments.get("target_user_id") or user_telegram_id
        if raw_uid is None and metadata:
            raw_uid = metadata.get("reply_to_user_id")

        if raw_uid is None:
            return ToolResult(
                success=False,
                content="target_user_id is required to manage memory.",
                metadata={"error": "Missing target_user_id"},
            )

        try:
            target_uid = int(raw_uid)
        except (ValueError, TypeError):
            return ToolResult(
                success=False,
                content=f"Invalid target_user_id: {raw_uid}",
                metadata={"error": "Invalid target_user_id"},
            )

        if self._container is None:
            return ToolResult(
                success=False,
                content="Container instance is not configured.",
                metadata={"error": "Container not configured"},
            )

        action = (arguments.get("action") or "").strip().lower()
        if not action:
            # Default to save if memory_note is provided or action is omitted
            action = "delete" if arguments.get("memory_id") is not None else "save"

        if action == "list":
            return await self._handle_list(target_uid)
        elif action == "delete":
            return await self._handle_delete(target_uid, arguments)
        else:
            return await self._handle_save(target_uid, arguments, chat_id)

    async def _handle_list(self, target_uid: int) -> ToolResult:
        if not hasattr(self._container.memory, "list_user_memories"):
            return ToolResult(success=True, content="حافظه برای این کاربر فعال نیست.", metadata={"memories": []})

        try:
            memories = await self._container.memory.list_user_memories(target_uid)
            if not memories:
                return ToolResult(
                    success=True,
                    content=f"هیچ یادداشتی برای کاربر {target_uid} در حافظه ثبت نشده است.",
                    metadata={"memories": []},
                )

            lines = [f"🧠 حافظه فعال کاربر {target_uid} ({len(memories)} مورد):"]
            data_list = []
            for m in memories:
                lines.append(f"• [ID: {m.id}] {m.content}")
                data_list.append({"id": m.id, "content": m.content})

            return ToolResult(success=True, content="\n".join(lines), metadata={"memories": data_list})
        except Exception as exc:
            logger.warning("Error listing memories: %s", exc)
            return ToolResult(success=False, content=f"خطا در دریافت لیست حافظه: {exc}", metadata={"error": str(exc)})

    async def _handle_delete(self, target_uid: int, arguments: dict[str, Any]) -> ToolResult:
        memory_id = arguments.get("memory_id")
        keyword = (arguments.get("keyword") or arguments.get("memory_note") or "").strip().lower()

        if memory_id is not None:
            try:
                mid = int(memory_id)
                success = await self._container.memory.forget_memory(target_uid, mid)
                if success:
                    return ToolResult(
                        success=True,
                        content=f"یادداشت حافظه با شناسه {mid} با موفقیت حذف شد.",
                        metadata={"deleted_ids": [mid]},
                    )
                return ToolResult(
                    success=False,
                    content=f"یادداشت با شناسه {mid} برای کاربر {target_uid} یافت نشد.",
                    metadata={"error": "Not found"},
                )
            except (ValueError, TypeError):
                return ToolResult(success=False, content="شناسه memory_id نامعتبر است.", metadata={"error": "Invalid ID"})

        if not keyword:
            return ToolResult(
                success=False,
                content="برای حذف حافظه، شناسه (memory_id) یا کلیدواژه (keyword) الزامی است.",
                metadata={"error": "Missing parameter"},
            )

        if not hasattr(self._container.memory, "list_user_memories"):
            return ToolResult(success=False, content="امکان حذف بر اساس کلیدواژه در این محیط وجود ندارد.", metadata={"error": "Unsupported"})

        try:
            memories = await self._container.memory.list_user_memories(target_uid)
            deleted_ids = []
            for m in memories:
                if keyword in m.content.lower():
                    await self._container.memory.forget_memory(target_uid, m.id)
                    deleted_ids.append(m.id)

            if deleted_ids:
                return ToolResult(
                    success=True,
                    content=f"{len(deleted_ids)} مورد از حافظه کاربر مطابق با «{keyword}» حذف شد.",
                    metadata={"deleted_ids": deleted_ids},
                )
            return ToolResult(
                success=False,
                content=f"هیچ یادداشتی شامل «{keyword}» در حافظه کاربر یافت نشد.",
                metadata={"error": "Not found"},
            )
        except Exception as exc:
            logger.warning("Error deleting memories: %s", exc)
            return ToolResult(success=False, content=f"خطا در حذف حافظه: {exc}", metadata={"error": str(exc)})

    async def _handle_save(self, target_uid: int, arguments: dict[str, Any], chat_id: int | None) -> ToolResult:
        note = (arguments.get("memory_note") or "").strip()
        if not note:
            return ToolResult(
                success=False,
                content="memory_note cannot be empty.",
                metadata={"error": "Empty memory_note"},
            )

        try:
            # 1. Ensure user record exists in the users table
            await self._container.users.ensure_user(target_uid)

            # 2. Deduplicate against existing active memories if list_user_memories is available
            if hasattr(self._container.memory, "list_user_memories"):
                existing = await self._container.memory.list_user_memories(target_uid)
                clean_note = note.strip().lower()
                for m in existing:
                    c = m.content.strip().lower()
                    # Exact or highly redundant match
                    if c == clean_note or (len(clean_note) > 10 and clean_note in c):
                        return ToolResult(
                            success=True,
                            content=f"نکته در حافظه بلندمدت کاربر {target_uid} از قبل وجود دارد:\n«{m.content}»",
                            metadata={
                                "memory_id": m.id,
                                "target_user_id": target_uid,
                                "content": m.content,
                                "deduped": True,
                            },
                        )
                    # If new note is more specific/longer and contains the old note, replace old one
                    elif len(c) > 10 and c in clean_note and hasattr(self._container.memory, "forget_memory"):
                        await self._container.memory.forget_memory(target_uid, m.id)

            # 3. Persist into the database long-term memory store
            memory_view = await self._container.memory.remember(
                telegram_user_id=target_uid,
                content=note,
                importance=0.85,
                source="user",
            )

            # 4. If semantic memory (Mem0) is available, also register in semantic vector index
            semantic = getattr(self._container.memory, "semantic", None)
            if semantic is not None and getattr(semantic, "is_available", False):
                try:
                    await semantic.add_memories(
                        [{"role": "user", "content": note}],
                        user_id=str(target_uid),
                        metadata={"chat_id": chat_id, "source": "save_user_memory_tool"},
                    )
                except Exception as sem_err:
                    logger.warning("Could not sync to semantic memory: %s", sem_err)

            logger.info(
                "Persisted user memory via tool",
                extra={
                    "target_user_id": target_uid,
                    "memory_id": getattr(memory_view, "id", None),
                    "content": note[:80],
                },
            )

            mid = getattr(memory_view, "id", None)
            return ToolResult(
                success=True,
                content=f"نکته در حافظه بلندمدت کاربر {target_uid} ذخیره شد:\n«{note}»",
                metadata={
                    "memory_id": mid,
                    "target_user_id": target_uid,
                    "content": note,
                },
            )
        except Exception as exc:
            logger.exception("Failed to save user memory", extra={"target_user_id": target_uid})
            return ToolResult(
                success=False,
                content=f"Error saving user memory: {type(exc).__name__}: {exc}",
                metadata={"error": str(exc)},
            )


class SaveUserMemoryTool(ManageUserMemoryTool):
    """Backward-compatible alias for ManageUserMemoryTool named 'save_user_memory'."""

    def __init__(self, container: Any) -> None:
        super().__init__(container=container, name="save_user_memory")
