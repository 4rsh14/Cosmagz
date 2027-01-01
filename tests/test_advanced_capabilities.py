"""Tests for new tools, metadata enrichment, voice transcription, and performance caching."""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.ai.prompts.builder import PromptBuilder
from app.config.app_config import IdentityConfig, PersonalityConfig
from app.tools.admin_tools import (
    GetBotStatsTool,
    ListActiveChatsTool,
    PurgeMessagesTool,
)
from app.tools.prices import CryptoPriceTool, IranPriceTool
from app.tools.voice import TranscribeVoiceTool
from app.tools.weather import WeatherTool
from tests.conftest import TEST_ADMIN_ID


def make_builder() -> PromptBuilder:
    return PromptBuilder(
        IdentityConfig(name_en="cosmagz", display_name_fa="کسمگز"),
        PersonalityConfig(),
    )


def test_clean_history_line_without_leaked_metadata():
    b = make_builder()
    line = b.format_history_line(
        display_name="علی",
        username="ali",
        text="سلام ربات",
        from_bot=False,
        message_id=101,
        user_id=202,
        reply_to_message_id=99,
    )
    # Metadata should NOT leak into content so LLM doesn't mimic it
    assert "[message_id:" not in line.content
    assert line.content == "علی: سلام ربات"


def test_clean_history_line_from_bot():
    b = make_builder()
    line = b.format_history_line(
        display_name="کسمگز",
        username=None,
        text="پاسخ من",
        from_bot=True,
        message_id=105,
    )
    assert "[message_id:" not in line.content
    assert line.content == "پاسخ من"


@pytest.mark.asyncio
async def test_purge_messages_superadmin(container):
    bot_mock = MagicMock()
    bot_mock.delete_messages = AsyncMock(return_value=True)
    bot_mock.delete_message = AsyncMock(return_value=True)

    tool = PurgeMessagesTool(lambda: bot_mock, container)
    metadata = {"incoming_message_id": 50}

    res = await tool.execute(
        arguments={"count": 5},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-1001234567,
        metadata=metadata,
    )

    assert res.success is True
    assert "با موفقیت از گفت‌وگو حذف شد" in res.content
    assert bot_mock.delete_messages.called or bot_mock.delete_message.called


@pytest.mark.asyncio
async def test_purge_messages_unauthorized(container):
    bot_mock = MagicMock()
    member_mock = MagicMock()
    member_mock.status = "member"
    bot_mock.get_chat_member = AsyncMock(return_value=member_mock)

    tool = PurgeMessagesTool(lambda: bot_mock, container)

    res = await tool.execute(
        arguments={"count": 5},
        user_telegram_id=999999999,  # normal user
        chat_id=-1001234567,
    )

    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content


@pytest.mark.asyncio
async def test_get_bot_stats_global_admin(container):
    tool = GetBotStatsTool(container)
    res = await tool.execute(
        arguments={"scope": "global"},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-100,
    )
    assert res.success is True
    assert "آمار جامع سیستم" in res.content
    assert "کاربران" in res.content


@pytest.mark.asyncio
async def test_get_bot_stats_chat_scope(container):
    await container.groups.ensure_group(-500, title="تست گروه")
    tool = GetBotStatsTool(container)
    res = await tool.execute(
        arguments={"scope": "chat"},
        user_telegram_id=12345,
        chat_id=-500,
    )
    assert res.success is True
    assert "آمار گفت‌وگوی جاری" in res.content
    assert "تست گروه" in res.content


@pytest.mark.asyncio
async def test_list_active_chats_admin(container):
    await container.groups.ensure_group(-600, title="گروه یک", chat_type="supergroup")
    tool = ListActiveChatsTool(container)

    res = await tool.execute(
        arguments={"limit": 10},
        user_telegram_id=TEST_ADMIN_ID,
        chat_id=-100,
    )
    assert res.success is True
    assert "فهرست گفت‌وگوهای ثبت‌شده" in res.content
    assert "گروه یک" in res.content


@pytest.mark.asyncio
async def test_list_active_chats_non_admin_forbidden(container):
    tool = ListActiveChatsTool(container)
    res = await tool.execute(
        arguments={"limit": 10},
        user_telegram_id=999999999,
        chat_id=-100,
    )
    assert res.success is False
    assert "دسترسی غیرمجاز" in res.content


@pytest.mark.asyncio
async def test_transcribe_voice_tool_mock(container):
    bot_mock = MagicMock()
    file_info = MagicMock()
    file_info.file_path = "voice/file_01.oga"
    file_info.file_size = 1024
    bot_mock.get_file = AsyncMock(return_value=file_info)

    async def fake_download(path, buf):
        buf.write(b"fake audio data")

    bot_mock.download_file = AsyncMock(side_effect=fake_download)

    tool = TranscribeVoiceTool(lambda: bot_mock, settings=container.settings)

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    fake_response.json = MagicMock(return_value={"text": "سلام این یک صدای تستی است"})

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = fake_response
        res = await tool.execute(arguments={"file_id": "test_voice_file_id"})

        assert res.success is True
        assert res.content == "سلام این یک صدای تستی است"

        # Check caching: second execution should hit cache without network
        mock_post.reset_mock()
        res_cached = await tool.execute(arguments={"file_id": "test_voice_file_id"})
        assert res_cached.success is True
        assert res_cached.content == "سلام این یک صدای تستی است"
        assert not mock_post.called


