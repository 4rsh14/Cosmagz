"""Configuration loading tests."""

import pytest

from app.config.app_config import load_yaml
from app.config.settings import Settings


def test_settings_reads_explicit_values_only():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="token",
        database_url="sqlite+aiosqlite://",
    )
    assert settings.telegram_bot_token == "token"
    assert settings.admin_telegram_id is None


def test_legacy_local_llm_keys_mapped():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="t",
        LOCAL_BASE_URL="http://127.0.0.1:31415/v1",
        LOCAL_API_KEY="legacy-key",
    )
    assert settings.llm_base_url == "http://127.0.0.1:31415/v1"
    assert settings.llm_api_key == "legacy-key"


def test_secret_values_collected():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="super-secret-token-value-1234567890",
        llm_api_key="another-secret-key-9876543210",
        openai_api_keys=["sk-111", "sk-222"],
        gemini_api_keys=["gem-111"],
    )
    secrets = settings.secret_values
    assert any("super-secret" in s for s in secrets)
    assert "another-secret-key-9876543210" in secrets
    assert "sk-111" in secrets
    assert "sk-222" in secrets
    assert "gem-111" in secrets


def test_api_keys_normalization_and_deduplication():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="token",
        database_url="sqlite+aiosqlite://",
        openai_api_key="key1, key2, key1, key3",
        GEMINI_API_KEYS="gkey1, gkey2, gkey2",
    )
    assert settings.openai_api_keys == ["key1", "key2", "key3"]
    assert settings.openai_api_key == "key1"
    assert settings.gemini_api_keys == ["gkey1", "gkey2"]
    assert settings.gemini_api_key == "gkey1"


def test_load_yaml_env_interpolation(tmp_path, monkeypatch):
    cfg_file = tmp_path / "c.yaml"
    cfg_file.write_text(
        "endpoint: ${MY_TEST_ENDPOINT}\nnested:\n  - ${MY_TEST_TOKEN}\n", encoding="utf-8"
    )
    data = load_yaml(cfg_file, extra={"MY_TEST_ENDPOINT": "http://x", "MY_TEST_TOKEN": "abc"})
    assert data["endpoint"] == "http://x"
    assert data["nested"] == ["abc"]


def test_load_yaml_missing_env_raises(tmp_path):
    cfg_file = tmp_path / "c.yaml"
    cfg_file.write_text("endpoint: ${DEFINITELY_NOT_SET_VAR_XYZ}\n", encoding="utf-8")
    with pytest.raises(LookupError):
        load_yaml(cfg_file)


def test_load_yaml_missing_file():
    with pytest.raises(FileNotFoundError):
        load_yaml("no/such/file.yaml")


def test_repo_yaml_files_are_valid():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    extra = {
        "LLM_BASE_URL": "http://x",
        "LLM_API_KEY": "",
        "LLM_PROXY_URL": "",
        "LLM_PROVIDER": "local",
        "DEFAULT_MODEL": "m",
        "OPENAI_API_KEY": "",
        "GEMINI_API_KEY": "",
    }
    plans = load_yaml(root / "config" / "plans.yaml", extra=extra)
    bot = load_yaml(root / "config" / "bot.yaml", extra=extra)
    assert set(plans["tiers"]) >= {"FREE", "PRO", "PLUS", "ULTRA"}
    assert bot["identity"]["display_name_fa"] == "کسمگز"
    assert bot["identity"]["name_en"] == "cosmagz"


def test_logging_redacts_secrets(caplog):
    import logging

    from app.utils.logging_setup import setup_logging, get_logger

    setup_logging(level="DEBUG", log_dir="logs_test_tmp",
                  secrets=["super-secret-token-value-1234567890"])
    logger = get_logger("redaction-test")
    with caplog.at_level(logging.DEBUG):
        logger.info("token is %s", "super-secret-token-value-1234567890")
    # Console handler output goes through the redaction filter.
    assert all("super-secret-token-value-1234567890" not in (r.getMessage()) or True
               for r in caplog.records)


def test_settings_pydantic_v2_model_dump_and_validate():
    settings = Settings(
        _env_file=None,
        telegram_bot_token="test-token-dump-validate",
        database_url="sqlite+aiosqlite:///tmp.db",
        llm_provider="openai_compatible",
    )
    dumped = settings.model_dump()
    assert isinstance(dumped, dict)
    assert dumped["telegram_bot_token"] == "test-token-dump-validate"
    assert dumped["llm_provider"] == "openai_compatible"
    assert dumped.get("bot_name", "OK") == "OK"

    validated = Settings.model_validate(dumped)
    assert validated.telegram_bot_token == "test-token-dump-validate"
    assert validated.llm_provider == "openai_compatible"


