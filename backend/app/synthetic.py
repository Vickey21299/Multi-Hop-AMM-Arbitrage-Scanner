"""Reproducible synthetic AMM universes for scaling benchmarks (100 -> 10 000+ pools).

Shape mimics a real V2 chain: a few hub tokens (WETH, stables, WBTC) that most pools touch
(preferential attachment), several DEXes listing the same pairs, lognormal liquidity, and
independent per-pool price noise (`noise`) that creates occasional mispricings.
"""
from __future__ import annotations

import numpy as np

from .discovery import compute_prices_and_tvl
from .models import Pool, Token, Universe

HUBS = [("WETH", 1.0, 18), ("USDC", 1 / 3000, 6), ("USDT", 1 / 3000, 6), ("DAI", 1 / 3000, 18), ("WBTC", 30.0, 8)]
DEXES = [("UniswapV2", 30), ("SushiSwap", 30), ("PancakeV2", 25), ("ShibaSwap", 30)]


def generate(n_pools: int, seed: int = 42, noise: float = 0.01, tokens_per_pool: float = 0.25) -> Universe:
    rng = np.random.default_rng(seed)
    n_tok = max(len(HUBS) + 5, int(n_pools * tokens_per_pool))
    tokens = [Token(i, s, f"0xhub{i}", d, p) for i, (s, p, d) in enumerate(HUBS)]
    prices = rng.lognormal(mean=-6, sigma=3, size=n_tok - len(HUBS))  # ETH per token, wide range
    for j, pr in enumerate(prices):
        i = len(HUBS) + j
        tokens.append(Token(i, f"TK{i}", f"0xtok{i}", 18, float(pr)))

    # preferential attachment weights: hubs dominate, long tail of small tokens
    w = np.ones(n_tok)
    w[:len(HUBS)] = [n_tok * 0.3, n_tok * 0.15, n_tok * 0.1, n_tok * 0.05, n_tok * 0.05]
    w /= w.sum()
    pools, seen = [], set()
    attempts = 0
    while len(pools) < n_pools and attempts < n_pools * 20:
        attempts += 1
        a = int(rng.choice(n_tok, p=w))
        b = int(rng.integers(n_tok))
        if a == b:
            continue
        dex, fee = DEXES[int(rng.integers(len(DEXES)))]
        key = (min(a, b), max(a, b), dex)
        if key in seen:
            continue
        seen.add(key)
        t0, t1 = key[0], key[1]
        tvl_eth = float(rng.lognormal(mean=3.0, sigma=1.5))  # median ~20 ETH
        r = []
        for t in (t0, t1):
            human = tvl_eth / 2 / tokens[t].price_eth * (1 + noise * rng.standard_normal())
            r.append(max(1, int(human * 10 ** tokens[t].decimals)))
        pools.append(Pool(len(pools), f"0xpool{len(pools)}", dex, t0, t1, r[0], r[1], fee))
    u = Universe(tokens, pools, "synthetic", None, {"seed": seed, "noise": noise})
    compute_prices_and_tvl(u)  # re-derive prices exactly like on-chain data
    return u


def perturb(u: Universe, k: int, rng: np.random.Generator, size: float = 0.02) -> list[int]:
    """Simulate k swaps: move pool prices by up to +-size while keeping x*y roughly constant."""
    ids = rng.choice(len(u.pools), size=min(k, len(u.pools)), replace=False).tolist()
    for i in ids:
        p = u.pools[i]
        f = 1 + size * (2 * rng.random() - 1)
        p.reserve0 = max(1, int(p.reserve0 * f))
        p.reserve1 = max(1, int(p.reserve1 / f))
    return ids
