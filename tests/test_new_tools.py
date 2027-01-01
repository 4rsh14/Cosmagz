"""Tests for newly implemented tools:
1. admin_bash_execute (Terminal Access & Strict Security)
2. check_host_status (Fast Network/Ping Check)
3. record_suggestion (Feature Request & Ideas Logger)
4. save_user_memory (Long-term User Memory Setter)
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.tools.admin_bash import AdminBashExecuteTool
from app.tools.base import ToolRegistry
from app.tools.host_status import CheckHostStatusTool
from app.tools.suggestions import RecordSuggestionTool
from app.tools.user_memory import SaveUserMemoryTool


# ---------------------------------------------------------------------------
# 1. admin_bash_execute tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_admin_bash_unauthorized_access():
    tool = AdminBashExecuteTool(admin_telegram_id=999999)

    # Calling with wrong user ID
    res = await tool.execute(
        arguments={"command": "echo test"},
        user_telegram_id=12345,
    )
    assert res.success is False
    assert res.content == "Access Denied: Super Admin only."

    # Calling with None user ID
    res_none = await tool.execute(
        arguments={"command": "echo test"},
        user_telegram_id=None,
    )
    assert res_none.success is False
    assert res_none.content == "Access Denied: Super Admin only."


@pytest.mark.asyncio
async def test_admin_bash_empty_command():
    tool = AdminBashExecuteTool(admin_telegram_id=999999)
    res = await tool.execute(
        arguments={"command": "   "},
        user_telegram_id=999999,
    )
    assert res.success is False
    assert "cannot be empty" in res.content


@pytest.mark.asyncio
async def test_admin_bash_successful_execution():
    tool = AdminBashExecuteTool(admin_telegram_id=999999)
    res = await tool.execute(
        arguments={"command": "echo 'cosmagz_tool_test_ok'"},
        user_telegram_id=999999,
    )
    assert res.success is True
    assert "Return code: 0" in res.content
    assert "cosmagz_tool_test_ok" in res.content
    assert res.metadata.get("return_code") == 0


@pytest.mark.asyncio
async def test_admin_bash_failing_command():
    tool = AdminBashExecuteTool(admin_telegram_id=999999)
    res = await tool.execute(
        arguments={"command": "ls /path_that_does_not_exist_at_all_999"},
        user_telegram_id=999999,
    )
    assert res.success is False
    assert res.metadata.get("return_code") != 0
    assert "stderr" in res.content or "Return code:" in res.content


@pytest.mark.asyncio
async def test_admin_bash_timeout():
    tool = AdminBashExecuteTool(admin_telegram_id=999999)

    mock_proc = MagicMock()
    mock_proc.kill = MagicMock()
    mock_proc.wait = AsyncMock(return_value=0)

    async def slow_communicate():
        await asyncio.sleep(0.5)
        return (b"", b"")

    mock_proc.communicate = slow_communicate

    real_wait_for = asyncio.wait_for

    async def fake_fast_wait_for(coro, timeout):
        return await real_wait_for(coro, timeout=0.01)

    with patch("asyncio.create_subprocess_shell", AsyncMock(return_value=mock_proc)):
        with patch("asyncio.wait_for", fake_fast_wait_for):
            res = await tool.execute(
                arguments={"command": "sleep 100"},
                user_telegram_id=999999,
            )
            assert res.success is False
            assert "timed out after 30 seconds" in res.content
            assert res.metadata.get("timeout") is True
            mock_proc.kill.assert_called_once()
            mock_proc.wait.assert_awaited_once()


# ---------------------------------------------------------------------------
# 2. check_host_status tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_check_host_status_empty():
    tool = CheckHostStatusTool()
    res = await tool.execute(arguments={"target": "  "})
    assert res.success is False
    assert "cannot be empty" in res.content


@pytest.mark.asyncio
async def test_check_host_status_mocked_success():
    tool = CheckHostStatusTool()

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.reason_phrase = "OK"
    mock_response.headers = {"server": "cloudflare"}
    mock_response.url = "https://digiato.com/"

    class FakeSuccessClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def head(self, url):
            return mock_response

        async def get(self, url):
            return mock_response

    async def fake_resolve_ip(hostname):
        return "185.143.232.1"

    with patch("httpx.AsyncClient", FakeSuccessClient):
        with patch.object(tool, "_resolve_ip", fake_resolve_ip):
            res = await tool.execute(arguments={"target": "digiato.com"})
            assert res.success is True
            assert "Reachable: Yes" in res.content
            assert "200 OK" in res.content
            assert res.metadata.get("status_code") == 200
            assert res.metadata.get("reachable") is True
            assert res.metadata.get("resolved_ip") == "185.143.232.1"


@pytest.mark.asyncio
async def test_check_host_status_timeout():
    import httpx

    tool = CheckHostStatusTool()

    class FakeTimeoutClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def head(self, url):
            raise httpx.TimeoutException("timeout")

        async def get(self, url):
            raise httpx.TimeoutException("timeout")

    async def fake_resolve_none(hostname):
        return None

    with patch("httpx.AsyncClient", FakeTimeoutClient):
        with patch.object(tool, "_resolve_ip", fake_resolve_none):
            res = await tool.execute(arguments={"target": "slowhost.example"})
            assert res.success is False
            assert "Reachable: No" in res.content
            assert "timed out" in res.content.lower()
            assert res.metadata.get("reachable") is False


# ---------------------------------------------------------------------------
# 3. record_suggestion tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_record_suggestion(tmp_path: Path):
    test_file = tmp_path / "suggestions.json"
    tool = RecordSuggestionTool(file_path=test_file)

    # Missing fields
    res_err = await tool.execute(arguments={"feature_title": "", "description": "some desc"})
    assert res_err.success is False

    # Valid execution 1
    res1 = await tool.execute(
        arguments={
            "feature_title": "Dark Mode Toggle",
            "description": "Allow users to toggle a dark theme.",
            "requested_by_user_id": 111222,
            "requested_by_username": "arshia",
            "bot_notes": "Frontend only, easy to implement.",
        }
    )
    assert res1.success is True
    assert "پیشنهاد #1" in res1.content
    assert res1.metadata.get("id") == 1

    # Verify file content
    assert test_file.exists()
    with open(test_file, "r", encoding="utf-8") as f:
        data = json.load(f)
        assert len(data) == 1
        assert data[0]["feature_title"] == "Dark Mode Toggle"
        assert data[0]["requested_by_user_id"] == 111222
        assert "timestamp" in data[0]

    # Valid execution 2 (incremental ID)
    res2 = await tool.execute(
        arguments={
            "feature_title": "Voice Notes Transcribe",
            "description": "Auto transcribe audio files.",
            "requested_by_user_id": 333444,
        }
    )
    assert res2.success is True
    assert "پیشنهاد #2" in res2.content
    assert res2.metadata.get("id") == 2

    with open(test_file, "r", encoding="utf-8") as f:
        data = json.load(f)
        assert len(data) == 2
        assert data[1]["id"] == 2


# ---------------------------------------------------------------------------
# 4. save_user_memory tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_save_user_memory():
    mock_view = MagicMock()
    mock_view.id = 42

    class FakeMemory:
        def __init__(self):
            self.remember = AsyncMock(return_value=mock_view)
            self.semantic = None

    class FakeUsers:
        def __init__(self):
            self.ensure_user = AsyncMock()

    class FakeContainer:
        def __init__(self):
            self.memory = FakeMemory()
            self.users = FakeUsers()

    fake_container = FakeContainer()
    tool = SaveUserMemoryTool(container=fake_container)

    # Empty note
    res_empty = await tool.execute(
        arguments={"target_user_id": 12345, "memory_note": "  "}
    )
    assert res_empty.success is False
    assert "cannot be empty" in res_empty.content

    # Valid save
    res = await tool.execute(
        arguments={
            "target_user_id": 12345,
            "memory_note": "کاربر به زبان پایتون و لینوکس علاقه‌مند است.",
        }
    )
    assert res.success is True
    assert "12345" in res.content
    assert "پایتون و لینوکس" in res.content
    assert res.metadata.get("memory_id") == 42

    fake_container.users.ensure_user.assert_awaited_once_with(12345)
    fake_container.memory.remember.assert_awaited_once_with(
        telegram_user_id=12345,
        content="کاربر به زبان پایتون و لینوکس علاقه‌مند است.",
        importance=0.85,
        source="user",
    )


# ---------------------------------------------------------------------------
# 5. Tool Registry Integration & Filtering
# ---------------------------------------------------------------------------

def test_new_tools_in_registry():
    registry = ToolRegistry()
    registry.register(AdminBashExecuteTool(admin_telegram_id=123))
    registry.register(CheckHostStatusTool())
    registry.register(RecordSuggestionTool())
    registry.register(SaveUserMemoryTool(MagicMock()))

    schemas = registry.list_schemas()
    names = [s.name for s in schemas]
    assert "admin_bash_execute" in names
    assert "check_host_status" in names
    assert "record_suggestion" in names
    assert "save_user_memory" in names
