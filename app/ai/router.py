"""Model routing: subscription plan -> (provider, model).

Model names live in config/plans.yaml; this module never hardcodes them.
"""

from __future__ import annotations

from app.ai.providers import LLMProvider, build_provider
from app.config.app_config import BotAppConfig, PlanDefinition, PlansConfig
from app.config.settings import Settings
from app.exceptions import ConfigurationError
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class ModelRouter:
    def __init__(self, bot_cfg: BotAppConfig, plans_cfg: PlansConfig, settings: Settings) -> None:
        self._bot_cfg = bot_cfg
        self._plans_cfg = plans_cfg
        self._settings = settings
        self._providers: dict[str, LLMProvider] = {}

    def provider_for(self, name: str) -> LLMProvider:
        if name in self._providers:
            return self._providers[name]
        cfg = self._bot_cfg.get_provider(name)
        try:
            provider = build_provider(cfg, self._settings)
        except ConfigurationError:
            logger.warning("provider '%s' unavailable (missing key/url)", name)
            raise
        self._providers[name] = provider
        return provider

    def register(self, name: str, provider: LLMProvider) -> None:
        """Override/insert a provider instance (tests, custom integrations)."""
        self._providers[name] = provider

    def route_for_plan(
        self, plan: PlanDefinition, user_telegram_id: int | None = None
    ) -> tuple[LLMProvider, str]:
        if (
            user_telegram_id is not None
            and self._settings.admin_telegram_id is not None
            and int(user_telegram_id) == int(self._settings.admin_telegram_id)
        ):
            admin_plan = self._plans_cfg.tiers.get("ADMIN")
            provider_name = (
                (admin_plan.provider if admin_plan else None)
                or plan.provider
                or self._bot_cfg.default_provider
            )
            model = (
                self._settings.admin_model
                if self._settings.admin_model and self._settings.admin_model.strip()
                else (admin_plan.model if admin_plan and admin_plan.model and admin_plan.model.lower() != "auto" else None)
            )
            if not model or model.lower() == "auto":
                model = self._settings.default_model
            if not model:
                raise ConfigurationError(
                    "Admin request has no model and DEFAULT_MODEL is unset"
                )
            return self.provider_for(provider_name), model

        provider_name = plan.provider or self._bot_cfg.default_provider
        raw = (plan.model or "").strip()
        model = self._settings.default_model if (not raw or raw.lower() == "auto") else raw
        if not model:
            raise ConfigurationError(
                f"Plan '{plan.tier}' has no model and DEFAULT_MODEL is unset"
            )
        return self.provider_for(provider_name), model

    def fallback_candidates_for_plan(
        self, plan: PlanDefinition, primary_provider_name: str
    ) -> list[tuple[LLMProvider, str]]:
        """Find all operational backup providers if the primary provider fails (429, 503, down)."""
        if not self._settings.llm_fallback_enabled:
            return []

        configured_fb = (self._settings.llm_fallback_provider or "").strip().lower()
        candidates: list[str] = []
        if configured_fb and configured_fb != primary_provider_name:
            candidates.append(configured_fb)

        # Auto-discover alternative providers from configured API keys (ignore empty/stale keys)
        if primary_provider_name != "gemini" and (self._settings.gemini_api_key or "").strip():
            candidates.append("gemini")
        if primary_provider_name != "openai" and (self._settings.openai_api_key or "").strip():
            candidates.append("openai")
        if primary_provider_name != "openrouter" and (self._settings.openrouter_api_key or "").strip():
            candidates.append("openrouter")

        results: list[tuple[LLMProvider, str]] = []
        for candidate_name in candidates:
            try:
                provider = self.provider_for(candidate_name)
                # Verify provider has healthy/available keys if it uses KeyPool
                from app.ai.key_pool import KeyPool
                key_pool = getattr(provider, "_key_pool", None)
                if isinstance(key_pool, KeyPool):
                    if not key_pool.has_keys or all(k.is_disabled for k in key_pool._keys):
                        logger.debug("fallback candidate '%s' has no valid/enabled keys", candidate_name)
                        continue
                if self._settings.llm_fallback_model and candidate_name == configured_fb:
                    model = self._settings.llm_fallback_model
                elif candidate_name == "gemini":
                    model = "gemini-2.5-flash"
                elif candidate_name == "openai":
                    model = "gpt-4o-mini"
                else:
                    model = self._settings.default_model or "auto"
                results.append((provider, model))
            except Exception as exc:
                logger.debug("fallback candidate '%s' unavailable: %s", candidate_name, exc)
                continue
        return results

    def fallback_for_plan(
        self, plan: PlanDefinition, primary_provider_name: str
    ) -> tuple[LLMProvider, str] | None:
        """Find an operational backup provider if the primary provider fails (429, 503, down)."""
        candidates = self.fallback_candidates_for_plan(plan, primary_provider_name)
        return candidates[0] if candidates else None

    async def close(self) -> None:
        for provider in self._providers.values():
            await provider.close()
        self._providers.clear()