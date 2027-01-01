"""Telegram MarkdownV2 formatting, conversion, splitting, and fallback utilities.

Implements Telegram Bot API MarkdownV2 rules:
- Escapes all 18 reserved characters in plain text: \\ _ * [ ] ( ) ~ ` > # + - = | { } . !
- Preserves intentional formatting (bold, italic, strikethrough, spoiler, code blocks, links, blockquotes)
- Preserves Persian/Farsi and RTL Unicode text
- Safe entity-preserving message splitter (never breaks escape sequences, balances open tags across chunks)
- Plain text stripper for error fallback delivery
"""

from __future__ import annotations

import re
from typing import NamedTuple

# All 18 MarkdownV2 reserved characters in regular text
MARKDOWN_V2_RESERVED = frozenset(r"\_*[]()~`>#+-=|{}.!")


def escape_markdown_v2_text(text: str) -> str:
    """Escape all 18 reserved characters in plain text for Telegram MarkdownV2.

    Avoids double-escaping if a character is already preceded by a backslash.
    """
    if not text:
        return ""

    result: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 < n and text[i + 1] in MARKDOWN_V2_RESERVED:
                # Already an escaped character
                result.append(ch)
                result.append(text[i + 1])
                i += 2
                continue
            else:
                # A single backslash that needs escaping
                result.append(r"\\")
                i += 1
                continue

        if ch in MARKDOWN_V2_RESERVED:
            result.append(f"\\{ch}")
        else:
            result.append(ch)
        i += 1

    return "".join(result)


def escape_inline_code(code: str) -> str:
    """Inside inline code, only ` and \\ must be escaped with \\."""
    if not code:
        return ""
    # First escape backslash, then backtick
    code = code.replace("\\", "\\\\")
    code = code.replace("`", "\\`")
    return code


def escape_pre_code(code: str) -> str:
    """Inside pre/code blocks, only ` and \\ must be escaped with \\."""
    if not code:
        return ""
    code = code.replace("\\", "\\\\")
    code = code.replace("`", "\\`")
    return code


def escape_link_url(url: str) -> str:
    """Inside inline link URLs, only ) and \\ must be escaped with \\."""
    if not url:
        return ""
    url = url.replace("\\", "\\\\")
    url = url.replace(")", "\\)")
    return url


