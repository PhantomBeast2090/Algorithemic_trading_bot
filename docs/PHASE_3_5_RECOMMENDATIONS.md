# Phase 3.5 Quantitative Recommendations & Pre-Phase 4 Gate

**Based strictly on 4.19-year NSE empirical findings ([`PHASE_3_5_VALIDATION_REPORT.md`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/PHASE_3_5_VALIDATION_REPORT.md)). Zero thresholds were tuned during Phase 3.5; every item below is an evidence-backed engineering hypothesis to test sequentially.**

---

## 1. Prioritized Structural Upgrades Before Phase 4 ML Models

### P0 — Convert Cross-Strategy Challenges Into Hard Vetoes / Hurdle Elevators
- **Evidence:** Unchallenged BUYs (`N=74`) averaged **`+0.425%`** net vs. **`-0.719%`** net on challenged BUYs (`N=180`), a `+1.14%` net separation per trade.
- **Recommendation:** In Loop D (`StrategyIntelligenceAgent`), require challenged proposals either to pass an elevated net-EV hurdle (e.g., `+2.0%` instead of `+0.75%`) or veto entries carrying high-severity (`>= 0.40`) stretch/overhead-resistance/weak-sector challenges rather than merely applying a minor ranking score deduction.

### P0 — Increase Minimum Delivery Ticket Size or Separate Swing vs. Delivery Cost Structure
- **Evidence:** `₹23.60` sell DP fee + capped brokerage + STT caused **`~0.90%` (`₹113.74`)** average cost drag per `₹15k` position (`₹28,889.42` total across 254 trades). At `0.5x` cost drag, the collective network achieved PF `1.049` (`+₹3,238.47`).
- **Recommendation:** Enforce minimum delivery position notionals (`>= ₹25,000–₹35,000` per concentrated conviction slot, reducing flat `₹23.60` DP drag from `0.18%` to `<= 0.08%`) and test wider swing targets/horizons (`20–30d`, where unconditional holding sensitivity rose to `+0.336%` net) instead of tight stops that churn at `12.2d`.

### P1 — Fix Over-Sticky `TRENDING_BULL` Classification in Loop B (`MarketState`)
- **Evidence:** Loop B classified **`244` of `254` (`96.1%`)** collective trades as `TRENDING_BULL`, including the `2024-02 .. 2026-03` sideways/correction periods that lost `-₹27,055` (`-1.7%` avg per trade).
- **Recommendation:** Tighten `TRENDING_BULL` vs. `SIDEWAYS_RANGE` / `WEAKENING_TRANSITION` thresholds in `ContinuousMarketIntelligenceAgent` using intermediate 50d/20d benchmark slope + breadth `< 55%` weightings, so choppy consolidation regimes accurately shift capital away from continuation longs.

### P1 — Re-Anchor Entry Timing & Stop Geometry Against Stretch (`HIGH` Confidence Failure)
- **Evidence:** `HIGH` confidence selections (`>0.85`, high 63d $R^2$ + high 21d RS) had the lowest win rate (`36.05%`) and highest MAE (`5.74%`), and `5d`/`10d` post-entry net returns were deeply negative (`-0.96%` / `-0.88%`).
- **Recommendation:** Separate trend-qualification (`R^2 > 0.50`, above SMA50/200) from **entry timing** — enter trend leaders on controlled pullbacks (`RSI <= 55` / `-0.5 <= Z20 <= +1.0` rather than chasing `+7%..+12%` extended highs), paired with `2.5x–3.0x ATR` initial stops or `30d` time-stop horizons.

### P1 — Calibrate Empirical Win Probabilities & Fix `breakout` / `vol_shock` Blind Spots
- **Evidence:** Modeled `P(win)` averaged `60.9%` vs. `40.2%` realized (`Brier 0.2909`); `breakout` yielded `0` trades under fixed ATR-target math; `loopc_reject:market_vol_shock` excluded `N=150` setups averaging **`+4.669%`** 20d net return.
- **Recommendation:** Replace ad-hoc `0.44 + 0.16*R^2` formulas with empirical regime-conditioned win-rate & return quantile priors fitted strictly on **in-sample training folds**; permit selective `MeanReversionPullbackStrategy` evaluation on large caps during elevated-volatility washouts rather than blanket blocking all stocks when index `vol_20d` spikes.

### P2 — Prune or Merge Overlapping Strategies
- **Evidence:** `momentum_continuation` and `relative_strength` overlapped `0.716` (Jaccard). `mean_reversion` had `-0.899` correlation with `relative_strength`.
- **Recommendation:** Consolidate redundant momentum/RS trend rules into one pullback-timed trend sleeve, recalibrate `breakout`, and expand `mean_reversion` pullback coverage so competing strategies genuinely specialize rather than duplicating signals.

---

## 2. Gating Criteria Before Proceeding to Phase 4 (ML Ensembles) & Execution

1. **Stay Strictly in Shadow Mode (`UPSTOX_SANDBOX=True`, 0 orders):** Do not enable autonomous or live CNC signal execution from Phase 3 rules while PF remains `< 1.20`.
2. **Pre-Phase 4 Baseline Benchmark:** Re-run `run_comprehensive_validation()` cleanly after implementing P0/P1 structural fixes (evaluating strictly on training/pre-holdout folds, preserving an untouched final holdout year) until statistical expectancy demonstrates non-negative cost-adjusted net edge (`95% CI` beating random `20d` baseline and `Brier < 0.24`).
3. **Phase 4 ML Role:** Lightweight CPU ML models (`PredictorProtocol`) must predict calibrated return distributions and probability of profit *relative to random/trend baselines* using clean out-of-fold validation — **not** rescue negative-EV rules by overfitting parameters.
