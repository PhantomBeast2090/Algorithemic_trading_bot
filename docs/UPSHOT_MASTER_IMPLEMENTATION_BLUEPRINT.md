# UPSHOT — Master Implementation Blueprint

**Purpose:** Concrete, engineering-ready task plan translating Phases 0–6 into an exact build sequence (`T-001` through `T-034`), complete with SQLite WAL schema blueprints, interface contracts, exact file maps (`REUSE` / `MODIFY` / `CREATE`), verification commands, and **Milestone 1** kickoff scope.

---

## 1. Exact Repository File Action Map

### A. REUSE (Preserve Intact / Minimal Wrapper Only)
- `backend/runtime/bus.py` (`AsyncEventBus`), `backend/runtime/coordinator.py` (`IntelligenceRuntime`), `backend/runtime/events.py` (`EventPriority`, extend `EventType` additively)
- `backend/marketdata/aggregator.py` (`CandleAggregator`), `backend/marketdata/upstox_v3_proto.py`, `backend/marketdata/yahoo.py` (`sanitize_split_anomalies`)
- `backtesting/costs.py` (`CostModel.upstox_intraday()`, `CostModel.upstox_delivery()`, `ChargeBreakdown`), `backtesting/session.py` (`NSE_SESSION`, `is_in_session`, `is_trading_day`, `is_at_or_after_square_off`)
- `risk/kill_switch.py` (`KillSwitch`), `risk/sizing.py` (`atr_stop_price`, `fixed_fractional_quantity`), `risk/readiness.py` (`LiveApprovalManager`)
- `broker/upstox/auth.py` (`UpstoxAuth`), `broker/token_store.py`, `broker/errors.py` (`InvalidExecutionPriceError`, `OrderAmbiguousError`)
- `strategies/*.py` (all existing intraday strategy classes), `strategies/selector.py` (`AdaptiveSelectorStrategy`), `strategies/portfolio/{vol_scaled_momentum,trend_breakout,regime_allocator}.py`
- `agents/{continuous_market_intel,opportunity_discovery,stock_research,strategy_intelligence,structural_policy,calibration,shadow_evaluator}.py`
- `agents/alpha_research/` + `.reports/phase3_*` (research & PIT data untouched)

### B. MODIFY (Targeted Fixes & Wiring)
| File | Planned Modification | Stage |
|---|---|---|
| `risk/limits.py`, `risk/manager.py` | Add live MTM unrealized drawdown/daily-loss evaluation, `max_order_notional`, `max_price_deviation_pct`, canonical token normalization, mandatory `SELL` validation | Stage 1 |
| `backend/engine/rebalance_planner.py`, `backend/engine/portfolio_runner.py` | Remove permissive fallback `RiskLimits`; require shared `RiskAuthority` + `UnifiedAccountStore`; migrate metadata into WAL; wire `reconcile_with_broker()` + persistent `ExecutionService` | Stage 1–2 |
| `backend/engine/live_engine.py` | Route `_close_position()` through `RiskAuthority.validate_order("SELL")`; use `CostModel.upstox_intraday()`; emit intents to `CentralDecisionEngine` rather than blocking HTTP in `on_tick` | Stage 1, 5 |
| `broker/upstox/client.py`, `broker/base.py`, `broker/models.py` | Use `/market-quote/quotes` parsing exchange `ltt` + `bid`/`ask`; implement `get_holdings()`, `get_trades_for_order()`, `get_historical_candles()`; keep `FillSource.SIMULATED` vs `ACTUAL_BROKER` | Stage 2 |
| `backend/engine/order_manager.py`, `backend/engine/reconciler.py` | Back `OrderManager` state transitions with `UnifiedAccountStore`; reconcile both `get_positions()` (MIS) and `get_holdings()` (CNC) using canonical tokens | Stage 2 |
| `backend/runtime/data_loop.py`, `agents/continuous_market_intel.py`, `database/store.py` | Store snapshots by `snapshot_id` (fix `default=str` crash-recovery drop); keep raw WSS ticks in memory ring-buffer; extend `EventType` for Loops E–J | Stage 3–4 |
| `backend/marketdata/{upstox_live,hub,models}.py` | Wire `UpstoxLiveProvider` (WSS v3) with polling fallback; add `Interval.ONE_HOUR`, `^INDIAVIX`, `NSE_INDEX|Nifty 50`, Upstox historical multi-day candles | Stage 3 |
| `agents/contracts.py` | Upgrade `TradeDecisionRecord` -> v2 (add `DecisionAction.EXIT`, lifecycle stage, adverse-move/agreement forecasts, portfolio corr, opportunity cost, reservation/order/attribution IDs) | Stage 4 |
| `ml/registry.py`, `pyproject.toml`, `agents/strategy_intelligence.py` | Add optional CPU ML deps (`scipy`, `scikit-learn`, `lightgbm`, `statsmodels`, `hmmlearn`); enforce calibration & RAM gates; wire `PredictiveEnsembleService` | Stage 6 |
| `backend/cli.py`, `backend/dashboard/server.py`, `risk/readiness.py` | Add unified `upshot run` supervisor; disable `--zero-costs` in trading commands; expose unified ledger/reservations/theses/attribution read-only endpoints | Stage 1, 5, 7 |

