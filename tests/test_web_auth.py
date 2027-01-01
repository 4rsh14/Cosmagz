"""Telegram Login Widget verification and session token primitives."""

from __future__ import annotations

import hashlib
import hmac
import time

import pytest

from app.web.auth import (
    hash_session_token,
    new_csrf_token,
    new_session_token,
    verify_telegram_login,
)

BOT_TOKEN = "123456:test-token-not-real"


def make_login_payload(bot_token: str = BOT_TOKEN, **overrides) -> dict:
    """Build a correctly signed Login Widget payload like Telegram sends."""
    data = {
        "id": "42",
        "first_name": "Arshia",
        "last_name": "Dev",
        "username": "arshia",
        "auth_date": str(int(time.time())),
    }
    data.update(overrides)
    data = {k: v for k, v in data.items() if v is not None}
    data_check_string = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    secret_key = hashlib.sha256(bot_token.encode()).digest()
    data["hash"] = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    return data


def test_valid_payload_accepted():
    payload = make_login_payload()
    user = verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400)
    assert user is not None
    assert user.id == 42
    assert user.first_name == "Arshia"
    assert user.username == "arshia"


def test_tampered_field_rejected():
    payload = make_login_payload()
    payload["username"] = "attacker"
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_added_field_rejected():
    payload = make_login_payload()
    payload["photo_url"] = "https://evil.example/x.png"
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_wrong_bot_token_rejected():
    payload = make_login_payload()
    assert verify_telegram_login(
        payload, "999999:other-token", max_age_seconds=86400
    ) is None


def test_missing_hash_rejected():
    payload = make_login_payload()
    payload.pop("hash")
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_stale_auth_date_rejected():
    old = str(int(time.time()) - 90000)
    payload = make_login_payload(auth_date=old)
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_future_auth_date_within_skew_accepted_beyond_rejected():
    near_future = str(int(time.time()) + 60)
    payload = make_login_payload(auth_date=near_future)
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is not None

    far_future = str(int(time.time()) + 3600)
    payload = make_login_payload(auth_date=far_future)
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_missing_id_rejected():
    payload = make_login_payload(id=None)
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_non_numeric_id_rejected():
    payload = make_login_payload(id="abc")
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_missing_auth_date_rejected():
    payload = make_login_payload(auth_date=None)
    assert verify_telegram_login(payload, BOT_TOKEN, max_age_seconds=86400) is None


def test_empty_bot_token_rejected():
    payload = make_login_payload()
    assert verify_telegram_login(payload, "", max_age_seconds=86400) is None


def test_session_tokens_are_random_and_hash_is_sha256():
    a, b = new_session_token(), new_session_token()
    assert a != b
    assert len(hash_session_token(a)) == 64
    assert hash_session_token(a) != hash_session_token(b)
    assert new_csrf_token() != new_csrf_token()


def test_cookie_secure_uses_forwarded_host():
    from types import SimpleNamespace

    from app.web.auth import cookie_secure

    def req(host, forwarded=None):
        headers = {"X-Forwarded-Host": forwarded} if forwarded else {}
        return SimpleNamespace(url=SimpleNamespace(host=host), headers=headers)

    # Behind Render's proxy the URL host is the bound interface…
    assert cookie_secure(req("0.0.0.0", forwarded="cosmagz-bot2.onrender.com")) is True
    # …but local development over plain HTTP must not set Secure.
    assert cookie_secure(req("127.0.0.1")) is False
    assert cookie_secure(req("localhost")) is False
    assert cookie_secure(req("0.0.0.0")) is True
    # Port in the Host header is ignored.
    assert cookie_secure(req("0.0.0.0", forwarded="localhost:8080")) is False
