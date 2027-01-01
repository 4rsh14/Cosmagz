"""YAML-backed business configuration: providers, identity, personality,
triggers, context, memory and subscription plans.

Loaded once at startup and validated into typed pydantic models so the rest
of the application never parses YAML or scatters conditionals over tiers.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from app.config.settings import Settings

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _resolve_env_vars(node: object, extra: dict[str, str] | None = None) -> object:
    """Recursively replace ${VAR} placeholders.

    Lookup order: explicit ``extra`` mapping (from Settings; may be empty
    string) -> OS environ. Unknown variables raise LookupError.
    """
    extra = extra or {}

    def _lookup(var: str) -> str | None:
        if var in extra:
            return extra[var]
        return os.environ.get(var)

    if isinstance(node, dict):
        return {k: _resolve_env_vars(v, extra) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve_env_vars(v, extra) for v in node]
    if isinstance(node, str):
        def _sub(match: re.Match[str]) -> str:
            var = match.group(1)
            value = _lookup(var)
            if value is None:
                raise LookupError(
                    f"Environment variable '{var}' referenced in YAML config is not set"
                )
            return value

        return _ENV_PATTERN.sub(_sub, node)
    return node


def load_yaml(path: str | Path, extra: dict[str, str] | None = None) -> dict:
    """Safely load YAML configuration with UTF-8 encoding and environment interpolation."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {file_path}")
    with file_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if raw is None:
        raw = {}
    resolved = _resolve_env_vars(raw, extra)
    if not isinstance(resolved, dict):
        raise ValueError(f"Invalid configuration structure in {file_path}")
    return resolved


# ---------------------------------------------------------------------------
# Typed models
# ---------------------------------------------------------------------------


class ProviderConfig(BaseModel):
    name: str
    type: Literal["openai_compatible", "gemini"]
    base_url: str | None = None
    api_key_env: str | None = None
    api_key: str | None = None  # resolved from Settings at load time
    api_keys: list[str] = Field(default_factory=list)  # resolved from Settings at load time
    proxy_url: str | None = None

    def resolve_api_keys(self) -> list[str]:
        if self.api_keys:
            return list(self.api_keys)
        if self.api_key:
            return [self.api_key]
        if self.api_key_env:
            raw = os.environ.get(self.api_key_env)
            if raw:
                return [k.strip() for k in raw.split(",") if k.strip()]
        return []

    def resolve_api_key(self) -> str | None:
        keys = self.resolve_api_keys()
        return keys[0] if keys else None


class IdentityConfig(BaseModel):
    name_en: str = "cosmagz"
    display_name_fa: str = "کسمگز"
    developer_en: str = "Arshia (github.com/4rsh14)"
    developer_fa: str = "عرشیا (github.com/4rsh14)"
    extra_trigger_names: list[str] = Field(default_factory=list)

    @property
    def trigger_names(self) -> list[str]:
        names = [self.name_en, self.display_name_fa, *self.extra_trigger_names]
        seen: set[str] = set()
        unique = []
        for name in names:
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                unique.append(name)
        return unique


class PersonalityConfig(BaseModel):
    tone: Literal["friendly", "neutral", "formal", "rude", "nerd", "funny", "sarcastic", "serious"] = "friendly"
    humor: Literal["none", "low", "medium", "high"] = "medium"
    formality: Literal["casual", "polite", "formal"] = "casual"
    response_length: Literal["concise", "balanced", "detailed"] = "concise"
    language_mode: Literal["auto", "fa", "en"] = "auto"
    emoji_usage: Literal["default", "none", "low", "high", "abundant"] = "default"
    custom_style_instructions: str = ""
    extra_system_prompt: str = ""


class TriggersConfig(BaseModel):
    mention_names: bool = True
    reply_to_bot: bool = True
    commands: list[str] = Field(default_factory=lambda: ["ask"])
    private_chat_always: bool = True


