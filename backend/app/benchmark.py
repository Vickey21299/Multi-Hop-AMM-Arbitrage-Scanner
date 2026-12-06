"""Scaling benchmark: how do the solvers behave as the number of pools grows?"""
from __future__ import annotations

import time

import numpy as np

from .engine import Engine
from .synthetic import generate, perturb

BASES = ["WETH", "USDC", "USDT", "DAI", "WBTC"]


def run_one(n_pools: int, max_hops: int, seed: int, noise: float, naive_max_pools: int,
            fee_multiplier: float = 1.0, watchlist_max: int = 3_000_000, update_frac: float = 0.01) -> dict:
    t0 = time.perf_counter()
    u = generate(n_pools, seed=seed, noise=noise)
    gen_ms = (time.perf_counter() - t0) * 1e3
    row: dict = {"pools": len(u.pools), "tokens": len(u.tokens), "max_hops": max_hops, "generate_ms": gen_ms}

    eng = Engine(u, max_hops, BASES, fee_multiplier, watchlist_max=watchlist_max)
    row["edges"] = int(eng.g.n_edges)

    if n_pools <= naive_max_pools:
        o, st = eng.solve("naive")
        row.update(naive_ms=st["total_ms"], naive_cycles=st["cycles_considered"], naive_found=st["profitable_cycles"])
    else:
        row.update(naive_ms=None, naive_cycles=None, naive_found=None)

    o, st = eng.solve("pruned")
    row.update(pruned_ms=st["total_ms"], pruned_search_ms=st["search_ms"], pruned_expanded=st["expanded"],
               pruned_cycles_closed=st["cycles_considered"], pruned_found=st["profitable_cycles"])

    o, st = eng.solve("vector")
    row.update(watchlist_build_ms=st["watchlist_build_ms"], watchlist_cycles=st["cycles_considered"],
               watchlist_truncated=st["cycles_considered"] >= watchlist_max,
               vector_eval_ms=st["search_ms"], vector_found=st["profitable_cycles"])

    rng = np.random.default_rng(seed)
    eng.apply_updates(perturb(u, 1, rng))  # untimed warm-up: first call pays one-off numpy dispatch costs
    changed = perturb(u, max(1, int(len(u.pools) * update_frac)), rng)
    o, st = eng.apply_updates(changed)
    # incremental_ms = graph update + re-evaluation of affected rows (comparable to vector_eval_ms);
    # building exact reports for new opportunities is listed separately.
    row.update(incremental_ms=st["graph_update_ms"] + st["search_ms"], incremental_report_ms=st["report_ms"],
               incremental_rows=st["cycles_reevaluated"],
               incremental_changed_pools=st["changed_pools"])
    return row


def run(sizes: list[int], max_hops: int = 4, seed: int = 42, noise: float = 0.01, naive_max_pools: int = 1500,
        fee_multiplier: float = 1.0, watchlist_max: int = 3_000_000) -> list[dict]:
    return [run_one(n, max_hops, seed, noise, naive_max_pools, fee_multiplier, watchlist_max) for n in sizes]
