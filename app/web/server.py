"""aiohttp application factory for the web chat UI.

Routes
------
GET  /health            liveness probe (replaces the bare ``ok`` stub)
GET  /                  chat page (server-rendered bot username)
GET  /static/<path>     CSS/JS assets
GET  /auth/telegram     Login Widget redirect target
GET  /api/me            profile + CSRF token + quota snapshot
GET  /api/conversations conversation list
GET  /api/messages      recent history
POST /api/messages      send a message through the bot pipeline
POST /api/logout        revoke the session
"""

from __future__ import annotations

from pathlib import Path

from aiohttp import web

from app.utils.logging_setup import get_logger
from app.web import auth as web_auth
from app.web import chat_api

logger = get_logger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"
CONTAINER_KEY = web.AppKey("container", object)


def _wrap(container, handler):
    async def view(request: web.Request) -> web.StreamResponse:
        return await handler(container, request)

    return view


def create_web_app(container) -> web.Application:
    app = web.Application(client_max_size=64 * 1024)
    app[CONTAINER_KEY] = container

    # Plain functions so aiohttp's own error middleware returns JSON for
    # HTTPException raised by handlers (401/403/429/500).
    app.router.add_get("/health", lambda _request: web.Response(text="ok"))
    app.router.add_get(
        "/auth/telegram", _wrap(container, web_auth.handle_telegram_login)
    )
    app.router.add_get("/api/me", _wrap(container, chat_api.handle_me))
    app.router.add_get(
        "/api/conversations", _wrap(container, chat_api.handle_conversations)
    )
    app.router.add_get("/api/messages", _wrap(container, chat_api.handle_messages))
    app.router.add_post("/api/messages", _wrap(container, chat_api.handle_send_message))
    app.router.add_post("/api/logout", _wrap(container, chat_api.handle_logout_json))

    if STATIC_DIR.is_dir():
        app.router.add_static("/static", STATIC_DIR, name="static")

    async def index(_request: web.Request) -> web.StreamResponse:
        html = INDEX_HTML.read_text(encoding="utf-8")
        bot_username = getattr(container.runtime, "bot_username", None) or ""
        html = html.replace("{{BOT_USERNAME}}", bot_username)
        return web.Response(text=html, content_type="text/html")

    app.router.add_get("/", index)
    return app


async def start_web_server(container, port: int) -> web.AppRunner:
    """Bind 0.0.0.0:port and return the runner (caller stops it)."""
    runner = web.AppRunner(create_web_app(container), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner


__all__ = ["create_web_app", "start_web_server"]
