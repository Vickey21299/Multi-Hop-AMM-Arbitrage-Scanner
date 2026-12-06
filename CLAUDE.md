# CLAUDE.md — Plan & System Design: Multi-Hop DeFi Arbitrage Scanner

> Working notes for this repo (read by Claude Code and by humans).
> Challenge: Raven "Multi-Hop DeFi Arbitrage Bot" (see `RAVEN_ARBITRAGE_CHALLENGE_2026-11-30-.pdf`).
> Goal: scan hundreds to thousands of AMM pools on **one chain**, find **profitable multi-hop cycles**,
> size the trade optimally (slippage aware), and make the solver **fast**.

---

## 1. Requirements (from the brief)

| # | Requirement | How we meet it |
|---|-------------|----------------|
| R1 | **Pool discovery** – on-chain reserves for a few hundred top pools across several DEXes | Ethereum mainnet, Uniswap-V2-style factories (Uniswap V2, SushiSwap, PancakeSwap V2, ShibaSwap). `getPair()` over all pairs of a curated list of liquid tokens → only "top" pools are found. Reserves via batched JSON-RPC `eth_call`. |
| R2 | **Path finding** – sequence of swaps that ends with more of the start token after fees | Directed token graph, edge weight `-ln(rate·(1-fee))`. Enumerate simple cycles (2..K hops) rooted at base tokens (WETH/USDC/USDT/DAI/WBTC). |
| R3 | **Optimisation** – handle larger graphs, find paths fast | Exact lower-bound pruning (layered reverse Bellman-Ford), closed-form trade sizing, numpy-vectorised cycle re-evaluation, incremental update on reserve changes. Benchmarked against a naive baseline. |
| + | Slippage & trade-size estimation | Closed-form optimal input for a cycle of constant-product pools; exact integer `getAmountOut` simulation; per-hop price impact; profit-vs-size curve. |
| + | Benchmarks | `backend/scripts/run_benchmark.py` → `benchmarks/results.md` (100 → 10 000 pools). |
| + | Write-up | `README.md` (how it works, optimisations, data structures, assumptions). |
| + | AI_USAGE.md | Template in repo — **must be completed honestly by the author**. |

Non-goals (time budget 15–20h): sending transactions, flash-loan contracts, mempool/MEV bundles,
Uniswap V3 tick math (documented as future work).

---

## 2. Tech stack / frameworks

| Layer | Choice | Why |
|-------|--------|-----|
| Backend API | **Python 3.11 + FastAPI + Uvicorn** | Required by the brief owner; async, auto OpenAPI docs at `/docs`. |
| Config | **pydantic-settings** reading `backend/.env` | Every tunable lives in env vars → full control without code changes. |
| RPC | **httpx** + hand-written JSON-RPC batching and ABI encoding | No heavy web3 dependency; batching 100 calls/request keeps discovery to a few seconds. |
| Numerics | **numpy** | Vectorised Bellman-Ford layers and batch cycle evaluation. |
| Exactness | Python big ints | Exact Uniswap V2 integer math for final profit verification. |
| Frontend | **Vite + vanilla JS** reading `frontend/.env` (`VITE_*`) | Tiny, no framework to defend; SVG charts by hand. |
| Tests | **pytest** | Closed-form sizing vs brute force, fast vs naive solver agreement, AI layer with fake clients. |
| LLM (optional) | **Ollama** (local Qwen) · **anthropic** SDK (Claude) · Gemini (later) | Analysis and chat on top of the engine; the provider is chosen by env. |
| Evaluation | `backend/evals/` (own harness) | 10 hard cases to compare LLM providers on identical inputs. |

Chain: **Ethereum mainnet** (deepest V2 liquidity, many forks sharing the same pair interface).
RPC: free `https://ethereum-rpc.publicnode.com` (supports JSON-RPC batching, no API key). Override with `RPC_URL`.

---

## 3. Open-source references (studied, not copied)