class ContextConfig(BaseModel):
    default_limit: int = 50
    hard_cap: int = 200
    char_budget: int = 18000
    reply_chain_depth: int = 3
    user_recent_messages: int = 5
    max_memory_results: int = 8
    max_context_tokens: int = 4000

    @field_validator("default_limit")
    @classmethod
    def _sane_default(cls, v: int) -> int:
        if not (1 <= v <= 500):
            raise ValueError("context.default_limit must be within 1..500")
        return v

    @field_validator("user_recent_messages")
    @classmethod
    def _sane_user_recent(cls, v: int) -> int:
        if not (0 <= v <= 50):
            raise ValueError("context.user_recent_messages must be within 0..50")
        return v


class MemoryConfig(BaseModel):
    retrieval_top_k: int = 8
    min_importance: float = 0.15
    extraction_enabled: bool = True
    similarity_merge_threshold: float = 0.82


class RetentionConfig(BaseModel):
    prune_interval_seconds: int = 120
    keep_recent_messages: int = 150


class LimitsConfig(BaseModel):
    telegram_message_length: int = 4000
    llm_retries_on_timeout: int = 1


class SocialConfig(BaseModel):
    greet_new_members: bool = True
    farewell_members: bool = False


class GroupsConfig(BaseModel):
    require_admin_approval: bool = False


class BotAppConfig(BaseModel):
    providers: dict[str, ProviderConfig]
    default_provider: str = "local"
    identity: IdentityConfig = Field(default_factory=IdentityConfig)
    personality: PersonalityConfig = Field(default_factory=PersonalityConfig)
    triggers: TriggersConfig = Field(default_factory=TriggersConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    social: SocialConfig = Field(default_factory=SocialConfig)
    groups: GroupsConfig = Field(default_factory=GroupsConfig)

    @model_validator(mode="after")
    def _validate_providers(self) -> "BotAppConfig":
        if self.default_provider not in self.providers:
            raise ValueError(
                f"default_provider '{self.default_provider}' is not defined under providers"
            )
        return self

    def get_provider(self, name: str) -> ProviderConfig:
        try:
            return self.providers[name]
        except KeyError as exc:
            raise KeyError(f"Unknown AI provider '{name}'") from exc


class RateLimitConfig(BaseModel):
    per_second: int | None = 1
    per_minute: int | None = None


class PlanDefinition(BaseModel):
    tier: str
    display_name: str = ""
    monthly_message_limit: int | None = None
    daily_message_limit: int | None = None
    # Rolling-window style limits:
    #   burst = N requests per burst_window_hours (aligned UTC blocks)
    #   weekly = N requests per ISO week (resets Monday 00:00 UTC)
    burst_message_limit: int | None = None
    burst_window_hours: int = 5
    weekly_message_limit: int | None = None
    max_context_messages: int = 50
    max_memory_items: int = 100
    max_input_tokens: int = 4000
    max_output_tokens: int = 1000
    provider: str | None = None          # falls back to default_provider
    model: str | None = None             # falls back to Settings.default_model
    priority: int = 0
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    enabled_features: list[str] = Field(default_factory=list)

    @field_validator("burst_window_hours")
    @classmethod
    def _sane_window(cls, v: int) -> int:
        if not (1 <= v <= 168):
            raise ValueError("burst_window_hours must be within 1..168")
        return v

    def has_feature(self, feature: str) -> bool:
        return feature in self.enabled_features


class PlansConfig(BaseModel):
    default_tier: str = "FREE"
    tiers: dict[str, PlanDefinition]

    @model_validator(mode="after")
    def _validate_tiers(self) -> "PlansConfig":
        if not self.tiers:
            raise ValueError("plans.yaml must define at least one tier")
        if self.default_tier not in self.tiers:
            raise ValueError(
                f"default_tier '{self.default_tier}' missing from tiers "
                f"({', '.join(sorted(self.tiers))})"
            )
        return self

    def get_plan(self, tier: str) -> PlanDefinition:
        plan = self.tiers.get(tier.upper())
        if plan is None:
            from app.exceptions import PlanNotFoundError

            raise PlanNotFoundError(f"Unknown subscription tier: {tier}")
        return plan


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------


def _settings_env(settings: Settings) -> dict[str, str]:
    """Values from Settings that YAML placeholders may reference."""
    dump = settings.model_dump()
    return {
        "LLM_BASE_URL": dump.get("llm_base_url") or "",
        "LLM_API_KEY": dump.get("llm_api_key") or "",
        "LLM_PROXY_URL": dump.get("llm_proxy_url") or "",
        "LLM_PROVIDER": dump.get("llm_provider") or "local",
        "DEFAULT_MODEL": dump.get("default_model") or "",
        "OPENAI_API_KEY": dump.get("openai_api_key") or "",
        "GEMINI_API_KEY": dump.get("gemini_api_key") or "",
    }


def _settings_keys(settings: Settings) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}

    def _add_keys(keys_list: list[str] | None, single_key: str | None, *env_names: str):
        keys = list(keys_list) if keys_list else ([single_key] if single_key else [])
        for env_name in env_names:
            mapping[env_name] = keys

    _add_keys(settings.llm_api_keys, settings.llm_api_key, "LLM_API_KEY", "LLM_API_KEYS")
    _add_keys(settings.openai_api_keys, settings.openai_api_key, "OPENAI_API_KEY", "OPENAI_API_KEYS")
    _add_keys(settings.gemini_api_keys, settings.gemini_api_key, "GEMINI_API_KEY", "GEMINI_API_KEYS")
    _add_keys(settings.openrouter_api_keys, settings.openrouter_api_key, "OPENROUTER_API_KEY", "OPENROUTER_API_KEYS")
    _add_keys(settings.groq_api_keys, settings.groq_api_key, "GROQ_API_KEY", "GROQ_API_KEYS")
    return mapping