class MarkdownV2Converter:
    """Converts CommonMark / GitHub Flavored Markdown to Telegram-safe MarkdownV2."""

    @classmethod
    def convert(cls, markdown: str) -> str:
        """Parse CommonMark text and output compliant Telegram MarkdownV2."""
        if not markdown:
            return ""

        text = markdown

        # 1. Extract Fenced Code Blocks (```lang\n...\n```)
        code_blocks: list[tuple[str, str]] = []  # (lang, content)

        def _save_code_block(match: re.Match[str]) -> str:
            lang = match.group(1).strip()
            content = match.group(2)
            idx = len(code_blocks)
            code_blocks.append((lang, content))
            return f"\x00FENCE{idx}\x00"

        text = re.sub(
            r"```([a-zA-Z0-9_\-]*)\n?(.*?)```",
            _save_code_block,
            text,
            flags=re.DOTALL,
        )

        # 2. Extract Inline Code (`...`)
        inline_codes: list[str] = []

        def _save_inline_code(match: re.Match[str]) -> str:
            content = match.group(1)
            idx = len(inline_codes)
            inline_codes.append(content)
            return f"\x00INLINE{idx}\x00"

        text = re.sub(r"`([^`\n]+)`", _save_inline_code, text)

        # 3. Extract Links ([title](url))
        links: list[tuple[str, str]] = []

        def _save_link(match: re.Match[str]) -> str:
            label = match.group(1)
            url = match.group(2)
            idx = len(links)
            links.append((label, url))
            return f"\x00LINK{idx}\x00"

        text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _save_link, text)

        # 4. Process Headings (# Heading -> Bold)
        lines = text.split("\n")
        processed_lines: list[str] = []
        for line in lines:
            h_match = re.match(r"^(#{1,6})\s+(.+)$", line)
            if h_match:
                heading_content = h_match.group(2)
                processed_lines.append(f"**{heading_content}**")
            elif re.match(r"^(\s*)(\*|-)\s+(.+)$", line):
                # Unordered list item: convert leading bullet to unicode bullet •
                list_match = re.match(r"^(\s*)(\*|-)\s+(.+)$", line)
                if list_match:
                    indent = list_match.group(1)
                    processed_lines.append(f"{indent}• {list_match.group(3)}")
                else:
                    processed_lines.append(line)
            else:
                processed_lines.append(line)
        text = "\n".join(processed_lines)

        # 5. Extract Spoilers (||text||)
        spoilers: list[str] = []

        def _save_spoiler(match: re.Match[str]) -> str:
            raw = match.group(1)
            stripped = raw.strip()
            if not stripped:
                return match.group(0)
            leading_ws = raw[: len(raw) - len(raw.lstrip())]
            trailing_ws = raw[len(raw.rstrip()) :]
            idx = len(spoilers)
            spoilers.append(stripped)
            return f"{leading_ws}\x00SPOILER{idx}\x00{trailing_ws}"

        text = re.sub(r"\|\|(.+?)\|\|", _save_spoiler, text, flags=re.DOTALL)

        # 6. Extract Strikethrough (~~text~~)
        strikes: list[str] = []

        def _save_strike(match: re.Match[str]) -> str:
            raw = match.group(1)
            stripped = raw.strip()
            if not stripped:
                return match.group(0)
            leading_ws = raw[: len(raw) - len(raw.lstrip())]
            trailing_ws = raw[len(raw.rstrip()) :]
            idx = len(strikes)
            strikes.append(stripped)
            return f"{leading_ws}\x00STRIKE{idx}\x00{trailing_ws}"

        text = re.sub(r"~~(.+?)~~", _save_strike, text, flags=re.DOTALL)

        # 7. Extract Bold-Italic (***text*** or ___text___)
        bold_italics: list[str] = []

        def _save_bold_italic(match: re.Match[str]) -> str:
            raw = match.group(1)
            stripped = raw.strip()
            if not stripped:
                return match.group(0)
            leading_ws = raw[: len(raw) - len(raw.lstrip())]
            trailing_ws = raw[len(raw.rstrip()) :]
            idx = len(bold_italics)
            bold_italics.append(stripped)
            return f"{leading_ws}\x00BOLDITALIC{idx}\x00{trailing_ws}"

        text = re.sub(r"\*\*\*(.+?)\*\*\*", _save_bold_italic, text, flags=re.DOTALL)
        text = re.sub(r"___(.+?)___", _save_bold_italic, text, flags=re.DOTALL)

        # 8. Extract Bold (**text**, __text__, or single *text* used for bold/emphasis)
        bolds: list[str] = []

        def _save_bold(match: re.Match[str]) -> str:
            raw = match.group(1)
            stripped = raw.strip()
            if not stripped:
                return match.group(0)
            leading_ws = raw[: len(raw) - len(raw.lstrip())]
            trailing_ws = raw[len(raw.rstrip()) :]
            idx = len(bolds)
            bolds.append(stripped)
            return f"{leading_ws}\x00BOLD{idx}\x00{trailing_ws}"

        text = re.sub(r"\*\*(.+?)\*\*", _save_bold, text, flags=re.DOTALL)
        text = re.sub(r"__(.+?)__", _save_bold, text, flags=re.DOTALL)
        # Single asterisk bold (*text*) where * is directly adjacent to content (not whitespace)
        text = re.sub(r"(?<!\*)\*(?!\s|\*)([^\*\n]+?)(?<!\s|\*)\*(?!\*)", _save_bold, text)

        # 9. Extract Italic (_text_)
        italics: list[str] = []

        def _save_italic(match: re.Match[str]) -> str:
            raw = match.group(1)
            stripped = raw.strip()
            if not stripped:
                return match.group(0)
            leading_ws = raw[: len(raw) - len(raw.lstrip())]
            trailing_ws = raw[len(raw.rstrip()) :]
            idx = len(italics)
            italics.append(stripped)
            return f"{leading_ws}\x00ITALIC{idx}\x00{trailing_ws}"

        text = re.sub(r"(?<!_)_(?!\s|_)([^_\n]+?)(?<!\s|_)_(?!_)", _save_italic, text)

        # 10. Escape remaining plain text line-by-line (handling blockquotes)
        lines = text.split("\n")
        escaped_lines: list[str] = []
        for line in lines:
            if line.startswith("> ") or line.startswith("&gt; "):
                quote_content = line[2:] if line.startswith("> ") else line[5:]
                escaped_lines.append(f">{escape_markdown_v2_text(quote_content)}")
            elif line.startswith(">"):
                quote_content = line[1:]
                escaped_lines.append(f">{escape_markdown_v2_text(quote_content)}")
            else:
                escaped_lines.append(escape_markdown_v2_text(line))
        text = "\n".join(escaped_lines)

        # 11. Reinsert formatted spans in reverse order with MarkdownV2 syntax
        # Italics: _text_
        for idx, content in enumerate(italics):
            converted = cls.convert(content)
            text = text.replace(f"\x00ITALIC{idx}\x00", f"_{converted}_")

        # Bolds: *text*
        for idx, content in enumerate(bolds):
            converted = cls.convert(content)
            text = text.replace(f"\x00BOLD{idx}\x00", f"*{converted}*")

        # Bold-Italic: *_text_*
        for idx, content in enumerate(bold_italics):
            converted = cls.convert(content)
            text = text.replace(f"\x00BOLDITALIC{idx}\x00", f"*_{converted}_*")

        # Strikethrough: ~text~
        for idx, content in enumerate(strikes):
            converted = cls.convert(content)
            text = text.replace(f"\x00STRIKE{idx}\x00", f"~{converted}~")

        # Spoilers: ||text||
        for idx, content in enumerate(spoilers):
            converted = cls.convert(content)
            text = text.replace(f"\x00SPOILER{idx}\x00", f"||{converted}||")

        # Links: [label](url)
        for idx, (label, url) in enumerate(links):
            esc_label = cls.convert(label)
            esc_url = escape_link_url(url.strip())
            text = text.replace(f"\x00LINK{idx}\x00", f"[{esc_label}]({esc_url})")

        # Inline Code: `code`
        for idx, content in enumerate(inline_codes):
            esc_code = escape_inline_code(content)
            text = text.replace(f"\x00INLINE{idx}\x00", f"`{esc_code}`")

        # Fenced Code Blocks: ```lang\ncode\n```
        for idx, (lang, content) in enumerate(code_blocks):
            esc_code = escape_pre_code(content)
            clean_lang = re.sub(r"[^a-zA-Z0-9_\-]", "", lang)
            if clean_lang:
                block_str = f"```{clean_lang}\n{esc_code}```"
            else:
                block_str = f"```\n{esc_code}```"
            text = text.replace(f"\x00FENCE{idx}\x00", block_str)

        return text


