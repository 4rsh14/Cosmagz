"""Subscription plan tests: FREE / PRO / PLUS / ULTRA."""

import pytest

from app.config.app_config import PlanDefinition, PlansConfig
from app.exceptions import PlanNotFoundError
from app.subscriptions.plans import PlanService
from tests.conftest import make_plans


def test_all_four_tiers_exist():
    plans = make_plans()
    for tier in ("FREE", "PRO", "PLUS", "ULTRA"):
        assert tier in plans.tiers


def test_tier_limits_are_distinct_and_growing():
    plans = make_plans()
    free = plans.get_plan("FREE")
    ultra = plans.get_plan("ULTRA")
    assert (ultra.max_context_messages or 0) >= (free.max_context_messages or 0)
    assert (ultra.max_memory_items) >= (free.max_memory_items)
    assert (ultra.max_input_tokens) >= (free.max_input_tokens)
    assert (ultra.max_output_tokens) >= (free.max_output_tokens)


def test_burst_and_weekly_limits_match_spec_defaults():
    from app.config.app_config import load_plans_config
    from app.config.settings import Settings

    settings = Settings(
        _env_file=None,
        telegram_bot_token="1:t",
        database_url="sqlite+aiosqlite://",
        llm_provider="local",
        default_model="m",
    )
    real = load_plans_config(settings)
    # FREE 30 per 5h / 100 per day / 300 per week; PRO 100 per 5h & 700/week; PLUS 250 & 1050/week; ULTRA 500 per 5h.
    assert real.get_plan("FREE").daily_message_limit == 100
    assert real.get_plan("FREE").weekly_message_limit == 300
    assert real.get_plan("FREE").burst_message_limit == 30
    assert real.get_plan("PRO").burst_message_limit == 100
    assert real.get_plan("PRO").weekly_message_limit == 700
    assert real.get_plan("PLUS").burst_message_limit == 250
    assert real.get_plan("PLUS").weekly_message_limit == 1050
    assert real.get_plan("ULTRA").burst_message_limit == 500
    assert real.get_plan("ULTRA").weekly_message_limit is None


def test_admin_tier_removed_and_aliases_to_ultra():
    from app.config.app_config import load_plans_config
    from app.config.settings import Settings

    settings = Settings(
        _env_file=None,
        telegram_bot_token="1:t",
        database_url="sqlite+aiosqlite://",
        llm_provider="local",
        default_model="m",
    )
    real = load_plans_config(settings)
    assert "ADMIN" not in real.tiers
    service = PlanService(real)
    resolved = service.resolve("ADMIN")
    assert resolved.tier == "ULTRA"
    assert service.is_valid_tier("admin")


def test_resolve_fallback_to_default_tier():
    service = PlanService(make_plans())
    assert service.resolve(None).tier == "FREE"
    assert service.resolve("GARBAGE").tier == "FREE"


def test_unknown_tier_raises_from_direct_lookup():
    with pytest.raises(PlanNotFoundError):
        make_plans().get_plan("DIAMOND")


def test_is_valid_tier():
    service = PlanService(make_plans())
    assert service.is_valid_tier("pro")
    assert not service.is_valid_tier("diamond")


def test_feature_flags():
    plans = make_plans()
    free = plans.get_plan("FREE")
    ultra = plans.get_plan("ULTRA")
    assert free.has_feature("chat")
    assert not free.has_feature("premium_models")
    assert ultra.has_feature("premium_models")


def test_rate_limit_config_present_per_plan():
    plans = make_plans()
    for tier in plans.tiers.values():
        rl = tier.rate_limit
        assert rl.per_second is None or rl.per_second > 0
        assert rl.per_minute is None or rl.per_minute > 0


def test_invalid_plans_rejected():
    with pytest.raises(Exception):
        PlansConfig(default_tier="GOLD", tiers={})
    with pytest.raises(Exception):
        PlansConfig(default_tier="GOLD", tiers={"FREE": PlanDefinition(tier="FREE")})


def test_priority_ordering():
    plans = make_plans()
    p = plans.get_plan
    assert p("ULTRA").priority > p("PRO").priority > p("FREE").priority
