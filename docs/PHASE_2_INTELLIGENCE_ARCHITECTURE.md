# Phase 2 Intelligence Architecture (Loops A & B)

**Phase:** Phase 2 — Continuous Event-Driven Intelligence Infrastructure  
**Hardware Target:** Single-node Python 3.11+ (`asyncio` + SQLite WAL, <= 8 GB Apple Silicon `arm64`)  
**External Brokers / Daemons:** Zero Kafka, Redis, Docker, or heavyweight ML dependencies  
**Trading Mode Guard:** `UPSTOX_SANDBOX=True`; zero autonomous orders placed in Phase 2  

---

## 1. Architectural Overview

Phase 2 upgrades Upshot Trade from a single-pass startup script into a continuously operating, persistent, event-driven quantitative intelligence substrate implementing **Loop A (Data Acquisition)** and **Loop B (Market Understanding)**.

Design priorities:
- **Lightweight concurrency:** Python `asyncio` cooperative event loop combined with `asyncio.to_thread()` for blocking REST/HTTP market calls (`UpstoxClient`, `YahooHistoricalProvider`).
- **Durable persistence without external brokers:** SQLite in `PRAGMA journal_mode=WAL` mode (`SQLiteKnowledgeStore`, default `.memory/decisions.db`) persists pending events, deduplication keys, evolving `MarketState` snapshots, agent heartbeats, and data-source health across restarts.
- **Fault isolation & supervision:** `IntelligenceRuntime` supervises concurrent loops with exponential backoff restarts (`backoff_seconds * 2**restarts`, capped at `15.0s`), DB heartbeat persistence, and isolated per-handler timeouts in `AsyncEventBus`.
- **Non-trading boundary:** Phase 2 agents observe markets, score data health, evolve `MarketState`, and publish structured delta events. Existing Phase 1 risk-hardened CNC and intraday execution runners remain intact and untouched.

---

## 2. System Topology & Data Flow

```mermaid
flowchart LR
    UPX["Upstox REST / WS v3 Binary Feed"] --> HUB["LiveMarketDataHub (backend/marketdata/hub.py)"]
    YF["Yahoo Finance Historical / 1m Fallback"] --> HUB
    HUB --> LOOPA["Loop A: DataAcquisitionLoop"]

    LOOPA -->|"MARKET_SNAPSHOT_READY / TICK / CANDLE / DATA_SOURCE_*"| BUS["AsyncEventBus (asyncio PriorityQueue)"]
    BUS <-->|"WAL Queue Recovery / Status Updates"| DB["SQLiteKnowledgeStore (.memory/decisions.db)"]
    LOOPA -->|"upsert_data_source_health"| DB

    BUS -->|"Subscribes: MARKET_SNAPSHOT_READY, DATA_SOURCE_DEGRADED"| LOOPB["Loop B: ContinuousMarketIntelligenceAgent"]
    LOOPB -->|"save_market_state (state_version++)"| DB
    LOOPB -->|"MARKET_OBSERVATION_UPDATED, REGIME_CHANGED, VOL, BREADTH, SECTOR, CORR, LIQ, ANOMALY"| BUS

    BUS -->|"Event Subscriptions"| SUBS["Downstream Subscriber Agents (Phase 3+ / Test Subscribers)"]
    SUP["IntelligenceRuntime Supervisor"] -->|"Supervise + Heartbeat"| LOOPA
    SUP -->|"upsert_agent_health"| DB

    DB -->|"Read-only queries (/api/intelligence)"| DASH["Dashboard Server & UI (Read-Only)"]
```

---

## 3. Core Modules Implemented in Phase 2

| Layer | Module | Primary Types & Responsibilities |
|---|---|---|
| **Event Taxonomy** | [`backend/runtime/events.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/events.py) | `EventType`, `EventPriority`, `build_event()` factory with TTL & dedup keys |
| **Event Runtime** | [`backend/runtime/bus.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/bus.py) | `AsyncEventBus`, `BusStats` (priority queue, sliding dedup, WAL recovery, handler isolation, dead-lettering) |
| **Loop Supervisor** | [`backend/runtime/coordinator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/coordinator.py) | `IntelligenceRuntime` (worker registration, backoff restarts, `agent_health` heartbeats) |
| **Loop A** | [`backend/runtime/data_loop.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/data_loop.py) | `DataAcquisitionLoop` (periodic `MarketObservationBundle` polling + optional WS `CandleAggregator`) |
| **Protobuf Codec** | [`backend/marketdata/upstox_v3_proto.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_v3_proto.py) | Pure-Python wire decoder/encoder for Upstox `MarketDataFeedV3.proto` (`FeedResponse`, `LTPC`, `FullFeed`, `OHLC`) |
| **WS v3 Stream** | [`backend/marketdata/upstox_live.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_live.py) | `UpstoxV3WebSocketConnector`, `UpstoxLiveProvider` (single-use URI authorize refresh, backoff reconnect) |
| **Unified DataHub** | [`backend/marketdata/hub.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/hub.py) | `LiveMarketDataHub`, `DataTier`, `DataSourceHealth`, `MarketObservationBundle`, `NSE_SECTOR_INDICES` |
| **MarketState** | [`agents/market_state.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/market_state.py) | `MarketState`, `PROBABILITY_REGIMES`, 9 nested state dataclasses |
| **Loop B Agent** | [`agents/continuous_market_intel.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/continuous_market_intel.py) | `ContinuousMarketIntelligenceAgent` (benchmark, vol/CUSUM, breadth, sector rotation, correlation, liquidity, softmax regime probs) |
| **Persistence** | [`database/store.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/database/store.py) | `SQLiteKnowledgeStore` tables: `trade_decisions`, `event_log`, `market_state_snapshots`, `agent_health`, `data_source_health` |
| **Dashboard API/UI** | [`backend/dashboard/server.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py) | `DashboardDataService.get_intelligence()` + `/api/intelligence` endpoint + read-only UI section |
| **CLI** | [`backend/cli.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py) | `upshot intelligence-run` and `upshot dashboard --knowledge-db` |

---

## 4. Operational Entrypoints & Safety Guardrails

### CLI Commands

```bash
# Run continuous Loops A & B in read-only intelligence mode (no orders placed)
.venv/bin/upshot intelligence-run --universe nifty50 --poll-seconds 60 --duration 60

# Inspect live portfolio + continuous intelligence state on read-only web dashboard
.venv/bin/upshot dashboard --port 8000 --knowledge-db .memory/decisions.db
```

### Preserved Phase 1 Guardrails
- `UPSTOX_SANDBOX=True` remains enforced across all configurations.
- `DashboardHandler` exposes **only `GET` endpoints** (`/` , `/index.html`, `/api/health`, `/api/overview`, `/api/charts`, `/api/intelligence`); no order placement or mutation endpoints exist.
- `LiveMarketDataHub.fetch_quote_batch()` never treats stale, missing, `NaN`, or non-positive (`<= 0`) prices as executable live marks (`valid_marks`), cleanly separating `DataTier.LIVE_MARKET` from `DataTier.HISTORICAL_RESEARCH`.
- Existing live runners (`portfolio-live`, `backtest`, `run-live`) remain isolated and unchanged.
