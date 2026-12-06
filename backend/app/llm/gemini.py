"""Gemini provider: placeholder.

TODO: implement with Google's official SDK when Gemini is added (structured output +
function calling), mirroring OllamaProvider / AnthropicProvider. Not installed yet on purpose.
"""
from __future__ import annotations

from pydantic import BaseModel

from .base import LLMError, LLMProvider, StepResult


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, model: str | None = None, api_key: str | None = None):
        self.model = model or "gemini (not configured)"
        self.api_key = api_key

    def status(self) -> dict:
        return {"provider": self.name, "model": self.model, "enabled": False, "reachable": False,
                "reason": "Gemini provider is not implemented yet (set LLM_PROVIDER=ollama or anthropic)"}

    def structured(self, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        raise LLMError(503, "Gemini provider is not configured yet")

    def chat_step(self, system: str, messages: list[dict], tools: list[dict]) -> StepResult:
        raise LLMError(503, "Gemini provider is not configured yet")
