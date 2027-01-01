"""Test doubles and helpers."""

from __future__ import annotations

from typing import Any

from app.ai.providers.base import ChatMessage, GenerationResult, GenerateOptions, LLMProvider
from app.bot.pipeline import Incoming
from app.exceptions import ProviderError, ProviderTimeoutError


class FakeProvider(LLMProvider):
    """Configurable fake: 'ok' | 'fail' | 'timeout' | flaky-timeout."""

    def __init__(self, name: str = "fake", behavior: str = "ok", reply: str = "پاسخ تستی از کسمگز") -> None:
        self.name = name
        self.behavior = behavior
        self.reply = reply
        self.tokens_in = 11
        self.tokens_out = 7
        self.tool_calls = None
        self.calls: list[tuple[list[ChatMessage], GenerateOptions]] = []

    async def generate(
        self, messages: list[ChatMessage], options: GenerateOptions
    ) -> GenerationResult:
        self.calls.append((list(messages), options))
        if self.behavior == "fail":
            raise ProviderError("fake provider failure")
        if self.behavior == "timeout":
            raise ProviderTimeoutError("fake provider timeout")
        if self.behavior == "flaky_timeout":
            if len(self.calls) < 2:
                raise ProviderTimeoutError("fake timeout once")
        return GenerationResult(
            content=self.reply,
            provider=self.name,
            model=options.model,
            tokens_in=self.tokens_in,
            tokens_out=self.tokens_out,
            latency_ms=4,
            tool_calls=self.tool_calls,
        )

    @property
    def last_messages(self) -> list[ChatMessage]:
        return self.calls[-1][0] if self.calls else []


class FlakyTimeoutProvider(FakeProvider):
    def __init__(self, name: str = "fake") -> None:
        super().__init__(name=name, behavior="flaky_timeout")


def make_incoming(**overrides) -> Incoming:
    defaults: dict[str, Any] = dict(
        chat_id=-1001234567890,
        chat_type="supergroup",
        chat_title="گروه تستی",
        tg_message_id=100,
        sender_tg_id=222222222,
        username="testuser",
        display_name="کاربر تست",
        text="سلام",
        reply_to_message_id=None,
        is_reply_to_bot=False,
    )
    defaults.update(overrides)
    return Incoming(**defaults)
