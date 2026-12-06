"""Cycle search on the token graph.

Both searches root cycles at *base tokens* (WETH, stables, WBTC): profit is then measured in
a liquid asset and there is always a flash-loan source. To report each cycle exactly once, the
search from base i never visits bases j < i (a cycle is owned by its first base in list order).

* enumerate_cycles  : every simple cycle with 2..K hops (no pool or token reused). Used by the
                      naive solver and to build the engine's watch-list.
* pruned_search     : same DFS, but a branch is cut as soon as it provably cannot close into a
                      negative-weight (profitable) cycle. The bound D_r[v] = min weight of ANY walk
                      v -> start with <= r edges (layered Bellman-Ford on the full graph). Walks are
                      a superset of the simple paths the DFS can still take, so the bound never
                      over-estimates: pruning is exact, no profitable cycle is lost.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .graph import Graph

Cycle = tuple[int, ...]  # sequence of edge ids, starts and ends at a base token


@dataclass
class SearchStats:
    expanded: int = 0     # DFS edge relaxations
    cycles_seen: int = 0  # closed cycles considered
    pruned: int = 0


def _out_lists(g: Graph) -> list[list[int]]:
    adj = g.adj.tolist(); ptr = g.indptr.tolist()
    return [adj[ptr[v]:ptr[v + 1]] for v in range(g.n_tokens)]


def enumerate_cycles(g: Graph, bases: list[int], max_hops: int, limit: int | None = None) -> tuple[list[Cycle], SearchStats]:
    out = _out_lists(g)
    dst = g.dst.tolist()
    st = SearchStats()
    cycles: list[Cycle] = []
    for bi, s in enumerate(bases):
        banned = set(bases[:bi])
        path: list[int] = []
        on_path = {s}
        used_pools: set[int] = set()

        def dfs(v: int) -> None:
            for e in out[v]:
                st.expanded += 1
                pid = e >> 1
                if pid in used_pools:
                    continue
                w = dst[e]
                if w == s:
                    if path:  # >= 2 hops
                        st.cycles_seen += 1
                        cycles.append(tuple(path) + (e,))
                    continue
                if w in on_path or w in banned or len(path) + 1 >= max_hops:
                    continue
                path.append(e); on_path.add(w); used_pools.add(pid)
                dfs(w)
                path.pop(); on_path.discard(w); used_pools.discard(pid)
                if limit and len(cycles) >= limit:
                    return

        dfs(s)
        if limit and len(cycles) >= limit:
            break
    return cycles, st


def walk_bounds(g: Graph, s: int, max_hops: int) -> np.ndarray:
    """D[h][v] = min total logw over walks v -> s using at most h edges (h = 0..max_hops-1)."""
    n = g.n_tokens
    D = np.full((max_hops, n), np.inf)
    D[0, s] = 0.0
    has_out = g.indptr[1:] > g.indptr[:-1]
    starts = g.indptr[:-1][has_out]
    for h in range(1, max_hops):
        cand = g.logw[g.adj] + D[h - 1][g.dst[g.adj]]  # edges grouped by source (CSR order)
        best = np.full(n, np.inf)
        best[has_out] = np.minimum.reduceat(cand, starts)  # per-source minimum, vectorised
        D[h] = np.minimum(D[h - 1], best)
    return D


def pruned_search(g: Graph, bases: list[int], max_hops: int, min_log_profit: float = 1e-9) -> tuple[list[Cycle], SearchStats]:
    out = _out_lists(g)
    dst = g.dst.tolist()
    lw = g.logw.tolist()
    st = SearchStats()
    cycles: list[Cycle] = []
    thr = -min_log_profit
    for bi, s in enumerate(bases):
        Dl = walk_bounds(g, s, max_hops).tolist()
        banned = set(bases[:bi])
        path: list[int] = []
        on_path = {s}
        used_pools: set[int] = set()

        def dfs(v: int, W: float) -> None:
            depth = len(path) + 1  # hops after taking the next edge
            rem = max_hops - depth
            for e in out[v]:
                st.expanded += 1
                pid = e >> 1
                if pid in used_pools:
                    continue
                w = dst[e]
                nw = W + lw[e]
                if w == s:
                    if path:
                        st.cycles_seen += 1
                        if nw < thr:
                            cycles.append(tuple(path) + (e,))
                    continue
                if rem == 0 or w in on_path or w in banned:
                    continue
                if nw + Dl[rem][w] >= thr:  # cannot close profitably within `rem` more edges
                    st.pruned += 1
                    continue
                path.append(e); on_path.add(w); used_pools.add(pid)
                dfs(w, nw)
                path.pop(); on_path.discard(w); used_pools.discard(pid)

        dfs(s, 0.0)
    return cycles, st
