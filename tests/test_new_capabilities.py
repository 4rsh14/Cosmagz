"""Comprehensive tests for new Cosmagz capabilities:
1. Document & code text extraction
2. Text-to-Speech (TTS) service & tool
3. Model failover & backup routing
4. AI Image Generation tool
"""

from __future__ import annotations

import io
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.config.app_config import BotAppConfig, PlanDefinition, PlansConfig
from app.config.settings import Settings
from app.services.tts import TTSService, clean_text_for_speech, is_persian_text
from app.tools.image_gen import GenerateImageTool
from app.tools.tts_tool import SendVoiceResponseTool
from app.utils.documents import extract_text_from_document, is_supported_document


# ---------------------------------------------------------------------------
# 1. Document Extraction Tests
# ---------------------------------------------------------------------------

def test_is_supported_document():
    assert is_supported_document("main.py", None) is True
    assert is_supported_document("config.json", None) is True
    assert is_supported_document("document.pdf", None) is True
    assert is_supported_document("script.sh", None) is True
    assert is_supported_document(None, "application/pdf") is True
    assert is_supported_document(None, "text/plain") is True
    assert is_supported_document("unknown.exe", "application/octet-stream") is False


def test_extract_text_from_code_and_text():
    sample_code = b"def hello():\n    return 'world'\n"
    extracted = extract_text_from_document(sample_code, file_name="script.py")
    assert "def hello():" in extracted
    assert "return 'world'" in extracted


def test_extract_text_truncation():
    huge_text = ("line of python code\n" * 1000).encode("utf-8")
    extracted = extract_text_from_document(huge_text, file_name="huge.py", max_chars=500)
    assert len(extracted) < 650
    assert "...[متن فایل به دلیل طولانی بودن" in extracted


def test_extract_text_from_pdf():
    # Test fallback on invalid PDF bytes
    invalid_pdf = b"not a valid pdf header"
    res = extract_text_from_document(invalid_pdf, file_name="test.pdf")
    assert "[خطا در استخراج متن فایل PDF" in res or "[فایل PDF اسکن تصویری است" in res


# ---------------------------------------------------------------------------
# 2. TTS Service & Tool Tests
# ---------------------------------------------------------------------------

def test_tts_clean_text():
    raw = "سلام! برای دیدن [سایت کسمگز](https://cosmagz.ai) اینجا کلیک کن. `کد` *مهم* ```print(1)```"
    cleaned = clean_text_for_speech(raw)
    assert "https://" not in cleaned
    assert "سایت کسمگز" in cleaned
    assert "*" not in cleaned
    assert "print(1)" not in cleaned


def test_is_persian_text():
    assert is_persian_text("سلام خوبی؟") is True
    assert is_persian_text("Hello how are you?") is False


@pytest.mark.asyncio
async def test_send_voice_response_tool():
    mock_bot = MagicMock()
    mock_bot.send_voice = AsyncMock()
    bot_getter = lambda: mock_bot

    mock_tts = MagicMock(spec=TTSService)
    mock_tts.synthesize = AsyncMock(return_value=b"fake_mp3_audio_data")

    tool = SendVoiceResponseTool(bot_getter, mock_tts)
    res = await tool.execute(
        arguments={"text": "سلام کسمگز هستم"},
        chat_id=-100123,
    )
    assert res.success is True
    mock_bot.send_voice.assert_called_once()
    call_kwargs = mock_bot.send_voice.call_args[1]
    assert call_kwargs["chat_id"] == -100123
    assert call_kwargs["voice"] is not None


# ---------------------------------------------------------------------------
# 3. Failover & Backup Routing Tests
# ---------------------------------------------------------------------------

def test_model_router_fallback():
    from app.ai.router import ModelRouter
    from app.config.app_config import (
        ContextConfig,
        IdentityConfig,
        LimitsConfig,
        MemoryConfig,
        PersonalityConfig,
        ProviderConfig,
        RetentionConfig,
        TriggersConfig,
    )

    bot_cfg = BotAppConfig(
        providers={
            "local": ProviderConfig(name="local", type="openai_compatible", base_url="http://127.0.0.1:31415/v1", api_key="k"),
            "gemini": ProviderConfig(name="gemini", type="gemini", base_url="https://generativelanguage.googleapis.com/v1beta", api_key="k"),
        },
        default_provider="local",
        identity=IdentityConfig(name_en="cosmagz", display_name_fa="کسمگز"),
        personality=PersonalityConfig(),
        triggers=TriggersConfig(),
        context=ContextConfig(),
        memory=MemoryConfig(),
        retention=RetentionConfig(),
        limits=LimitsConfig(),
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
        gemini_api_key="test_gemini_key",
        openai_api_key="test_openai_key",
        llm_fallback_enabled=True,
    )

    router = ModelRouter(bot_cfg, plans_cfg, settings)

    mock_gemini_provider = MagicMock()
    mock_gemini_provider.name = "gemini"
    router.register("gemini", mock_gemini_provider)

    plan = plans_cfg.tiers["FREE"]
    fallback = router.fallback_for_plan(plan, primary_provider_name="local")

    assert fallback is not None
    fb_provider, fb_model = fallback
    assert fb_provider.name == "gemini"
    assert fb_model == "gemini-2.5-flash"


# ---------------------------------------------------------------------------
# 4. Image Generation Tool Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_generate_image_tool():
    mock_bot = MagicMock()
    mock_bot.send_photo = AsyncMock()
    bot_getter = lambda: mock_bot

    tool = GenerateImageTool(bot_getter)

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_resp = MagicMock()
        mock_resp.content = b"fake_jpeg_image_bytes"
        mock_resp.raise_for_status = MagicMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        mock_client.__aenter__.return_value = mock_client

        mock_client_cls.return_value = mock_client

        res = await tool.execute(
            arguments={"prompt": "a cute astronaut cat on mars", "aspect_ratio": "landscape"},
            chat_id=-100123,
        )
        assert res.success is True
        mock_bot.send_photo.assert_called_once()
        call_kwargs = mock_bot.send_photo.call_args[1]
        assert call_kwargs["chat_id"] == -100123
        assert "astronaut cat" in call_kwargs["caption"]