def test_openai_compatible_sse_parsing():
    from app.ai.providers.openai_compatible import OpenAICompatibleProvider

    raw_sse = (
        'data: {"id":"chatcmpl-test","model":"gemini-test","choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
        'data: {"id":"chatcmpl-test","choices":[{"index":0,"delta":{"tool_calls":[{"id":"call_99","index":0,"type":"function","function":{"name":"web_search","arguments":"{\\"query\\":\\"test\\"}"}}]}}]}\n\n'
        'data: {"id":"chatcmpl-test","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":50,"completion_tokens":10}}\n'
    )

    parsed = OpenAICompatibleProvider._parse_sse_text(raw_sse, default_model="fallback-model")
    assert parsed["model"] == "gemini-test"
    choice = parsed["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "web_search"
    assert choice["message"]["tool_calls"][0]["function"]["arguments"] == '{"query":"test"}'
    assert parsed["usage"]["prompt_tokens"] == 50


def test_system_prompt_developer_identity():
    from app.ai.prompts.builder import PromptBuilder
    from app.config.app_config import IdentityConfig, PersonalityConfig

    identity = IdentityConfig(
        name_en="cosmagz",
        display_name_fa="کسمگز",
        developer_en="Arshia (@qvkem)",
        developer_fa="عرشیا (@qvkem)",
    )
    builder = PromptBuilder(identity, PersonalityConfig())
    prompt = builder.build_system_prompt()
    assert "@qvkem" in prompt
    assert "عرشیا" in prompt


@pytest.mark.asyncio
async def test_guest_delivery():
    from app.bot.delivery import GuestDelivery

    bot_mock = MagicMock()
    bot_mock.answer_guest_query = AsyncMock(return_value=MagicMock(inline_message_id="inl_123"))

    msg_mock = MagicMock()
    msg_mock.bot = bot_mock
    msg_mock.guest_query_id = "g_query_999"
    msg_mock.chat = MagicMock(id=-100)

    delivery = GuestDelivery(msg_mock)
    await delivery.start()
    res = await delivery.send("سلام، پاسخ تستی مهمان")
    await delivery.finalize(True)

    assert bot_mock.answer_guest_query.called
    call_args = bot_mock.answer_guest_query.call_args
    assert call_args.kwargs["guest_query_id"] == "g_query_999"
    article = call_args.kwargs["result"]
    assert "سلام، پاسخ تستی مهمان" in article.input_message_content.message_text


def test_bot_to_bot_guard():
    from app.bot.bot_guard import BotToBotGuard

    guard = BotToBotGuard(max_rate_per_minute=2, max_chain_depth=2)
    cosmagz_id = 123456789
    other_bot = MagicMock(id=12345, is_bot=True, username="other_bot")

    # 1. Self bot rejected
    self_bot = MagicMock(id=cosmagz_id, is_bot=True)
    msg1 = MagicMock(text="@cosmagz سلام", reply_to_message=None)
    allowed, reason = guard.allow_bot_message(msg1, self_bot, cosmagz_id)
    assert not allowed
    assert reason == "self_bot"

    # 2. Not summoned rejected
    msg2 = MagicMock(text="یک پیام تصادفی", reply_to_message=None)
    allowed, reason = guard.allow_bot_message(msg2, other_bot, cosmagz_id, trigger_names=["cosmagz", "کسمگز"])
    assert not allowed
    assert reason == "not_summoned"

    # 3. Summoned allowed
    msg3 = MagicMock(text="کسمگز لطفاً جواب بده", reply_to_message=None)
    allowed, reason = guard.allow_bot_message(msg3, other_bot, cosmagz_id, trigger_names=["cosmagz", "کسمگز"])
    assert allowed
    assert reason == "ok"

    # 4. Duplicate rejected
    allowed, reason = guard.allow_bot_message(msg3, other_bot, cosmagz_id, trigger_names=["cosmagz", "کسمگز"])
    assert not allowed
    assert reason == "duplicate"

    # 5. Rate limit exceeded
    msg4 = MagicMock(text="کسمگز پیام دوم متفاوت", reply_to_message=None)
    allowed, reason = guard.allow_bot_message(msg4, other_bot, cosmagz_id, trigger_names=["cosmagz", "کسمگز"])
    assert allowed

    msg5 = MagicMock(text="کسمگز پیام سوم بیش از حد", reply_to_message=None)
    allowed, reason = guard.allow_bot_message(msg5, other_bot, cosmagz_id, trigger_names=["cosmagz", "کسمگز"])
    assert not allowed
    assert reason == "rate_limited"


@pytest.mark.asyncio
async def test_business_service_and_delivery():
    from app.services.business import BusinessService
    from app.bot.delivery import BusinessDelivery

    svc = BusinessService()
    conn_mock = MagicMock(
        id="biz_conn_777",
        user=MagicMock(id=111),
        user_chat_id=111,
        can_reply=True,
        is_enabled=True,
        date=1700000000,
    )
    svc.update_connection(conn_mock)
    assert svc.can_reply("biz_conn_777") is True
    assert svc.get_connection("biz_conn_777")["user_id"] == 111

    # Test delivery
    bot_mock = MagicMock()
    bot_mock.send_message = AsyncMock(return_value=MagicMock(message_id=555))
    msg_mock = MagicMock(bot=bot_mock, chat=MagicMock(id=222))

    delivery = BusinessDelivery(msg_mock, business_connection_id="biz_conn_777")
    await delivery.start()
    res = await delivery.send("سلام، پیام منشی")
    await delivery.finalize(True)

    assert bot_mock.send_message.called
    call_args = bot_mock.send_message.call_args
    assert call_args.kwargs["business_connection_id"] == "biz_conn_777"
    assert call_args.kwargs["chat_id"] == 222


def test_is_local_or_private_url():
    from app.tools.voice import is_local_or_private_url

    assert is_local_or_private_url("http://192.168.1.20:3000/v1") is True
    assert is_local_or_private_url("http://192.168.1.50:8000") is True
    assert is_local_or_private_url("http://127.0.0.1:20128/v1") is True
    assert is_local_or_private_url("http://localhost:3000") is True
    assert is_local_or_private_url("http://10.0.0.5:8080") is True
    assert is_local_or_private_url("https://api.openai.com/v1") is False
    assert is_local_or_private_url("https://api.groq.com/openai/v1") is False
    assert is_local_or_private_url(None) is False
    assert is_local_or_private_url("") is False


def test_normalize_audio_bytes_fast_path():
    from app.tools.voice import normalize_audio_bytes

    small_bytes = b"fake audio content"
    res_bytes, fmt = normalize_audio_bytes(small_bytes, ext="mp3")
    assert res_bytes == small_bytes
    assert fmt == "mp3"

    res_bytes, fmt = normalize_audio_bytes(small_bytes, ext="ogg")
    assert res_bytes == small_bytes
    assert fmt == "ogg"


@pytest.mark.asyncio
async def test_transcribe_voice_tool_multimodal_sse(container):
    from app.tools.voice import TranscribeVoiceTool

    bot_mock = MagicMock()
    file_info = MagicMock()
    file_info.file_path = "voice/file_music.mp3"
    file_info.file_size = 2048
    bot_mock.get_file = AsyncMock(return_value=file_info)

    async def fake_download(path, buf):
        buf.write(b"fake audio data mp3")

    bot_mock.download_file = AsyncMock(side_effect=fake_download)

    tool = TranscribeVoiceTool(
        lambda: bot_mock,
        settings=container.settings,
        proxy_url="socks5://192.168.1.20:2020",
    )

    fake_response = MagicMock()
    fake_response.raise_for_status = MagicMock()
    fake_response.text = (
        'data: {"choices":[{"delta":{"content":"متن "}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"موزیک و شعر آهنگ"}}]}\n\n'
        'data: [DONE]\n'
    )

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = fake_response
        res = await tool.execute(
            arguments={
                "file_id": "test_music_file_id_77",
                "is_music": True,
                "prompt": "متن شعر را بنویس",
            }
        )

        assert res.success is True
        assert res.content == "متن موزیک و شعر آهنگ"
        assert res.metadata["format"] == "mp3"


def test_describe_media_content_audio_and_voice():
    from app.utils.media_vision import describe_media_content

    msg_voice = MagicMock(
        spec=["voice", "audio", "photo", "video", "sticker", "animation", "video_note", "caption"],
        voice=MagicMock(duration=15),
        audio=None,
        photo=None,
        video=None,
        sticker=None,
        animation=None,
        video_note=None,
        caption="سلام",
    )
    desc_voice = describe_media_content(msg_voice)
    assert desc_voice is not None
    assert "[پیام صوتی / ویس تلگرام" in desc_voice
    assert "15 ثانیه" in desc_voice
    assert "سلام" in desc_voice

    msg_audio = MagicMock(
        spec=["voice", "audio", "photo", "video", "sticker", "animation", "video_note", "caption"],
        voice=None,
        audio=MagicMock(performer="محسن یگانه", title="بهت قول میدم", duration=185),
        photo=None,
        video=None,
        sticker=None,
        animation=None,
        video_note=None,
        caption="",
    )
    desc_audio = describe_media_content(msg_audio)
    assert desc_audio is not None
    assert "[فایل صوتی/موسیقی «محسن یگانه - بهت قول میدم»" in desc_audio
    assert "(3:05)" in desc_audio




