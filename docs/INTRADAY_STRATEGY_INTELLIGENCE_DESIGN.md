# UPSHOT — Intraday Strategy Intelligence Design

**Scope:** **INTRADAY ENGINE ONLY** (Zero impact on CNC swing strategies).  
**Status:** Architecture & Selection Blueprint Only (`UPSTOX_SANDBOX=true`, no code edits).

---

## 1. Complete Audit of Existing Intraday Strategies

Verified directly from [`strategies/registry.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/registry.py) and `strategies/*.py`:

| Strategy | Family | Rec. Interval | Registry Status | Short Support? | Audit Verdict |
|---|---|---|---|---|---|
| `opening_range_breakout` | `breakout` | **`15m`** *(run on `5m` Dec 18!)* | `VALIDATION` | No | **Retain & Upgrade** (test `15m` vs `5m` + retest confirmation + RVOL + short breakdown) |
| `volume_volatility_breakout` | `breakout` | `15m` / `1d` | `BACKTESTING` | No | **Retain & Upgrade** (blocked today by `volume=0`; prime beneficiary of WSS v3) |
| `donchian_breakout` | `breakout` | `15m` / `1d` | `BACKTESTING` | No | **Retain for OOS Test** (add RVOL & short-side breakdown) |
| `ema_trend_following` | `trend` | `15m` / `1d` | `BACKTESTING` | No | **Retain for OOS Test** (combine with pullback entry vs. chase) |
| `rsi_mean_reversion` | `mean_reversion` | `15m` / `1d` | `BACKTESTING` | No | **Retain strictly for `SIDEWAYS` / `LOW_VOL`** (range regimes only) |
| `vwap_mean_reversion` | `mean_reversion` | `5m` / `15m` | `REJECTED` | No | **Quarantine & Redesign** (requires real WSS VWAP volume + regime gate + fade confirmation) |
| `momentum_scalper` | `trend` | `15m` | `REJECTED` | No | **Retire / Quarantine** (`−4.05%` to `−6.25%` OOS; crushed by Upstox MIS fees & whipsaw) |
| `sma_crossover` | `trend` | `15m` / `1d` | `REJECTED` | No | **Retire / Quarantine** (`−4.85%` OOS, `13.5%` WR; lagging crossover unsuitable for intraday) |
| `pairs_trading` | `pairs` | `15m` / `1d` | Unwired | **Yes** (`ENTER_SHORT_SPREAD`) | **Defer** (separate dual-leg execution risk; Phase I-4+ once single-leg shorting works) |

### Audit of Existing Selector & Regime Classifier
- **[`strategies/regime.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/regime.py) (`MarketRegimeClassifier`):** Sound causal statistical design (ADX/+DI/-DI, Kaufman ER, EMA slope, ATR%, short/long vol ratio, shock z-score, volume drought). **Gap:** volume-drought check is distorted when `volume=0`.
- **[`strategies/selector.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/selector.py) (`StrategySelector` + `AdaptiveSelectorStrategy`):** Well-structured with explicit `NO_TRADE` support and `RegimePerformanceTable`, **but:**
  1. **Not wired** in [`backend/cli.py:2470`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2470) (CLI instantiates one static strategy).
  2. `min_avg_volume = 1000.0` would block **100% of trades** under `/market-quote/ltp` (`volume=0`).
  3. Scoring uses hand-weighted heuristics rather than calibrated net expectancy in INR / bps.
  4. `RegimePerformanceTable.from_regime_breakdowns()` defaults `avg_notional=12_500.0` (wrong for `₹25k` tickets and doesn't penalize estimation uncertainty on small `trades=5`).

---

## 2. Target Intraday Strategy Portfolio (Quality Over Quantity)

Active intraday strategy roster (all must pass OOS walk-forward gates Net of `CostModel.upstox_intraday()` before live promotion):

1. **Opening Range Breakout v2 (`orb_retest_v2`, Long + Short):** First 15m/30m range; requires time-of-day `RVOL >= 1.5`, clean sector breadth alignment, and optional pullback-retest vs. direct break (tested head-to-head OOS).
2. **Volatility-Expansion Breakout (`vol_exp_breakout_v2`, Long + Short):** NR/squeeze compression followed by range `> 1.5×ATR` + volume surge (`RVOL >= 1.8`).
3. **Pullback Trend Continuation (`rs_pullback_trend`, Long + Short):** Stocks leading/lagging Nifty & sector by `> 1.0%` intraday pulling back to intraday EMA20/VWAP with shrinking counter-volume, then resuming.
4. **Calibrated Mean Reversion (`vwap_rsi_reversion_v2`, Long + Short):** Enabled **exclusively** when `MarketRegime` is `SIDEWAYS` / `LOW_VOLATILITY` and Nifty breadth is non-trending; requires Z-score exhaustion + reversal bar confirmation (never blindly fades a trend day!).
5. **Statistical Pairs (Optional Later Track):** Only after single-leg two-way MIS execution and spread capture are proven reliable.

**Quarantined (Disabled by Default):** `sma_crossover`, raw `momentum_scalper`, `momentum_scalper_aggressive`.

---

## 3. Dynamic Strategy Competition & Selection Rules

For every `IntradayOpportunityCandidate`, eligible strategies compete in a unified framework:

```mermaid
flowchart TD
    CAND["IntradayOpportunityCandidate<br/>(Long or Short)"] --> REG["Regime & Sector Gate<br/>(TRENDING_UP/DOWN, SIDEWAYS,<br/>HIGH_VOL, ABNORMAL -> NO_TRADE)"]
    REG --> DEG["Degradation Breaker<br/>(Rolling OOS DD / Expectancy<br/>Decay Check)"]
    DEG --> COST["Cost-vs-Payoff Gate<br/>(CostModel.upstox_intraday +<br/>Live L1 Spread)"]
    COST --> CAL["Calibrated Expectancy Estimator<br/>(Train-Frozen Calibration ONLY;<br/>Never Raw Technical Score!)"]
    CAL -->|"E[Net INR] > Hurdle"| OUT["IntradayStrategyProposal"]
    CAL -->|"Insufficient Edge"| NT["NO_TRADE (Logged for Attribution)"]
```

### Mandatory Anti-Overfitting & Calibration Rules
1. **No Uncalibrated Confidence Scores:** Raw indicator scores (`0..1`) cannot be plugged into sizing or Kelly formulas. Every strategy must use either:
   - An empirically validated calibrator (`Brier` strictly better than constant base rate on validation data), **or**
   - A conservative shrinkage prior anchored to the **lower confidence bound** of its train-calibrated `RegimePerformanceEntry` expectancy.
2. **Minimum Sample Shrinkage:** Require `N >= 30` independent OOS trades per `(strategy, regime)` bucket for full weight; smaller samples shrink heavily toward `0` expectancy (preventing lucky 5-trade streaks from dominating capital).
3. **Automatic Strategy Degradation Circuit Breaker:** If a strategy's live/shadow rolling 20-trade net expectancy falls meaningfully below its validated OOS floor or its rolling drawdown breaches its threshold, transition it automatically to `SHADOW_ONLY` until reviewed.
4. **First-Class `NO_TRADE` Output:** On choppy, narrow, low-RVOL, or `ABNORMAL` shock sessions, selecting `NO_TRADE` is a **win** — preserving capital for high-edge days.