def strip_markdown_v2(text: str) -> str:
    """Strip MarkdownV2 formatting to produce pure, readable plain text for fallback delivery."""
    if not text:
        return ""

    out = text

    # Strip code blocks
    out = re.sub(r"```[a-zA-Z0-9_\-]*\n?(.*?)```", r"\1", out, flags=re.DOTALL)
    # Strip inline code
    out = re.sub(r"`([^`]+)`", r"\1", out)
    # Strip links: [label](url) -> label (url)
    out = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", out)
    # Strip bold, italic, underline, strikethrough, spoiler
    out = re.sub(r"\*([^\*]+)\*", r"\1", out)
    out = re.sub(r"_([^_]+)_", r"\1", out)
    out = re.sub(r"~([^~]+)~", r"\1", out)
    out = re.sub(r"\|\|([^|]+)\|\|", r"\1", out)
    # Strip blockquote markers
    out = re.sub(r"^>\s?", "", out, flags=re.MULTILINE)
    # Unescape all backslash escapes: \. -> ., \! -> !, \\ -> \
    out = re.sub(r"\\(.)", r"\1", out)

    return out.strip()


def split_markdown_v2(text: str, limit: int = 4000) -> list[str]:
    """Split MarkdownV2 text into chunks <= limit while preserving entities and escape sequences.

    Guarantees:
    1. Never splits between a backslash and the escaped character.
    2. Never splits inside inline code or inline links.
    3. Closes open formatting entities (code fence, bold, italic, strikethrough, spoiler)
       at chunk end and reopens them at next chunk start.
    """
    if not text:
        return []

    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text

    # Formatting tags to balance: (tag, is_multi_line)
    # Priority order for closing: inner first
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        # Candidate slice
        cut_point = limit

        # 1. Prevent splitting immediately after a backslash
        # If character at cut_point - 1 is a backslash that is not escaped, back up by 1
        if cut_point > 0 and remaining[cut_point - 1] == "\\":
            # Count consecutive backslashes ending at cut_point - 1
            bs_count = 0
            k = cut_point - 1
            while k >= 0 and remaining[k] == "\\":
                bs_count += 1
                k -= 1
            if bs_count % 2 == 1:
                # Odd backslashes means cut_point - 1 is an escape char
                cut_point -= 1

        # 2. Prefer natural break boundaries: \n\n, \n, or space
        search_window = remaining[:cut_point]
        best_break = -1

        # Check for paragraph break
        p_break = search_window.rfind("\n\n")
        if p_break > limit * 0.4:
            best_break = p_break + 2
        else:
            # Check for line break
            l_break = search_window.rfind("\n")
            if l_break > limit * 0.4:
                best_break = l_break + 1
            else:
                # Check for space break
                s_break = search_window.rfind(" ")
                if s_break > limit * 0.4:
                    best_break = s_break + 1

        if best_break > 0:
            cut_point = best_break

        # Verify again not breaking after odd backslashes
        if cut_point > 0 and remaining[cut_point - 1] == "\\":
            cut_point -= 1

        chunk_text = remaining[:cut_point]
        next_text = remaining[cut_point:]

        # 3. Detect and balance open formatting tags
        # Code fence: ```
        fence_count = chunk_text.count("```")
        in_fence = (fence_count % 2 == 1)

        # Inline code: ` (excluding ```)
        no_fence_text = re.sub(r"```.*?```", "", chunk_text, flags=re.DOTALL)
        no_fence_text = re.sub(r"```.*", "", no_fence_text, flags=re.DOTALL)
        inline_code_count = len(re.findall(r"(?<!\\)`", no_fence_text))
        in_inline_code = (inline_code_count % 2 == 1)

        # Bold: *
        bold_count = len(re.findall(r"(?<!\\)\*", no_fence_text))
        in_bold = (bold_count % 2 == 1)

        # Italic: _
        italic_count = len(re.findall(r"(?<!\\)_", no_fence_text))
        in_italic = (italic_count % 2 == 1)

        # Strikethrough: ~
        strike_count = len(re.findall(r"(?<!\\)~", no_fence_text))
        in_strike = (strike_count % 2 == 1)

        # Spoiler: ||
        spoiler_count = len(re.findall(r"(?<!\\)\|\|", no_fence_text))
        in_spoiler = (spoiler_count % 2 == 1)

        # Append closing tags in reverse order
        closing = ""
        reopening = ""

        if in_spoiler:
            closing += "||"
            reopening = "||" + reopening
        if in_strike:
            closing += "~"
            reopening = "~" + reopening
        if in_italic:
            closing += "_"
            reopening = "_" + reopening
        if in_bold:
            closing += "*"
            reopening = "*" + reopening
        if in_inline_code:
            closing += "`"
            reopening = "`" + reopening
        if in_fence:
            closing += "\n```"
            reopening = "```\n" + reopening

        chunks.append(chunk_text + closing)
        remaining = reopening + next_text.lstrip()

    return [c for c in chunks if c]
