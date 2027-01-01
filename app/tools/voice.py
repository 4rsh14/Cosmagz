"""Speech-to-text (STT) audio transcription tool for voice messages and audio files."""

from __future__ import annotations

import base64
import io
import ipaddress
import json
import os
import subprocess
import tempfile
from typing import Any
from urllib.parse import urlparse

import httpx

from app.tools.base import DEFAULT_TOOL_HEADERS, Tool, ToolResult, ToolSchema
from app.utils.cache import TTLCache
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

# Global cache for transcribed files: avoids re-downloading or re-transcribing identical voice notes (1-hour TTL)
_transcription_cache = TTLCache(ttl_seconds=3600.0, max_size=512)


def is_local_or_private_url(url: str | None) -> bool:
    """Check if the URL points to localhost or a private LAN IP (must bypass outbound socks proxy)."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if not host:
            return False
        if host in ("localhost", "127.0.0.1", "::1"):
            return True
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_private or ip.is_loopback
        except ValueError:
            return False
    except Exception:
        return False


def normalize_audio_bytes(
    audio_bytes: bytes,
    ext: str = "ogg",
    max_compress_size: int = 4 * 1024 * 1024,
) -> tuple[bytes, str]:
    """Ensure audio data is within safe size limits and in a standard format.

    If size > 4MB or format is non-standard (e.g. m4a, flac, aac), downsamples/compresses via ffmpeg to 48k mono MP3.
    Returns (processed_bytes, format_code) where format_code is 'mp3', 'ogg', 'wav', etc.
    """
    ext = ext.lstrip(".").lower()
    if not audio_bytes:
        return audio_bytes, ext or "ogg"

    # Fast path: already small and in standard format
    if len(audio_bytes) <= max_compress_size and ext in ("mp3", "ogg", "opus", "wav"):
        fmt = "ogg" if ext in ("ogg", "opus") else ext
        return audio_bytes, fmt

    # Compress / convert with ffmpeg if available
    try:
        with tempfile.NamedTemporaryFile(suffix=f".{ext}", delete=False) as tmp_in, \
             tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp_out:
            tmp_in.write(audio_bytes)
            tmp_in.flush()
            in_path = tmp_in.name
            out_path = tmp_out.name

        cmd = [
            "ffmpeg", "-y", "-i", in_path,
            "-ac", "1",
            "-c:a", "libmp3lame",
            "-b:a", "48k",
            out_path,
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25.0)
        if res.returncode == 0:
            with open(out_path, "rb") as f:
                compressed = f.read()
            try:
                os.unlink(in_path)
                os.unlink(out_path)
            except Exception:
                pass
            if compressed:
                return compressed, "mp3"
    except Exception as exc:
        logger.debug("ffmpeg audio normalization skipped: %s", exc)

    fmt = "mp3" if ext in ("mp3", "m4a", "aac") else ("ogg" if ext in ("ogg", "oga", "opus") else "wav")
    return audio_bytes, fmt


class TranscribeVoiceTool(Tool):
    """Tool to transcribe Telegram voice messages and audio files using Whisper or OpenAI-compatible STT."""

    execution_timeout: float = 60.0

    def __init__(self, bot_getter, settings=None, proxy_url: str | None = None) -> None:
        self._bot_getter = bot_getter
        self._settings = settings
        self._proxy = proxy_url.strip() if proxy_url and proxy_url.strip() else None

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="transcribe_voice",
            description=(
                "Transcribe a Telegram voice note or audio file into text using speech-to-text. "
                "Takes a Telegram file_id."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "The Telegram file_id of the voice or audio message to transcribe.",
                    },
                    "language": {
                        "type": "string",
                        "description": "Optional ISO-639-1 language code (e.g. 'fa' for Persian, 'en' for English). Defaults to 'fa'.",
                    },
                    "is_music": {
                        "type": "boolean",
                        "description": "Set to true if this audio file is a song, music track, or contains instruments/background music.",
                    },
                    "prompt": {
                        "type": "string",
                        "description": "Optional guidance or instruction for transcription or audio analysis.",
                    },
                },
                "required": ["file_id"],
            },
        )

    async def execute(
        self,
        *,
        arguments: dict[str, Any],
        user_telegram_id: int | None = None,
        chat_id: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        file_id = (arguments.get("file_id") or "").strip()
        if not file_id:
            return ToolResult(success=False, content="شناسه فایل (file_id) برای رونویسی صوتی الزامی است.")

        language = (arguments.get("language") or "fa").strip()
        is_music = bool(arguments.get("is_music", False))
        prompt_hint = (arguments.get("prompt") or "").strip()

        # Check cache
        cached = _transcription_cache.get(file_id)
        if cached:
            logger.debug("voice transcription cache hit", extra={"file_id": file_id[:16]})
            return ToolResult(
                success=True,
                content=cached,
                metadata={"file_id": file_id, "cached": True},
            )

        bot = self._bot_getter()
        if bot is None:
            return ToolResult(success=False, content="ربات تلگرام در دسترس نیست.")

        # Download file via Telegram Bot API
        try:
            file_info = await bot.get_file(file_id)
        except Exception as exc:
            logger.warning("failed to get telegram file info", extra={"error": str(exc)[:200], "file_id": file_id[:16]})
            return ToolResult(success=False, content=f"خطا در دریافت اطلاعات فایل از تلگرام: {str(exc)[:120]}")

        if not file_info.file_path:
            return ToolResult(success=False, content="مسیر دانلود فایل در سرور تلگرام یافت نشد.")

        max_size_mb = getattr(self._settings, "stt_max_file_size_mb", 20.0) if self._settings else 20.0
        file_size = getattr(file_info, "file_size", 0) or 0
        if file_size > max_size_mb * 1024 * 1024:
            return ToolResult(
                success=False,
                content=f"حجم فایل ({file_size / (1024*1024):.1f}MB) بیشتر از سقف مجاز ({max_size_mb:.0f}MB) است.",
            )

        buffer = io.BytesIO()
        try:
            await bot.download_file(file_info.file_path, buffer)
            audio_bytes = buffer.getvalue()
        except Exception as exc:
            logger.warning("failed to download audio file", extra={"error": str(exc)[:200]})
            return ToolResult(success=False, content=f"خطا در دانلود فایل صوتی: {str(exc)[:120]}")

        if not audio_bytes:
            return ToolResult(success=False, content="فایل صوتی دریافت شده خالی است.")

        # Determine extension and normalize audio
        ext = "ogg"
        fp = (file_info.file_path or "").lower()
        for candidate in (".mp3", ".m4a", ".wav", ".ogg", ".oga", ".opus", ".flac", ".aac"):
            if fp.endswith(candidate):
                ext = candidate.lstrip(".")
                break

        norm_bytes, norm_format = normalize_audio_bytes(audio_bytes, ext=ext)

        # Transcribe: Check if explicit external Whisper endpoint is configured
        stt_base = getattr(self._settings, "stt_base_url", None) if self._settings else None
        llm_base = (getattr(self._settings, "llm_base_url", None) if self._settings else None) or "http://192.168.1.20:3000/v1"
        api_key = (
            getattr(self._settings, "stt_api_key", None)
            or getattr(self._settings, "llm_api_key", None)
            or getattr(self._settings, "openai_api_key", None)
        ) if self._settings else None
        timeout_s = (getattr(self._settings, "stt_timeout_seconds", None) if self._settings else None) or 45.0

        transcript: str | None = None

        # 1. If dedicated STT endpoint is explicitly configured (and not the same as LLM base):
        if stt_base and stt_base.rstrip("/") != llm_base.rstrip("/"):
            try:
                transcript = await self._transcribe_whisper(
                    audio_bytes=norm_bytes,
                    format_name=norm_format,
                    language=language,
                    base_url=stt_base,
                    api_key=api_key,
                    timeout_s=timeout_s,
                )
            except Exception as exc:
                logger.warning(
                    "explicit whisper stt endpoint failed, falling back to multimodal llm",
                    extra={"error": str(exc)[:200]},
                )

        # 2. Use multimodal LLM STT (codekesh / Gemini / OpenAI input_audio)
        if not transcript:
            try:
                transcript = await self._transcribe_multimodal_llm(
                    audio_bytes=norm_bytes,
                    format_name=norm_format,
                    is_music=is_music,
                    prompt_hint=prompt_hint,
                    base_url=llm_base,
                    api_key=api_key,
                    timeout_s=timeout_s,
                )
            except Exception as exc:
                logger.warning("multimodal llm audio transcription failed", extra={"error": str(exc)[:200]})
                return ToolResult(success=False, content=f"خطا در پردازش فایل صوتی: {type(exc).__name__}")

        if not transcript:
            return ToolResult(success=False, content="متنی از فایل صوتی تشخیص داده نشد.")

        # Cache valid transcript
        _transcription_cache.set(file_id, transcript)

        return ToolResult(
            success=True,
            content=transcript,
            metadata={"file_id": file_id, "cached": False, "format": norm_format},
        )

    async def _transcribe_whisper(
        self,
        *,
        audio_bytes: bytes,
        format_name: str,
        language: str,
        base_url: str,
        api_key: str | None,
        timeout_s: float,
    ) -> str | None:
        """Call standard OpenAI-compatible /audio/transcriptions endpoint."""
        endpoint = base_url.rstrip("/")
        if not endpoint.endswith("/audio/transcriptions"):
            if endpoint.endswith("/v1"):
                endpoint = f"{endpoint}/audio/transcriptions"
            else:
                endpoint = f"{endpoint}/v1/audio/transcriptions"

        headers = dict(DEFAULT_TOOL_HEADERS)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        model = (getattr(self._settings, "stt_model", None) if self._settings else None) or "whisper-1"
        files = {"file": (f"audio.{format_name}", audio_bytes, f"audio/{format_name}")}
        data = {"model": model, "language": language}

        # Bypass proxy for local LAN / loopback addresses to prevent RemoteProtocolError / ReadError
        proxy = None if is_local_or_private_url(endpoint) else self._proxy
        timeout = httpx.Timeout(timeout_s, connect=min(10.0, timeout_s))
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)

        async with httpx.AsyncClient(timeout=timeout, headers=headers, proxy=proxy, limits=limits) as client:
            try:
                resp = await client.post(endpoint, files=files, data=data)
                resp.raise_for_status()
            except httpx.TimeoutException as exc:
                logger.warning("whisper request timed out: %s", exc)
                raise
            except httpx.HTTPStatusError as exc:
                logger.warning("whisper HTTP error %s: %s", exc.response.status_code, exc)
                raise
            except httpx.RequestError as exc:
                logger.warning("whisper network error: %s", exc)
                raise
            res_data = resp.json()
            return (res_data.get("text") or "").strip()

    async def _transcribe_multimodal_llm(
        self,
        *,
        audio_bytes: bytes,
        format_name: str,
        is_music: bool,
        prompt_hint: str,
        base_url: str,
        api_key: str | None,
        timeout_s: float,
    ) -> str | None:
        """Transcribe or analyze audio using the multimodal LLM endpoint via input_audio."""
        endpoint = f"{base_url.rstrip('/')}/chat/completions"
        headers = dict(DEFAULT_TOOL_HEADERS)
        headers["Content-Type"] = "application/json"
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        model = (getattr(self._settings, "llm_model", None) if self._settings else None) or "codekesh"

        if is_music:
            system_msg = (
                "شما دستیار دقیق تحلیل و پیاده‌سازی فایل‌های صوتی و موسیقی هستید. "
                "اگر این قطعه دارای کلام و شعر/متن آهنگ است، متن آن را به دقت بنویس. "
                "اگر موسیقی بی‌کلام یا ساز/افکت است، ژانر، حس، سازها یا موضوع آن را بیان کن. "
                "پاسخ را تمیز، مستقیم و بدون پیش‌درآمد بنویس."
            )
            user_msg = prompt_hint or "متن شعر یا توضیحات این قطعه صوتی/موسیقی را بنویس."
        else:
            system_msg = (
                "وظیفه شما فقط و فقط پیاده‌سازی دقیق گفتار به متن (STT) برای این فایل صوتی است. "
                "متن صحبت‌شده را عینا به همان زبانی که گفته شده (ترجیحاً فارسی) بنویس. "
                "از آوردن هرگونه توضیح اضافی، پیش‌درآمد، نظر شخصی یا علامت نقل‌قول خودداری کن."
            )
            user_msg = prompt_hint or "متن این صوت را پیاده‌سازی کن."

        b64_audio = base64.b64encode(audio_bytes).decode()
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_msg},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_msg},
                        {
                            "type": "input_audio",
                            "input_audio": {"data": b64_audio, "format": format_name},
                        },
                    ],
                },
            ],
            "temperature": 0.1,
            "max_tokens": 1200,
            "stream": False,
        }

        # Bypass proxy for local LAN / loopback addresses
        proxy = None if is_local_or_private_url(endpoint) else self._proxy
        timeout = httpx.Timeout(timeout_s, connect=min(10.0, timeout_s))
        limits = httpx.Limits(max_keepalive_connections=20, max_connections=50)

        async with httpx.AsyncClient(timeout=timeout, headers=headers, proxy=proxy, limits=limits) as client:
            try:
                resp = await client.post(endpoint, json=payload)
                resp.raise_for_status()
            except httpx.TimeoutException as exc:
                logger.warning("multimodal LLM request timed out: %s", exc)
                raise
            except httpx.HTTPStatusError as exc:
                logger.warning("multimodal LLM HTTP error %s: %s", exc.response.status_code, exc)
                raise
            except httpx.RequestError as exc:
                logger.warning("multimodal LLM network error: %s", exc)
                raise

            # Handle both SSE streamed responses (codekesh/proxies) and standard JSON
            resp_text = resp.text.strip()
            transcript = ""

            if "data:" in resp_text:
                for line in resp_text.splitlines():
                    line = line.strip()
                    if line.startswith("data:") and line != "data: [DONE]":
                        data_str = line[5:].strip()
                        try:
                            chunk = json.loads(data_str)
                            choices = chunk.get("choices", [])
                            if choices:
                                delta = choices[0].get("delta") or choices[0].get("message") or {}
                                c = delta.get("content") or ""
                                if c:
                                    transcript += c
                        except Exception:
                            pass
            else:
                try:
                    res_json = resp.json()
                    # Check text field first (compatible with Whisper mocks)
                    if "text" in res_json and res_json["text"]:
                        transcript = res_json["text"]
                    else:
                        choices = res_json.get("choices") or []
                        if choices:
                            msg = choices[0].get("message", {})
                            transcript = msg.get("content") or ""
                except Exception:
                    transcript = resp_text

            clean = transcript.strip()
            if clean.startswith('"') and clean.endswith('"'):
                clean = clean[1:-1].strip()
            if clean.startswith("«") and clean.endswith("»"):
                clean = clean[1:-1].strip()
            return clean or None

    async def close(self) -> None:
        pass
