"""LLM providers behind one interface. Choose with LLM_PROVIDER = ollama | anthropic | gemini."""
from __future__ import annotations

from .base import LLMError, LLMProvider, StepResult, ToolCall, strict_json_schema


def get_provider(settings) -> LLMProvider:
    name = (settings.llm_provider or "ollama").lower()
    if name == "ollama":
        from .ollama import OllamaProvider
        return OllamaProvider(settings.ollama_base_url, settings.ollama_model, settings.ollama_think,
                              settings.ollama_timeout_s,
                              num_ctx=settings.ollama_num_ctx, num_predict=settings.ollama_num_predict)
    if name == "anthropic":
        from .anthropic_provider import AnthropicProvider
        return AnthropicProvider(settings.anthropic_model, settings.ai_effort, settings.anthropic_api_key,
                                 settings.ai_timeout_s)
    if name == "gemini":
        from .gemini import GeminiProvider
        return GeminiProvider(settings.gemini_model, settings.gemini_api_key)
    raise LLMError(500, f"unknown LLM_PROVIDER '{settings.llm_provider}' (use ollama, anthropic or gemini)")


__all__ = ["LLMError", "LLMProvider", "StepResult", "ToolCall", "get_provider", "strict_json_schema"]
