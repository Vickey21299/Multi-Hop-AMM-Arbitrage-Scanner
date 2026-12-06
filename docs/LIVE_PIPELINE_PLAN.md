# Plan: live pipeline board (real-time backend → frontend)

**Goal:** the dashboard shows, live, which stage the system is in (discovery, graph, search, sizing, validation, AI), which engine is running (RPC, pruned DFS, vector, naive, LLM), progress, timings and key numbers. AI tool calls appear as they happen.

Status: **plan only.** Implementation starts after the backend and frontend AI agents finish, to avoid edit conflicts.

---

## 1. Transport decision

| Option | Direction | Fit |
|---|---|---|
| Webhook | server → *another server* (HTTP POST) | ❌ a browser cannot receive webhooks. Kept only as an **optional outgoing notifier** (Slack, Discord, other bots) |
| Polling `/api/status` | browser pulls | ❌ laggy and wasteful; misses short stages |
| **Server-Sent Events (SSE)** | server → browser stream over plain HTTP | ✅ **chosen.** One-way is all we need; built-in auto-reconnect (`EventSource`); `Last-Event-ID` replay; works with FastAPI `StreamingResponse`; no extra dependency |
| WebSocket | two-way | ✅ alternative if we later need the browser to *control* runs (pause/cancel) over the same channel. Commands stay on REST for now |

---

## 2. Architecture

```mermaid
flowchart LR
    subgraph BE["Backend (FastAPI)"]
        DISC["discovery.py"] -->|emit| BUS
        ENG["engine.py<br/>naive · pruned · vector"] -->|emit| BUS
        AI["ai.py<br/>analyze · chat tools"] -->|emit| BUS
        BUS["EventBus<br/>pub/sub + ring buffer (last 500)"]
        BUS --> SSE["GET /api/events<br/>text/event-stream"]
        BUS -.optional.-> WH["Webhook notifier<br/>POST to WEBHOOK_URL"]
    end
    SSE -->|EventSource, auto-reconnect| BOARD["Frontend Live Board<br/>stage cards · engine badge · timeline"]
    WH -.-> EXT[("Slack / Discord / other service")]
    BOARD -->|REST: discover, scan, analyze, chat| BE
```

```mermaid
sequenceDiagram
    autonumber
    participant UI as Live Board
    participant API as FastAPI
    participant BUS as EventBus
    participant ENG as Engine (threadpool)

    UI->>API: GET /api/events (EventSource)
    API->>BUS: subscribe() -> queue
    BUS-->>UI: replay recent events (Last-Event-ID)
    UI->>API: POST /api/scan {solver: pruned}
    API-->>UI: 202-like: {run_id}  (scan continues)
    API->>ENG: run in threadpool
    ENG->>BUS: run.started / stage.started(search, engine=pruned)
    BUS-->>UI: event (board highlights SEARCH)
    loop per base token
        ENG->>BUS: stage.progress {done: i, total: 5, expanded, pruned}
        BUS-->>UI: progress bar moves
    end
    ENG->>BUS: stage.completed(search) / stage.started(sizing) ...
    ENG->>BUS: run.completed {opportunities: n, total_ms}
    BUS-->>UI: final state, table refresh
    Note over BUS,UI: heartbeat comment every 15 s keeps proxies from closing the stream
```

---

## 3. Event model (one JSON schema for everything)

```json
{
  "id": 1842,                     // monotonic, used for Last-Event-ID replay
  "run_id": "scan-7f3a",          // groups events of one operation
  "ts": 1765000000.123,
  "kind": "discover | scan | refresh | ai_analyze | ai_chat | benchmark",
  "type": "run.started | stage.started | stage.progress | stage.completed | stage.failed | run.completed | run.failed | ai.tool_call | ai.tool_result",
  "stage": "rpc | discovery | pricing | graph | search | sizing | validation | report | llm | tools",
  "engine": "rpc | multicall | naive | pruned | vector | incremental | llm",
  "progress": {"done": 3, "total": 5},
  "metrics": {"expanded": 6223, "pruned": 1377, "cycles": 1393, "elapsed_ms": 1.7},
  "message": "searching from base USDC"
}
```

SSE wire format: `id: 1842\nevent: stage.progress\ndata: {...}\n\n`.

### Stages and what each emits

| Kind | Stage sequence (engine) | Progress unit / key metrics |
|---|---|---|
| discover | rpc (block) → discovery (token meta, getPair chunks, reserves; multicall) → pricing → report | multicall chunk k/N; pools found, RPC requests |
| scan | graph → search (naive / pruned / vector) → sizing → validation (exact int) → report | per base token (pruned), per 50k rows (vector); expanded, pruned, cycles, profitable |
| refresh | rpc → graph (update edges) → search (incremental) → report | changed pools, rows re-evaluated |
| ai_analyze | report (build shortlist) → llm (request → response) → validation (Python re-check) | candidates sent, tokens used, analyses kept/dropped |
| ai_chat | llm ⇄ tools (each tool call / result) | turn i / max, tool name, preview |
| benchmark | one sub-run per pool size | size i / N |

---

