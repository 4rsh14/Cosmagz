"""Rule-based memory extraction (bilingual FA/EN, deterministic).

Decides which user statements are worth remembering long-term
(«من پایتون رو دوست دارم» yes — «امروز خسته‌ام» no). Matching runs on the
normalized text; the produced fact keeps the user's original wording.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.utils.text import normalize_for_matching

_SECRET_MARKERS = (
    "password", "passwd", "api_key", "apikey", "token", "secret",
    "رمز", "پسورد", "توکن", "کلمه عبور",
)

_TOPIC_STOP = re.compile(r"[.!؟?،؛;\n]")
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class ExtractedCandidate:
    content: str
    importance: float
    memory_key: str | None


def _clean_topic(raw: str) -> str:
    topic = _TOPIC_STOP.split(raw, maxsplit=1)[0]
    topic = _WHITESPACE.sub(" ", topic).strip(" ،,.!؟?-")
    return topic[:80].strip()


def _contains_secret(text: str) -> bool:
    normalized = normalize_for_matching(text)
    return any(marker in normalized for marker in _SECRET_MARKERS)


# --- Persian patterns -------------------------------------------------------

_FA_NAME_RE = re.compile(
    r"(?:اسمم|نامم)\s+(?:هست|ه|است)?\s*([^\d.,!?؟\n]{2,40})", re.UNICODE
)
_FA_CALL_ME_RE = re.compile(r"(?:به من بگو|صدایم کن)\s+([^\d.,!?؟\n]{2,40})", re.UNICODE)
_FA_LIKE_RE = re.compile(
    r"(?:عاشق\s+([^،.!?؟\n]{2,60}))|(?:(?:واقعاً|خیلی|خیل)?\s*(?:دوست دارم|دوستش دارم|می‌پسندم|میپسندم)\s*(?:[^،]{0,12}?)\s*([^،.!?؟\n]{2,60}))",
    re.UNICODE,
)
_FA_DISLIKE_RE = re.compile(
    r"(?:نفرتم از\s+([^،.!?؟\n]{2,60})|متنفرم\s+(?:از\s+)?([^،.!?؟\n]{2,60})|([^،.!?؟\n]{2,60})\s*(?:دوست ندارم|بدم میاد))",
    re.UNICODE,
)
_FA_WORK_RE = re.compile(r"(?:کار می‌کنم|کار میکنم)(?:\s+به\s+عنوان|\s+روی)?\s+([^،.!?؟\n]{2,60})", re.UNICODE)
_FA_AM_A_RE = re.compile(r"من\s+(?:یک\s+)?([\w\u0600-\u06FF\u200c]+\s?(?:هستم|ام|ئم)|برنامه‌نویسم|معلمم|دانشجو هستم|مهندسم|پزشکم)", re.UNICODE)
_FA_LEARNING_RE = re.compile(
    r"(?:دارم|در حال)\s+(?:یاد می‌گیرم|یادگیری)\s*([^،.!?؟\n]{2,60})|در حال\s+(?:ساخت|توسعه)\s+([^،.!?؟\n]{2,60})",
    re.UNICODE,
)

# --- English patterns --------------------------------------------------------

_EN_NAME_RE = re.compile(r"(?:my name is|i am called|call me)\s+([A-Za-z\u0600-\u06FF][\w\u0600-\u06FF ]{1,39})", re.IGNORECASE)
_EN_LIKE_RE = re.compile(
    r"i\s+(?:really\s+)?(?:like|love|enjoy)\s+([^,.!?;\n]{2,60})", re.IGNORECASE
)
_EN_DISLIKE_RE = re.compile(
    r"i\s+(?:hate|dislike|can'?t stand)\s+([^,.!?;\n]{2,60})", re.IGNORECASE
)
_EN_WORK_RE = re.compile(r"i\s+work\s+(?:as|on)\s+([^,.!?;\n]{2,60})", re.IGNORECASE)
_EN_AM_A_RE = re.compile(r"i\s+am\s+(?:a|an)\s+([a-z][\w ]{2,50})", re.IGNORECASE)
_EN_LEARNING_RE = re.compile(
    r"i(?:'m| am)\s+(?:currently\s+)?(?:learning|building|working on)\s+([^,.!?;\n]{2,60})", re.IGNORECASE
)


def _first_group(*groups: str | None) -> str | None:
    for group in groups:
        if group and group.strip():
            return _clean_topic(group)
    return None


class ExtractionEngine:
    """Deterministic candidate extractor; never performs I/O."""

    def extract(self, user_text: str) -> list[ExtractedCandidate]:
        if not user_text or len(user_text.strip()) < 4:
            return []
        if _contains_secret(user_text):
            return []

        candidates: list[ExtractedCandidate] = []
        seen_keys: set[str] = set()

        def add(content: str, importance: float, key: str | None) -> None:
            content = content.strip()
            if not content or "?" in content or "؟" in content:
                return
            if key is not None:
                if key in seen_keys:
                    return
                seen_keys.add(key)
            candidates.append(ExtractedCandidate(content=content, importance=importance, memory_key=key))

        # Preferred name (highest value)
        match = _FA_NAME_RE.search(user_text) or _EN_NAME_RE.search(user_text) or _FA_CALL_ME_RE.search(user_text)
        if match:
            name = _clean_topic(match.group(1))
            if name:
                add(f"prefers to be called {name}", 0.9, "preferred_name")

        # Likes / dislikes
        match = _FA_LIKE_RE.search(user_text) or _EN_LIKE_RE.search(user_text)
        if match:
            topic = _first_group(*match.groups())
            if topic:
                add(f"likes {topic}", 0.65, f"likes:{normalize_for_matching(topic)}")

        match = _FA_DISLIKE_RE.search(user_text) or _EN_DISLIKE_RE.search(user_text)
        if match:
            topic = _first_group(*match.groups())
            if topic:
                add(f"dislikes {topic}", 0.70, f"dislikes:{normalize_for_matching(topic)}")

        # Occupation / role
        match = _EN_AM_A_RE.search(user_text) or _FA_AM_A_RE.search(user_text)
        if match:
            role = _first_group(*match.groups())
            if role:
                add(f"is a {role}", 0.70, "profile")

        match = _EN_WORK_RE.search(user_text) or _FA_WORK_RE.search(user_text)
        if match:
            work = _first_group(*match.groups())
            if work:
                add(f"works on/as {work}", 0.70, "profile")

        # Projects & learning goals
        match = _EN_LEARNING_RE.search(user_text) or _FA_LEARNING_RE.search(user_text)
        if match:
            project = _first_group(*match.groups())
            if project:
                add(f"working on/learning: {project}", 0.60, "project")

        return candidates[:3]