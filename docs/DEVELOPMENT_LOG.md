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

---

## Entry 9 — Phase 0 Master Repository & Architecture Audit (`2026-12-17`)

### 1. What was investigated
- Conducted a non-destructive end-to-end audit of the entire codebase (`26,370` source lines across `agents/`, `backend/`, `backtesting/`, `broker/`, `risk/`, `strategies/`, `ml/`, `database/`, `configs/`, `tests/`), local environment (`arm64`, `8.0 GB` RAM, Python `3.11.15`, installed pip dependencies), live Dec 17 CNC sandbox runner (`task-1584`, `portfolio_live_2026-12-17.log`, `.state/portfolio_state.json`, `.state/portfolio_order_journal.json`), and historical Dec 16 state (`.state/engine_state.json`).
- Evaluated feasible lightweight CPU/pretrained ML architectures (`scikit-learn`, `LightGBM`, `XGBoost`, `CatBoost`, `hmmlearn`/`ruptures`, `Chronos-Bolt`, `TimesFM`, `TabPFN`) specifically under the 8.0 GB unified-memory MacBook constraint.

### 2. What was confirmed
- Core deterministic foundations (leak-free backtesters, Upstox MIS/CNC cost schedules, `OrderManager` idempotency + zero-price fill validation, `Portfolio` double-entry accounting reconciling to `diff=0.000000` on Dec 17, `KillSwitch`, `LiveApprovalManager`, and `backend/dashboard` live UI) are solid and should be retained.
- All 76 `NIFTY75_UNIVERSE` equities + `GOLDBEES.NS` (`77` tokens) map cleanly to verified Upstox `NSE_EQ|<ISIN>` keys; `NIFTY50_UNIVERSE` contains 47 symbols (missing 3 due to 10y data depth; survivorship bias disclosed).
- Three major architectural gaps prevent autonomous quantitative intelligence today: (1) disconnected subsystems (intraday vs CNC vs CLI-only batch Phase-4 agents), (2) CNC planner/runner risk bypass (`CRIT-001..003`: no `validate_order()` or `sector_map`, resulting in 54.2% banking concentration on Dec 17; `eval_bar_index=0` restart bug; zero intraday kill-switch/reconciler checks in `monitor_portfolio_session`), and (3) zero continuous `asyncio` event loops, zero `ml/` models or calibration packages installed, and no persistent `PositionThesis` / pre-outcome prediction attribution loop.

### 3. Documentation Deliverables Created (Zero Code Changes)
- `docs/MASTER_ARCHITECTURE_AUDIT.md`
- `docs/EXISTING_CAPABILITIES.md`
- `docs/ARCHITECTURAL_GAPS.md`
- `docs/CRITICAL_BUG_REGISTER.md` (`CRIT-001` through `CRIT-014`)
- `docs/TRANSFORMATION_ROADMAP.md` (Phases 1–7)
- `docs/DEVELOPMENT_LOG.md` (this entry)

---

## Entry 10 — Phase 1 Reliable Quantitative Foundation (`2026-12-17`)

### 1. What was implemented
- **Risk & Sector Integrity (`CRIT-001`, `CRIT-008`):** Added full 77-token `NSE_SYMBOL_TO_SECTOR` + `UPSTOX_TOKEN_TO_NSE_SYMBOL` + `resolve_nse_symbol` + `resolve_sector` in `strategies/portfolio/base.py`; hardened `RiskManager.validate_order()` (`NaN`/zero price guard, `max_open_positions` check, `max_order_quantity` clamp on SELL while keeping protective SELL exits unblocked); made `RiskManager.validate_order()` mandatory on every BUY & SELL leg in both `PortfolioRebalancePlanner` and `execute_rebalance_plan()`; added `token_normalizer` to `PositionReconciler` so Yahoo-keyed CNC portfolios reconcile cleanly against Upstox-ISIN-keyed `OrderManager` journals.
- **Data Provenance, Batching & Freshness (`CRIT-005`, `CRIT-006`, `CRIT-009`):** Built `backend/marketdata/hub.py` (`DataTier`, `ValidatedQuote`, `QuoteBatchResult`, `MarketDataHub`, `LiveMarketDataHub`) using chunked batched `broker.get_quotes()` (50 tokens/request), extracting real `yfinance` `1m` timestamps, and strictly rejecting stale/missing/`NaN`/zero prices from executable `valid_marks`. Added `UniverseMetadata` / `get_universe_metadata()` explicitly disclosing actual constituent counts (`47/50`) and survivorship bias.
- **Restart Persistence, Decision Idempotency, Reallocation & Protective Live Monitoring (`CRIT-002`, `CRIT-003`, `CRIT-004`, `CRIT-010`):** Added atomic `PortfolioMetadataStore` (`.state/portfolio_meta.json`) + `compute_effective_eval_bar_index()` so mid-cycle restarts do not trigger unintended full rebalances; upgraded idempotency keys to `cnc-{date}-{plan_id}-{sym}-{side}`; implemented risk-compliant cash reallocation for stranded `zero_integer_qty` budgets; integrated `KillSwitch` flatten, trailing/fixed protective stops, crash-regime/drawdown exits, and periodic ledger reconciliation into `monitor_portfolio_session()`.
- **Phase 2+ Foundation Contracts:** Implemented 25-field `TradeDecisionRecord`, `DecisionAction`, `EventEnvelope`, `EventBus` & `KnowledgeStore` protocols (`agents/contracts.py`), WAL-mode `SQLiteKnowledgeStore` (`database/store.py`), and atomic `ModelRegistry` (`ml/registry.py`).

### 2. Files created or modified
- Created: `backend/marketdata/hub.py`, `agents/contracts.py`, `database/store.py`, `ml/registry.py`, `tests/test_phase1_foundation.py`.
- Modified: `strategies/portfolio/{base.py,__init__.py}`, `risk/manager.py`, `backend/marketdata/base.py`, `backend/engine/{order_manager.py,reconciler.py,rebalance_planner.py,portfolio_runner.py}`, `backend/cli.py`, `database/__init__.py`, `ml/__init__.py`, `dashboard/README.md`, `docs/{CRITICAL_BUG_REGISTER.md,DEVELOPMENT_LOG.md}`.

### 3. Tests executed & results
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests` -> `All checks passed!`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies` -> `Success: no issues found in 88 source files`
- `.venv/bin/pytest -q` -> **213 passed** (`81%` overall statement coverage; 205 existing tests + 8 new offline Phase 1 regression tests).

