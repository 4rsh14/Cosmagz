"""Safe Telegram message splitting.

- Never exceeds Telegram's length limit (default split at 4000 chars).
- Prefers line and entity boundaries; hard-slices oversized single lines as a last resort.
- Keeps code fences and formatting entities balanced across chunk boundaries.
- Never splits mid-escape-sequence (e.g. between backslash and escaped character).
"""

from __future__ import annotations

import re

from app.utils.markdown_v2 import split_markdown_v2

_FENCE = "```"
_PRE_OPEN = "<pre>"
_PRE_CLOSE = "</pre>"


def _slice_long_line(line: str, limit: int) -> list[str]:
    """Hard-slice an unbreakable line into <=limit pieces."""
    return [line[i : i + limit] for i in range(0, len(line), limit)]


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split message into parts <= limit respecting entity boundaries and escape sequences."""
    text = text.strip("\n")
    if not text:
        return [""]
    if len(text) <= limit:
        return [text]

    # Use the robust MarkdownV2 entity-aware splitter
    return split_markdown_v2(text, limit=limit)
