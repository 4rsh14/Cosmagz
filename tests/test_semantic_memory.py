"""Tests for semantic memory integration (Mem0 OSS)."""

from __future__ import annotations

import pytest

from app.memory.semantic import SemanticMemoryService, MEM0_AVAILABLE


class TestSemanticMemoryService:
    """Test SemanticMemoryService initialization and graceful degradation."""

    async def test_init_without_mem0(self, db, bot_cfg):
        """Service initializes gracefully when Mem0 is not installed."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=True,
        )
        # Should not raise even if mem0 is unavailable
        assert service is not None
        # is_available reflects actual installation state
        assert isinstance(service.is_available, bool)

    async def test_init_disabled(self, db, bot_cfg):
        """Service can be explicitly disabled."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=False,
        )
        assert not service.is_available

    async def test_search_returns_empty_when_unavailable(self, db, bot_cfg):
        """Search returns empty list when Mem0 is not available."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=False,
        )
        results = await service.search("test query", user_id="123")
        assert results == []

    async def test_add_returns_empty_when_unavailable(self, db, bot_cfg):
        """Add returns empty results when Mem0 is not available."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=False,
        )
        result = await service.add_memories(
            [{"role": "user", "content": "test"}],
            user_id="123",
        )
        assert result == {"results": []}

    async def test_get_all_returns_empty_when_unavailable(self, db, bot_cfg):
        """Get all returns empty list when Mem0 is not available."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=False,
        )
        results = await service.get_all(user_id="123")
        assert results == []

    async def test_delete_returns_false_when_unavailable(self, db, bot_cfg):
        """Delete returns False when Mem0 is not available."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=False,
        )
        result = await service.delete("some-id")
        assert result is False

    async def test_delete_all_returns_false_when_unavailable(self, db, bot_cfg):
        """Delete all returns False when Mem0 is not available."""
        service = SemanticMemoryService(
            db,
            bot_cfg.memory,
            use_mem0=False,
        )
        result = await service.delete_all(user_id="123")
        assert result is False


class TestMemoryServiceIntegration:
    """Test MemoryService with semantic layer integration."""

    async def test_memory_service_has_semantic_attribute(self, container):
        """MemoryService exposes semantic attribute."""
        assert hasattr(container.memory, "semantic")
        assert isinstance(container.memory.semantic, SemanticMemoryService)

    async def test_collect_relevant_fallback(self, container):
        """collect_relevant works with keyword fallback when semantic unavailable."""
        # Should not raise even without semantic memory
        results = await container.memory.collect_relevant(
            telegram_user_id=999999,
            chat_id=None,
            query_text="test query",
        )
        assert isinstance(results, list)

    async def test_extract_from_turn_accepts_messages_param(self, container):
        """extract_from_turn accepts optional messages parameter."""
        # Should not raise with messages parameter
        count = await container.memory.extract_from_turn(
            telegram_user_id=999999,
            chat_id=None,
            user_text="I like programming",
            messages=[{"role": "user", "content": "I like programming"}],
        )
        assert isinstance(count, int)
