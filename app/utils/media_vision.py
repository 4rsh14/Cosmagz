"""Media extraction and Vision preparation for Telegram messages.

Supports extracting clean Vision-compatible JPEG base64 images from:
- Photos (Telegram photo sizes)
- Stickers (static WebP stickers and animated/video sticker thumbnails)
- Animations / GIFs (thumbnail or ffmpeg-extracted first frame)
- Videos & Video Notes (thumbnail or ffmpeg-extracted first frame)
- Replied messages containing any of the above media types.
"""

from __future__ import annotations

import asyncio
import base64
import io
import shutil
from typing import Any

from aiogram import Bot
from aiogram.types import Message, PhotoSize

from app.utils.logging_setup import get_logger

logger = get_logger("app.utils.media_vision")


def process_image_to_jpeg_b64(
    raw_bytes: bytes, original_mime: str = "image/jpeg"
) -> tuple[str, str]:
    """Convert any image bytes (WebP, PNG, etc.) to RGB JPEG base64 string for Vision LLMs."""
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(raw_bytes))
        if im.mode in ("RGBA", "P", "LA"):
            im = im.convert("RGB")
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=85)
        jpeg_bytes = out.getvalue()
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        return b64, "image/jpeg"
    except Exception as exc:
        logger.debug("Pillow image conversion fallback: %s", exc)
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        return b64, original_mime


async def extract_frame_with_ffmpeg(video_bytes: bytes) -> bytes | None:
    """Extract the first video frame as JPEG using ffmpeg via pipe."""
    if not shutil.which("ffmpeg") or not video_bytes:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-i",
            "pipe:0",
            "-vframes",
            "1",
            "-f",
            "image2",
            "-c:v",
            "mjpeg",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(input=video_bytes), timeout=5.0)
        if proc.returncode == 0 and stdout:
            return stdout
    except Exception as exc:
        logger.debug("ffmpeg frame extraction failed: %s", exc)
    return None


async def _download_file_bytes(bot: Bot, file_id: str) -> bytes | None:
    """Download Telegram file by file_id into in-memory bytes."""
    try:
        file_info = await bot.get_file(file_id)
        if not file_info.file_path:
            return None
        buf = io.BytesIO()
        await bot.download_file(file_info.file_path, buf)
        raw = buf.getvalue()
        return raw if raw else None
    except Exception as exc:
        logger.warning("failed to download Telegram file %s: %s", file_id, exc)
        return None


async def extract_media_vision(
    message: Message,
) -> tuple[str | None, str | None]:
    """Extract an image representation from message or replied message for Vision LLM models.

    Returns:
        (image_base64, image_mime_type) or (None, None)
    """
    bot = message.bot
    if bot is None:
        return None, None

    # Inspect the message itself, and fall back to replied message if present
    for target in (message, message.reply_to_message):
        if target is None:
            continue

        # 1. Photo (pick highest resolution size)
        if target.photo:
            try:
                photo_size: PhotoSize = target.photo[-1]
                raw = await _download_file_bytes(bot, photo_size.file_id)
                if raw:
                    return process_image_to_jpeg_b64(raw, "image/jpeg")
            except Exception as exc:
                logger.warning("error extracting photo: %s", exc)

        # 2. Sticker (static WebP or animated/video thumbnail)
        if target.sticker:
            try:
                thumb = target.sticker.thumbnail
                file_id = thumb.file_id if thumb else target.sticker.file_id
                raw = await _download_file_bytes(bot, file_id)
                if raw:
                    return process_image_to_jpeg_b64(raw, "image/webp")
            except Exception as exc:
                logger.warning("error extracting sticker: %s", exc)

        # 3. Animation / GIF
        if target.animation:
            try:
                thumb = target.animation.thumbnail
                if thumb:
                    raw = await _download_file_bytes(bot, thumb.file_id)
                    if raw:
                        return process_image_to_jpeg_b64(raw, "image/jpeg")

                # If thumbnail missing and animation < 10MB, extract frame with ffmpeg
                if (target.animation.file_size or 0) <= 10 * 1024 * 1024:
                    raw_anim = await _download_file_bytes(bot, target.animation.file_id)
                    if raw_anim:
                        frame_bytes = await extract_frame_with_ffmpeg(raw_anim)
                        if frame_bytes:
                            return process_image_to_jpeg_b64(frame_bytes, "image/jpeg")
            except Exception as exc:
                logger.warning("error extracting animation: %s", exc)

        # 4. Video
        if target.video:
            try:
                thumb = target.video.thumbnail
                if thumb:
                    raw = await _download_file_bytes(bot, thumb.file_id)
                    if raw:
                        return process_image_to_jpeg_b64(raw, "image/jpeg")

                # If thumbnail missing and video < 15MB, extract frame with ffmpeg
                if (target.video.file_size or 0) <= 15 * 1024 * 1024:
                    raw_vid = await _download_file_bytes(bot, target.video.file_id)
                    if raw_vid:
                        frame_bytes = await extract_frame_with_ffmpeg(raw_vid)
                        if frame_bytes:
                            return process_image_to_jpeg_b64(frame_bytes, "image/jpeg")
            except Exception as exc:
                logger.warning("error extracting video: %s", exc)

        # 5. Video Note (circular video)
        if target.video_note:
            try:
                thumb = target.video_note.thumbnail
                if thumb:
                    raw = await _download_file_bytes(bot, thumb.file_id)
                    if raw:
                        return process_image_to_jpeg_b64(raw, "image/jpeg")

                # If thumbnail missing and video note < 15MB
                if (target.video_note.file_size or 0) <= 15 * 1024 * 1024:
                    raw_vn = await _download_file_bytes(bot, target.video_note.file_id)
                    if raw_vn:
                        frame_bytes = await extract_frame_with_ffmpeg(raw_vn)
                        if frame_bytes:
                            return process_image_to_jpeg_b64(frame_bytes, "image/jpeg")
            except Exception as exc:
                logger.warning("error extracting video_note: %s", exc)

    return None, None


def describe_media_content(message: Message | None) -> str | None:
    """Generate descriptive text label for Telegram media if message has no explicit caption/text."""
    if message is None:
        return None

    if message.sticker:
        emoji_part = f" با ایموجی {message.sticker.emoji}" if message.sticker.emoji else ""
        return f"[استیکر تلگرام{emoji_part}]"
    if message.animation:
        caption = (message.caption or "").strip()
        return f"[گیف / انیمیشن تلگرام]{': ' + caption if caption else ''}"
    if message.video:
        caption = (message.caption or "").strip()
        return f"[ویدیو تلگرام]{': ' + caption if caption else ''}"
    if message.video_note:
        return "[پیام تصویری دایره‌ای (Video Note)]"
    if message.photo:
        caption = (message.caption or "").strip()
        return f"[تصویر / عکس ارسالی]{': ' + caption if caption else ''}"
    if message.voice:
        caption = (message.caption or "").strip()
        dur = f" ({message.voice.duration} ثانیه)" if message.voice.duration else ""
        return f"[پیام صوتی / ویس تلگرام{dur}]{': ' + caption if caption else ''}"
    if message.audio:
        performer = message.audio.performer or ""
        title = message.audio.title or message.audio.file_name or "صوت"
        name = f"{performer} - {title}" if performer and title else (title or performer)
        dur = f" ({message.audio.duration // 60}:{message.audio.duration % 60:02d})" if message.audio.duration else ""
        caption = (message.caption or "").strip()
        return f"[فایل صوتی/موسیقی «{name}»{dur}]{': ' + caption if caption else ''}"
    return None
