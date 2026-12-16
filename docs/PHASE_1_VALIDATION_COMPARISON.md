# Phase 1 Validation Comparison Report (Before vs. After)

**Generated:** 2026-12-15  
**Dataset ID:** `f768e3b3bad7a3e1` (Yahoo Finance `yfinance`, 5m candles, 30d lookback, 8 NSE symbols)  
**Symbols & Bars:** `RELIANCE.NS` (1558), `TCS.NS` (1557), `INFY.NS` (1557), `HDFCBANK.NS` (1558), `SBIN.NS` (1554), `ITC.NS` (1559), `TATASTEEL.NS` (1561), `SUZLON.NS` (1560)  
**Capital:** ₹100,000.00 (₹12,500 allocated per symbol)  
**Transaction Costs & Slippage:** `CostModel` (brokerage, STT, NSE txn, SEBI, GST, stamp duty) + `0.05%` adverse slippage per leg  

> **Honesty & No-Fabrication Statement:** Both modes were executed on the exact same fetched historical dataset (`f768e3b3bad7a3e1`) without modifying any strategy parameters or cherry-picking symbols. Every Phase 1 run is stored in `.experiments/experiments.db`.

---

## 1. Summary Comparison (Same Dataset, Before vs. After Phase 1 Corrections)

**BEFORE (Legacy Semantics):** `fill_mode="same_close"`, `intraday_square_off=False`, `enforce_cash_cap=False` (positions carried across nights/weekends, hidden margin leverage allowed, same-bar close fills).  
**AFTER (Phase 1 Corrected Semantics):** `fill_mode="next_open"`, `intraday_square_off=True` (15:15 IST), `enforce_cash_cap=True`, daily IST `RiskLimits` reset, strategy `_in_position` resync after stops/EOD/rejections, timestamp-aligned combined curve, corrected `Profit Factor` / `Sortino` / holding bars.

| Strategy (Profile) | Mode | Return | Trades | Win Rate | PF | Sharpe | Max DD | Avg Hold (bars) | WF Profitable | MC P(Profit) | Gate Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **`vwap_mean_reversion`** (balanced) | Before | -5.05% | 88 | 34.1% | 0.51 | -5.60 | 6.21% | 22.1 | 30.0% | 2.1% | REJECTED |
| **`vwap_mean_reversion`** (balanced) | **After** | **-3.21%** | **104** | **32.7%** | **0.27** | **-15.39** | **3.32%** | **13.1** | **25.0%** | **0.0%** | **REJECTED** |
| **`opening_range_breakout`** (balanced) | Before | -1.51% | 50 | 14.0% | 0.79 | -0.94 | 5.17% | 121.7 | 27.5% | 27.9% | REJECTED |
| **`opening_range_breakout`** (balanced) | **After** | **-0.77%** | **86** | **39.5%** | **0.81** | **-2.41** | **1.73%** | **28.0** | **37.5%** | **19.4%** | **REJECTED** |
| **`momentum_scalper`** (balanced) | Before | -8.99% | 191 | 15.7% | 0.48 | -9.28 | 9.04% | 9.1 | 12.5% | 0.2% | REJECTED |
| **`momentum_scalper`** (balanced) | **After** | **-9.94%** | **454** | **18.1%** | **0.29** | **-28.62** | **9.97%** | **7.2** | **5.0%** | **0.0%** | **REJECTED** |
| **`sma_crossover`** (balanced) | Before | -6.50% | 183 | 21.3% | 0.66 | -5.27 | 7.63% | 15.0 | 25.0% | 4.2% | REJECTED |
| **`sma_crossover`** (balanced) | **After** | **-6.70%** | **355** | **20.6%** | **0.44** | **-16.39** | **6.71%** | **11.5** | **17.5%** | **0.0%** | **REJECTED** |
| **`momentum_scalper`** (aggressive) | Before | -10.55% | 41 | 7.3% | 0.06 | -13.32 | 10.55% | 4.1 | 7.5% | 0.0% | REJECTED |
| **`momentum_scalper`** (aggressive) | **After** | **-10.07%** | **489** | **14.9%** | **0.27** | **-29.19** | **10.07%** | **4.9** | **0.0%** | **0.0%** | **REJECTED** |

*(Note: Historical Phase 0 `.txt` files from July 2026 covered an earlier 30-day window and showed `avg_holding_bars` of `1930.0` for ORB and `1250.6` for VWAP due to overnight/weekend carry and wall-clock counting.)*

---

## 2. Phase 1 Detailed Diagnostics (After Mode)

### 2.1 Execution, Turnover & Transaction Cost Drag

