# Intraday Strategy Warmup & ORB State Management — Fix & Deployment Report

**Date:** 2026-12-18  
**Sandbox Mode:** `UPSTOX_SANDBOX=True` (Zero real-money orders submitted)  

---

## 1. Root Cause Confirmed
**Confirmed:** `LiveTradingEngine.warmup()` (`backend/engine/live_engine.py:180-186`) previously called `self._strategy.on_candle(candle)` in live execution mode and discarded the return value. Because `OpeningRangeBreakoutStrategy` and the other 7 stateful intraday strategies mutate execution flags (`_in_position`, `_traded_today`, `_await_reset`, `_active_strategy`) inside `on_candle()`, historical morning bars pushed during mid-day startup (`10:49 IST`) mutated execution state—creating phantom positions, consuming the one-trade-per-day allowance, and causing subsequent live bars to emit `HOLD` (`39` consecutive `HOLD`s with `0` entry/blocked/skipped events). Repeated `warmup()` calls also double-counted indicators, and restored portfolio positions were not synced back into strategies.

---

## 2. Exact Files & Functions Modified
1. **`strategies/base.py`**
   - Added `ProcessingMode` (`HISTORICAL`, `LIVE`), `StrategyContext`.
   - Added `Strategy.on_historical_candle()`, idempotent `prepare_history()`, `on_entry_confirmed()`, `sync_position_state()`, `on_session_closed()`, `state_snapshot()`.
2. **`strategies/opening_range_breakout.py`**
   - Added `OrbState` 8-state enum (`INITIALISING`, `OPENING_RANGE_BUILDING`, `READY`, `BREAKOUT_DETECTED`, `ENTRY_PENDING`, `IN_POSITION`, `TRADED_TODAY`, `SESSION_CLOSED`), `_process_candle(candle, mode=...)`, `on_historical_candle()`, `on_entry_confirmed()`, `sync_position_state()`, `on_session_closed()`, `on_position_closed()`, `state_snapshot()`.
3. **All 7 Remaining Stateful Intraday Strategies:**
   - `strategies/donchian_breakout.py` (`DonchianBreakoutStrategy`)
   - `strategies/ema_trend_following.py` (`EmaTrendFollowingStrategy`)
   - `strategies/rsi_mean_reversion.py` (`RsiMeanReversionStrategy`)
   - `strategies/vwap_mean_reversion.py` (`VwapMeanReversionStrategy`)
   - `strategies/momentum_scalper.py` (`MomentumScalperStrategy`)
   - `strategies/sma_crossover.py` (`SmaCrossoverStrategy`)
   - `strategies/volume_volatility_breakout.py` (`VolumeVolatilityBreakoutStrategy`)
   - Each separates `on_historical_candle()` (indicator/window updates only; never sets `_in_position`/`_await_reset`) from `on_candle()` (`LIVE`), implements `on_entry_confirmed()`, `sync_position_state()`, `state_snapshot()`, and emits explicit `HOLD` diagnostics.
4. **Strategy Wrappers:**
   - `strategies/registry.py` (`PerInstrumentStrategy`): propagates all new lifecycle hooks per token.
   - `strategies/regime.py` (`RegimeFilteredStrategy`): `on_historical_candle()` updates `RegimeDetector` + inner historical hook only.
   - `strategies/selector.py` (`AdaptiveSelectorStrategy`): `on_historical_candle()` updates classifier, volume buffer, and candidate historical hooks without setting `_active_strategy`.
5. **Trading & Backtest Engines:**
   - `backend/engine/live_engine.py`: deduplicated `warmup()` via `_warmed_candle_keys` calling `prepare_history()` + `sync_position_state()`; `on_entry_confirmed()` inside `_apply_buy_fill()`; `on_session_closed()` on EOD window; structured `mode`, `strategy_state`, `or_high`, `or_low`, `failed_condition`, and `RISK_VALIDATION_FAILED` observability.
   - `backtesting/engine.py`: calls `self._strategy.on_entry_confirmed(candle.instrument_token)` when `_try_open()` succeeds so `ENTRY_PENDING -> IN_POSITION` completes cleanly in backtests.
