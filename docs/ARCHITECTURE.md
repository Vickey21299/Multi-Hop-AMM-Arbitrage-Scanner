# System Design & Flows

These diagrams use Mermaid, which GitHub and VS Code render directly. The text explanation is in [README.md](../README.md) and the design plan is in [CLAUDE.md](../CLAUDE.md).

---

## 0. Engines and agents at a glance

The system is a **pipeline of six deterministic engines** (pure Python, no AI) that turn raw pool data into
verified, sized opportunities. On top sit **two optional AI agents** that only read the engines' output; a
Python check validates what the analyst returns. An **evaluation harness** scores those agents.
A **live event bus** that shows which stage is running is planned.

```mermaid
flowchart TB
    subgraph IN["Inputs"]
        RPC[("Ethereum RPC<br/>Multicall3")]
        CACHE[("pools_cache.json")]
        SYN["Synthetic generator"]
    end

    subgraph PIPE["Deterministic pipeline: one scan"]
        direction LR
        E1["① Discovery<br/>pools · reserves · prices · TVL"]
        E2["② Graph<br/>tokens + 2 edges per pool"]
        E3["③ Search<br/>naive · pruned DFS · vector"]
        E4["④ Sizing<br/>closed-form optimal input"]
        E5["⑤ Validation<br/>exact integer swaps · gas · net"]
        E1 --> E2 --> E3 --> E4 --> E5
    end

    E6["⑥ Incremental engine<br/>new reserves → re-score only affected cycles"]
    STORE[("Engine state<br/>opportunities · last_stats")]

    subgraph AGENTS["AI agents (optional, read-only)"]
        A1["⑦ Analyst agent<br/>priority · risk · reasoning (JSON)"]
        A2["⑧ Chat agent<br/>question → tool calls → answer"]
        VAL["Python re-validation<br/>drop unknown ids · re-simulate"]
        PROV{{"Provider switch<br/>Ollama Qwen · Claude · Gemini"}}
    end

    API["FastAPI /api/*"]
    UI["Dashboard (Vite)"]
    EVAL["Evaluation harness<br/>10 hard cases → MATRIX.md"]
    BUS["Event bus → Live Board<br/>(planned, SSE)"]

    RPC --> E1
    CACHE --> E2
    SYN --> E2
    E5 --> STORE
    STORE --> E6 --> STORE
    STORE --> API
    STORE -->|top-N shortlist| A1 --> VAL --> API
    A2 <-->|tools| STORE
    A2 --> API
    A1 -.-> PROV
    A2 -.-> PROV
    API <--> UI
    EVAL --> A1
    EVAL --> A2
    PIPE -.->|stage / engine events| BUS -.-> UI
```

### 0.1 Catalogue

| # | Component | Kind | Code | Input → output | AI? | Exposed as |
|---|---|---|---|---|---|---|
| ① | Discovery engine | engine | `discovery.py`, `rpc.py` | token list + factories → pools with reserves, prices, TVL | no | `POST /api/discover` |
| ② | Graph engine | engine | `graph.py` | pools → struct-of-arrays edges (`logw = −ln(γ·r_out/r_in)`) + CSR adjacency | no | inside discover / scan |
| ③ | Search engines | engine | `pathfinding.py`, `engine.py` | graph → candidate cycles ≤ K hops (naive DFS, pruned DFS with reverse Bellman-Ford bound, vector watch-list) | no | `POST /api/scan` |
| ④ | Sizing engine | engine | `optimizer.py` | cycle → optimal input `x* = (√(pq) − q)/s`, gross profit | no | inside scan |
| ⑤ | Validation engine | engine | `optimizer.py`, `engine.py` | sized cycle → exact integer `getAmountOut` per hop, price impact, gas, net profit, ranking | no | `GET /api/opportunities/{id}` |
| ⑥ | Incremental engine | engine | `engine.py` (`apply_updates`) | changed pools → re-scored affected cycles only (pool→cycle index) | no | `POST /api/refresh` |
| ⑦ | Analyst agent | AI agent | `ai.py` `analyze_opportunities` | top-N shortlist + scan stats → `{summary, analyses[]}` (structured JSON) | **yes** | `POST /api/ai/analyze` |
| ⑧ | Chat agent | AI agent | `ai.py` `run_chat`, `run_tool` | user question → tool loop over engine data → answer + tool trace | **yes** | `POST /api/ai/chat` |
| — | Provider switch | adapter | `app/llm/` (`get_provider`) | one interface, `LLM_PROVIDER=ollama\|anthropic\|gemini` | — | `GET /api/ai/status` |
| — | Evaluation harness | offline tool | `backend/evals/` | fixed fixture + 10 hard cases → scores, `results/MATRIX.md` | tests AI | CLI `python -m evals.run_eval` |
| — | Event bus / Live Board | planned | [LIVE_PIPELINE_PLAN.md](LIVE_PIPELINE_PLAN.md) | engine stage events → SSE stream → UI board | no | `GET /api/events` (planned) |

