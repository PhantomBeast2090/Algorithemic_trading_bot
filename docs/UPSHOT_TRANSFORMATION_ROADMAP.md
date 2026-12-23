# UPSHOT — Staged Transformation Roadmap

**Prioritization Principle:** Financial safety, capital ledger integrity, risk non-bypassability, and broker truth come **before** multi-agent autonomy or ML complexity. Each stage is independently testable, backward-compatible with `UPSTOX_SANDBOX=True`, and gated by automated `pytest`, `ruff`, and strict `mypy` verification.

---

## Stage Summary Table

| Stage | Name | Primary Focus | Dependencies | Blocking Risk Resolved |
|---|---|---|---|---|
| **Stage 0** | Git Hygiene & Baseline Freeze | Tag/commit current Phases 1–3.10 cleanly; isolate or verify incomplete Phase 3.11 | None | Prevents losing historical work before architectural refactors |
| **Stage 1** | Unified Account Ledger & Risk Authority | Single SQLite WAL `AccountLedger` + `CapitalReservation` + MTM `RiskAuthority` + Canonical `InstrumentRegistry` | Stage 0 | Eliminates P0-001 (dual ledgers), P0-004 (MTM blind spot & risk bypasses), P0-005 (JSON race / missing `portfolio_meta.json`) |
| **Stage 2** | Broker Truth, Execution State Machine & Reconciliation | Exchange `ltt` timestamps, CNC holdings, tradebook endpoint, async `ExecutionService`, mandatory reconciliation | Stage 1 | Eliminates P0-002 (masked stale timestamps), P0-003 (CNC blind reconciliation), P0-006 (sandbox/real fill ambiguity) |
| **Stage 3** | Event Bus Hardening & Live DataHub / WSS v3 | Fix `MarketObservationBundle` replay serialization, decouple tick buffer from WAL, wire Upstox WSS v3 + India VIX + `1h` bars | Stage 2 | Eliminates P1-002 (crash replay loss & WAL tick storm) and stale polling |
| **Stage 4** | Central Decision Engine & Position Intelligence | `CentralDecisionEngine` (Loop F), `TradeDecisionRecord` v2, `PositionIntelligenceAgent` (Loop H) living theses, `CapitalAllocator` | Stages 1, 2, 3 | Eliminates P1-003 (no decision hub) & P1-004 (MTM-only monitoring) |
| **Stage 5** | Dual-Engine Specialization (Engine A + Engine B) | Intraday scanner + `AdaptiveSelectorStrategy` + 15:15 EOD guard (Engine A); dynamic event-driven CNC swing + PIT universe + blackout filter (Engine B) | Stage 4 | Eliminates P1-001, P1-005, P1-006, P1-007 (agent Gen-1/2 split) |
| **Stage 6** | CPU-First Predictive ML & Calibration Service | Install `scipy`, `scikit-learn`, `lightgbm`, `statsmodels`, `hmmlearn`; train regime HMM, HAR-RV vol, calibrated LightGBM on PIT history (`<= 2025-06-30`) | Stages 3, 5 + Multi-month 5m Upstox history | Eliminates P1-008 & hardcoded 2.5% EV |
| **Stage 7** | Unified Attribution, Learning Gate & Endurance Run | Loop I live attribution, Loop J drift detection (approval-gated), unified Dashboard v2, multi-day Sandbox endurance soak | Stage 6 | Delivers full self-evaluating loop without uncontrolled self-modification |

---