### 4. Remaining risks before Phase 2
1. **Unwired WebSocket Streaming (`CRIT-007`):** `UpstoxLiveProvider` still requires a concrete Upstox Market Data v3 WebSocket/protobuf connector for sub-second streaming; Phase 1 polls batched `get_quotes()` with `yfinance_1m_live` fallback when OAuth data token is expired.
2. **Running Pre-Fix Daemon (`task-1584`) & Dec 17 State:** The live process launched at `11:56 IST` continues executing under pre-Phase-1 in-memory code until restarted cleanly next session.
3. **Static Constituents (`CRIT-009`):** `NIFTY50_UNIVERSE` (47/50) and `NIFTY75_UNIVERSE` (76) remain static survivorship-biased lists until point-in-time constituent governance & broader discovery are built in Phase 3.
4. **Separated Intraday vs. CNC Capital Ledgers (`CRIT-008` partial):** Both portfolios reconcile cleanly against their own journals, but a global cross-engine equity lock across `.state/engine_state.json` and `.state/portfolio_state.json` is deferred to Phase 2/5.
5. **Dual Regime Classifiers (`CRIT-011`) & No Live ML (`CRIT-013`):** Intraday vs. CNC macro regime classifiers are not yet unified probabilistically, and Phase 4 CPU models are not yet installed/evaluated.

---

## Entry 11 — Phase 2: Continuous Event-Driven Intelligence Infrastructure & Loops A–B

**Date:** 2026-12-17  
**Scope:** Continuous `asyncio` + SQLite WAL event bus & supervisor, unified DataHub with Upstox v3 binary protobuf WebSocket streaming (Loop A), persistent 7-regime `MarketState` & `ContinuousMarketIntelligenceAgent` (Loop B), read-only dashboard integration, CLI `intelligence-run`, verification suite, and architecture specifications.

### 1. What was implemented
- **Persistent Event Runtime (`backend/runtime/`):** Implemented `EventType` (19 typed events across Loop A, Loop B, and runtime supervision), `EventPriority`, and `build_event()` in `backend/runtime/events.py`; priority-ordered, deduplicating, TTL-enforcing, WAL-recovered `AsyncEventBus` with isolated per-handler timeouts & `DEAD_LETTER`/`AGENT_ERROR` handling in `backend/runtime/bus.py`; and `IntelligenceRuntime` concurrent loop supervisor with exponential backoff restarts and SQLite heartbeats in `backend/runtime/coordinator.py`.
- **SQLite WAL Store Extensions (`database/store.py`):** Preserved `trade_decisions` and added backward-compatible `event_log` status columns (`status`, `attempts`, `last_error`, priority/dedup indexes) plus `market_state_snapshots`, `agent_health`, and `data_source_health` tables.
- **Unified DataHub & Upstox v3 Streaming (`backend/marketdata/`, `backend/runtime/data_loop.py`):** Added pure-Python wire codec `upstox_v3_proto.py` (`FeedResponse`, `Feed`, `LTPC`, `FullFeed`, `MarketFullFeed`, `IndexFullFeed`, `OHLC`), `UpstoxV3WebSocketConnector` (`/v3/feed/market-data-feed/authorize` single-use URI refresh & exponential-backoff reconnect) + timestamp-preserving `_decode` in `upstox_live.py`, `NSE_SECTOR_INDICES` / `DataSourceHealth` / `MarketObservationBundle` / `fetch_historical_ohlcv` / `fetch_live_candles` / `fetch_market_observation` in `hub.py`, and `DataAcquisitionLoop` (Loop A) with optional WS `CandleAggregator.add_tick` streaming and health transition events.
- **Evolving `MarketState` & Loop B Agent (`agents/market_state.py`, `agents/continuous_market_intel.py`):** Implemented 7-regime probabilistic `MarketState` (`PROBABILITY_REGIMES`), benchmark trend, `10d/20d/63d` volatility + CUSUM change-point detector, universe breadth, 10-sector RS & rotation detector, `20d/63d` pairwise + equity-gold correlation breakdown detector, liquidity contraction metrics, EMA-blended softmax regime probabilities, Shannon entropy uncertainty, stateful `MarketHypothesis` lifecycle, and delta event emission (`MARKET_REGIME_CHANGED`, `VOLATILITY_EXPANSION_DETECTED`, `BREADTH_DETERIORATION`, `SECTOR_ROTATION_DETECTED`, `CORRELATION_BREAKDOWN`, `LIQUIDITY_DETERIORATION`, `MARKET_ANOMALY_DETECTED`, `MARKET_OBSERVATION_UPDATED`).
- **Read-Only Dashboard & CLI (`backend/dashboard/`, `backend/cli.py`):** Added `DashboardDataService.get_intelligence()`, `GET /api/intelligence`, read-only UI panel ("Continuous Market Intelligence (Loops A & B)"), `--knowledge-db` dashboard option, and `upshot intelligence-run` CLI command.
- **Safeguards Preserved:** `UPSTOX_SANDBOX=True`, zero autonomous orders in Phase 2, strictly read-only dashboard, no Kafka/Redis/Docker/heavy ML dependencies added, `.state/`, `.env`, `.memory/` preserved untouched.

### 2. Files created or modified
- Created: `agents/market_state.py`, `agents/continuous_market_intel.py`, `backend/runtime/{__init__.py,events.py,bus.py,coordinator.py,data_loop.py}`, `backend/marketdata/upstox_v3_proto.py`, `tests/test_phase2_intelligence.py`, `docs/{PHASE_2_INTELLIGENCE_ARCHITECTURE.md,EVENT_TAXONOMY.md,DATAHUB_SPEC.md,MARKET_STATE_SPEC.md,MARKET_INTELLIGENCE_AGENT.md}`.
- Modified: `database/store.py`, `backend/marketdata/{upstox_live.py,hub.py}`, `backend/dashboard/{server.py,static/index.html}`, `backend/cli.py`, `docs/{CRITICAL_BUG_REGISTER.md,DEVELOPMENT_LOG.md}`.

### 3. Tests, static checks & E2E verification executed
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests` -> `All checks passed!`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies` -> `Success: no issues found in 96 source files`
- `.venv/bin/pytest --no-cov tests/test_phase2_intelligence.py -v` -> **6 passed** (event bus priority/dedup/expiry/isolation/restart recovery, Upstox v3 protobuf roundtrip & WS disconnect/reconnect, unified DataHub freshness/sector/health, Loop B delta taxonomy emission, full concurrent Loops A–B + subscriber + `/api/intelligence` E2E, and multi-bar historical replay).
- `.venv/bin/pytest -q` -> **219 passed** (`82%` overall statement coverage; 213 prior tests + 6 Phase 2 tests).
- Isolated temporary-DB E2E runtime run (`IntelligenceRuntime` + `DataAcquisitionLoop` + `ContinuousMarketIntelligenceAgent` + `DownstreamSubscriberAgent`): `STATE_V1` (`TRENDING_BULL`, `conf=0.937`) transitioned cleanly to `STATE_V2` (`ABNORMAL`, `conf=0.537`, `5` open hypotheses, `13` persisted events across `11` event types), with priority-ordered dispatch to subscriber (`prio=1` anomaly before `prio=2` regime/vol/corr before `prio=5` observation update).

