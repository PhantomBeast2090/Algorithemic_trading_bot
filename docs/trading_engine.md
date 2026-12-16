# Live Trading Engine

Real-time paper-trading loop that separates market data ingestion, signal
generation, deterministic risk controls, idempotent order management, broker
communication, reconciliation, portfolio accounting, and operational monitoring.

## Pipeline

```text
Upstox QuotePollingProvider / WS (with volume delta + disconnect alerts)
  -> CandleAggregator (invalid + late tick rejection)
  -> Strategy (signals)
  -> RiskManager + KillSwitch (exposure, sector, allocation, liquidity, stale-data gates)
  -> OrderManager (client_order_id, idempotency_key, lifecycle polling, .state/order_journal.json)
  -> UpstoxClient (Sandbox / Live HTTP with safe retry boundaries)
  -> PositionReconciler (ledger + broker position/order drift checks)
  -> Portfolio + atomic StateStore (.state/engine_state.json)
  -> ExecutionMonitor (.reports/audit_*.jsonl + .reports/daily_*.{json,md})
```

## Components

- **Portfolio** (`backend/engine/portfolio.py`): cash, open positions, weighted-average scale-ins, partial closes, entry-cost PnL tracking, equity reconciliation.
- **StateStore** (`backend/engine/state_store.py`): atomic JSON snapshot (`temp` + `os.replace`) persisted after every fill/trailing update.
- **OrderManager** (`backend/engine/order_manager.py`): unique `ups-*` client IDs, persistent idempotency keys, full state lifecycle (`PENDING`/`OPEN`/`PARTIALLY_FILLED`/`COMPLETE`/`REJECTED`/`CANCELLED`/`UNKNOWN`), safe 429 retry vs `OrderAmbiguousError` recovery.
- **PositionReconciler** (`backend/engine/reconciler.py`): compares `Portfolio` vs `OrderManager` ledger (Sandbox & Live) or `broker.get_positions()` / `broker.get_orders()`, optionally halting via `KillSwitch` on drift.
- **ExecutionMonitor** (`backend/engine/monitoring.py`): tracks broker API error rates/latency/401/429, feed disconnects, stale/invalid ticks, fill rate & slippage bps, JSONL audit logs, and daily JSON/Markdown reports.
- **LiveTradingEngine** (`backend/engine/live_engine.py`): orchestrates tick stops, ATR trailing stops (`--trailing-stop`), NSE `15:15 IST` EOD square-off (`--eod-square-off`), sandbox slippage + `CostModel`, partial fills, `sync_open_orders()`, `flatten_all()`, and `reconcile()`.

## Credentials & Upstox Sandbox

Unit and integration tests run against fake/mock brokers and need **no
credentials**. Live paper trading requires:
1. `UPSTOX_SANDBOX_ACCESS_TOKEN` in `.env` for Sandbox orders (`api-sandbox.upstox.com`).
2. A daily OAuth token from `upshot auth-url` / `upshot auth-token <code>` for live market quotes (`api.upstox.com`).

See [docs/PHASE_3_EXECUTION_RELIABILITY.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/PHASE_3_EXECUTION_RELIABILITY.md) and [docs/upstox_setup.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/upstox_setup.md) for operational details.
