"""Tests for ModelRouter model resolution."""

import pytest

from app.ai.router import ModelRouter
from app.config.app_config import BotAppConfig, PlanDefinition, PlansConfig, ProviderConfig, IdentityConfig, PersonalityConfig, TriggersConfig, ContextConfig, MemoryConfig, RetentionConfig, LimitsConfig, RateLimitConfig
from app.config.settings import Settings
from tests.helpers import FakeProvider


def _make_bot_cfg():
    return BotAppConfig(
        providers={
            "local": ProviderConfig(name="local", type="openai_compatible", base_url="http://127.0.0.1:31415/v1", api_key="k"),
            "openai": ProviderConfig(name="openai", type="openai_compatible", base_url="https://api.openai.com/v1", api_key="k"),
        },
        default_provider="local",
        identity=IdentityConfig(name_en="cosmagz", display_name_fa="کسمگز"),
        personality=PersonalityConfig(),
        triggers=TriggersConfig(),
        context=ContextConfig(),
        memory=MemoryConfig(),
        retention=RetentionConfig(),
        limits=LimitsConfig(),
    )


def test_router_resolves_auto_model_to_default():
    bot_cfg = _make_bot_cfg()
    plans_cfg = PlansConfig(
        default_tier="FREE",
        tiers={
            "FREE": PlanDefinition(
                tier="FREE",
                display_name="Free",
                provider="local",
                model="auto",
                rate_limit=RateLimitConfig(per_second=1, per_minute=5),
            )
        },
    )
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        default_model="gpt-4o-mini",
        _env_file=None,
    )
    router = ModelRouter(bot_cfg, plans_cfg, settings)
    router.register("local", FakeProvider())

    plan = plans_cfg.tiers["FREE"]
    provider, model = router.route_for_plan(plan)
    assert model == "gpt-4o-mini"


def test_router_preserves_explicit_model():
    bot_cfg = _make_bot_cfg()
    plans_cfg = PlansConfig(
        default_tier="ULTRA",
        tiers={
            "ULTRA": PlanDefinition(
                tier="ULTRA",
                display_name="Ultra",
                provider="openai",
                model="gpt-4o",
                rate_limit=RateLimitConfig(per_second=5, per_minute=60),
            )
        },
    )
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        default_model="gpt-4o-mini",
        _env_file=None,
    )
    router = ModelRouter(bot_cfg, plans_cfg, settings)
    router.register("openai", FakeProvider())

    plan = plans_cfg.tiers["ULTRA"]
    provider, model = router.route_for_plan(plan)
    assert model == "gpt-4o"

def test_router_routes_admin_user_to_admin_model():
    bot_cfg = _make_bot_cfg()
    plans_cfg = PlansConfig(
        default_tier="FREE",
        tiers={
            "FREE": PlanDefinition(
                tier="FREE",
                display_name="Free",
                provider="local",
                model="gpt-4o-mini",
                rate_limit=RateLimitConfig(per_second=1, per_minute=5),
            ),
            "ADMIN": PlanDefinition(
                tier="ADMIN",
                display_name="Admin",
                provider="openai",
                model="gpt-4o",
                rate_limit=RateLimitConfig(per_second=10, per_minute=120),
            ),
        },
    )
    settings = Settings(
        telegram_bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
        admin_telegram_id=999888777,
        admin_model="claude-3-5-sonnet",
        default_model="gpt-4o-mini",
        _env_file=None,
    )
    router = ModelRouter(bot_cfg, plans_cfg, settings)
    router.register("local", FakeProvider(name="local"))
    router.register("openai", FakeProvider(name="openai"))

    free_plan = plans_cfg.tiers["FREE"]
    # Normal user gets normal plan model
    provider, model = router.route_for_plan(free_plan, user_telegram_id=12345)
    assert model == "gpt-4o-mini"

    # Admin user gets ADMIN_MODEL
    provider, model = router.route_for_plan(free_plan, user_telegram_id=999888777)
    assert model == "claude-3-5-sonnet"


def test_load_plans_config_applies_tier_model_env_overrides(tmp_path):
    from app.config.app_config import load_plans_config
    plans_yaml_path = tmp_path / "plans.yaml"
    plans_yaml_path.write_text(
        """
default_tier: FREE
tiers:
  FREE:
    display_name: "Free"
    provider: local
    model: auto
  PRO:
    display_name: "Pro"
    provider: local
    model: auto
  ADMIN:
    display_name: "Admin"
    provider: local
    model: auto
""",
        encoding="utf-8",
    )
    settings = Settings(
        telegram_bot_token="123456:ABC",
        plans_file=plans_yaml_path,
        free_model="custom-free-model",
        pro_model="custom-pro-model",
        admin_model="custom-admin-model",
        _env_file=None,
    )
    plans_cfg = load_plans_config(settings)
    assert plans_cfg.tiers["FREE"].model == "custom-free-model"
    assert plans_cfg.tiers["PRO"].model == "custom-pro-model"
    assert plans_cfg.tiers["ADMIN"].model == "custom-admin-model"



def test_load_plans_config_tier_model_falls_back_to_default_model(tmp_path):
    from app.config.app_config import load_plans_config
    plans_yaml_path = tmp_path / "plans.yaml"
    plans_yaml_path.write_text(
        """
default_tier: FREE
tiers:
  FREE:
    display_name: "Free"
    provider: local
    model: auto
  PRO:
    display_name: "Pro"
    provider: local
    model: auto
  ADMIN:
    display_name: "Admin"
    provider: local
    model: auto
""",
        encoding="utf-8",
    )
    settings = Settings(
        telegram_bot_token="123456:ABC",
        plans_file=plans_yaml_path,
        default_model="fallback-model",
        free_model=None,
        pro_model="",
        admin_model="custom-admin-model",
        _env_file=None,
    )
    plans_cfg = load_plans_config(settings)
    assert plans_cfg.tiers["FREE"].model == "fallback-model"
    assert plans_cfg.tiers["PRO"].model == "fallback-model"
    assert plans_cfg.tiers["ADMIN"].model == "custom-admin-model"