## Stage 0 — Repository Hygiene & Baseline Freeze
- **Objective:** Establish a clean, reproducible baseline commit for Phases 1–3.10 and explicitly resolve/verify the partial uncommitted Phase 3.11 files before modifying core code.
- **Existing Components to Reuse:** `.reports/phase3_{5..10}_*`, `tests/test_phase1_foundation.py` .. `tests/test_phase3_10_pit.py`.
- **Files Requiring Modification:** None in runtime code; run `make check` and review `tests/test_phase3_11_pit_universe.py`.
- **New Modules Required:** None.
- **Dependencies & Prerequisites:** Local `.venv` (`pytest`, `ruff`, `mypy`).
- **Tests:** Full existing test suite (`pytest --no-cov` / `make check`).
- **Acceptance Criteria:** Zero `ruff` or `mypy` errors; clean Git commit boundary separating historical Phases 1–3.11 from Upshot v2 Transformation; sealed holdout (`2025-07-01..2026-12-16`) verified untouched.
- **Risks & Rollback:** Mixing unfinished Phase 3.11 edits with Stage 1 ledger refactors makes debugging impossible. Rollback: keep Stage 0 on a separate branch (`feat/v2-unified-ledger`).

---

## Stage 1 — Unified Account Ledger, Canonical Identity & Risk Authority Hardening
- **Objective:** Enforce **ONE ACCOUNT, ONE CAPITAL LEDGER, ONE CONSOLIDATED POSITION VIEW, ONE RISK AUTHORITY** across both engines, eliminate JSON multi-writer races, and fix unrealized MTM risk blind spots.
- **Existing Components to Reuse:** `backend/engine/portfolio.py` (`OpenPosition`, reconciliation math), `risk/manager.py` (`RiskManager`, `OrderCheckResult`), `risk/limits.py` (`RiskLimits`, `RiskState`), `risk/kill_switch.py` (`KillSwitch`), `strategies/portfolio/base.py` (`NSE_SYMBOL_TO_UPSTOX_TOKEN`, `NSE_SYMBOL_TO_SECTOR`), `backtesting/costs.py` (`CostModel`).
- **Files Requiring Modification:**
  - `risk/limits.py`, `risk/manager.py` (add live MTM equity/daily-PnL evaluation, `max_order_notional`, `max_price_deviation_pct`, strict normalized canonical keys).
  - `backend/engine/rebalance_planner.py`, `backend/engine/portfolio_runner.py` (remove permissive fallback `RiskLimits(40/45/98/25)` — require explicit injected `RiskAuthority`; persist rebalance cadence in unified DB).
  - `backend/engine/live_engine.py` (route `_close_position()` through `RiskAuthority.validate_order("SELL")`; enforce `CostModel.upstox_intraday()`).
  - `backend/cli.py` (disable `--zero-costs` for live/paper trading or lock behind explicit backtest flag; migrate `live` & `portfolio-live` to shared ledger).
- **New Modules Required:**
  - `database/account_store.py` (`UnifiedAccountStore`: ACID SQLite WAL tables `account_ledger`, `capital_reservations`, `positions`, `orders`, `engine_metadata`; one-time migration helper importing `.state/engine_state.json` + `.state/portfolio_state.json`).
  - `backend/marketdata/instruments.py` (`InstrumentRegistry`: canonical `NSE_EQ|ISIN` <-> NSE symbol <-> Yahoo symbol <-> sector <-> tick/lot size resolver).
- **Dependencies & Prerequisites:** Stage 0 complete; `sqlite3` (stdlib).
- **Tests:** Concurrent `Intraday` + `Swing` reservation race tests; combined single-stock & sector cap tests (`MIS + CNC`); MTM unrealized drawdown halt test; migration integrity test against Dec 16/17 `.state/` snapshots; crash-restart `portfolio_meta` cadence preservation test.
- **Acceptance Criteria:** Impossible for Intraday and Swing combined cash + locked reservations to exceed `settled_cash`; MTM drawdown halts new BUY orders immediately; `SELL` protective exits always succeed during halts.
- **Risks & Rollback:** Migrating `.state/*.json` could misstate Dec 17 CNC holdings if run blindly. Mitigation: snapshot `.state/` backup before migration and assert `actual_equity == expected_equity` reconciliation within `1e-6`.

---

