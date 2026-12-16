# Phase 2 — Out-of-Sample & Single-Shot Holdout Validation Report

**Date:** 2026-12-15  
**Capital:** ₹100,000.00 (equal-weight capital per symbol; ₹100,000 per pair)  
**Execution Assumptions:** `next_open` fills, NSE `15:15 IST` square-off for `15m`, `CostModel` + `0.05%` slippage per leg (~20.6 bps round-trip), chronological `60% Train / 20% Validation / 20% Holdout` with 5-bar embargo.  
**Multiple-Testing Warning:** Evaluating 9 single-symbol configurations and 12 pair variants across 2 horizons introduces multiple-testing bias (`n_variants_tested=9` on `15m`, `6` on `1d`, `12` on pairs). All Holdout runs were executed **strictly once** (`partition="holdout"` in `.experiments/experiments.db`).

---

## 1. Intraday Horizon (`15m`, 58 Days, 12 Liquid NSE Stocks)

**Validation Dataset:** `045c235e8bf0eba8` | **Holdout Dataset:** `4819af3f5d45380f` (195 bars/symbol)  
`AdaptiveSelectorStrategy` calibrated strictly on Train (60%); `NO_TRADE` selected on **489 / 1,980** Holdout decision bars (**24.7%**).

### 1.1 Validation (20%) & Holdout (20%) Summary (`balanced` profile)

| Strategy | Split | Return | Trades | WR | PF | Sharpe | Sortino | Max DD | WF % | MC P(Profit) | 95% MC CI | Gate Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `donchian_breakout` | Val | -0.74% | 46 | 30.4% | 0.58 | -6.17 | -7.92 | 0.95% | 10.4% | 5.5% | [-1.61%, +0.16%] | REJECTED |
| `donchian_breakout` | **Hold** | -0.51% | 36 | 27.8% | 0.57 | -6.12 | -8.54 | 1.09% | 16.7% | 10.0% | [-1.20%, +0.26%] | **REJECTED** |
| `ema_trend_following` | Val | -0.25% | 31 | 41.9% | 0.68 | -4.46 | -6.50 | 0.36% | 12.5% | 20.8% | [-0.81%, +0.36%] | REJECTED |
| `ema_trend_following` | **Hold** | -0.57% | 26 | 19.2% | 0.30 | -10.40 | -12.81 | 0.61% | 12.5% | 1.8% | [-0.97%, -0.03%] | **REJECTED** |
| `momentum_scalper` | Val | -0.59% | 74 | 25.7% | 0.61 | -7.58 | -9.47 | 0.64% | 22.9% | 5.9% | [-1.26%, +0.17%] | REJECTED |
| `momentum_scalper` | **Hold** | -1.25% | 73 | 20.5% | 0.26 | -19.52 | -22.86 | 1.25% | 20.8% | 0.0% | [-1.71%, -0.67%] | **REJECTED** |
| `opening_range_breakout` | Val | -0.56% | 34 | 41.2% | 0.53 | -6.00 | -7.43 | 0.93% | 22.9% | 5.8% | [-1.21%, +0.14%] | REJECTED |
| `opening_range_breakout` | **Hold** | -0.46% | 34 | 29.4% | 0.54 | -6.39 | -8.77 | 0.77% | 16.7% | 7.0% | [-1.06%, +0.17%] | **REJECTED** |
| `rsi_mean_reversion` | Val / **Hold** | 0.00% | 0 | 0.0% | 0.00 | 0.00 | 0.00 | 0.00% | 0.0% | 0.0% | [+0.00%, +0.00%] | **REJECTED** |
| `sma_crossover` | Val | -0.89% | 71 | 29.6% | 0.58 | -6.20 | -8.31 | 1.19% | 27.1% | 3.8% | [-1.81%, +0.09%] | REJECTED |
| `sma_crossover` | **Hold** | -1.47% | 65 | 27.7% | 0.31 | -16.76 | -19.69 | 1.72% | 29.2% | 0.0% | [-2.18%, -0.67%] | **REJECTED** |
| `volume_volatility_breakout` | Val | -0.38% | 25 | 32.0% | 0.53 | -5.37 | -7.28 | 0.56% | 6.2% | 9.5% | [-0.92%, +0.20%] | REJECTED |
| `volume_volatility_breakout` | **Hold** | **+0.04%** | 19 | 36.8% | **1.07** | +0.76 | +1.13 | 0.39% | 10.4% | 54.0% | [-0.53%, +0.72%] | **INCONCLUSIVE** |
| `vwap_mean_reversion` | Val | -0.84% | 48 | 41.7% | 0.36 | -10.22 | -12.42 | 0.92% | 22.9% | 0.3% | [-1.42%, -0.27%] | REJECTED |
| `vwap_mean_reversion` | **Hold** | -0.31% | 26 | 26.9% | 0.36 | -7.34 | -10.20 | 0.38% | 8.3% | 2.1% | [-0.60%, -0.01%] | **REJECTED** |
| `adaptive_selector` | Val | -0.61% | 35 | 34.3% | 0.42 | -7.29 | -8.93 | 0.73% | 14.6% | 1.6% | [-1.23%, -0.03%] | REJECTED |
| `adaptive_selector` | **Hold** | -0.39% | 28 | 28.6% | 0.47 | -6.32 | -8.40 | 0.62% | 14.6% | 6.8% | [-0.86%, +0.14%] | **REJECTED** |

