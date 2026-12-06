"""Optional LLM intelligence layer, provider-agnostic (local Qwen via Ollama by default).

Division of labour
  * Python (engine.py) computes EVERY number: cycles, optimal size, exact profit, gas, net.
  * The LLM only adds qualitative fields (priority, risk, reasoning, concerns) and answers
    questions by calling tools that wrap existing Python functions.
  * After the LLM answers, a Python validation layer drops anything that does not refer to a
    shortlisted opportunity and re-runs the exact simulation, so displayed numbers never come
    from the model.

The scanner never depends on this module. Entry points that work without FastAPI:
    analyze_opportunities(engine, provider, top_n) -> dict   (same shape as POST /api/ai/analyze)
    run_chat(engine, provider, messages)           -> dict   (same shape as POST /api/ai/chat)

The chat loop is a manual tool loop over the provider interface (not a hosted agent): the tools read
in-process engine state (current reserves, last scan), so the loop runs inside this process.
"""
from __future__ import annotations

import json
import time
from typing import Any, Literal

from pydantic import BaseModel

from .config import Settings
from .llm import LLMError, LLMProvider, get_provider

AIError = LLMError  # backwards-compatible name


# ------------------------------------------------------------------ status / provider
def provider_for(s: Settings) -> LLMProvider:
    return get_provider(s)


def status(s: Settings, provider: LLMProvider | None = None) -> dict:
    if not s.ai_enabled:
        return {"enabled": False, "provider": s.llm_provider, "model": "", "reachable": False,
                "reason": "AI_ENABLED=false"}
    try:
        p = provider or get_provider(s)
    except LLMError as e:
        return {"enabled": False, "provider": s.llm_provider, "model": "", "reachable": False, "reason": e.detail}
    return p.status()


# ------------------------------------------------------------------ scan snapshot from the engine
def scan_snapshot(engine) -> dict:
    """The latest scan as the engine holds it (opportunities ranked by gross profit)."""
    if engine is None or not engine.last_stats:
        raise LLMError(400, "run a scan first")
    opps = sorted(engine.opportunities.values(), key=lambda o: -o["profit_eth"])
    return {"summary": engine.summary(), "stats": engine.last_stats, "opportunities": opps}


def _shortlist(engine, opps: list[dict], n: int) -> list[dict]:
    u = engine.u
    out = []
    for o in opps[:n]:
        pools = [u.pools[e >> 1] for e in o["edges"]]
        out.append({
            "opportunity_id": o["id"],
            "path": " -> ".join(o["path"]),
            "dexes": o["dexes"],
            "hops": o["hops"],
            "start_token": o["start_token"],
            "optimal_input": round(o["amount_in"], 10),
            "gross_profit_eth": o["profit_eth"],
            "gas_eth": o["gas_eth"],
            "net_profit_eth": o["net_profit_eth"],
            "roi_pct": round(o["roi_pct"], 6),
            "max_price_impact_pct": round(100 * max(h["price_impact"] for h in o["hop_details"]), 6),
            "min_pool_tvl_eth": round(min(p.tvl_eth for p in pools), 4),
        })
    return out


def _scan_context(engine, scan: dict) -> dict:
    s, st = scan["summary"], scan["stats"]
    return {
        "source": s["source"], "block": s["block"], "pools": s["pools"], "tokens": s["tokens"],
        "max_hops": s["max_hops"], "fee_multiplier": s["fee_multiplier"],
        "gas_price_gwei": engine.gas_price_gwei, "gas_per_hop": engine.gas_per_hop,
        "solver": st.get("solver"), "cycles_considered": st.get("cycles_considered", st.get("cycles_total")),
        "profitable_cycles_before_gas": st.get("profitable_cycles"),
        "opportunities_reported": len(scan["opportunities"]),
        "net_positive_after_gas": sum(1 for o in scan["opportunities"] if o["net_profit_eth"] > 0),
    }


# ------------------------------------------------------------------ analyze
class Analysis(BaseModel):
    opportunity_id: str
    priority: Literal["high", "medium", "low"]
    risk_level: Literal["low", "medium", "high"]
    reasoning: list[str]
    concerns: list[str]
    recommendation: str


class AnalyzeOut(BaseModel):
    summary: str
    analyses: list[Analysis]


