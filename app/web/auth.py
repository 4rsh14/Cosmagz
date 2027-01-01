"""Web chat authentication: Telegram Login Widget verification, opaque
session cookies, CSRF, and the login/logout HTTP handlers.

The widget algorithm (https://core.telegram.org/widgets/login#checking-authorization)
is intentionally different from Mini App ``initData``:
    secret_key = SHA256(bot_token)
    data_check_string = "\\n".join(sorted "key=value" pairs, except hash)
    expected = HMAC_SHA256(data_check_string, secret_key)
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Mapping

from aiohttp import web
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config.app_config import RateLimitConfig
from app.database.base import session_scope, utcnow
from app.database.models import User, UserStatus, WebSession
from app.database.repositories.bundle import Repositories
from app.exceptions import RateLimitExceededError
from app.subscriptions.ratelimit import RateLimiter
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

SESSION_COOKIE_NAME = "cw_session"

# Clock-skew tolerance for a login payload dated in the future.
_FUTURE_SKEW_SECONDS = 300

_LOGIN_RATE = RateLimitConfig(per_second=None, per_minute=10)


# ---------------------------------------------------------------------------
# Pure primitives (no I/O)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TelegramLoginUser:
    id: int
    first_name: str | None = None
    last_name: str | None = None
    username: str | None = None
    photo_url: str | None = None
    auth_date: int = 0


def _data_check_string(fields: Mapping[str, str]) -> str:
    return "\n".join(f"{key}={fields[key]}" for key in sorted(fields))


def verify_telegram_login(
    data: Mapping[str, object],
    bot_token: str,
    *,
    max_age_seconds: int,
    now: float | None = None,
) -> TelegramLoginUser | None:
    """Return the verified login user, or None when the payload is invalid.

    Every received field except ``hash`` takes part in the HMAC, exactly as
    Telegram computes it, so fields cannot be added, removed or changed.
    """
    if not bot_token:
        return None
    received_hash = data.get("hash")
    if not isinstance(received_hash, str) or not received_hash:
        return None

    fields: dict[str, str] = {}
    for key, value in data.items():
        if key == "hash" or value is None:
            continue
        fields[str(key)] = str(value)

    data_check_string = _data_check_string(fields)
    secret_key = hashlib.sha256(bot_token.encode()).digest()
    expected = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, received_hash.lower()):
        return None

    try:
        user_id = int(fields.get("id", ""))
    except (TypeError, ValueError):
        return None
    if user_id <= 0:
        return None

    try:
        auth_date = int(fields.get("auth_date", ""))
    except (TypeError, ValueError):
        return None
    moment = time.time() if now is None else now
    age = moment - auth_date
    if age > max_age_seconds or age < -_FUTURE_SKEW_SECONDS:
        return None

    return TelegramLoginUser(
        id=user_id,
        first_name=fields.get("first_name"),
        last_name=fields.get("last_name"),
        username=fields.get("username"),
        photo_url=fields.get("photo_url"),
        auth_date=auth_date,
    )


def new_session_token() -> str:
    """256-bit opaque session token (handed to the browser once)."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """SHA-256 hex digest persisted in the DB (never the raw token)."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------------------
# Cookie helpers
# ---------------------------------------------------------------------------


def cookie_secure(request: web.Request) -> bool:
    """Secure cookie everywhere except plain-HTTP local development.

    Behind a proxy (Render) the request URL host is the bound interface
    (0.0.0.0), so the forwarded Host header is authoritative.
    """
    headers = getattr(request, "headers", None) or {}
    forwarded = (headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
    url = getattr(request, "url", None)
    url_host = getattr(url, "host", None) or ""
    host = (forwarded or url_host).lower().split(":")[0]
    return host not in {"", "localhost", "127.0.0.1", "::1"}


def set_session_cookie(
    response: web.Response, token: str, max_age: int, *, secure: bool
) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="Lax",
        path="/",
    )


def clear_session_cookie(response: web.Response, *, secure: bool) -> None:
    response.del_cookie(SESSION_COOKIE_NAME, path="/")
    # Some clients only drop a cookie when an expired one is echoed back.
    response.set_cookie(
        SESSION_COOKIE_NAME,
        "",
        max_age=0,
        expires="Thu, 01 Jan 1970 00:00:00 GMT",
        httponly=True,
        secure=secure,
        samesite="Lax",
        path="/",
    )


