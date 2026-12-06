"""Token graph in struct-of-arrays form.

Every pool p gives two directed edges:
    e = 2p     : token0 -> token1   (r_in = reserve0, r_out = reserve1)
    e = 2p + 1 : token1 -> token0   (r_in = reserve1, r_out = reserve0)
so `pool = e >> 1` and `reverse(e) = e ^ 1` need no lookup table.

logw[e] = -ln(gamma * r_out / r_in) is the edge weight: a cycle is profitable at
infinitesimal size  <=>  sum(logw) < 0  (classic negative-cycle formulation).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .models import Universe


@dataclass
class Graph:
    n_tokens: int
    src: np.ndarray      # int32[E]
    dst: np.ndarray      # int32[E]
    r_in: np.ndarray     # float64[E]
    r_out: np.ndarray    # float64[E]
    gamma: np.ndarray    # float64[E]  (1 - fee)
    fee_ppm: np.ndarray  # int64[E]    fee in parts-per-million (for exact integer math)
    logw: np.ndarray     # float64[E]
    indptr: np.ndarray   # CSR: out-edges of node v are adj[indptr[v]:indptr[v+1]]
    adj: np.ndarray      # int32[E]  edge ids sorted by src

    @property
    def n_edges(self) -> int:
        return len(self.src)

    def out_edges(self, v: int) -> np.ndarray:
        return self.adj[self.indptr[v]:self.indptr[v + 1]]


def build_graph(u: Universe, fee_multiplier: float = 1.0) -> Graph:
    P = len(u.pools)
    t0 = np.fromiter((p.token0 for p in u.pools), np.int32, P)
    t1 = np.fromiter((p.token1 for p in u.pools), np.int32, P)
    r0 = np.fromiter((float(p.reserve0) for p in u.pools), np.float64, P)
    r1 = np.fromiter((float(p.reserve1) for p in u.pools), np.float64, P)
    fee = np.fromiter((p.fee_bps for p in u.pools), np.float64, P)

    src = np.empty(2 * P, np.int32); dst = np.empty(2 * P, np.int32)
    r_in = np.empty(2 * P); r_out = np.empty(2 * P)
    src[0::2], dst[0::2], r_in[0::2], r_out[0::2] = t0, t1, r0, r1
    src[1::2], dst[1::2], r_in[1::2], r_out[1::2] = t1, t0, r1, r0
    fee_ppm = np.repeat(np.round(fee * 100 * fee_multiplier).astype(np.int64), 2)
    gamma = 1.0 - fee_ppm / 1e6

    g = Graph(len(u.tokens), src, dst, r_in, r_out, gamma, fee_ppm, np.empty(2 * P),
              np.zeros(len(u.tokens) + 1, np.int64), np.argsort(src, kind="stable").astype(np.int32))
    recompute_weights(g)
    counts = np.bincount(src, minlength=g.n_tokens)
    g.indptr[1:] = np.cumsum(counts)
    return g


def recompute_weights(g: Graph, edges: np.ndarray | None = None) -> None:
    if edges is None:
        with np.errstate(divide="ignore"):
            g.logw[:] = -(np.log(g.gamma) + np.log(g.r_out) - np.log(g.r_in))
    else:
        g.logw[edges] = -(np.log(g.gamma[edges]) + np.log(g.r_out[edges]) - np.log(g.r_in[edges]))


def update_pool_reserves(g: Graph, u: Universe, pool_ids: list[int]) -> np.ndarray:
    """Push new reserves of changed pools into the edge arrays. Returns touched edge ids."""
    pids = np.asarray(pool_ids, np.int64)
    r0 = np.array([float(u.pools[i].reserve0) for i in pool_ids])
    r1 = np.array([float(u.pools[i].reserve1) for i in pool_ids])
    e0, e1 = 2 * pids, 2 * pids + 1
    g.r_in[e0], g.r_out[e0] = r0, r1
    g.r_in[e1], g.r_out[e1] = r1, r0
    edges = np.concatenate([e0, e1])
    recompute_weights(g, edges)
    return edges
