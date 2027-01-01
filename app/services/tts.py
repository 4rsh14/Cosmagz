"""Text-to-Speech (TTS) service using Edge-TTS for natural Persian and English speech.
"""

from __future__ import annotations

import re
from typing import Any

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

# High quality neural voices
DEFAULT_VOICE_FA_FEMALE = "fa-IR-DilaraNeural"
DEFAULT_VOICE_FA_MALE = "fa-IR-FaridNeural"
DEFAULT_VOICE_EN_FEMALE = "en-US-JennyNeural"
DEFAULT_VOICE_EN_MALE = "en-US-GuyNeural"

_PERSIAN_CHAR_REGEX = re.compile(r"[\u0600-\u06FF]")


def is_persian_text(text: str) -> bool:
    """Check if the text contains Persian/Arabic script characters."""
    return bool(_PERSIAN_CHAR_REGEX.search(text))


def clean_text_for_speech(text: str) -> str:
    """Clean markdown, links, code blocks, and brackets to produce natural speech."""
    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", " کد برنامه نویسی حذف شد ", text)
    text = re.sub(r"`.*?`", "", text)
    # Remove markdown links [title](url) -> title
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    # Remove standalone URLs
    text = re.sub(r"https?://\S+", "", text)
    # Remove markdown formatting characters (*, _, ~, #, >, -)
    text = re.sub(r"[*_~#>•\-]+", " ", text)
    # Remove bracketed tags like [message_id: ...]
    text = re.sub(r"\[.*?\]", "", text)
    # Collapse multiple whitespaces
    text = re.sub(r"\s+", " ", text).strip()
    return text


class TTSService:
    """Edge-TTS speech synthesis service."""

    def __init__(self, default_rate: str = "+0%", default_pitch: str = "+0Hz") -> None:
        self._rate = default_rate
        self._pitch = default_pitch

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        rate: str | None = None,
    ) -> bytes | None:
        """Synthesize text into speech audio bytes (MP3 format)."""
        import edge_tts

        clean_text = clean_text_for_speech(text)
        if not clean_text:
            return None

        # Truncate text if excessively long (e.g., max 1500 chars for speech)
        if len(clean_text) > 1500:
            clean_text = clean_text[:1400] + "..."

        if not voice:
            if is_persian_text(clean_text):
                voice = DEFAULT_VOICE_FA_FEMALE
            else:
                voice = DEFAULT_VOICE_EN_FEMALE
        elif voice.lower() in ("farid", "male", "مرد"):
            voice = DEFAULT_VOICE_FA_MALE
        elif voice.lower() in ("dilara", "female", "زن"):
            voice = DEFAULT_VOICE_FA_FEMALE
        elif voice.lower() in ("guy", "en_male"):
            voice = DEFAULT_VOICE_EN_MALE
        elif voice.lower() in ("jenny", "en_female"):
            voice = DEFAULT_VOICE_EN_FEMALE

        rate_val = rate or self._rate

        try:
            comm = edge_tts.Communicate(
                text=clean_text,
                voice=voice,
                rate=rate_val,
                pitch=self._pitch,
            )
            audio_chunks = []
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    audio_chunks.append(chunk["data"])

            if not audio_chunks:
                return None
            return b"".join(audio_chunks)
        except Exception as exc:
            logger.warning("TTS synthesis failed for voice %s: %s", voice, exc)
            return None
