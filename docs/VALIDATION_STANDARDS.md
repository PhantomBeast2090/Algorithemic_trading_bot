# Quantitative Validation Standards

**Purpose:** Define strict, leak-free rules for evaluating trading strategies in Upshot Trade so genuine statistical edge is separated from overfitting, execution artifacts, and sample noise.

---

## 1. Market Session & Execution Assumptions (NSE Intraday)

| Parameter | Standard |
|---|---|
| Exchange & Timezone | NSE Equity (`NSE_EQ`), `Asia/Kolkata` (IST, UTC+05:30) |
| Regular Session | `09:15` to `15:30` IST (Mon–Fri, excluding NSE holidays) |
| Intraday Square-Off | `15:15` IST (all open intraday positions closed; no new entries at/after `15:15`) |
| Fallback Boundary Close | Last available bar before a session date change or end of dataset |
| Default Fill Model | `next_open`: signal generated on bar `t` close executes at bar `t+1` open |
| Slippage | `0.05%` (`0.0005`) adverse on entry and exit (`entry * (1 + s)`, `exit * (1 - s)`) |
| Transaction Costs | `CostModel` (brokerage, STT sell-side, NSE txn fee, SEBI fee, 18% GST, stamp duty buy-side) |
| Stop-Loss Gap Rule | If `candle.open <= stop_price`, fill at `candle.open - slippage`; else if `candle.low <= stop_price`, fill at `stop_price - slippage` |
| Capital Constraints | Cash affordability cap enforced (`fill * qty + entry_cost <= cash`); no hidden leverage |

---

## 2. Data Quality & Anti-Leakage Rules

1. **Causal Indicators Only:** Indicators (`EMA`, `RSI`, `ATR`, `SessionVWAP`, `RegimeDetector`) update strictly bar-by-bar in chronological order using only bars `<= t`.
2. **Entry Bar Protection:** When `fill_mode="same_close"` is explicitly selected for diagnostics, trailing stops cannot ratchet on the entry bar itself, and `next_open` snapshots ATR from bar `t` (signal bar) rather than peeking at bar `t+1`.
3. **Candle Sanitization:** Bars with non-finite values, non-positive OHLC, `high < low`, `high < max(open, close)`, `low > min(open, close)`, negative volume, duplicate timestamps, out-of-order timestamps, or outside-session timestamps are dropped and recorded in `DataQualityStats`.

---

## 3. Financial Metric Definitions

- **Profit Factor:** `gross_profit / gross_loss` when `gross_loss > 0`; `inf` when `gross_profit > 0` and `gross_loss == 0`; `0.0` when `gross_profit == 0`.
- **Sharpe Ratio (Annualized):**  
  `rf_per = (1 + risk_free_rate) ** (1 / periods_per_year) - 1`  
  `Sharpe = mean(r - rf_per) / std(r - rf_per, ddof=1) * sqrt(periods_per_year)`  
  Default `risk_free_rate = 0.0` for flat-overnight intraday strategies; sensitivity checks may pass `0.065` (India 91-day T-bill proxy).
- **Sortino Ratio (Annualized):**  
  Target semi-deviation computed over **all `N` return periods** (not just negative periods):  
  `dstd = sqrt(sum(min(0, r - rf_per)^2) / N)`  
  `Sortino = mean(r - rf_per) / dstd * sqrt(periods_per_year)` (returns `inf` if `mean > 0` and `dstd == 0`, else `0.0`).
- **Annualization Factors (`periods_per_year`):** `1m = 252 * 375 = 94,500`, `5m = 252 * 75 = 18,900`, `15m = 252 * 25 = 6,300`, `1d = 252`.
- **Holding Duration:** `avg_holding_bars` counts exact in-position candle bars (excluding overnight/weekend gaps); `avg_holding_minutes` measures wall-clock minutes `(exit_time - entry_time) / 60`.
- **Turnover & Exposure:** `turnover = sum(entry_notional + exit_notional) / initial_capital`; `exposure_pct = bars_in_market / total_bars * 100`.

---

## 4. Chronological Splits & Holdout Protection

- Datasets must be split strictly chronologically on session boundaries into **Train** (e.g., 60%), **Validation** (20%), and **Holdout** (20%) with an optional embargo gap (`embargo_bars` / `embargo_sessions`) to prevent indicator or overnight bleed across boundaries.
- Every tracked run computes a deterministic SHA-256 `dataset_id`.
- `ExperimentStore` blocks repeated evaluations on `partition="holdout"` for the same `(dataset_id, strategy_name)` via `HoldoutContaminationError` unless explicitly overridden for an audited re-run.

---

## 5. Quantitative Research Gates & Classification

| Gate | Threshold |
|---|---|
| Profit Factor | `> 1.20` |
| Sharpe Ratio | `> 1.00` |
| Maximum Drawdown | `< 10.0%` |
| Profitable Walk-Forward Windows | `>= 60.0%` |
| Out-of-Sample Trade Count | `>= 100` |
| Monte Carlo P(Profitable) | `>= 70.0%` |

**Classification Rules:**
- **`PASSED`:** All 6 gates satisfied on out-of-sample data with cost/slippage sensitivity remaining positive at 1.5x costs.
- **`INCONCLUSIVE`:** Sample size `< 100` trades AND no severe edge failure (or positive expectancy with insufficient statistical power).
- **`REJECTED`:** Fails core edge/risk gates (e.g., negative expectancy, `PF <= 1.20`, `Sharpe <= 1.0`, `MaxDD >= 10%`, `WF < 60%`, or `MC P(profit) < 70%`).

**Multiple-Testing Bias:** When evaluating `K > 1` strategy variants or parameter sets, report `n_variants_tested` alongside the gates and apply extra skepticism to marginal `Sharpe` / `P(profit)` passes. Never tune parameters on the holdout set.

---

## 6. Sensitivity & Regime Diagnostics

- **Cost & Slippage Sensitivity:** Evaluate every candidate at `0.5x`, `1.0x`, `1.5x`, and `2.0x` baseline costs and slippage.
- **Market-Regime Breakdown:** Tag trades causally using `RegimeDetector` (`TRENDING_UP`, `TRENDING_DOWN`, `RANGING`) at entry timestamp to identify regime dependency.
