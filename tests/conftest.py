"""Shared fixtures for کسمگز (cosmagz) test suite.

Isolation rules:
- Settings never reads the developer's real `.env` (`_env_file=None`).
- Each test gets a fresh file-backed SQLite DB in tmp_path so concurrent
  sessions exercise real locking semantics.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.config.app_config import (
    BotAppConfig,
    ContextConfig,
    IdentityConfig,
    LimitsConfig,
    MemoryConfig,
    PersonalityConfig,
    PlanDefinition,
    PlansConfig,
    ProviderConfig,
    RateLimitConfig,
    RetentionConfig,
    TriggersConfig,
)
from app.config.settings import Settings
from app.database.base import Base, make_async_engine, make_sessionmaker

import app.database.models  # noqa: F401 — ensure metadata is populated

TEST_ADMIN_ID = 111111111


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        telegram_bot_token="123456:test-token-not-real",
        admin_telegram_id=TEST_ADMIN_ID,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        llm_provider="local",
        default_model="test-default-model",
        llm_base_url="http://127.0.0.1:9/v1",
        llm_api_key="test-key-1234567890",
        llm_timeout_seconds=5.0,
        llm_max_retries=0,
    )


def make_plans(**overrides) -> PlansConfig:
    """Small deterministic plans for tests."""
    tiers = {
        "FREE": PlanDefinition(
            tier="FREE", monthly_message_limit=50, daily_message_limit=3,
            max_context_messages=20, max_memory_items=2, max_input_tokens=4000,
            max_output_tokens=200, provider="fake", model="fake-free-model",
            priority=0, enabled_features=["chat"],
            rate_limit=RateLimitConfig(per_second=None, per_minute=None),
        ),
        "PRO": PlanDefinition(
            tier="PRO", monthly_message_limit=500, daily_message_limit=10,
            max_context_messages=60, max_memory_items=5, max_input_tokens=2000,
            max_output_tokens=400, provider="fake", model="fake-pro-model",
            priority=5, enabled_features=["chat", "long_context"],
            rate_limit=RateLimitConfig(per_second=None, per_minute=None),
        ),
        "PLUS": PlanDefinition(
            tier="PLUS", monthly_message_limit=2000, daily_message_limit=30,
            max_context_messages=80, max_memory_items=8, max_input_tokens=3000,
            max_output_tokens=600, provider="fake", model="fake-plus-model",
            priority=8, enabled_features=["chat", "long_context", "extended_memory"],
            rate_limit=RateLimitConfig(per_second=None, per_minute=None),
        ),
        "ULTRA": PlanDefinition(
            tier="ULTRA", monthly_message_limit=None, daily_message_limit=None,
            max_context_messages=100, max_memory_items=10, max_input_tokens=4000,
            max_output_tokens=800, provider="fake", model="fake-ultra-model",
            priority=10, enabled_features=["chat", "long_context",
                                           "extended_memory", "premium_models"],
            rate_limit=RateLimitConfig(per_second=None, per_minute=None),
        ),
    }
    tiers.update(overrides.get("extra_tiers", {}))
    return PlansConfig(default_tier="FREE", tiers=tiers)


def make_bot_cfg() -> BotAppConfig:
    return BotAppConfig(
        providers={
            "fake": ProviderConfig(name="fake", type="openai_compatible",
                                   base_url="http://fake.local/v1"),
            "openai": ProviderConfig(name="openai", type="openai_compatible",
                                     base_url="https://api.openai.com/v1",
                                     api_key_env="OPENAI_API_KEY"),
            "gemini": ProviderConfig(name="gemini", type="gemini"),
        },
        default_provider="fake",
        identity=IdentityConfig(name_en="cosmagz", display_name_fa="کسمگز"),
        personality=PersonalityConfig(),
        triggers=TriggersConfig(mention_names=True, reply_to_bot=True,
                                commands=["ask"], private_chat_always=True),
        context=ContextConfig(default_limit=50, hard_cap=200, char_budget=18000,
                              reply_chain_depth=3),
        memory=MemoryConfig(retrieval_top_k=8, min_importance=0.15,
                            extraction_enabled=True, similarity_merge_threshold=0.82),
        retention=RetentionConfig(prune_interval_seconds=120),
        limits=LimitsConfig(telegram_message_length=4000, llm_retries_on_timeout=1),
    )


@pytest.fixture()
def bot_cfg() -> BotAppConfig:
    return make_bot_cfg()


@pytest.fixture()
def plans_cfg() -> PlansConfig:
    return make_plans()


@pytest_asyncio.fixture()
async def db(tmp_path: Path):
    engine: AsyncEngine = make_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")

    @event.listens_for(engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA synchronous = OFF")
        cursor.execute("PRAGMA journal_mode = MEMORY")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessionmaker = make_sessionmaker(engine)
    try:
        yield sessionmaker
    finally:
        await engine.dispose()


@pytest.fixture()
def container(db, settings, bot_cfg, plans_cfg):
    """Full DI container wired over the test DB with a fake AI service."""
    from app.admin.service import AdminService
    from app.ai.prompts import PromptBuilder
    from app.ai.router import ModelRouter
    from app.ai.service import AIService
    from app.bot.triggers import TriggerDetector
    from app.groups.service import GroupService
    from app.memory.service import MemoryService
    from app.memory.short_term import ShortTermContextService
    from app.services.metrics import MetricsService
    from app.subscriptions.plans import PlanService
    from app.subscriptions.quota import QuotaService
    from app.subscriptions.ratelimit import RateLimiter
    from app.users.service import UserService
    from app.utils.cache import make_cache_registry
    from app.tools.base import ToolRegistry

    from tests.helpers import FakeProvider

    caches = make_cache_registry()
    plan_service = PlanService(plans_cfg)
    quota = QuotaService(db)
    users = UserService(db, caches)
    groups = GroupService(db, caches)
    memory = MemoryService(db, bot_cfg.memory)
    short_term = ShortTermContextService(db, bot_cfg.context)
    prompts = PromptBuilder(bot_cfg.identity, bot_cfg.personality)

    router = ModelRouter(bot_cfg, plans_cfg, settings)
    fake_provider = FakeProvider(name="fake")
    router.register("fake", fake_provider)

    ai = AIService(router, prompts, settings, bot_cfg, sessionmaker=db)
    admin = AdminService(db, caches, settings, quota_service=quota, memory_service=memory)
    metrics = MetricsService(db)
    triggers = TriggerDetector(bot_cfg.identity, bot_cfg.triggers)

    from app.services.container import Container

    c = Container(
        settings=settings,
        bot_cfg=bot_cfg,
        plans_cfg=plans_cfg,
        engine=None,
        sessionmaker=db,
        caches=caches,
        plans=plan_service,
        quota=quota,
        rate_limiter=RateLimiter(),
        users=users,
        groups=groups,
        memory=memory,
        short_term=short_term,
        ai=ai,
        admin=admin,
        metrics=metrics,
        prompts=prompts,
        triggers=triggers,
    )
    c.fake_provider = fake_provider  # type: ignore[attr-defined]

    from app.scheduler.service import SchedulerService
    from app.tools.scheduled_tasks import ManageScheduledTasksTool
    scheduler = SchedulerService(db, c)
    c.scheduler = scheduler
    c.tools.register(ManageScheduledTasksTool(scheduler))

    return c