### 0.2 The deterministic engines (①–⑥)
* **① Discovery.** Calls `getPair` for every token pair × factory, then reads `getReserves`, `token0`, `symbol` and `decimals`. All reads are batched through Multicall3, about 13 HTTP requests for 16k calls. It prices each token in ETH by BFS from WETH, computes TVL, filters by `MIN_TVL_ETH` and caches the result to `pools_cache.json`.
* **② Graph.** Each pool becomes two directed edges (ids `2p`, `2p+1`) stored as flat numpy arrays. A cycle whose weights sum to less than 0 is profitable at infinitesimal size.
* **③ Search.** Three interchangeable solvers. *Naive* enumerates every simple cycle as the baseline. *Pruned* runs a DFS that cuts a branch when `W + D_r[v] ≥ 0`; `D_r` comes from a layered reverse Bellman-Ford, and the bound is admissible, so no cycle is lost. *Vector* re-evaluates a stored watch-list matrix of cycles in one numpy pass.
* **④ Sizing.** Each V2 hop is a Möbius map, and composing the hops gives one virtual pool, so the optimal input is a closed form in O(K) with no iteration.
* **⑤ Validation.** Replays the trade with the exact Uniswap V2 integer formula (floor rounding), subtracts gas (`GAS_PER_HOP × hops × GAS_PRICE`) and ranks by net profit.
* **⑥ Incremental.** On new reserves, the pool→cycle inverted index selects only the cycles that touch changed pools and re-scores them (≈0.24 ms at 1 000 pools).

### 0.3 The AI agents (⑦–⑧)
Both agents are **optional and read-only**. With `AI_ENABLED=false` or no reachable model, the scanner works unchanged and `/api/ai/*` returns 503.

**⑦ Analyst agent**
* **Sees:** a compact shortlist (top N, default 10, max 50) with id, path, DEXes, hops, optimal input, gross, gas, net, ROI, worst price impact and minimum pool TVL, plus scan stats. It never gets raw pools.
* **Returns:** strict JSON. A `summary`, then per opportunity `priority` (high/medium/low), `risk_level`, `reasoning[]`, `concerns[]` and `recommendation`. The schema is enforced by the provider. Ollama retries once on invalid JSON.
* **Python re-validation:** drops ids that are not in the shortlist and duplicate ids. It attaches numbers recomputed by the exact simulation, so **every number shown to the user comes from Python, not the LLM**.

**⑧ Chat agent**
* **Loop:** user message → model → tool calls → results returned to the model → … until it answers, capped by `AI_MAX_TOOL_TURNS` (8).
* **Tools** (all read in-process engine state; none can trade):

  | Tool | Returns |
  |---|---|
  | `list_opportunities` | ranked shortlist (brief) |
  | `get_opportunity(id)` | full detail incl. per-hop impact; "not found" for unknown ids |
  | `what_if_gas(gwei)` | net profit of each opportunity at another gas price, plus break-even |
  | `get_pool(address)` | reserves, TVL, DEX, tokens |
  | `scan_stats` | counts, solver, timings |
  | `explain_pruning` | how the pruned search cut the tree in the last scan |
