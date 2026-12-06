"""Plain data structures shared by discovery, solver and API."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict


@dataclass
class Token:
    id: int
    symbol: str
    address: str
    decimals: int
    price_eth: float = 0.0  # value of 1 whole token in ETH (0 = unknown)


@dataclass
class Pool:
    id: int
    address: str
    dex: str
    token0: int  # token id
    token1: int
    reserve0: int  # raw integer units (as on-chain)
    reserve1: int
    fee_bps: int  # 30 = 0.30 %
    tvl_eth: float = 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        # big ints -> strings for JSON safety in JS
        d["reserve0"] = str(self.reserve0)
        d["reserve1"] = str(self.reserve1)
        return d


@dataclass
class Universe:
    """A set of tokens + pools (one chain, one block)."""
    tokens: list[Token]
    pools: list[Pool]
    source: str = "unknown"
    block: int | None = None
    meta: dict = field(default_factory=dict)

    def symbol(self, tid: int) -> str:
        return self.tokens[tid].symbol

    def token_id(self, symbol: str) -> int | None:
        for t in self.tokens:
            if t.symbol.upper() == symbol.upper():
                return t.id
        return None
