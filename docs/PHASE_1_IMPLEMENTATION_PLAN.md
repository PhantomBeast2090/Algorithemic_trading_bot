# Phase 1 — Engineering Implementation Plan

**Mission:** Establish a trustworthy, leak-free, reproducible quantitative research foundation before touching strategy parameters or multi-agent intelligence.

---

## Sequencing & Mapping to Bug Register

### Increment 1: Audit & Standards Documentation *(Step 1.1)*
- Create `docs/ARCHITECTURE_AUDIT.md`, `docs/BUG_REGISTER.md`, `docs/PHASE_1_IMPLEMENTATION_PLAN.md`, `docs/VALIDATION_STANDARDS.md`, and `docs/DEVELOPMENT_LOG.md`.

### Increment 2: Test Isolation, Logging & CI Quality *(BUG-008, BUG-016, BUG-019)*
- Add `tests/conftest.py` with an `autouse` fixture isolating `cwd` (`tmp_path`), stripping `.env`-sensitive env vars (`UPSTOX_*`, `POSTGRES_*`, `REDIS_*`, `INITIAL_CAPITAL`, `APP_ENV`, `LOG_LEVEL`), and clearing `get_settings` LRU cache.
- Harden `tests/test_upstox_client.py::test_sandbox_order_requires_sandbox_token` with an explicit failing `httpx.MockTransport` so no unit test can ever hit the network.
- Fix `backend/logging_config.py` so `structlog.make_filtering_bound_logger` respects the configured `level`.
- Update `pyproject.toml`, `Makefile`, and `.gitlab-ci.yml` to exclude `build/` in mypy, and run `ruff`, `mypy`, and `--cov` across all 5 packages (`backend`, `backtesting`, `broker`, `risk`, `strategies`).

### Increment 3: NSE Session Calendar, Accounting, Risk Reset & Strategy Sync *(Phase 1.2 — BUG-001, BUG-004, BUG-005, BUG-006, BUG-012, BUG-014a/b, BUG-018)*
- **NSE Session Calendar (`backtesting/session.py`)**: `ZoneInfo("Asia/Kolkata")`, 09:15–15:30 IST regular session, 15:15 IST intraday square-off, weekend & official 2025/2026 NSE holiday calendar.
- **Portfolio Accounting (`backend/engine/portfolio.py`, `backend/engine/state_store.py`, `backend/engine/live_engine.py`)**:
  - Track `entry_cost` on `OpenPosition` and deduct prorated `entry_cost` in `realized_pnl`.
  - Reject duplicate `open()` on an already-open token; add `add_to_position()` (weighted avg entry price), `close_partial()`, `unrealized_pnl()`, `reconcile()`.
  - Atomic JSON writes via temp file + `os.replace` in `StateStore.save()`.
  - Sync `RiskManager` state (`open_positions`, `equity`, `peak_equity`) when `LiveTradingEngine` restores state, and notify strategy on stop-outs / rejected entries.
- **Daily Risk Reset (`risk/limits.py`)**:
  - Track `current_session_date` (IST), `daily_realized_pnl`, and `daily_starting_equity`.
  - Automatically reset `daily_realized_pnl`, `consecutive_losses`, and session-scoped halts (`DAILY_LOSS`, `CONSECUTIVE_LOSSES`) on a new trading day, while preserving `MAX_DRAWDOWN` as a hard halt.
- **Strategy Sync & Indicators (`strategies/*.py`)**:
  - Add `on_position_closed(instrument_token=..., *, was_rejected=False)` hook to `Strategy`, `PerInstrumentStrategy`, `RegimeFilteredStrategy`, and all 4 concrete strategies so strategy position state never drifts after stops, EOD square-offs, risk blocks, or regime blocks.
  - Convert session date checks to `Asia/Kolkata`.
  - Fix flat-price `RSI` returning `100.0` instead of `50.0`.