- **Cost sensitivity on `15m` Holdout (0.5x / 1.0x / 1.5x / 2.0x):** `volume_volatility_breakout`: `[+0.18%, +0.04%, -0.10%, -0.24%]`; `adaptive_selector`: `[-0.19%, -0.39%, -0.60%, -0.82%]`; `momentum_scalper`: `[-0.65%, -1.25%, -1.83%, -2.41%]`.
- **Takeaway (`15m`):** At ~20.6 bps round-trip friction, high-turnover intraday strategies (`momentum_scalper` 11.5x turnover, ₹608 costs; `sma_crossover` 10.1x, ₹537 costs) bleed steadily. Selective gating (`volume_volatility_breakout` 3.0x turnover, ₹159 costs; `adaptive_selector` 4.3x, ₹229 costs) cuts losses sharply, but **no `15m` strategy passes research gates**.

---

## 2. Daily Swing Horizon (`1d`, 2 Years, 16 Liquid NSE Stocks)

**Validation Dataset:** `932b8cb91c3f80ab` | **Holdout Dataset:** `9734b1411f9f7dc5` (94 bars/symbol)  
*(Note: Strictly intraday date-resetting strategies — `opening_range_breakout`, `vwap_mean_reversion`, `momentum_scalper` — are excluded from `1d` daily bars.)*  
`AdaptiveSelectorStrategy` selected **`NO_TRADE`** on **290 / 1,024** Holdout decision bars (**28.3%**).

### 2.1 Validation (20%) & Holdout (20%) Summary (`balanced` profile)

| Strategy | Split | Return | Trades | WR | PF | Sharpe | Sortino | Max DD | WF % | MC P(Profit) | 95% MC CI | Gate Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `donchian_breakout` | Val | -0.50% | 17 | 11.8% | 0.21 | -2.79 | -3.34 | 0.56% | 4.2% | 0.9% | [-0.85%, -0.10%] | REJECTED |
| `donchian_breakout` | **Hold** | +0.47% | 22 | 31.8% | 1.67 | +1.05 | +1.70 | 0.31% | 6.2% | 82.3% | [-0.45%, +1.50%] | **INCONCLUSIVE** |
| `ema_trend_following` | Val | -0.48% | 12 | 8.3% | 0.18 | -3.21 | -3.72 | 0.51% | 0.0% | 0.9% | [-0.76%, -0.10%] | REJECTED |
| `ema_trend_following` | **Hold** | +0.24% | 16 | 31.2% | 1.64 | +0.78 | +1.26 | 0.24% | 0.0% | 75.0% | [-0.34%, +1.00%] | **INCONCLUSIVE** |
| `rsi_mean_reversion` | Val / **Hold** | 0.00% | 0 | 0.0% | 0.00 | 0.00 | 0.00 | 0.00% | 0.0% | 0.0% | [+0.00%, +0.00%] | **REJECTED** |
| `sma_crossover` | Val | -0.39% | 33 | 36.4% | 0.54 | -1.30 | -1.80 | 0.75% | 18.7% | 8.2% | [-0.91%, +0.19%] | REJECTED |
| `sma_crossover` | **Hold** | +0.27% | 35 | 25.7% | 1.27 | +0.57 | +0.86 | 0.62% | 16.7% | 68.6% | [-0.73%, +1.43%] | **INCONCLUSIVE** |
| `volume_volatility_breakout` | Val | -0.25% | 8 | 12.5% | 0.17 | -3.34 | -3.60 | 0.26% | 0.0% | 1.1% | [-0.41%, -0.04%] | REJECTED |
| `volume_volatility_breakout` | **Hold** | +0.38% | 15 | 46.7% | 2.29 | +1.24 | +2.05 | 0.23% | 4.2% | 91.1% | [-0.16%, +0.98%] | **INCONCLUSIVE** |
| `adaptive_selector` | Val | -0.30% | 15 | 26.7% | 0.32 | -2.03 | -2.53 | 0.43% | 2.1% | 4.0% | [-0.59%, +0.04%] | REJECTED |
| `adaptive_selector` | **Hold** | **+0.64%** | 18 | **50.0%** | **2.50** | **+1.68** | **+2.78** | 0.25% | 0.0% | **92.1%** | [-0.21%, +1.59%] | **INCONCLUSIVE** |

- **Cost sensitivity on `1d` Holdout (0.5x / 1.0x / 1.5x / 2.0x):**
  - `adaptive_selector`: `[+0.66%, +0.64%, +0.62%, +0.60%]` (remains profitable even at 2.0x friction!)
  - `volume_volatility_breakout`: `[+0.40%, +0.38%, +0.36%, +0.34%]`
  - `donchian_breakout`: `[+0.50%, +0.47%, +0.45%, +0.42%]`
