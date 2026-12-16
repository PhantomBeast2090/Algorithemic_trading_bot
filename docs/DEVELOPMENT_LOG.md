# Development Log — Upshot Trade

Structured engineering log tracking every phase and increment.

---

## Entry 1 — Phase 1.1: Repository & Architecture Audit (2026-12-15)

### 1. What was investigated
- Inspected all files across `backend/`, `backtesting/`, `broker/`, `risk/`, `strategies/`, `configs/`, `tests/`, `docs/`, `ml/`, `database/`, `dashboard/`.
- Ran baseline `pytest`, `ruff`, and `mypy`.
- Inspected all 10 existing validation report `.txt` files, `BOT_REPORT.txt`, and `.state/engine_state.json`.

### 2. What was wrong
- **Backtester (`backtesting/engine.py`):** No NSE intraday EOD square-off (trades held across nights/weekends up to 1,930 bars); no cash affordability cap (hidden leverage); same-bar close look-ahead bias; optimistic gap-down stop fills; no candle sanitization.
- **Strategies & Risk (`strategies/*.py`, `risk/limits.py`):** Strategy `_in_position` state desynchronized on stops, rejections, and regime blocks; `max_daily_loss_pct` accumulated across multi-day backtests without daily reset; session dates used raw timestamp timezone instead of IST; flat-price `RSI` returned `100.0`.
- **Metrics, Walk-Forward & Multi-Symbol (`backtesting/*.py`, `backend/cli.py`):** `profit_factor` reported `0.0` when `gross_loss == 0`; Sortino divided by `len(downside)` instead of `len(returns)`; no `risk_free_rate`; `walk_forward()` ignored `atr_period` and `interval` and split mid-session; `multi_symbol.py` concatenated equity curves sequentially; `cli.py:validate` summed curves by positional index.
- **Portfolio & Engine (`backend/engine/portfolio.py`, `state_store.py`, `live_engine.py`, `logging_config.py`):** `Portfolio.close()` omitted `entry_cost`; `open()` overwrote duplicate tokens; `StateStore.save()` was non-atomic; `LiveTradingEngine` didn't sync `RiskManager` on restore; `configure_logging` hardcoded `INFO`.
- **Tests & Tooling (`tests/`, `pyproject.toml`, `Makefile`, `.gitlab-ci.yml`):** Running `pytest` from repo root leaked `.env`, failing 2 tests and triggering an unmocked HTTP call to Upstox Sandbox; 3 `ruff` errors and 4 `mypy` errors existed; CI/coverage ignored `backtesting/`, `risk/`, `strategies/`, `broker/`.

### 3. What was changed
- Created initial Phase 1 audit and planning documentation.

### 4. Files created or modified
- Created `docs/ARCHITECTURE_AUDIT.md`
- Created `docs/BUG_REGISTER.md`
- Created `docs/PHASE_1_IMPLEMENTATION_PLAN.md`
- Created `docs/VALIDATION_STANDARDS.md`
- Created `docs/DEVELOPMENT_LOG.md`

### 5. Tests executed & results
- Baseline `pytest` from repo root: **2 failed, 90 passed** (`test_defaults`, `test_sandbox_order_requires_sandbox_token` due to `.env` leakage).
- Baseline `pytest` from `/tmp`: **92 passed in 0.64s**, **78% coverage** across all 5 source packages.
- Baseline `ruff check backend backtesting broker risk strategies tests`: **3 errors**.
- Baseline `mypy backend backtesting broker risk strategies`: **4 errors** (plus `mypy .` blocked by `build/`).

### 6. Known limitations & remaining tasks
- Increments 2–6 of Phase 1 implementation pending.
- Live WebSocket (`upstox_live.py`), sandbox order lifecycle/reconciliation (`UpstoxClient`), and quote volume deduplication (`quote_poller.py`) remain scheduled for Phase 3.

---

## Entry 2 — Phase 1.2–1.6: Quantitative Foundation Implementation & Verification (2026-12-15)

### 1. What was investigated
- Verified all 19 bugs catalogued in `docs/BUG_REGISTER.md` across backtesting, metrics, risk limits, strategy state sync, portfolio accounting, logging, test isolation, and validation infrastructure.

### 2. What was wrong
- See Entry 1 and `docs/BUG_REGISTER.md` (BUG-001 through BUG-019).

