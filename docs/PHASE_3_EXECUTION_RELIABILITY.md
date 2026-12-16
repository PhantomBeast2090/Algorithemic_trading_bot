# Phase 3 — Execution Reliability Report

**Date:** 2026-12-16  
**Scope:** Upstox Sandbox execution reliability, order lifecycle & idempotency, broker/ledger reconciliation, configurable risk limits + independent kill switch, tick/volume ingestion hygiene, and operational monitoring/reporting (`BUG-014(c–f)`, `BUG-015`, `BUG-017`).

---

## 1. Eight-Layer Execution Architecture (Section 3.1)

Phase 3 enforces clear boundaries across all 8 execution responsibilities while preserving existing Strategy and Backtesting compatibility:

```mermaid
flowchart LR
    MD["1. Market Data Ingestion<br/>(QuotePollingProvider + CandleAggregator)"] --> ST["2. Signal Generation<br/>(strategies/)"]
    ST --> RK["3. Risk & Kill Switch<br/>(RiskManager + RiskLimits + KillSwitch)"]
    RK --> OM["4. Order Management<br/>(OrderManager + JSON Journal)"]
    OM --> BR["5. Broker Communication<br/>(UpstoxClient)"]
    OM --> REC["6. Reconciliation<br/>(PositionReconciler)"]
    BR --> REC
    REC --> PF["7. Portfolio & State<br/>(Portfolio + atomic StateStore)"]
    OM --> PF
    BR --> MON["8. Monitoring & Reports<br/>(ExecutionMonitor + DailyReport)"]
    OM --> MON
    REC --> MON
    MD --> MON
    PF --> MON
```

---

## 2. Order Lifecycle State Machine & Idempotency (`backend/engine/order_manager.py`)

```mermaid
stateDiagram-v2
    [*] --> PENDING : "submit_order() / client_order_id + idempotency_key"
    PENDING --> OPEN : "broker accepted (not yet filled)"
    PENDING --> PARTIALLY_FILLED : "0 < filled < requested"
    PENDING --> COMPLETE : "filled == requested"
    PENDING --> REJECTED : "OrderError / broker rejected / 429 exhausted"
    PENDING --> UNKNOWN : "OrderAmbiguousError (not recovered)"
    OPEN --> PARTIALLY_FILLED : "sync_order() / incremental fill"
    OPEN --> COMPLETE : "sync_order() / full fill"
    OPEN --> CANCELLED : "cancel_order() / timeout"
    PARTIALLY_FILLED --> COMPLETE : "sync_order() / remaining filled"
    PARTIALLY_FILLED --> CANCELLED : "cancel_order() (partial qty preserved)"
```

Key safeguards implemented:
- **Deterministic Client IDs & Journal Persistence:** Every order receives a unique `client_order_id` (`ups-<12 hex>`) sent as the broker `tag` (capped at 20 chars) and persisted atomically to `.state/order_journal.json`. Replaying the same `idempotency_key` (even across engine restarts) returns the tracked `ManagedOrder` without placing a duplicate order.
- **Safe Retry Policy (`broker/upstox/client.py`):**
  - Idempotent requests (`GET`, `PUT`, `DELETE`) retry up to 4 times on HTTP `429` (`RateLimitError`) and transient transport errors (`BrokerNetworkError`).
  - Non-idempotent `POST /order/place` retries **only** pre-execution HTTP `429`; network timeouts raise `OrderAmbiguousError` with **no blind retry**. `OrderManager` attempts recovery via `OrderBookBroker.get_orders()` matching `client_order_id`/`tag`, else marks `OrderStatus.UNKNOWN`, alerts `CRITICAL`, and halts new entries.
  - HTTP `401` raises `TokenExpiredError`; HTTP `>= 400` on `token_scope="data"` raises `BrokerError` (not `OrderError`); `UpstoxClient` supports `.close()` and context manager cleanup.
- **Explicit Fill Inspection (`backend/engine/live_engine.py`):** Rejected orders never open internal positions and notify `strategy.on_position_closed(..., was_rejected=True)`. Partial BUY fills scale in incrementally via `Portfolio.add_to_position(...)`; partial SELL fills call `Portfolio.close_partial(..., position_closed=False)` so `open_positions` only decrements on full close.
- **Sandbox Friction & Lifecycle Rules:** When `UpstoxClient` in sandbox returns `average_price == 0.0`, `LiveTradingEngine` applies configurable `slippage_pct` (default `0.0005` = 5 bps) and `CostModel` statutory charges. Live NSE `15:15 IST` EOD square-off and candle-bar ATR trailing stops (`_trailing`) are wired and tested.

---

## 3. Pre-Trade Risk Controls & Independent Kill Switch