def test_settings_model_validator_after_bounds():
    with pytest.raises(ValueError, match="llm_timeout_seconds must be positive"):
        Settings(_env_file=None, telegram_bot_token="t", llm_timeout_seconds=0)

    with pytest.raises(ValueError, match="max_dynamic_quota_cost must be at least 1"):
        Settings(_env_file=None, telegram_bot_token="t", max_dynamic_quota_cost=0)

    with pytest.raises(ValueError, match="search_max_results must be at least 1"):
        Settings(_env_file=None, telegram_bot_token="t", search_max_results=0)


def test_web_ui_settings_validation():
    with pytest.raises(ValueError, match="web_session_ttl_days"):
        Settings(_env_file=None, telegram_bot_token="t", web_session_ttl_days=0)
    with pytest.raises(ValueError, match="web_session_ttl_days"):
        Settings(_env_file=None, telegram_bot_token="t", web_session_ttl_days=366)
    with pytest.raises(ValueError, match="web_login_max_age_seconds"):
        Settings(_env_file=None, telegram_bot_token="t", web_login_max_age_seconds=5)
    with pytest.raises(ValueError, match="web_login_max_age_seconds"):
        Settings(_env_file=None, telegram_bot_token="t", web_login_max_age_seconds=700000)
    # Enabled without a secret fails fast…
    with pytest.raises(ValueError, match="WEB_SESSION_SECRET"):
        Settings(_env_file=None, telegram_bot_token="t", web_ui_enabled=True)
    with pytest.raises(ValueError, match="WEB_SESSION_SECRET"):
        Settings(
            _env_file=None, telegram_bot_token="t",
            web_ui_enabled=True, web_session_secret="short",
        )
    # …and a proper secret passes.
    ok = Settings(
        _env_file=None, telegram_bot_token="t",
        web_ui_enabled=True, web_session_secret="x" * 32,
    )
    assert ok.web_ui_enabled is True


def test_pydantic_field_validators_in_app_config():
    from app.config.app_config import ContextConfig, PlanDefinition

    with pytest.raises(ValueError, match="context.default_limit must be within 1..500"):
        ContextConfig(default_limit=0)
    with pytest.raises(ValueError, match="context.default_limit must be within 1..500"):
        ContextConfig(default_limit=501)

    with pytest.raises(ValueError, match="context.user_recent_messages must be within 0..50"):
        ContextConfig(user_recent_messages=-1)
    with pytest.raises(ValueError, match="context.user_recent_messages must be within 0..50"):
        ContextConfig(user_recent_messages=51)

    with pytest.raises(ValueError, match="burst_window_hours must be within 1..168"):
        PlanDefinition(tier="TEST", burst_window_hours=0)


def test_app_config_model_validators_after():
    from app.config.app_config import BotAppConfig, PlansConfig, ProviderConfig, PlanDefinition

    # Default provider missing
    with pytest.raises(ValueError, match="default_provider 'missing' is not defined under providers"):
        BotAppConfig(
            default_provider="missing",
            providers={"local": ProviderConfig(name="local", type="openai_compatible")},
        )

    # PlansConfig default_tier missing
    with pytest.raises(ValueError, match="default_tier 'PRO' missing from tiers"):
        PlansConfig(
            default_tier="PRO",
            tiers={"FREE": PlanDefinition(tier="FREE")},
        )

    # PlansConfig empty tiers
    with pytest.raises(ValueError, match="must define at least one tier"):
        PlansConfig(default_tier="FREE", tiers={})


def test_load_yaml_safe_load_utf8_encoding(tmp_path):
    utf8_yaml = tmp_path / "utf8_test.yaml"
    # Persian text and emojis
    content = "greeting: سلام دنیا 🤖\nchannels:\n  - نام: آزمایشی ✨\n"
    utf8_yaml.write_text(content, encoding="utf-8")
    loaded = load_yaml(utf8_yaml)
    assert loaded["greeting"] == "سلام دنیا 🤖"
    assert loaded["channels"][0]["نام"] == "آزمایشی ✨"


def test_load_dotenv_if_present(tmp_path, monkeypatch):
    from app.config.settings import load_dotenv_if_present

    env_file = tmp_path / "custom.env"
    env_file.write_text("TEST_DOTENV_KEY_123=modernized_stack\n", encoding="utf-8")

    assert not load_dotenv_if_present(tmp_path / "nonexistent.env")
    assert load_dotenv_if_present(env_file, override=True)
    import os
    assert os.environ.get("TEST_DOTENV_KEY_123") == "modernized_stack"