def load_bot_app_config(settings: Settings) -> BotAppConfig:
    data = load_yaml(settings.bot_config_file, extra=_settings_env(settings))
    providers_raw = data.get("providers", {})
    key_map = _settings_keys(settings)
    providers: dict[str, ProviderConfig] = {}
    for name, spec in providers_raw.items():
        provider = ProviderConfig.model_validate({"name": name, **spec})
        env_name = provider.api_key_env
        if not provider.api_keys and env_name and key_map.get(env_name):
            provider.api_keys = key_map[env_name]
        if provider.api_key is None and provider.api_keys:
            provider.api_key = provider.api_keys[0]
        elif provider.api_key is None and env_name and key_map.get(env_name):
            provider.api_key = key_map[env_name][0] if key_map[env_name] else None
        providers[name] = provider
    data["providers"] = providers
    config = BotAppConfig.model_validate(data)
    # Environment fallbacks for identity (§32: BOT_NAME_EN / BOT_NAME_FA).
    for fallback_name in (settings.bot_name_en, settings.bot_name_fa):
        if fallback_name and fallback_name.casefold() not in {
            n.casefold() for n in config.identity.trigger_names
        }:
            config.identity.extra_trigger_names.append(fallback_name)
    return config


def load_plans_config(settings: Settings) -> PlansConfig:
    data = load_yaml(settings.plans_file, extra=_settings_env(settings))
    tier_model_map = {
        "FREE": settings.free_model,
        "PRO": settings.pro_model,
        "PLUS": settings.plus_model,
        "ULTRA": settings.ultra_model,
        "ADMIN": settings.admin_model,
    }
    tiers_raw = data.get("tiers", {})
    tiers: dict[str, PlanDefinition] = {}
    for name, spec in tiers_raw.items():
        tier_upper = name.upper()
        tier_def = PlanDefinition.model_validate({"tier": tier_upper, **spec})
        override_model = tier_model_map.get(tier_upper)
        effective_override = (
            override_model.strip()
            if (override_model and override_model.strip())
            else (settings.default_model.strip() if settings.default_model and settings.default_model.strip() else None)
        )
        if effective_override:
            tier_def.model = effective_override
        tiers[tier_upper] = tier_def
    data["tiers"] = tiers
    data["default_tier"] = str(data.get("default_tier", "FREE")).upper()
    plans = PlansConfig.model_validate(data)
    return plans