### 4. Remaining scope & Phase 3 readiness
- Phase 3 (Opportunity Discovery Loop C, Stock & Asset Research Agent, Strategy Intelligence / competition across strategies, structured expected-value gating, point-in-time constituent governance) remains cleanly gated for the next phase.
- Cross-ledger capital locking across `.state/engine_state.json` and `.state/portfolio_state.json` and Phase 4 CPU predictive ensembles remain deferred to Phases 4–5 as planned.

---

## Entry 12 — Phase 3: Autonomous Opportunity Discovery, Stock Research & Strategy Intelligence (Shadow Mode)

**Date:** 2026-12-17  
**Scope:** Loop C Opportunity Discovery, Stock Research Agent, Loop D Multi-Strategy Competition & Cross-Challenge Framework, Cost-Adjusted Expected-Value Gating, Event-Triggered Reassessment, Shadow Outcome Evaluation, Read-Only Dashboard `/api/opportunities`, `upshot shadow-run` CLI, Causal OOS Historical Replay & Phase 3 Specifications.

### 1. What was implemented
- **Phase 3 Contracts, Event Extensions & Phase 4 ML Hook (`agents/opportunity_contracts.py`, `backend/runtime/events.py`):** Defined finite-JSON contracts (`OpportunityCandidate`, `StockResearchDossier`, `StrategyHypothesisProposal`, `StrategyChallenge`, `StrategyCompetitionResult`, `ShadowOutcomeRecord`), Phase 4 CPU ML protocol (`PredictiveForecast`, `PredictorProtocol`), and 12 new `EventType` entries spanning Loop C, Stock Research, Loop D, Reassessment, and Shadow Outcomes.
- **Persistent SQLite WAL Tables (`database/store.py`):** Added `opportunity_candidates`, `stock_research_dossiers`, `strategy_competitions`, and `shadow_outcomes` tables with query/persistence methods while preserving all Phase 1–2 data.
- **Shared Quantitative Helpers (`agents/_quant_helpers.py`):** Extracted Wilder RSI, 63d log-price regression $R^2$, 20d efficiency ratio, ATR(14), Wilder ADX proxy, 63d correlation/beta, and exact Upstox CNC delivery round-trip cost + slippage estimator (`CostModel.upstox_delivery()`).
- **Loop C Discovery (`agents/opportunity_discovery.py`):** Implemented `OpportunityDiscoveryAgent` evaluating 11 screening dimensions with explicit false-positive rejections (illiquidity, noisy low-$R^2$/low-efficiency/extreme-vol swings, overextended chasing, portfolio/sector caps, `ABNORMAL`/`OUTAGE`/`SHOCK` regimes, non-MR setups in `CONFIRMED_BEAR`) plus shift-triggered invalidation (`OPPORTUNITY_INVALIDATED`).
- **Stock Research (`agents/stock_research.py`):** Implemented `StockResearchAgent` generating traceable quantitative dossiers, Upstox delivery round-trip fees + dynamic slippage, anomaly flags, explicit invalidation triggers, and single-pass targeted re-verification on `EVIDENCE_REQUESTED`.
- **Loop D Strategy Competition (`agents/strategy_intelligence.py`):** Implemented 5 competing strategies (`momentum_continuation`, `breakout`, `mean_reversion`, `relative_strength`, `vol_adjusted_trend`), cross-strategy challenges (`STRATEGY_CHALLENGE_RAISED`), challenge-collapse withdrawal (`STRATEGY_HYPOTHESIS_WITHDRAWN`), Upstox cost-adjusted EV & risk-reward shadow gating emitting 25-field `TradeDecisionRecord` (`SHADOW_CNC_PROPOSAL`), and live event/price reassessment (`REASSESSMENT_TRIGGERED`).
- **Shadow Evaluator & Causal OOS Replay (`agents/shadow_evaluator.py`):** Implemented `ShadowOutcomeEvaluator`, `summarize_shadow_outcomes()`, and strictly causal bar-by-bar `run_phase3_historical_replay()`.
- **Dashboard & CLI (`backend/dashboard/{server.py,static/index.html}`, `backend/cli.py`):** Extended `/api/intelligence`, added read-only `GET /api/opportunities` and UI panel ("Opportunity Discovery, Stock Research & Strategy Competition (Loops C & D)"), and added `upshot shadow-run`.

### 2. Files created or modified
- Created: `agents/{_quant_helpers.py,opportunity_contracts.py,opportunity_discovery.py,stock_research.py,strategy_intelligence.py,shadow_evaluator.py}`, `tests/test_phase3_intelligence.py`, `docs/{PHASE_3_STRATEGY_INTELLIGENCE.md,OPPORTUNITY_AND_RESEARCH_SPEC.md,STRATEGY_COMPETITION_SPEC.md}`.
- Modified: `backend/runtime/events.py`, `database/store.py`, `backend/dashboard/{server.py,static/index.html}`, `backend/cli.py`, `docs/{EVENT_TAXONOMY.md,CRITICAL_BUG_REGISTER.md,DEVELOPMENT_LOG.md}`.

### 3. Live shadow demo, real NSE OOS replay & test results
- **Live Market Data NSE Shadow Demo (2026-12-17 14:15 IST, isolated temp DB, zero broker orders):** `yfinance_1m_live` `HEALTHY` (`100.0%` fresh), `MarketState=TRENDING_BULL` (`93.7%` conf, Nifty `25633.60`, `+1.61%/21d`). Scanned 8 stocks -> rejected 2 (`ITC.NS` noisy eff=0.04, `RELIANCE.NS` no validated setup `RS=-10.8%`), researched 6 -> 3 risk-reward rejections (`INFY.NS`, `LT.NS`, `TCS.NS` with R:R 0.90–1.00 < 1.20), 3 shadow BUY proposals (`HDFCBANK.NS` `momentum_continuation` `+8.66%` net R:R 2.59; `ICICIBANK.NS` `momentum_continuation` `+6.77%` net R:R 1.86; `SUNPHARMA.NS` `relative_strength` `+7.11%` net R:R 1.60).
- **Real NSE Causal Historical OOS Replay (`2026-05-07` to `2026-10-29`, 10 NSE stocks, 150 warmup / 25 OOS steps):** `432` candidate rejections, `28` discovered, `30` dossiers, `26` competitions (`24` shadow rejections, `2` shadow BUYs + `2` invalidated on reassessment; `1` win `mean_reversion` `+₹453.73`, `1` loss `momentum_continuation` `-₹460.45`; net P&L `-₹6.72`, PF `0.985`, `determinism_sha256="304751cd8f439984"`).
- **Phase 3 Unit & Integration Tests (`tests/test_phase3_intelligence.py`):** **7 passed in 1.35s**.
- **Static Checks & Full Regression Suite:** Verified clean post-edit via `ruff check`, `mypy`, and full `pytest` (`226 passed`).