### C. CREATE (Missing Core Modules)
| New File | Responsibility | Stage |
|---|---|---|
| `backend/marketdata/instruments.py` | `InstrumentRegistry`: canonical `NSE_EQ|ISIN` <-> NSE symbol <-> Yahoo symbol <-> sector <-> tick/lot | Stage 1 |
| `database/account_store.py` | `UnifiedAccountStore` (SQLite WAL): single account cash, `capital_reservations`, unified `positions`, `orders`, `engine_metadata`, `.state/` importer | Stage 1 |
| `backend/engine/execution_service.py` | Async `ExecutionService` & state machine bridging `UpstoxClient`, reservations, Portfolio WS, and `OrderManager` | Stage 2 |
| `backend/marketdata/cache.py` | In-memory `LiveQuoteCache` / `TickRingBuffer` + local Parquet/SQLite multi-day candle store | Stage 3 |
| `backend/engine/capital_allocator.py` | Cross-horizon `CapitalAllocator` (opportunity cost, net-EV hurdle, correlation/sector budget, reservation locking) | Stage 4 |
| `agents/central_decision.py` | `CentralDecisionEngine` (Loop F token-locked arbiter coordinating Loops B–E, H, Allocator, `RiskAuthority`) | Stage 4 |
| `agents/position_intelligence.py` | `PositionIntelligenceAgent` (Loop H living `PositionThesis` monitor: `HOLD`/`REDUCE`/`EXIT`/`ROTATE`) | Stage 4 |
| `agents/intraday_discovery.py` | `IntradayOpportunityScanner` (1m/5m/15m ORB, VWAP dislocation, relative volume, intraday RS) | Stage 5 |
| `backend/marketdata/corporate_events.py` | Corporate-action / earnings / ex-date blackout filter for Swing engine | Stage 5 |
| `ml/features_swing.py`, `ml/features_intraday.py`, `ml/service.py`, `ml/models/*.py`, `ml/training/walk_forward_trainer.py` | Strictly causal feature builders, HMM regime, HAR-RV vol, calibrated LightGBM, Isolation Forest, `PredictiveEnsembleService` | Stage 6 |
| `agents/attribution_service.py`, `agents/learning_governance.py` | Loop I live trade/engine/model attribution + Loop J PSI/calibration drift & approval-gated adaptation | Stage 7 |

---