| Strategy (Profile) | EOD Square-Offs | Exposure | Turnover | Total Costs (₹) | Sortino |
|---|---:|---:|---:|---:|---:|
| `vwap_mean_reversion` (balanced) | 24 | 10.89% | 24.43x | ₹1,294.98 | -18.55 |
| `opening_range_breakout` (balanced) | 38 | 19.28% | 20.64x | ₹1,094.19 | -3.35 |
| `momentum_scalper` (balanced) | 47 | 26.07% | 103.84x | ₹5,505.48 | -34.72 |
| `sma_crossover` (balanced) | 66 | 32.74% | 82.50x | ₹4,374.02 | -21.37 |
| `momentum_scalper` (aggressive) | 32 | 18.58% | 111.23x | ₹5,897.08 | -34.57 |

### 2.2 Cost & Slippage Sensitivity (0.5x to 2.0x)

| Strategy (Profile) | 0.5x Return (Costs) | 1.0x Return (Costs) | 1.5x Return (Costs) | 2.0x Return (Costs) |
|---|---|---|---|---|
| `vwap_mean_reversion` (balanced) | -2.00% (₹647.60) | -3.21% (₹1,294.98) | -4.61% (₹1,952.00) | -5.82% (₹2,557.99) |
| `opening_range_breakout` (balanced) | **+0.33%** (₹551.76) | -0.77% (₹1,094.19) | -2.02% (₹1,632.50) | -3.09% (₹2,162.43) |
| `momentum_scalper` (balanced) | -7.24% (₹3,549.77) | -9.94% (₹5,505.48) | -10.24% (₹5,763.23) | -10.13% (₹5,517.46) |
| `sma_crossover` (balanced) | -3.00% (₹2,310.14) | -6.70% (₹4,374.02) | -9.24% (₹5,593.69) | -10.09% (₹5,709.03) |
| `momentum_scalper` (aggressive) | -9.66% (₹5,198.32) | -10.07% (₹5,897.08) | -10.10% (₹5,575.77) | -10.16% (₹5,475.56) |

### 2.3 Causal Market-Regime Breakdown

- **`vwap_mean_reversion` (balanced):** `RANGING`: 69 trades, 33.3% WR, -₹2,212.63; `TRENDING_DOWN`: 34 trades, 32.4% WR, -₹887.20; `WARMUP`: 1 trade, 0.0% WR, -₹114.60.
- **`opening_range_breakout` (balanced):** `RANGING`: 46 trades, 39.1% WR, -₹257.85; `TRENDING_UP`: 37 trades, 35.1% WR, -₹665.42; `TRENDING_DOWN`: 1 trade, 100.0% WR, +₹103.23; `WARMUP`: 2 trades, 100.0% WR, +₹47.85.
- **`momentum_scalper` (balanced):** `RANGING`: 410 trades, 16.8% WR, -₹9,505.92; `TRENDING_UP`: 29 trades, 37.9% WR, -₹12.14; `TRENDING_DOWN`: 15 trades, 13.3% WR, -₹426.81.
- **`sma_crossover` (balanced):** `RANGING`: 332 trades, 20.5% WR, -₹6,436.63; `TRENDING_UP`: 19 trades, 21.1% WR, -₹275.47; `TRENDING_DOWN`: 4 trades, 25.0% WR, +₹10.24.
- **`momentum_scalper` (aggressive):** `RANGING`: 394 trades, 13.7% WR, -₹8,110.53; `TRENDING_UP`: 45 trades, 28.9% WR, -₹662.22; `TRENDING_DOWN`: 44 trades, 11.4% WR, -₹1,139.89; `WARMUP`: 6 trades, 16.7% WR, -₹159.42.

---

## 3. Key Quantitative Findings (Why Strategies Currently Fail)

1. **Daily Risk Reset Unmasked True Scalper Churn:** Fixing the daily-loss reset (`BUG-005`) and strategy `_in_position` desync (`BUG-004`) revealed the true behavior of `momentum_scalper`: instead of halting permanently after 41 trades, it generated **454–489 trades** (103x–111x turnover), incurring **₹5,505–₹5,897** in transaction costs alone (~5.5%–5.9% of total capital), and hit the hard `10%` `MAX_DRAWDOWN` circuit breaker across all 8 symbols.
2. **Overwhelming Whipsaw in Ranging Markets:** 80%–93% of `momentum_scalper` and `sma_crossover` entries fired during `RANGING` regimes (`WR 13.7%–20.5%`), losing ₹6,437–₹9,506 in chop. Even in `TRENDING_UP`, win rates were only 21%–38%.
3. **Cost Sensitivity:** `opening_range_breakout` is the closest to breakeven (-0.77%, PF 0.81, +0.33% at 0.5x costs) and had positive performance on `SBIN.NS` (+2.53%, PF 1.94) and `HDFCBANK.NS` (+1.46%, PF 1.38), showing that lower turnover (~20x vs 111x) drastically reduces cost drag — though it still fails research gates overall (`REJECTED`).
4. **All 5 Existing Baselines Are Honestly `REJECTED`:** None pass the Phase 1 research gates (`PF > 1.20`, `Sharpe > 1.0`, `WF >= 60%`, `MC >= 70%`). Phase 2 must investigate structural strategy improvements (regime gating, entry/exit mechanics, ATR stop placement, and new candidate strategies) rather than parameter curve-fitting.
