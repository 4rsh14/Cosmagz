"""Tests for token-saving optimizations:
1. Static prefix caching & dynamic context suffix
2. History truncation & compact formatting
3. Dynamic role & intent-based tool gating
4. Iteration capping and telemetry capture
"""

from __future__ import annotations

from unittest.mock import MagicMock
import pytest

from app.ai.prompts.builder import PromptBuilder
from app.ai.providers.base import ChatMessage, GenerationResult
from app.ai.service import AIService
from app.config.app_config import IdentityConfig, PersonalityConfig
from app.config.settings import Settings


@pytest.fixture
def identity():
    return IdentityConfig(
        name_en="cosmagz",
        display_name_fa="کسمگز",
        developer_en="Arshia (@qvkem)",
        developer_fa="عرشیا (@qvkem)",
    )


@pytest.fixture
def personality():
    return PersonalityConfig(
        tone="friendly",
        humor="medium",
        formality="casual",
        response_length="concise",
        language_mode="auto",
    )


@pytest.fixture
def prompt_builder(identity, personality):
    return PromptBuilder(identity, personality)


def test_static_prefix_is_invariant_across_users_and_chats(prompt_builder):
    """Verify that static prefix does not change with user name, chat title or minute."""
    prefix1 = prompt_builder.build_system_prompt_prefix()
    prefix2 = prompt_builder.build_system_prompt_prefix()

    assert prefix1 == prefix2
    assert "کسمگز" in prefix1
    assert "عرشیا (@qvkem)" in prefix1
    assert "Knowledge Cutoff Override" in prefix1
    assert "2026" in prefix1
    # Static prefix must not have dynamic per-turn data
    assert "Target User:" not in prefix1
    assert "Chat Context:" not in prefix1


def test_dynamic_context_isolated_in_suffix(prompt_builder):
    from datetime import datetime, timezone
    now = datetime(2026, 10, 16, 11, 45, tzinfo=timezone.utc)
    dyn = prompt_builder.build_dynamic_context(
        chat_title="گروه پایتون",
        chat_type="supergroup",
        language="fa",
        display_name_of_user="علی",
        now_utc=now,
    )
    assert "1405" in dyn
    assert "گروه پایتون" in dyn
    assert "علی" in dyn

    full = prompt_builder.build_system_prompt(
        chat_title="گروه پایتون",
        chat_type="supergroup",
        language="fa",
        display_name_of_user="علی",
        now_utc=now,
    )
    assert full.startswith(prompt_builder.build_system_prompt_prefix())
    assert "[Context]" in full


def test_tinyfish_backend():
    from unittest.mock import AsyncMock, MagicMock
    from app.tools.search import TinyFishBackend

    backend = TinyFishBackend(api_key="test_key")
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "results": [
            {
                "title": "پایتون در سال ۲۰۲۶",
                "url": "https://python.org",
                "snippet": "جدیدترین نسخه پایتون منتشر شد",
            }
        ]
    }
    mock_resp.raise_for_status = MagicMock()
    mock_client = AsyncMock()
    mock_client.is_closed = False
    mock_client.get = AsyncMock(return_value=mock_resp)
    backend._client = mock_client

    import asyncio
    results = asyncio.run(backend.search("پایتون"))
    assert len(results) == 1
    assert results[0].title == "پایتون در سال ۲۰۲۶"
    assert results[0].url == "https://python.org"
    assert results[0].source == "tinyfish"


def test_history_truncation(prompt_builder):
    fmt = prompt_builder.format_history_line
    # Moderately long text (e.g. 500 chars) is preserved without truncation
    medium_text = "الف " * 125  # ~500 chars
    line_med = fmt(display_name="کاربر", username="user", text=medium_text, from_bot=False)
    assert "... [خلاصه شد]" not in line_med.content

    # Excessively long text (> 1200 chars) is safely truncated
    excessive_text = "الف " * 400  # ~1600 chars
    line_long = fmt(display_name="کاربر", username="user", text=excessive_text, from_bot=False)
    assert len(line_long.content) < 1300
    assert "... [خلاصه شد]" in line_long.content


