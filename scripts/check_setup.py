"""Verify configuration, database migrations and container wiring
without contacting Telegram. Useful behind filtered networks and in CI.

Usage:
    python scripts/check_setup.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")


async def main() -> int:
    from app.config.app_config import load_bot_app_config, load_plans_config
    from app.config.settings import get_settings

    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] Configuration invalid:\n  {exc}")
        return 2
    print("[OK]   Settings loaded")

    from app.utils.storage import resolve_storage

    layout = resolve_storage(settings)
    settings.database_url = layout.db_url
    settings.log_dir = layout.log_dir

    setup_logging(settings)
    print("[OK]   Logging initialised (secrets redacted)")

    if layout.degraded:
        print(f"[WARN] Storage degraded: {layout.reason}")
        print(f"       DB/logs at: {settings.database_url}")

    bot_cfg = load_bot_app_config(settings)
    plans_cfg = load_plans_config(settings)
    identity = bot_cfg.identity
    print(f"[OK]   Bot config: {identity.name_en} / {identity.display_name_fa} "
          f"| providers={list(bot_cfg.providers)} | triggers={identity.trigger_names}")

    tiers = ", ".join(
        f"{tier}(monthly={plan.monthly_message_limit}, model={plan.model})"
        for tier, plan in plans_cfg.tiers.items()
    )
    print(f"[OK]   Plans: {tiers}")

    from app.main import run_migrations

    await run_migrations(settings)
    print("[OK]   Database migrations applied")

    from app.database.base import make_async_engine
    from app.services.container import Container

    engine = make_async_engine(settings.database_url)
    try:
        container = Container.build(settings, engine=engine)
        # Test provider initialization (validates active / default provider)
        try:
            active_provider = settings.llm_provider
            container.ai._router.provider_for(active_provider)
            print(f"[OK]   Active LLM provider '{active_provider}' initialized successfully")
        except Exception as p_err:
            print(f"[FAIL] LLM provider initialization error: {p_err}")
            return 3
        async with engine.connect() as conn:
            pass
        admin_note = (
            f"admin={settings.admin_telegram_id}"
            if settings.admin_telegram_id is not None
            else "ADMIN NOT CONFIGURED"
        )
        notifier_status = "notifier=enabled" if (settings.admin_telegram_id and settings.admin_error_notifications) else "notifier=disabled"
        proxy_info = f"tg_proxy={'yes' if settings.telegram_proxy_url else 'no'}, llm_proxy={'yes' if settings.llm_proxy_url else 'no'}"
        print(f"[OK]   Container wired ({admin_note}; {notifier_status}; {proxy_info})")
    finally:
        await engine.dispose()
    print("[DONE] Setup is valid. Start the bot with: run.bat")
    return 0


def setup_logging(settings) -> None:
    from app.utils.logging_setup import setup_logging as _setup

    _setup(level=settings.log_level, log_dir=settings.log_dir,
           secrets=settings.secret_values)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))