| Project | What we learned / reused conceptually |
|---------|----------------------------------------|
| [flashbots/simple-arbitrage](https://github.com/flashbots/simple-arbitrage) (TS) | Cross-DEX Uniswap-V2 arbitrage; batching reserve reads; 2-hop WETH-rooted search. We generalise to K hops. |
| [BowTiedDevil/degenbot](https://github.com/BowTiedDevil/degenbot) (Python) | Pool helper abstractions for V2/V3, arbitrage-path objects, optimal input calculation. |
| [hummingbot/hummingbot](https://github.com/hummingbot/hummingbot) | AMM-arbitrage strategy structure (profitability threshold incl. gas). |
| [flashbots/mev-inspect-py](https://github.com/flashbots/mev-inspect-py) | How real on-chain arbitrages look (cycle shape, hop counts). |
| [Uniswap/v2-periphery](https://github.com/Uniswap/v2-periphery) `UniswapV2Library.getAmountOut` | Exact integer swap formula we replicate. |
| Paper: Wang et al., *Cyclic Arbitrage in Decentralized Exchanges* (WWW '22) | Cycle-based framing, most real arbs are 3-hop. |
| Paper: Angeris et al., *An analysis of Uniswap markets* (2019) / *Optimal routing for CFMMs* (2022) | Constant-product math, optimal trade sizing. |

Core logic (graph, pruning, sizing, incremental engine) is written by us; libraries only do HTTP, arrays and the web server.

---

## 4. System design

Full diagrams (sequence, data model, API): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Live pipeline plan: [docs/LIVE_PIPELINE_PLAN.md](docs/LIVE_PIPELINE_PLAN.md).

```mermaid
flowchart LR
    subgraph SRC["Data sources"]
        RPC[("Ethereum RPC<br/>Multicall3")]
        SYN["synthetic.py<br/>scale-test graphs"]
        CACHE[("pools_cache.json")]
    end

    subgraph DET["Deterministic engines (Python, no AI)"]
        E1["① Discovery engine<br/>discovery.py · rpc.py"]
        E2["② Graph engine<br/>graph.py (SoA + CSR)"]
        E3["③ Search engines<br/>naive · pruned DFS · vector watch-list"]
        E4["④ Sizing engine<br/>optimizer.py (Möbius closed form)"]
        E5["⑤ Validation engine<br/>exact integer getAmountOut"]
        E6["⑥ Incremental engine<br/>pool→cycle index"]
    end

    subgraph AIL["AI layer (optional, LLM)"]
        A1["⑦ Analyst agent<br/>structured priority / risk"]
        A2["⑧ Chat agent<br/>tool-calling over engine data"]
        PV["Python re-validation"]
        P["Provider switch<br/>Ollama Qwen · Claude · Gemini"]
    end

    API["FastAPI main.py"]
    UI["Vite dashboard"]
    EV["Evaluation harness<br/>evals/ (10 hard cases)"]

    RPC --> E1
    SYN --> E2
    CACHE --> E2
    E1 --> CACHE
    E1 --> E2 --> E3 --> E4 --> E5 --> API
    E6 --> E3
    API --> A1 --> PV --> API
    API --> A2
    A1 -.-> P
    A2 -.-> P
    A2 -->|tools| E5
    API <-->|REST JSON| UI
    EV --> A1
    EV --> A2
```

### 4.1 Pool discovery (`discovery.py`)
1. Token universe from `backend/data/tokens_ethereum.json` (~90 liquid ERC-20s). Factories from `data/dexes_ethereum.json`.
2. For every unordered token pair × factory → `getPair(a,b)` (batched). Non-zero addresses = pools.
3. Batched `getReserves()`, `token0()`; token `symbol()/decimals()`.
4. Token prices in ETH: BFS from WETH through the deepest pool to each token. Pool TVL (ETH) = 2 × reserve × price.
5. Filter `TVL >= MIN_TVL_ETH`, cache to `data/pools_cache.json` (so the UI works offline).

### 4.2 Graph (`graph.py`)
- Nodes = tokens (int ids). Each pool → 2 directed edges.
- Arrays (struct-of-arrays): `edge_src, edge_dst, edge_pool, r_in, r_out, gamma, logw`.
- `logw = -ln(gamma · r_out / r_in)` (decimal-adjusted not needed: cycles are unit-free).
- Adjacency as CSR (`indptr`, `indices`) for cache-friendly DFS.

### 4.3 Path finding (`pathfinding.py`)
- **Naive baseline:** DFS enumerating all simple cycles ≤ K from each base token; every cycle sized by golden-section search on exact simulation.
- **Fast:**
  1. For each base token `s`, compute `D_h[v]` = min weight of any walk `v → s` with ≤ h edges, h = 1..K-1 (layered Bellman-Ford on reversed edges, vectorised with `np.minimum.reduceat`).
  2. DFS from `s`; at node `v` with path weight `W` and `r` hops left, prune if `W + D_r[v] >= -eps`. This bound is **admissible** (walks ⊇ simple paths), so no profitable cycle is lost.
  3. Each cycle is reported once: the search from base *i* never enters bases *j < i*.
- Profitable at infinitesimal size ⇔ Σ logw < 0.

### 4.4 Trade sizing (`optimizer.py`)
- V2 swap `out = γ·b·x / (a + γ·x)` is a Möbius map `x ↦ p·x/(q + s·x)` with `(p,q,s)=(γb, a, γ)`.
- Composition stays in the family: `(P,Q,S)∘(p,q,s) = (Pp, Qq, Qs + Sp)` → whole cycle is one virtual pool.
- Optimum of `F(x) - x`: `x* = (√(pq) − q)/s`, profit `F(x*) − x*`. O(K), no iteration.
- Verify with exact integer `getAmountOut` per hop (floor rounding), report per-hop price impact.
- Net profit = gross − `GAS_PER_HOP·hops·GAS_PRICE` converted to start token.

### 4.5 Engine (`engine.py`) – speed for repeated scans
- Discovered cycles stored as padded `int32[n_cycles, K]` edge-index matrix + direction info.
- Re-evaluating all cycles = K vectorised Möbius compositions over all rows → microseconds per cycle.
- `pool → cycles` inverted index: on a reserve update (new block / synthetic perturbation) only affected cycles are recomputed.

### 4.6 Synthetic generator (`synthetic.py`)
Scale tests beyond what is on-chain: hub-and-spoke token graph (preferential attachment), true prices,
lognormal liquidity, per-pool price noise `SYNTHETIC_NOISE` to create (rare) arbitrage. Seeded → reproducible.

### 4.7 API (`main.py`)
| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/health` | liveness |
| GET | `/api/config` | non-secret settings for the UI |
| POST | `/api/discover` | load pools (`source=onchain|synthetic|cache`, `n_pools`) |
| GET | `/api/pools`, `/api/tokens` | inspect universe |
| POST | `/api/scan` | run solver (`solver=fast|naive`, `max_hops`, `fee_multiplier`, `min_profit_eth`) |
| POST | `/api/refresh` | refresh reserves + incremental re-evaluation |
| GET | `/api/opportunities/{id}` | hop detail + profit curve |
| POST | `/api/benchmark` | scaling benchmark naive vs fast |

### 4.8 Frontend (`frontend/`)
Single page: controls (source, pools, hops, fee multiplier, solver), stat cards (pools/tokens/edges/cycles/time),
opportunity table, detail drawer (hops, impact, SVG profit curve), benchmark tab (table + log-scale chart).
Visual insights after every scan (`src/viz.js`, plain SVG, animated): best-route trade flow (tokens → pool chips → outcome),
token graph of the top 15 cycles (hover a table row to trace it), computed scan analysis, hops-by-DEX donut,
cycles-by-hop-count bars, break-even gas dot plot. `src/ui.js`: loading overlay, sliding side panels (X / Esc / backdrop),
first-visit guide with coach marks ("? Guide" replays it). Chat answers show tool cards, pools checked and suggested routes.
AI additions: AI status pill, "AI analysis" (priority/risk columns, market-read card, drawer section with Python
validation box) and an "Ask AI" chat panel. Connected to the real `/api/ai/*` (`VITE_USE_MOCK_AI=false`); set it to `true` to run the UI on mock data without the backend AI.

### 4.9 AI layer (`app/ai.py`, `app/llm/`), optional
- **Analyst agent** (`POST /api/ai/analyze`): gets a compact shortlist (top N opportunities and summary stats, never raw pools)
  and returns structured JSON (priority, risk, reasoning, concerns, recommendation). A Python validation step then drops
  unknown ids and re-runs the exact simulation. **All numbers come from Python.**
- **Chat agent** (`POST /api/ai/chat`): a manual tool-use loop over engine functions (list_opportunities,
  get_opportunity, what_if_gas, get_pool, scan_stats, explain_pruning).
- **Provider switch** `LLM_PROVIDER=ollama|anthropic|gemini`: the default is local **Qwen** (`qwen3.5:2b` via Ollama, no cost);
  Claude is an option; the Gemini provider will be added later. The scanner never depends on the LLM.

### 4.10 Evaluation harness (`backend/evals/`)
10 predefined hard cases (gas shock, dust-pool trap, numeric fidelity, nothing-profitable honesty, fake id, ranking,
hop trade-off, slippage attribution, prompt injection, execution request). Each is scored on correctness, faithfulness,
tool use and format; `results/MATRIX.md` compares providers side by side. Self-tested with perfect and hallucinating adapters.

### 4.11 Live pipeline (planned)
Server-Sent Events (`GET /api/events`) stream the stage, engine and progress of every run to a Live Board in the UI.
See [docs/LIVE_PIPELINE_PLAN.md](docs/LIVE_PIPELINE_PLAN.md).

---

## 5. Configuration (all in env)

`backend/.env` (see `backend/.env.example`): `RPC_URL, CHAIN_ID, RPC_BATCH_SIZE, RPC_TIMEOUT_S, DATA_SOURCE,
MAX_HOPS, BASE_TOKENS, MIN_TVL_ETH, FEE_MULTIPLIER, MIN_PROFIT_ETH, GAS_PRICE_GWEI, GAS_PER_HOP,
SYNTHETIC_POOLS, SYNTHETIC_SEED, SYNTHETIC_NOISE, POOL_CACHE_PATH, CORS_ORIGINS, HOST, PORT, LOG_LEVEL`.

AI layer: `AI_ENABLED, LLM_PROVIDER, OLLAMA_BASE_URL, OLLAMA_MODEL, OLLAMA_THINK, OLLAMA_TIMEOUT_S, OLLAMA_NUM_CTX, OLLAMA_NUM_PREDICT, ANTHROPIC_MODEL,
AI_EFFORT, AI_MAX_CANDIDATES, AI_MAX_TOOL_TURNS, AI_TIMEOUT_S` (+ `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` only in the git-ignored `.env`).

`frontend/.env` (see `frontend/.env.example`): `VITE_API_BASE_URL` (`/` = same origin through the Vite `/api` proxy, used for ngrok), `VITE_PROXY_TARGET, VITE_ALLOWED_HOSTS, VITE_APP_TITLE, VITE_REFRESH_MS,
VITE_DEFAULT_SOURCE, VITE_DEFAULT_MAX_HOPS, VITE_DEFAULT_POOLS, VITE_USE_MOCK_AI`.

`.env` files are git-ignored; `.env.example` files are committed. Never commit API keys.

---

## 6. Execution plan (milestones)

1. ✅ Plan + system design (this file).
2. ✅ Backend core: config, models, RPC client, discovery (+cache), synthetic generator.
3. ✅ Graph + naive solver + optimizer; tests: closed form == brute force.
4. ✅ Fast solver (bounded DFS) + engine (vectorised, incremental); tests: fast == naive on random graphs.
5. ✅ FastAPI endpoints.
6. ✅ Frontend dashboard.
7. ✅ Benchmarks script → `benchmarks/results.md`.
8. ✅ README write-up + AI_USAGE template.
9. ✅ Frontend AI UI (mock mode) · ✅ backend AI layer (provider switch, Ollama Qwen default, `/api/ai/*`, 23 tests).
10. ✅ Evaluation matrix (10 hard cases, self-tested) · ✅ live run on Qwen `qwen3.5:2b`: mean 0.78, 5/10 pass (see `backend/evals/results/MATRIX.md`).
11. 🔜 Live pipeline (SSE event bus + Live Board).
12. 🔜 Gemini provider, then compare Qwen vs Gemini vs Claude in `evals/results/MATRIX.md`.

## 7. Assumptions
- Only constant-product (V2-style) pools; V3 concentrated liquidity ignored (future work).
- Reserves read at one block; no competition / ordering risk modelled.
- Fee-on-transfer / rebasing tokens may break the model (they are few in the token list).
- `FEE_MULTIPLIER < 1` is allowed to "prove the logic" as the brief suggests (true arbs after fees are rare).

## 8. Commands
```bash
# backend
cd backend && .venv/Scripts/activate      # (Windows) or source .venv/bin/activate
uvicorn app.main:app --reload --port 8000
pytest -q
python scripts/run_benchmark.py
# frontend
cd frontend && npm install && npm run dev  # http://localhost:5173
```

## 9. Conventions for working in this repo
- Keep core algorithms dependency-free (numpy only) and explainable line by line (walkthrough requirement).
- Every new tunable → env var + `.env.example` + `config.py`.
- Fast solver must agree with the naive solver on tests before merging any optimisation.