SYSTEM_PROMPT = """You are a quantitative analyst reviewing the output of a deterministic DEX arbitrage \
scanner for Uniswap-V2-style pools. A Python engine has already computed every number: cycles, optimal \
input size, exact profit after pool fees, gas cost and net profit. Your job is judgement, not arithmetic.

Rules:
- Use only numbers that appear in the data or tool results you are given. Never invent or recompute \
prices, sizes or profits; if you mention a number, it must come from the provided data.
- If information you would need is missing (e.g. mempool competition, token transfer taxes, pool age), \
say so plainly instead of guessing.
- Nothing has been executed on-chain. Never say or imply that a trade was placed.
- Typical risk signals: net profit <= 0 after gas, very small pool TVL (stale or dust pools), high price \
impact, many hops (more state that can change before inclusion), tokens known for rebasing or \
fee-on-transfer behaviour, profits too small to survive competition.
- Be concise and concrete."""


def analyze_opportunities(engine, provider: LLMProvider, top_n: int | None = None, max_default: int = 10) -> dict:
    t0 = time.perf_counter()
    scan = scan_snapshot(engine)
    n = max(1, min(top_n or max_default, 50))
    short = _shortlist(engine, scan["opportunities"], n)
    if not short:
        raise LLMError(400, "the latest scan has no opportunities to analyse")
    payload = {"scan": _scan_context(engine, scan), "candidates": short}
    user = ("Analyse these arbitrage candidates. Return one analysis per candidate, copying its exact "
            "opportunity_id, plus a 2-4 sentence summary of what the scan says about the market.\n\n"
            + json.dumps(payload, indent=1))
    out: AnalyzeOut = provider.structured(SYSTEM_PROMPT, user, AnalyzeOut)
    return {"enabled": True, "provider": provider.name, "model": provider.model, "block": engine.u.block,
            "elapsed_ms": (time.perf_counter() - t0) * 1e3, "summary": out.summary,
            "analyses": validate_analyses(engine, scan, out.analyses, {c["opportunity_id"] for c in short})}


def validate_analyses(engine, scan: dict, analyses: list[Analysis], allowed_ids: set[str]) -> list[dict]:
    """Python validation layer: keep only analyses about shortlisted opportunities (first per id) and
    attach numbers recomputed by the exact integer simulation at the engine's current reserves."""
    by_id = {o["id"]: o for o in scan["opportunities"]}
    seen: set[str] = set()
    out = []
    for a in analyses:
        oid = a.opportunity_id
        if oid not in allowed_ids or oid in seen or oid not in by_id:
            continue
        seen.add(oid)
        fresh = engine.build_opportunity(tuple(by_id[oid]["edges"]))
        out.append({**a.model_dump(), "validation": {
            # still_profitable: exact simulation at current reserves still returns more than the input
            # after pool fees; gas is reflected separately in net_profit_eth.
            "still_profitable": fresh is not None,
            "exact_profit_eth": fresh["profit_eth"] if fresh else 0.0,
            "net_profit_eth": fresh["net_profit_eth"] if fresh else -by_id[oid]["gas_eth"],
            "checked_block": engine.u.block,
        }})
    return out


# ------------------------------------------------------------------ chat tools
def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOLS = [
    {"name": "list_opportunities",
     "description": "List the best opportunities from the latest scan, ranked by gross profit in ETH.",
     "parameters": _obj({"limit": {"type": "integer", "description": "how many to return (1-50)"}}, ["limit"])},
    {"name": "get_opportunity",
     "description": "Full detail of one opportunity: path, optimal size, per-hop amounts, price impact, profit, gas.",
     "parameters": _obj({"opportunity_id": {"type": "string"}}, ["opportunity_id"])},
    {"name": "what_if_gas",
     "description": "Recompute gas cost and net profit of the current opportunities at a different gas price.",
     "parameters": _obj({"gas_price_gwei": {"type": "number"}}, ["gas_price_gwei"])},
    {"name": "get_pool",
     "description": "Reserves, tokens, fee and TVL of a pool by its address.",
     "parameters": _obj({"address": {"type": "string"}}, ["address"])},
    {"name": "scan_stats",
     "description": "Summary of the latest scan: universe size, solver, timings, counts.",
     "parameters": _obj({}, [])},
    {"name": "explain_pruning",
     "description": "How the solver searches and prunes, plus the latest search statistics.",
     "parameters": _obj({}, [])},
]
TOOL_NAMES = {t["name"] for t in TOOLS}


def _brief(o: dict) -> dict:
    return {k: o[k] for k in ("id", "path", "dexes", "hops", "start_token", "amount_in", "profit_eth",
                              "gas_eth", "net_profit_eth", "roi_pct")}