### 4. Remaining scope before Phase 4
- Phase 3 operates deterministically on statistical baselines strictly in shadow mode (`SHADOW_CNC_PROPOSAL`); lightweight CPU ML forecasting models (`PredictorProtocol`), ensemble calibration, portfolio-level optimization (`Loop F`), and autonomous adaptation (`Loop J`) belong to **Phases 4–6**.
- Static constituent universe survivorship disclosure (`CRIT-009`) remains documented cleanly across CLI & discovery metadata.

---

## Entry 13 — Phase 3.5: Quantitative Validation, Calibration & Edge Verification

**Date:** 2026-12-17  
**Scope:** End-to-end leakage/execution audit, structural defect remediation (`DEFECT-3.5-01` – `DEFECT-3.5-08`), multi-year causal OOS validation engine (`agents/validation_framework.py`), 4.19-year 30-stock NSE empirical study, calibration & rejection counterfactual audits, read-only `/api/validation` dashboard integration, 5 Phase 3.5 reports, and verification suite.

### 1. What was audited, fixed & built
- **Structural Execution & Accounting Fixes (`agents/_quant_helpers.py`, `agents/opportunity_contracts.py`, `agents/strategy_intelligence.py`, `agents/shadow_evaluator.py`):** Separated `target_return_pct` from probability-weighted `expected_gross_return_pct` across all 5 strategies; implemented causal next-bar open fills, multi-bar intermediate traversal, gap-open stop execution, conservative stop-before-target tiebreak, per-trade slippage honoring, non-overlapping symbol guard (`DecisionAction.HOLD`), same-IST-day `series_with_live()` update, and full `PROPOSED -> ACTIVE -> CLOSED / INVALIDATED / EXPIRED` lifecycle + `evidence_snapshot`.
- **Historical Validation & Calibration Framework (`agents/validation_framework.py`):** Built `run_comprehensive_validation()`, `compute_strategy_metrics()`, and `compute_calibration_report()` evaluating collective + 5 independent strategies across rolling windows, regimes, sectors, holding horizons (`5d/10d/20d/30d`), cost multipliers (`0.5x..2.0x`), 2,000-run Monte Carlo CIs, strategy Jaccard overlap & correlation matrices, challenge effectiveness, non-overlapping rejection/WAIT counterfactuals, and Nifty/random baselines.
- **Read-Only Dashboard Extension (`backend/dashboard/{server.py,static/index.html}`):** Added `GET /api/validation` (`DashboardConfig.validation_report_path`) and the "Phase 3.5 Quantitative Validation & Edge Verification" panel.

### 2. Multi-Year Empirical Study & Verification Results
- **4.19-Year Real NSE OOS Study (`2022-10-10` to `2026-12-17`, 30 Nifty 50 stocks, 206 weekly steps -> `.reports/phase3_5_validation.json`):**
  - `6,180` candidate evaluations -> `1,214` dossiers -> `1,030` competitions -> `254` non-overlapping executed shadow BUYs (`102` wins / `152` losses; `82` expired; `0` invalidated).
  - Collective outcomes: `+0.514%` mean gross, **`-0.386%` mean net** (`95% CI [-1.015%, +0.223%]`), PF `0.851`, Sharpe `-0.606`, Max DD `24.40%`, Total Net P&L `-₹11,206.20` (`₹28,889.42` Upstox delivery + slippage costs), MC `P(profit)=13.3%`, trailing Nifty 50 (`+48.77%`, Sharpe `0.825`), Equal-Weight Universe (`+72.08%`), and Random 20d Entries (`+0.378%` net).
  - Challenge effectiveness proved strong (`+0.425%` net on `74` unchallenged BUYs vs. `-0.719%` net on `180` challenged BUYs); heuristic confidence terciles failed monotonicity (`HIGH` earned `-0.483%`, `36.05%` win vs. `MID` `-0.123%`, `45.24%` win).
  - **Determinism verified:** Independent slice reruns matched SHA-256 `5a374b9dbcc881fa` identically; full 5-year hash `3001d03d468a6e56`.
  - **Final Empirical Verdict:** **`B. No reliable evidence of an edge yet.`** (Zero thresholds tuned on OOS data; P0–P2 pre-Phase-4 fixes documented in `docs/PHASE_3_5_RECOMMENDATIONS.md`).
- **Tests & Static Checks:** `tests/test_phase3_5_validation.py` (**5 passed**), full `pytest` (**231 passed**), `ruff check` (`All checks passed!`), `mypy` (`Success: no issues found in 103 source files`).

### 3. Files created or modified
- Created: `agents/validation_framework.py`, `tests/test_phase3_5_validation.py`, `.reports/phase3_5_validation.json`, `docs/{DATA_LEAKAGE_AUDIT.md,PREDICTION_CALIBRATION_REPORT.md,STRATEGY_PERFORMANCE_REPORT.md,PHASE_3_5_VALIDATION_REPORT.md,PHASE_3_5_RECOMMENDATIONS.md}`.
- Modified: `agents/{_quant_helpers.py,opportunity_contracts.py,opportunity_discovery.py,stock_research.py,strategy_intelligence.py,shadow_evaluator.py}`, `backend/dashboard/{server.py,static/index.html}`, `tests/test_phase3_intelligence.py`, `docs/{CRITICAL_BUG_REGISTER.md,DEVELOPMENT_LOG.md}`.

---

## Entry 14 — Phase 3.6: Structural Repair, Decision Quality & Independent Revalidation

**Date:** 2026-12-17  
**Baseline Git Commit Recorded:** `ab75098b69526d9c1aa2783f9d3df4a1ecd6771d` (Phase 3.5 ref hash `3001d03d468a6e56`; frozen dataset hash `2e11d5bd185afb18` `<= 2026-12-16`)  
**Scope:** Immutable baseline preservation, 6-action cross-strategy challenge enforcement, causal entry timing (`WAIT` on chases), 7-substate regime intelligence, CNC trade economics (`₹25k` slots / `30d` holds / causal ATR trailing stops), pure-NumPy probability calibration, strict chronological `TRAIN / VALIDATION / UNTOUCHED HOLDOUT` 6-way ablation harness, read-only dashboard `/api/validation/phase36`, 8 reports, and verification tests.

