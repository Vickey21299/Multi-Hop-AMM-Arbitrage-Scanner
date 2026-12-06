"""Trade sizing for a cycle of constant-product pools.

One V2 swap:   out(x) = g*b*x / (a + g*x)          (a = reserve in, b = reserve out, g = 1 - fee)
This is a Moebius map  x -> p*x / (q + s*x)  with (p, q, s) = (g*b, a, g).

Composing two such maps keeps the form:
    outer(P,Q,S) o inner(p,q,s) = (P*p,  Q*q,  Q*s + S*p)
so a whole cycle collapses into ONE virtual pool F(x) = p*x / (q + s*x).

Profit(x) = F(x) - x.   F'(x) = p*q / (q + s*x)^2 = 1   =>   x* = (sqrt(p*q) - q) / s
Profitable iff F'(0) = p/q > 1.  O(hops), no iteration.
We keep q normalised to 1 to avoid float overflow with 1e30-sized reserves.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .graph import Graph


def compose(edges: list[int], g: Graph) -> tuple[float, float]:
    """Return (p, s) of the cycle's virtual pool with q = 1."""
    p, s = 1.0, 0.0
    for e in edges:
        a, b, gm = g.r_in[e], g.r_out[e], g.gamma[e]
        # (P,Q,S) = (gm*b, a, gm);  new p = P*p/Q ; new s = (Q*s + S*p)/Q
        s = s + gm * p / a
        p = gm * b * p / a
    return p, s


def optimal_input(p: float, s: float) -> tuple[float, float]:
    """Closed-form optimal input and gross profit (in start-token raw units)."""
    if p <= 1.0 or s <= 0:
        return 0.0, 0.0
    x = (math.sqrt(p) - 1.0) / s
    return x, p * x / (1.0 + s * x) - x


def amount_out_exact(x: int, r_in: int, r_out: int, fee_ppm: int) -> int:
    """UniswapV2Library.getAmountOut with integer floor division (fee in ppm)."""
    if x <= 0:
        return 0
    xf = x * (1_000_000 - fee_ppm)
    return xf * r_out // (r_in * 1_000_000 + xf)


def simulate_float(x: float, edges: list[int], g: Graph) -> float:
    for e in edges:
        gx = g.gamma[e] * x
        x = gx * g.r_out[e] / (g.r_in[e] + gx)
    return x


def golden_section(edges: list[int], g: Graph, iters: int = 80) -> tuple[float, float]:
    """Baseline numerical optimiser (what the naive solver uses): maximise F(x)-x on [0, r_in(first)]."""
    lo, hi = 0.0, float(g.r_in[edges[0]])
    phi = (math.sqrt(5) - 1) / 2
    c, d = hi - phi * (hi - lo), lo + phi * (hi - lo)
    fc, fd = simulate_float(c, edges, g) - c, simulate_float(d, edges, g) - d
    for _ in range(iters):
        if fc > fd:
            hi, d, fd = d, c, fc
            c = hi - phi * (hi - lo); fc = simulate_float(c, edges, g) - c
        else:
            lo, c, fc = c, d, fd
            d = lo + phi * (hi - lo); fd = simulate_float(d, edges, g) - d
    x = (lo + hi) / 2
    prof = simulate_float(x, edges, g) - x
    return (x, prof) if prof > 0 else (0.0, 0.0)


@dataclass
class HopDetail:
    edge: int
    pool: int
    token_in: int
    token_out: int
    amount_in: int
    amount_out: int
    spot_rate: float      # marginal rate incl. fee (out per in, raw units)
    exec_rate: float
    price_impact: float   # 1 - exec/spot


def simulate_exact(x: int, edges: list[int], g: Graph, reserves: list[tuple[int, int]]) -> tuple[int, list[HopDetail]]:
    """Exact integer simulation through the cycle. `reserves[i]` = (r_in, r_out) ints for edges[i]."""
    hops, amt = [], x
    for e, (ri, ro) in zip(edges, reserves):
        out = amount_out_exact(amt, ri, ro, int(g.fee_ppm[e]))
        spot = (1 - g.fee_ppm[e] / 1e6) * ro / ri
        ex = out / amt if amt else 0.0
        hops.append(HopDetail(int(e), int(e) >> 1, int(g.src[e]), int(g.dst[e]), amt, out, spot, ex,
                              1 - ex / spot if spot else 0.0))
        amt = out
    return amt, hops
