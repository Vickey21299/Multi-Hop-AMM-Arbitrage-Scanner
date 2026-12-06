# Multi-Hop AMM Arbitrage Scanner

**Name:** _Vickey kumar_  ·  **Email:** _Vkkumar1763@gmail.com_   ← fill in before submitting (CV goes in `CV.pdf`)

This bot scans a few hundred live Uniswap-V2-style pools on **Ethereum mainnet**: Uniswap V2, SushiSwap, PancakeSwap V2 and ShibaSwap. It also scans synthetic graphs with up to 10 000+ pools. It finds **profitable cyclic multi-hop trades** of 2 to K hops, sizes each trade **in closed form** with slippage included, and checks it with exact integer Uniswap math. The core solver gets faster in three steps:

- **≈100×** from exact branch-and-bound pruning.
- **A further ≈20×** on re-scans, from a vectorised cycle engine.
- **Sub-millisecond** updates per block, from an incremental pool→cycle index.

Stack: **Python 3.11 · FastAPI · numpy · httpx** for the backend, and **Vite + vanilla JS** for the dashboard. All settings come from **`.env`** files. The design plan is in [CLAUDE.md](CLAUDE.md), and the system design and flow diagrams (Mermaid) are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## 1. Quick start

```bash
# backend  (settings: backend/.env, template: backend/.env.example)
cd backend
python -m venv .venv && .venv/Scripts/activate        # Linux/mac: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000                      # API docs: http://127.0.0.1:8000/docs
pytest -q                                             # 23 tests
python scripts/run_benchmark.py                       # -> benchmarks/results.md

# frontend (settings: frontend/.env, template: frontend/.env.example)
cd frontend
npm install
npm run dev                                           # http://127.0.0.1:5173
```
## Screenshots

These come from the running app: cached on-chain snapshot of Ethereum (block 26 572 123, 198 pools), real backend, and the **local Qwen model** (`qwen3.5:2b` via Ollama) for the AI parts. Nothing is mocked.

**1 · Scanner overview.** Pool discovery and path-finding controls, scan statistics, and the **best route as a trade flow**: tokens → pool chips coloured by DEX (with pool address and price impact) → the outcome. The outcome shows what you put in, what you get back, gross profit, gas and net.
![Scanner overview with the best-route trade flow](docs/screenshots/01-overview.png)

**2 · Visual insights.** The token graph of the top 15 cycles (hovering a table row traces its cycle), a scan analysis computed from the engine's numbers, hops by DEX, cycles by hop count, and the gas price at which each top cycle would break even.
![Token graph, scan analysis and charts](docs/screenshots/02-insights.png)

**3 · AI analysis and opportunities.** Qwen's market read plus a priority and risk rating for the top 10. The table colours the route arrows and DEX chips by pool.
![AI market read and opportunities table](docs/screenshots/03-ai-analysis-and-table.png)

**4 · Route detail (slide-in panel).** The trade flow for one route, the exact numbers, the AI analysis, and the **Python validation** box. The validation re-runs the exact simulation, so the numbers never come from the model.
![Route detail panel with AI analysis and Python validation](docs/screenshots/04-route-detail.png)

**5 · Ask AI (tool-using chat).** The answer comes with the **tools it called** (`list_opportunities`, `get_opportunity`) and the **suggested route** with its pools. Clicking the route opens its details.
![AI chat with tool cards and suggested route](docs/screenshots/05-ai-chat.png)

**6 · Benchmarks.** Solve time vs pool count (log-log) for the naive, pruned DFS, vector re-scan and incremental solvers.
![Benchmark chart and table](docs/screenshots/06-benchmarks.png)

**7 · First-visit guide.** Coach marks walk a new user through fetching data, scanning, the AI analysis, opening a route and asking the AI. **? Guide** replays them.
![First-visit guide](docs/screenshots/07-first-visit-guide.png)

> The AI layer is optional and imperfect. A 2B local model can still slip on judgement. One example: asked a leading "why is #1 profitable?", it agreed even though net profit was negative. That is why Python re-validates every analysis and why `backend/evals/` scores models on 10 hard cases ([MATRIX.md](backend/evals/results/MATRIX.md)).

---


The repo ships a cached on-chain snapshot (`backend/data/pools_cache.json`), so the UI works without network access. To fetch a fresh one, choose **Source → On-chain → Discover pools**. It uses the free `publicnode` RPC, needs no API key, and takes about 5 s with 13 HTTP requests.

