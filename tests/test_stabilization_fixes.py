"""Tests for stabilization, bug-fixes, and refactoring update."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from app.database.base import session_scope
from app.database.models import Message, User
from app.tools.admin_tools import ModerationTool
from app.tools.base import ToolResult
from app.tools.prices import CryptoPriceTool
from app.tools.telegram_tools import InspectChatMembersTool, ReadChatHistoryTool
from app.tools.user_memory import ManageUserMemoryTool
from app.tools.weather import WeatherTool
from app.tools.wiki import WikiTool
from app.utils.user_resolver import resolve_target_user
from tests.conftest import TEST_ADMIN_ID


# ---------------------------------------------------------------------------
# 1. Identity & User Resolution Resolver (Telegram Moderation Fix)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_resolve_target_user_reply_priority():
    # Numeric string vs reply
    uid = await resolve_target_user(chat_id=-1001, query=None, reply_to_user_id=999)
    assert uid == 999

    # Numeric query
    uid2 = await resolve_target_user(chat_id=-1001, query="12345", reply_to_user_id=None)
    assert uid2 == 12345


@pytest.mark.asyncio
async def test_resolve_target_user_with_db(db):
    chat_id = -10012345

    async with session_scope(db) as session:
        # Add messages from test users
        m1 = Message(
            chat_id=chat_id,
            telegram_message_id=1,
            telegram_user_id=111,
            username="reza_dev",
            display_name="Reza Ahmadi",
            text="سلام به همه",
        )
        m2 = Message(
            chat_id=chat_id,
            telegram_message_id=2,
            telegram_user_id=222,
            username="sara_k",
            display_name="سارا کریمی",
            text="روز بخیر",
        )
        session.add_all([m1, m2])

    # Username lookup (with @)
    uid_username = await resolve_target_user(chat_id=chat_id, query="@reza_dev", sessionmaker=db)
    assert uid_username == 111

    # Username lookup (without @)
    uid_username_clean = await resolve_target_user(chat_id=chat_id, query="sara_k", sessionmaker=db)
    assert uid_username_clean == 222

    # Display name lookup (Persian prefix/exact)
    uid_name = await resolve_target_user(chat_id=chat_id, query="سارا", sessionmaker=db)
    assert uid_name == 222

    # If replied to bot, but query specified @reza_dev, query wins
    bot_id = 9999
    uid_bot_override = await resolve_target_user(
        chat_id=chat_id,
        query="@reza_dev",
        reply_to_user_id=bot_id,
        sessionmaker=db,
        bot_id=bot_id,
    )
    assert uid_bot_override == 111


@pytest.mark.asyncio
async def test_moderation_safety_guard_bot_self(container):
    bot = AsyncMock()
    bot.id = 8888
    tool = ModerationTool(bot_getter=lambda: bot, container=container)

    # Attempt to mute or kick the bot itself
    res = await tool.execute(
        arguments={"action": "mute", "target_user_id": 8888},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-1001,
    )
    assert res.success is False
    assert "Cannot perform moderation action on the bot itself" in res.content or res.metadata.get("error") == "Cannot perform moderation action on the bot itself"


@pytest.mark.asyncio
async def test_moderation_graceful_permission_catching(container):
    bot = AsyncMock()
    bot.id = 8888
    tool = ModerationTool(bot_getter=lambda: bot, container=container)

    # Simulate TelegramBadRequest: Not enough rights
    bot.restrict_chat_member = AsyncMock(side_effect=TelegramBadRequest(method=MagicMock(), message="Bad Request: CHAT_ADMIN_REQUIRED"))

    res = await tool.execute(
        arguments={"action": "mute", "target_user_id": 12345, "duration": "10m"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-1001,
    )
    assert res.success is False
    assert "دسترسی لازم" in res.content or "ادمین" in res.content

    # Simulate TelegramBadRequest: User is an admin
    bot.restrict_chat_member = AsyncMock(side_effect=TelegramBadRequest(method=MagicMock(), message="Bad Request: USER_IS_AN_ADMIN"))

    res_adm = await tool.execute(
        arguments={"action": "mute", "target_user_id": 12345},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-1001,
    )
    assert res_adm.success is False
    assert "مدیر یا مالک" in res_adm.content


# ---------------------------------------------------------------------------
# 2. Enhanced read_chat_history Data Schema
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_read_chat_history_enhanced_schema(db, container):
    chat_id = -10099
    async with session_scope(db) as session:
        m = Message(
            chat_id=chat_id,
            telegram_message_id=777,
            telegram_user_id=888,
            username="arshia",
            display_name="Arshia Dev",
            text="تست پیام تاریخچه",
        )
        session.add(m)

    tool = ReadChatHistoryTool(sessionmaker=db, container=container)
    res = await tool.execute(
        arguments={"limit": 10},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=chat_id,
    )
    assert res.success is True
    # Verify string context includes [ID: 888]
    assert "[ID: 888]" in res.content
    assert "Arshia Dev" in res.content

    # Verify structured metadata
    messages_meta = res.metadata.get("messages", [])
    assert len(messages_meta) == 1
    msg_item = messages_meta[0]
    assert msg_item["message_id"] == 777
    assert msg_item["user_id"] == 888
    assert msg_item["sender_name"] == "Arshia Dev"
    assert msg_item["username"] == "arshia"
    assert msg_item["text"] == "تست پیام تاریخچه"


# ---------------------------------------------------------------------------
# 3. Wikipedia Tool: Disambiguation & Fallback
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_wiki_tool_summary_and_truncation():
    tool = WikiTool()

    # Mock REST API response with long extract
    mock_search = {"query": {"search": [{"title": "پایتون"}]}}
    long_extract = "پایتون یک زبان برنامه‌نویسی همه‌منظوره و شیءگرا است. " * 50  # > 1500 chars
    mock_summary = {
        "title": "پایتون",
        "extract": long_extract,
        "content_urls": {"desktop": {"page": "https://fa.wikipedia.org/wiki/Python"}},
        "type": "standard",
    }

    with patch("httpx.AsyncClient.get") as mock_get:
        # First call is search, second call is summary
        mock_r1 = MagicMock()
        mock_r1.status_code = 200
        mock_r1.json.return_value = mock_search

        mock_r2 = MagicMock()
        mock_r2.status_code = 200
        mock_r2.json.return_value = mock_summary

        mock_get.side_effect = [mock_r1, mock_r2]

        res = await tool.execute(arguments={"query": "پایتون"})
        assert res.success is True
        assert "پایتون" in res.content
        assert "https://fa.wikipedia.org/wiki/Python" in res.content
        # Ensure clean truncation with ellipsis
        assert "..." in res.content
        assert len(res.content) < 1300


# ---------------------------------------------------------------------------
# 4. Crypto & Weather Tool Capabilities Expansion
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_crypto_price_dynamic_search():
    tool = CryptoPriceTool()

    # Mock CoinGecko search for unlisted coin "pepe"
    search_resp = {
        "coins": [
            {"id": "pepe", "name": "Pepe", "symbol": "PEPE", "market_cap_rank": 60}
        ]
    }
    price_resp = {
        "pepe": {"usd": 0.0000085, "usd_24h_change": 5.2}
    }

    with patch("httpx.AsyncClient.get") as mock_get:
        r_search = MagicMock()
        r_search.status_code = 200
        r_search.json.return_value = search_resp

        r_price = MagicMock()
        r_price.status_code = 200
        r_price.json.return_value = price_resp

        mock_get.side_effect = [r_search, r_price]

        res = await tool.execute(arguments={"symbols": ["pepe"]})
        assert res.success is True
        assert "PEPE" in res.content
        assert "$0.0000" in res.content


@pytest.mark.asyncio
async def test_weather_daily_forecast():
    tool = WeatherTool()

    geo_resp = {
        "results": [{"name": "تهران", "country": "ایران", "latitude": 35.69, "longitude": 51.42}]
    }
    forecast_resp = {
        "current": {"temperature_2m": 22.0, "relative_humidity_2m": 35, "wind_speed_10m": 12.0, "weather_code": 0},
        "daily": {
            "time": ["2026-10-17", "2026-10-18", "2026-10-19", "2026-10-20"],
            "weather_code": [0, 61, 2, 0],
            "temperature_2m_max": [25.0, 22.0, 24.0, 26.0],
            "temperature_2m_min": [15.0, 13.0, 14.0, 16.0],
            "precipitation_probability_max": [0, 80, 10, 0],
        },
    }

    with patch("httpx.AsyncClient.get") as mock_get:
        r_geo = MagicMock()
        r_geo.status_code = 200
        r_geo.json.return_value = geo_resp

        r_fore = MagicMock()
        r_fore.status_code = 200
        r_fore.json.return_value = forecast_resp

        mock_get.side_effect = [r_geo, r_fore]

        res = await tool.execute(arguments={"city": "تهران"})
        assert res.success is True
        assert "تهران" in res.content
        assert "پیش‌بینی ۳ روز آینده" in res.content
        assert "فردا" in res.content
        assert "احتمال بارش: 80%" in res.content


# ---------------------------------------------------------------------------
# 5. Persistent Memory Management (manage_user_memory)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_manage_user_memory_actions(container):
    tool = ManageUserMemoryTool(container=container)
    uid = 987654

    # 1. Save
    res_save = await tool.execute(
        arguments={"action": "save", "target_user_id": uid, "memory_note": "کاربر برنامه نویس گولنگ است"}
    )
    assert res_save.success is True

    # 2. List
    res_list = await tool.execute(
        arguments={"action": "list", "target_user_id": uid}
    )
    assert res_list.success is True
    assert "گولنگ" in res_list.content

    # 3. Deduplication: saving identical/overlapping fact returns deduped
    res_dedup = await tool.execute(
        arguments={"action": "save", "target_user_id": uid, "memory_note": "کاربر برنامه نویس گولنگ است"}
    )
    assert res_dedup.success is True
    assert res_dedup.metadata.get("deduped") is True

    # 4. Delete by keyword
    res_del = await tool.execute(
        arguments={"action": "delete", "target_user_id": uid, "keyword": "گولنگ"}
    )
    assert res_del.success is True
    assert len(res_del.metadata.get("deleted_ids", [])) >= 1

    # Verify deleted from list
    res_list_after = await tool.execute(
        arguments={"action": "list", "target_user_id": uid}
    )
    assert res_list_after.success is True
    assert len(res_list_after.metadata.get("memories", [])) == 0


# ---------------------------------------------------------------------------
# 6. Tool Architecture & Fault Tolerance (ToolResult to_dict)
# ---------------------------------------------------------------------------
def test_tool_result_standard_dictionary():
    res_ok = ToolResult(success=True, content="انجام شد", metadata={"id": 12})
    d_ok = res_ok.to_dict()
    assert d_ok["success"] is True
    assert d_ok["data"] == "انجام شد"
    assert d_ok["metadata"]["id"] == 12

    # Dict-like access
    assert res_ok["success"] is True
    assert res_ok["data"] == "انجام شد"

    res_fail = ToolResult(success=False, content="خطای دسترسی")
    d_fail = res_fail.to_dict()
    assert d_fail["success"] is False
    assert d_fail["error"] == "خطای دسترسی"
    assert res_fail["error"] == "خطای دسترسی"


# ---------------------------------------------------------------------------
# 7. Fallback Keypool Health & Error Masking Prevention
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_router_fallback_ignores_disabled_keypool():
    from app.ai.key_pool import KeyPool
    from app.ai.router import ModelRouter
    from app.config.app_config import BotAppConfig, PlanDefinition, PlansConfig, ProviderConfig
    from app.config.settings import Settings

    bot_cfg = BotAppConfig(
        providers={
            "local": ProviderConfig(name="local", type="openai_compatible", base_url="http://127.0.0.1:31415/v1", api_key="k"),
            "openai": ProviderConfig(name="openai", type="openai_compatible", base_url="https://api.openai.com/v1", api_key="k"),
        },
        default_provider="local",
    )
    plans_cfg = PlansConfig(
        default_tier="FREE",
        tiers={
            "FREE": PlanDefinition(
                tier="FREE",
                display_name="Free",
                provider="local",
                model="codekesh",
            )
        },
    )
    settings = Settings(
        openai_api_key="sk-test-key",
        llm_fallback_enabled=True,
    )
    router = ModelRouter(bot_cfg, plans_cfg, settings)

    # Mock provider with disabled keypool
    mock_openai = MagicMock()
    mock_openai.name = "openai"
    kp = KeyPool("openai", ["sk-disabled-1"])
    await kp.mark_invalid("sk-disabled-1")
    mock_openai._key_pool = kp
    router.register("openai", mock_openai)

    plan = plans_cfg.tiers["FREE"]
    # Fallback candidates should be empty because key is disabled
    candidates = router.fallback_candidates_for_plan(plan, "local")
    assert len(candidates) == 0


@pytest.mark.asyncio
async def test_ai_service_fallback_preserves_primary_timeout_on_fallback_failure(container):
    from app.exceptions import ProviderError, ProviderTimeoutError

    ai_service = container.ai
    plan = container.plans_cfg.tiers["FREE"]

    # Mock router to return a failing fallback provider
    mock_fb = AsyncMock()
    mock_fb.name = "openai"
    mock_fb.generate = AsyncMock(side_effect=ProviderError("authentication failed (401)"))

    with patch.object(container.ai._router, "fallback_candidates_for_plan", return_value=[(mock_fb, "gpt-4o-mini")]):
        with patch.object(container.ai, "_execute_single_generate") as mock_exec:
            # First call (primary) raises ProviderTimeoutError
            # Second call (fallback) raises ProviderError(401)
            mock_exec.side_effect = [
                ProviderTimeoutError("local request timed out"),
                ProviderError("authentication failed (401)"),
            ]

            # The service should re-raise ProviderTimeoutError, not the 401 ProviderError!
            with pytest.raises(ProviderTimeoutError) as exc_info:
                await ai_service.complete(
                    plan=plan,
                    messages=[],
                )
            assert "local request timed out" in str(exc_info.value)


@pytest.mark.asyncio
async def test_tool_custom_execution_timeout_honored(container):
    from app.ai.providers.base import ToolCall
    from app.tools.base import Tool, ToolResult, ToolSchema

    class SlowTool(Tool):
        execution_timeout = 0.05

        @property
        def schema(self) -> ToolSchema:
            return ToolSchema(name="slow_tool", description="slow test tool")

        async def execute(self, **kwargs) -> ToolResult:
            await asyncio.sleep(0.3)
            return ToolResult(success=True, content="done")

    container.tools.register(SlowTool())
    plan = container.plans_cfg.tiers["FREE"]

    # Provide tool call on first generation, None on subsequent
    call_count = 0

    async def fake_generate_side_effect(messages, options):
        nonlocal call_count
        call_count += 1
        from app.ai.providers.base import GenerationResult
        tc = [ToolCall(id="tc_slow", name="slow_tool", arguments={})] if call_count == 1 else None
        return GenerationResult(
            content="پاسخ پس از اجرا",
            provider="fake",
            model="fake",
            tokens_in=10,
            tokens_out=10,
            latency_ms=5,
            tool_calls=tc,
        )

    with patch.object(container.fake_provider, "generate", side_effect=fake_generate_side_effect):
        result = await container.ai.complete(plan=plan, messages=[], tools=container.tools)
        assert result.content == "پاسخ پس از اجرا"
        # Verify tool timeout message was registered
        last_msgs = container.fake_provider.generate.call_args_list[-1][0][0]
        assert any(m.role == "tool" and "timed out after" in m.content for m in last_msgs)