# ---------------------------------------------------------------------------
# Session resolution / CSRF
# ---------------------------------------------------------------------------


async def resolve_session(
    container, request: web.Request
) -> tuple[User, WebSession] | None:
    """Read the cookie, validate the server-side session, refresh last_seen."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    async with session_scope(container.sessionmaker) as session:
        repos = Repositories(session)
        row = await repos.web_sessions.get_by_hash(hash_session_token(token))
        if row is None:
            return None
        if row.expires_at <= utcnow():
            await repos.web_sessions.delete(row.id)
            return None
        user = await repos.users.get_by_id(row.user_id)
        if user is None:
            await repos.web_sessions.delete(row.id)
            return None
        await repos.web_sessions.touch(row.id)
    return user, row


def csrf_valid(session_row: WebSession, request: web.Request) -> bool:
    given = request.headers.get("X-CSRF-Token", "")
    if not given:
        return False
    return hmac.compare_digest(given, session_row.csrf_token)


def json_error(status: int, body: dict) -> web.HTTPException:
    """Build an HTTPException whose body is JSON (handlers can ``raise`` it)."""
    import json

    classes: dict[int, type[web.HTTPException]] = {
        400: web.HTTPBadRequest,
        401: web.HTTPUnauthorized,
        403: web.HTTPForbidden,
        404: web.HTTPNotFound,
        429: web.HTTPTooManyRequests,
        502: web.HTTPBadGateway,
        500: web.HTTPInternalServerError,
    }
    cls = classes.get(status, web.HTTPInternalServerError)
    return cls(text=json.dumps(body, ensure_ascii=False), content_type="application/json")


# ---------------------------------------------------------------------------
# Login rate limiting (per client IP, separate from per-user chat limits)
# ---------------------------------------------------------------------------


def _login_limiter(container) -> RateLimiter:
    limiter = getattr(container, "_web_login_limiter", None)
    if limiter is None:
        limiter = RateLimiter()
        container._web_login_limiter = limiter
    return limiter


def _client_key(request: web.Request) -> int:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    ip = forwarded or request.remote or "unknown"
    return int.from_bytes(hashlib.sha256(ip.encode()).digest()[:8], "big") % (2**31)


# ---------------------------------------------------------------------------
# HTTP handlers
# ---------------------------------------------------------------------------


async def handle_telegram_login(container, request: web.Request) -> web.Response:
    """Login Widget redirect target: verify HMAC, create session, set cookie."""
    settings = container.settings
    try:
        _login_limiter(container).acquire(_client_key(request), _LOGIN_RATE)
    except RateLimitExceededError:
        return web.Response(status=429, text="Too many login attempts. Try again shortly.")

    login_user = verify_telegram_login(
        dict(request.query),
        settings.telegram_bot_token,
        max_age_seconds=settings.web_login_max_age_seconds,
    )
    if login_user is None:
        logger.warning("telegram login rejected", extra={"remote": request.remote})
        return web.Response(status=403, text="Login verification failed.")

    user, _created = await container.users.ensure_user(
        login_user.id,
        username=login_user.username,
        first_name=login_user.first_name,
        last_name=login_user.last_name,
    )
    if user.status in (UserStatus.BANNED.value, UserStatus.DISABLED.value):
        return web.Response(status=403, text="Access to this account is restricted.")

    token = new_session_token()
    csrf = new_csrf_token()
    ttl = timedelta(days=settings.web_session_ttl_days)
    async with session_scope(container.sessionmaker) as session:
        await Repositories(session).web_sessions.create(
            user_id=user.id,
            token_hash=hash_session_token(token),
            csrf_token=csrf,
            expires_at=utcnow() + ttl,
            user_agent=request.headers.get("User-Agent"),
        )

    logger.info("web login succeeded", extra={"user_telegram_id": user.telegram_user_id})
    response = web.HTTPFound("/")
    set_session_cookie(
        response, token, int(ttl.total_seconds()), secure=cookie_secure(request)
    )
    return response


__all__ = [
    "SESSION_COOKIE_NAME",
    "TelegramLoginUser",
    "clear_session_cookie",
    "cookie_secure",
    "csrf_valid",
    "handle_telegram_login",
    "hash_session_token",
    "json_error",
    "new_csrf_token",
    "new_session_token",
    "resolve_session",
    "set_session_cookie",
    "verify_telegram_login",
]