### 1. What was built
- **Composable Structural Policies & Contracts (`agents/structural_policy.py`, `agents/market_state.py`, `agents/opportunity_contracts.py`):** Added `ChallengePolicyAction`, `StructuralPolicyConfig` presets (`A`–`F`), `ChallengePolicyDecision`, `MarketState.regime_substate` / `trend_persistence` / `sector_dispersion_pct`, dossier entry-timing metrics, competition consensus tracking, and `ShadowOutcomeRecord` trailing-stop fields with 100% backward compatibility.
- **Loops B–D & Shadow Repairs (`agents/continuous_market_intel.py`, `agents/opportunity_discovery.py`, `agents/stock_research.py`, `agents/strategy_intelligence.py`, `agents/shadow_evaluator.py`):** Implemented 7 market substates + reduced EMA inertia (`0.35 -> 0.15`), MR shock-recovery allowance, structured `evaluate_challenge_policy()`, `_check_entry_timing()` modes, RS vs. momentum role differentiation (`0.716 -> 0.281` Jaccard overlap), `₹25k` / `30d` / `2.5x ATR` CNC economics, and strictly next-bar causal ATR trailing stops.
- **Pure-NumPy Calibration (`agents/calibration.py`):** Implemented `PlattCalibrator`, `LogisticProbabilityCalibrator`, `IsotonicCalibrator` (PAVA), `StratRegimeShrinkageCalibrator`, `FrozenProbabilityCalibrator`, and `compute_probability_calibration_metrics()` (`None` Brier on `n=0`).
- **Chronological Split & Ablation Harness (`agents/phase3_6_validation.py`):** Froze `.reports/phase3_6_frozen_dataset.json`, ran `A`–`F` + entry-mode + lot-cost + calibration comparisons across `TRAIN (2022-10..2024-06)`, `VALIDATION (2024-07..2025-06)`, and `UNTOUCHED HOLDOUT (2025-07..2026-12)` (`-> .reports/phase3_6_validation.json`).
- **Read-Only Dashboard & Regression Tests (`backend/dashboard/{server.py,static/index.html}`, `tests/test_phase3_6_structural.py`):** Added `GET /api/validation/phase36`, Phase 3.6 ablation comparison panel, and 6 comprehensive regression tests.

### 2. Key empirical results & Final Decision
- **Determinism verified:** `A_baseline` (`8d659d19884be207`), `F_combined` (`fd9337f246796f5b`).
- **Individual structural impacts (`FULL` / `VAL` / `HOLDOUT`):** `A_baseline` (`255`: `-0.401%`, PF `0.844`, `-₹11,871`) vs. `E_economics_only` (`170`: `+0.274%`, PF `1.139`, `+₹12,468`, Holdout `-0.867%`), `C_entry_only` (`124`: `-0.073%`, MaxDD `10.75%`, Val `-0.775%`), `B_challenge_only` (`186`: `-0.462%`, vetoed RS laggards `-1.045%`), `D_regime_only` (`130`: `-0.646%`, ended 96% `TRENDING_BULL` bias), and `F_combined` (`10`: `+0.348%`, Holdout Brier **`0.2163`** vs baseline `0.3148`).
- **Final Decision:** **`B. Improvements are inconclusive; further research is necessary.`** Zero structural variants delivered statistically significant Holdout gains over Baseline (`p >= 0.25`) or beat random 20d/30d entries (`+1.113%` / `+1.381%`), and honest probability calibration (`~47%–54%`) reduced post-cost `+0.75%`-EV qualifiers to `N = 10` (`1` Holdout). Paused prior to Phase 4.

