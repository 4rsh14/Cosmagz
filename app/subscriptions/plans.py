"""Plan resolution service — thin typed accessor over PlansConfig."""

from __future__ import annotations

from app.config.app_config import PlanDefinition, PlansConfig


class PlanService:
    # Legacy tiers that no longer exist in plans.yaml but may still be stored
    # on user rows; they resolve to the top consumer tier instead.
    _TIER_ALIASES = {"ADMIN": "ULTRA"}

    def __init__(self, plans_cfg: PlansConfig) -> None:
        self._cfg = plans_cfg

    def resolve(self, tier: str | None) -> PlanDefinition:
        """Resolve a tier name; unknown/None falls back to the default tier."""
        if tier:
            name = tier.strip().upper()
            name = self._TIER_ALIASES.get(name, name)
            if name in self._cfg.tiers:
                return self._cfg.tiers[name]
            return self._cfg.get_plan(self._cfg.default_tier)
        return self._cfg.get_plan(self._cfg.default_tier)

    def default_plan(self) -> PlanDefinition:
        return self._cfg.get_plan(self._cfg.default_tier)

    @property
    def all_tiers(self) -> list[str]:
        return list(self._cfg.tiers.keys())

    def is_valid_tier(self, tier: str) -> bool:
        name = self._TIER_ALIASES.get(tier.strip().upper(), tier.strip().upper())
        return name in self._cfg.tiers
