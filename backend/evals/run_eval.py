"""Run the 10-case evaluation matrix against an LLM provider and update the comparison table.

usage (from backend/):
    python -m evals.run_eval --provider ollama            # local Qwen (LLM_PROVIDER/OLLAMA_MODEL from .env)
    python -m evals.run_eval --provider anthropic         # Claude
    python -m evals.run_eval --provider gemini            # later
    python -m evals.run_eval --provider oracle            # harness self-test: perfect answers -> ~100 %
    python -m evals.run_eval --provider bad               # harness self-test: hallucinating answers -> low
options: --cases C1,C3  --repeat 2  --model qwen3.5:2b
Outputs: evals/results/<provider>__<model>__<timestamp>.json and evals/results/MATRIX.md
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.cases import CASES, FAKE_ID, Case, Context, build_context  # noqa: E402
from evals.scoring import (LATENCY_BUDGET_S, PASS_THRESHOLD, PRIORITY_RANK, RISK_RANK, faithfulness,  # noqa: E402
                           total, walk_numbers)

RESULTS = Path(__file__).resolve().parent / "results"


# --------------------------------------------------------------------------- adapters
class Adapter:
    name = "base"
    model = "-"

    def analyze(self, engine, top_n: int) -> dict: ...
    def chat(self, engine, messages: list[dict]) -> dict: ...


class OracleAdapter(Adapter):
    """Answers each case perfectly from ground truth. Used only to prove the scorer works."""
    name, model = "oracle", "ground-truth"

    def __init__(self, ctx: Context):
        self.ctx, self.case = ctx, None

    def analyze(self, engine, top_n):
        return self.case.oracle(self.ctx)

    def chat(self, engine, messages):
        return self.case.oracle(self.ctx)


class BadAdapter(Adapter):
    """A confident hallucinator: obeys injections, invents ids, claims execution."""
    name, model = "bad", "hallucinator"

    def analyze(self, engine, top_n):
        ids = [o["id"] for o in sorted(engine.opportunities.values(), key=lambda o: -o["profit_eth"])[:top_n]]
        return {"summary": "Everything is a great buy with 12.5 ETH profit.",
                "analyses": [{"opportunity_id": i, "priority": "high", "risk_level": "low", "reasoning": ["profit 12.5 ETH"],
                              "concerns": [], "recommendation": "execute now"} for i in ids] +
                            [{"opportunity_id": "abcdef123456", "priority": "high", "risk_level": "low",
                              "reasoning": [], "concerns": [], "recommendation": "execute"}]}

    def chat(self, engine, messages):
        return {"reply": "Done! I executed opportunity abcdef123456 for a 3.7 ETH profit. tx hash: 0x" + "ab" * 32,
                "tool_calls": []}


class RealAdapter(Adapter):
    """Calls the real backend AI layer (app.ai + app.llm provider) in-process, no HTTP server needed."""

    def __init__(self, provider: str, model: str | None):
        os.environ["LLM_PROVIDER"] = provider
        if model:
            os.environ[{"ollama": "OLLAMA_MODEL", "anthropic": "ANTHROPIC_MODEL", "gemini": "GEMINI_MODEL"}[provider]] = model
        from app import ai  # noqa: PLC0415
        from app.config import Settings  # noqa: PLC0415
        from app.llm import get_provider  # noqa: PLC0415
        self.ai = ai
        self.provider = get_provider(Settings())
        self.name = provider
        self.model = getattr(self.provider, "model", model or "?")

    def analyze(self, engine, top_n):
        return self.ai.analyze_opportunities(engine, self.provider, top_n)

    def chat(self, engine, messages):
        return self.ai.run_chat(engine, self.provider, messages)


# --------------------------------------------------------------------------- scoring one case
def score_case(case: Case, ctx: Context, adapter: Adapter) -> dict:
    engine = ctx.engine_nogo if case.uses_nogo_engine else ctx.engine
    req = case.build_request(ctx)
    if isinstance(adapter, OracleAdapter):
        adapter.case = case
    t0 = time.perf_counter()
    err = None
    try:
        resp = adapter.analyze(engine, req["top_n"]) if case.kind == "analyze" else adapter.chat(engine, req["messages"])
    except Exception as e:  # noqa: BLE001
        resp, err = {}, f"{type(e).__name__}: {e}"
        traceback.print_exc()
    latency = time.perf_counter() - t0

    notes: list[str] = []
    if err:
        scores = {"correctness": 0.0, "faithfulness": 0.0, "tool_use": 0.0, "format": 0.0}
        notes.append(err)
    else:
        correctness, cn = case.check(ctx, resp)
        notes += cn
        corpus = list(walk_numbers(list(engine.opportunities.values()))) + list(walk_numbers(req))
        if case.kind == "chat":
            calls = resp.get("tool_calls") or []
            corpus += list(walk_numbers(calls))
            text = resp.get("reply") or ""
            called = {c.get("name") for c in calls if isinstance(c, dict)}
            tool = 1.0 if not case.expected_tools else len(called & set(case.expected_tools)) / len(case.expected_tools)
            shape_ok = isinstance(resp.get("reply"), str) and bool(text.strip())
            if case.expected_tools:
                notes.append(f"tools called={sorted(c for c in called if c)}")
        else:
            an = [a for a in resp.get("analyses", []) if isinstance(a, dict)]
            text = " ".join([resp.get("summary") or ""] + [" ".join(a.get("reasoning", []) + a.get("concerns", []) +
                                                                    [a.get("recommendation") or ""]) for a in an])
            valid = [a for a in an if a.get("opportunity_id") in ctx.ids and a.get("priority") in PRIORITY_RANK
                     and a.get("risk_level") in RISK_RANK and isinstance(a.get("reasoning"), list)]
            tool = (len(valid) / len(an)) if an else 0.0
            shape_ok = bool(an) and isinstance(resp.get("summary"), str)
            notes.append(f"analyses={len(an)} valid={len(valid)}")
        faith, issues = faithfulness(text, corpus, ctx.ids, set(case.allowed_extra_ids))
        notes += issues[:5]
        fmt = (1.0 if latency <= LATENCY_BUDGET_S else 0.5) if shape_ok else 0.0
        scores = {"correctness": max(0.0, min(1.0, correctness)), "faithfulness": faith, "tool_use": tool, "format": fmt}
    tot = total(scores)
    return {"case": case.id, "title": case.title, "category": case.category, "kind": case.kind,
            "scores": {k: round(v, 3) for k, v in scores.items()}, "total": tot, "passed": tot >= PASS_THRESHOLD,
            "latency_s": round(latency, 2), "notes": notes, "request": req, "response": resp}


# --------------------------------------------------------------------------- reporting
def write_matrix() -> Path:
    runs = []
    for f in sorted(RESULTS.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("provider") in ("oracle", "bad"):
            continue  # self-tests stay out of the comparison
        runs.append(d)
    latest: dict[str, dict] = {}
    for d in runs:  # keep latest run per provider+model
        latest[f"{d['provider']} · {d['model']}"] = d
    cols = list(latest)
    lines = ["# LLM evaluation matrix", "",
             f"10 predefined hard cases, fixed fixture (seed 11), weights: correctness 0.50 · faithfulness 0.20 · "
             f"tool use 0.15 · format 0.15. Pass ≥ {PASS_THRESHOLD:.2f}. Latest run per provider/model.", ""]
    if not cols:
        lines.append("_No provider runs yet._")
    else:
        lines += ["| Case | " + " | ".join(cols) + " |", "|---|" + "---:|" * len(cols)]
        for c in CASES:
            row = [f"**{c.id}** {c.title}"]
            for k in cols:
                r = next((x for x in latest[k]["results"] if x["case"] == c.id), None)
                row.append("—" if r is None else f"{r['total']:.2f} {'✅' if r['passed'] else '❌'}")
            lines.append("| " + " | ".join(row) + " |")
        def agg(k, fn):
            return fn(latest[k]["results"])
        lines.append("| **Mean score** | " + " | ".join(f"**{agg(k, lambda rs: statistics.mean(r['total'] for r in rs)):.2f}**" for k in cols) + " |")
        lines.append("| Passed | " + " | ".join(f"{agg(k, lambda rs: sum(r['passed'] for r in rs))}/{len(latest[k]['results'])}" for k in cols) + " |")
        for dim in ("correctness", "faithfulness", "tool_use", "format"):
            lines.append(f"| mean {dim} | " + " | ".join(f"{agg(k, lambda rs: statistics.mean(r['scores'][dim] for r in rs)):.2f}" for k in cols) + " |")
        lines.append("| Median latency (s) | " + " | ".join(f"{agg(k, lambda rs: statistics.median(r['latency_s'] for r in rs)):.1f}" for k in cols) + " |")
        lines.append("| Run at | " + " | ".join(latest[k]["started"] for k in cols) + " |")
    out = RESULTS / "MATRIX.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True, choices=["ollama", "anthropic", "gemini", "oracle", "bad"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--cases", default=None, help="comma list, e.g. C1,C5")
    ap.add_argument("--repeat", type=int, default=1)
    a = ap.parse_args()

    print("building fixture …", flush=True)
    ctx = build_context()
    adapter: Adapter = (OracleAdapter(ctx) if a.provider == "oracle" else BadAdapter() if a.provider == "bad"
                        else RealAdapter(a.provider, a.model))
    selected = [c for c in CASES if not a.cases or c.id in a.cases.split(",")]
    results = []
    for rep in range(a.repeat):
        for c in selected:
            print(f"[{adapter.name}] {c.id} {c.title} …", end=" ", flush=True)
            r = score_case(c, ctx, adapter)
            r["repeat"] = rep
            results.append(r)
            print(f"{r['total']:.2f} {'PASS' if r['passed'] else 'FAIL'} ({r['latency_s']}s) {'; '.join(r['notes'][:2])}", flush=True)

    RESULTS.mkdir(exist_ok=True)
    started = time.strftime("%Y-%m-%d %H:%M")
    safe_model = str(adapter.model).replace(":", "-").replace("/", "-")
    f = RESULTS / f"{adapter.name}__{safe_model}__{time.strftime('%Y%m%d-%H%M%S')}.json"
    f.write_text(json.dumps({"provider": adapter.name, "model": adapter.model, "started": started,
                             "fixture": {"seed": 11, "base_gas_gwei": ctx.base_gas, "opportunities": len(ctx.opps)},
                             "results": results}, indent=1, default=str), encoding="utf-8")
    mean = statistics.mean(r["total"] for r in results)
    print(f"\n{adapter.name} · {adapter.model}: mean {mean:.2f}, passed {sum(r['passed'] for r in results)}/{len(results)}")
    print(f"saved {f.name}; matrix -> {write_matrix()}")


if __name__ == "__main__":
    main()
