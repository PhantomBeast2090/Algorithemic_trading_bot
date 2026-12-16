# Phase 2 — Market Regime Classification & Strategy Selection Engine

**Date:** 2026-12-15  
**Modules:** [regime.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/regime.py), [selector.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/selector.py), [registry.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/registry.py)

---

## 1. Multi-Dimensional Market Regime Classifier (`MarketRegimeClassifier`)

The classifier separates **trend structure** from **volatility / abnormal conditions** using strictly causal streaming indicators (`ADX`, `EMA`, `ATR`, `RegimeDetector` Kaufman Efficiency Ratio, `RealizedVolatility`):

| Regime (`MarketRegime`) | Trigger Condition | Interpretation |
|---|---|---|
| `ABNORMAL` | Return shock `|z| >= 4.0`, OR `vol_ratio >= 2.5`, OR single-bar range `>= 8%`, OR sudden zero-volume drought | Circuit/news/data anomaly — `is_favorable = False` (blocks all new entries) |
| `HIGH_VOLATILITY` | `vol_ratio = short_vol / long_vol >= 1.6` while trend is `SIDEWAYS` | Volatile chop — breakout strategies permitted only if aligned; mean reversion/scalping penalized |
| `TRENDING_UP` | `ADX >= 22.0`, `+DI > -DI`, `EMA slope >= 0`, and (`ER >= 0.30` or `|slope| > 0.02%`) | Directional uptrend — ideal for trend-following & breakouts |
| `TRENDING_DOWN` | `ADX >= 22.0`, `-DI > +DI`, `EMA slope <= 0`, and (`ER >= 0.30` or `|slope| > 0.02%`) | Directional downtrend — long-only strategies stay flat |
| `LOW_VOLATILITY` | `vol_ratio <= 0.65` while `SIDEWAYS` | Volatility compression — favors mean reversion or breakout anticipation |
| `SIDEWAYS` | Default when neither trending nor extreme vol | Range-bound chop — blocks pure trend/momentum followers |

Every update emits a `MarketRegimeSnapshot` with `primary_regime`, `trend_regime`, `volatility_regime`, `adx`, `plus_di`, `minus_di`, `efficiency_ratio`, `ma_slope_pct`, `atr_pct`, `realized_vol_ann`, `vol_ratio`, `is_favorable`, and `confidence` (`0.0..1.0`).

---

## 2. Strategy Selection Engine (`StrategySelector` & `AdaptiveSelectorStrategy`)

`StrategySelector.select(context)` evaluates each candidate deterministically and is explicitly capable of returning **`NO_TRADE`**:

1. **Global No-Trade Gates:**
   - Risk halted (`context.is_halted`)
   - No open position slots (`open_slots <= 0`) or zero risk budget
   - `ABNORMAL` or unfavorable regime (`not regime.is_favorable`)
   - Illiquid tape (`avg_volume < min_avg_volume`)
   - Volatility out of bounds (`atr_pct` outside `[min_atr_pct, max_atr_pct]`)
2. **Per-Candidate Eligibility Gates:**
   - Regime compatibility (`primary_regime not in blocked_regimes` and in `preferred_regimes`)
   - Recent degradation check (`is_degraded`, `rolling_drawdown_pct >= max_recent_drawdown_pct`, or `recent_win_rate < min_recent_win_rate`)
   - Historical regime edge from `RegimePerformanceTable` (calibrated strictly on Train history): checks `profit_factor >= min_regime_profit_factor` and net expectancy / cost-hurdle buffer when `trades >= min_regime_trades`
3. **Deterministic Scoring:**
   - Combines regime-alignment bonus (`+1.0`), regime confidence (`+0.5 * confidence`), historical PF (`+1.5 * (min(3, PF) - 1)`), expectancy bps (`[-1, +2]`), Sharpe (`[-1, +1.5]`), and a recent-drawdown penalty.
   - If no candidate survives or top score `< min_score_threshold`, returns **`NO_TRADE`** with `rejected_candidates` reasons logged for auditability.
4. **Live/Backtest Adapter (`AdaptiveSelectorStrategy`):**
   - Keeps every candidate strategy warm on every bar (`on_candle`), queries `StrategySelector` when flat, enters only if the winning candidate emits `ENTER_LONG`, and routes exits strictly from the active strategy unfiltered so open positions are never trapped by a regime shift.

---

## 3. Versioned Strategy Registry (`strategies/registry.py`)

Every strategy carries a `StrategySpec` with `name`, `version`, `family`, `preferred_regimes`, `blocked_regimes`, `recommended_intervals`, `hypothesis`, `status` (`StrategyStatus`), and profile factories:
- **Single-Symbol Strategies (8):** `opening_range_breakout`, `vwap_mean_reversion`, `momentum_scalper`, `sma_crossover`, `rsi_mean_reversion`, `donchian_breakout`, `ema_trend_following`, `volume_volatility_breakout`.
- **Pair Strategies (1):** `pairs_trading` (`PairStrategySpec`, via `create_pair_strategy()`).
- **CLI Commands:** `upshot strategies`, `upshot diagnose`, `upshot validate --regime-filter`, `upshot validate-pairs`.

---

## 4. Criteria for Introducing HMM / ML Regime Classifiers (Future Phase)

Consistent with Phase 2.3 ("Only introduce ML models when they demonstrate measurable incremental value"), an HMM or LightGBM regime model may replace or augment `MarketRegimeClassifier` **only** if:
1. It is trained strictly on chronological Train folds with purging & embargo (zero future bar leakage).
2. It improves out-of-sample Validation Sharpe by `>= +0.25` and reduces max drawdown vs. `MarketRegimeClassifier` across at least 100 OOS trades.
3. Its predictions remain deterministic, inspectable, and subject to `RiskManager` and `ABNORMAL` hard stops.