### 3. What was changed
- **Test Isolation & Tooling:** Added `tests/conftest.py` (`cwd` + env + settings cache isolation), hardened `test_sandbox_order_requires_sandbox_token` with failing `MockTransport`, fixed `backend/logging_config.py` log-level filtering, and expanded `pyproject.toml`, `Makefile`, and `.gitlab-ci.yml` to check all 5 packages (`backend`, `backtesting`, `broker`, `risk`, `strategies`).
- **NSE Session Calendar & Execution Realism:** Created `backtesting/session.py` (`Asia/Kolkata`, 09:15–15:30 IST, 15:15 square-off, 2025/2026 NSE holidays). Overhauled `backtesting/engine.py` with `next_open` default fills, intraday EOD square-off, gap-down stop fills at `candle.open`, cash affordability cap, optional volume participation partial-fill/rejection modeling, candle sanitization (`DataQualityStats`), and exact `holding_bars`.
- **Portfolio, Risk & Strategy Sync:** Upgraded `backend/engine/portfolio.py` (entry cost accounting, duplicate-open guard, `add_to_position`, `close_partial`, `unrealized_pnl`, `reconcile`), atomic writes in `backend/engine/state_store.py`, risk-state sync on restore in `backend/engine/live_engine.py`, IST daily reset in `risk/limits.py`, `on_position_closed` state sync + IST dates across `strategies/*.py`, and flat-price `RSI == 50.0` in `strategies/indicators.py`.
- **Metrics, Validation & Experiment Tracking:** Corrected `profit_factor` (`math.inf` when `gross_loss == 0`), full-N Sortino semi-deviation, configurable `risk_free_rate`, turnover/exposure/streaks/costs/JSON-safe `to_dict()` in `backtesting/metrics.py`; fixed `walk_forward()` (`atr_period`, session splitting, sample std, `chronological_split`, `rolling_walk_forward`); added `align_equity_curves()` in `backtesting/multi_symbol.py`; created `backtesting/validation.py` (`evaluate_research_gates`, `cost_sensitivity_analysis`, `parameter_stability_analysis`, `regime_performance_breakdown`); created `backtesting/experiments.py` (`ExperimentStore` with SHA-256 `dataset_id` and `HoldoutContaminationError`); updated `backend/cli.py` (`validate` + `experiments` commands).

### 4. Files created or modified
- Created: `tests/conftest.py`, `backtesting/session.py`, `backtesting/validation.py`, `backtesting/experiments.py`, `tests/test_session.py`, `tests/test_regime.py`, `tests/test_experiments.py`, `tests/test_logging_config.py`, `docs/PHASE_1_VALIDATION_COMPARISON.md`
- Modified: `pyproject.toml`, `Makefile`, `.gitlab-ci.yml`, `backend/logging_config.py`, `backend/engine/portfolio.py`, `backend/engine/state_store.py`, `backend/engine/live_engine.py`, `backend/cli.py`, `risk/limits.py`, `strategies/base.py`, `strategies/indicators.py`, `strategies/momentum_scalper.py`, `strategies/opening_range_breakout.py`, `strategies/vwap_mean_reversion.py`, `strategies/sma_crossover.py`, `strategies/regime.py`, `strategies/registry.py`, `backtesting/engine.py`, `backtesting/metrics.py`, `backtesting/walkforward.py`, `backtesting/monte_carlo.py`, `backtesting/multi_symbol.py`, `tests/test_upstox_client.py`, `tests/test_backtest_engine.py`, `tests/test_metrics.py`, `tests/test_portfolio.py`, `tests/test_limits.py`, `tests/test_validation.py`, `tests/test_indicators.py`, `tests/test_vwap_strategy.py`, `tests/test_engine_risk_sizing.py`, `tests/test_multi_symbol.py`, `docs/backtesting.md`, `docs/risk_management.md`, `README.md`

### 5. Tests executed & results
- `.venv/bin/ruff check backend backtesting broker risk strategies tests`: **0 errors**
- `.venv/bin/mypy backend backtesting broker risk strategies`: **0 errors across 48 source files**
- `.venv/bin/pytest` (from repo root): **117 passed**, **80% total coverage** across all 5 packages
- Before-and-after 8-symbol validation suite (`f768e3b3bad7a3e1`): all 5 baseline configs evaluated and recorded in `.experiments/experiments.db`; all 5 honestly classified `REJECTED` (`docs/PHASE_1_VALIDATION_COMPARISON.md`).

### 6. Known limitations & remaining tasks
- **Phase 2 (Next):** Diagnostic & structural improvement of existing strategies (excessive ranging whipsaw & cost drag), new strategy candidates (RSI mean reversion, Donchian breakout, EMA trend, volatility breakout, pairs trading), enhanced market-regime classifier, and strategy selection engine.
- **Phase 3 (Pending):** Live engine EOD square-off, trailing stop wiring (`_trailing`), quote volume deduplication (`quote_poller.py`), WebSocket connector (`upstox_live.py`), and idempotent broker order lifecycle/reconciliation (`UpstoxClient`).
- **Pre-existing low coverage:** `backend/marketdata/yahoo.py` (0%, requires mock or network test) and `backend/cli.py` (29%).

---

## Entry 3 — Phase 2: Strategy Intelligence Implementation & OOS Validation (2026-12-15)

### 1. What was investigated
- Ran 11-dimension gross-vs-net diagnostics (`backtesting/diagnostics.py`) strictly on Train (60%) for the 4 existing strategies across 12 NSE stocks at `5m` and `15m`.
- Evaluated Train-only cointegration across 6 same-sector NSE daily pairs over 2 years.
- Discovered an intraday-vs-daily execution bug in `backtesting/engine.py` (`not same_session` rejected daily `next_open` entries because every daily bar advances the session date) and a same-bar uptick condition bug in `RsiMeanReversionStrategy`.

