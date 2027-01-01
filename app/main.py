"""کسمگز (cosmagz) — application entry point.

Responsibilities:
- fail fast on invalid configuration,
- apply database migrations only when explicitly opted in
  (``AUTO_MIGRATE=1``); migrations are a deployment step, not a startup
  side-effect (docs/POSTGRES_MIGRATION_RUNBOOK.md),
- wire the DI container and dispatcher,
- run polling with graceful shutdown.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

from app.utils.logging_setup import get_logger  # noqa: E402


async def run_migrations(settings) -> None:
    # Explicit deployment step: only opt in with AUTO_MIGRATE=1.
    # check_setup.py and tests call this directly; set AUTO_MIGRATE=1 there
    # when you want a fresh DB schema.
    auto = os.environ.get("AUTO_MIGRATE", "").strip().lower() in ("1", "true", "yes")
    if not auto:
        return
    from alembic import command
    from alembic.config import Config

    ini_path = PROJECT_ROOT / "alembic.ini"
    if not ini_path.exists():
        raise FileNotFoundError(f"alembic.ini not found at {ini_path}")

    def _upgrade() -> None:
        # Runs in a worker thread: alembic's async env.py calls asyncio.run(),
        # which is illegal inside our already-running loop.
        cfg = Config(str(ini_path))
        cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", settings.database_url)
        command.upgrade(cfg, "head")

    await asyncio.to_thread(_upgrade)


async def run() -> None:
    from app.bot.loader import build_bot, build_dispatcher, register_error_handler, setup_bot_commands
    from app.services.container import Container
    from app.utils.logging_setup import get_logger, setup_logging

    from app.config.settings import get_settings

    try:
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001 — startup must fail fast & readable
        print(
            "[کسمگز] پیکربندی نامعتبر است — فایل .env را بررسی کنید:\n"
            f"  {exc}",
            file=sys.stderr,
        )
        raise SystemExit(2) from exc

    from app.utils.storage import resolve_storage

    # Portable storage resolution FIRST (log_dir may be rewritten), keeping
    # everything in-project when the filesystem allows Python writes and
    # degrading gracefully — with an admin alert — when a filter like
    # OneDrive's blocks them.
    layout = resolve_storage(settings)
    settings.database_url = layout.db_url
    settings.log_dir = layout.log_dir

    setup_logging(
        level=settings.log_level,
        log_dir=settings.log_dir,
        secrets=settings.secret_values,
    )
    logger = get_logger("app.main")
    logger.info("starting کسمگز (cosmagz)", extra={"database": settings.database_url.split("://")[0]})

    if settings.admin_telegram_id is None:
        logger.warning(
            "ADMIN_TELEGRAM_ID is not configured — admin commands will be denied"
        )

    container = Container.build(settings)
    notifier = container.notifier

    if layout.degraded:
        logger.warning("storage degraded: %s -> %s", layout.reason, settings.log_dir)
        if notifier is not None:
            await notifier.notify(
                f"پوشه‌ی پروژه برای پایتون فقط‌خواندنی است؛ داده‌ها به "
                f"{settings.log_dir} منتقل شد.\n{layout.reason}\n"
                "برای رفع: python.exe را در Windows Security → Ransomware protection "
                "مجاز کنید یا پروژه را از OneDrive خارج کنید.",
                category="storage",
                force=True,
            )

    bot = None
    health_task: asyncio.Task | None = None
    web_runner = None
    try:
        await run_migrations(settings)
        setup_logging(
            level=settings.log_level,
            log_dir=settings.log_dir,
            secrets=settings.secret_values,
        )

        port = _health_port()
        if port > 0:
            if settings.web_ui_enabled:
                from app.web.server import start_web_server

                web_runner = await start_web_server(container, port)
                logger.info("web chat UI listening on :%d", port)
            else:
                health_task = asyncio.create_task(_serve_health(port))
                logger.info("health endpoint listening on :%d", port)

        bot = build_bot(container)
        container.runtime.bot = bot
        me = await _connect_with_retry(bot, settings, notifier)
        container.runtime.bot_id = me.id
        container.runtime.bot_username = me.username
        container.triggers.add_bot_username(me.username or "")

        dispatcher = build_dispatcher(container)
        register_error_handler(dispatcher)
        await setup_bot_commands(bot, container)

        container.start_retention_loop()
        container.start_scheduler_loop()

        logger.info(
            "polling started",
            extra={"bot_username": container.runtime.bot_username},
        )
        # aiogram 3.32+: on SIGTERM (Render restarts/redeploys) wait briefly for
        # in-flight updates instead of dropping them mid-handler.
        await dispatcher.start_polling(bot, tasks_shutdown_timeout=10.0)
    except Exception as exc:
        logger.critical("fatal startup/runtime failure", exc_info=True)
        if notifier is not None:
            await notifier.notify_exception(exc, category="fatal", context="bot runtime")
        raise
    finally:
        if web_runner is not None:
            await web_runner.cleanup()
        if health_task is not None:
            health_task.cancel()
            try:
                await health_task
            except asyncio.CancelledError:
                pass
        await container.aclose()
        if bot is not None:
            await bot.session.close()
        logger.info("shutdown complete")


async def _connect_with_retry(bot, settings, notifier=None):
    """Wait for Telegram connectivity instead of crashing on filtered networks.

    TELEGRAM_CONNECT_RETRIES (default 60) x 5s = up to 5 minutes of patience;
    once polling starts, aiogram handles transient reconnects itself.
    """
    from aiogram.exceptions import TelegramNetworkError

    retries = int(os.environ.get("TELEGRAM_CONNECT_RETRIES", "60"))
    delay = float(os.environ.get("TELEGRAM_CONNECT_DELAY", "5"))
    logger = get_logger("app.main")
    for attempt in range(1, retries + 1):
        try:
            return await bot.get_me()
        except TelegramNetworkError as exc:
            if attempt >= retries:
                if notifier is not None:
                    await notifier.notify_exception(
                        exc,
                        category="telegram-unreachable",
                        context=f"after {retries} attempts — check network/TELEGRAM_PROXY_URL",
                        force=True,
                    )
                raise
            logger.warning(
                "telegram unreachable (%s/%s) — retrying in %ss",
                attempt, retries, delay,
                extra={"error": str(exc)[:160]},
            )
            await asyncio.sleep(delay)
    raise RuntimeError("unreachable")  # pragma: no cover


async def _serve_health(port: int) -> None:
    """Minimal HTTP endpoint so Render Web Services see an open port.

    A polling bot never receives inbound traffic; Render requires a bound
    port for Web Service deploys, so we answer every request with 200.
    Started only when PORT/HEALTH_PORT is set (Render sets PORT).
    """

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.read(2048)
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                b"Content-Length: 2\r\nConnection: close\r\n\r\nok"
            )
            await writer.drain()
        except Exception:  # noqa: BLE001 — health probe must never crash the bot
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "0.0.0.0", port)
    async with server:
        await server.serve_forever()


def _health_port() -> int:
    raw = os.environ.get("HEALTH_PORT") or os.environ.get("PORT") or ""
    try:
        return int(raw)
    except ValueError:
        return 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()