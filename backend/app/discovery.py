"""Pool discovery: on-chain (Uniswap-V2-style factories), cache file, pricing and TVL filter."""
from __future__ import annotations

import heapq
import itertools
import json
import logging
import time
from pathlib import Path

from .config import Settings
from .models import Pool, Token, Universe
from .rpc import (SEL_DECIMALS, SEL_GET_PAIR, SEL_GET_RESERVES, SEL_SYMBOL, SEL_TOKEN0, ZERO_ADDR, RpcClient,
                  dec_address, dec_string, dec_uint, enc_address, words)

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- pricing
def compute_prices_and_tvl(u: Universe, anchor_symbol: str = "WETH") -> None:
    """Price every token in ETH by a widest-path search from WETH.

    Each token takes its price from the pool with the deepest *already priced* side,
    which avoids pricing a token through a dust pool. TVL(pool) = 2 * value of priced side.
    """
    anchor = u.token_id(anchor_symbol)
    for t in u.tokens:
        t.price_eth = 0.0
    if anchor is None:
        return
    adj: dict[int, list[Pool]] = {}
    for p in u.pools:
        adj.setdefault(p.token0, []).append(p)
        adj.setdefault(p.token1, []).append(p)

    def human(tid: int, raw: int) -> float:
        return raw / 10 ** u.tokens[tid].decimals

    priced = {anchor}
    u.tokens[anchor].price_eth = 1.0
    heap: list[tuple[float, int, int]] = []  # (-value_eth_of_known_side, pool_id, known_token)

    def push_from(tid: int) -> None:
        for p in adj.get(tid, []):
            other = p.token1 if p.token0 == tid else p.token0
            if other in priced:
                continue
            raw = p.reserve0 if p.token0 == tid else p.reserve1
            heapq.heappush(heap, (-human(tid, raw) * u.tokens[tid].price_eth, p.id, tid))

    push_from(anchor)
    while heap:
        _, pid, known = heapq.heappop(heap)
        p = u.pools[pid]
        other = p.token1 if p.token0 == known else p.token0
        if other in priced:
            continue
        rk, ro = (p.reserve0, p.reserve1) if p.token0 == known else (p.reserve1, p.reserve0)
        if ro == 0:
            continue
        u.tokens[other].price_eth = u.tokens[known].price_eth * human(known, rk) / human(other, ro)
        priced.add(other)
        push_from(other)

    for p in u.pools:
        v0 = human(p.token0, p.reserve0) * u.tokens[p.token0].price_eth
        v1 = human(p.token1, p.reserve1) * u.tokens[p.token1].price_eth
        known = [v for v in (v0, v1) if v > 0]
        p.tvl_eth = 2 * min(known) if known else 0.0


def filter_universe(u: Universe, min_tvl_eth: float) -> Universe:
    """Drop illiquid pools and re-index pools/tokens densely."""
    keep = [p for p in u.pools if p.tvl_eth >= min_tvl_eth and p.reserve0 > 0 and p.reserve1 > 0]
    used = sorted({p.token0 for p in keep} | {p.token1 for p in keep})
    remap = {old: new for new, old in enumerate(used)}
    tokens = [Token(remap[t.id], t.symbol, t.address, t.decimals, t.price_eth) for t in u.tokens if t.id in remap]
    pools = [Pool(i, p.address, p.dex, remap[p.token0], remap[p.token1], p.reserve0, p.reserve1, p.fee_bps, p.tvl_eth)
             for i, p in enumerate(keep)]
    return Universe(tokens, pools, u.source, u.block, dict(u.meta))


# --------------------------------------------------------------------------- on-chain
def make_rpc(s: Settings) -> RpcClient:
    return RpcClient(s.rpc_url, s.rpc_batch_size, s.rpc_timeout_s, s.rpc_max_concurrency,
                     s.multicall_address or None, s.multicall_chunk)