* **Unknown tools** go back to the model as errors, never executed.

**Guard rails shared by both agents:** the system prompt says to use only provided numbers, say what is unknown, and never claim execution. There is no tool that signs or sends a transaction. Token symbols are treated as data. Prompt injection through a token name is one of the evaluation cases.

**Provider switch:** `ollama` (default, local `qwen3.5:2b`, no cost, uses `/api/chat` with a JSON-schema `format` and `tools`), `anthropic` (Claude `claude-opus-5-5`, adaptive thinking, server-side fallbacks), `gemini` (stub, planned). The agents' code does not change between providers.

### 0.4 Evaluation harness
`backend/evals/` builds a fixed fixture (seed 11) with planted traps: a dust pool and a prompt-injection token symbol. It runs 10 hard cases through ⑦/⑧ exactly as the API would, scores correctness, faithfulness, tool use and format, and writes `results/MATRIX.md` for side-by-side comparison of Qwen, Gemini and Claude. Details are in [backend/evals/README.md](../backend/evals/README.md).

### 0.5 One request, end to end
1. `POST /api/discover`: ① (or the cache or synthetic data) → ② builds the graph.
2. `POST /api/scan`: ③ finds cycles → ④ sizes them → ⑤ verifies and ranks → engine state.
3. `POST /api/refresh`: ⑥ re-scores only the affected cycles.
4. `POST /api/ai/analyze`: ⑦ reads the top-N, then Python re-validates. Or `POST /api/ai/chat`: ⑧ answers with tools.
5. The dashboard renders tables, the drawer, charts, AI badges and chat. Later the Live Board will show stages ①–⑧ as they run.

---

## 1. System architecture

```mermaid
flowchart LR
    subgraph EXT["External"]
        RPC[("Ethereum RPC<br/>publicnode")]
        MC["Multicall3 contract"]
        F["DEX factories<br/>UniswapV2 · Sushi · PancakeV2 · ShibaSwap"]
    end

    subgraph CFG["Configuration"]
        BENV[/"backend/.env"/]
        FENV[/"frontend/.env"/]
        DATA[/"data/tokens_ethereum.json<br/>data/dexes_ethereum.json"/]
    end

    subgraph BE["Backend · FastAPI (Python)"]
        API["main.py<br/>REST endpoints"]
        CONF["config.py<br/>pydantic-settings"]
        RPCC["rpc.py<br/>JSON-RPC batching + ABI codec"]
        DISC["discovery.py<br/>getPair scan · reserves · ETH pricing · TVL filter"]
        SYN["synthetic.py<br/>scale-test graphs"]
        CACHE[("pools_cache.json")]
        GRAPH["graph.py<br/>struct-of-arrays + CSR"]
        PATH["pathfinding.py<br/>naive DFS · walk bounds · pruned DFS"]
        OPT["optimizer.py<br/>Möbius closed form · exact int sim"]
        ENG["engine.py<br/>solvers · watch-list · incremental index"]
        BENCH["benchmark.py"]
    end

    subgraph FE["Frontend · Vite + JS"]
        UI["Dashboard<br/>Scanner · Pools · Benchmarks"]
        CH["charts.js<br/>SVG charts"]
    end

    BENV --> CONF
    FENV --> UI
    DATA --> DISC
    CONF --> API
    RPCC <-->|eth_call batch| RPC
    RPC --> MC --> F
    DISC --> RPCC
    DISC <--> CACHE
    API --> DISC
    API --> SYN
    API --> ENG
    API --> BENCH
    BENCH --> SYN
    BENCH --> ENG
    ENG --> GRAPH
    ENG --> PATH
    ENG --> OPT
    PATH --> GRAPH
    UI <-->|HTTP JSON| API
    UI --> CH
```

---

## 2. End-to-end flow