### Share it with ngrok (one public URL)
The Vite server proxies `/api` to the backend (`VITE_API_BASE_URL=/`, `VITE_PROXY_TARGET`), so a single tunnel serves both the page and the API, with no CORS setup:
```bash
# 1) backend:  cd backend && uvicorn app.main:app --port 8000
# 2) frontend: cd frontend && npm run dev
# 3) tunnel:   cd frontend && npm run tunnel        # = ngrok http 5173 -> https://<random>.ngrok-free.app
```
ngrok hostnames are allowed through `VITE_ALLOWED_HOSTS`. Anyone with the link can run scans, benchmarks and AI calls on your machine, so share it only with people you trust and stop ngrok when you're done.

### Configuration
Every tunable lives in env vars. Key ones:

| var | meaning |
|---|---|
| `RPC_URL`, `MULTICALL_ADDRESS`, `MULTICALL_CHUNK`, `RPC_BATCH_SIZE` | RPC endpoint and batching |
| `DATA_SOURCE` | `cache` · `onchain` · `synthetic` (loaded at start-up) |
| `MIN_TVL_ETH` | drop dust pools (stale dust pools only create fake arbitrage) |
| `MAX_HOPS`, `BASE_TOKENS` | cycle length, and the tokens a cycle may start and end in |
| `FEE_MULTIPLIER` | 1 = real fees, 0 = no fees (the brief allows reduced fees to prove the logic) |
| `GAS_PRICE_GWEI`, `GAS_PER_HOP` | gas model for net profit |
| `WATCHLIST_MAX`, `MAX_RESULTS`, `NAIVE_MAX_POOLS` | engine limits |
| `VITE_API_BASE_URL`, `VITE_REFRESH_MS`, `VITE_DEFAULT_*` | frontend |

---

## 2. How it works

```
RPC (Multicall3) -> discovery -> Universe(tokens, pools) -> Graph (struct-of-arrays, CSR)
   -> path finding (naive | pruned | vector) -> closed-form sizing -> exact int check -> API -> UI
                                      ^ incremental: pool -> cycles index on reserve updates
```

### 2.1 Pool discovery (`app/discovery.py`, `app/rpc.py`)
* **Choosing the "top" pools.** I don't page through `allPairs()`, which returns pools in creation order, mostly dead. Instead I take a curated list of about 90 liquid ERC-20s and call `factory.getPair(a, b)` for **every token pair on every DEX**: 16 020 lookups → **664 existing pools**. A wrong address in the token list does no harm, because a token without `decimals()` is skipped.
* **Batching.** The first version sent one JSON-RPC call per lookup, and the public node answered with HTTP 429. Now every view call is packed into **Multicall3 `tryAggregate`**, 300 sub-calls per `eth_call`, and several of those go into one JSON-RPC batch. Discovery takes **13 HTTP requests (≈4–8 s)**. The ABI encoding and decoding are written by hand (about 40 lines, no web3.py).
* **Consistent snapshot.** All reads are pinned to **one block number**.
* **Pricing in ETH.** A widest-path search from WETH prices each token through the deepest already-priced pool, so a dust pool can't set a price. TVL = 2 × value of the priced side. Pools under `MIN_TVL_ETH` are dropped. With 0.1 ETH that leaves **199 pools / 81 tokens**.

### 2.2 Graph (`app/graph.py`)
Struct-of-arrays in numpy. Pool `p` becomes edges `2p` (token0→token1) and `2p+1` (token1→token0), so `pool = e >> 1` with no lookup table. Out-adjacency is stored in **CSR** form (`indptr`, `adj`).
Edge weight: `w = −ln(γ · r_out / r_in)`. A cycle is profitable for an infinitesimal trade **iff Σw < 0**.

### 2.3 Path finding (`app/pathfinding.py`)
Cycles start and end at a **base token** (WETH, USDC, USDT, DAI, WBTC): profit is then in a liquid asset that can be flash-loaned. A cycle that contains several bases is reported only once, because the search from base *i* never enters bases *j < i*. Inside a cycle no token or pool is used twice.

* **Naive:** DFS lists every simple cycle of ≤ K hops, then sizes each one with golden-section search.
* **Pruned (branch-and-bound):** for each base `s`, a layered Bellman-Ford pass on the reversed graph computes
  `D_r[v]` = the minimum weight of any walk `v → s` with ≤ r edges, as K vectorised `np.minimum.reduceat` passes.
  During the DFS, a branch at node `v` with path weight `W` and `r` hops left is **cut when `W + D_r[v] ≥ 0`**.
  The bound is **admissible**: walks include every simple path the DFS could still take, so it never over-estimates and **no profitable cycle is lost**. The tests check this against the naive solver.
  I picked this over plain Bellman-Ford negative-cycle detection for three reasons. Bellman-Ford finds *one* negative cycle per run, cannot limit hop count, and its cycles may not pass through a base token.

### 2.4 Trade sizing & slippage (`app/optimizer.py`)
One V2 swap, `out = γ b x / (a + γ x)`, is a **Möbius map** `x ↦ p x / (q + s x)`, and composing two of them gives another one:
`(P,Q,S) ∘ (p,q,s) = (Pp, Qq, Qs + Sp)`. So a whole cycle collapses into one virtual pool. Maximising `F(x) − x` gives