### 3. Verification
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies`
- `.venv/bin/pytest --no-cov tests/test_phase3_6_structural.py -v`
- `.venv/bin/pytest --no-cov -o console_output_style=classic -r s`

---

## Entry 15 — Phase 3.7: Cross-Sectional Alpha Research & Strategy Hypothesis Redesign

**Date:** 2026-12-17  
**Dataset Fingerprint:** `6f1a5cb787887fc0` ([`.reports/phase3_7_research_dataset.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_7_research_dataset.json)) — `76` Nifty 75 stocks, `^NSEI`, `GOLDBEES.NS`, `9` NSE sector indices, `2,106` daily bars (`2016-12-15 .. 2025-06-30`; Holdout `> 2025-06-30` physically excluded & programmatically enforced)  
**Deterministic Report Hash:** `d0341f08791a2d65` ([`.reports/phase3_7_alpha_research.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_7_alpha_research.json))

### 1. What was built
- **Research Contracts & Frozen Panel (`agents/alpha_research/contracts.py`, `agents/alpha_research/dataset.py`):** Implemented formal hypothesis specifications (`AlphaHypothesisSpec`), regime/horizon/portfolio evidence schemas, strict `<= 2025-06-30` Holdout lockout enforcement, split-boundary forward-return masking (`TRAIN 2018-01..2022-06` vs `VALIDATION 2022-07..2025-06`), causal LOO sector returns, causal 126d market betas, and 4-state causal regimes.
- **12 Alpha Hypotheses + 5 Phase 3 Baselines (`agents/alpha_research/hypotheses.py`):** Implemented strictly causal vectorized scorers covering families A–J (`H01`–`H12`) and existing Phase 3 proxies (`B01`–`B05`).
- **Overlap-Controlled Inference & CNC Cost Simulator (`agents/alpha_research/statistics.py`):** Built vectorized tie-aware `batch_spearman_rows()`, multi-offset non-overlapping IC, Bartlett Newey-West HAC, Benjamini-Hochberg FDR & Holm-Bonferroni controls, vectorized circular block bootstrap, and incremental-turnover `CostModel.upstox_delivery()` simulator (`₹15k`/`₹25k`/`₹50k` sensitivity + sector/market-neutral & L/S views).
- **Factor Independence & Competition Layer (`agents/alpha_research/competition.py`, `agents/alpha_research/engine.py`, `backend/cli.py`):** Built $N_{\text{eff}}$ eigenvalue analysis, pairwise orthogonalization, `ResearchCompetitionEngine` preserving competing explanations & empirical counterfactuals, `classify_hypothesis()` pre-committed gate, and read-only `upshot alpha-research` CLI.
- **Read-Only Dashboard & Tests (`backend/dashboard/{server.py,static/index.html}`, `tests/test_phase3_7_alpha_research.py`):** Added `GET /api/research/phase37`, Phase 3.7 registry/competition UI card, and 7 offline regression tests (Holdout lockout, zero-lookahead shock mutation across all 17 factors, split masking, statistics, incremental CNC cost math, LOO sector neutrality, determinism, CLI, and HTTP 200).

### 2. Key empirical findings
- **Classifications:** `PROMISING: 0` | `INCONCLUSIVE: 2` (`H03_RESID_MOM_CAPM_SEC`, `H07_REL_VOL_PARTICIPATION`) | `REJECTED: 15` (all 5 Phase 3 baselines + 10 candidates).
- **Phase 3 Collinearity & Contrarian Decay:** `B01`–`B05` span only `2.181` effective factors vs `7.296` for `H01`–`H12`; all 4 Phase 3 momentum/breakout baselines (`B01`, `B02`, `B03`, `B05`) were contrarian-negative across both `TRAIN` and `VALIDATION` (`ALL_7.5Y`: `B03 = -0.0295 t=-2.56`, `B02 SecNeut = -0.0324 t=-2.75`).
- **Statistical vs. Economic Gap (`H04`):** `H04_ST_REVERSAL_5D` achieved the strongest cross-sectional predictability in the study (`VAL 5d IC = +0.0350, t = +3.46, BH q = 0.0091`; `7.5Y SecNeut = +0.0321, t = +7.17`, `100%` positive sectors; `Gross = +141.05%` vs `EQW +109.23%`), yet `81.2%` 5-day turnover caused **`25.17%/yr` CNC delivery cost drag**, collapsing Net return to `+15.91%` (`-93.32%` vs EQW).
- **Econometric Intercept Discovery (`H03`):** Including an in-sample intercept `[1, Mkt, SecLOO]` in 126d rolling OLS forced $\sum e_s \equiv 0$, turning `H03` into 10-day market+sector-neutralized reversal (`rho = +0.8116` vs `-ret_10d`, `TRAIN 20d q = 0.0174`, `7.5Y SecNeut = +0.0283 t = +3.33`, strong in `CHOPPY`/`STRESS`/`BEAR`). True zero-intercept / out-of-sample beta residual momentum remains untested for Phase 3.8.
- **Competition Counterfactuals:** `MOM_VS_RESIDUAL` separated Unchallenged vs Challenged `H01` by `+0.418%` (`TRAIN`) and `+1.021%` (`VALIDATION`); `MOM_VS_BREADTH` separated `TRAIN` by `+1.334%` (`p = 0.049`).

### 3. Verification
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies`
- `.venv/bin/pytest --no-cov tests/test_phase3_7_alpha_research.py -v`
- `.venv/bin/pytest --no-cov -o console_output_style=classic -r s`

---

## Entry 16 — Phase 3.8: Alpha Refinement & Execution-Venue Separation Study

**Date:** 2026-12-17  
**Dataset Fingerprint:** `6f1a5cb787887fc0` (`<= 2025-06-30`, Phase 3.6 Final Holdout still strictly locked out)  
**Deterministic Report Hash:** `38babe4150397627` ([`.reports/phase3_8_alpha_refinement.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_8_alpha_refinement.json))

### 1. What was built
- **Phase 3.8 Refinement Engine (`agents/alpha_research/refinement.py`):**
  - Track 1 true drift-preserving residual momentum (`R01` 126d zero-intercept, `R02` prior-window OOS beta, `R03` 252d zero-intercept 12-1m), plus `R04`/`R05` slow-momentum + 5d pullback timing and `R09` 1d reversal intraday control.
  - Track 2 composable incremental-cost CNC overlays (`raw_eqw`, `band_hysteresis` top-40% keep, `band_inv_vol` `[3%, 12%]` cap, `band_inv_vol_breadth_gold` 50% `GOLDBEES` defense with exact switching costs).
  - Track 3 SEBI-compliant venue economics (`CNC_DELIVERY_25K`, `CNC_STATUTORY_FLOOR_100K`, `MIS_INTRADAY_1D_50K` `O[t+1]->C[t+1]`, `NSE_FO_FUTURES_600K`) + analytical break-even friction curves.
- **CLI, Read-Only Dashboard & Tests (`backend/cli.py`, `backend/dashboard/{server.py,static/index.html}`, `tests/test_phase3_8_refinement.py`):** Added `upshot alpha-refine`, `GET /api/research/phase38`, Phase 3.8 dashboard tables, 4 reports in `docs/`, and 4 regression test suites.

### 2. Key empirical results & Holdout Gate
- **Intercept Fix Verified:** `R01`/`R02` correlation vs `ret_126d` `+0.799`/`+0.802` (`vs -ret_10d ~0.01`); `R03` vs `ret_252_21d` `+0.840` (`vs -ret_10d -0.016`), curing `H03`'s `+0.812` reversal identity.
- **Track 1 & 2:** `R01`, `R02` (`6m`) rejected (`IC ~0.001`). `R03` (`12-1m`) beat `H01` across `TRAIN` (`+0.0362`), `VAL` (`+0.0248`), and `7.5Y` (`+0.0317`); `band_hysteresis` halved 30d turnover (`29.7% -> 15.9%`, `0.82%/yr` cost) lifting `R03` `VALIDATION` to **`+139.18%` (`+35.48%` ExEQW, `Sh=1.73`, all 5 offsets positive)** and `7.5Y` to **`+345.46%` (`+67.12%` ExEQW)**. `R04` (`+5d` timing) lifted `VAL_LATE` (`+4.02%` / `+6.57%` Ex). `R03`, `R04`, `R05` classified `INCONCLUSIVE` because raw IC fails BH-FDR (`q=0.767`) and `VAL_LATE` 30d IC flips `-0.0701`.
- **Track 3:** `H04` (`5d`) breaks even at `5.6`/`12.4 bps` vs `34.61 bps` CNC statutory floor, and fails SEBI `MIS_1D` (`O->C` EQW is `-8.56`/`-4.48 bps/d`; `H04`/`R09` `L/S` net `-41.56`/`-38.09 bps/d` at `5 bps/side` slip) and `F&O` (`-1.13 bps` + margin barrier).
- **Holdout Gate:** **`KEEP_HOLDOUT_LOCKED_NO_PROMISING_CNC_EDGE`** (`PROMISING = 0`). Phase 4 ML & Holdout remain locked.

### 3. Verification
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies`
- `.venv/bin/pytest --no-cov tests/test_phase3_8_refinement.py -v`
- `.venv/bin/pytest --no-cov -o console_output_style=classic -r s`

---

## Entry 17 — Phase 3.9: Orthogonal Non-Momentum Alpha Discovery & Empirical Audit (2026-12-18)

### 1. Summary
Built and executed an isolated, strictly causal non-momentum cross-sectional discovery suite against the sealed frozen NSE dataset (`6f1a5cb787887fc0`, cutoff `<= 2025-06-30T23:59:59+00:00`), verifying that Phase 3.6 Final Holdout remained 100% untouched (`holdout_locked_out=True`), with zero ML libraries added and `UPSTOX_SANDBOX=True` preserved:

- **Core Research Module ([non_momentum.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/non_momentum.py)):**
  - Implemented 8 strictly causal OHLCV anomalies (`N01_OVN_INTRADAY_DECOMP`, `N02_AMIHUD_ILLIQUIDITY`, `N03_SEASONAL_SAME_CAL_MONTH`, `N04_BETA_LOW_RISK_BAB`, `N05_RANGE_TAIL_IDIOSYNCRATIC`, `N06_CLV_VOLUME_FLOW`, `N07_VOLUME_STABILITY_TURNOVER`, `N08_IDIO_SKEW_REV`) with zero-volume/forward-fill guards (`valid_mask & volume > 0`) and cross-sectional z-scoring.
  - Added two-stage orthogonalization vs `R03_NOINT_RESID_MOM_12_1` + `H12_LOW_VOL_QUALITY_TILT`, 12×12 rank-correlation & $N_{\text{eff}}$ eigenvalue diagnostics, CNC execution simulation (`raw_eqw`, `band_hysteresis`, `band_inv_vol`) with `10 bps/side` illiquidity slippage stress testing (`N02`) and `₹15k/₹25k/₹50k` slot sensitivity, and a strictly **TRAIN-only selected** orthogonal composite evaluated out-of-sample on `VALIDATION`.
  - Embedded forensic size/survivorship decomposition (`audit_n02_size_survivorship`) exposing `N02`'s `+0.9431` correlation with `-log(rupee_vol)` and `92.27%` Nifty Next 50 tilt.
  - Formally classified `N09_FUNDAMENTAL_QUALITY_ROA_ROE` and `N10_EARNINGS_SURPRISE_PEAD` as `REQUIRES_MORE_DATA` following live `yfinance` verification (`2–6` recent quarters `2025–2026`, zero `2018–2024` history, `earnings_dates` `ImportError`).
- **CLI & Read-Only Dashboard Wiring:**
  - Added `upshot alpha-nonmom` to [cli.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py).
  - Added `GET /api/research/phase39` to [server.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py) and Phase 3.9 read-only UI table/KPIs to [index.html](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/static/index.html).
- **Reports & Offline Tests:**
  - Generated deterministic JSON report [phase3_9_non_momentum.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_9_non_momentum.json) (`output_sha256 = 312ffab897c7f67a`), [PHASE_3_9_NON_MOMENTUM_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/PHASE_3_9_NON_MOMENTUM_REPORT.md), [ORTHOGONAL_FACTOR_EVALUATION.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/ORTHOGONAL_FACTOR_EVALUATION.md), and [FUNDAMENTAL_DATA_AUDIT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/FUNDAMENTAL_DATA_AUDIT.md).
  - Added [test_phase3_9_non_momentum.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/tests/test_phase3_9_non_momentum.py) (4 offline tests).

### 2. Canonical Empirical Findings (`output_sha256 = 312ffab897c7f67a`)
- **Status Counts (`N = 10`):** `PROMISING = 0`, `INCONCLUSIVE = 1` (`N02_AMIHUD_ILLIQUIDITY`), `REJECTED = 7`, `REQUIRES_MORE_DATA = 2` (`N09`, `N10`).
- **Holdout Decision:** `KEEP_HOLDOUT_LOCKED_NO_PROMISING_NONMOM_EDGE` (`holdout_locked_out = True`).
- **Orthogonality (`N_eff`):** `6.208` across `N01`–`N08` (`8.100` across all 12 factors in `VALIDATION`); all 8 factors satisfy `|corr(R03)| <= 0.096` in `VALIDATION`.
- **TRAIN-Only Blend (`N02 + N08 + N01`):** Improves `TRAIN` (`+116.22%`, `ExEQW +26.92%`), yields `VALIDATION` `Net = +128.60%` (`ExEQW +24.90%`, `Sh 1.53`), and when added to `R03` (`R03 + 0.35*Blend`) achieves `Net = +124.11%` (`ExEQW +20.41%`, `Sh 1.57`) — trailing standalone `R03` (`+139.18%`, `ExEQW +35.48%`, `Sh 1.73`).

### 3. Verification
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies`
- `.venv/bin/pytest --no-cov tests/test_phase3_9_non_momentum.py -v`
- `.venv/bin/pytest --no-cov -o console_output_style=classic -r s`

---

## Entry 18 — Phase 3.10: Point-in-Time Data Infrastructure & Survivorship-Free Validation (2026-12-18)

### 1. Summary
Built point-in-time (PIT) index constituent, fundamental filing, and earnings announcement infrastructure and re-validated our core factors on a survivorship-free historical Nifty 50 calendar (`2016-12-01 .. 2025-06-30`) with the Phase 3.6 Final Holdout remaining 100% locked (`holdout_locked_out=True`):

- **PIT Data Infrastructure ([pit_store.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_store.py)):**
  - Reconstructed verified reverse-chronological Nifty 50 constituent intervals (`25` 1-for-1 replacement events from `2017-03-31 .. 2025-03-28`, `75` seeded spans, preserving `N = 50` logical members on every day).
  - Implemented SQLite WAL `PITDataStore` (`.state/pit_research.db`) enforcing `filing_date_utc >= fiscal_period_end`, strict `<= as_of_utc` causal point-in-time retrieval with `exclude_restated=True`, timestamped SUE queries (`announcement_ts_utc < as_of_utc`), `compute_pit_quality_scores()` (`N09`), `compute_pit_pead_scores()` (`N10`), and programmatic `audit_fundamental_coverage()`.
- **Survivorship-Free PIT Engine ([pit_validation.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_validation.py)):**
  - Downloaded & froze `72` Yahoo-available historical Nifty 50 OHLCV equities (`<= 2025-06-30`) into [phase3_10_pit_nifty50_dataset.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_10_pit_nifty50_dataset.json) (`dataset_sha256 = 2906803256778ebe`), explicitly logging merged-delisted `HDFC.NS` (`2023-07-13`).
  - Built `build_masked_aligned_panel()` restricting cross-sectional ranks, sector LOO returns, market breadth, and portfolio entry strictly to active constituents on date `t`.
- **CLI, Dashboard & Tests:**
  - Wired `upshot alpha-pit` in [cli.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py), `GET /api/research/phase310` in [server.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py), and Phase 3.10 UI panel in [index.html](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/static/index.html).
  - Added 4 offline PIT tests in [test_phase3_10_pit.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/tests/test_phase3_10_pit.py).

### 2. Canonical Empirical Findings (`output_sha256 = ea39d0f22ab2e80f`)
- **Status Counts (`N = 10`):** `PROMISING = 0`, `INCONCLUSIVE = 2` (`H04_ST_REVERSAL_5D`, `BLEND_R03_N02_50_50`), `REJECTED = 6`, `REQUIRES_MORE_DATA = 2` (`N09`, `N10`).
- **Holdout Decision:** `KEEP_HOLDOUT_LOCKED_NO_PROMISING_PIT_EDGE`.
- **Survivorship Bias Exposed:**
  - Nifty 50 Equal-Weight `TRAIN` return was inflated by `+48.44%` (`+103.44%` static vs `+55.00%` PIT); `VALIDATION` by `+17.36%` (`+96.88%` static vs `+79.52%` PIT).
  - `R03_NOINT_RESID_MOM_12_1` `VALIDATION IC` fell `+0.0310 -> +0.0070` (`ExEQW +22.11% -> +0.82%`); `H01_CS_MOM_12_1` `VALIDATION IC` fell `+0.0304 -> +0.0063` (`ExEQW +29.20% -> -12.05%`); `BLEND_R03_N02_50_50` net return fell `-82.52%` (`+172.52% -> +90.00%`).
  - `N02_AMIHUD_ILLIQUIDITY` `TRAIN IC` flipped `+0.0436 -> -0.0139` once exited stocks (`VEDL.NS`, `INDUSTOWER.NS`, `HINDPETRO.NS`, `IOC.NS`, `ZEEL.NS`) were included.
  - Only `H04_ST_REVERSAL_5D` maintained significant `PIT VALIDATION IC = +0.0372 (t=+3.22, BH q=0.041)`, though CNC costs (`-76.80% ExEQW`) prevent CNC execution.

### 3. Verification
- `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests`
- `.venv/bin/mypy agents backend backtesting broker database ml risk strategies`
- `.venv/bin/pytest --no-cov tests/test_phase3_10_pit.py -v`
- `.venv/bin/pytest --no-cov -o console_output_style=classic -r s`

---

## 2026-12-18 — Critical Bug Fix: Intraday Warmup Separation & 8-State ORB Lifecycle

### 1. Root Cause & Fix Summary
- Confirmed that `LiveTradingEngine.warmup()` (`backend/engine/live_engine.py`) previously invoked `self._strategy.on_candle()` and discarded returned signals, allowing historical warmup bars to mutate execution state (`_in_position`, `_traded_today`, `_active_strategy`, `_await_reset`) across stateful intraday strategies—locking out symbols in `OpeningRangeBreakoutStrategy` during the 2026-12-18 mid-session run.
- Added explicit `ProcessingMode` (`HISTORICAL` / `LIVE`), `StrategyContext`, `on_historical_candle()`, idempotent `prepare_history()`, `on_entry_confirmed()`, `sync_position_state()`, `on_session_closed()`, and `state_snapshot()` hooks in `strategies/base.py`.
- Upgraded `OpeningRangeBreakoutStrategy` (`strategies/opening_range_breakout.py`) to an explicit 8-state lifecycle (`INITIALISING`, `OPENING_RANGE_BUILDING`, `READY`, `BREAKOUT_DETECTED`, `ENTRY_PENDING`, `IN_POSITION`, `TRADED_TODAY`, `SESSION_CLOSED`) with late-entry gating (`BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP`) that preserves `_traded_today=False` for missed pre-startup breakouts.
- Updated all 7 remaining stateful intraday strategies (`donchian_breakout`, `ema_trend_following`, `rsi_mean_reversion`, `vwap_mean_reversion`, `momentum_scalper`, `sma_crossover`, `volume_volatility_breakout`) and 3 wrappers (`PerInstrumentStrategy`, `RegimeFilteredStrategy`, `AdaptiveSelectorStrategy`) to isolate historical indicator updates from execution state.
- Updated `LiveTradingEngine` (`warmup()`, `_on_candle()`, `_apply_buy_fill()`) and `BacktestEngine` (`backtesting/engine.py`) with deduplicated historical preparation, restored-position syncing, fill-confirmed entry callbacks, and structured `mode=HISTORICAL|LIVE` observability.

### 2. Verification & Deliverables
- Added `tests/test_intraday_warmup_and_orb.py` covering 100-bar historical warmup safety, indicator parity, idempotency, 8-state ORB transitions, late-entry rules, all 7 other strategies & 3 wrappers, mid-session Dec 18 startup simulation, restart position sync, and full-session 09:15–15:30 IST simulation.
- Created `docs/INTRADAY_WARMUP_BUG_AUDIT.md`, `docs/INTRADAY_STRATEGY_STATE_AUDIT.md`, `docs/ORB_LIFECYCLE_SPEC.md`, and `docs/INTRADAY_WARMUP_FIX_REPORT.md`.
- Verified:
  - `.venv/bin/ruff check agents backend backtesting broker database ml risk strategies tests` -> All checks passed.
  - `.venv/bin/mypy agents backend backtesting broker database ml risk strategies` -> Success: no issues found in 120 source files.
  - Targeted strategy/engine regression run -> `46 passed in 0.26s`.
  - Full repository suite (`.venv/bin/pytest --no-cov -q`) -> `271 passed` (exit code `0`, duration `2m50s`).

---

## 2026-12-18 — Intraday Execution Forensic Audit & Sandbox Session Milestone

### 1. Intraday Execution Forensic Audit
- Created `docs/DEC18_INTRADAY_EXECUTION_FORENSICS.md` auditing `NSE_EQ|INE982J01020` (PAYTM), order `261218122000360` (`ups-6bbe0731a7db`).
- Confirmed quantity clamping (`111 -> 15`) via `RiskManager.validate_order()` (`max_position_exposure_pct=25.0%`), `FillSource.SIMULATED` provenance (`broker_average_price=0.0`, `open pending` on Upstox Sandbox), ATR trailing stop progression (`₹1,653.81 -> ₹1,664.05`), clean order-ledger reconciliation, and `CostModel()` vs. `CostModel.upstox_intraday()` fee understatement (`₹14.80`/leg).
- Verified 10 relevant test suites (`test_sizing`, `test_risk_manager`, `test_engine_risk_sizing`, `test_costs`, `test_order_manager`, `test_reconciler`, `test_live_engine`, `test_live_engine_stops`, `test_execution_forensics`, `test_intraday_warmup_and_orb`): `50 passed in 0.26s`.

### 2. Sandbox Session Progress Snapshot (`15:20:28 IST`)
- Saved machine-readable snapshot `.reports/session_summary_2026-12-18.json` and human-readable summary `docs/SESSION_RESULTS_2026-12-18.md`.
- **CNC Swing Portfolio (`portfolio-live`, `UPSTOX_SANDBOX=true`):** `₹100,389.91` equity (`+₹389.91` / `+0.39%` unrealised MTM, `0` realised, 6 open positions, intraday peak `₹100,397.66`).
- **Intraday ORB Engine (`upshot live`, `UPSTOX_SANDBOX=true`):** `₹99,787.78` ending cash/equity (`−₹212.22` recorded realised P&L across PAYTM `−₹34.91` and VEDL `−₹177.31`; `−₹271.56` Upstox-fee-adjusted; `0` open positions).
- **Combined Sandbox Net:** **`+₹177.69`** recorded (`+₹118.35` Upstox-fee-adjusted; peak `+₹185.44`).
