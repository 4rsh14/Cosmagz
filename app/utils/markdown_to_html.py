"""Convert LLM Markdown output to Telegram-safe HTML."""

from __future__ import annotations

import html
import re


_METADATA_RE = re.compile(
    r"<details>\s*<summary>[^<]*</summary>\s*<pre>[^<]*</pre>\s*</details>",
    re.DOTALL | re.IGNORECASE,
)


def md_to_telegram_html(text: str) -> str:
    text = _METADATA_RE.sub("", text)
    text = html.escape(text)

    text = re.sub(
        r"```(\w*)\n(.*?)```",
        lambda m: f'<pre><code class="language-{m.group(1)}">{m.group(2)}</code></pre>'
        if m.group(1)
        else f"<pre>{m.group(2)}</pre>",
        text,
        flags=re.DOTALL,
    )

    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text, flags=re.DOTALL)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"(?<!_)_(?!_)(.+?)(?<!_)_(?!_)", r"<i>\1</i>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text, flags=re.DOTALL)

    lines = text.split("\n")
    result: list[str] = []
    in_blockquote = False
    for line in lines:
        if line.startswith("&gt; "):
            content = line[5:]
            if not in_blockquote:
                result.append(f"<blockquote>{content}")
                in_blockquote = True
            else:
                result.append(content)
        else:
            if in_blockquote:
                result[-1] += "</blockquote>"
                in_blockquote = False
            result.append(line)
    if in_blockquote:
        result[-1] += "</blockquote>"

    return "\n".join(result)