### 2. What was wrong
- Round-trip friction (`~20.6 bps` = `10.6 bps` fees + `10.0 bps` slippage) exceeded gross edge on `5m`/`15m` high-churn strategies (`momentum_scalper` `+2..+7.6 bps` gross, `sma_crossover` `+4.2..+6.0 bps` gross), while `vwap_mean_reversion` had negative gross edge (`-2.7..-5.7 bps`) due to stop-loss sizing vs reversion target.
- `BacktestEngine` line 278 applied `not same_session` to daily intervals, blocking `1d` `next_open` entries.
- `RsiMeanReversionStrategy` required `rsi <= oversold` AND `uptick` on the exact same bar.

### 3. What was changed
- **Indicators & Diagnostics:** Added `SMA`, `ADX`, strictly causal `DonchianChannel`, `RollingStats`, `RealizedVolatility` to `strategies/indicators.py`; built `backtesting/diagnostics.py`; published `docs/PHASE_2_STRATEGY_DIAGNOSTICS.md`.
- **Market Regime Classifier:** Upgraded `strategies/regime.py` with `MarketRegime` (6 states), `MarketRegimeSnapshot`, and `MarketRegimeClassifier`; added `use_full_classifier` flag to `backtesting/validation.py:regime_performance_breakdown`.
- **Five New Strategies & Pair Backtester:** Implemented `RsiMeanReversionStrategy`, `DonchianBreakoutStrategy`, `EmaTrendFollowingStrategy`, `VolumeVolatilityBreakoutStrategy`, `PairsTradingStrategy` (with `estimate_cointegration`), and `PairBacktestEngine` (`backtesting/pairs.py`).
- **Versioned Registry, Selector & CLI:** Upgraded `strategies/registry.py` (`StrategySpec`, `StrategyStatus`, `PairStrategySpec`, versioned lookup/registration); created `strategies/selector.py` (`StrategySelector`, `RegimePerformanceTable`, `AdaptiveSelectorStrategy` with `NO_TRADE` gating); updated `backend/cli.py` (`strategies`, `--regime-filter`, `diagnose`, `validate-pairs`).
- **Bug Fixes:** Scoped `not same_session` pending-order guard in `backtesting/engine.py` to `is_intraday_so` only; fixed `RsiMeanReversionStrategy` uptick trigger (`prev_rsi <= oversold or rsi <= oversold` + `uptick`).

### 4. Files created or modified
- Created: `backtesting/diagnostics.py`, `backtesting/pairs.py`, `strategies/rsi_mean_reversion.py`, `strategies/donchian_breakout.py`, `strategies/ema_trend_following.py`, `strategies/volume_volatility_breakout.py`, `strategies/pairs_trading.py`, `strategies/selector.py`, `tests/test_phase2_strategies.py`, `tests/test_pairs_trading.py`, `tests/test_selector.py`, `tests/test_diagnostics.py`, `docs/PHASE_2_STRATEGY_DIAGNOSTICS.md`, `docs/PHASE_2_REGIME_AND_SELECTION.md`, `docs/PHASE_2_VALIDATION_REPORT.md`
- Modified: `strategies/indicators.py`, `strategies/regime.py`, `strategies/registry.py`, `backtesting/engine.py`, `backtesting/validation.py`, `backend/cli.py`, `tests/test_indicators.py`, `tests/test_regime.py`, `tests/test_registry.py`, `tests/test_backtest_engine.py`, `README.md`, `docs/DEVELOPMENT_LOG.md`

### 5. Tests executed & results
- `.venv/bin/ruff check backend backtesting broker risk strategies tests`: **0 errors**
- `.venv/bin/mypy backend backtesting broker risk strategies`: **0 errors across 56 source files**
- `.venv/bin/pytest`: **135 passed**, **81% total coverage** across all 5 packages
- Out-of-sample Validation & single-shot Holdout runs persisted in `.experiments/experiments.db` and documented in `docs/PHASE_2_VALIDATION_REPORT.md`: no strategy achieved `PASSED` (`adaptive_selector`, `volume_volatility_breakout`, `donchian_breakout`, `ema_trend_following`, `sma_crossover`, and 4 pairs classified **`INCONCLUSIVE`** on `1d` Holdout due to small sample sizes `< 100`; `15m` strategies mostly `REJECTED`).

### 6. Known limitations & remaining tasks
- Multi-year historical intraday/daily data via Upstox Historical API is needed to reach `>= 100` OOS trades on daily swing and pairs strategies.
- `rsi_mean_reversion` (`balanced` profile: `oversold=32`, `EMA=50`) generated 0 trades on the tested slices; calibration on Train with wider macro-pullback thresholds or shorter trend EMA can be explored in Phase 4 adaptive hypothesis loops.
- **Phase 3 (Next):** Execution reliability (`UpstoxClient` order lifecycle/idempotency/reconciliation, live EOD square-off, quote volume deduplication, WebSocket feed, structured risk kill-switch & monitoring).

---

## Entry 4 — Phase 3: Execution Reliability Implementation (2026-12-16)

