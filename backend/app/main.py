"""FastAPI backend. Run:  uvicorn app.main:app --reload   (settings from backend/.env)"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
import threading
import time
from typing import Literal

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import ai
from . import benchmark as bench
from .config import get_settings
from .discovery import discover_onchain, filter_universe, load_cache, refresh_reserves_onchain, save_cache
from .engine import Engine
from .models import Universe
from .synthetic import generate, perturb

settings = get_settings()
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("arb")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    _load_default()
    log.info("startup: %s", "loaded " + S.universe.source if S.universe else "no pools yet")
    yield


app = FastAPI(title="Multi-hop AMM Arbitrage Scanner", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list,
                   allow_origin_regex=settings.cors_origin_regex or None, allow_methods=["*"], allow_headers=["*"])


class State:
    def __init__(self) -> None:
        self.universe: Universe | None = None
        self.engine: Engine | None = None
        self.last_scan: dict | None = None
        self.last_benchmark: list[dict] | None = None
        self.rng = np.random.default_rng(settings.synthetic_seed)
        self.lock = threading.Lock()


S = State()


# ------------------------------------------------------------------ request models
class DiscoverReq(BaseModel):
    source: Literal["onchain", "synthetic", "cache"] | None = None
    n_pools: int | None = Field(None, ge=10, le=50_000, description="synthetic only")
    min_tvl_eth: float | None = None
    noise: float | None = None
    seed: int | None = None


class ScanReq(BaseModel):
    solver: Literal["naive", "pruned", "vector"] = "pruned"
    max_hops: int | None = Field(None, ge=2, le=6)
    fee_multiplier: float | None = Field(None, ge=0, le=2)
    min_profit_eth: float | None = None
    gas_price_gwei: float | None = None
    base_tokens: list[str] | None = None


class RefreshReq(BaseModel):
    synthetic_updates: int = Field(20, ge=1, description="pools to perturb when the source is synthetic")


class BenchReq(BaseModel):
    sizes: list[int] = [100, 250, 500, 1000, 2000, 5000]
    max_hops: int = Field(4, ge=2, le=5)
    noise: float = settings.synthetic_noise
    seed: int = settings.synthetic_seed


# ------------------------------------------------------------------ helpers
def _ensure_universe() -> Universe:
    if S.universe is None:
        _load_default()
    if S.universe is None:
        raise HTTPException(400, "No pools loaded: call POST /api/discover first")
    return S.universe


def _load_default() -> None:
    src = settings.data_source
    try:
        if src == "cache" and settings.path(settings.pool_cache_path).exists():
            S.universe = load_cache(settings.path(settings.pool_cache_path))
        elif src == "synthetic":
            S.universe = generate(settings.synthetic_pools, settings.synthetic_seed, settings.synthetic_noise)
    except Exception as e:  # noqa: BLE001
        log.warning("default load failed: %s", e)


def _make_engine(req: ScanReq) -> Engine:
    u = _ensure_universe()
    return Engine(u,
                  req.max_hops or settings.max_hops,
                  req.base_tokens or settings.base_token_list,
                  settings.fee_multiplier if req.fee_multiplier is None else req.fee_multiplier,
                  settings.gas_price_gwei if req.gas_price_gwei is None else req.gas_price_gwei,
                  settings.gas_per_hop, settings.watchlist_max, settings.max_results)


# ------------------------------------------------------------------ endpoints
@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "pools_loaded": 0 if S.universe is None else len(S.universe.pools)}


@app.get("/api/config")
def config() -> dict:
    return settings.public_dict()


@app.post("/api/discover")
async def discover(req: DiscoverReq) -> dict:
    src = req.source or settings.data_source
    min_tvl = settings.min_tvl_eth if req.min_tvl_eth is None else req.min_tvl_eth
    t0 = time.perf_counter()
    if src == "onchain":
        try:
            raw = await discover_onchain(settings)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"on-chain discovery failed: {e}") from e
        u = filter_universe(raw, min_tvl)
        u.meta["raw_pools"] = len(raw.pools)
        save_cache(u, settings.path(settings.pool_cache_path))
    elif src == "cache":
        path = settings.path(settings.pool_cache_path)
        if not path.exists():
            raise HTTPException(404, "no cache yet: discover with source=onchain first")
        u = load_cache(path)
    else:
        u = await run_in_threadpool(generate, req.n_pools or settings.synthetic_pools,
                                    settings.synthetic_seed if req.seed is None else req.seed,
                                    settings.synthetic_noise if req.noise is None else req.noise)
    with S.lock:
        S.universe, S.engine, S.last_scan = u, None, None
    return {"source": u.source, "block": u.block, "pools": len(u.pools), "tokens": len(u.tokens),
            "meta": u.meta, "elapsed_ms": (time.perf_counter() - t0) * 1e3}


@app.get("/api/tokens")
def tokens() -> list[dict]:
    u = _ensure_universe()
    deg = np.bincount([t for p in u.pools for t in (p.token0, p.token1)], minlength=len(u.tokens))
    return [{**t.__dict__, "pools": int(deg[t.id])} for t in u.tokens]


@app.get("/api/pools")
def pools(limit: int = 500, offset: int = 0) -> dict:
    u = _ensure_universe()
    ordered = sorted(u.pools, key=lambda p: -p.tvl_eth)
    rows = [{**p.to_dict(), "symbol0": u.symbol(p.token0), "symbol1": u.symbol(p.token1),
             "fee_pct": p.fee_bps / 100} for p in ordered[offset:offset + limit]]
    return {"total": len(u.pools), "rows": rows}


@app.post("/api/scan")
async def scan(req: ScanReq) -> dict:
    u = _ensure_universe()
    if req.solver == "naive" and len(u.pools) > settings.naive_max_pools:
        raise HTTPException(400, f"naive solver capped at NAIVE_MAX_POOLS={settings.naive_max_pools}")

    def work() -> dict:
        with S.lock:
            eng = _make_engine(req)
            opps, stats = eng.solve(req.solver, settings.min_profit_eth if req.min_profit_eth is None else req.min_profit_eth)
            S.engine = eng
            S.last_scan = {"summary": eng.summary(), "stats": stats, "opportunities": opps}
            return S.last_scan

    return await run_in_threadpool(work)


@app.post("/api/refresh")
async def refresh(req: RefreshReq) -> dict:
    if S.engine is None:
        raise HTTPException(400, "run /api/scan first")
    eng = S.engine
    t0 = time.perf_counter()
    if eng.u.source.endswith("onchain"):
        try:
            changed = await refresh_reserves_onchain(settings, eng.u)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"reserve refresh failed: {e}") from e
    else:
        changed = perturb(eng.u, req.synthetic_updates, S.rng)
    fetch_ms = (time.perf_counter() - t0) * 1e3

    def work() -> dict:
        with S.lock:
            opps, stats = eng.apply_updates(changed, settings.min_profit_eth)
            stats["fetch_ms"] = fetch_ms
            S.last_scan = {"summary": eng.summary(), "stats": stats, "opportunities": opps}
            return S.last_scan

    return await run_in_threadpool(work)


@app.get("/api/scan/latest")
def latest() -> dict:
    if S.last_scan is None:
        raise HTTPException(404, "no scan yet")
    return S.last_scan


@app.get("/api/opportunities/{oid}")
def opportunity(oid: str) -> dict:
    if S.engine is None or oid not in S.engine.opportunities:
        raise HTTPException(404, "unknown opportunity (scan again?)")
    o = S.engine.opportunities[oid]
    return {**o, "curve": S.engine.profit_curve(tuple(o["edges"]))}


@app.post("/api/benchmark")
async def run_benchmark(req: BenchReq) -> dict:
    sizes = [n for n in req.sizes if 10 <= n <= 20_000][:10]
    rows = await run_in_threadpool(bench.run, sizes, req.max_hops, req.seed, req.noise,
                                   settings.naive_max_pools, settings.fee_multiplier, settings.watchlist_max)
    S.last_benchmark = rows
    return {"rows": rows}


@app.get("/api/benchmark/latest")
def benchmark_latest() -> dict:
    return {"rows": S.last_benchmark or []}


# ------------------------------------------------------------------ optional LLM intelligence layer
class AnalyzeReq(BaseModel):
    top_n: int | None = Field(None, ge=1, le=50)


class ChatMsg(BaseModel):
    role: Literal["user", "assistant"]
    content: str = ""  # empty assistant turns are tolerated and dropped


class ChatReq(BaseModel):
    messages: list[ChatMsg] = Field(..., min_length=1)


def _provider():
    st = ai.status(settings)
    if not st["enabled"]:
        raise HTTPException(503, f"AI layer disabled: {st['reason']}")
    return ai.provider_for(settings)


@app.get("/api/ai/status")
def ai_status() -> dict:
    return ai.status(settings)


@app.post("/api/ai/analyze")
async def ai_analyze(req: AnalyzeReq) -> dict:
    provider = _provider()
    if S.engine is None:
        raise HTTPException(400, "run /api/scan first")

    def work() -> dict:
        with S.lock:  # validation re-simulates against the engine's current reserves
            return ai.analyze_opportunities(S.engine, provider, req.top_n, settings.ai_max_candidates)

    try:
        return await run_in_threadpool(work)
    except ai.LLMError as e:
        raise HTTPException(e.status, e.detail) from e


@app.post("/api/ai/chat")
async def ai_chat(req: ChatReq) -> dict:
    provider = _provider()
    if S.engine is None:
        raise HTTPException(400, "run /api/scan first")
    if req.messages[-1].role != "user" or not req.messages[-1].content.strip():
        raise HTTPException(400, "the last message must be a non-empty user message")
    try:
        return await run_in_threadpool(ai.run_chat, S.engine, provider, [m.model_dump() for m in req.messages],
                                       settings.ai_max_tool_turns)
    except ai.LLMError as e:
        raise HTTPException(e.status, e.detail) from e
