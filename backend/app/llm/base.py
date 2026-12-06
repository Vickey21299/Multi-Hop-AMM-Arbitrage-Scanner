"""Provider-neutral LLM interface used by app/ai.py.

Neutral message format (what the chat loop stores):
    {"role": "user",      "content": str}
    {"role": "assistant", "content": str, "tool_calls": [ToolCall], "raw": <provider-native, optional>}
    {"role": "tool",      "tool_call_id": str, "name": str, "content": str, "is_error": bool}
Each provider converts this list into its own wire format. `raw` lets a provider replay its own
assistant turn unchanged (Claude needs its thinking/tool_use blocks back verbatim).

Tools are neutral dicts: {"name", "description", "parameters": <JSON schema>}.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel


class LLMError(Exception):
    """Anything the API layer should turn into an HTTP error."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class StepResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: Literal["end", "tool_use", "refusal", "max_tokens"] = "end"
    raw: Any = None            # provider-native assistant content, replayed on the next turn
    detail: str | None = None  # e.g. refusal category


class LLMProvider:
    name: str = "base"
    model: str = ""

    def status(self) -> dict:
        """{"enabled", "provider", "model", "reachable", "reason"}"""
        raise NotImplementedError

    def structured(self, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        """One request whose answer must validate against `schema`."""
        raise NotImplementedError

    def chat_step(self, system: str, messages: list[dict], tools: list[dict]) -> StepResult:
        """One model turn: either final text or tool calls."""
        raise NotImplementedError


def strict_json_schema(model: type[BaseModel]) -> dict:
    """Pydantic schema -> self-contained strict JSON schema ($defs inlined, additionalProperties false,
    every property required, titles dropped). Accepted by Claude structured outputs and Ollama `format`."""
    raw = model.model_json_schema()
    defs = raw.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            out = {k: walk(v) for k, v in node.items() if k not in ("title", "$defs", "default")}
            if out.get("type") == "object" and "properties" in out:
                out["additionalProperties"] = False
                out["required"] = list(out["properties"].keys())
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(raw)