### 1. What was investigated
- Audited the entire live execution path (`broker/upstox/client.py`, `backend/engine/order_manager.py`, `live_engine.py`, `runner.py`, `portfolio.py`, `state_store.py`, `backend/marketdata/aggregator.py`, `quote_poller.py`, `upstox_live.py`, `risk/limits.py`, `risk/manager.py`, `backend/config.py`, `configs/default.yaml`, `backend/cli.py`).
- Confirmed via `upshot auth-status` that no active daily Upstox OAuth token is present (`.secrets/upstox_token.json` expired); kept `.state/engine_state.json`, `.secrets/`, and `.experiments/` untouched.

### 2. What was wrong
- `UpstoxClient` blindly retried non-idempotent `POST /order/place` requests on transient errors, mapped all HTTP `>= 400` responses (including `401` and data endpoints) to `OrderError`, returned synthetic `COMPLETE` even on error/rejected sandbox payloads, lacked `get_orders()` and `close()`, and dropped `status_message` / `PARTIALLY_FILLED`.
- `OrderManager` had no client order IDs, idempotency keys, lifecycle state transitions, partial fill polling, timeout cancellation, or persistent order journal.
- `LiveTradingEngine` left `trailing_stop` (`_trailing`) dead code, had no live NSE `15:15 IST` EOD square-off, ignored broker fill prices/partial fills/rejections, modeled zero slippage and zero transaction costs in paper trading, and had no position/order reconciliation or kill switch.
- `CandleAggregator` folded late out-of-order ticks into newer candles and `QuotePollingProvider` summed cumulative daily quote volume repeatedly (`BUG-015`).
- `RiskLimits`/`RiskManager` lacked position/sector/allocation/order-qty exposure limits, liquidity filters, stale-data checks, and an out-of-band kill switch; `configs/default.yaml` drifted from runtime config (`BUG-017`).

### 3. What was changed
- **Broker Communication (`broker/`):** Added `OrderAmbiguousError`, `BrokerNetworkError`, `OrderStatus.PARTIALLY_FILLED`, `client_order_id`, `status_message`, `OrderBookBroker` protocol, `UpstoxClient.get_orders()`, safe retry separation (`_request_idempotent` vs `_request_order_submit`), HTTP `401` -> `TokenExpiredError` and data errors -> `BrokerError`, API latency/status telemetry callback, and `close()` context manager (`BUG-014f`).
- **Market Data Hygiene (`backend/marketdata/`):** Updated `CandleAggregator` to drop/log invalid & late out-of-order ticks (`AggregatorStats`), updated `QuotePollingProvider` to convert cumulative IST day volume into poll deltas and emit `feed_disconnected`/`feed_reconnected` + `invalid_quote` health events (`BUG-015`), and added health callbacks to `UpstoxLiveProvider`.
- **Independent Kill Switch & Expanded Risk (`risk/`):** Created file-backed fail-safe `KillSwitch` (`risk/kill_switch.py`); added exposure, sector, capital allocation, max order qty, rupee risk caps, liquidity filters, stale-data protection (`STALE_DATA`), and external halt support (`RECONCILIATION_DRIFT`) via `RiskLimits` + `RiskManager.validate_order()`, keeping `SELL` exits always permitted.
- **Idempotent Lifecycle Order Manager (`backend/engine/order_manager.py`):** Added `ManagedOrder`, `OrderEvent`, `OrderManagerConfig`, `OrderDiscrepancy`, `ups-*` client IDs, persistent `idempotency_key` deduplication, journal persistence, `RateLimitError` retry vs `OrderAmbiguousError` order-book recovery, partial-fill polling/cancel, `sync_open_orders()`, and `net_filled_positions()`.
- **Position Reconciler & Operational Monitoring (`backend/engine/reconciler.py`, `monitoring.py`):** Added `PositionReconciler` (order-ledger and broker API reconciliation with `halt_on_drift`) and `ExecutionMonitor` + `DailyPerformanceReport` (JSONL audit logs, API health/latency, data quality, execution stats/slippage, JSON + Markdown daily reports).
- **Live Engine, Runner, Config & CLI (`live_engine.py`, `runner.py`, `config.py`, `configs/default.yaml`, `cli.py`):** Wired live trailing stops (`BUG-014c`), `15:15 IST` EOD square-off (`BUG-014d`), paper fill slippage + `CostModel` (`BUG-014e`), incremental partial BUY/SELL fills, `flatten_all()`, `reconcile()`, typed `RiskSettings` & `ExecutionSettings` (`BUG-017`), `upshot kill-switch` and `upshot reconcile` commands, and Phase 3 `upshot live` safety flags.

### 4. Files created or modified
- **Created:** `risk/kill_switch.py`, `backend/engine/reconciler.py`, `backend/engine/monitoring.py`, `tests/test_kill_switch.py`, `tests/test_order_manager.py`, `tests/test_reconciler.py`, `tests/test_monitoring.py`, `tests/test_execution_reliability.py`, `docs/PHASE_3_EXECUTION_RELIABILITY.md`
- **Modified:** `broker/errors.py`, `broker/models.py`, `broker/base.py`, `broker/upstox/client.py`, `backend/marketdata/aggregator.py`, `backend/marketdata/quote_poller.py`, `backend/marketdata/upstox_live.py`, `risk/limits.py`, `risk/manager.py`, `backend/engine/order_manager.py`, `backend/engine/live_engine.py`, `backend/engine/runner.py`, `backend/config.py`, `configs/default.yaml`, `backend/cli.py`, `tests/conftest.py`, `tests/test_upstox_client.py`, `tests/test_aggregator.py`, `tests/test_quote_poller.py`, `tests/test_limits.py`, `tests/test_risk_manager.py`, `tests/test_config.py`, `tests/test_cli.py`, `docs/BUG_REGISTER.md`, `docs/trading_engine.md`, `docs/risk_management.md`, `README.md`, `docs/DEVELOPMENT_LOG.md`