- **Honest Assessment (`1d`):** Notice the sharp regime contrast between Validation (choppy/bearish `2026-03..07`, where `adaptive_selector` minimized loss at `-0.30%`) and Holdout (trending recovery, where `adaptive_selector` led at `+0.64%`, `PF 2.50`, `Sharpe 1.68`). However, **94-bar Holdout sample sizes (15–35 trades) are far below the `>= 100` OOS trade gate** and `95%` Monte Carlo CIs still straddle zero (`[-0.21%, +1.59%]`), so all positive Holdout candidates remain **`INCONCLUSIVE`** rather than `PASSED`.
- **`rsi_mean_reversion (balanced)` note:** Fired `0` trades because `RSI(14) <= 32.0` rarely occurs while `close >= EMA(50)`.

---

## 3. Daily Pairs Trading (`1d`, Cointegrated NSE Sector Pairs)

All 6 candidate pairs passed Train-only cointegration screening (`corr 0.52–0.75`, `ADF t -2.04 to -3.20`, `half-life 10.8–24.8d`). Evaluated on `94`-bar Validation & Holdout slices (`aggressive` profile, `lookback=45`, `entry_z=1.5`, `exit_z=0.2`, `stop_z=3.0`).  
*(Regulatory/Broker Note: `long_only=False` requires MIS intraday, F&O, or SLB for the short leg; `long_only=True` is cash-delivery compatible.)*

| Pair | Mode | Val Return (`n`) | Holdout Return (`n`) | Holdout WR / PF / Sharpe | Holdout Max DD | Gate Status |
|---|---|---:|---:|---|---:|---|
| `INFY.NS / WIPRO.NS` | L/S (`long_only=False`) | +1.15% (1) | **+2.37% (2)** | 100% / inf / 1.50 | 1.45% | **INCONCLUSIVE** |
| `INFY.NS / WIPRO.NS` | L/O (`long_only=True`) | +2.76% (1) | **+2.31% (1)** | 100% / inf / 0.61 | 7.50% | **INCONCLUSIVE** |
| `TATASTEEL.NS / HINDALCO.NS` | L/S (`long_only=False`) | -1.25% (1) | **+2.79% (4)** | 75% / 3.35 / 1.11 | 1.86% | **INCONCLUSIVE** |
| `TATASTEEL.NS / HINDALCO.NS` | L/O (`long_only=True`) | -9.39% (1) | **+3.54% (3)** | 33.3% / 2.20 / 0.80 | 3.76% | **INCONCLUSIVE** |
| `NTPC.NS / POWERGRID.NS` | L/S (`long_only=False`) | -0.27% (2) | **+1.33% (1)** | 100% / inf / 1.54 | 0.35% | **INCONCLUSIVE** |
| `NTPC.NS / POWERGRID.NS` | L/O (`long_only=True`) | +0.76% (1) | **+2.87% (1)** | 100% / inf / 1.64 | 1.03% | **INCONCLUSIVE** |
| `TCS.NS / INFY.NS` | L/S (`long_only=False`) | -0.09% (1) | **+0.51% (1)** | 100% / inf / 0.49 | 1.01% | **INCONCLUSIVE** |
| `HDFCBANK.NS / ICICIBANK.NS` | L/S / L/O | +0.10% (2) / +6.36% (1) | 0.00% (0) | 0.0% / 0.00 / 0.00 | 0.00% | REJECTED |
| `ONGC.NS / COALINDIA.NS` | L/S / L/O | 0.00% (0) | 0.00% (0) | 0.0% / 0.00 / 0.00 | 0.00% | REJECTED |

- **Takeaway (Pairs):** `INFY.NS/WIPRO.NS` was profitable in both Validation and Holdout (`+1.15%` -> `+2.37%` L/S), and 4 of 6 pairs were profitable on Holdout, but `1–4` trades per pair over 94 bars is far too small for statistical confirmation (**`INCONCLUSIVE`**).

---

## 4. Overall Phase 2 Conclusions

1. **No strategy has earned `APPROVED` / `PASSED` status yet** — every promising daily candidate (`adaptive_selector`, `volume_volatility_breakout`, `donchian_breakout`, `pairs_trading`) is honestly classified **`INCONCLUSIVE`** due to sample size (`n < 100`) and mixed Validation-vs-Holdout regime behavior.
2. **Evidence strongly favors lower-turnover daily swing / regime-gated selection** over `5m`/`15m` cash-equity scalping (~20.6 bps friction barrier).
3. **`AdaptiveSelectorStrategy` proved tangible value:** it abstained on `25%–28%` of bars (`NO_TRADE`), lowered Validation drawdowns, and produced the highest Holdout Sharpe (`1.68`) and PF (`2.50`) on daily equities while remaining profitable at `2.0x` costs.
4. **Next steps before Phase 4 promotion:** obtain deeper multi-year historical data (5+ years via Upstox historical API once authenticated) to achieve `>= 100` OOS trades for `adaptive_selector`, `volume_volatility_breakout`, `donchian_breakout`, and multi-pair portfolios, and harden execution reliability in **Phase 3**.
