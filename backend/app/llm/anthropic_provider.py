"""Claude via the official Anthropic SDK (optional provider).

Adaptive thinking is on by default on claude-opus-5-5 (no `thinking` param sent); depth is set with
output_config.effort. Server-side refusal fallbacks are enabled (beta server-side-fallback-2026-07-01,
fallbacks="default"). Structured output uses output_config.format with a strict JSON schema and is
validated locally with Pydantic. Tool choice stays "auto" (forced tool choice is a 400 on Opus 5.5).
"""
from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, ValidationError

from .base import LLMError, LLMProvider, StepResult, ToolCall, strict_json_schema

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def credentials_present(api_key: str | None) -> bool:
    if api_key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()  # `ant auth login` profile


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str, effort: str = "medium", api_key: str | None = None,
                 timeout: float = 120.0, client=None):
        self.model = model
        self.effort = effort
        self.api_key = api_key
        self.timeout = timeout
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic
            # zero-arg client reads ANTHROPIC_API_KEY or an `ant auth login` profile; a key from
            # backend/.env is passed explicitly because pydantic-settings does not export it.
            self._client = (anthropic.Anthropic(api_key=self.api_key, timeout=self.timeout) if self.api_key
                            else anthropic.Anthropic(timeout=self.timeout))
        return self._client

    def status(self) -> dict:
        base = {"provider": self.name, "model": self.model}
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return {**base, "enabled": False, "reachable": False, "reason": "anthropic package not installed"}
        if not credentials_present(self.api_key) and self._client is None:
            return {**base, "enabled": False, "reachable": False,
                    "reason": "no Anthropic credentials (run `ant auth login` or set ANTHROPIC_API_KEY)"}
        return {**base, "enabled": True, "reachable": True, "reason": None}

    # ---------------------------------------------------------------- transport
    def _create(self, **kwargs):
        import anthropic
        extra_cfg = kwargs.pop("output_config", {})
        try:
            resp = self.client.beta.messages.create(
                model=self.model, max_tokens=16000, betas=[FALLBACK_BETA], fallbacks="default",
                output_config={"effort": self.effort, **extra_cfg}, **kwargs)
        except anthropic.RateLimitError as e:
            raise LLMError(429, f"Claude rate limit reached, try again later ({e.message})") from e
        except anthropic.AuthenticationError as e:
            raise LLMError(503, "Anthropic credentials were rejected") from e
        except anthropic.BadRequestError as e:
            raise LLMError(502, f"Claude rejected the request: {e.message}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(502, f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(503, "Could not reach the Claude API (network)") from e
        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            raise LLMError(422, f"Claude declined this request (category: {cat})")
        if resp.stop_reason == "max_tokens":
            raise LLMError(502, "Claude's answer was cut off (max_tokens)")
        return resp

    @staticmethod
    def _text(resp) -> str:
        return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()

    # ---------------------------------------------------------------- interface
    def structured(self, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        resp = self._create(system=system, messages=[{"role": "user", "content": user}],
                            output_config={"format": {"type": "json_schema", "schema": strict_json_schema(schema)}})
        try:
            return schema.model_validate_json(self._text(resp))
        except ValidationError as e:
            raise LLMError(502, f"Claude output did not match the schema: {e.errors()[:2]}") from e

    @staticmethod
    def _to_wire(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if m.get("is_error"):
                    block["is_error"] = True
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)  # all results of one turn in ONE user message
                else:
                    out.append({"role": "user", "content": [block]})
            elif m["role"] == "assistant":
                if m.get("raw") is not None:
                    out.append({"role": "assistant", "content": m["raw"]})  # replay verbatim (thinking blocks)
                else:
                    blocks = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                    blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args}
                               for c in m.get("tool_calls") or []]
                    out.append({"role": "assistant", "content": blocks})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    def chat_step(self, system: str, messages: list[dict], tools: list[dict]) -> StepResult:
        wire_tools = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"],
                       "strict": True} for t in tools]
        resp = self._create(system=system, tools=wire_tools, messages=self._to_wire(messages))
        calls = [ToolCall(b.id, b.name, dict(b.input or {}))
                 for b in resp.content if getattr(b, "type", None) == "tool_use"]
        stop = "tool_use" if (resp.stop_reason == "tool_use" and calls) else "end"
        return StepResult(self._text(resp), calls, stop, raw=resp.content)