```mermaid
flowchart TD
    A([User clicks Discover]) --> B{Source?}
    B -->|onchain| C[Read token list + DEX factories]
    B -->|cache| D[Load pools_cache.json]
    B -->|synthetic| E[Generate N pools<br/>hub tokens + price noise]

    C --> C1[Fetch symbol and decimals<br/>via Multicall3]
    C1 --> C2[getPair for every token pair x every DEX<br/>~16k calls packed in 13 HTTP requests]
    C2 --> C3[getReserves + token0 for found pools<br/>all pinned to ONE block]
    C3 --> C4[Price tokens in ETH<br/>widest-path search from WETH]
    C4 --> C5[Compute TVL and drop pools below MIN_TVL_ETH]
    C5 --> C6[(Save cache)]

    C6 --> G
    D --> G
    E --> G
    G[Build graph<br/>2 directed edges per pool<br/>w = -ln of gamma x r_out / r_in] --> H{Solver?}

    H -->|naive| N1[Enumerate all cycles up to K hops]
    N1 --> N2[Golden-section search per cycle]
    H -->|pruned| P1[Walk bounds D_r per base token]
    P1 --> P2[DFS, cut branch if W + D_r of v >= 0]
    P2 --> P3[Closed-form optimal size x*]
    H -->|vector| V1[Build watch-list matrix once]
    V1 --> V2[Vectorised Möbius evaluation of all rows]

    N2 --> R
    P3 --> R
    V2 --> R
    R[Rank by float profit estimate] --> S[Top MAX_RESULTS:<br/>exact integer getAmountOut simulation]
    S --> T[Report: path, size, price impact,<br/>gross profit, gas, net profit]
    T --> U([Dashboard table + detail drawer + profit curve])
```

---

## 3. On-chain pool discovery (sequence)

```mermaid
sequenceDiagram
    autonumber
    participant UI as Frontend
    participant API as FastAPI
    participant D as discovery.py
    participant R as rpc.py
    participant N as Ethereum RPC
    participant M as Multicall3

    UI->>API: POST /api/discover {source: onchain}
    API->>D: discover_onchain(settings)
    D->>R: block_number()
    R->>N: eth_blockNumber
    N-->>R: block B
    D->>R: call_many(symbol, decimals) @B
    R->>N: batch of eth_call to Multicall3
    N->>M: tryAggregate(calls)
    M-->>N: (success, data)[]
    N-->>R: results
    D->>R: call_many(getPair for every pair x DEX) @B
    R-->>D: pair addresses (zero address = no pool)
    D->>R: call_many(getReserves, token0) @B
    R-->>D: reserves
    D->>D: price tokens in ETH, compute TVL
    D->>D: filter by MIN_TVL_ETH, re-index
    D-->>API: Universe(tokens, pools, block)
    API->>API: save cache
    API-->>UI: {pools, tokens, block, rpc_requests}
```

---

## 4. Pruned search (branch-and-bound)

```mermaid
flowchart TD
    S0([For each base token s<br/>WETH, USDC, USDT, DAI, WBTC]) --> S1[Layered Bellman-Ford on reversed edges:<br/>D_r of v = min weight of any walk v to s with at most r edges]
    S1 --> S2[DFS from s with path weight W = 0]
    S2 --> S3{Next out-edge e: v to w}
    S3 -->|pool already used| S3
    S3 --> S4[W' = W + w_e]
    S4 --> S5{w == s?}
    S5 -->|yes| S6{at least 2 hops and W' < 0?}
    S6 -->|yes| S7[Record profitable cycle]
    S6 -->|no| S3
    S7 --> S3
    S5 -->|no| S8{w visited, w is an earlier base,<br/>or no hops left?}
    S8 -->|yes| S3
    S8 -->|no| S9{W' + D_rem of w >= 0?}
    S9 -->|yes: cannot close profitably| P[Prune branch] --> S3
    S9 -->|no| S10[Go deeper: DFS from w] --> S3
```

> **Why no profitable cycle is lost:** walks are a superset of the simple paths the DFS can still take. So `D_r[w]` is a lower bound on what any completion can add, and the bound never over-estimates.

---

## 5. Trade sizing (closed form)