## 2. Core SQLite WAL Schema Blueprint (`database/account_store.py`)

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS account_ledger (
    account_id TEXT PRIMARY KEY DEFAULT 'primary',
    starting_cash REAL NOT NULL,
    settled_cash REAL NOT NULL,
    realized_pnl REAL NOT NULL DEFAULT 0.0,
    peak_equity REAL NOT NULL,
    daily_start_equity REAL NOT NULL,
    session_date_ist TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capital_reservations (
    reservation_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    engine TEXT NOT NULL,            -- INTRADAY | SWING
    canonical_token TEXT NOT NULL,   -- NSE_EQ|ISIN
    reserved_inr REAL NOT NULL,
    status TEXT NOT NULL,            -- LOCKED | CONSUMED | RELEASED
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    canonical_token TEXT NOT NULL,
    product_type TEXT NOT NULL,      -- I (MIS) | D (CNC)
    engine TEXT NOT NULL,            -- INTRADAY | SWING
    trading_symbol TEXT NOT NULL,
    sector TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    avg_entry_price REAL NOT NULL,
    entry_cost REAL NOT NULL DEFAULT 0.0,
    stop_price REAL NOT NULL DEFAULT 0.0,
    peak_price REAL NOT NULL DEFAULT 0.0,
    thesis_id TEXT,
    opened_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (canonical_token, product_type)
);

CREATE TABLE IF NOT EXISTS position_theses (
    thesis_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    canonical_token TEXT NOT NULL,
    product_type TEXT NOT NULL,
    origin_strategy TEXT NOT NULL,
    entry_hypothesis TEXT NOT NULL,
    expected_net_return_pct REAL NOT NULL,
    invalidation_rules_json TEXT NOT NULL,
    max_hold_until TEXT,
    status TEXT NOT NULL,            -- ACTIVE | REDUCED | CLOSED | INVALIDATED
    last_action TEXT NOT NULL,       -- HOLD | REDUCE | EXIT | ROTATE
    last_reassessed_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
```

---

## 3. Concrete Task Breakdown (`T-001` to `T-034`)

### Stage 0 — Hygiene & Baseline Freeze
- **`T-001`**: Run `make check` and verify `tests/test_phase3_11_pit_universe.py`; isolate or commit Phases 1–3.10 cleanly on git branch before editing core files.

### Stage 1 — Unified Account Ledger & Risk Authority (**Milestone 1 Core**)
- **`T-002`**: Create `backend/marketdata/instruments.py` (`InstrumentRegistry`) unifying `NSE_SYMBOL_TO_UPSTOX_TOKEN`, `NSE_SYMBOL_TO_SECTOR`, and reverse lookup into one canonical `NSE_EQ|ISIN` interface.
- **`T-003`**: Create `database/account_store.py` (`UnifiedAccountStore`) implementing SQLite WAL ledger, `capital_reservations`, `positions`, `orders`, and `engine_metadata` with atomic `reserve_cash()` / `commit_fill()` / `release_reservation()`.
- **`T-004`**: Write one-time `.state/` migration script/helper importing `.state/engine_state.json`, `.state/portfolio_state.json`, and reconstructing missing `.state/portfolio_meta.json` cadence (`Dec 17`) with reconciliation assertion (`discrepancy <= 1e-6`).
- **`T-005`**: Harden `risk/limits.py` and `risk/manager.py`: add `evaluate_live_mtm(equity_mtm, daily_mtm_pnl, now)`, `max_order_notional`, `max_price_deviation_pct`, canonical token normalization, and mandatory `SELL` validation.
- **`T-006`**: Update `backend/engine/rebalance_planner.py`, `backend/engine/portfolio_runner.py`, and `backend/engine/live_engine.py` to remove permissive fallback `RiskLimits`, mandate `RiskAuthority` + `UnifiedAccountStore`, fix `live_engine._close_position()` SELL check, enforce `CostModel.upstox_intraday()`, and block `--zero-costs` in trading CLI commands.

### Stage 2 — Broker Truth, Execution State Machine & Reconciliation
- **`T-007`**: Upgrade `broker/models.py` (`Quote.exchange_timestamp`, `bid`, `ask`, `spread_bps`) and `broker/upstox/client.py` to query `/market-quote/quotes` parsing exchange `ltt` (stopping `datetime.now(UTC)` timestamp masking!).
- **`T-008`**: Implement `UpstoxClient.get_holdings()` (`/portfolio/long-term-holdings`), `get_trades_for_order()` (`/order/trades/get-trades-for-order`), and `get_historical_candles()` (`/v3/historical-candle/...`).
- **`T-009`**: Update `backend/engine/reconciler.py` (`PositionReconciler`) to reconcile both MIS positions and CNC holdings against `UnifiedAccountStore` using `InstrumentRegistry`.
- **`T-010`**: Create `backend/engine/execution_service.py` implementing async non-blocking order state machine, reservation consumption/release, persistent `OrderManager` backing, and Sandbox `FillSource.SIMULATED` vs real-mode `InvalidExecutionPriceError`.

### Stage 3 — Event Bus Hardening & Live DataHub / WSS v3
- **`T-011`**: Fix `backend/runtime/data_loop.py` + `agents/continuous_market_intel.py` so `MARKET_SNAPSHOT_READY` carries a serializable `snapshot_id` (not a live Python object dropped on WAL recovery) and `_run_ws_stream()` updates in-memory ring-buffers instead of flooding SQLite with `MARKET_TICK_RECEIVED`.
- **`T-012`**: Create `backend/marketdata/cache.py` (`TickRingBuffer`, `LiveQuoteCache`, local Parquet/SQLite multi-day candle store).
- **`T-013`**: Wire `UpstoxLiveProvider` (`upstox_live.py` + `upstox_v3_proto.py` decoding `ltt` & top-of-book `full` bid/ask) as primary stream in `DataAcquisitionLoop` with automatic degraded fallback to batched `QuotePollingProvider`.
- **`T-014`**: Extend `backend/marketdata/models.py` and `hub.py` with `Interval.ONE_HOUR`, `^INDIAVIX`, `NSE_INDEX|Nifty 50`, and Upstox multi-day 1m/5m candle backfill.

### Stage 4 — Central Decision Engine & Living Position Intelligence
- **`T-015`**: Upgrade `agents/contracts.py` (`TradeDecisionRecord` v2 + `DecisionAction.EXIT` + lifecycle transitions).
- **`T-016`**: Create `backend/engine/capital_allocator.py` (`CapitalAllocator`: available cash after `LOCKED` reservations, correlation penalty, sector budget, horizon opportunity-cost ranking).
- **`T-017`**: Create `agents/position_intelligence.py` (`PositionIntelligenceAgent` — Loop H dual-speed monitor managing `position_theses`, invalidation rules, and net-cost-aware `HOLD`/`REDUCE`/`EXIT`/`ROTATE` intents).
- **`T-018`**: Create `agents/central_decision.py` (`CentralDecisionEngine` — Loop F sequential token-locked arbiter connecting Strategy proposals + Predictions + Allocator + `RiskAuthority` -> `ExecutionService`).

### Stage 5 — Engine A (Intraday) & Engine B (Swing) Modernization
- **`T-019`**: Create `agents/intraday_discovery.py` (`IntradayOpportunityScanner` over 1m/5m/15m ORB, VWAP dislocation, relative volume, intraday RS).
- **`T-020`**: Refactor `backend/engine/live_engine.py` (Engine A) to separate non-blocking tick intake from Loop F async decision execution and wire `AdaptiveSelectorStrategy` conditioned on intraday `MarketState`.
- **`T-021`**: Create `backend/marketdata/corporate_events.py` (NSE corporate action / earnings blackout filter).
- **`T-022`**: Refactor `backend/engine/portfolio_runner.py` and `strategies/portfolio/regime_allocator.py` (Engine B) to use PIT-verified liquid symbols, `MarketState` regime posteriors, event-driven dynamic entries/exits, and `CentralDecisionEngine` instead of rigid 21d cadence + static 2.5% EV.
- **`T-023`**: Deprecate/archive Gen-1 synchronous `agents/orchestrator.py` repair loop cleanly into Loop J promotion artifacts, resolving dual-agent confusion.
- **`T-024`**: Add `upshot run --mode sandbox --horizons intraday,swing` unified async supervisor in `backend/cli.py`.

### Stage 6 — CPU-First Predictive ML & Calibration (Loop D)
- **`T-025`**: Backfill 6–24 months of Upstox historical 5m candles + complete verified PIT Swing daily dataset (`<= 2025-06-30`, keeping `2025-07-01..2026-12-16` sealed).
- **`T-026`**: Add `[project.optional-dependencies] ml` (`scipy`, `scikit-learn`, `lightgbm`, `statsmodels`, `hmmlearn`) in `pyproject.toml`.
- **`T-027`**: Build strictly causal `ml/features_swing.py` and `ml/features_intraday.py` with unit tests asserting future-bar masking invariants.
- **`T-028`**: Implement `ml/models/{regime_hmm.py,volatility_har.py,return_lgbm.py,anomaly_iforest.py}` and `ml/training/walk_forward_trainer.py` with Platt/Isotonic calibration (`agents/calibration.py`).
- **`T-029`**: Implement `ml/service.py` (`PredictiveEnsembleService` implementing `PredictorProtocol`), register models in `ml/registry.py` with Brier/IC/RAM gates (`< 600 MB` RSS), and connect to `Loop D`/`Loop E`/`Loop F`.

### Stage 7 — Unified Attribution, Learning Gate & Endurance Validation
- **`T-030`**: Create `agents/attribution_service.py` (Loop I decomposing realized P&L by engine, strategy, regime, prediction error, timing, cost, and slippage).
- **`T-031`**: Create `agents/learning_governance.py` (Loop J PSI/calibration drift detector & approval-gated walk-forward retraining proposer).
- **`T-032`**: Extend `backend/dashboard/server.py` & `dashboard/` with read-only endpoints for unified ledger, reservations, living theses, and engine/strategy attribution.
- **`T-033`**: Update `risk/readiness.py` (`LiveApprovalManager`) for unified MIS + CNC readiness gating.
- **`T-034`**: Execute 5+ consecutive full-session (09:15–15:30 IST) Upstox Sandbox endurance tests verifying zero reconciliation drift, clean crash recovery, and `< 500 MB` RSS footprint.

---

## 4. Recommended Verification Commands Per Stage
- Lint & Style: `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests`
- Strict Typing: `.venv/bin/mypy agents backend backtesting broker database ml risk strategies`
- Fast Unit/Integration Suite: `.venv/bin/pytest --no-cov -q`
- Full Coverage Gate: `make check`

---

## 5. Recommended First Implementation Milestone (Milestone 1 = Stage 0 + Stage 1 + `T-007` of Stage 2)
Start immediately upon approval with **Milestone 1**, delivering ironclad capital and risk integrity before adding autonomy:
1. Freeze Phases 1–3.10 cleanly on a branch (`T-001`).
2. Implement `InstrumentRegistry` (`T-002`) + `UnifiedAccountStore` SQLite WAL (`T-003`) + `.state/` Dec 16/17 migration (`T-004`).
3. Harden `RiskManager`/`RiskLimitChecker` for live MTM drawdowns, canonical tokens, `SELL` checks, and `max_order_notional`/collar (`T-005`, `T-006`).
4. Fix `UpstoxClient.get_quotes()` exchange `ltt` timestamp parsing (`T-007`) so `STALE_DATA` actually works.

**Milestone 1 Exit Gate:** All existing tests pass + new concurrency/MTM/stale-`ltt`/migration tests pass + `ruff` & strict `mypy` report zero errors + zero changes to `UPSTOX_SANDBOX=True`.
