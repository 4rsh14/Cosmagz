"""Unit and integration tests for Media Vision (Photos, Stickers, GIFs, Videos, Video Notes)."""

from __future__ import annotations

import base64
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from app.utils.media_vision import (
    describe_media_content,
    extract_media_vision,
    process_image_to_jpeg_b64,
)


def _make_dummy_image_bytes(format: str = "PNG") -> bytes:
    mode = "RGB" if format == "JPEG" else "RGBA"
    color = (255, 0, 0) if format == "JPEG" else (255, 0, 0, 255)
    im = Image.new(mode, (100, 100), color=color)
    buf = io.BytesIO()
    im.save(buf, format=format)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Image Processing & Format Conversion Tests
# ---------------------------------------------------------------------------
def test_process_image_to_jpeg_b64():
    png_bytes = _make_dummy_image_bytes("PNG")
    b64, mime = process_image_to_jpeg_b64(png_bytes, "image/png")
    assert mime == "image/jpeg"
    assert isinstance(b64, str)
    raw = base64.b64decode(b64)
    # Check JPEG magic bytes: 0xFF, 0xD8
    assert raw[:2] == b"\xff\xd8"


def test_describe_media_content():
    # Sticker
    m_sticker = MagicMock(sticker=MagicMock(emoji="🔥"), animation=None, video=None, video_note=None, photo=None)
    assert describe_media_content(m_sticker) == "[استیکر تلگرام با ایموجی 🔥]"

    # Animation
    m_anim = MagicMock(sticker=None, animation=MagicMock(caption="خنده"), video=None, video_note=None, photo=None)
    m_anim.caption = "خنده"
    assert describe_media_content(m_anim) == "[گیف / انیمیشن تلگرام]: خنده"

    # Video
    m_video = MagicMock(sticker=None, animation=None, video=MagicMock(), video_note=None, photo=None)
    m_video.caption = ""
    assert describe_media_content(m_video) == "[ویدیو تلگرام]"

    # Video note
    m_vn = MagicMock(sticker=None, animation=None, video=None, video_note=MagicMock(), photo=None)
    assert describe_media_content(m_vn) == "[پیام تصویری دایره‌ای (Video Note)]"

    # None
    assert describe_media_content(None) is None


# ---------------------------------------------------------------------------
# 2. Extract Media Vision from Incoming Message
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_extract_media_vision_sticker():
    mock_bot = AsyncMock()
    mock_bot.get_file.return_value = MagicMock(file_path="stickers/sample.webp")

    webp_bytes = _make_dummy_image_bytes("WEBP")

    async def fake_download(path, buf):
        buf.write(webp_bytes)

    mock_bot.download_file.side_effect = fake_download

    msg = MagicMock(
        bot=mock_bot,
        photo=None,
        sticker=MagicMock(thumbnail=None, file_id="stk_123"),
        animation=None,
        video=None,
        video_note=None,
        reply_to_message=None,
    )

    b64, mime = await extract_media_vision(msg)
    assert b64 is not None
    assert mime == "image/jpeg"


@pytest.mark.asyncio
async def test_extract_media_vision_animation_thumbnail():
    mock_bot = AsyncMock()
    mock_bot.get_file.return_value = MagicMock(file_path="anim/thumb.jpg")

    jpeg_bytes = _make_dummy_image_bytes("JPEG")

    async def fake_download(path, buf):
        buf.write(jpeg_bytes)

    mock_bot.download_file.side_effect = fake_download

    msg = MagicMock(
        bot=mock_bot,
        photo=None,
        sticker=None,
        animation=MagicMock(thumbnail=MagicMock(file_id="thumb_456")),
        video=None,
        video_note=None,
        reply_to_message=None,
    )

    b64, mime = await extract_media_vision(msg)
    assert b64 is not None
    assert mime == "image/jpeg"


@pytest.mark.asyncio
async def test_extract_media_vision_from_replied_video_note():
    mock_bot = AsyncMock()
    mock_bot.get_file.return_value = MagicMock(file_path="vn/thumb.jpg")

    jpeg_bytes = _make_dummy_image_bytes("JPEG")

    async def fake_download(path, buf):
        buf.write(jpeg_bytes)

    mock_bot.download_file.side_effect = fake_download

    # User sent text message replying to a video note
    msg = MagicMock(
        bot=mock_bot,
        photo=None,
        sticker=None,
        animation=None,
        video=None,
        video_note=None,
        reply_to_message=MagicMock(
            photo=None,
            sticker=None,
            animation=None,
            video=None,
            video_note=MagicMock(thumbnail=MagicMock(file_id="vn_thumb")),
        ),
    )

    b64, mime = await extract_media_vision(msg)
    assert b64 is not None
    assert mime == "image/jpeg"


# ---------------------------------------------------------------------------
# 3. Enhanced Image Generation & Multi-Provider Engine Tests
# ---------------------------------------------------------------------------
def test_enhance_image_prompt():
    from app.tools.image_gen import enhance_image_prompt

    # Default enhancement
    p1 = enhance_image_prompt("a cybernetic wolf")
    assert "photorealistic" in p1
    assert "8k" in p1

    # Anime style detection
    p2 = enhance_image_prompt("دختر انیمه ای در باران")
    assert "anime" in p2

    # Pixel art style detection
    p3 = enhance_image_prompt("a castle in pixel art")
    assert "pixel art" in p3

    # Preserves already enhanced prompts without duplicating
    p4 = enhance_image_prompt("a masterpiece photo of nature, 8k resolution")
    assert p4 == "a masterpiece photo of nature, 8k resolution"


@pytest.mark.asyncio
async def test_generate_image_bytes_cloudflare():
    from app.config.settings import Settings
    from app.tools.image_gen import generate_image_bytes

    settings = Settings(
        cloudflare_account_id="cf_acc_123",
        cloudflare_api_token="cf_tok_abc",
        image_generation_provider="cloudflare",
    )

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"content-type": "image/jpeg"}
        mock_resp.content = b"fake_cf_image_bytes"
        mock_client.post = AsyncMock(return_value=mock_resp)
        mock_client.__aenter__.return_value = mock_client
        mock_client_cls.return_value = mock_client

        img_bytes, engine = await generate_image_bytes("cat on mars", settings=settings)
        assert img_bytes == b"fake_cf_image_bytes"
        assert "Cloudflare" in engine


@pytest.mark.asyncio
async def test_generate_image_bytes_huggingface():
    from app.config.settings import Settings
    from app.tools.image_gen import generate_image_bytes

    settings = Settings(
        huggingface_api_token="hf_tok_xyz",
        image_generation_provider="huggingface",
    )

    with patch("httpx.AsyncClient") as mock_client_cls:
        mock_client = AsyncMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"content-type": "image/png"}
        mock_resp.content = b"fake_hf_image_bytes"
        mock_client.post = AsyncMock(return_value=mock_resp)
        mock_client.__aenter__.return_value = mock_client
        mock_client_cls.return_value = mock_client

        img_bytes, engine = await generate_image_bytes("sunset over ocean", settings=settings)
        assert img_bytes == b"fake_hf_image_bytes"
        assert "Hugging Face" in engine