## 4. Backend implementation

1. **`app/events.py` (new):** `EventBus`
   - `publish(event)`: thread-safe. Engine code runs in the threadpool, so it uses `loop.call_soon_threadsafe` to push into every subscriber's `asyncio.Queue`.
   - Ring buffer `deque(maxlen=EVENTS_BUFFER)` for replay from `Last-Event-ID`.
   - Bounded subscriber queues: a slow client drops its oldest events and never blocks the engine.
   - `RunContext` helper: `with run("scan") as r: r.stage("search", engine="pruned"); r.progress(i, n, **metrics)`. It auto-emits `run.completed`/`run.failed` and stage timings.
   - **Throttle:** at most ~20 progress events/s per run. Hot loops such as DFS are never instrumented per node, only per base token or chunk, so solver speed is unchanged (benchmarks re-run to prove it).
2. **`GET /api/events`:** `StreamingResponse(media_type="text/event-stream")`, sends `retry: 3000`, replays from `Last-Event-ID`, and writes a `: heartbeat` every `EVENTS_HEARTBEAT_S`.
3. **Instrument** `discovery.py`, `engine.py` (solve_*, apply_updates), `ai.py` (analyze, chat loop tool calls) and `benchmark.py` with a few `r.stage()` / `r.progress()` calls. The core algorithms stay untouched.
4. **Async runs:** `POST /api/scan|discover|refresh|ai/*` gain `?async=true`, which returns `{run_id}` immediately and runs in the background. The default stays synchronous, so the current UI keeps working.
5. **`GET /api/runs/{run_id}`:** final state and events of one run (for a page reload mid-run).
6. **Optional outgoing webhook (`app/webhooks.py`):** if `WEBHOOK_URL` is set, POST `run.completed` / `run.failed` summaries (top opportunities, net profit) with an HMAC-SHA256 signature header (`WEBHOOK_SECRET`) and 3 retries with backoff. Off by default.
7. **Env vars:** `EVENTS_ENABLED=true`, `EVENTS_BUFFER=500`, `EVENTS_HEARTBEAT_S=15`, `EVENTS_MAX_PER_SEC=20`, `WEBHOOK_URL=`, `WEBHOOK_SECRET=`.
8. **Tests:** bus ordering and replay, slow-subscriber drop, an SSE endpoint test with `httpx` streaming, an event sequence for a pruned scan, a throttle test, and webhook signing with a mock server.

## 5. Frontend implementation

1. **`src/api/events.js`:** wraps `EventSource(VITE_EVENTS_URL)` with reconnect state, dispatches events to subscribers, and keeps a "Live: connected / reconnecting / off" pill in the header. With `VITE_USE_MOCK_EVENTS=true`, a scripted generator replays realistic event sequences, so the frontend can be built independently.
2. **Live Board (new tab "Live", plus a compact strip on the Scanner tab):**
   - **Pipeline row:** stage cards `RPC → Discovery → Pricing → Graph → Search → Sizing → Validation → AI`. Each card shows state (idle / running / done / failed, with icon and label, never color alone), engine badge (`pruned`, `vector`, `llm` …), duration, and 1–2 key metrics.
   - **Progress bar** on the running card (`done/total`).
   - **Run header:** kind, run_id, started, total time.
   - **Timeline / log:** latest events, newest first, filterable by kind. Clicking an event shows its JSON.
   - **AI panel integration:** in the chat, `ai.tool_call` events render "calling get_opportunity…" chips live, before the final reply.
3. **Env:** `VITE_EVENTS_URL=http://127.0.0.1:8000/api/events`, `VITE_USE_MOCK_EVENTS=true`.

```mermaid
flowchart LR
    A[RPC<br/>multicall] --> B[Discovery] --> C[Pricing] --> D[Graph] --> E[Search<br/>pruned / vector / naive] --> F[Sizing<br/>closed form] --> G[Validation<br/>exact int] --> H[AI<br/>LLM + tools]
```

---

## 6. Work split (same two-agent setup)

| Step | Backend agent | Frontend agent |
|---|---|---|
| 1 | `events.py` bus + `/api/events` + tests | mock event generator + `events.js` |
| 2 | instrument discovery / engine / ai | Live Board tab + pipeline cards + timeline |
| 3 | `?async=true` runs + `/api/runs/{id}` | wire buttons to async mode, show run progress |
| 4 | optional webhook notifier | chat tool-call chips from events |
| 5 | re-run benchmarks (overhead must stay < 2 %) | screenshots + polish |
| Merge | — | flip `VITE_USE_MOCK_EVENTS=false`, end-to-end test |

## 7. Acceptance criteria
- Clicking Scan moves the board through Graph → Search → Sizing → Validation within the same second, with per-base progress for the pruned engine.
- On-chain discovery shows multicall chunk progress (k/13) live.
- AI analyze shows the LLM stage, then Python validation. Chat tool calls appear before the reply.
- After a page reload mid-run, the board resumes through `Last-Event-ID` replay.
- With events disabled or the stream down, every existing feature still works.
- Solver benchmarks are within 2 % of the current numbers.