## Stage 2 — Broker Truth, Execution State Machine & Comprehensive Reconciliation
- **Objective:** Eliminate masked stale timestamps, incomplete CNC reconciliation, synchronous poll blocking, and per-call `OrderManager` loss of `_in_flight` locks.
- **Existing Components to Reuse:** `broker/upstox/client.py`, `broker/models.py`, `backend/engine/order_manager.py`, `backend/engine/reconciler.py`.
- **Files Requiring Modification:**
  - `broker/upstox/client.py`: Parse exchange `ltt` (and `ohlc`, `depth`, `volume`) via `/market-quote/quotes` instead of stamping `datetime.now(UTC)`; add `get_holdings()` (`/portfolio/long-term-holdings`); add `get_trades_for_order(order_id)` (`/order/trades/get-trades-for-order`); add `get_historical_candles()` (`/v3/historical-candle/...`).
  - `broker/base.py`, `broker/models.py`: Extend `Quote` with `exchange_timestamp`, `bid`, `ask`, `spread_bps`; add `HoldingsBroker` protocol.
  - `backend/engine/order_manager.py` & `reconciler.py`: Persist order state transitions in `UnifiedAccountStore`; reconcile **both** `get_positions()` (MIS) and `get_holdings()` (CNC) with normalized canonical tokens; preserve strict `FillSource.SIMULATED` vs `FillSource.ACTUAL_BROKER`.
  - `backend/engine/portfolio_runner.py`: Use shared persistent `OrderManager`/`ExecutionService` rather than instantiating fresh per call; invoke `reconcile_with_broker()`.
- **New Modules Required:**
  - `backend/engine/execution_service.py` (`ExecutionService`: async non-blocking order lifecycle state machine `PENDING -> SUBMITTED -> OPEN -> PARTIAL -> COMPLETE/CANCELLED/REJECTED/UNKNOWN`, reservation consumption/release, Upstox Portfolio WebSocket listener + bounded REST fallback).
- **Dependencies & Prerequisites:** Stage 1 complete.
- **Tests:** Mock Upstox `ltt` staleness rejection tests (stale tick stamped 10m ago rejected even if HTTP call succeeded now); CNC holdings drift detection test; ambiguous transport error recovery test via `get_orders()` + `get_trades_for_order()`; sandbox vs live zero-price `InvalidExecutionPriceError` test.
- **Acceptance Criteria:** 100% of orders flow through `ExecutionService`; stale exchange `ltt` blocks BUYs deterministically; broker reconciliation covers both MIS and CNC holdings cleanly.
- **Risks & Rollback:** Sandbox `/portfolio/long-term-holdings` or `/order/trades` endpoints may return `404`/`empty` on Upstox Sandbox. Mitigation: handle Sandbox `404/405` gracefully with explicit `source="sandbox_unverified"` flag without downgrading live-mode strictness.

---

## Stage 3 — Event Bus Hardening, Live DataHub & WebSocket v3 Integration
- **Objective:** Make continuous intelligence runtime crash-recoverable, tick-flood-safe, and backed by live WebSocket v3 + India VIX + intraday/hourly history.
- **Existing Components to Reuse:** `backend/runtime/{bus,coordinator,data_loop,events}.py`, `backend/marketdata/{hub,upstox_live,upstox_v3_proto,aggregator}.py`, `database/store.py`.
- **Files Requiring Modification:**
  - `backend/runtime/data_loop.py` & `agents/continuous_market_intel.py`: Replace unserializable `payload["bundle"]` with JSON-serializable `snapshot_id` referencing an atomic in-memory/SQLite snapshot store so WAL crash recovery never drops events; move raw WSS ticks to an in-memory `TickRingBuffer` + `QuoteCache` (do **not** insert `MARKET_TICK_RECEIVED` into SQLite `event_log`).
  - `backend/marketdata/upstox_live.py` & `upstox_v3_proto.py`: Decode top-of-book bid/ask + `ltt` from `full` protobuf feed; auto-fallback cleanly to `QuotePollingProvider` on persistent WS disconnect with `DATA_SOURCE_DEGRADED` event.
  - `backend/marketdata/models.py`, `hub.py`, `yahoo.py`: Add `Interval.ONE_HOUR`; ingest `^INDIAVIX` and `NSE_INDEX|Nifty 50`; implement multi-day 1m/5m historical fetcher via `UpstoxClient.get_historical_candles()` and local Parquet/SQLite candle cache.
