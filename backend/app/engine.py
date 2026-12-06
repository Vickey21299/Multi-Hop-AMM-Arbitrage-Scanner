"""Arbitrage engine: owns the universe + graph, runs the three solvers, sizes trades.

Solvers (same answers, different speed — see tests/test_solvers.py):
  naive  : enumerate every cycle, size each with golden-section search on a float simulation.
  pruned : bound-pruned DFS (pathfinding.pruned_search) + closed-form sizing.
  vector : cycles enumerated ONCE into an int matrix ("watch-list"); every scan evaluates all
           rows with K vectorised Moebius compositions. On reserve updates only rows touching
           changed pools are re-evaluated (pool -> cycles inverted index).
"""
from __future__ import annotations

import hashlib
import math
import time
from dataclasses import asdict

import numpy as np

from .graph import Graph, build_graph, update_pool_reserves
from .models import Universe
from .optimizer import compose, golden_section, optimal_input, simulate_exact
from .pathfinding import Cycle, enumerate_cycles, pruned_search


class Engine:
    def __init__(self, u: Universe, max_hops: int, base_symbols: list[str], fee_multiplier: float = 1.0,
                 gas_price_gwei: float = 10.0, gas_per_hop: int = 100_000, watchlist_max: int = 3_000_000,
                 max_results: int = 200):
        self.u = u
        self.max_hops = max_hops
        self.fee_multiplier = fee_multiplier
        self.gas_price_gwei = gas_price_gwei
        self.gas_per_hop = gas_per_hop
        self.watchlist_max = watchlist_max
        self.max_results = max_results
        self.last_profitable_count = 0
        self.last_stats: dict = {}
        self.bases = [i for i in (u.token_id(s) for s in base_symbols) if i is not None]
        t = time.perf_counter()
        self.g: Graph = build_graph(u, fee_multiplier)
        self.build_graph_ms = (time.perf_counter() - t) * 1e3
        self.watch: np.ndarray | None = None     # int64[n_cycles, K], padded with -1
        self.watch_len: np.ndarray | None = None
        self.pool_ptr: np.ndarray | None = None  # CSR pool -> cycle rows
        self.pool_rows: np.ndarray | None = None
        self.watch_build_ms = 0.0
        self.opportunities: dict[str, dict] = {}

    # ------------------------------------------------------------------ sizing & reporting
    def _reserves(self, edges: Cycle) -> list[tuple[int, int]]:
        out = []
        for e in edges:
            p = self.u.pools[e >> 1]
            out.append((p.reserve0, p.reserve1) if e % 2 == 0 else (p.reserve1, p.reserve0))
        return out

    def build_opportunity(self, edges: Cycle, x_float: float | None = None) -> dict | None:
        """Exact integer check + report. x_float = optimal input (raw units) if already known."""
        g, u = self.g, self.u
        p, s = compose(list(edges), g)
        if x_float is None:
            x_float, _ = optimal_input(p, s)
        x = int(x_float)
        if x <= 0:
            return None
        final, hops = simulate_exact(x, list(edges), g, self._reserves(edges))
        profit_raw = final - x
        if profit_raw <= 0:  # rounding / tiny opportunity
            return None
        start = int(g.src[edges[0]])
        tok = u.tokens[start]
        scale = 10 ** tok.decimals
        profit = profit_raw / scale
        profit_eth = profit * tok.price_eth
        gas_eth = len(edges) * self.gas_per_hop * self.gas_price_gwei * 1e-9
        path = [u.symbol(start)] + [u.symbol(int(g.dst[e])) for e in edges]
        oid = hashlib.sha1(",".join(map(str, edges)).encode()).hexdigest()[:12]
        opp = {
            "id": oid,
            "path": path,
            "dexes": [u.pools[e >> 1].dex for e in edges],
            "pools": [u.pools[e >> 1].address for e in edges],
            "edges": list(map(int, edges)),
            "hops": len(edges),
            "start_token": tok.symbol,
            "amount_in": x / scale,
            "amount_out": final / scale,
            "profit": profit,
            "profit_eth": profit_eth,
            "gas_eth": gas_eth,
            "net_profit_eth": profit_eth - gas_eth,
            "roi_pct": 100 * profit_raw / x,
            "marginal_gain_pct": 100 * (p - 1),  # profit of an infinitesimal trade
            "hop_details": [
                {**asdict(h), "token_in": u.symbol(h.token_in), "token_out": u.symbol(h.token_out),
                 "dex": u.pools[h.pool].dex, "pool_address": u.pools[h.pool].address,
                 "amount_in": h.amount_in / 10 ** u.tokens[h.token_in].decimals,
                 "amount_out": h.amount_out / 10 ** u.tokens[h.token_out].decimals}
                for h in hops
            ],
        }
        return opp

    def profit_curve(self, edges: Cycle, points: int = 60) -> list[dict]:
        """Profit vs input size (slippage view): 0 .. 2.5 * x*."""
        p, s = compose(list(edges), self.g)
        xs, _ = optimal_input(p, s)
        if xs <= 0:
            xs = float(self.g.r_in[edges[0]]) * 1e-3
        dec = 10 ** self.u.tokens[int(self.g.src[edges[0]])].decimals
        out = []
        for i in range(points + 1):
            x = 2.5 * xs * i / points
            fx = p * x / (1 + s * x)
            out.append({"amount_in": x / dec, "profit": (fx - x) / dec})
        return out

    # ------------------------------------------------------------------ solvers
    def _finish(self, found: list[tuple[Cycle, float, float]], min_profit_eth: float) -> list[dict]:
        """found = [(cycle, x*, gross profit in raw start-token units)].

        Rank by the float profit estimate (cheap), then run the exact integer simulation and build
        the full report only for the best `max_results` cycles: reporting is the expensive part.
        """
        toks, src = self.u.tokens, self.g.src
        est = [(gross * toks[int(src[c[0]])].price_eth / 10 ** toks[int(src[c[0]])].decimals, c, x)
               for c, x, gross in found]
        est.sort(key=lambda t: -t[0])
        opps = []
        for e_eth, c, x in est[:self.max_results]:
            if e_eth < min_profit_eth:
                break
            o = self.build_opportunity(c, x)
            if o and o["profit_eth"] >= min_profit_eth:
                opps.append(o)
        opps.sort(key=lambda o: -o["profit_eth"])
        self.opportunities = {o["id"]: o for o in opps}
        self.last_profitable_count = len(found)
        return opps

    def solve_naive(self, min_profit_eth: float = 0.0) -> tuple[list[dict], dict]:
        t0 = time.perf_counter()
        cycles, st = enumerate_cycles(self.g, self.bases, self.max_hops)
        t1 = time.perf_counter()
        found = []
        for c in cycles:
            x, prof = golden_section(list(c), self.g)
            if prof > 0:
                found.append((c, x, prof))
        t2 = time.perf_counter()
        opps = self._finish(found, min_profit_eth)
        t3 = time.perf_counter()
        return opps, {"solver": "naive", "profitable_cycles": self.last_profitable_count, "cycles_considered": len(cycles), "expanded": st.expanded,
                      "search_ms": (t1 - t0) * 1e3, "sizing_ms": (t2 - t1) * 1e3,
                      "report_ms": (t3 - t2) * 1e3, "total_ms": (t3 - t0) * 1e3}

    def solve_pruned(self, min_profit_eth: float = 0.0) -> tuple[list[dict], dict]:
        t0 = time.perf_counter()
        cycles, st = pruned_search(self.g, self.bases, self.max_hops)
        t1 = time.perf_counter()
        found = []
        for c in cycles:
            x, prof = optimal_input(*compose(list(c), self.g))
            if prof > 0:
                found.append((c, x, prof))
        t2 = time.perf_counter()
        opps = self._finish(found, min_profit_eth)
        t3 = time.perf_counter()
        return opps, {"solver": "pruned", "profitable_cycles": self.last_profitable_count, "cycles_considered": st.cycles_seen, "expanded": st.expanded,
                      "pruned": st.pruned, "search_ms": (t1 - t0) * 1e3, "sizing_ms": (t2 - t1) * 1e3,
                      "report_ms": (t3 - t2) * 1e3, "total_ms": (t3 - t0) * 1e3}

    # ---- vector engine
    def build_watchlist(self) -> None:
        t0 = time.perf_counter()
        cycles, _ = enumerate_cycles(self.g, self.bases, self.max_hops, limit=self.watchlist_max)
        K = self.max_hops
        W = np.full((len(cycles), K), -1, np.int64)
        L = np.empty(len(cycles), np.int64)
        for i, c in enumerate(cycles):
            W[i, :len(c)] = c
            L[i] = len(c)
        self.watch, self.watch_len = W, L
        # inverted index pool -> rows (CSR), built with numpy sorting
        rows = np.repeat(np.arange(len(cycles)), K)
        pools = np.where(W.ravel() >= 0, W.ravel() >> 1, -1)
        keep = pools >= 0
        rows, pools = rows[keep], pools[keep]
        order = np.argsort(pools, kind="stable")
        self.pool_rows = rows[order]
        self.pool_ptr = np.zeros(len(self.u.pools) + 1, np.int64)
        self.pool_ptr[1:] = np.cumsum(np.bincount(pools, minlength=len(self.u.pools)))
        self.watch_build_ms = (time.perf_counter() - t0) * 1e3

    def evaluate_rows(self, rows: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Vectorised closed-form evaluation. Returns (row ids, x*, gross profit) of profitable rows."""
        g = self.g
        W = self.watch if rows is None else self.watch[rows]
        n = len(W)
        p = np.ones(n); s = np.zeros(n)
        for k in range(W.shape[1]):
            e = W[:, k]
            m = e >= 0
            ek = np.where(m, e, 0)
            a, b, gm = g.r_in[ek], g.r_out[ek], g.gamma[ek]
            s = np.where(m, s + gm * p / a, s)
            p = np.where(m, gm * b * p / a, p)
        prof_mask = p > 1.0 + 1e-12
        x = np.zeros(n); gross = np.zeros(n)
        x[prof_mask] = (np.sqrt(p[prof_mask]) - 1.0) / s[prof_mask]
        gross[prof_mask] = p[prof_mask] * x[prof_mask] / (1 + s[prof_mask] * x[prof_mask]) - x[prof_mask]
        idx = np.nonzero(prof_mask)[0]
        ids = idx if rows is None else rows[idx]
        return ids, x[idx], gross[idx]

    def _row_cycle(self, r: int) -> Cycle:
        return tuple(int(e) for e in self.watch[r, :self.watch_len[r]])

    def solve_vector(self, min_profit_eth: float = 0.0) -> tuple[list[dict], dict]:
        built_now = self.watch is None
        if built_now:
            self.build_watchlist()
        t0 = time.perf_counter()
        ids, xs, gross = self.evaluate_rows()
        t1 = time.perf_counter()
        opps = self._finish([(self._row_cycle(r), x, gr) for r, x, gr in zip(ids.tolist(), xs.tolist(), gross.tolist())],
                            min_profit_eth)
        t2 = time.perf_counter()
        return opps, {"solver": "vector", "profitable_cycles": self.last_profitable_count, "cycles_considered": int(len(self.watch)),
                      "watchlist_build_ms": self.watch_build_ms if built_now else 0.0,
                      "search_ms": (t1 - t0) * 1e3, "sizing_ms": 0.0, "report_ms": (t2 - t1) * 1e3,
                      "total_ms": (t2 - t0) * 1e3 + (self.watch_build_ms if built_now else 0.0)}

    def solve(self, solver: str, min_profit_eth: float = 0.0) -> tuple[list[dict], dict]:
        fn = {"naive": self.solve_naive, "pruned": self.solve_pruned, "vector": self.solve_vector}[solver]
        opps, stats = fn(min_profit_eth)
        self.last_stats = stats
        return opps, stats

    # ------------------------------------------------------------------ incremental refresh
    def apply_updates(self, changed_pools: list[int], min_profit_eth: float = 0.0) -> tuple[list[dict], dict]:
        """Reserves of `changed_pools` were updated in self.u -> refresh graph + affected cycles only."""
        if self.watch is None:
            self.build_watchlist()
        t0 = time.perf_counter()
        if changed_pools:
            update_pool_reserves(self.g, self.u, changed_pools)
        t1 = time.perf_counter()
        if changed_pools:
            parts = [self.pool_rows[self.pool_ptr[p]:self.pool_ptr[p + 1]] for p in changed_pools]
            rows = np.unique(np.concatenate(parts)) if parts else np.empty(0, np.int64)
        else:
            rows = np.empty(0, np.int64)
        ids, xs, _ = self.evaluate_rows(rows) if len(rows) else (np.empty(0, np.int64), np.empty(0), None)
        t2 = time.perf_counter()
        # merge: keep untouched opportunities, replace those on affected rows
        affected_pools = set(changed_pools)
        kept = [o for o in self.opportunities.values()
                if not any((e >> 1) in affected_pools for e in o["edges"])]
        new = [o for o in (self.build_opportunity(self._row_cycle(r), x) for r, x in zip(ids.tolist(), xs.tolist()))
               if o and o["profit_eth"] >= min_profit_eth]
        opps = sorted(kept + new, key=lambda o: -o["profit_eth"])[:self.max_results]
        self.opportunities = {o["id"]: o for o in opps}
        t3 = time.perf_counter()
        self.last_stats = {"solver": "incremental", "changed_pools": len(changed_pools),
                      "cycles_reevaluated": int(len(rows)), "cycles_total": int(len(self.watch)),
                      "graph_update_ms": (t1 - t0) * 1e3, "search_ms": (t2 - t1) * 1e3,
                      "report_ms": (t3 - t2) * 1e3, "total_ms": (t3 - t0) * 1e3}
        return opps, self.last_stats

    def summary(self) -> dict:
        return {"tokens": len(self.u.tokens), "pools": len(self.u.pools), "edges": int(self.g.n_edges),
                "bases": [self.u.symbol(b) for b in self.bases], "max_hops": self.max_hops,
                "fee_multiplier": self.fee_multiplier, "source": self.u.source, "block": self.u.block,
                "watchlist_cycles": None if self.watch is None else int(len(self.watch)),
                "build_graph_ms": self.build_graph_ms}