def test_tool_gating_greeting_vs_query():
    router = MagicMock()
    builder = MagicMock()
    settings = Settings(admin_telegram_id="999999")
    bot_cfg = MagicMock()

    tools_mock = MagicMock()
    s_reaction = MagicMock(name="set_message_reaction")
    s_reaction.name = "set_message_reaction"
    s_reaction.description = "react"
    s_reaction.parameters = {}

    s_search = MagicMock(name="web_search")
    s_search.name = "web_search"
    s_search.description = "search"
    s_search.parameters = {}

    s_admin = MagicMock(name="moderate_chat_member")
    s_admin.name = "moderate_chat_member"
    s_admin.description = "moderate"
    s_admin.parameters = {}

    s_super = MagicMock(name="admin_bash_execute")
    s_super.name = "admin_bash_execute"
    s_super.description = "bash"
    s_super.parameters = {}

    tools_mock.list_schemas.return_value = [s_reaction, s_search, s_admin, s_super]

    ai_service = AIService(
        router=router,
        builder=builder,
        settings=settings,
        bot_cfg=bot_cfg,
        tools=tools_mock,
    )

    # 1. Greeting message -> only reaction tool attached
    greeting_msgs = [ChatMessage(role="user", content="سلام چطوری")]
    filtered = ai_service._filter_tools_for_request(
        active_tools=tools_mock,
        messages=greeting_msgs,
        user_telegram_id=123,
        chat_id=-100,
        tool_metadata={"chat_type": "group"},
    )
    assert filtered is not None
    assert len(filtered) == 1
    assert filtered[0]["function"]["name"] == "set_message_reaction"

    # 2. General Query -> Core search tool attached, admin/super tools excluded
    query_msgs = [ChatMessage(role="user", content="قیمت دلار چند شده؟")]
    filtered_query = ai_service._filter_tools_for_request(
        active_tools=tools_mock,
        messages=query_msgs,
        user_telegram_id=123,
        chat_id=-100,
        tool_metadata={"chat_type": "group"},
    )
    assert filtered_query is not None
    names = [f["function"]["name"] for f in filtered_query]
    assert "web_search" in names
    assert "set_message_reaction" in names
    assert "moderate_chat_member" not in names
    assert "admin_bash_execute" not in names

    # 3. Moderation keyword in group -> moderate_chat_member included
    mod_msgs = [ChatMessage(role="user", content="لطفاً این کاربر رو بن کن")]
    filtered_mod = ai_service._filter_tools_for_request(
        active_tools=tools_mock,
        messages=mod_msgs,
        user_telegram_id=123,
        chat_id=-100,
        tool_metadata={"chat_type": "group"},
    )
    assert filtered_mod is not None
    mod_names = [f["function"]["name"] for f in filtered_mod]
    assert "moderate_chat_member" in mod_names
    assert "admin_bash_execute" not in mod_names

    # 4. Super Admin user -> super admin tool included
    super_msgs = [ChatMessage(role="user", content="وضعیت داکر چطوره")]
    filtered_super = ai_service._filter_tools_for_request(
        active_tools=tools_mock,
        messages=super_msgs,
        user_telegram_id=999999,
        chat_id=-100,
        tool_metadata={"chat_type": "group"},
    )
    assert filtered_super is not None
    super_names = [f["function"]["name"] for f in filtered_super]
    assert "admin_bash_execute" in super_names

    # 5. Super Admin casually chatting -> bash tool excluded to avoid hijacking chat
    casual_msgs = [ChatMessage(role="user", content="کسمگز نظرت درباره هوش مصنوعی چیه")]
    filtered_casual = ai_service._filter_tools_for_request(
        active_tools=tools_mock,
        messages=casual_msgs,
        user_telegram_id=999999,
        chat_id=-100,
        tool_metadata={"chat_type": "group"},
    )
    assert filtered_casual is not None
    casual_names = [f["function"]["name"] for f in filtered_casual]
    assert "admin_bash_execute" not in casual_names