- **New Modules Required:**
  - `backend/marketdata/cache.py` (`HistoricalCandleStore` in SQLite/Parquet + in-memory `LiveQuoteCache`).
- **Dependencies & Prerequisites:** Stage 2 complete (`UpstoxClient` historical & `ltt` fixes).
- **Tests:** Restart replay test proving `AsyncEventBus.recover_pending()` cleanly resumes `Loop B` without dropping deserialized bundles; 10,000-tick WSS burst benchmark verifying zero SQLite lock contention and `< 5 ms` tick dispatch; WS disconnect -> polling fallback -> WS reconnect recovery test.
- **Acceptance Criteria:** Sustains 100+ ticks/sec on 75+ instruments under `< 150 MB` RAM with clean WAL recovery.
- **Risks & Rollback:** Upstox protobuf schema drift on optional fields. Mitigation: strict defensive decode with automatic fallback to `ltpc` mode / batched REST `get_quotes()`.

---

## Stage 4 — Central Decision Engine & Living Position Intelligence
- **Objective:** Replace independent signal-to-order pipelines with a unified `CentralDecisionEngine` (Loop F), `TradeDecisionRecord` v2 lifecycle, `CapitalAllocator`, and `PositionIntelligenceAgent` (Loop H).
- **Existing Components to Reuse:** `agents/contracts.py`, `agents/strategy_intelligence.py`, `agents/structural_policy.py`, `database/store.py`.
- **Files Requiring Modification:**
  - `agents/contracts.py`: Upgrade `TradeDecisionRecord` to v2 (add `DecisionAction.EXIT`, lifecycle stage, `expected_adverse_move_pct`, `model_agreement`, `opportunity_rank`, `portfolio_correlation_63d`, `capital_opportunity_cost_pct`, `reservation_id`, `linked_order_ids`, `realized_net_pnl_inr`).
  - `database/store.py`: Unify DB path / tables with `UnifiedAccountStore` or share single WAL file `.state/upshot.db` with `position_theses` table.
- **New Modules Required:**
  - `backend/engine/capital_allocator.py` (`CapitalAllocator`: cross-horizon cash & risk-budget allocation, net-EV ranking, correlation & sector penalty, opportunity-cost rotation check).
  - `agents/central_decision.py` (`CentralDecisionEngine` — Loop F sequential token-locked arbiter connecting Strategy proposals + Predictions + Allocator + `RiskAuthority` -> `ExecutionService`).
  - `agents/position_intelligence.py` (`PositionIntelligenceAgent` — Loop H dual-speed monitor: sub-second protective stops + multi-minute/daily thesis reassessment emitting `HOLD`/`REDUCE`/`EXIT`/`ROTATE`).
- **Dependencies & Prerequisites:** Stages 1, 2, 3 complete.
- **Tests:** Conflicting Intraday BUY vs. Swing SELL on same `ISIN` serialization test; insufficient cash prioritization test (higher risk-adjusted net EV wins reservation); Loop H `THESIS_INVALIDATED` -> `EXIT` test; anti-churn hysteresis test (prevents rapid buy-sell flip-flopping).
- **Acceptance Criteria:** Zero trades executed outside `CentralDecisionEngine`; every open position has an active `PositionThesis` dynamically reassessed on regime/market shifts.
- **Risks & Rollback:** Aggressive thesis rotation causing excessive CNC turnover & DP fees. Mitigation: hard rotation hurdle requiring `delta_expected_net_return >= 2.0 * round_trip_cost_pct + min_edge_bps`.

