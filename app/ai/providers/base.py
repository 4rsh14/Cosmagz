"""Provider abstraction — the bot never depends on a specific AI vendor."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """A single prompt message; role is 'system' | 'user' | 'assistant' | 'tool'."""

    role: str
    content: str
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] | None = None
    image_base64: str | None = None
    image_mime_type: str | None = None


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A single tool invocation requested by the LLM."""

    id: str
    name: str
    arguments: dict


@dataclass(frozen=True, slots=True)
class GenerationResult:
    content: str
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cached_tokens: int = 0
    tool_calls: list[ToolCall] | None = None
    thinking: str | None = None
    raw_details: str | None = None


@dataclass(frozen=True, slots=True)
class GenerateOptions:
    model: str
    max_output_tokens: int = 1024
    temperature: float = 0.7
    timeout_seconds: float | None = None
    tools: list[dict] | None = None


class LLMProvider(ABC):
    """Contract every provider implementation must satisfy."""

    name: str

    @abstractmethod
    async def generate(
        self, messages: list[ChatMessage], options: GenerateOptions
    ) -> GenerationResult:
        raise NotImplementedError

    async def close(self) -> None:
        return None
