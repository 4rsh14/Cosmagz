"""Text-to-Speech tool for Cosmagz.

Allows the AI model to synthesize spoken answers and deliver them as Telegram voice notes.
"""

from __future__ import annotations

from typing import Any, Callable

from aiogram import Bot
from aiogram.types import BufferedInputFile

from app.services.tts import TTSService
from app.tools.base import Tool, ToolResult, ToolSchema
from app.utils.logging_setup import get_logger

logger = get_logger(__name__)


class SendVoiceResponseTool(Tool):
    """Tool to generate speech and send a voice note directly to the chat."""

    def __init__(
        self,
        bot_getter: Callable[[], Bot],
        tts_service: TTSService | None = None,
    ) -> None:
        self._bot_getter = bot_getter
        self._tts = tts_service or TTSService()

    @property
    def schema(self) -> ToolSchema:
        return ToolSchema(
            name="send_voice_response",
            description=(
                "Synthesize and send a spoken Telegram voice note (پیام صوتی / ویس) to the user with natural Persian or English voice. "
                "You MUST call this tool whenever the user explicitly asks for a voice message, says 'با ویس بگو', 'ویس بده', 'ویس بفرست', "
                "or asks you to speak aloud."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "The exact natural spoken text to say in the voice message (no markdown, no asterisks, no code syntax).",
                    },
                    "voice": {
                        "type": "string",
                        "description": "Optional voice choice: 'dilara' (female Persian, default), 'farid' (male Persian), 'jenny' (English female), 'guy' (English male).",
                    },
                },
                "required": ["text"],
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
        if chat_id is None:
            return ToolResult(success=False, content="شناسه چت برای ارسال ویس مشخص نیست.")

        text = (arguments.get("text") or "").strip()
        if not text:
            return ToolResult(success=False, content="متن پیام صوتی نباید خالی باشد.")

        voice = arguments.get("voice")

        try:
            audio_bytes = await self._tts.synthesize(text, voice=voice)
            if not audio_bytes:
                return ToolResult(success=False, content="خطا در ساخت فایل صوتی.")

            bot = self._bot_getter()
            thread_id = (metadata or {}).get("message_thread_id")

            voice_file = BufferedInputFile(audio_bytes, filename="voice.mp3")
            kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                "voice": voice_file,
            }
            if thread_id is not None:
                kwargs["message_thread_id"] = thread_id

            await bot.send_voice(**kwargs)
            return ToolResult(
                success=True,
                content="پیام صوتی (ویس) با موفقیت تولید و در چت ارسال شد.",
            )
        except Exception as exc:
            logger.warning("send_voice_response failed: %s", exc)
            return ToolResult(
                success=False,
                content=f"خطا در ارسال پیام صوتی: {type(exc).__name__}",
            )
