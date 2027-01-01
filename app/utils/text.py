"""Persian/Arabic-aware text utilities.

Rules:
- Raw user text is stored and logged exactly as received (UTF-8 preserved).
- Normalization is used ONLY for matching (triggers, dedupe, retrieval) and
  never replaces the original text in storage or prompts.
- Zero-width non-joiner (U+200C, نیم‌فاصله) is significant in Persian and is
  never stripped from user-facing content.
"""

from __future__ import annotations

import re
import unicodedata

# Arabic -> Persian character folding (matching only)
_CHAR_FOLD = str.maketrans(
    {
        "ي": "ی",  # arabic yeh -> farsi yeh
        "ك": "ک",  # arabic kaf -> keheh
        "ﻻ": "لا",  # ligature lam-alef
        "ۀ": "ه",
        "ة": "ه",
        "أ": "ا",
        "إ": "ا",
        "ٱ": "ا",
        "ؤ": "و",
        "ئ": "ی",
        # Arabic-Indic digits -> ASCII
        "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
        "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
        # Extended Arabic-Indic (Persian) digits -> ASCII
        "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
        "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    }
)

# Arabic diacritics (tashkeel) + superscript alef — removed for matching only
_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u06D6-\u06ED]")

_ZWNJ = "\u200c"
_TATWEEL = "\u0640"
_WHITESPACE_RE = re.compile(r"\s+")

# Persian script detection
_PERSIAN_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")

# Thinking/reasoning block patterns emitted by reasoning models (DeepSeek-R1,
# QwQ, o1/o3-style local servers, etc.).  Stripped from LLM output before
# delivery so users never see internal chain-of-thought.
_THINKING_BLOCK_RES = [
    re.compile(r"<think[^>]*>.*?</think>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<thinking[^>]*>.*?</thinking>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<reasoning[^>]*>.*?</reasoning>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<thought[^>]*>.*?</thought>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<internal_thinking[^>]*>.*?</internal_thinking>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<chain_of_thought[^>]*>.*?</chain_of_thought>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<reflection[^>]*>.*?</reflection>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<analysis[^>]*>.*?</analysis>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<step_by_step[^>]*>.*?</step_by_step>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<inner_monologue[^>]*>.*?</inner_monologue>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<scratchpad[^>]*>.*?</scratchpad>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<plan[^>]*>.*?</plan>", re.DOTALL | re.IGNORECASE),
    # Unclosed tags at end of response (truncated generation)
    re.compile(r"<think[^>]*>[^<]*(?:<(?!/think>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<thinking[^>]*>[^<]*(?:<(?!/thinking>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<reasoning[^>]*>[^<]*(?:<(?!/reasoning>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<thought[^>]*>[^<]*(?:<(?!/thought>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<internal_thinking[^>]*>[^<]*(?:<(?!/internal_thinking>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<chain_of_thought[^>]*>[^<]*(?:<(?!/chain_of_thought>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<reflection[^>]*>[^<]*(?:<(?!/reflection>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<analysis[^>]*>[^<]*(?:<(?!/analysis>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<step_by_step[^>]*>[^<]*(?:<(?!/step_by_step>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<inner_monologue[^>]*>[^<]*(?:<(?!/inner_monologue>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<scratchpad[^>]*>[^<]*(?:<(?!/scratchpad>)[^<]*)*", re.DOTALL | re.IGNORECASE),
    re.compile(r"<plan[^>]*>[^<]*(?:<(?!/plan>)[^<]*)*", re.DOTALL | re.IGNORECASE),
]

_DETAILS_METADATA_RE = re.compile(
    r"<details[^>]*>\s*<summary[^>]*>.*?</summary>\s*<pre[^>]*>.*?</pre>\s*</details>",
    re.DOTALL | re.IGNORECASE,
)
_ANY_DETAILS_WITH_REQUEST_ID_RE = re.compile(
    r"<details[^>]*>(?:(?!</details>).)*?(?:Response ID|Request ID)(?:(?!</details>).)*?</details>",
    re.DOTALL | re.IGNORECASE | re.IGNORECASE,
)
_DETAILS_METADATA_ESCAPED_RE = re.compile(
    r"&lt;details[^&]*&gt;\s*&lt;summary[^&]*&gt;.*?&lt;/summary&gt;\s*"
    r"&lt;pre[^&]*&gt;.*?&lt;/pre&gt;\s*&lt;/details&gt;",
    re.DOTALL | re.IGNORECASE,
)
_ANY_ESCAPED_DETAILS_WITH_REQUEST_ID_RE = re.compile(
    r"&lt;details[^&]*&gt;(?:(?!&lt;/details&gt;).)*?(?:Response ID|Request ID)(?:(?!&lt;/details&gt;).)*?&lt;/details&gt;",
    re.DOTALL | re.IGNORECASE,
)


