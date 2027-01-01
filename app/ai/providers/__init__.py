"""Provider factory + registry."""

from __future__ import annotations

from app.ai.providers.base import (
    ChatMessage,
    GenerationResult,
    GenerateOptions,
    LLMProvider,
)
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.openai_compatible import OpenAICompatibleProvider
from app.config.app_config import ProviderConfig
from app.config.settings import Settings
from app.exceptions import ConfigurationError


def build_provider(cfg: ProviderConfig, settings: Settings) -> LLMProvider:
    proxy = cfg.proxy_url or settings.llm_proxy_url
    cooldown = getattr(settings, "llm_key_cooldown_seconds", 60.0)
    keys = cfg.resolve_api_keys()

    if cfg.type == "openai_compatible":
        if not cfg.base_url:
            raise ConfigurationError(
                f"Provider '{cfg.name}' (openai_compatible) requires base_url"
            )
        return OpenAICompatibleProvider(
            name=cfg.name,
            base_url=cfg.base_url,
            api_keys=keys,
            cooldown_seconds=cooldown,
            timeout_seconds=settings.llm_timeout_seconds,
            proxy_url=proxy,
        )
    if cfg.type == "gemini":
        if not keys:
            raise ConfigurationError(
                f"Provider '{cfg.name}' (gemini) requires its API key "
                f"via env var '{cfg.api_key_env or 'GEMINI_API_KEY'}'"
            )
        return GeminiProvider(
            name=cfg.name,
            api_keys=keys,
            cooldown_seconds=cooldown,
            base_url=cfg.base_url or "https://generativelanguage.googleapis.com/v1beta",
            timeout_seconds=settings.llm_timeout_seconds,
            proxy_url=proxy,
        )
    raise ConfigurationError(f"Unknown provider type: {cfg.type}")


__all__ = [
    "ChatMessage",
    "GenerateOptions",
    "GenerationResult",
    "GeminiProvider",
    "LLMProvider",
    "OpenAICompatibleProvider",
    "build_provider",
]
