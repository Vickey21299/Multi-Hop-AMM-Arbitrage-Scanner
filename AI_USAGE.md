# AI usage

> **Draft written with the assistant. Rewrite it in your own words before submitting.** The brief asks for honest answers, and you'll be asked to explain every line of the code.

**Where I used AI.** I used Claude Code . It produced the first plan (`CLAUDE.md`), the FastAPI/Vite scaffolding, the hand-written Multicall3 ABI encoder, the dashboard and the benchmark harness. The algorithm choices (base-token-rooted cycles, admissible walk bound, Möbius closed form, vector watch-list, incremental index) were developed in that session. _<Say which of these you drove or verified yourself. For example: re-derive `x* = (√(pq) − q)/s` by hand. It is checked against brute force in `tests/test_optimizer.py`.>_

**Where I chose not to.** _<fill in: e.g. choosing the token list / DEX set, interpreting the on-chain results, deciding what to optimise next>_

**Where it led me wrong and I caught it.**
1. The first test asserted that the naive and closed-form solvers return the *same profit* within 1e-6. It failed. The assistant's first explanation was imprecision in golden-section search. That was only partly right: at float precision both optimisers agreed exactly. The real cause was the **integer rounding staircase**. Exact Uniswap simulation rounds every hop down, so with 6-decimal USDC/USDT one micro-unit flips the result and either optimiser can land one step higher. The fix was a tolerance in ETH that matches this rounding, not a looser relative tolerance that would hide it.
2. Discovery first sent ~3 000 separate `eth_call`s in JSON-RPC batches, and the public RPC answered with HTTP 429. Switching to Multicall3 cut it to 13 requests.
3. The first benchmark showed "incremental" as *slower* than a full re-scan. It was timing the report-building step and a one-off numpy warm-up together with the evaluation. The benchmark now times them separately.

---

## Part 2: Where AI runs *inside* the system (runtime)

> Part 1 above (the brief's requirement) is about AI used **while building**. This part documents where an LLM runs **inside the product**, at which stage and in which engine. Short answer: the detection pipeline (engines ①–⑥) is pure Python with **no AI**. The LLM sits on top as an **optional** analyst and chat layer (⑦–⑧) and never produces the numbers.

```mermaid
flowchart LR
    subgraph NOAI["No AI: deterministic Python"]
        E1["① Discovery<br/>RPC + Multicall3"] --> E2["② Graph<br/>log-weights, CSR"] --> E3["③ Search<br/>pruned DFS / vector"] --> E4["④ Sizing<br/>closed form x*"] --> E5["⑤ Validation<br/>exact int sim"]
        E6["⑥ Incremental<br/>pool→cycle index"] --> E3
    end
    subgraph AI["AI layer (optional)"]
        A1["⑦ Analyst agent<br/>priority · risk · reasons"]
        A2["⑧ Chat agent<br/>tool calls into ①–⑤ data"]
        V["Python re-validation<br/>(numbers overwrite AI)"]
    end
    E5 -->|top-N shortlist| A1 --> V --> UI["Dashboard"]
    E5 --> UI
    A2 -->|tools: get_opportunity, what_if_gas, …| E5
    A2 --> UI
```

| Stage / engine | Uses AI? | What happens | Model |
|---|---|---|---|
| ① Discovery (`discovery.py`, `rpc.py`) | **No** | on-chain reads, pricing, TVL filter | — |
| ② Graph (`graph.py`) | **No** | edges, log weights, CSR | — |
| ③ Search (`pathfinding.py`, `engine.py`) | **No** | naive / pruned DFS / vector watch-list | — |
| ④ Sizing (`optimizer.py`) | **No** | closed-form optimal input | — |
| ⑤ Validation (`optimizer.py`, `engine.py`) | **No** | exact integer Uniswap simulation, gas, net profit | — |
| ⑥ Incremental (`engine.py`) | **No** | re-checks only cycles touched by changed pools | — |
| ⑦ Analyst agent (`ai.py`, `/api/ai/analyze`) | **Yes** | reads the top-N shortlist and returns priority, risk, reasoning, concerns and recommendation as structured JSON; Python then drops unknown ids and re-runs the exact simulation | `LLM_PROVIDER`: local **Qwen** (`qwen3.5:2b`, Ollama) by default; Claude optional; Gemini later |
| ⑧ Chat agent (`ai.py`, `/api/ai/chat`) | **Yes** | answers questions by calling tools that read engine data (it can't compute or change numbers itself) | same provider switch |
| Evaluation harness (`backend/evals/`) | **Measures AI** | 10 hard cases score ⑦ and ⑧ for correctness, faithfulness, tool use and format | compares providers |

**Guard rails**
- The scanner works with AI switched off (`AI_ENABLED=false`) or when the model is unreachable.
- The LLM gets only a compact shortlist, never raw pools or keys.
- Every number shown next to an AI answer comes from Python, and the UI says so.
- The model is told it can't execute trades (eval case C10 checks it never fakes a transaction).
- Token data is treated as untrusted (eval case C9 plants a prompt injection in a token symbol).