def normalize_for_matching(text: str) -> str:
    """Normalize text for comparison/trigger matching.

    Never use the result as replacement for the original stored text.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_CHAR_FOLD)
    text = _DIACRITICS_RE.sub("", text)
    # Matching-only folding: نیم‌فاصله and tatweel are stripped so that
    # «کسم‌گز» matches «کسمگز». Stored text is NEVER altered this way.
    text = text.replace(_ZWNJ, "").replace(_TATWEEL, "")
    text = text.casefold()
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def contains_trigger_word(text: str, names: list[str]) -> bool:
    """Return True if any of ``names`` appears as a standalone word in ``text``.

    Matches whether the trigger word is at the start or anywhere mid-sentence.
    Word boundaries are Unicode-aware.
    """
    if not text or not names:
        return False
    normalized = normalize_for_matching(text)
    for name in names:
        token = normalize_for_matching(name)
        if not token:
            continue
        pattern = r"(?<![\w" + _ZWNJ + r"])" + re.escape(token) + r"(?![\w" + _ZWNJ + r"])"
        if re.search(pattern, normalized, flags=re.UNICODE):
            return True
    return False


def detect_language(text: str) -> str:
    """Very small language detector: 'fa' when Persian letters dominate."""
    if not text:
        return "en"
    persian = len(_PERSIAN_RE.findall(text))
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    if persian == 0 and latin == 0:
        return "en"
    return "fa" if persian >= max(latin, 1) else "en"


def estimate_tokens(text: str) -> int:
    """Conservative token estimate for mixed Persian/English text.

    Persian averages ~2 chars/token, English ~4; we assume ~3 overall which
    slightly over-counts English and under-counts nothing in practice.
    """
    if not text:
        return 0
    return max(1, (len(text) + 2) // 3)


def extract_details_and_thinking(text: str) -> tuple[str, str | None]:
    """Separate user-visible answer from hidden thinking/details/metadata blocks.

    Returns a tuple of ``(clean_text, extracted)`` where:
    - ``clean_text`` is the text with all thinking/reasoning/metadata blocks
      removed, blank lines collapsed, and leading/trailing whitespace stripped.
    - ``extracted`` is the concatenated content of all removed blocks (preserving
      original tag wrappers for logging/internal inspection), or ``None`` when no
      blocks were found.
    """
    if not text:
        return (text, None)

    collected_parts: list[str] = []
    cleaned = text

    for pattern in _THINKING_BLOCK_RES:
        matches = pattern.findall(cleaned)
        if matches:
            collected_parts.extend(matches)
            cleaned = pattern.sub("", cleaned)

    for pattern in (_DETAILS_METADATA_RE, _ANY_DETAILS_WITH_REQUEST_ID_RE):
        matches = pattern.findall(cleaned)
        if matches:
            collected_parts.extend(matches)
            cleaned = pattern.sub("", cleaned)

    for pattern in (_DETAILS_METADATA_ESCAPED_RE, _ANY_ESCAPED_DETAILS_WITH_REQUEST_ID_RE):
        matches = pattern.findall(cleaned)
        if matches:
            collected_parts.extend(matches)
            cleaned = pattern.sub("", cleaned)

    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    extracted = "\n\n".join(collected_parts).strip() if collected_parts else None
    return (cleaned, extracted)


def strip_thinking_blocks(text: str) -> str:
    """Remove model thinking/reasoning blocks from LLM output.

    Handles <think>, <thinking>, <reasoning>, <thought> tags (case-insensitive, with/without attributes).
    Also handles unclosed tags at end of truncated responses. Strips API metadata
    (<details><summary></summary><pre>Response ID...</pre></details>). Collapses
    resulting blank lines and strips leading/trailing whitespace.
    """
    if not text:
        return text
    cleaned, _ = extract_details_and_thinking(text)
    return cleaned


def format_display_name(
    first_name: str | None, last_name: str | None, fallback: str | None = None
) -> str | None:
    """Format user first/last name into a full display name with optional fallback."""
    parts = [p.strip() for p in (first_name, last_name) if p and p.strip()]
    if parts:
        return " ".join(parts)
    return fallback


TELEGRAM_STANDARD_REACTIONS: frozenset[str] = frozenset(
    {
        "👍", "👎", "❤️", "🔥", "🥰", "👏", "😁", "🤔", "🤯", "😱",
        "🤬", "😢", "🎉", "🤩", "🤮", "💩", "🙏", "👌", "🕊", "🤡",
        "🥱", "🥴", "😍", "🐳", "❤️‍🔥", "🌚", "🌭", "💯", "🤣", "⚡",
        "🍌", "🏆", "💔", "🤨", "😐", "🍓", "🍾", "💋", "🖕", "😈",
        "😴", "😭", "🤓", "👻", "👨‍💻", "👀", "🎃", "🙈", "😇", "😨",
        "🤝", "✍️", "🤗", "🫡", "🎅", "🎄", "☃️", "💅", "🤪", "🗿",
        "🆒", "💘", "🙉", "🦄", "😘", "💊", "🙊", "😎", "👾", "🤷‍♂️",
        "🤷", "🤷‍♀️", "😡",
    }
)

EMOJI_MAPPING: dict[str, str] = {
    "🚀": "🔥",
    "✨": "🤩",
    "💡": "🤯",
    "🤖": "👨‍💻",
    "💀": "🗿",
    "🎯": "💯",
    "💪": "👏",
    "🌸": "❤️",
    "🌹": "❤️",
    "🌟": "🤩",
    "👑": "🏆",
    "🍻": "🍾",
    "☕": "🥱",
    "🥺": "🙈",
}

_REACTION_TAG_PATTERNS = [
    re.compile(r"<reaction>\s*([^<>]+?)\s*</reaction>", re.IGNORECASE | re.DOTALL),
    re.compile(r"<react>\s*([^<>]+?)\s*</react>", re.IGNORECASE | re.DOTALL),
    re.compile(r"\[(?:reaction|react|emoji)\s*[:=]\s*([^\]]+?)\]", re.IGNORECASE),
]


def sanitize_reaction_emoji(raw: str | None) -> str | None:
    """Normalize and validate an emoji candidate against supported Telegram standard reactions."""
    if not raw:
        return None
    candidate = raw.strip()
    if candidate in TELEGRAM_STANDARD_REACTIONS:
        return candidate
    if candidate in EMOJI_MAPPING:
        return EMOJI_MAPPING[candidate]

    for std in sorted(TELEGRAM_STANDARD_REACTIONS, key=len, reverse=True):
        if std in candidate:
            return std
    for alt, mapped in EMOJI_MAPPING.items():
        if alt in candidate:
            return mapped
    return None


def extract_reaction_emoji(content: str) -> tuple[str, str | None]:
    """Extract and remove a reaction tag (<reaction>...</reaction> or [reaction: ...]) from text.

    Returns (cleaned_content, extracted_raw_emoji_or_none).
    """
    if not content:
        return content, None

    found_emoji: str | None = None
    cleaned = content

    for pattern in _REACTION_TAG_PATTERNS:
        match = pattern.search(cleaned)
        if match:
            raw_val = match.group(1).strip()
            if not found_emoji:
                found_emoji = raw_val
            cleaned = pattern.sub("", cleaned)

    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, found_emoji


def select_contextual_reaction(user_text: str = "", bot_reply: str = "") -> str:
    """Select a fitting Telegram reaction emoji based on conversational sentiment and topic."""
    combined = f"{user_text} {bot_reply}".lower()

    if any(w in combined for w in ("😂", "🤣", "هههه", "خنده", "شوخی", "جوک", "بامزه", "lol", "haha", "طنز", "کمدی", "جر خوردم")):
        return "😂"

    if any(w in combined for w in ("🎉", "تبریک", "مبارک", "تولدت", "جشن", "هورا", "برنده", "congrat", "birthday", "پیروزی")):
        return "🎉"

    if any(w in combined for w in ("🔥", "عالی", "محشر", "خفن", "پشمام", "بنازم", "دمت گرم", "معرکه", "شاهکار", "حرفه", "خارق", "bomb")):
        return "🔥"

    if any(w in combined for w in ("❤️", "عاشق", "فدات", "قربونت", "نوکرم", "سپاس", "لطف", "محبت", "مرسی", "تشکر", "خیلی ممنون", "love", "thanks")):
        return "❤️"

    if any(w in combined for w in ("🫡", "چشم", "حتما", "انجام شد", "اطاعت", "درخدمتم", "باشه", "اوکی", "نوکرتم", "حل شد")):
        return "🫡"

    if any(w in combined for w in ("⚡", "کد", "پایتون", "برنامه", "باگ", "لینوکس", "سرور", "api", "هوش مصنوعی", "الگوریتم", "مدل", "سورس", "python", "linux", "code", "dev")):
        return "⚡"

    if any(w in combined for w in ("🤯", "شگفت", "عجیب", "باورنکردنی", "عجیبه", "مگه میشه", "یا خدا", "برگام")):
        return "🤯"

    if any(w in combined for w in ("😢", "😭", "💔", "متاسف", "متأسف", "ناراحت", "تسلیت", "گریه", "حیف", "غم", "درد", "افسوس", "بمیرم")):
        return "💔"

    if any(w in combined for w in ("🤔", "چرا", "چگونه", "چطور", "نظرت", "تحلیل", "بررسی", "شاید", "علت", "دلیل", "چیست", "بستگی", "فکر کنم")):
        return "🤔"

    if any(w in combined for w in ("🗿", "سیگما", "چد", "مرد", "قوی", "ریلک", "chad", "sigma")):
        return "🗿"

    varied_defaults = ("👍", "⚡", "🫡", "🔥", "🤝", "👀", "💯", "👌")
    idx = abs(hash(combined or "cosmagz")) % len(varied_defaults)
    return varied_defaults[idx]
