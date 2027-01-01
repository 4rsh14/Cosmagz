"""Lightweight HTML content extractor for web pages.

Strips scripts, styles, boilerplate, navigation, and ads; extracts page title
and converts main readable text to clean Markdown.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ExtractedContent:
    title: str | None
    text: str
    markdown: str
    char_count: int
    truncated: bool


class ContentExtractor:
    """Strips DOM noise and extracts semantic readable text and Markdown."""

    def __init__(self, *, max_chars: int = 8000) -> None:
        self._max_chars = max_chars

    def extract(self, html_content: str, *, base_url: str | None = None) -> ExtractedContent:
        if not html_content:
            return ExtractedContent(title=None, text="", markdown="", char_count=0, truncated=False)

        # 1. Extract title before stripping tags
        title = None
        title_match = re.search(r"<title[^>]*>(.*?)</title>", html_content, re.IGNORECASE | re.DOTALL)
        if title_match:
            title = html.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip()

        # 2. Strip comments, scripts, styles, noscript, svg, nav, footer, aside, iframe
        text = re.sub(r"<!--.*?-->", "", html_content, flags=re.DOTALL)
        tags_to_remove = ["script", "style", "noscript", "svg", "iframe", "header", "footer", "nav", "aside", "form"]
        for tag in tags_to_remove:
            text = re.sub(rf"<{tag}[^>]*>.*?</{tag}>", " ", text, flags=re.IGNORECASE | re.DOTALL)

        # 3. Convert headings
        for level in range(6, 0, -1):
            hashes = "#" * level
            text = re.sub(
                rf"<h{level}[^>]*>(.*?)</h{level}>",
                rf"\n\n{hashes} \1\n\n",
                text,
                flags=re.IGNORECASE | re.DOTALL,
            )

        # 4. Convert links
        def _replace_link(match: re.Match[str]) -> str:
            href_match = re.search(r'href=["\']([^"\']+)["\']', match.group(0), re.IGNORECASE)
            link_text = re.sub(r"<[^>]+>", "", match.group(1)).strip()
            if not link_text:
                return ""
            if href_match:
                href = href_match.group(1).strip()
                if href.startswith(("http://", "https://")):
                    return f"[{link_text}]({href})"
            return link_text

        text = re.sub(r"<a[^>]*>(.*?)</a>", _replace_link, text, flags=re.IGNORECASE | re.DOTALL)

        # 5. Convert lists
        text = re.sub(r"<li[^>]*>(.*?)</li>", r"\n• \1", text, flags=re.IGNORECASE | re.DOTALL)

        # 6. Convert paragraphs and line breaks
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"</?(?:p|div|section|article|blockquote|tr|table)[^>]*>", "\n", text, flags=re.IGNORECASE)

        # 7. Strip any remaining HTML tags
        text = re.sub(r"<[^>]+>", " ", text)

        # 8. Unescape HTML entities
        text = html.unescape(text)

        # 9. Normalize whitespace and blank lines
        lines = [line.strip() for line in text.splitlines()]
        cleaned_lines: list[str] = []
        consecutive_blanks = 0
        for line in lines:
            if not line:
                consecutive_blanks += 1
                if consecutive_blanks <= 1:
                    cleaned_lines.append("")
            else:
                consecutive_blanks = 0
                cleaned_lines.append(line)

        full_markdown = "\n".join(cleaned_lines).strip()

        # If title wasn't found in <title>, try first heading
        if not title:
            h1_match = re.search(r"^#\s+(.+)$", full_markdown, re.MULTILINE)
            if h1_match:
                title = h1_match.group(1).strip()

        char_count = len(full_markdown)
        truncated = char_count > self._max_chars
        if truncated:
            trimmed = full_markdown[: self._max_chars]
            # Try to trim at the last line break or sentence
            last_newline = trimmed.rfind("\n")
            if last_newline > self._max_chars * 0.8:
                trimmed = trimmed[:last_newline]
            full_markdown = trimmed + "\n\n[… محتوا به دلیل محدودیت اندازه خلاصه شد …]"

        plain_text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", full_markdown)
        plain_text = re.sub(r"^#+\s*", "", plain_text, flags=re.MULTILINE)

        return ExtractedContent(
            title=title,
            text=plain_text.strip(),
            markdown=full_markdown.strip(),
            char_count=char_count,
            truncated=truncated,
        )
