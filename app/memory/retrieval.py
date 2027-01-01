"""Pure scoring/selection logic for long-term memory retrieval.

No I/O here — trivially unit-testable. Persian-aware tokenization reuses
utils.text normalization; raw content is never modified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

from app.database.models import Memory
from app.utils.text import normalize_for_matching

_TOKEN_SPLIT_RE = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)

_STOPWORDS = {
    # English
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
    "is", "are", "am", "was", "were", "be", "been", "i", "you", "he", "she",
    "it", "we", "they", "my", "your", "his", "her", "our", "their", "this",
    "that", "what", "about", "do", "does", "did", "have", "has", "can",
    # Persian (stored folded by normalize_for_matching where applicable)
    "و", "در", "به", "از", "که", "را", "با", "این", "آن", "است", "هست",
    "برای", "من", "تو", "او", "ما", "شما", "انها", "ایشان", "چه", "چی",
    "چطور", "کجا", "کی", "چرا", "ایا", "بود", "شد", "می", "های", "هم",
    "یعنی", "خیلی", "خوب", "نه", "بله",
}

_HALF_LIFE_DAYS = 30.0


def tokenize(text: str) -> set[str]:
    normalized = normalize_for_matching(text)
    return {
        token
        for token in _TOKEN_SPLIT_RE.split(normalized)
        if len(token) > 1 and token not in _STOPWORDS
    }


def _recency_score(created_at: datetime, now: datetime) -> float:
    created = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
    current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (current - created).total_seconds() / 86400.0)
    return 0.5 ** (age_days / _HALF_LIFE_DAYS)


def score_memory(
    memory: Memory, query_tokens: set[str], now: datetime
) -> float:
    """Composite relevance: keyword overlap + importance + recency."""
    content_tokens = tokenize(memory.content)
    if query_tokens and content_tokens:
        overlap = len(content_tokens & query_tokens) / len(query_tokens)
    else:
        overlap = 0.0
    recency = _recency_score(memory.created_at, now)
    importance = float(memory.importance or 0.0)
    score = 0.55 * overlap + 0.30 * importance + 0.15 * recency
    # Identity-like facts surface even without lexical overlap.
    if overlap == 0.0 and importance >= 0.75:
        score = max(score, 0.25 + 0.15 * recency)
    return round(min(1.0, score), 4)


@dataclass(frozen=True)
class RetrievedMemory:
    memory: Memory
    score: float


def select_relevant(
    memories: list[Memory],
    query: str,
    *,
    top_k: int,
    min_importance: float,
    now: datetime | None = None,
) -> list[RetrievedMemory]:
    now = now or datetime.now(timezone.utc)
    query_tokens = tokenize(query)
    scored = [
        RetrievedMemory(memory=m, score=score_memory(m, query_tokens, now))
        for m in memories
        if float(m.importance or 0.0) >= min_importance and m.content
    ]
    scored.sort(key=lambda r: r.score, reverse=True)

    selected: list[RetrievedMemory] = []
    for item in scored:
        has_overlap = bool(tokenize(item.memory.content) & query_tokens)
        if item.score <= 0.0:
            continue
        if not has_overlap and item.memory.importance < 0.75:
            continue
        selected.append(item)
        if len(selected) >= top_k:
            break
    return selected


__all__ = ["RetrievedMemory", "score_memory", "select_relevant", "tokenize"]