async def discover_onchain(s: Settings) -> Universe:
    t0 = time.perf_counter()
    rpc = make_rpc(s)
    token_map: dict[str, str] = json.loads(s.path(s.tokens_file).read_text())
    dexes: list[dict] = json.loads(s.path(s.dexes_file).read_text())
    block = await rpc.block_number()
    block_tag = hex(block)  # read everything at ONE block for a consistent snapshot

    addrs = [a.lower() for a in token_map.values()]
    # 1) token metadata
    meta = await rpc.call_many([(a, SEL_SYMBOL) for a in addrs] + [(a, SEL_DECIMALS) for a in addrs], block_tag)
    tokens: list[Token] = []
    addr_to_id: dict[str, int] = {}
    for i, a in enumerate(addrs):
        sym_hex, dec_hex = meta[i], meta[len(addrs) + i]
        if not dec_hex or dec_hex == "0x":
            log.warning("token %s has no decimals(), skipped", a)
            continue
        sym = dec_string(sym_hex) if sym_hex else list(token_map.keys())[i]
        addr_to_id[a] = len(tokens)
        tokens.append(Token(len(tokens), sym, a, dec_uint(words(dec_hex)[0])))

    # 2) getPair for every unordered pair x factory
    good = list(addr_to_id)
    combos = [(d, a, b) for d in dexes for a, b in itertools.combinations(good, 2)]
    pair_res = await rpc.call_many(
        [(d["factory"], SEL_GET_PAIR + enc_address(a) + enc_address(b)) for d, a, b in combos], block_tag)
    found = []  # (dex, pair_address, tokenA, tokenB)
    for (d, a, b), res in zip(combos, pair_res):
        if res and len(res) >= 66:
            pa = dec_address(words(res)[0])
            if pa != ZERO_ADDR:
                found.append((d, pa, a, b))

    # 3) reserves + token0 (reserves are ordered by token0 < token1)
    calls = [(pa, SEL_GET_RESERVES) for _, pa, _, _ in found] + [(pa, SEL_TOKEN0) for _, pa, _, _ in found]
    res = await rpc.call_many(calls, block_tag)
    pools: list[Pool] = []
    for i, (d, pa, a, b) in enumerate(found):
        r, t0hex = res[i], res[len(found) + i]
        if not r or not t0hex:
            continue
        w = words(r)
        t0a = dec_address(words(t0hex)[0])
        t1a = b if t0a == a else a
        pools.append(Pool(len(pools), pa, d["name"], addr_to_id[t0a], addr_to_id[t1a],
                          dec_uint(w[0]), dec_uint(w[1]), int(d["fee_bps"])))

    u = Universe(tokens, pools, "onchain", block,
                 {"rpc_requests": rpc.requests_sent, "pairs_checked": len(combos),
                  "discovery_s": round(time.perf_counter() - t0, 3)})
    compute_prices_and_tvl(u)
    log.info("discovered %d pools / %d tokens at block %d in %.2fs", len(pools), len(tokens), block,
             time.perf_counter() - t0)
    return u


async def refresh_reserves_onchain(s: Settings, u: Universe) -> list[int]:
    """Re-read reserves for known pools; returns ids of pools whose reserves changed."""
    rpc = make_rpc(s)
    block = await rpc.block_number()
    res = await rpc.call_many([(p.address, SEL_GET_RESERVES) for p in u.pools], hex(block))
    changed = []
    for p, r in zip(u.pools, res):
        if not r:
            continue
        w = words(r)
        r0, r1 = dec_uint(w[0]), dec_uint(w[1])
        if (r0, r1) != (p.reserve0, p.reserve1):
            p.reserve0, p.reserve1 = r0, r1
            changed.append(p.id)
    u.block = block
    return changed


# --------------------------------------------------------------------------- cache
def save_cache(u: Universe, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "source": u.source, "block": u.block, "meta": u.meta,
        "tokens": [t.__dict__ for t in u.tokens],
        "pools": [p.to_dict() for p in u.pools],
    }, indent=1))


def load_cache(path: Path) -> Universe:
    d = json.loads(path.read_text())
    tokens = [Token(**t) for t in d["tokens"]]
    pools = [Pool(**{**p, "reserve0": int(p["reserve0"]), "reserve1": int(p["reserve1"])}) for p in d["pools"]]
    return Universe(tokens, pools, "cache:" + d.get("source", "?"), d.get("block"), d.get("meta", {}))
