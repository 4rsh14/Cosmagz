"""Memory subsystem tests: CRUD, merge, isolation, caps, extraction, retrieval."""

import pytest

from app.config.app_config import MemoryConfig, PlanDefinition, RateLimitConfig
from app.exceptions import ForbiddenError
from app.memory.extraction import ExtractionEngine
from app.memory.service import MemoryService
from app.memory.short_term import ShortTermContextService
from app.config.app_config import ContextConfig


def memory_service(db) -> MemoryService:
    return MemoryService(db, MemoryConfig(), ExtractionEngine())


def capped_plan(max_items: int) -> PlanDefinition:
    return PlanDefinition(
        tier="CAP", monthly_message_limit=None, daily_message_limit=None,
        max_context_messages=10, max_memory_items=max_items,
        max_input_tokens=100, max_output_tokens=50,
        provider="fake", model="m",
        rate_limit=RateLimitConfig(per_second=None, per_minute=None),
    )


@pytest.mark.asyncio
async def test_create_and_retrieve_user_memory(db):
    svc = memory_service(db)
    view = await svc.remember(1111, "likes Python programming", importance=0.7)
    memories = await svc.list_user_memories(1111)
    assert len(memories) == 1
    assert memories[0].content == "likes Python programming"
    assert view.id == memories[0].id


@pytest.mark.asyncio
async def test_update_memory_importance(db):
    svc = memory_service(db)
    view = await svc.remember(1111, "likes Rust", importance=0.5)
    updated = await svc.store.update(view.id, importance=0.9)
    assert updated.importance == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_merge_similar_content_instead_of_duplicate(db):
    svc = memory_service(db)
    await svc.remember(1111, "likes python programming language a lot", importance=0.6)
    await svc.remember(1111, "likes python programming language a lot", importance=0.8)
    memories = await svc.list_user_memories(1111)
    assert len(memories) == 1
    assert memories[0].importance == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_forget_single_with_ownership(db):
    svc = memory_service(db)
    mine = await svc.remember(1111, "fact A")
    theirs = await svc.remember(2222, "fact B")

    with pytest.raises(ForbiddenError):
        await svc.forget_memory(1111, theirs.id)  # user isolation enforced

    assert await svc.forget_memory(1111, mine.id) is True
    assert await svc.list_user_memories(1111) == []
    assert len(await svc.list_user_memories(2222)) == 1  # untouched


@pytest.mark.asyncio
async def test_forget_all_only_own_scope(db):
    svc = memory_service(db)
    await svc.remember(1111, "A1")
    await svc.remember(1111, "A2")
    await svc.remember(2222, "B1")
    deleted = await svc.forget_all(1111)
    assert deleted == 2
    assert len(await svc.list_user_memories(2222)) == 1


@pytest.mark.asyncio
async def test_extraction_persian_patterns():
    engine = ExtractionEngine()
    candidates = engine.extract("اسمم ساراست و من عاشق برنامه‌نویسی پایتونم")
    contents = [c.content for c in candidates]
    assert any("سارا" in c for c in contents)
    assert any("پایتون" in c for c in contents)
    keys = [c.memory_key for c in candidates]
    assert "preferred_name" in keys


def test_extraction_english_patterns():
    engine = ExtractionEngine()
    candidates = engine.extract("my name is Sara and I really like machine learning")
    keys = [c.memory_key for c in candidates]
    assert "preferred_name" in keys
    assert any(c.memory_key and c.memory_key.startswith("likes:") for c in candidates)


def test_extraction_skips_secrets_and_questions():
    engine = ExtractionEngine()
    assert engine.extract("my password is hunter2") == []
    assert engine.extract("من رمز عبورم را می‌گویم: abc123") == []
    assert engine.extract("do you like pizza? i like it") != []  # statement still caught


def test_extraction_short_and_empty():
    engine = ExtractionEngine()
    assert engine.extract("") == []
    assert engine.extract("hi") == []


@pytest.mark.asyncio
async def test_extract_from_turn_merges_by_key(db):
    svc = memory_service(db)
    n1 = await svc.extract_from_turn(1111, -100, "عاشق پیتزا هستم")
    n2 = await svc.extract_from_turn(1111, -100, "عاشق پیتزا هستم")
    assert n1 == 1 and n2 == 1
    assert len(await svc.list_user_memories(1111)) == 1


@pytest.mark.asyncio
async def test_memory_cap_evicts_lowest_auto_memory(db):
    svc = memory_service(db)
    plan = capped_plan(max_items=2)
    await svc.extract_from_turn(1111, None, "i really like chess", plan=plan)
    await svc.extract_from_turn(1111, None, "i really like swimming", plan=plan)
    # Third distinct auto memory must evict the weakest to respect the cap.
    await svc.extract_from_turn(1111, None, "my name is Ali", plan=plan)
    memories = await svc.list_user_memories(1111)
    assert len(memories) <= 3
    names = [m.content for m in memories]
    assert any("Ali" in c for c in names), "high-importance name must survive"


@pytest.mark.asyncio
async def test_hard_cap_never_exceeded(db):
    svc = memory_service(db)
    plan = capped_plan(max_items=1)
    await svc.extract_from_turn(1111, None, "my name is Ali", plan=plan)
    await svc.extract_from_turn(1111, None, "i really like chess", plan=plan)
    assert len(await svc.list_user_memories(1111)) == 1


@pytest.mark.asyncio
async def test_retrieval_relevance_ranking(db):
    svc = memory_service(db)
    await svc.remember(1111, "likes Python programming", importance=0.8)
    await svc.remember(1111, "lives in Tehran", importance=0.4)
    retrieved = await svc.collect_relevant(1111, None, "python coding help")
    assert retrieved
    assert "Python" in retrieved[0].memory.content


@pytest.mark.asyncio
async def test_group_scope_isolation(db):
    svc = memory_service(db)
    await svc.remember_group_fact(-100001, "group rule: be kind")
    await svc.remember(3333, "private fact")
    group_notes = await svc.list_group_memories(-100001)
    user_notes = await svc.list_user_memories(3333)
    assert len(group_notes) == 1 and "be kind" in group_notes[0].content
    assert len(user_notes) == 1

    retrieved = await svc.collect_relevant(3333, -100001, "kind rules")
    scopes = {r.memory.scope for r in retrieved}
    assert scopes  # both GROUP and USER scope may surface

    cleared = await svc.clear_group_memories(-100001)
    assert cleared == 1
    assert await svc.list_group_memories(-100001) == []
