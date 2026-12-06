"""LLM layer tests with fakes (no network, no credentials)."""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import ai
from app import main as main_mod
from app.engine import Engine
from app.llm import LLMError, LLMProvider, StepResult, ToolCall, strict_json_schema
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.ollama import OllamaProvider
from app.synthetic import generate

BASES = ["WETH", "USDC", "USDT", "DAI", "WBTC"]


@pytest.fixture(scope="module")
def engine():
    e = Engine(generate(150, seed=1, noise=0.03), 3, BASES)
    e.solve("pruned")
    assert e.opportunities
    return e


class FakeProvider(LLMProvider):
    name, model = "fake", "fake-1"

    def __init__(self, structured_out=None, steps=None):
        self.structured_out, self.steps, self.seen = structured_out, list(steps or []), []

    def status(self):
        return {"enabled": True, "provider": self.name, "model": self.model, "reachable": True, "reason": None}

    def structured(self, system, user, schema):
        return schema.model_validate(self.structured_out)

    def chat_step(self, system, messages, tools):
        self.seen.append(list(messages))
        return self.steps.pop(0)


def _analysis(oid, prio="high"):
    return {"opportunity_id": oid, "priority": prio, "risk_level": "medium", "reasoning": ["r"],
            "concerns": ["c"], "recommendation": "check"}


# ------------------------------------------------------------------ analyze + validation
def test_analyze_drops_unknown_ids_and_numbers_come_from_python(engine):
    top = sorted(engine.opportunities.values(), key=lambda o: -o["profit_eth"])
    real = top[0]["id"]
    out = {"summary": "s", "analyses": [_analysis(real), _analysis("made-up-id"), _analysis(real, "low")]}
    r = ai.analyze_opportunities(engine, FakeProvider(out), top_n=3)
    assert [a["opportunity_id"] for a in r["analyses"]] == [real]  # unknown + duplicate dropped
    v = r["analyses"][0]["validation"]
    fresh = engine.build_opportunity(tuple(top[0]["edges"]))
    assert v["exact_profit_eth"] == fresh["profit_eth"] and v["net_profit_eth"] == fresh["net_profit_eth"]
    assert v["still_profitable"] is True
    assert set(r) >= {"enabled", "model", "block", "elapsed_ms", "summary", "analyses"}


def test_analyze_requires_a_scan():
    e = Engine(generate(50, seed=2), 3, BASES)
    with pytest.raises(LLMError) as ex:
        ai.analyze_opportunities(e, FakeProvider({"summary": "", "analyses": []}), 3)
    assert ex.value.status == 400


# ------------------------------------------------------------------ chat loop
def test_chat_runs_tool_then_answers(engine):
    p = FakeProvider(steps=[
        StepResult("", [ToolCall("t1", "list_opportunities", {"limit": 2}),
                        ToolCall("t2", "no_such_tool", {})], "tool_use"),
        StepResult("Here is the answer.", [], "end"),
    ])
    r = ai.run_chat(engine, p, [{"role": "user", "content": "best?"}])
    assert r["reply"] == "Here is the answer."
    assert [c["name"] for c in r["tool_calls"]] == ["list_opportunities", "no_such_tool"]
    tool_msgs = [m for m in p.seen[1] if m["role"] == "tool"]
    assert tool_msgs[0]["is_error"] is False and json.loads(tool_msgs[0]["content"])
    assert tool_msgs[1]["is_error"] is True and "unknown tool" in tool_msgs[1]["content"]


def test_chat_refusal_and_turn_cap(engine):
    with pytest.raises(LLMError) as ex:
        ai.run_chat(engine, FakeProvider(steps=[StepResult("", [], "refusal", detail="cyber")]),
                    [{"role": "user", "content": "x"}])
    assert ex.value.status == 422
    loop = [StepResult("", [ToolCall(f"t{i}", "scan_stats", {})], "tool_use") for i in range(3)]
    r = ai.run_chat(engine, FakeProvider(steps=loop), [{"role": "user", "content": "x"}], max_turns=3)
    assert r["reply"].startswith("Stopped after 3")