def run_tool(engine, scan: dict, name: str, args: dict) -> Any:
    opps = scan["opportunities"]
    if name not in TOOL_NAMES:
        raise KeyError(f"unknown tool '{name}'. Available: {sorted(TOOL_NAMES)}")
    if name == "list_opportunities":
        lim = max(1, min(int(args.get("limit", 10) or 10), 50))
        return [_brief(o) for o in opps[:lim]]
    if name == "get_opportunity":
        oid = str(args.get("opportunity_id", ""))
        o = engine.opportunities.get(oid)
        if o is None:
            raise KeyError(f"unknown opportunity_id {oid!r}; call list_opportunities to see valid ids")
        return o
    if name == "what_if_gas":
        g = float(args.get("gas_price_gwei", -1))
        if g < 0:
            raise ValueError("gas_price_gwei must be a number >= 0")
        rows = sorted(({"id": o["id"], "path": o["path"], "profit_eth": o["profit_eth"],
                        "gas_eth": o["hops"] * engine.gas_per_hop * g * 1e-9,
                        "net_profit_eth": o["profit_eth"] - o["hops"] * engine.gas_per_hop * g * 1e-9}
                       for o in opps), key=lambda r: -r["net_profit_eth"])
        top = opps[0] if opps else None
        return {"gas_price_gwei": g, "net_positive": sum(r["net_profit_eth"] > 0 for r in rows),
                "total": len(rows), "best": rows[:10],
                "breakeven_gas_gwei_for_top_opportunity":
                    top["profit_eth"] / (top["hops"] * engine.gas_per_hop * 1e-9) if top else None}
    if name == "get_pool":
        addr = str(args.get("address", "")).lower()
        u = engine.u
        for p in u.pools:
            if p.address.lower() == addr:
                t0, t1 = u.tokens[p.token0], u.tokens[p.token1]
                return {"address": p.address, "dex": p.dex, "token0": t0.symbol, "token1": t1.symbol,
                        "reserve0": p.reserve0 / 10 ** t0.decimals, "reserve1": p.reserve1 / 10 ** t1.decimals,
                        "fee_pct": p.fee_bps / 100, "tvl_eth": p.tvl_eth, "block": u.block}
        raise KeyError(f"no pool with address {args.get('address')!r}")
    if name == "scan_stats":
        return {**_scan_context(engine, scan), "stats": scan["stats"]}
    # explain_pruning
    return {
        "search": "Cycles start and end at base tokens; DFS over the token graph with no token or pool reused.",
        "edge_weight": "w = -ln(gamma * r_out / r_in); a cycle is profitable for a tiny trade iff sum(w) < 0.",
        "bound": "D_r[v] = min weight of any walk v -> start with <= r edges (layered Bellman-Ford). A branch "
                 "with path weight W at v is cut when W + D_r[v] >= 0. Walks include every simple path, so the "
                 "bound never over-estimates and no profitable cycle is lost.",
        "sizing": "Each hop is a Moebius map; the cycle composes to F(x)=p*x/(q+s*x), optimum x*=(sqrt(pq)-q)/s.",
        "last_stats": scan["stats"],
    }


CHAT_SYSTEM = SYSTEM_PROMPT + ("\n\nAnswer the user's questions about the latest scan. Call the tools to get "
                               "facts; do not answer numeric questions from memory.")


def run_chat(engine, provider: LLMProvider, messages: list[dict], max_turns: int = 8) -> dict:
    t0 = time.perf_counter()
    scan = scan_snapshot(engine)
    convo: list[dict] = [{"role": m["role"], "content": m["content"]} for m in messages
                         if (m.get("content") or "").strip()]  # empty turns break some providers
    calls: list[dict] = []
    for _ in range(max_turns):
        step = provider.chat_step(CHAT_SYSTEM, convo, TOOLS)
        if step.stop == "refusal":
            raise LLMError(422, f"{provider.name} declined this request ({step.detail})")
        if step.stop == "max_tokens":
            raise LLMError(502, f"{provider.name} answer was cut off (max tokens)")
        if step.stop != "tool_use" or not step.tool_calls:
            reply = (step.text or "").strip() or (
                "The model returned an empty answer. Try rephrasing the question."
                + (f" (tools used: {', '.join(c['name'] for c in calls)})" if calls else ""))
            return {"reply": reply, "tool_calls": calls, "elapsed_ms": (time.perf_counter() - t0) * 1e3}
        convo.append({"role": "assistant", "content": step.text, "tool_calls": step.tool_calls, "raw": step.raw})
        for c in step.tool_calls:
            try:
                text, err = json.dumps(run_tool(engine, scan, c.name, c.args), default=str), False
            except Exception as e:  # noqa: BLE001 - every tool failure goes back to the model
                text, err = f"Error: {e}", True
            convo.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": text, "is_error": err})
            calls.append({"name": c.name, "input": c.args, "result_preview": text[:300]})
    return {"reply": f"Stopped after {max_turns} tool turns without a final answer.",
            "tool_calls": calls, "elapsed_ms": (time.perf_counter() - t0) * 1e3}
