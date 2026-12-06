"""Local models via Ollama's native REST API (POST /api/chat), no OpenAI-compatible shim.

Small local models drift, so everything is defensive: JSON is always validated with Pydantic
(one retry with the validation error appended), tool arguments may arrive as a dict or a JSON
string, and unknown tools are reported back to the model as errors by the caller.
"""
from __future__ import annotations

import json

import httpx
from pydantic import BaseModel, ValidationError

from .base import LLMError, LLMProvider, StepResult, ToolCall, strict_json_schema


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, base_url: str, model: str, think: bool = False, timeout: float = 180.0,
                 client: httpx.Client | None = None, num_ctx: int = 16384, num_predict: int = -1):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.think = think
        self.options = {"temperature": 0, "num_ctx": num_ctx, "num_predict": num_predict}
        self.client = client or httpx.Client(timeout=timeout)

    # ---------------------------------------------------------------- transport
    def _post_chat(self, body: dict) -> dict:
        body = {"model": self.model, "stream": False, "think": self.think,
                "options": self.options, **body}
        try:
            r = self.client.post(f"{self.base_url}/api/chat", json=body)
        except httpx.TimeoutException as e:
            raise LLMError(504, f"Ollama timed out ({self.model})") from e
        except httpx.TransportError as e:
            raise LLMError(503, f"Ollama is not reachable at {self.base_url}") from e
        if r.status_code == 404:
            raise LLMError(503, f"Ollama model '{self.model}' not found (run `ollama pull {self.model}`)")
        if r.status_code >= 400:
            raise LLMError(502, f"Ollama error {r.status_code}: {r.text[:200]}")
        return r.json()

    def status(self) -> dict:
        base = {"provider": self.name, "model": self.model}
        try:
            r = self.client.get(f"{self.base_url}/api/tags", timeout=5)
            r.raise_for_status()
            names = {m.get("name") for m in r.json().get("models", [])}
        except Exception:  # noqa: BLE001
            return {**base, "enabled": False, "reachable": False,
                    "reason": f"Ollama not reachable at {self.base_url} (is `ollama serve` running?)"}
        if self.model not in names and f"{self.model}:latest" not in names:
            return {**base, "enabled": False, "reachable": True,
                    "reason": f"model '{self.model}' not pulled (run `ollama pull {self.model}`)"}
        return {**base, "enabled": True, "reachable": True, "reason": None}

    # ---------------------------------------------------------------- structured output
    def structured(self, system: str, user: str, schema: type[BaseModel]) -> BaseModel:
        fmt = strict_json_schema(schema)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        last_err = None
        for attempt in range(2):
            data = self._post_chat({"messages": messages, "format": fmt})
            content = (data.get("message") or {}).get("content", "")
            try:
                return schema.model_validate_json(content)
            except ValidationError as e:
                last_err = e
                messages = messages + [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": "That JSON did not match the schema: "
                                                f"{e.errors()[:3]}. Return only corrected JSON."},
                ]
        raise LLMError(502, f"{self.model} returned invalid structured output twice: {last_err.errors()[:2]}")

    # ---------------------------------------------------------------- tool-calling turn
    @staticmethod
    def _to_wire(system: str, messages: list[dict]) -> list[dict]:
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                msg = {"role": "assistant", "content": m.get("content", "")}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"function": {"name": c.name, "arguments": c.args}} for c in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "content": m["content"], "tool_name": m["name"]})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    def chat_step(self, system: str, messages: list[dict], tools: list[dict]) -> StepResult:
        wire_tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["parameters"]}} for t in tools]
        data = self._post_chat({"messages": self._to_wire(system, messages), "tools": wire_tools})
        msg = data.get("message") or {}
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):  # some models emit a JSON string
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"_unparsed": args}
            calls.append(ToolCall(id=tc.get("id") or f"call_{len(messages)}_{i}", name=fn.get("name", ""),
                                  args=args if isinstance(args, dict) else {"_value": args}))
        if data.get("done_reason") == "length":
            return StepResult(msg.get("content", ""), calls, "max_tokens")
        return StepResult(msg.get("content", "") or "", calls, "tool_use" if calls else "end")