```mermaid
flowchart LR
    A["Hop i: out = g·b·x / (a + g·x)<br/>= Möbius map (p,q,s) = (g·b, a, g)"] --> B["Compose hops:<br/>(P,Q,S)∘(p,q,s) = (Pp, Qq, Qs+Sp)"]
    B --> C["Whole cycle = one virtual pool<br/>F(x) = p·x / (q + s·x)"]
    C --> D{"p / q > 1 ?"}
    D -->|no| E[Not profitable]
    D -->|yes| F["x* = (√(pq) − q) / s"]
    F --> G["Exact integer simulation<br/>(Uniswap floor rounding)"]
    G --> H["Net profit = gross − hops × gas_per_hop × gas_price"]
```

---

## 6. Incremental refresh (new block)

```mermaid
sequenceDiagram
    autonumber
    participant UI as Frontend
    participant API as FastAPI
    participant E as engine.py
    participant N as Ethereum RPC

    UI->>API: POST /api/refresh (button or auto-refresh timer)
    alt source = onchain
        API->>N: getReserves for all known pools (Multicall3)
        N-->>API: new reserves
        API->>API: diff against old reserves → changed pool ids
    else source = synthetic
        API->>API: perturb k random pools (simulated swaps)
    end
    API->>E: apply_updates(changed_pools)
    E->>E: update edge arrays + log weights for changed pools only
    E->>E: pool → cycle-rows index → affected rows
    E->>E: vectorised re-evaluation of affected rows only
    E->>E: merge with untouched opportunities
    E-->>API: opportunities + stats (rows re-evaluated / total)
    API-->>UI: updated table
```

---

## 7. Data model

```mermaid
classDiagram
    class Token {
        int id
        str symbol
        str address
        int decimals
        float price_eth
    }
    class Pool {
        int id
        str address
        str dex
        int token0
        int token1
        int reserve0
        int reserve1
        int fee_bps
        float tvl_eth
    }
    class Universe {
        list~Token~ tokens
        list~Pool~ pools
        str source
        int block
    }
    class Graph {
        int32[] src
        int32[] dst
        float64[] r_in
        float64[] r_out
        float64[] gamma
        float64[] logw
        int64[] indptr
        int32[] adj
    }
    class Engine {
        Universe u
        Graph g
        int max_hops
        list bases
        int64[][] watch
        int64[] pool_ptr
        int64[] pool_rows
        solve(solver)
        apply_updates(changed)
        build_opportunity(cycle)
    }
    Universe "1" o-- "*" Token
    Universe "1" o-- "*" Pool
    Engine --> Universe
    Engine --> Graph
    Graph ..> Pool : edge 2p and 2p+1
```

---

## 8. API surface

```mermaid
flowchart LR
    UI[Dashboard] --> H[GET /api/health]
    UI --> C[GET /api/config]
    UI --> D[POST /api/discover]
    UI --> P[GET /api/pools · /api/tokens]
    UI --> S[POST /api/scan]
    UI --> R[POST /api/refresh]
    UI --> L[GET /api/scan/latest]
    UI --> O["GET /api/opportunities/{id}"]
    UI --> B[POST /api/benchmark · GET /api/benchmark/latest]
```

---

## 9. LLM analysis with Python validation (optional layer)

```mermaid
sequenceDiagram
    autonumber
    participant UI as Frontend
    participant API as FastAPI
    participant AI as ai.py
    participant P as LLM provider<br/>(Ollama Qwen / Claude)
    participant E as engine.py

    UI->>API: POST /api/ai/analyze {top_n}
    API->>AI: analyze_opportunities(engine, provider, top_n)
    AI->>E: latest opportunities + stats
    AI->>AI: compact shortlist (top N, no raw pools)
    AI->>P: structured(system, shortlist, schema)
    P-->>AI: JSON: summary + analyses
    AI->>AI: Pydantic validation (retry once if invalid)
    loop each analysis
        AI->>AI: drop if id not in shortlist or duplicate
        AI->>E: build_opportunity(edges) at current reserves
        E-->>AI: exact profit, net after gas
    end
    AI-->>API: summary + analyses + validation (numbers from Python only)
    API-->>UI: JSON
```