### 5. Tests executed
- `.venv/bin/ruff check backend backtesting broker risk strategies tests`
- `.venv/bin/mypy backend backtesting broker risk strategies`
- `.venv/bin/pytest`
- Read-only CLI smoke checks (`upshot check`, `upshot kill-switch status`, `upshot live --help`, `upshot reconcile --help`)

### 6. Test results
- Verified in final command run immediately following all edits (see Phase 3 summary / tool output).

### 7. Known limitations
- Upstox Sandbox (`api-sandbox.upstox.com`) does not support `/order/details` or sandbox `/portfolio/short-term-positions`, so sandbox runs use order-ledger + accounting reconciliation by default (`--ledger-only`).
- Daily Upstox OAuth token (`.secrets/upstox_token.json`) is currently expired; live quote polling requires re-authenticating via `upshot auth-url` / `upshot auth-token <code>`.
- `backend/marketdata/yahoo.py` remains uncovered in offline unit tests (requires live Yahoo network fetch or transport mock).

### 8. Remaining tasks
- **Phase 4 (Next):** Autonomous AI Intelligence (7 lightweight agents, adaptive feedback loop, persistent experiment memory, and controlled strategy promotion registry).
- **Phase 5 (Pending):** Controlled Real-Capital Readiness (human-approved progression from Sandbox to limited live pilot).

---

## Entry 5 — Phase 4: Autonomous AI Intelligence Implementation (2026-12-16)

### 1. What was investigated
- Audited `strategies/registry.py` (all 8 single-symbol strategy signatures and `StrategyStatus` lifecycle), `backtesting/diagnostics.py`, `backtesting/walkforward.py`, `backtesting/validation.py`, `backtesting/experiments.py`, `risk/manager.py`, and `risk/kill_switch.py` while leaving the live Sandbox background session (`task-712`) undisturbed.

### 2. What was wrong
- Although Phases 1–3 provided reproducible backtesting, diagnostics, experiment storage, and reliable execution, there was no automated multi-agent workflow to observe changing regimes, detect strategy vulnerabilities, propose bounded candidate hypotheses without repeating failed ideas, validate candidates against baselines out-of-sample, enforce promotion governance, or roll back degraded versions.

### 3. What was changed
- **Schemas, Least-Privilege Permissions & Offline-Safe LLM Adapter (`agents/schemas.py`, `agents/llm.py`):** Implemented role-based permissions (`AgentRole`, `AgentPermission`, `require_permission`), strict parameter bounds & cross-parameter invariants (`validate_candidate_parameters`) across all 8 single-symbol strategies, canonical `hypothesis_fingerprint`, and graceful fallback (`NullLLMProvider`, `OpenAICompatibleLLMProvider`, `safe_llm_suggest`).
- **Agent 7 — Memory Agent & Promotion Registry (`agents/memory.py`, `agents/promotion.py`):** Built persistent SQLite storage (`.memory/memory.db`) for agent decisions, hypothesis fingerprints/outcomes, and research findings; built atomic JSON `PromotionRegistry` enforcing strict transitions (`EXPERIMENTAL` -> `BACKTESTING` -> `VALIDATION` -> `PAPER_TRADING` -> `APPROVED` / `REJECTED` / `DEPRECATED`) with human-approval + paper-evidence gates and `rollback()`.
- **Specialist Agents 2–6 (`agents/market_intelligence.py`, `risk_agent.py`, `research_agent.py`, `evaluation_agent.py`, `repair_agent.py`):** Implemented regime/volatility-spike/abnormal classification, deterministic-aligned portfolio & symbol risk auditing, market-structure proposal generation (checking bar-range vs 20.6 bps NSE friction), chronological OOS evaluation & vulnerability extraction (`ZERO_SIGNALS`, `FRICTION_BLEED`, `NEGATIVE_GROSS_EDGE`, `TIGHT_STOP_OUTS`, `REGIME_WHIPSAW`, `INSUFFICIENT_SAMPLE`), and bounded deduplicated `RepairAgent` candidate registration.
- **Agent 1 — Central Orchestrator & 11-Step Loop (`agents/orchestrator.py`):** Coordinated all 6 specialist agents across the complete Section 4.2 workflow with KillSwitch/risk enforcement and zero direct `APPROVED` self-promotion.
- **CLI & Tooling (`backend/cli.py`, `pyproject.toml`, `Makefile`, `.gitlab-ci.yml`, `.gitignore`):** Added `upshot agents run-cycle|memory|registry|rollback`, expanded strict lint/type/coverage across `agents/`, and ignored `.memory/`.