6. **Tests & Documentation Created:**
   - `tests/test_intraday_warmup_and_orb.py`
   - `docs/INTRADAY_WARMUP_BUG_AUDIT.md`, `docs/INTRADAY_STRATEGY_STATE_AUDIT.md`, `docs/ORB_LIFECYCLE_SPEC.md`, `docs/INTRADAY_WARMUP_FIX_REPORT.md`, `docs/DEVELOPMENT_LOG.md`.

---

## 3. Before-and-After Lifecycle Behaviour
- **Before:** `warmup()` -> `strategy.on_candle()` -> mutates `_in_position=True` & `_traded_today=True` on historical breakout -> signal discarded -> live session stuck in phantom position / daily limit reached.
- **After:** `warmup()` -> `prepare_history()` (`on_historical_candle()`, deduplicated by `(token, start_time)`) -> updates indicators & OR levels (`or_high`, `or_low`, `historical_breakout_seen`) while staying `READY` (`_in_position=False`, `_traded_today=False`) -> `sync_position_state()` restores truth for any real open positions in `Portfolio`. Live `on_candle()` transitions `READY -> BREAKOUT_DETECTED -> ENTRY_PENDING`, confirmed to `IN_POSITION` only by `on_entry_confirmed()` upon fill (or reverted to `READY` on rejection via `on_position_closed(was_rejected=True)`), and `TRADED_TODAY` only after closing an executed trade.

---

## 4. Validation Results
| Check | Scope | Result |
|---|---|---|
| `.venv/bin/ruff check ...` | All source & test directories | **Passed** (`All checks passed!`) |
| `.venv/bin/mypy ...` | Strict typing across 120 source files | **Passed** (`Success: no issues found in 120 source files`) |
| Targeted warmup/ORB/strategy/engine suite | 10 test files (46 tests) | **46 passed in 0.26s** |
| Full repository test suite | `.venv/bin/pytest --no-cov -q` | **271 passed** (0 failures, `2m50s`) |

---

## 5. Pre-Restart Daemon Snapshot & Controlled Deployment Procedure

### Pre-Restart Running Daemon (`upshot live`)
- **PID & Start Time:** `34253`, started `Fri Dec 18 10:49:35 2026 IST` (running pre-fix code).
- **Command / Config:** `opening_range_breakout`, profile `balanced`, interval `5m`, `poll_seconds=5`, `trailing_stop=True`, `eod_square_off=True`, 13 symbols (`highbeta` + `RELIANCE`, `TATASTEEL`, `INFY`).
- **Sandbox Status:** `UPSTOX_SANDBOX=True`.
- **State at Inspection (`11:13 IST`, tick `3840`):** `equity=Rs 100,000.00`, `cash=Rs 100,000.00`, `realized=Rs 0.00`, `open_positions=0`, `pending_orders=0`, `reconcile=clean=True`, `KillSwitch=DISENGAGED`.
- **Sibling Daemons Left Untouched:** `portfolio-live` (`PID 33889`), `shadow-run` (`PID 33774`).

### Controlled Deployment Steps Executed
1. Verify all 271 tests + Ruff + strict Mypy pass with `open_positions=0` and `reconcile=clean=True`.
2. Preserve pre-fix intraday session log to `logs/intraday_live_2026-12-18_pre_fix.log`.
3. Stop only `task-3475` (`PID 34253`), leaving `portfolio-live` (`PID 33889`) and `shadow-run` (`PID 33774`) uninterrupted.
4. Relaunch `upshot live` (without `--reset`, preserving `engine_state.json` cleanly since `cash=100,000, open=0`), verify `warmup_complete` (`mode=HISTORICAL`, `strategy_state=READY`, `or_high`, `or_low`, `historical_breakout_seen`) and clean ledger reconciliation.

---

## 6. Remaining Limitations & Safety Confirmation
- **Limitations:** Mid-session ORB restarts intentionally block chasing a breakout that already occurred before startup (`BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP`). Also, per-instrument `LiveTradingEngine` still reads REST polling quotes (`QuotePollingProvider` every 5s) rather than WebSocket v3 ticks, and remains on its separate Sandbox ledger until Milestone 1 of `docs/UPSHOT_MASTER_IMPLEMENTATION_BLUEPRINT.md` is implemented.
- **Safety Confirmation:** `UPSTOX_SANDBOX=True` remained enabled throughout; zero real-money orders were submitted; zero orders were placed to test the fix.
