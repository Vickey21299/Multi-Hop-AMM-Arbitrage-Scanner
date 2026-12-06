"""Scaling benchmark -> benchmarks/results.md + results.json

usage:  python scripts/run_benchmark.py [--sizes 100,250,...] [--hops 3,4] [--noise 0.003]
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import benchmark  # noqa: E402
from app.config import get_settings  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "benchmarks"


def fmt_ms(v):
    if v is None:
        return "—"
    return f"{v:.3f}" if v < 1 else f"{v:,.1f}"


def main() -> None:
    s = get_settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="100,250,500,1000,2000,5000,10000")
    ap.add_argument("--hops", default="3,4")
    ap.add_argument("--noise", type=float, default=s.synthetic_noise)
    ap.add_argument("--seed", type=int, default=s.synthetic_seed)
    ap.add_argument("--naive-max", type=int, default=s.naive_max_pools)
    ap.add_argument("--max-pruned-pools-k4", type=int, default=10_000)
    a = ap.parse_args()
    sizes = [int(x) for x in a.sizes.split(",")]
    OUT.mkdir(exist_ok=True)
    all_rows = []
    md = [f"# Benchmarks\n",
          f"Machine: `{platform.processor() or platform.machine()}`, Python {platform.python_version()}, "
          f"{time.strftime('%Y-%m-%d %H:%M')}.  Synthetic graphs, seed={a.seed}, noise={a.noise}, real fees (0.25–0.30 %).\n",
          "Times in **ms**. *Naive* = enumerate every cycle + golden-section sizing. *Pruned* = bound-pruned DFS + "
          "closed-form sizing (one-shot, no precomputation). *Watch-list build* = one-off cycle enumeration for the "
          "vector engine; *Vector eval* = re-scan of ALL cycles; *Incremental* = graph update + re-scan of only the cycles touching the 1 % of pools that changed (rows = cycles re-evaluated).\n"]
    for k in [int(h) for h in a.hops.split(",")]:
        md += [f"\n## max_hops = {k}\n",
               "| pools | tokens | all cycles | naive | pruned | expanded (pruned) | profitable | watch-list build | vector eval | incremental (rows) |",
               "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for n in sizes:
            t = time.perf_counter()
            r = benchmark.run_one(n, k, a.seed, a.noise, a.naive_max, s.fee_multiplier, s.watchlist_max)
            all_rows.append(r)
            trunc = " (truncated)" if r["watchlist_truncated"] else ""
            md.append(f"| {r['pools']:,} | {r['tokens']:,} | {r['watchlist_cycles']:,}{trunc} | {fmt_ms(r['naive_ms'])} | "
                      f"{fmt_ms(r['pruned_ms'])} | {r['pruned_expanded']:,} | {r['pruned_found']:,} | "
                      f"{fmt_ms(r['watchlist_build_ms'])} | {fmt_ms(r['vector_eval_ms'])} | "
                      f"{fmt_ms(r['incremental_ms'])} ({r['incremental_rows']:,}) |")
            print(f"k={k} n={n} done in {time.perf_counter() - t:.1f}s", flush=True)
    (OUT / "results.json").write_text(json.dumps(all_rows, indent=1), encoding="utf-8")
    (OUT / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