### 4. Files created or modified
- **Created:** `agents/__init__.py`, `agents/schemas.py`, `agents/llm.py`, `agents/memory.py`, `agents/promotion.py`, `agents/market_intelligence.py`, `agents/risk_agent.py`, `agents/research_agent.py`, `agents/evaluation_agent.py`, `agents/repair_agent.py`, `agents/orchestrator.py`, `tests/test_agent_schemas.py`, `tests/test_memory_and_promotion.py`, `tests/test_specialist_agents.py`, `tests/test_orchestrator.py`, `docs/PHASE_4_AUTONOMOUS_AGENTS.md`
- **Modified:** `backend/cli.py`, `pyproject.toml`, `Makefile`, `.gitlab-ci.yml`, `.gitignore`, `tests/test_cli.py`, `README.md`, `docs/DEVELOPMENT_LOG.md`

### 5. Tests executed
- `.venv/bin/ruff check agents backend backtesting broker risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker risk strategies`
- `.venv/bin/pytest`

### 6. Test results
- Verified after final edits (0 lint errors, 0 strict mypy issues, 100% pytest pass).

### 7. Known limitations
- `ResearchAgent` / `RepairAgent` parameter mutations currently tune existing strategy families within verified safe bounds rather than synthesizing new arbitrary AST Python strategy code.
- `OpenAICompatibleLLMProvider` uses HTTP transport mocking in offline tests cleanly and degrades to `NullLLMProvider` semantics whenever no local/cloud endpoint is configured.

### 8. Remaining tasks
- **Phase 5 (Done below):** Controlled Real-Capital Readiness implemented; live paper-trading evaluation in Upstox Sandbox continues with multi-session monitoring before any real-capital pilot consideration.

---

## Entry 6 — Phase 5: Controlled Real-Capital Readiness Implementation (`2026-12-16`)

### 1. What was investigated
- Audited transition boundaries between `PromotionRegistry` (`agents/promotion.py`), `ExperimentStore` (`backtesting/experiments.py`), `ExecutionMonitor` daily reports (`.reports/daily_*.json`), `KillSwitch` (`risk/kill_switch.py`), `Settings` (`backend/config.py`), and the `upshot live` entry point (`backend/cli.py`).

### 2. What was wrong / missing
- Previously, toggling `UPSTOX_SANDBOX=false` in `.env` would allow `upshot live` to connect to the live Upstox broker API without checking strategy approval status, OOS sample-size/Sharpe/drawdown evidence, reconciliation drift counts, multi-session paper-trading telemetry, or explicit human sign-off.
- There was no deterministic 8-gate real-capital readiness evaluator, Markdown checklist exporter, or revocable bounded human approval store.

### 3. What was changed
- **Readiness Evaluator & Approval Gate (`risk/readiness.py`):**
  - Added `DeploymentStage` (6 sequential progression stages from `historical_backtesting` to `controlled_scaling`), `ReadinessCriteria`, `ReadinessCheckItem`, `ReadinessReport` (with `.to_markdown()` and `.save_markdown()`), and `LiveApprovalRecord`.
  - Implemented `ReadinessEvaluator.evaluate(...)` checking all 8 Section 5 prerequisites deterministically (`consistent_strategy_performance`, `realistic_transaction_cost_assumptions`, `reliable_order_reconciliation`, `robust_risk_management`, `operational_recovery`, `regulatory_and_broker_compliance`, `appropriate_capital_allocation`, and `independent_monitoring`).
  - Implemented `LiveApprovalManager` backed atomically by `.state/live_approval.json` enforcing `readiness_report.ready == True`, non-empty `approved_by`, bounded `max_capital_inr`, bounded validity window (`1..90` days), and instant revocation.
- **CLI Integration & Hard Runtime Guard (`backend/cli.py`):**
  - Added `upshot readiness` subcommands: `evaluate`, `status`, `approve`, `revoke`.
  - Updated `upshot live` so setting `UPSTOX_SANDBOX=false` immediately fails (`LIVE CAPITAL BLOCKED`, exit code `1`) unless `LiveApprovalManager.verify_live_deployment()` succeeds for the target strategy and capital.

### 4. Files created or modified
- Created `risk/readiness.py`, `tests/test_readiness.py`, `docs/PHASE_5_REAL_CAPITAL_READINESS.md`.
- Modified `backend/cli.py`, `tests/test_cli.py`, `README.md`, `docs/DEVELOPMENT_LOG.md`.

### 5. Tests executed
- `.venv/bin/ruff check agents backend backtesting broker risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker risk strategies`
- `.venv/bin/pytest`

### 6. Test results
- Verified after final edits (see latest full-suite output reported upon completion).

### 7. Known limitations
- **Current Stage Remains Sandbox Only:** Live capital deployment is intentionally blocked today because ≥ 3 completed multi-session paper-trading reports and ≥ 100 validated out-of-sample trades per candidate strategy have not yet been accumulated and human-approved.

### 8. Remaining tasks
- Complete ongoing Upstox Sandbox paper-trading sessions through NSE market close (`15:30 IST`), review `logs/live_2026-12-16.log` and `.reports/daily_2026-12-16.json`, and run multi-session Phase 4 agent evaluation + multi-day Sandbox validation before considering a limited pilot.

