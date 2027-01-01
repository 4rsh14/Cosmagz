"""Optional semantic memory layer using Mem0 OSS.

This module provides a hybrid retrieval system that combines:
1. Recent conversation context (existing short-term messages)
2. Semantic long-term memories via Mem0 embeddings
3. Full conversation history access when needed

Mem0 is an optional dependency. If not installed, the system falls back
to the existing keyword-based retrieval in retrieval.py.

Usage:
    from app.memory.semantic import SemanticMemoryService

    # Initialize with Mem0 (requires OPENAI_API_KEY or compatible embedding provider)
    semantic = SemanticMemoryService(sessionmaker, memory_cfg)

    # Add memories after conversation turns
    await semantic.add_memories(messages, user_id=str(telegram_user_id))

    # Search with semantic similarity
    results = await semantic.search(query, user_id=str(telegram_user_id), top_k=5)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.app_config import MemoryConfig

logger = logging.getLogger(__name__)

# Try to import mem0; fall back gracefully if not available
_MEM0_IMPORT_ERROR: str | None = None
try:
    from mem0 import Memory as _Mem0MemoryClass  # type: ignore[import-untyped]

    MEM0_AVAILABLE = True
except ImportError as exc:
    MEM0_AVAILABLE = False
    _MEM0_IMPORT_ERROR = str(exc)
    _Mem0MemoryClass = None  # type: ignore[assignment]


@dataclass(frozen=True)
class SemanticMemoryResult:
    """A single memory retrieved via semantic search."""

    content: str
    score: float
    metadata: dict[str, Any]


class SemanticMemoryService:
    """Hybrid memory service combining Mem0 semantic search with existing infrastructure.

    This service wraps Mem0's Memory class and integrates it with the existing
    SQLAlchemy-backed memory system. It provides:
    - Semantic search over conversation history
    - Automatic memory extraction and storage
    - User-scoped and group-scoped memories
    - Graceful fallback to keyword-based retrieval when Mem0 is unavailable
    """

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        memory_cfg: MemoryConfig,
        *,
        use_mem0: bool = True,
        vector_store_config: dict[str, Any] | None = None,
        embedder_config: dict[str, Any] | None = None,
        llm_config: dict[str, Any] | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._cfg = memory_cfg
        self._mem0: Any = None

        if use_mem0 and MEM0_AVAILABLE and _Mem0MemoryClass is not None:
            try:
                config: dict[str, Any] = {}
                if vector_store_config:
                    config["vector_store"] = vector_store_config
                if embedder_config:
                    config["embedder"] = embedder_config
                if llm_config:
                    config["llm"] = llm_config

                self._mem0 = _Mem0MemoryClass.from_config(config) if config else _Mem0MemoryClass()
                logger.info("Mem0 semantic memory initialized successfully")
            except Exception as exc:
                logger.warning(
                    "Failed to initialize Mem0, falling back to keyword retrieval: %s",
                    exc,
                )
                self._mem0 = None
        elif use_mem0 and not MEM0_AVAILABLE:
            logger.info(
                "Mem0 not installed. Install with: pip install mem0ai[nlp] "
                "for semantic memory support."
            )

    @property
    def is_available(self) -> bool:
        """Check if semantic memory is available."""
        return self._mem0 is not None

    async def add_memories(
        self,
        messages: list[dict[str, str]],
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Add conversation messages to semantic memory store.

        Args:
            messages: List of message dicts with 'role' and 'content' keys
            user_id: Telegram user ID (as string) for user-scoped memories
            agent_id: Optional agent identifier
            run_id: Optional conversation/session identifier
            metadata: Additional metadata to attach to memories

        Returns:
            Dict with 'results' key containing added/updated/deleted memories
        """
        if self._mem0 is None:
            logger.debug("Semantic memory unavailable, skipping add")
            return {"results": []}

        try:
            result = self._mem0.add(
                messages,
                user_id=user_id,
                agent_id=agent_id,
                run_id=run_id,
                metadata=metadata or {},
            )
            logger.debug(
                "Added %d memories for user %s",
                len(result.get("results", [])),
                user_id,
            )
            return result
        except Exception as exc:
            logger.error("Failed to add memories: %s", exc, exc_info=True)
            return {"results": []}

    async def search(
        self,
        query: str,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        top_k: int | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[SemanticMemoryResult]:
        """Search memories using semantic similarity.

        Args:
            query: Natural language query
            user_id: Filter by user ID
            agent_id: Filter by agent ID
            run_id: Filter by run/session ID
            top_k: Maximum number of results (defaults to config.retrieval_top_k)
            filters: Additional filter criteria

        Returns:
            List of SemanticMemoryResult sorted by relevance
        """
        if self._mem0 is None:
            return []

        k = top_k or self._cfg.retrieval_top_k

        try:
            result = self._mem0.search(
                query=query,
                user_id=user_id,
                agent_id=agent_id,
                run_id=run_id,
                top_k=k,
                filters=filters,
            )

            memories: list[SemanticMemoryResult] = []
            for entry in result.get("results", []):
                memories.append(
                    SemanticMemoryResult(
                        content=entry.get("memory", ""),
                        score=float(entry.get("score", 0.0)),
                        metadata=entry.get("metadata", {}),
                    )
                )
            return memories
        except Exception as exc:
            logger.error("Semantic search failed: %s", exc, exc_info=True)
            return []

    async def get_all(
        self,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
        limit: int = 100,
    ) -> list[SemanticMemoryResult]:
        """Retrieve all memories for a user/agent/run.

        Useful for /memory command or debugging.
        """
        if self._mem0 is None:
            return []

        try:
            result = self._mem0.get_all(
                user_id=user_id,
                agent_id=agent_id,
                run_id=run_id,
                limit=limit,
            )

            memories: list[SemanticMemoryResult] = []
            for entry in result.get("results", []):
                memories.append(
                    SemanticMemoryResult(
                        content=entry.get("memory", ""),
                        score=1.0,
                        metadata=entry.get("metadata", {}),
                    )
                )
            return memories
        except Exception as exc:
            logger.error("Failed to get all memories: %s", exc, exc_info=True)
            return []

    async def delete(
        self,
        memory_id: str,
    ) -> bool:
        """Delete a specific memory by ID."""
        if self._mem0 is None:
            return False

        try:
            self._mem0.delete(memory_id)
            return True
        except Exception as exc:
            logger.error("Failed to delete memory %s: %s", memory_id, exc)
            return False

    async def delete_all(
        self,
        *,
        user_id: str | None = None,
        agent_id: str | None = None,
        run_id: str | None = None,
    ) -> bool:
        """Delete all memories for a user/agent/run."""
        if self._mem0 is None:
            return False

        try:
            self._mem0.delete_all(
                user_id=user_id,
                agent_id=agent_id,
                run_id=run_id,
            )
            return True
        except Exception as exc:
            logger.error("Failed to delete all memories: %s", exc)
            return False


def create_semantic_service(
    sessionmaker: async_sessionmaker[AsyncSession],
    memory_cfg: MemoryConfig,
    *,
    enabled: bool = True,
) -> SemanticMemoryService:
    """Factory function to create a SemanticMemoryService instance.

    This is the recommended way to instantiate the service, as it handles
    configuration and graceful degradation automatically.
    """
    return SemanticMemoryService(
        sessionmaker,
        memory_cfg,
        use_mem0=enabled,
    )
