"""Web server routes via aiohttp's in-process TestServer."""

from __future__ import annotations

import hashlib
import hmac
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.web.auth import SESSION_COOKIE_NAME
from app.web.server import create_web_app


@pytest.fixture()
async def client(container):
    test_server = TestServer(create_web_app(container))
    async with TestClient(test_server) as c:
        yield c


def signed_login_query(settings, **overrides) -> dict:
    data = {
        "id": "333333333",
        "first_name": "وب",
        "username": "webuser",
        "auth_date": str(int(time.time())),
    }
    data.update(overrides)
    data_check_string = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    secret = hashlib.sha256(settings.telegram_bot_token.encode()).digest()
    data["hash"] = hmac.new(secret, data_check_string.encode(), hashlib.sha256).hexdigest()
    return data


async def test_health_ok(client):
    resp = await client.get("/health")
    assert resp.status == 200
    assert await resp.text() == "ok"


async def test_index_page_renders(client):
    resp = await client.get("/")
    assert resp.status == 200
    html = await resp.text()
    assert "کسمگز" in html
    assert 'src="/static/app.js"' in html


async def test_static_assets_served(client):
    for path in ("/static/app.css", "/static/app.js"):
        resp = await client.get(path)
        assert resp.status == 200, path


async def test_api_me_requires_cookie(client):
    resp = await client.get("/api/me")
    assert resp.status == 401
    body = await resp.json()
    assert body["error"] == "unauthorized"


async def test_login_flow_sets_cookie_and_me_works(client, container):
    query = signed_login_query(container.settings)
    resp = await client.get("/auth/telegram", params=query, allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"] == "/"
    cookies = resp.cookies
    session_cookie = cookies[SESSION_COOKIE_NAME]
    assert session_cookie["httponly"] is True
    assert session_cookie["samesite"] == "Lax"

    me = await client.get("/api/me")
    assert me.status == 200
    body = await me.json()
    assert body["user"]["id"] == 333333333
    assert body["csrf"]


async def test_login_rejects_bad_hash(client, container):
    query = signed_login_query(container.settings)
    query["hash"] = "0" * 64
    resp = await client.get("/auth/telegram", params=query, allow_redirects=False)
    assert resp.status == 403


async def test_post_requires_csrf(client, container):
    query = signed_login_query(container.settings)
    await client.get("/auth/telegram", params=query, allow_redirects=False)
    resp = await client.post("/api/messages", json={"text": "سلام"})
    assert resp.status == 403