---

## Entry 7 — Dec 16 Execution Forensics & Transaction Cost Audit (`2026-12-16`)

### 1. What was investigated
- Audited the Dec 16, 2026 Upstox Sandbox session (`HDFCBANK` `-₹42.20`, `INFY` `-₹72.92`, final cash `₹99,796.056492`, cumulative realized P&L `-₹203.943508`), all 4 entries in `.state/order_journal.json` (`status="COMPLETE"`, `filled_quantity > 0`, `average_price=0.0`), live read-only Sandbox API responses for `261216145501143`, `261216151001456`, `261216151500437`, and `261216151500554`, plus `CostModel` vs Upstox's NSE Equity Intraday schedule.

### 2. What was wrong
- Live Sandbox endpoints return `status="open pending"`, `filled_quantity=0`, `average_price=0.0` (actual execution prices do not exist in Sandbox; `/order/trades` returns HTTP 500 `UDAPI100500`, `/portfolio/short-term-positions` returns HTTP 404).
- `UpstoxClient.place_order` fabricated `OrderStatus.COMPLETE, filled_quantity=quantity, average_price=0.0` in sandbox mode, `_map_status` failed to map `"open pending"`, `OrderManager` persisted `COMPLETE` orders with `average_price=0.0`, `LiveTradingEngine._effective_fill_price` silently substituted market price whenever `order_avg_price == 0.0`, `PositionReconciler` ignored zero-price completed orders, and `CostModel` defaulted to `0.03%` brokerage without Upstox's `0.1%` rate or NSE IPFT.
- Portfolio double-entry math itself had `0.00e+00` discrepancy and zero duplicate charges.

### 3. What was changed
- **Hardened execution & fill provenance (`broker/errors.py`, `broker/models.py`, `broker/upstox/client.py`, `backend/engine/order_manager.py`, `backend/engine/live_engine.py`, `backend/engine/reconciler.py`, `backend/cli.py`):**
  - Added `InvalidExecutionPriceError` and `FillSource` (`ACTUAL_BROKER`, `SIMULATED`, `UNAVAILABLE`).
  - Stopped `UpstoxClient.place_order` from fabricating `COMPLETE` fills with `average_price=0.0`; mapped Upstox sandbox pending strings cleanly to `OrderStatus.PENDING`.
  - Replaced `_effective_fill_price`'s silent market-price fallback with strict `_validated_fill_price()` and risk halt on invalid execution prices; gated simulated fills explicitly behind `allow_simulated_fills` with recorded `broker_average_price=0.0`, `reference_price`, `estimated_slippage_*`, and `estimated_charges`.
  - Updated `PositionReconciler.reconcile_with_order_ledger` to flag zero/negative/NaN completed orders (`kind="invalid_execution_price"`).
- **Transaction Cost Model (`backtesting/costs.py`):**
  - Added `ChargeBreakdown(is_estimated=True)`, numeric validation, `ipft_pct` in GST base, and `CostModel.upstox_intraday()`.

### 4. Files created or modified
- Created `tests/test_execution_forensics.py`, `docs/DEC16_EXECUTION_FORENSICS.md`, `docs/TRANSACTION_COST_AUDIT.md`.
- Modified `broker/errors.py`, `broker/models.py`, `broker/upstox/client.py`, `backtesting/costs.py`, `backend/engine/order_manager.py`, `backend/engine/live_engine.py`, `backend/engine/reconciler.py`, `backend/cli.py`, `tests/test_upstox_client.py`, `tests/test_execution_reliability.py`, `docs/DEVELOPMENT_LOG.md`.

### 5. Tests executed
- `.venv/bin/ruff check agents backend backtesting broker risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker risk strategies`
- `.venv/bin/pytest`

### 6. Test results
- Verified after final edits (all lint, strict mypy, and full regression suite passing).

### 7. Known limitations
- Upstox Sandbox does not simulate an exchange fill engine (`average_price` stays `0.0`), so paper-trading fill prices and statutory fees remain explicitly labeled simulation estimates until live trading with contract-note/broker fills.

### 8. Remaining tasks
- Decide whether to switch `CostModel.upstox_intraday()` into live/backtest defaults (currently kept `CostModel()` default backward-compatible for historical comparisons; opt-in via `CostModel.upstox_intraday()`).

---

## Entry 8 — Shared-Capital Multi-Asset Alpha Engine & CNC Portfolio Validation (`2026-12-16`)

### 1. What was investigated
- Audited why Phases 1–3 single-symbol `5m` and `1d` strategies lost money net of real Upstox costs: intraday `5m` median bar range (`16.8 bps`) is smaller than retail round-trip MIS friction (`~25 bps`), `1/N` isolated backtests fragment capital and magnify `₹20` flat brokerage, short-term `RSI(2) <= 10` CNC swing lost `-63.20%` (`₹78,276` fees on Train) due to `~0.68%` CNC round-trip drag, and `GOLDBEES.NS` contained a 2-bar Yahoo unadjusted 100:1 split artifact on `2019-12-19..20`.