---

## Stage 5 — Engine A (Intraday) Evolution & Engine B (Swing) Modernization
- **Objective:** Evolve both specialized trading engines to consume Loops B–F & H intelligence, retire/consolidate Gen-1 duplicate agents, and enforce empirically validated entry/exit/cost discipline.
- **Existing Components to Reuse:** `LiveTradingEngine`, `AdaptiveSelectorStrategy` (`strategies/selector.py`), intraday strategies (`strategies/*.py`), `PortfolioRebalancePlanner`, `RegimeAdaptivePortfolioStrategy`, `OpportunityDiscoveryAgent`, `StockResearchAgent`, `StrategyIntelligenceAgent`.
- **Files Requiring Modification:**
  - `backend/engine/live_engine.py` (Engine A: consume `MarketState`, plug in `AdaptiveSelectorStrategy` + intraday scanner candidates, route intents through `CentralDecisionEngine`).
  - `backend/engine/portfolio_runner.py` & `strategies/portfolio/regime_allocator.py` (Engine B: decouple from 21d hard rebalance lock toward event-driven + weekly review; integrate `OpportunityDiscovery` / `StrategyIntelligence` candidates with PIT liquid universe & corporate-event blackout).
  - `agents/orchestrator.py` & legacy Gen-1 modules: mark deprecated or adapt `PromotionRegistry` into Stage 7 `LearningGovernanceAgent`.
  - `backend/cli.py`: Add unified `upshot run --mode sandbox --horizons intraday,swing` supervisor command alongside backward-compatible legacy flags.
- **New Modules Required:**
  - `agents/intraday_discovery.py` (`IntradayOpportunityScanner` over 1m/5m/15m ORB, VWAP dislocation, relative volume, intraday RS).
  - `backend/marketdata/corporate_events.py` (NSE corporate action / earnings / dividend ex-date blackout calendar).
- **Dependencies & Prerequisites:** Stage 4 complete.
- **Tests:** Walk-forward intraday simulation with `CostModel.upstox_intraday()` + 15:15 EOD square-off; Swing PIT-universe out-of-sample simulation with `CostModel.upstox_delivery()` (no reliance on static 47-stock survivorship list); corporate-event blackout skip test.
- **Acceptance Criteria:** Intraday chooses strategy conditioned on intraday `MarketState` (including explicit `NO_TRADE`); Swing respects corporate blackouts and dynamic thesis exits; both run concurrently inside one process sharing capital cleanly.
- **Risks & Rollback:** Running both engines concurrently may expose bugs in `AdaptiveSelectorStrategy` under live bars. Mitigation: feature-flag `--shadow-decisions` mode per engine to observe Loop F decisions before enabling Sandbox order submission.

---

## Stage 6 — CPU-First Predictive ML & Calibration Service (Loop D)
- **Objective:** Replace placeholder `ml_ensemble_active=False` and hardcoded 2.5% gross return assumptions with lightweight, calibrated CPU models trained strictly on pre-holdout PIT data (`<= 2025-06-30`).
- **Existing Components to Reuse:** `ml/registry.py` (`ModelRegistry`, `ModelSpec`), `agents/calibration.py` (`FrozenProbabilityCalibrator`), `agents/opportunity_contracts.py` (`PredictorProtocol`), `agents/alpha_research/` PIT stores.
- **Files Requiring Modification:**
  - `pyproject.toml`: Add optional `[project.optional-dependencies] ml = ["scipy>=1.13", "scikit-learn>=1.5", "lightgbm>=4.5", "statsmodels>=0.14", "hmmlearn>=0.3"]` (keep `torch`/`chronos` excluded unless separately justified).
  - `ml/registry.py`: Enforce validation-gate metadata (`brier_score`, `oot_ic`, `max_ram_mb`, `train_cutoff_utc`, `feature_schema_hash`) before `ModelStatus.ACTIVE`.
  - `agents/strategy_intelligence.py` & `agents/central_decision.py`: Query `PredictiveEnsembleService` for calibrated `expected_gross_return_pct`, `probability_positive`, `expected_volatility_pct`, `expected_adverse_move_pct`, and `forecast_uncertainty_pct`.
