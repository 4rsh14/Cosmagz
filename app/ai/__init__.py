"""AI subsystem: providers, routing, prompts, generation service."""

from app.ai.prompts import HistoryLine, PromptBuilder
from app.ai.providers.base import ChatMessage, GenerationResult, GenerateOptions, LLMProvider
from app.ai.router import ModelRouter
from app.ai.service import AIService

__all__ = [
    "AIService",
    "ChatMessage",
    "GenerateOptions",
    "GenerationResult",
    "HistoryLine",
    "LLMProvider",
    "ModelRouter",
    "PromptBuilder",
]
