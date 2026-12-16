# Phase 2.1 — Diagnostic Analysis of Existing Strategies

**Date:** 2026-12-15  
**Scope:** Strictly **Train slice (60% chronological)** over 58 days across 12 liquid NSE equities (`RELIANCE.NS`, `TCS.NS`, `INFY.NS`, `HDFCBANK.NS`, `SBIN.NS`, `ITC.NS`, `TATASTEEL.NS`, `SUZLON.NS`, `ICICIBANK.NS`, `AXISBANK.NS`, `NTPC.NS`, `ONGC.NS`) at `5m` (~1,697 bars/symbol) and `15m` (~575 bars/symbol). Validation (20%) and Holdout (20%) slices were **untouched** during this diagnostic.  
**Execution Assumptions:** `next_open` fills, `15:15 IST` intraday EOD square-off, `CostModel` + `0.05%` slippage per leg (round-trip friction = **~20.6 bps** = `10.6 bps` statutory/brokerage fees + `10.0 bps` slippage).

---

## 1. Gross vs. Net Performance Decomposition

| Strategy (Profile) | Tf | Gross Ret (PF / WR) | Net Ret (PF / WR) | Gross bps/trade | Friction bps/trade | Net bps/trade | Avg MFE / MAE (ATR) | Root Causes |
|---|---:|---|---|---|---|---|---|---|
| `vwap_mean_reversion` (bal) | 5m | -0.49% (0.87 / 46.7%) | -3.55% (0.34 / 39.9%) | **-2.7** | 20.6 | -23.3 | 1.39 / 1.76 | `NEGATIVE_GROSS_SIGNAL`, `HIGH_STOP_OUT_RATE`, `PREMATURE_STOP_ON_WINNERS` |
| `opening_range_breakout` (bal) | 5m | **+2.52%** (1.66 / 45.0%) | -0.59% (0.89 / 37.4%) | **+17.1** | 20.6 | -3.5 | 2.56 / 1.82 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `HIGH_STOP_OUT_RATE`, `RANGING_WHIPSAW` |
| `momentum_scalper` (bal) | 5m | +1.99% (1.24 / 33.9%) | -9.76% (0.28 / 18.3%) | **+2.0** | 20.6 | -18.6 | 1.32 / 1.25 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `RANGING_WHIPSAW` |
| `sma_crossover` (bal) | 5m | +1.96% (1.28 / 41.7%) | -7.08% (0.43 / 24.9%) | **+4.2** | 20.6 | -16.4 | 1.78 / 1.48 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `RANGING_WHIPSAW` |
| `momentum_scalper` (agg) | 5m | +2.33% (1.21 / 31.5%) | -10.15% (0.16 / 12.4%) | **-2.3** | 20.6 | -22.8 | 0.90 / 1.20 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `RANGING_WHIPSAW` |
| `vwap_mean_reversion` (bal) | 15m | -0.31% (0.89 / 52.8%) | -2.39% (0.39 / 43.8%) | **-5.7** | 20.6 | -26.3 | 1.03 / 1.33 | `NEGATIVE_GROSS_SIGNAL`, `RANGING_WHIPSAW`, `INVERTED_PAYOFF` |
| `opening_range_breakout` (bal) | 15m | **+2.35%** (2.16 / 58.5%) | **+0.43%** (1.15 / 47.2%) | **+24.9** | 20.6 | **+4.3** | 1.76 / 1.29 | `RANGING_WHIPSAW` |
| `momentum_scalper` (bal) | 15m | +1.26% (1.45 / 40.3%) | -2.35% (0.54 / 27.9%) | **+7.1** | 20.6 | -13.5 | 1.12 / 1.03 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `PREMATURE_STOP_ON_WINNERS`, `RANGING_WHIPSAW` |
| `sma_crossover` (bal) | 15m | +0.82% (1.23 / 48.0%) | -2.28% (0.57 / 32.2%) | **+6.0** | 20.6 | -14.6 | 1.36 / 1.29 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `RANGING_WHIPSAW` |
| `momentum_scalper` (agg) | 15m | +2.53% (1.60 / 40.6%) | -3.96% (0.53 / 26.8%) | **+7.6** | 20.6 | -13.0 | 1.21 / 1.03 | `COST_DRAG_EXCEEDS_GROSS_EDGE`, `RANGING_WHIPSAW` |

---

## 2. Structural Explanation: Why Each Strategy Succeeds or Fails

