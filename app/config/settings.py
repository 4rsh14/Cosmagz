"""Environment-driven deployment configuration (secrets & infrastructure).

Business rules (plans, personality, triggers, context sizes) live in the YAML
files under ``config/`` — see :mod:`app.config.app_config`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import find_dotenv, load_dotenv
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def load_dotenv_if_present(dotenv_path: str | Path = ".env", *, override: bool = False) -> bool:
    """Load environment variables from a .env file using python-dotenv 1.2+ cleanly.

    Returns True if the file was found and loaded, False otherwise.
    """
    path = Path(dotenv_path)
    if not path.is_file():
        found = find_dotenv(str(dotenv_path), usecwd=True)
        if not found:
            return False
        path = Path(found)
    return bool(load_dotenv(dotenv_path=path, override=override, encoding="utf-8"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Telegram ---
    telegram_bot_token: str
    admin_telegram_id: int | None = None
    # Optional HTTPS/SOCKS5 proxy for networks where api.telegram.org is
    # unreachable directly, e.g. socks5://127.0.0.1:1080 or http://proxy:8080
    telegram_proxy_url: str | None = None

    # --- Database ---
    database_url: str = "sqlite+aiosqlite:///./data/cosmagz.db"
    # PostgreSQL pool (one long-running bot process). Total app connections
    # per process = db_pool_size + db_max_overflow (default 5). Multiply by
    # the number of bot processes and keep well under provider caps
    # (Supabase Nano: 60 direct connections, 200 pooler clients).
    db_pool_size: int = 3
    db_max_overflow: int = 2
    db_pool_timeout: float = 30.0
    db_pool_recycle: int = 300
    db_pool_pre_ping: bool = True
    # asyncpg prepared-statement cache. None = SQLAlchemy default (100),
    # except auto-forced to 0 on transaction-pooler ports (6543).
    db_statement_cache_size: int | None = None
    # disable | require | verify-full (see app.database.base.make_async_engine)
    db_ssl_mode: str | None = None
    db_ssl_rootcert: str | None = None
    # --- Retention / storage control (Supabase Free 500 MB DB quota) ---
    request_log_retention_days: int = 14
    scheduled_task_retention_days: int = 90
    retention_batch_size: int = 500
    database_size_limit_mb: int = 500
    backup_stale_after_hours: int = 26

    # --- LLM ---
    llm_provider: str = "local"
    default_model: str | None = None
    free_model: str | None = None
    pro_model: str | None = None
    plus_model: str | None = None
    ultra_model: str | None = None
    admin_model: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_api_keys: list[str] | None = None
    llm_proxy_url: str | None = None
    openai_api_key: str | None = None
    openai_api_keys: list[str] | None = None
    gemini_api_key: str | None = None
    gemini_api_keys: list[str] | None = None
    openrouter_api_key: str | None = None
    openrouter_api_keys: list[str] | None = None
    groq_api_key: str | None = None
    groq_api_keys: list[str] | None = None
    llm_timeout_seconds: float = 120.0
    llm_max_retries: int = 1
    llm_key_cooldown_seconds: float = 60.0
    llm_fallback_enabled: bool = True
    llm_fallback_provider: str | None = None
    llm_fallback_model: str | None = None
    max_dynamic_quota_cost: int = 8

    # --- Image Generation ---
    cloudflare_account_id: str | None = None
    cloudflare_api_token: str | None = None
    huggingface_api_token: str | None = None
    image_generation_provider: str = "auto"  # auto | cloudflare | huggingface | pollinations

    # --- Identity fallbacks (config/bot.yaml takes precedence for display) ---
    bot_name_en: str = "cosmagz"
    bot_name_fa: str = "کسمگز"

    # --- Business config files ---
    plans_file: Path = Path("config/plans.yaml")
    bot_config_file: Path = Path("config/bot.yaml")

    # --- Logging ---
    log_level: str = "INFO"
    log_dir: Path = Path("logs")

    # --- Storage / reliability ---------------------------------------------
    # auto   = fall back to OS app-data dir when the project folder is
    #          read-only for Python (e.g. OneDrive protection)
    # strict = never write outside the project folder; fail instead
    storage_mode: str = "auto"
    # Send operational alerts (fatal errors, provider failures) to the admin
    admin_error_notifications: bool = True

    # --- Search Engine ---
    search_backend_primary: str = "duckduckgo"
    search_backend_fallback: str = "none"
    searxng_base_url: str | None = None
    searxng_categories: str = "general"
    tavily_api_key: str | None = None
    tinyfish_api_key: str | None = None
    search_ttl_seconds: float = 1800.0
    search_max_results: int = 7
    search_rate_limit_per_minute: int = 30

    # --- Web Fetch & Content Extraction ---
    web_fetch_timeout_seconds: float = 25.0
    web_fetch_max_chars: int = 8000
    web_fetch_ttl_seconds: float = 3600.0

    # --- Lightpanda Headless Browser ---
    lightpanda_enabled: bool = False
    lightpanda_cli_path: str = "lightpanda"
    lightpanda_cdp_url: str | None = None
    lightpanda_timeout_seconds: float = 20.0
    lightpanda_use_wsl_on_windows: bool = False

    # --- Telegram Delivery & Formatting ---
    enable_markdown_v2: bool = True

    # --- Web chat UI (Telegram Login Widget) ---
    web_ui_enabled: bool = False
    # Signs nothing that outlives the process by itself, but is required in
    # production so a random per-boot fallback can never happen silently.
    web_session_secret: str | None = None
    web_session_ttl_days: int = 30
    # Canonical public origin, e.g. https://your-app.onrender.com
    web_public_base_url: str | None = None
    # Reject Telegram login payloads older than this (replay protection).
    web_login_max_age_seconds: int = 86400

    # --- Speech-to-Text (Transcription) ---
    stt_enabled: bool = True
    stt_provider: str = "openai_compatible"
    stt_base_url: str | None = None
    stt_api_key: str | None = None
    stt_model: str = "whisper-1"
    stt_timeout_seconds: float = 45.0
    stt_max_file_size_mb: float = 20.0

    @field_validator("admin_telegram_id", mode="before")
    @classmethod
    def _blank_admin_id_is_none(cls, value: object) -> object:
        """An empty ADMIN_TELEGRAM_ID= line means 'not configured'."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_local_llm_keys(cls, data: Any) -> Any:
        """Map legacy LOCAL_BASE_URL / LOCAL_API_KEY to the generic LLM keys."""
        if isinstance(data, dict):
            if data.get("llm_base_url") is None and data.get("LOCAL_BASE_URL"):
                data["llm_base_url"] = data["LOCAL_BASE_URL"]
            if data.get("llm_api_key") is None and data.get("LOCAL_API_KEY"):
                data["llm_api_key"] = data["LOCAL_API_KEY"]
        return data

    @model_validator(mode="before")
    @classmethod
    def _normalize_api_keys(cls, data: Any) -> Any:
        """Normalize singular and plural API keys, supporting comma-separated strings.

        Deduplicates keys while preserving order and sets both singular (first key)
        and plural (all keys) on the settings model.
        """
        if not isinstance(data, dict):
            return data

        key_fields = [
            ("llm_api_key", "llm_api_keys", ["LLM_API_KEY", "LLM_API_KEYS"]),
            ("openai_api_key", "openai_api_keys", ["OPENAI_API_KEY", "OPENAI_API_KEYS"]),
            ("gemini_api_key", "gemini_api_keys", ["GEMINI_API_KEY", "GEMINI_API_KEYS"]),
            ("openrouter_api_key", "openrouter_api_keys", ["OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"]),
            ("groq_api_key", "groq_api_keys", ["GROQ_API_KEY", "GROQ_API_KEYS"]),
        ]

        for singular_name, plural_name, env_aliases in key_fields:
            # Collect from all possible aliases in data
            raw_vals: list[str] = []

            # Check plural in data
            if plural_name in data and data[plural_name] is not None:
                val = data[plural_name]
                if isinstance(val, list):
                    raw_vals.extend(str(item) for item in val)
                elif isinstance(val, str):
                    raw_vals.extend(val.split(","))

            # Check singular in data
            if singular_name in data and data[singular_name] is not None:
                val = data[singular_name]
                if isinstance(val, list):
                    raw_vals.extend(str(item) for item in val)
                elif isinstance(val, str):
                    raw_vals.extend(val.split(","))

            # Check uppercase env aliases if present
            for env_alias in env_aliases:
                if env_alias in data and data[env_alias] is not None:
                    val = data[env_alias]
                    if isinstance(val, list):
                        raw_vals.extend(str(item) for item in val)
                    elif isinstance(val, str):
                        raw_vals.extend(val.split(","))

            parsed: list[str] = []
            for item in raw_vals:
                cleaned = item.strip()
                if cleaned:
                    parsed.append(cleaned)

            # Deduplicate while preserving order
            seen: set[str] = set()
            deduped: list[str] = []
            for k in parsed:
                if k not in seen:
                    seen.add(k)
                    deduped.append(k)

            if deduped:
                data[plural_name] = deduped
                data[singular_name] = deduped[0]
            else:
                if plural_name not in data or data[plural_name] is None:
                    data[plural_name] = None
                if singular_name not in data or data[singular_name] is None:
                    data[singular_name] = None

        return data

    @model_validator(mode="after")
    def _validate_settings(self) -> "Settings":
        """Post-validation checks for numeric bounds and configuration integrity."""
        if self.llm_timeout_seconds <= 0:
            raise ValueError("llm_timeout_seconds must be positive")
        if self.max_dynamic_quota_cost < 1:
            raise ValueError("max_dynamic_quota_cost must be at least 1")
        if not (7 <= self.request_log_retention_days <= 30):
            raise ValueError("request_log_retention_days must be within 7..30")
        if self.scheduled_task_retention_days < 1:
            raise ValueError("scheduled_task_retention_days must be at least 1")
        if self.retention_batch_size < 1:
            raise ValueError("retention_batch_size must be at least 1")
        if self.database_size_limit_mb < 1:
            raise ValueError("database_size_limit_mb must be at least 1")
        if self.db_pool_size < 1 or self.db_max_overflow < 0:
            raise ValueError("db_pool_size must be >= 1 and db_max_overflow >= 0")
        if self.db_pool_timeout <= 0 or self.db_pool_recycle < 0:
            raise ValueError("db_pool_timeout must be > 0 and db_pool_recycle >= 0")
        if self.db_statement_cache_size is not None and self.db_statement_cache_size < 0:
            raise ValueError("db_statement_cache_size must be >= 0")
        if self.db_ssl_mode is not None and self.db_ssl_mode.strip().lower() not in (
            "disable",
            "require",
            "verify-full",
        ):
            raise ValueError("db_ssl_mode must be disable | require | verify-full")
        if self.search_max_results < 1:
            raise ValueError("search_max_results must be at least 1")
        if not (1 <= self.web_session_ttl_days <= 365):
            raise ValueError("web_session_ttl_days must be within 1..365")
        if not (60 <= self.web_login_max_age_seconds <= 604800):
            raise ValueError("web_login_max_age_seconds must be within 60..604800")
        if self.web_ui_enabled:
            secret = (self.web_session_secret or "").strip()
            if len(secret) < 16:
                raise ValueError(
                    "WEB_SESSION_SECRET (>=16 chars) is required when WEB_UI_ENABLED=1"
                )
        return self

    @property
    def secret_values(self) -> list[str]:
        """Values that must never appear in logs."""
        candidates: list[str] = [self.telegram_bot_token]

        for key_list in (
            self.llm_api_keys,
            self.openai_api_keys,
            self.gemini_api_keys,
            self.openrouter_api_keys,
            self.groq_api_keys,
        ):
            if key_list:
                candidates.extend(key_list)

        for single_key in (
            self.llm_api_key,
            self.openai_api_key,
            self.gemini_api_key,
            self.openrouter_api_key,
            self.groq_api_key,
            self.cloudflare_api_token,
            self.huggingface_api_token,
        ):
            if single_key:
                candidates.append(single_key)

        # Deduplicate candidates while keeping order
        seen: set[str] = set()
        secrets: list[str] = []
        for c in candidates:
            if c and c not in seen:
                seen.add(c)
                secrets.append(c)
        return secrets


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