```
x* = (√(p q) − q) / s        profitable iff p/q > 1
```

This is O(hops) with no iteration (q is kept normalised to 1 to avoid float overflow with reserves around 1e30). Each surviving cycle is then **re-simulated with exact integer `getAmountOut`** (Uniswap's floor rounding, fee in ppm). The report shows per-hop amounts, **price impact**, gross profit, gas (`hops × GAS_PER_HOP × gas price`) and **net profit**, plus a **profit vs input-size curve** (the slippage view in the UI).

### 2.5 Vector engine & incremental updates (`app/engine.py`)
Real bots precompute their arbitrage paths once and re-check them on every block. I do the same:
* The **watch-list** stores all cycles once in an `int64[n_cycles, K]` matrix (padded with −1).
* A **re-scan** applies K numpy Möbius compositions across *all rows at once*: 21 k cycles in 1.2 ms, 717 k cycles in 92 ms.
* A **pool → cycle-rows inverted index** (CSR, built by `argsort` + `bincount`) means only cycles that touch changed pools are re-evaluated when reserves change. The on-chain "Refresh" button re-reads reserves; the synthetic one simulates swaps. Typical: 3 pools change → 540 of 10 136 cycles re-evaluated in about 0.1 ms.
* Ranking uses the cheap float estimate. Only the best `MAX_RESULTS` cycles get the exact integer simulation and the full report: building reports in Python was the bottleneck once the search itself was fast.

---

## 3. Results

### 3.1 Real data (Ethereum, block 26 569 xxx, 199 pools ≥ 0.1 ETH TVL, 4 hops)

| solver | cycles examined | search | sizing | total |
|---|---:|---:|---:|---:|
| naive (enumerate + golden-section) | 10 136 | 8 ms | 1 009 ms | 1 054 ms |
| pruned DFS + closed form | 1 393 closed / 6 223 edges expanded | 1.7 ms | 1.4 ms | 41 ms* |
| vector re-scan | 10 136 | 0.6 ms | — | 31 ms* (15 ms one-off build) |

\* Most of the total is building the JSON report for the 200 best cycles.

**What the data shows.** With real fees, about 650–700 cycles have *positive gross profit*. Nearly all of them pass through small, stale pools on SushiSwap and ShibaSwap (for example `WETH → AMP → WETH` across Sushi/Shiba). The best gross profit is about **1.6e-5 ETH, while gas for a 2-hop trade is about 0.002 ETH at 10 gwei**. So **nothing is profitable after gas**, which matches the market: the price gaps that remain are the ones that don't cover gas. With `FEE_MULTIPLIER=0` the largest opportunities are the classic `WETH → USDC → DAI → WETH` triangles on Uniswap V2 (about 1.4e-4 ETH). This shows the solver finds the triangles you'd expect once fees no longer hide them.

### 3.2 Scaling (synthetic, full table in [benchmarks/results.md](benchmarks/results.md))

4 hops, real fees, one core of a 12th-gen Intel laptop:

| pools | all cycles | naive | pruned | vector re-scan | incremental (1 % pools) |
|---:|---:|---:|---:|---:|---:|
| 100 | 1 434 | 177 ms | 6.7 ms | 0.15 ms | 0.09 ms |
| 1 000 | 21 180 | 2.33 s | 24.5 ms | 1.2 ms | 0.24 ms |
| 2 000 | 45 352 | 4.88 s | 49 ms | 3.3 ms | 0.43 ms |
| 5 000 | 218 902 | — | 174 ms | 30 ms | 1.9 ms |
| 10 000 | 717 394 | — | 536 ms | 92 ms | 5.5 ms |

**What each optimisation bought**
1. **Closed-form sizing instead of golden-section:** about 700× faster per cycle (1 009 ms → 1.4 ms for 10 k cycles). It also gives the true optimum: golden-section stops a few raw units short.
2. **Admissible pruning:** about 100× faster than naive at 1–2 k pools, and the gap widens with K. Most branches die at depth 1–2 because the bound sees that no way back to the base can recover the fees.
3. **Vector engine:** re-scanning *every* cycle takes 1–90 ms. That is 15–20× faster than the pruned DFS, which has to redo its bounds and DFS on every scan.
4. **Incremental index:** per-block work grows with the *number of changed pools*, not the graph size. At 10 k pools a block update costs about 5 ms.

**Where it degrades.** At K=4 the number of cycles explodes (717 k at 10 k pools). The watch-list build takes 3.6 s and grows super-linearly, so that cost is paid once at start-up. The pruned DFS stays under 0.6 s. Past about 20 k pools at K=4, or at K ≥ 5, I would switch to the pruned search only, port the DFS to Rust or numba, or restrict the watch-list to the top-N pools by TVL.

---

## 4. Assumptions & limitations
* Only **constant-product** pools (V2 and forks). Uniswap V3 concentrated liquidity is not modelled; it would need tick-crossing simulation. Fees per DEX come from `data/dexes_ethereum.json`.
* One block snapshot. No competition, mempool, MEV ordering or failed-transaction risk.
* Gas is a flat per-hop estimate and is not simulated.
* Fee-on-transfer and rebasing tokens (for example stETH, AMPL) break the x·y=k model, and some apparent arbitrage involves them.
* Synthetic graphs (hub-and-spoke, lognormal TVL, 0.3 % price noise) stand in for "thousands of pools". They have *more* mispricing than mainnet, which makes them a stress test for the pruning.
* Exact integer profit is a staircase: every hop rounds down, so with 6-decimal tokens the integer optimum can sit one rounding step away from the float optimum. The tests allow 1e-8 ETH for this.

## 4b. LLM intelligence layer (optional)

An optional analyst sits on top of the engine (`backend/app/ai.py`, providers in `backend/app/llm/`). **Python computes every number**; the LLM only adds qualitative judgement, and the scanner works unchanged when it's off.

* **Providers** (`LLM_PROVIDER`): `ollama` (default: local **Qwen `qwen3.5:2b`**, free, through Ollama's native `/api/chat`), `anthropic` (Claude `claude-opus-5-5` via the official SDK, with server-side refusal fallbacks), `gemini` (stub for later). They share one small interface: `structured()` for schema-validated JSON, and `chat_step()` for one tool-calling turn.
* **`POST /api/ai/analyze`** sends a compact shortlist (top `AI_MAX_CANDIDATES` opportunities plus scan stats, never raw pools) and gets back priority, risk, reasoning and concerns per opportunity. A **Python validation layer** then drops any analysis whose id is not in the shortlist, and re-runs the exact integer simulation at current reserves to fill `validation` (`still_profitable`, exact and net profit, block).
* **`POST /api/ai/chat`** is a manual tool loop with six tools that wrap existing Python functions: `list_opportunities`, `get_opportunity`, `what_if_gas`, `get_pool`, `scan_stats`, `explain_pruning`. Tool errors and unknown tool names go back to the model as error results. The loop stops after `AI_MAX_TOOL_TURNS` turns. It runs in-process, not as a hosted agent, because the tools read live engine state.
* **`GET /api/ai/status`** reports the provider, the model, whether it is reachable (for Ollama: `/api/tags` lists the model) and why it is disabled.
* **Measured with local Qwen 2B** (CPU laptop): chat takes 3–5 s and picks the right tools. Analyze takes about 120 s for 5 candidates and returns valid structured output. The small model's *wording* is not reliable, though. It once rated net-negative trades "high" priority and quoted a wrong gas figure. That's exactly why the displayed numbers come only from the validation layer.

## 5. Repository map
```
CLAUDE.md                 plan + system design
backend/app/
  config.py               env-driven settings (pydantic-settings)
  rpc.py                  JSON-RPC batching, Multicall3 + ABI encode/decode
  discovery.py            getPair scan, reserves, ETH pricing, TVL filter, cache
  synthetic.py            reproducible scale-test universes + swap perturbation
  graph.py                struct-of-arrays graph, CSR, log weights
  pathfinding.py          naive enumeration, walk bounds, pruned DFS
  optimizer.py            Möbius composition, closed-form x*, exact int simulation
  engine.py               solvers, vector watch-list, incremental updates, reports
  benchmark.py / main.py  benchmark harness / FastAPI endpoints
backend/tests/            closed form vs brute force, solver agreement, incremental == full
backend/scripts/run_benchmark.py
frontend/                 Vite dashboard (scanner, pools, benchmarks, slippage curve)
benchmarks/results.md     generated scaling tables
```

## 6. References
* flashbots/simple-arbitrage: cross-DEX V2 arbitrage and batched reserve reads (2-hop; I generalise to K hops).
* BowTiedDevil/degenbot: V2/V3 pool helpers and arbitrage-path abstractions.
* hummingbot (AMM arbitrage strategy), flashbots/mev-inspect-py (what real arbitrages look like).
* Uniswap v2-periphery `UniswapV2Library.getAmountOut` (exact swap formula); mds1/multicall (Multicall3).
* Wang et al., *Cyclic Arbitrage in Decentralized Exchanges* (WWW '22); Angeris et al., *An analysis of Uniswap markets* (2019).

All core logic (graph, bounds, sizing, engine, ABI codec) is written in this repo. Libraries handle only HTTP, arrays and serving. See [AI_USAGE.md](AI_USAGE.md).