### A. The Friction-to-Horizon Law (Core Finding)
On NSE intraday equities, realistic round-trip execution friction (`CostModel` fees + 5 bps/side slippage) averages **~20.6 bps per trade**. Any strategy whose average gross trade move is below ~21 bps is **mathematically negative expectancy** regardless of win rate:
- Moving from `5m` to `15m` immediately reduces trade frequency by ~3–4x and raises gross bps/trade from `+2..+17 bps` to `+6..+25 bps`, flipping `opening_range_breakout` net positive on Train (`+0.43%`, Sharpe `1.63`).
- However, fast-churn strategies (`momentum_scalper`, `sma_crossover`) still extract only `+6..+8 bps` gross per trade on `15m`—less than half of the `20.6 bps` hurdle.

### B. Strategy-by-Strategy Diagnosis
1. **Momentum Scalper (`momentum_scalper`):**
   - *Signal & Turnover:* Fires 700 (`5m` bal) to 591 (`5m` agg, truncated early by 10% drawdown halt; 1,576 gross signals!) trades in ~35 trading days. Gross PF is `1.21–1.60`, proving the EMA cross captures tiny positive drift (`+2–7 bps`), **but transaction costs + slippage completely overwhelm it**.
   - *Exit & Regime Failure:* `80%–90%` of entries occur in `RANGING` regimes (`WR 13.8%–28.7%`). Signal exits (`cross_down`) lose money overall (`13%` WR) because by the time EMA3 crosses below EMA9, a 2-bar bounce has already reversed.
2. **SMA Crossover (`sma_crossover`):**
   - *Signal & Regime:* Enters in `RANGING` regimes 90%+ of the time (`545/571` on `5m`, `180/199` on `15m`), losing `-₹6,851` (`5m`) and `-₹2,329` (`15m`) in chop. Notably, on `15m` during `TRENDING_UP`, it achieved **53.3% WR, +₹203.79, PF 1.77** (`15` trades)—confirming that lack of trend/ADX gating is its primary defect.
3. **VWAP Mean Reversion (`vwap_mean_reversion`):**
   - *Why it fails even grossly (-2.7 to -5.7 bps gross):* Inverted payoff (`avg MFE 1.03–1.39 ATR` vs `avg MAE 1.33–1.76 ATR`). Signal exits back to VWAP have a **100% win rate** (avg `+₹24.64` on `5m`, `+₹31.10` on `15m`), **but** `stop_loss` exits (104/203 trades on `5m`, avg `-₹49.19`; 40/128 on `15m`, avg `-₹77.63`) erase all VWAP-reversion gains. It buys dips without requiring uptick confirmation or macro trend support, catching falling knives.
   - *Premature stops:* `26.0%` of `5m` stop-outs had already moved `+1.0 ATR` in favor (`stopped winners`), showing `15:15` EOD / `2.0x ATR` stop interacts poorly with late-day VWAP drift.
4. **Opening Range Breakout (`opening_range_breakout`):**
   - *Strongest baseline:* Generates `+17.1 bps` gross on `5m` (`PF 1.66`) and `+24.9 bps` gross on `15m` (`PF 2.16`), surviving fees on `15m` (`+0.43%` net, `PF 1.15`).
   - *Why it bleeds on 5m and stagnates on 15m:* `RANGING` entries (`95/171` on `5m`, `73/123` on `15m`) lose money (`PF 0.68` and `0.86`), whereas `TRENDING_UP` entries are profitable (`PF 1.24` on `5m`, `PF 1.63` on `15m`). Entries taken in the `MID_ATR` volatility tercile outperform both `LOW_ATR` (dead chop) and `HIGH_ATR` (exhausted gaps / wide stops). Morning entries (`09:15–10:15`) outperform late-day entries (`13:30–15:15`).

---

## 3. Implications for Phase 2 Design

1. **Do NOT tune parameters on `5m` EMA scalping**—short-horizon crossovers face an insurmountable ~21 bps cost barrier on cash NSE equities.
2. **Focus Phase 2 candidates on multi-hour / swing holding horizons (`15m` intraday trend/breakout and `1d` daily swing/pairs)** where expected gross moves (`50–250 bps`) comfortably exceed `20.6 bps` friction.
3. **Require regime alignment + liquidity/cost hurdles** in `MarketRegimeClassifier` and `StrategySelector` so strategies trade `TRENDING_UP` / `SIDEWAYS` selectively and choose **NO_TRADE** during `RANGING` chop or `ABNORMAL` conditions.