### Increment 4: Backtesting Engine & Metrics Overhaul *(Phase 1.2 & 1.3 — BUG-001, BUG-002, BUG-003, BUG-007, BUG-009, BUG-013)*
- **Backtest Engine (`backtesting/engine.py`)**:
  - Default `fill_mode="next_open"` (signal on bar `t` close fills at bar `t+1` open; optional `"same_close"` preserved for explicit comparison).
  - Intraday EOD square-off at `>= 15:15 IST` (and fallback at last bar before a session change or end of data), recording `eod_square_offs` and full exit slippage + transaction costs.
  - Gap-down stop-loss modeling: if `candle.open <= stop_price`, fill at `candle.open` (minus slippage); otherwise if `candle.low <= stop_price`, fill at `stop_price` (minus slippage).
  - Enforce cash affordability cap (`fill * qty + entry_cost <= cash`) by default (`enforce_cash_cap=True`) and optional liquidity/partial-fill cap (`max_volume_participation`).
  - Candle sanitization (`_sanitize_candles`) filtering invalid OHLC/NaN/non-positive prices, duplicates, out-of-order timestamps, and out-of-session bars with full `DataQualityStats`.
  - Exact `holding_bars` tracking on `Trade` and elimination of the extra equity-curve point on force-close.
- **Metrics Engine (`backtesting/metrics.py`)**:
  - `profit_factor = math.inf` when `gross_profit > 0` and `gross_loss == 0`.
  - Configurable annual `risk_free_rate` (default `0.0` for flat-overnight intraday strategies) used consistently in both Sharpe and Sortino.
  - Sortino downside deviation computed across all `N` periods (`sqrt(mean(min(0, r - rf)^2))`).
  - Add `annualized_return_pct`, `gross_profit`, `gross_loss`, `total_costs`, `payoff_ratio`, `avg_holding_minutes`, `turnover`, `exposure_pct`, `max_consecutive_wins`, `max_consecutive_losses`, `return_frequency`, and JSON-safe `to_dict()`.

### Increment 5: Validation Infrastructure & Experiment Tracking *(Phase 1.4 & 1.5 — BUG-010, BUG-011)*
- **Walk-Forward & Chronological Splitting (`backtesting/walkforward.py`)**:
  - Session-boundary window splitting, `atr_period` / `fill_mode` / `session_config` propagation, sample std (`n - 1`), `chronological_split()` (train/val/holdout with embargo), and `rolling_walk_forward()`.
- **Monte Carlo (`backtesting/monte_carlo.py`)**:
  - Add 95% confidence interval (`mean_return_ci_low`, `mean_return_ci_high`), expectancy percentiles, and strict `method` validation.
- **Timestamp-Aligned Multi-Symbol Aggregation (`backtesting/multi_symbol.py`)**:
  - Implement `align_equity_curves()` using sorted union of timestamps with forward-filled equity per symbol, passing `interval` and `trades` to `build_report()`.
- **Validation Diagnostics & Gates (`backtesting/validation.py`)**:
  - `evaluate_research_gates()` enforcing Section 7 targets with honest `PASSED` / `REJECTED` / `INCONCLUSIVE` decisions and multiple-testing warnings.
  - `cost_sensitivity_analysis()` (0.5x–2.0x costs & slippage), `parameter_stability_analysis()`, and causal `regime_performance_breakdown()`.
- **Experiment Tracking (`backtesting/experiments.py`)**:
  - **Design decision — SQLite + JSON (`ExperimentStore`) over MLflow server**: Chosen to satisfy Section 1.5 ("Avoid unnecessary infrastructure") and Section 5 (modest 8 GB RAM local hardware, no extra server/dependencies). Stores indexed metadata in `.experiments/experiments.db` and full run payloads in `.experiments/runs/<id>.json`, with deterministic SHA-256 `dataset_id` and a `HoldoutContaminationError` guard preventing repeated silent evaluations on the holdout partition.
- **CLI Integration (`backend/cli.py`)**:
  - Fix `mypy`/`ruff` errors, update `validate` to use aligned curves, consistent `atr_period`, `next_open`, EOD square-off, research gates, regime breakdown, cost sensitivity flag, and experiment tracking; add `upshot experiments` command.

### Increment 6: Regression Tests, Verification & Before/After Validation Reports *(Phase 1.6)*
- Write thorough unit/regression tests covering every fixed bug.
- Verify `ruff`, `mypy` (strict across all 5 packages), and `pytest` pass 100% from repo root.
- Run a reproducible before-and-after validation comparison across the 5 baseline strategy configs on the same 8-symbol 30-day 5m dataset and publish `docs/PHASE_1_VALIDATION_COMPARISON.md`.
- Update `docs/backtesting.md`, `docs/risk_management.md`, `README.md`, and `docs/DEVELOPMENT_LOG.md`.