- **New Modules Required:**
  - `ml/features_swing.py`, `ml/features_intraday.py` (strictly causal PIT feature pipelines with leakage unit tests).
  - `ml/models/{regime_hmm.py,volatility_har.py,return_lgbm.py,anomaly_iforest.py}` + `ml/service.py` (`PredictiveEnsembleService` implementing `PredictorProtocol`).
  - `ml/training/walk_forward_trainer.py` (purged/embargoed CV trainer enforcing `PHASE37_RESEARCH_CUTOFF_UTC`).
- **Dependencies & Prerequisites:** Stages 3 & 5 complete; >= 6–12 months of multi-day 5m Upstox candles for Intraday ML; verified PIT universe for Swing ML.
- **Tests:** Purged walk-forward OOS validation; zero-future-leakage perturbation test; Brier score < baseline (`0.25`) calibration test; peak RSS memory benchmark (`< 600 MB` model footprint on 8 GB Mac) + `< 25 ms` batch inference latency test.
- **Acceptance Criteria:** Calibrated models pass walk-forward positive net expectancy after realistic costs (with holdout untouched until final gate).
- **Risks & Rollback:** Overfitted ML degrading live net P&L. Mitigation: shadow-only scoring flag in `ModelRegistry` + automatic fallback to statistical/NO_TRADE mode on calibration drift.

---

## Stage 7 — Unified Attribution, Controlled Learning Gate & Sandbox Endurance Validation
- **Objective:** Close the feedback loop across Loops I & J, expose unified telemetry on the read-only dashboard, and prove stability across extended live Upstox Sandbox sessions.
- **Existing Components to Reuse:** `backend/engine/monitoring.py`, `agents/shadow_evaluator.py`, `agents/promotion.py`, `backend/dashboard/server.py`, `risk/readiness.py` (`LiveApprovalManager`).
- **Files Requiring Modification:**
  - `backend/dashboard/server.py` & `dashboard/`: Add unified account ledger, active capital reservations, Intraday vs Swing attribution, living `PositionThesis` panel, and model drift alerts (strictly read-only).
  - `risk/readiness.py`: Update `ReadinessCriteria` to require unified reconciliation cleanliness across both MIS & CNC and non-degraded ML calibration.
- **New Modules Required:**
  - `agents/attribution_service.py` (`PerformanceAttributionService` — Loop I decomposing every closed trade into prediction error, cost drag, slippage error, timing drag, strategy/regime attribution).
  - `agents/learning_governance.py` (`LearningGovernanceAgent` — Loop J PSI/KS feature & calibration drift monitor + walk-forward re-fit proposer requiring explicit validation & operator approval).
- **Dependencies & Prerequisites:** Stage 6 complete.
- **Tests:** End-to-end synthetic multi-day market replay (Intraday + Swing + crash + WS disconnect + process kill/restart); attribution reconciliation check (`sum(attributed_trade_pnls) == account_ledger.realized_pnl`); zero autonomous mutation of live risk/strategy rules without approval gate.
- **Acceptance Criteria:** >= 5 consecutive full NSE market sessions (09:15–15:30 IST) in Upstox Sandbox with zero reconciliation drift, zero unhandled crashes, and `< 500 MB` RSS growth.
- **Risks & Rollback:** Premature live-capital activation. Mitigation: `UPSTOX_SANDBOX=True` remains locked until `LiveApprovalManager` passes all quantitative OOS + sandbox endurance gates and explicit human approval.