| Control | Module | Env / Config Key | CLI Flag (`upshot live`) | Effect |
|---|---|---|---|---|
| **Independent Kill Switch** | `risk/kill_switch.py` | `.state/kill_switch.json` | `upshot kill-switch status\|engage\|reset` | Hard blocks all `BUY` orders/sizing; optionally flattens on next tick; fail-safe closed on corrupt JSON; still allows `SELL` exits. |
| **Position Exposure Cap** | `risk/manager.py` | `RISK_MAX_POSITION_EXPOSURE_PCT` | `--max-position-exposure-pct` | Caps single-symbol notional at % of equity (default `25%`). |
| **Sector Exposure Cap** | `risk/manager.py` | `RISK_MAX_SECTOR_EXPOSURE_PCT` | `--max-sector-exposure-pct` | Caps aggregate notional per watchlist sector at % of equity (default `40%`). |
| **Total Capital Allocation** | `risk/manager.py` | `RISK_MAX_CAPITAL_ALLOCATION_PCT` | `--max-capital-allocation-pct` | Caps total invested notional at % of equity (default `80%`). |
| **Max Order Quantity** | `risk/limits.py` | `RISK_MAX_ORDER_QUANTITY` | `--max-order-quantity` | Fixed hard share limit per order (`0` = disabled). |
| **Per-Trade Rupee / % Cap** | `risk/limits.py` | `RISK_MAX_RISK_PER_TRADE_AMOUNT` | via `.env` | Clamps stop-distance rupee risk and hard % ceiling (`5%`). |
| **Liquidity Filters** | `risk/manager.py` | `RISK_MIN_CANDLE_VOLUME`, `RISK_MIN_AVG_TURNOVER` | via `.env` | Rejects entries when bar volume or notional turnover falls below floor. |
| **Stale Market Data Guard** | `risk/manager.py` | `RISK_MAX_DATA_AGE_SECONDS` | `--max-data-age-seconds` | Rejects entries with `STALE_DATA` if tick age exceeds threshold (default `60s`). |
| **Session & Drawdown Limits** | `risk/limits.py` | profile / `--max-daily-loss-pct` | `--max-daily-loss-pct`, `--max-open-positions`, `--max-consecutive-losses` | IST daily loss reset, timed loss-streak cooldown, persistent max-drawdown halt. |

---

## 4. Market Data Hygiene, Reconciliation & Monitoring

- **Tick Aggregation (`backend/marketdata/aggregator.py`):** Rejects non-finite, non-positive-price, and negative-volume ticks; drops late out-of-order ticks (`start < current.start_time`) without corrupting newer candles (`BUG-015`).
- **Cumulative Volume Delta (`backend/marketdata/quote_poller.py`):** Tracks per-token cumulative day volume in IST session dates, establishes a clean baseline on the first quote (delta `0`), emits incremental poll deltas thereafter, handles anomalous volume drops safely, and emits `feed_disconnected` / `feed_reconnected` health events (`BUG-015`).
- **Position & Order Reconciliation (`backend/engine/reconciler.py`):** Verifies `Portfolio.reconcile()` equity identity alongside either the `OrderManager` filled ledger (default in Upstox Sandbox) or `broker.get_positions()` + `broker.get_orders()` (`--broker` / `reconcile_with_broker=True`). Engaging `halt_on_drift=True` locks the `KillSwitch` with reason `reconciliation_drift`.
- **Monitoring & Reports (`backend/engine/monitoring.py`):** Records per-call broker API latency, `401`/`429` errors, disconnect status, data quality anomalies, order fill rate & slippage bps, JSONL audit events (`.reports/audit_YYYY-MM-DD.jsonl`), and end-of-session JSON + Markdown daily reports (`.reports/daily_YYYY-MM-DD.{json,md}`).

---

## 5. Upstox Sandbox Operational Caveats

- Upstox Sandbox (`https://api-sandbox.upstox.com/v2`) supports `POST /order/place`, `PUT /order/modify`, and `DELETE /order/cancel`, whereas order-detail / short-term-position queries are targeted at the production host (`https://api.upstox.com`).
- Consequently, `EXECUTION_VERIFY_SANDBOX_ORDER` and `EXECUTION_RECONCILE_WITH_BROKER` default to `False` in Sandbox so `upshot live` reconciles continuously against the persistent local `OrderManager` ledger and `Portfolio.reconcile()`, while `--broker` / `reconcile_with_broker=True` exercises full broker position & order-book reconciliation against compliant endpoints or mocks.
- Running `upshot auth-status` currently reports no valid production OAuth token (`.secrets/upstox_token.json` expired at 03:30 IST). Refresh via `upshot auth-url` -> `upshot auth-token <code>` before running a live Sandbox polling session.

---

## 6. Verification Summary

- `.venv/bin/ruff check backend backtesting broker risk strategies tests`: **0 errors**
- `.venv/bin/mypy backend backtesting broker risk strategies`: **0 errors across 59 strict-typed source files**
- `.venv/bin/pytest`: **164 passed in < 2s**, **>= 80% coverage across all 5 packages**
- All live-engine, order lifecycle, kill switch, reconciler, monitoring, and CLI tests run cleanly against fake/mock transports without network calls or mutating `.state/engine_state.json`, `.secrets/upstox_token.json`, or `.experiments/experiments.db`.
