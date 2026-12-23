# Intraday Strategy State & Warmup Audit Matrix

**Date:** 2026-12-18  
**Reference Standard (Phase 3 Audit):**
- Historical indicator updates: **Allowed**
- Historical executable signals: **Forbidden**
- Historical phantom positions (`_in_position` / `_active_strategy`): **Forbidden**
- Historical daily trade consumption (`_traded_today` / `_await_reset`): **Forbidden**
- Live signal generation: **Allowed**
- Risk validation (`RiskManager.validate_order()`): **Mandatory**
- Order submission: **Only through `OrderManager` / execution layer**

---

## Pre-Fix vs. Fixed Lifecycle Audit Across All Intraday Strategies & Wrappers

| Strategy / Wrapper | File & Symbol | State Fields Mutated Historically (Pre-Fix) | Pre-Fix Verdict | Required Historical Preparation Behaviour (Post-Fix) |
|---|---|---|---|---|
| **Opening Range Breakout** | `strategies/opening_range_breakout.py` (`OpeningRangeBreakoutStrategy`) | `_in_position`, `_traded_today` set inside `on_candle()` during `warmup()` | **DEFECTIVE** | Updates session date, `opening_candles` range `_range_high` / `_range_low`, and `_historical_breakout_seen` ONLY; transitions to `READY` (never `IN_POSITION` or `TRADED_TODAY`) |
| **Donchian Breakout** | `strategies/donchian_breakout.py` (`DonchianBreakoutStrategy`) | `_in_position`, `_await_reset` could flip during historical `on_candle()` | **DEFECTIVE** | Updates `_entry_ch`, `_exit_ch`, `_adx` ONLY via `on_historical_candle()`; `_in_position=False`, `_await_reset=False` |
| **EMA Trend Following** | `strategies/ema_trend_following.py` (`EmaTrendFollowingStrategy`) | `_in_position`, `_await_reset` could flip during historical `on_candle()` | **DEFECTIVE** | Updates `_fast`, `_slow`, `_adx`, `_count`, `_prev_slow` ONLY; `_in_position=False`, `_await_reset=False` |
| **RSI Mean Reversion** | `strategies/rsi_mean_reversion.py` (`RsiMeanReversionStrategy`) | `_in_position`, `_await_reset` could flip during historical `on_candle()` | **DEFECTIVE** | Updates `_rsi`, `_trend_ema`, `_exit_sma`, `_bar_count`, `_prev_close`, `_prev_rsi` ONLY; `_in_position=False`, `_await_reset=False` |
| **VWAP Mean Reversion** | `strategies/vwap_mean_reversion.py` (`VwapMeanReversionStrategy`) | `_in_position`, `_await_reset` could flip on historical deviations | **DEFECTIVE** | Updates session date, `_vwap`, `_rsi` ONLY; `_in_position=False`, `_await_reset=False` |
| **Momentum Scalper** | `strategies/momentum_scalper.py` (`MomentumScalperStrategy`) | `_in_position` could flip on historical EMA3/EMA9 crosses | **DEFECTIVE** | Updates session date, `_fast`, `_slow`, `_atr`, `_count`, `_prev_fast_above` ONLY; `_in_position=False` |
| **SMA Crossover** | `strategies/sma_crossover.py` (`SmaCrossoverStrategy`) | `_in_position`, `_await_cross_below` could flip on historical crosses | **DEFECTIVE** | Updates `_closes` deque ONLY; `_in_position=False`, `_await_cross_below=False` |
| **Volume & Volatility Breakout** | `strategies/volume_volatility_breakout.py` (`VolumeVolatilityBreakoutStrategy`) | `_in_position`, `_await_reset` could flip on historical breakouts | **DEFECTIVE** | Updates `_channel`, `_atr`, `_exit_ema`, `_volumes` ONLY; `_in_position=False`, `_await_reset=False` |
| **Per-Instrument Wrapper** | `strategies/registry.py` (`PerInstrumentStrategy`) | Delegated `on_candle()` directly during warmup | **DEFECTIVE** | Delegates `on_historical_candle()`, `prepare_history()`, `on_entry_confirmed()`, `sync_position_state()`, `on_session_closed()`, `state_snapshot()` per instrument token |
| **Regime Filter Wrapper** | `strategies/regime.py` (`RegimeFilteredStrategy`) | Delegated `on_candle()` during warmup, altering inner `_in_position` | **DEFECTIVE** | `on_historical_candle()` updates `self._detector` + `self._inner.on_historical_candle()` without triggering rejections or execution flips |
| **Adaptive Selector** | `strategies/selector.py` (`AdaptiveSelectorStrategy`) | `_active_strategy` set during historical warmup! | **DEFECTIVE** | `on_historical_candle()` updates `self._classifier`, `_volumes`, and each candidate's `on_historical_candle()` with `_active_strategy=None` |
| **Pairs Trading** | `strategies/pairs_trading.py` (`PairsTradingStrategy`) | Runs on dual-symbol `PairBacktestEngine` (not `LiveTradingEngine`), processes two candles `(candle_a, candle_b)` | **OUT OF SCOPE (`LiveTradingEngine`)** | Not registered for `LiveTradingEngine`; remains untouched in `PairBacktestEngine` |

---

## Execution Governance Invariants Enforced Post-Fix
1. **Historical Execution Ban:** Every strategy above guarantees `on_historical_candle()` returns `None` and NEVER sets `_in_position=True`, `_traded_today=True`, `_await_reset=True`, or `_active_strategy`.
2. **Entry Confirmation Separation:** `LiveTradingEngine` transitions strategies to confirmed `IN_POSITION` via `on_entry_confirmed(token)` inside `_apply_buy_fill()` / `sync_open_orders()`, and reverts failed/rejected orders via `on_position_closed(token, was_rejected=True)`.
3. **Engine-to-Strategy Synchronization:** After `prepare_history()`, `LiveTradingEngine.warmup()` invokes `sync_position_state(token, is_open=True, traded_today=True)` for any open positions actually present in `self._portfolio.positions`.