# ------------------------------------------------------------------ Ollama provider (mock transport)
def _ollama(handler):
    return OllamaProvider("http://ollama.test", "qwen-test", client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_ollama_structured_retries_once_on_invalid_json():
    calls = []

    def handler(req):
        body = json.loads(req.content)
        calls.append(body)
        assert body["format"]["additionalProperties"] is False and body["stream"] is False
        content = "{not json" if len(calls) == 1 else json.dumps({"summary": "ok", "analyses": []})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": content}, "done_reason": "stop"})

    out = _ollama(handler).structured("sys", "user", ai.AnalyzeOut)
    assert out.summary == "ok" and len(calls) == 2
    assert "did not match the schema" in calls[1]["messages"][-1]["content"]


def test_ollama_tool_calls_and_tool_messages():
    def handler(req):
        body = json.loads(req.content)
        assert body["tools"][0]["type"] == "function"
        if any(m["role"] == "tool" for m in body["messages"]):
            tm = [m for m in body["messages"] if m["role"] == "tool"][0]
            assert tm["tool_name"] == "scan_stats"
            return httpx.Response(200, json={"message": {"role": "assistant", "content": "done"}})
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "scan_stats", "arguments": "{}"}}]}})

    p = _ollama(handler)
    step = p.chat_step("sys", [{"role": "user", "content": "q"}], ai.TOOLS)
    assert step.stop == "tool_use" and step.tool_calls[0].name == "scan_stats" and step.tool_calls[0].args == {}
    convo = [{"role": "user", "content": "q"},
             {"role": "assistant", "content": "", "tool_calls": step.tool_calls},
             {"role": "tool", "tool_call_id": step.tool_calls[0].id, "name": "scan_stats", "content": "{}"}]
    assert p.chat_step("sys", convo, ai.TOOLS).text == "done"


def test_ollama_status_unreachable():
    def handler(req):
        raise httpx.ConnectError("down")

    st = _ollama(handler).status()
    assert st["enabled"] is False and st["reachable"] is False


# ------------------------------------------------------------------ Anthropic provider (fake client)
def test_anthropic_refusal_maps_to_422():
    resp = SimpleNamespace(stop_reason="refusal", stop_details=SimpleNamespace(category="cyber"), content=[])
    fake = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: resp)))
    p = AnthropicProvider("claude-opus-5-5", client=fake)
    with pytest.raises(LLMError) as ex:
        p.chat_step("sys", [{"role": "user", "content": "x"}], ai.TOOLS)
    assert ex.value.status == 422


def test_anthropic_sends_fallbacks_effort_and_strict_tools():
    seen = {}

    def create(**kw):
        seen.update(kw)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="hi")])

    fake = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    step = AnthropicProvider("claude-opus-5-5", effort="medium", client=fake).chat_step(
        "sys", [{"role": "user", "content": "x"}], ai.TOOLS)
    assert step.text == "hi" and seen["fallbacks"] == "default"
    assert seen["output_config"] == {"effort": "medium"} and "thinking" not in seen
    assert all(t["strict"] for t in seen["tools"])


def test_strict_schema_inlines_defs():
    sch = strict_json_schema(ai.AnalyzeOut)
    item = sch["properties"]["analyses"]["items"]
    assert "$defs" not in json.dumps(sch) and item["additionalProperties"] is False
    assert set(item["required"]) == set(ai.Analysis.model_fields)


# ------------------------------------------------------------------ disabled mode via the API
def test_disabled_mode_keeps_scanner_working(monkeypatch):
    monkeypatch.setattr(main_mod.settings, "ai_enabled", False)
    with TestClient(main_mod.app) as c:
        st = c.get("/api/ai/status").json()
        assert st["enabled"] is False and st["reason"] == "AI_ENABLED=false"
        assert c.post("/api/ai/analyze", json={}).status_code == 503
        assert c.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "hi"}]}).status_code == 503
        assert c.get("/api/health").status_code == 200