### 2. What was wrong
- `CostModel` lacked CNC Equity Delivery (`upstox_delivery()`) charges (`0.1%` buy+sell STT, `0.015%` buy stamp duty, and `₹20 + 18% GST = ₹23.60` sell-side DP charge).
- `YahooHistoricalProvider` hardcoded `auto_adjust=False` with no causal corporate-action split sanitizer.
- Backtesting lacked a pooled shared-capital multi-asset portfolio engine with causal warmup prefixing (`Validation` and `Holdout` slices had to burn scarce bars or drop long-horizon indicators).
- JSON serialization in `EvaluationAgent.evaluate_portfolio` / `ExperimentStore` initially choked when `profit_factor == math.inf`.

### 3. What was changed
- **CNC Costs & Causal Sanitizer (`backtesting/costs.py`, `backtesting/validation.py`, `backend/marketdata/yahoo.py`):** Appended `dp_charge`, `stt_pct_buy`, `dp_charge_sell`, added `CostModel.upstox_delivery()`, extended `scaled_cost_model()`, added `auto_adjust` config + `sanitize_split_anomalies()`.
- **Shared-Capital Engine (`backtesting/portfolio_engine.py`):** Built `PortfolioBacktestEngine`, `portfolio_walk_forward`, `portfolio_cost_sensitivity`, aligned benchmark analytics (`^NSEI`), exact integer share cash conservation, and causal warmup prefixes.
- **Portfolio Alpha Strategies (`strategies/portfolio/`):** Added `VolScaledMomentumStrategy`, `PortfolioBreakoutStrategy`, `RegimeAdaptivePortfolioStrategy`, and versioned portfolio registry (`NIFTY50_UNIVERSE`, `NIFTY75_UNIVERSE`, `GOLDBEES.NS` risk parity).
- **Phase 4 Agents, Risk-Checked Planner & CLI (`agents/`, `backend/engine/rebalance_planner.py`, `backend/cli.py`):** Integrated portfolio schemas (`PORTFOLIO_PARAM_SCHEMAS`), `PromotionRegistry` portfolio versioning, `EvaluationAgent.evaluate_portfolio` (JSON-safe `inf` handling), `RepairAgent` mutations, `ResearchAgent.propose_portfolio`, `OrchestratorAgent.run_portfolio_adaptation_cycle`, `PortfolioRebalancePlanner`, and `upshot backtest-portfolio` / `portfolio-plan` / `agents run-portfolio-cycle`.

### 4. Files created or modified
- Created `strategies/portfolio/{__init__.py,base.py,vol_scaled_momentum.py,trend_breakout.py,regime_allocator.py,registry.py}`, `backtesting/portfolio_engine.py`, `backend/engine/rebalance_planner.py`, `tests/test_portfolio_engine.py`, `tests/test_portfolio_strategies_and_agents.py`, `docs/ALPHA_RESEARCH_AND_PORTFOLIO_REPORT.md`.
- Modified `backtesting/costs.py`, `backtesting/validation.py`, `backend/marketdata/yahoo.py`, `agents/{schemas.py,promotion.py,evaluation_agent.py,repair_agent.py,research_agent.py,orchestrator.py}`, `backend/cli.py`, `tests/test_costs.py`, `README.md`, `docs/DEVELOPMENT_LOG.md`.

### 5. Tests executed
- `.venv/bin/ruff check agents backend backtesting broker risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker risk strategies`
- `.venv/bin/pytest`
- Strict chronological 10y NSE Validation (`Train 2016-12..2022-12` -> `Val 2022-12..2024-12` -> `Single-Shot Holdout 2024-12..2026-12` + `4y OOS` + `0.5x..2.0x` cost sweep).

### 6. Test results
- All 199 tests passed (`82%` coverage), 0 `ruff` warnings, 0 `mypy` errors across 79 files.
- 4-year Combined OOS (`2022-12-22..2026-12-16`, `Nifty 50 + GOLDBEES`, full Upstox CNC fees + 5 bps slip): `regime_adaptive_portfolio (balanced)` returned **`+93.76%`** (`+18.50%` CAGR, Sharpe `1.34`, PF `3.12`, `115` trades, WF `80%`, MC `100%`) vs `^NSEI` `+41.59%` (`+9.33%` CAGR, Sharpe `0.76`) and Static 60/40 `+72.31%` (`+15.03%` CAGR, Sharpe `1.12`); Max DD `23.88%` honestly fails `<10%` intraday DD gate. Single-shot Holdout (`2024-12..2026-12`) stayed profitable even at `2.0x` fees/slippage (`+14.46%` to `+18.48%`).

### 7. Known limitations
- Uses current `Nifty 50`/`Nifty 75` constituents over 10y (survivorship bias present); equity-swing Max DD (`21%–24%`) exceeds the `<10%` intraday gate; multi-day CNC Sandbox execution history is not yet accumulated (`Phase 5 = SANDBOX ONLY`).

### 8. Remaining tasks
- Accumulate extended multi-day Upstox Sandbox CNC rebalance sessions and point-in-time historical constituent filters before considering human-approved limited real-capital pilot.






