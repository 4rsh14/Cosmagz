"""MemoryService — the single facade over the memory subsystem.

Used by the bot pipeline (retrieval + extraction), user commands (/memory,
/forget, /forget_me) and the admin service. All operations are atomic and
ownership-checked; plan caps (max_memory_items) are enforced on write.

Hybrid retrieval combines:
1. Recent conversation context (short-term messages)
2. Semantic long-term memories via Mem0 (if available)
3. Keyword-based fallback retrieval
4. Full conversation history access when needed
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.app_config import MemoryConfig, PlanDefinition
from app.database.models import Memory
from app.memory.extraction import ExtractionEngine, ExtractedCandidate
from app.memory.long_term import LongTermStore
from app.memory.retrieval import RetrievedMemory, select_relevant, tokenize
from app.memory.semantic import SemanticMemoryService, create_semantic_service
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class MemoryView:
    id: int
    content: str
    importance: float
    created_at: datetime


def _view(memory: Memory) -> MemoryView:
    return MemoryView(
        id=memory.id,
        content=memory.content,
        importance=float(memory.importance),
        created_at=memory.created_at,
    )


class MemoryService:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        memory_cfg: MemoryConfig,
        extraction: ExtractionEngine | None = None,
        *,
        semantic_enabled: bool = True,
    ) -> None:
        self._cfg = memory_cfg
        self.store = LongTermStore(sessionmaker)
        self.extraction = extraction or ExtractionEngine()
        # Initialize optional semantic memory layer (Mem0 OSS)
        self.semantic: SemanticMemoryService = create_semantic_service(
            sessionmaker, memory_cfg, enabled=semantic_enabled
        )

    # ------------------------------------------------------------------ user

    async def list_user_memories(self, telegram_user_id: int) -> list[MemoryView]:
        memories = await self.store.list_active("USER", telegram_user_id)
        return [_view(m) for m in memories]

    async def remember(
        self,
        telegram_user_id: int,
        content: str,
        *,
        importance: float = 0.8,
        source: str = "user",
        max_items: int | None = None,
    ) -> MemoryView:
        merged = await self._merge_or_create(
            telegram_user_id,
            [ExtractedCandidate(content=content, importance=importance, memory_key=None)],
            source=source,
            max_items=max_items,
        )
        return _view(merged[0])

    async def forget_memory(self, telegram_user_id: int, memory_id: int) -> bool:
        return await self.store.soft_delete_owned(telegram_user_id, memory_id)

    async def forget_all(self, telegram_user_id: int) -> int:
        return await self.store.delete_all_user(telegram_user_id)

    async def count_user(self, telegram_user_id: int) -> int:
        return await self.store.count_user(telegram_user_id)

    async def delete_all_for_target(self, telegram_user_id: int) -> int:
        """Super-admin reset flow."""
        return await self.store.delete_all_user(telegram_user_id)

    # ----------------------------------------------------------------- group

    async def remember_group_fact(
        self, chat_id: int, content: str, *, importance: float = 0.8, source: str = "admin"
    ) -> MemoryView:
        memory = await self.store.create(
            "GROUP", chat_id, content, importance=importance, source=source
        )
        return _view(memory)

    async def list_group_memories(self, chat_id: int) -> list[MemoryView]:
        memories = await self.store.list_active("GROUP", chat_id)
        return [_view(m) for m in memories]

    async def clear_group_memories(self, chat_id: int) -> int:
        return await self.store.delete_all_group(chat_id)

    # -------------------------------------------------------------- pipeline

    async def collect_relevant(
        self,
        telegram_user_id: int,
        chat_id: int | None,
        query_text: str,
        *,
        top_k: int | None = None,
        min_importance: float | None = None,
    ) -> list[RetrievedMemory]:
        """Hybrid retrieval: semantic (Mem0) + keyword-based fallback.

        If Mem0 is available, performs semantic search first and merges results
        with keyword-based retrieval. Falls back to keyword-only when Mem0
        is unavailable or fails.
        """
        k = top_k or self._cfg.retrieval_top_k
        min_imp = min_importance if min_importance is not None else self._cfg.min_importance

        # Try semantic retrieval first if available
        semantic_results: list[RetrievedMemory] = []
        if self.semantic.is_available:
            try:
                sem_hits = await self.semantic.search(
                    query_text,
                    user_id=str(telegram_user_id),
                    top_k=k,
                )
                # Convert semantic results to RetrievedMemory format
                for hit in sem_hits:
                    # Create a lightweight Memory-like object for compatibility
                    from app.database.models import Memory as MemoryModel
                    mem = MemoryModel(
                        scope="USER",
                        owner_id=telegram_user_id,
                        content=hit.content,
                        importance=hit.score,
                        source="semantic",
                    )
                    mem.created_at = datetime.now(timezone.utc)
                    semantic_results.append(RetrievedMemory(memory=mem, score=hit.score))
            except Exception as exc:
                logger.warning("Semantic retrieval failed, using keyword fallback: %s", exc)

        # Always run keyword-based retrieval as baseline/fallback
        memories = await self.store.all_active_for_owner_scopes(telegram_user_id, chat_id)
        keyword_results = select_relevant(
            memories,
            query_text,
            top_k=k,
            min_importance=min_imp,
            now=datetime.now(timezone.utc),
        )

        # Merge results: semantic first (higher quality), then keyword supplements
        if semantic_results:
            seen_contents = {r.memory.content for r in semantic_results}
            merged = list(semantic_results)
            for kr in keyword_results:
                if kr.memory.content not in seen_contents and len(merged) < k:
                    merged.append(kr)
                    seen_contents.add(kr.memory.content)
            return merged[:k]

        return keyword_results

    async def extract_from_turn(
        self,
        telegram_user_id: int,
        chat_id: int | None,
        user_text: str,
        *,
        plan: PlanDefinition | None = None,
        messages: list[dict[str, str]] | None = None,
    ) -> int:
        """Rule-based extraction after a triggered exchange. Returns writes/merges.

        Also feeds conversation to semantic memory (Mem0) if available for
        richer long-term recall beyond rule-based patterns.

        Args:
            telegram_user_id: User's Telegram ID
            chat_id: Chat/group ID (optional)
            user_text: The user's message text
            plan: User's subscription plan (for memory caps)
            messages: Full conversation turn as list of {role, content} dicts
                     for semantic memory ingestion
        """
        # Feed to semantic memory if available and messages provided
        if self.semantic.is_available and messages:
            try:
                await self.semantic.add_memories(
                    messages,
                    user_id=str(telegram_user_id),
                    metadata={"chat_id": chat_id} if chat_id else {},
                )
            except Exception as exc:
                logger.warning("Failed to add to semantic memory: %s", exc)

        if not self._cfg.extraction_enabled:
            return 0
        candidates = self.extraction.extract(user_text)
        if not candidates:
            return 0
        written = await self._merge_or_create(
            telegram_user_id,
            candidates,
            source="auto",
            max_items=plan.max_memory_items if plan else None,
        )
        if written:
            logger.info(
                "memory extracted",
                extra={"user_telegram_id": telegram_user_id, "chat_id": chat_id, "count": len(written)},
            )
        return len(written)

    # --------------------------------------------------------------- helpers

    async def _merge_or_create(
        self,
        telegram_user_id: int,
        candidates: list[ExtractedCandidate],
        *,
        source: str,
        max_items: int | None,
    ) -> list[Memory]:
        written: list[Memory] = []
        candidate_keys = [c.memory_key for c in candidates if c.memory_key]
        keyed_existing = await self.store.find_by_keys("USER", telegram_user_id, candidate_keys)
        user_memories = await self.store.list_active("USER", telegram_user_id)
        memories_by_id = {m.id: m for m in user_memories}
        existing_contents = {m.id: tokenize(m.content) for m in user_memories}

        for candidate in candidates:
            merge_target: Memory | None = None
            if candidate.memory_key and candidate.memory_key in keyed_existing:
                merge_target = keyed_existing[candidate.memory_key]
            else:
                cand_tokens = tokenize(candidate.content)
                for memory_id, tokens in existing_contents.items():
                    union = tokens | cand_tokens
                    similarity = len(tokens & cand_tokens) / len(union) if union else 0.0
                    if similarity >= self._cfg.similarity_merge_threshold:
                        merge_target = memories_by_id.get(memory_id) or await self.store.get_by_id(memory_id)
                        break

            if merge_target is not None:
                updated = await self.store.update(
                    merge_target.id,
                    content=candidate.content,
                    importance=max(float(merge_target.importance), candidate.importance),
                )
                if updated is not None:
                    written.append(updated)
                    memories_by_id[updated.id] = updated
                    existing_contents[updated.id] = tokenize(updated.content)
                continue

            if max_items is not None and max_items >= 0:
                current_count = await self.store.count_user(telegram_user_id)
                if current_count >= max_items and max_items == 0:
                    continue
                while current_count >= max_items:
                    evicted = await self.store.evict_lowest_importance_auto(telegram_user_id)
                    if evicted is None:
                        logger.debug("memory cap reached, nothing evictable")
                        current_count = -1
                        break
                    existing_contents.pop(evicted.id, None)
                    memories_by_id.pop(evicted.id, None)
                    current_count -= 1
                if current_count == -1:
                    continue

            memory = await self.store.create(
                "USER",
                telegram_user_id,
                candidate.content,
                importance=candidate.importance,
                source=source,
                memory_key=candidate.memory_key,
            )
            memories_by_id[memory.id] = memory
            existing_contents[memory.id] = tokenize(memory.content)
            written.append(memory)

        return written