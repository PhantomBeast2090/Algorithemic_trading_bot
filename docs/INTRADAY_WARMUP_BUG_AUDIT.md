# Intraday Strategy Warmup & ORB State Management — Bug Audit (Phase 0)

**Date:** 2026-12-18  
**Severity:** Critical Functional Bug (Suppresses Valid Live Trades / Creates Phantom Strategy State During Warmup)  
**Scope:** Intraday `LiveTradingEngine` + all stateful strategies & wrappers (`strategies/`)  

---

## 1. Confirmed Root Cause

### Defect 1 (Confirmed): `LiveTradingEngine.warmup()` invokes `on_candle()` in execution mode
- **File & Lines:** `backend/engine/live_engine.py:180-186`
- **Observed Code:**
  ```python
  def warmup(self, candles: list[Candle]) -> None:
      """Prime indicators and strategy state from historical candles."""
      for candle in candles:
          token = candle.instrument_token
          atr = self._atrs.setdefault(token, ATR(self._atr_period))
          atr.update(candle.high, candle.low, candle.close)
          self._strategy.on_candle(candle)  # signals intentionally discarded
  ```
- **Mechanism:** Every historical warmup candle fetched from `broker.get_intraday_candles()` (`backend/cli.py:2513-2523`) is fed directly into `self._strategy.on_candle(candle)` using the exact same code path as live trading, merely discarding the returned `Signal` object. Because strategies mutate internal execution flags inside `on_candle()` when they emit `ENTER_LONG` or `EXIT_LONG`, discarding the return value **does NOT undo those state mutations**.

### Defect 2 (Confirmed): Mid-session ORB warmup creates phantom `_in_position` & `_traded_today` consumption
- **File & Lines:** `strategies/opening_range_breakout.py:53-88`
- **Observed Code:**
  ```python
  if not self._in_position and not self._traded_today and candle.close > breakout_price:
      self._in_position = True
      self._traded_today = True
      return Signal(SignalType.ENTER_LONG, ...)
  ```
- **Observed Runtime Evidence (`logs/intraday_live_2026-12-18.log`):**
  - At `10:49 IST` (`05:18:15 UTC`), `upshot live` warmed up `opening_range_breakout` (`balanced`, `opening_candles=3`, `5m`) on `19` morning candles (`09:15–10:50 IST`) for each of 13 instruments.
  - Any symbol whose morning candles closed above its `09:15–09:30` opening range high before `10:49 IST` transitioned to `_in_position = True` and `_traded_today = True` during `warmup()` — **even though zero orders were submitted** and `Portfolio.positions` had `0` positions.
  - Subsequent live `5m` candles (`39` logged candles) all returned `signal=HOLD` with zero `entry_signal`, `entry_blocked`, or `entry_skipped` events. For any symbol with a morning breakout, `OpeningRangeBreakoutStrategy` was permanently locked out for the session (`_in_position=True`, `_traded_today=True`) and could even emit a spurious `EXIT_LONG` (subsequently `exit_skipped: no_open_position`) if price later dipped below OR low!

### Defect 3 (Confirmed): Other stateful strategies & wrappers also mutate execution state in `warmup()`
Every built-in stateful strategy mutates `_in_position` (and in `AdaptiveSelectorStrategy`, `_active_strategy`) inside `on_candle()`:
1. `DonchianBreakoutStrategy` (`strategies/donchian_breakout.py:83-109`): sets `_in_position = True` during historical Donchian breakouts; live breakouts are then silently ignored as `HOLD` while already "in position", or later produce `exit_skipped`.
2. `EmaTrendFollowingStrategy` (`strategies/ema_trend_following.py:97-116`): sets `_in_position = True` on historical trend alignment, suppressing live `ENTER_LONG`.
3. `RsiMeanReversionStrategy` (`strategies/rsi_mean_reversion.py:116-137`): sets `_in_position = True` on historical oversold snapbacks, suppressing live entries.
4. `VwapMeanReversionStrategy` (`strategies/vwap_mean_reversion.py:60-76`): sets `_in_position = True` on historical VWAP deviations.
5. `MomentumScalperStrategy` (`strategies/momentum_scalper.py:93-108`): sets `_in_position = True` on historical EMA3/EMA9 crosses.
6. `SmaCrossoverStrategy` (`strategies/sma_crossover.py:52-63`): sets `_in_position = True` on historical SMA5/SMA20 alignment.
7. `VolumeVolatilityBreakoutStrategy` (`strategies/volume_volatility_breakout.py:99-124`): sets `_in_position = True` on historical volume/ATR breakouts.
8. `AdaptiveSelectorStrategy` (`strategies/selector.py:392-452`): sets `self._active_strategy = chosen` on historical `ENTER_LONG`, trapping the selector in a phantom active position during warmup and refusing to select strategies on subsequent live bars until an exit signal fires!

### Defect 4 (Confirmed): Repeated `warmup()` calls are not idempotent & restored positions are not synced
- **File & Lines:** `backend/engine/live_engine.py:134-163, 180-190`
- **Mechanism:**
  - `LiveTradingEngine.warmup()` blindly updates `ATR` and strategy state even if the same `(instrument_token, start_time)` candle was already warmed up, corrupting rolling windows (`EMA`, `ATR`, `SessionVWAP`, `deque`, `ORB._count`).
  - Conversely, when `StateStore.load()` restores an open position into `self._portfolio.positions`, `warmup()` never informs the strategy via an explicit position sync hook (`sync_position_state`), causing strategy execution state and engine portfolio state to diverge.

---

## 2. Confirmed Defects vs. Hypotheses

| Item | Classification | Evidence |
|---|---|---|
| `LiveTradingEngine.warmup()` feeds historical candles into `on_candle()` and mutates `_in_position` / `_traded_today` | **CONFIRMED DEFECT** | Direct inspection of `backend/engine/live_engine.py:186` & `strategies/*.py` |
| `OpeningRangeBreakoutStrategy` permanently locks out symbols that broke out before mid-day startup with `in_position=True` / `traded_today=True` | **CONFIRMED DEFECT** | Direct inspection of `strategies/opening_range_breakout.py:75-78` + 2026-12-18 `upshot live` log (39 live `HOLD`s, 0 `entry_*` events) |
| Remaining symbols that had NOT broken out above `09:15–09:30` high stayed `HOLD` cleanly | **CONFIRMED NORMAL BEHAVIOUR** | Verified in `strategies/opening_range_breakout.py:75`: symbols strictly below OR high also emit `HOLD` |
| `AdaptiveSelectorStrategy` can get stuck in phantom `_active_strategy` during `warmup()` | **CONFIRMED DEFECT** | Direct inspection of `strategies/selector.py:446` |
| Repeated `warmup()` calls double-count indicators & opening ranges | **CONFIRMED DEFECT** | No `(token, start_time)` deduplication in `live_engine.py:180` |
| Running daemon (`PID 34253`) on 2026-12-18 is currently running pre-fix code | **CONFIRMED RUNTIME FACT** | `ps -eo pid,lstart,command` & `logs/intraday_live_2026-12-18.log` |
