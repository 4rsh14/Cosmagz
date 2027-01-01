"""Trigger detection — decides whether a message activates the bot.

Configurable via config/bot.yaml:
  - name mentions («کسمگز ...», "cosmagz ...", extra names)
  - @bot_username mentions
  - replies to one of the bot's messages
  - explicit commands (/ask ...)
  - private chats can trigger without any keyword
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.config.app_config import IdentityConfig, TriggersConfig
from app.utils.text import contains_trigger_word, normalize_for_matching

_TRIGGER_TOKEN_SPLIT = re.compile(r"\s+")


@dataclass(frozen=True)
class TriggerDecision:
    triggered: bool
    reason: str = ""          # mention | reply | command | private
    cleaned_text: str = ""    # text with the invocation removed when sensible


class TriggerDetector:
    def __init__(self, identity: IdentityConfig, triggers_cfg: TriggersConfig) -> None:
        self._names = list(identity.trigger_names)
        self._cfg = triggers_cfg

    def add_bot_username(self, username: str) -> None:
        """Register @username as an additional trigger (called at startup)."""
        handle = username.lstrip("@")
        if handle and handle.casefold() not in {n.casefold() for n in self._names}:
            self._names.append(handle)

    def evaluate(
        self,
        *,
        text: str | None,
        is_reply_to_bot: bool,
        chat_type: str,
        command: str | None = None,
    ) -> TriggerDecision:
        raw_text = (text or "").strip()

        if command:
            command_name = command.lstrip("/").split("@", 1)[0].lower()
            if command_name in self._cfg.commands:
                remainder = raw_text.split(" ", 1)[1] if " " in raw_text else ""
                return TriggerDecision(True, "command", remainder.strip())
            return TriggerDecision(False)

        if not raw_text:
            return TriggerDecision(False)

        if chat_type == "private" and self._cfg.private_chat_always:
            return TriggerDecision(True, "private", raw_text)

        if is_reply_to_bot and self._cfg.reply_to_bot:
            return TriggerDecision(True, "reply", raw_text)

        if self._cfg.mention_names and contains_trigger_word(raw_text, self._names):
            return TriggerDecision(True, "mention", _strip_trigger_word(raw_text, self._names))

        return TriggerDecision(False)


def _strip_trigger_word(text: str, names: list[str]) -> str:
    """Remove the first standalone trigger occurrence for cleaner prompts."""
    normalized = normalize_for_matching(text)
    target: str | None = None
    for name in names:
        folded = normalize_for_matching(name)
        if folded and re.search(
            r"(?<![\w\u200c])" + re.escape(folded) + r"(?![\w\u200c])", normalized
        ):
            target = name
            break
    if target is None:
        return text
    # Remove by whitespace-token comparison on the ORIGINAL casing.
    tokens = _TRIGGER_TOKEN_SPLIT.split(text)
    out: list[str] = []
    removed = False
    for token in tokens:
        if not removed and normalize_for_matching(token.strip("،,.!?؟:;()[]{}«»\"'@")) == normalize_for_matching(target):
            removed = True
            continue
        out.append(token)
    # May be empty when the message was ONLY the trigger word — callers use
    # that as a bare-invocation signal.
    return " ".join(out).strip()