# UPSHOT — Intraday Validation Framework

**Scope:** **INTRADAY ENGINE ONLY** | **Holdout Protection:** Sealed holdout (`2025-07-01..2026-12-16`) remains strictly untouched — never loaded for strategy design, parameter tuning, exit selection, or allocator optimization.

---

## 1. Respecting Historical Evidence
Prior Phase 0 intraday OOS tests showed negative returns for 4 of 5 strategies (`ORB −1.03%`, `Momentum −4.05%`, `SMA −4.85%`, `Momentum Agg −6.25%`) and only marginal `VWAP +0.34%` (PF `1.03`). **No intraday strategy, exit rule, or allocator is assumed profitable.** Every component must earn promotion through rigorous out-of-sample monetary evidence net of exact Upstox intraday fees.

---

## 2. Chronological, Purged & Embargoed Walk-Forward Design
- **Data Resolution:** 5-minute & 15-minute NSE OHLCV with **real volume** + NIFTY 50 & sector benchmarks (strictly pre-cutoff history `<= 2025-06-30` for research datasets).
- **Split Architecture:**
  - Rolling chronological windows: e.g., **60 trading days Train -> 20 trading days Validation -> 20 trading days OOS Test**, stepped forward continuously.
  - **Purging & Embargo:** Purge overlapping indicator warmup edges and enforce a 1-session embargo between Train and Validation/Test so overnight gap/volatility clustering does not leak.
- **No Iterative Peeking:** Parameters selected strictly on Train; Validation picks architecture variant (e.g., E0 vs E2 exit); final frozen configuration evaluated across all rolling OOS Test windows combined.

---

## 3. Primary Metric Suite (Absolute Net INR First!)

Never optimise win rate or capital utilisation in isolation:
- **Primary Objective:** **Net Realised INR Profit** (after exact [`CostModel.upstox_intraday()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L58-L70) + slippage).
- **Daily P&L Distribution:** Mean, median, standard deviation, skewness, `p5 / p25 / p50 / p75 / p95`, and **Expected Shortfall (`CVaR_95`)**.
- **Per-Trade Economics:** Expected net INR/trade, expected net profit per rupee deployed, **Profit Factor**, **Win/Loss Payoff Ratio** (`avg_win / avg_loss`), gross-to-net fee retention ratio (`net_profit / gross_profit`).
- **Risk & Drawdown:** Max intraday drawdown, peak-to-trough multi-day drawdown, consecutive loss streaks (via [`backtesting/monte_carlo.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/monte_carlo.py) trade-sequence resampling, `N = 2,000`).
- **Deployment & Capture:** Avg/peak capital utilisation, **opportunity capture rate** (`captured_MFE / available_MFE`), and missed-opportunity net INR cost.

---

## 4. Required Robustness & Stress Tests

| Test | Protocol | Pass Requirement |
|---|---|---|
| **Cost & Slippage Stress** | Exact `CostModel.upstox_intraday()` at `0.5×`, `1.0×`, `1.5×`, `2.0×` slippage (`2.5 / 5 / 7.5 / 10 bps`/side) | Positive net INR expectancy at `1.0×` and non-catastrophic at `1.5×` |
| **Regime Stratification** | Separate metrics for `TRENDING_UP`, `TRENDING_DOWN`, `SIDEWAYS`, `HIGH_VOLATILITY`, `ABNORMAL` | No single blow-up regime; strategy restricted to regimes with positive edge |
| **Parameter Stability** | 2D neighborhood sensitivity sweep (`±20%` around chosen params) | Broad plateau of positive returns, **not** an isolated spike |
| **Block Bootstrap CIs** | `N = 1,000` stationary block resamples (block = 5 sessions) | `95%` CI reported for Net INR, Sharpe, Expectancy, and `Δ` vs. baseline |
| **Capacity & Liquidity** | Cap simulated ticket at `0.5%` of 5m bar traded value | Profitability survives realistic fill capacity |
| **Controlled Ablations** | Same data & signals across: (a) Strategies, (b) Exits E0–E4, (c) Allocators (Inv-Vol vs Utility vs Kelly), (d) Trailing profit-protection ratchet ON vs OFF | Each added layer must demonstrate incremental net OOS INR value! |

---

## 5. Statistical Promotion Gates (Before Live Sandbox Cutover)
1. **Minimum Sample Size:** `≥ 100` independent OOS trades spanning `≥ 3` distinct market regimes / rolling windows (never promote on 10–30 trades!).
2. **Positive Cost-Adjusted Edge:** Positive OOS Net Realised INR Profit, Profit Factor `≥ 1.25` (net of `CostModel.upstox_intraday()` + `5 bps`/side), positive mean net expectancy per trade.
3. **Drawdown & Tail Safety:** Max drawdown `< 10%`, zero breached `3.0%` daily loss limits, acceptable `CVaR_95`.
4. **Honest Reporting:** Every test report must clearly separate **historical backtest**, **simulated Sandbox fill**, and **actual exchange execution** (zero live-profitability claims from Sandbox alone).
