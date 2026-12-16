# Historical Backtest & Autonomous Validation Report (Phases 1–5)

**Generated:** `2026-12-16` (`08:55:08 UTC` / `14:25:08 IST`)  
**Capital:** ₹100,000.00 (equal weight across universe symbols; ₹100,000.00 per pair)  
**Execution Assumptions:** `next_open` fills (zero look-ahead bias), `CostModel()` + `0.05%` slippage per leg (~20.6 bps round-trip), chronological `60% Train / 20% Validation / 20% Holdout` with `5`-bar embargo, `balanced` risk profile (`1.0%` risk/trade, `2.0x` ATR stop, `ATR(14)`, `3.0%` daily loss halt), `NSE_SESSION` (`09:15–15:30 IST`, `15:15 IST` square-off on intraday intervals).  
**Multiple-Testing Warning:** Evaluating `9` strategy variants on `5m`, `6` on `1d`, and `12` pair variants introduces multiple-testing risk. Holdout slices (`dataset_id` recorded below) were evaluated strictly **once** per benchmark.

---

## 1. Benchmark 1 — Intraday `5m` (58 Days, 14 Liquid NSE Equities)

- **Universe (`14`, `0` skipped):** `AXISBANK.NS`, `HCLTECH.NS`, `HDFCBANK.NS`, `ICICIBANK.NS`, `INFY.NS`, `ITC.NS`, `KOTAKBANK.NS`, `RELIANCE.NS`, `SBIN.NS`, `SUZLON.NS`, `TATAPOWER.NS`, `TATASTEEL.NS`, `TCS.NS`, `WIPRO.NS`
- **Bars per symbol (`RELIANCE.NS`):** `2,889` full (`2026-10-19..2026-12-16`), `1,712` Train, `585` Validation (`2026-11-25..2026-12-04`, dataset `11919a064219eb8f`), `582` Holdout (`2026-12-07..2026-12-16`, dataset `6cdccfda8af5af9c`)

| Strategy | Split | Return | Trades | WR | PF | Sharpe | Max DD | WF % | MC P(Profit) | 95% MC Range (p5..p95) | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `donchian_breakout` | Val | -2.02% | 148 | 24.3% | 0.41 | -14.87 | 2.20% | 12.9% | 0.0% | [-2.72%, -1.31%] | REJECTED |
| `donchian_breakout` | **Hold** | **-1.56%** | 120 | 24.2% | 0.38 | -16.97 | 1.78% | 17.1% | 0.0% | [-2.15%, -0.95%] | **REJECTED** |
| `ema_trend_following` | Val | -1.58% | 91 | 25.3% | 0.33 | -17.17 | 1.64% | 14.3% | 0.0% | [-2.12%, -0.98%] | REJECTED |
| `ema_trend_following` | **Hold** | -1.06% | 86 | 23.3% | 0.44 | -13.14 | 1.45% | 17.1% | 0.1% | [-1.60%, -0.48%] | **REJECTED** |
| `momentum_scalper` | Val | -4.91% | 393 | 17.6% | 0.29 | -35.22 | 4.95% | 14.3% | 0.0% | [-5.73%, -4.04%] | REJECTED |
| `momentum_scalper` | **Hold** | -5.83% | 393 | 11.7% | 0.17 | -53.04 | 5.95% | 11.4% | 0.0% | [-6.44%, -5.20%] | **REJECTED** |
| `opening_range_breakout` | Val | -0.71% | 59 | 30.5% | 0.60 | -6.67 | 0.86% | 25.7% | 6.9% | [-1.37%, +0.07%] | REJECTED |
| `opening_range_breakout` | **Hold** | -0.62% | 55 | 29.1% | 0.61 | -7.33 | 1.21% | 21.4% | 6.0% | [-1.21%, +0.03%] | **REJECTED** |
| `rsi_mean_reversion` | Val / **Hold** | 0.00% | 0 | 0.0% | 0.00 | 0.00 | 0.00% | 0.0% | 0.0% | [+0.00%, +0.00%] | **REJECTED** |
| `sma_crossover` | Val | -3.15% | 252 | 22.6% | 0.39 | -21.25 | 3.18% | 18.6% | 0.0% | [-3.96%, -2.27%] | REJECTED |
| `sma_crossover` | **Hold** | -2.94% | 234 | 15.8% | 0.33 | -25.13 | 2.99% | 14.3% | 0.0% | [-3.65%, -2.21%] | **REJECTED** |
| `volume_volatility_breakout` | Val | -1.44% | 98 | 17.3% | 0.32 | -19.19 | 1.44% | 10.0% | 0.0% | [-1.93%, -0.91%] | REJECTED |
| `volume_volatility_breakout` | **Hold** | -1.03% | 79 | 19.0% | 0.32 | -18.94 | 1.05% | 11.4% | 0.0% | [-1.41%, -0.58%] | **REJECTED** |
| `vwap_mean_reversion` | Val | -1.29% | 88 | 36.4% | 0.36 | -17.10 | 1.41% | 22.9% | 0.0% | [-1.78%, -0.78%] | REJECTED |
| `vwap_mean_reversion` | **Hold** | -0.76% | 56 | 30.4% | 0.30 | -15.55 | 0.81% | 12.9% | 0.0% | [-1.08%, -0.45%] | **REJECTED** |
| `adaptive_selector` | Val | 0.00% | 0 | 0.0% | 0.00 | 0.00 | 0.00% | 0.0% | 0.0% | [+0.00%, +0.00%] | REJECTED (`NO_TRADE=61.8%`) |
| `adaptive_selector` | **Hold** | **+0.09%** | 1 | 100.0% | inf | +6.32 | 0.03% | 0.0% | 100.0% | [+0.09%, +0.09%] | **INCONCLUSIVE** (`NO_TRADE=65.2%`) |

### Holdout Cost Sensitivity (`5m`)

| Strategy | 0.5x Friction | 1.0x (Baseline) | 1.5x Friction | 2.0x Friction |
|---|---:|---:|---:|---:|
| `donchian_breakout` | -0.81% (₹415) | -1.56% (₹837) | -2.55% (₹1,306) | -3.39% (₹1,761) |
| `adaptive_selector` | +0.10% (₹4) | +0.09% (₹8) | -0.04% (₹11) | -0.05% (₹15) |

> **Spotlight — Live Sandbox Strategy (`donchian_breakout`, `balanced`, `5m`):**  
> On recent `5m` NSE cash equities (Val `2026-11-25..2026-12-04`, Hold `2026-12-07..2026-12-16`), `donchian_breakout` generated `148` Validation trades (`-2.02%`, turnover `19.64x`, costs `₹1,041.24`) and `120` Holdout trades (`-1.56%`, turnover `15.79x`, costs `₹836.95`, avg hold `15.3` bars, PF `0.38`, Sharpe `-16.97`). Phase 4 diagnostics confirmed `+2.5 bps` gross edge vs `20.6 bps` round-trip cost + `SIDEWAYS` regime whipsaw (`-₹1,284.75` PnL in sideways bars). Halving friction (`0.5x`) improves Holdout to `-0.81%`, showing why unselective `5m` breakout trading fails to clear cash-equity friction; meanwhile `adaptive_selector` preserved capital by choosing `NO_TRADE` on `61.8%` (Val) and `65.2%` (Hold) of `5m` bars (`+0.09%`, `1` trade, `₹8` costs).

---

## 2. Benchmark 2 — Deep 5-Year Daily Swing (`1d`, 16 Liquid NSE Equities)

- **Universe (`16`, `0` skipped):** `AXISBANK.NS`, `HCLTECH.NS`, `HDFCBANK.NS`, `ICICIBANK.NS`, `INFY.NS`, `ITC.NS`, `KOTAKBANK.NS`, `NTPC.NS`, `POWERGRID.NS`, `RELIANCE.NS`, `SBIN.NS`, `TATAPOWER.NS`, `TATASTEEL.NS`, `TCS.NS`, `TECHM.NS`, `WIPRO.NS`
- **Bars per symbol (`RELIANCE.NS`):** `1,235` full (`2021-12-17..2026-12-16`), `741` Train, `242` Validation (`2024-12-26..2025-12-15`, dataset `4e8f073b3e6a598e`), `242` Holdout (`2025-12-23..2026-12-16`, dataset `652940f293753089`)  
- *(Strictly intraday date-resetting strategies — `opening_range_breakout`, `vwap_mean_reversion`, `momentum_scalper` — are excluded from `1d` swing runs and from the `1d` `AdaptiveSelectorStrategy` pool.)*

| Strategy | Split | Return | Trades | WR | PF | Sharpe | Max DD | WF % | MC P(Profit) | 95% MC Range (p5..p95) | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `donchian_breakout` | Val | -0.65% | 61 | 34.4% | 0.66 | -0.64 | 1.39% | 17.5% | 11.2% | [-1.45%, +0.20%] | REJECTED |
| `donchian_breakout` | **Hold** | -0.28% | 52 | 28.8% | 0.83 | -0.29 | 0.93% | 15.0% | 29.2% | [-1.11%, +0.62%] | **REJECTED** |
| `ema_trend_following` | Val | -0.18% | 30 | 33.3% | 0.83 | -0.20 | 0.98% | 16.2% | 33.6% | [-0.91%, +0.63%] | REJECTED |
| `ema_trend_following` | **Hold** | -0.14% | 29 | 31.0% | 0.82 | -0.23 | 0.75% | 10.0% | 34.8% | [-0.72%, +0.47%] | **REJECTED** |
| `rsi_mean_reversion` | Val / **Hold** | 0.00% | 0 | 0.0% | 0.00 | 0.00 | 0.00% | 0.0% | 0.0% | [+0.00%, +0.00%] | **REJECTED** |
| `sma_crossover` | Val | -0.76% | 107 | 27.1% | 0.76 | -0.54 | 1.86% | 26.2% | 14.9% | [-1.87%, +0.47%] | REJECTED |
| `sma_crossover` | **Hold** | -0.80% | 97 | 35.1% | 0.71 | -0.72 | 1.81% | 28.8% | 11.7% | [-1.81%, +0.33%] | **REJECTED** |
| `volume_volatility_breakout` | Val | -0.72% | 38 | 31.6% | 0.38 | -1.65 | 1.00% | 8.8% | 0.4% | [-1.13%, -0.29%] | REJECTED |
| `volume_volatility_breakout` | **Hold** | -0.33% | 36 | 30.6% | 0.69 | -0.54 | 0.82% | 8.8% | 18.1% | [-0.92%, +0.31%] | **REJECTED** |
| `adaptive_selector` | Val | -0.07% | 45 | 40.0% | 0.95 | -0.08 | 0.92% | 13.8% | 43.0% | [-0.81%, +0.74%] | REJECTED (`NO_TRADE=12.2%`) |
| `adaptive_selector` | **Hold** | **+0.07%** | 43 | 27.9% | **1.06** | **+0.09** | 1.02% | 15.0% | 54.5% | [-0.71%, +0.98%] | **INCONCLUSIVE** (`NO_TRADE=16.5%`) |

### Holdout Cost Sensitivity (`1d` Swing)

| Strategy | 0.5x Friction | 1.0x (Baseline) | 1.5x Friction | 2.0x Friction |
|---|---:|---:|---:|---:|
| `donchian_breakout` | -0.22% (₹32) | -0.28% (₹64) | -0.34% (₹95) | -0.42% (₹127) |
| `adaptive_selector` | +0.12% (₹27) | +0.07% (₹53) | +0.02% (₹80) | -0.04% (₹106) |

> **Key Finding (`1d` 5-Year):** Over the full 2024–2026 out-of-sample years, `adaptive_selector` ranked #1 on **both** Validation (`-0.07%`, beating all 5 constituent strategies) and Holdout (`+0.07%`, PF `1.06`, Sharpe `+0.09`, still positive at `1.5x` costs), abstaining on `12.2%–16.5%` of bars. However, none of the single-symbol strategies cleared `PF > 1.20` and `Sharpe > 1.0` over the 242-bar ~1-year Validation/Holdout windows.

---

## 3. Benchmark 3 — 5-Year Daily Pairs Trading (`1d`, 6 NSE Sector Pairs)

- **Aligned Bars:** `1,235` (`2021-12-17..2026-12-16`), `Holdout`: `2025-12-23..2026-12-16`, `aggressive` profile (`₹100,000` per pair)

| Pair | Mode | Val Return (`n`) | Hold Return (`n`) | Hold WR | Hold PF | Hold Sharpe | Hold Max DD | Hold MC P(Profit) | Hold Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `NTPC.NS / POWERGRID.NS` | L/O (`long_only=True`) | -10.62% (2) | **+9.58% (4)** | 75.0% | 98.42 | +1.64 | 2.08% | 99.6% | **INCONCLUSIVE** |
| `HDFCBANK.NS / ICICIBANK.NS` | L/O (`long_only=True`) | -0.04% (1) | **+7.97% (2)** | 100.0% | inf | +1.86 | 0.30% | 100.0% | **INCONCLUSIVE** |
| `NTPC.NS / POWERGRID.NS` | L/S (`long_only=False`) | -6.23% (5) | **+7.11% (7)** | 85.7% | 5.61 | +1.61 | 3.06% | 98.4% | **INCONCLUSIVE** |
| `TCS.NS / INFY.NS` | L/O (`long_only=True`) | -8.18% (2) | **+2.04% (2)** | 50.0% | 2.01 | +0.32 | 4.46% | 76.2% | **INCONCLUSIVE** |
| `INFY.NS / WIPRO.NS` | L/S (`long_only=False`) | -3.53% (5) | **+1.38% (7)** | 71.4% | 1.32 | +0.26 | 6.65% | 65.8% | **INCONCLUSIVE** |
| `TCS.NS / INFY.NS` | L/S (`long_only=False`) | -4.76% (2) | **+0.40% (5)** | 80.0% | 1.39 | +0.10 | 3.30% | 70.7% | **INCONCLUSIVE** |
| `INFY.NS / WIPRO.NS` | L/O (`long_only=True`) | -2.18% (2) | **+0.16% (4)** | 75.0% | 1.02 | +0.08 | 13.04% | 56.5% | **INCONCLUSIVE** |
| `HDFCBANK.NS / ICICIBANK.NS` | L/S (`long_only=False`) | -1.30% (7) | -1.61% (3) | 33.3% | 0.37 | -0.56 | 3.41% | 25.0% | **REJECTED** |
| `TATASTEEL.NS / HINDALCO.NS` | L/S (`long_only=False`) | +2.72% (9) | -2.31% (6) | 50.0% | 0.62 | -0.42 | 6.77% | 29.5% | **REJECTED** |
| `TATASTEEL.NS / HINDALCO.NS` | L/O (`long_only=True`) | +14.22% (4) | -4.25% (5) | 40.0% | 0.65 | -0.34 | 13.74% | 33.4% | **REJECTED** |
| `ONGC.NS / COALINDIA.NS` | L/S / L/O | +6.68% (5) / +4.94% (2) | 0.00% (0) / 0.00% (0) | 0.0% | 0.00 | 0.00 | 0.00% | 0.0% | **REJECTED** |

> **Key Finding (Pairs):** `7` of `12` pair configurations were profitable on Holdout (`+0.16%` to `+9.58%`), led by `NTPC/POWERGRID` and `HDFCBANK/ICICIBANK (L/O)`, but **severe regime instability between Validation and Holdout** (`NTPC/POWERGRID` L/O swung from `-10.62%` Val to `+9.58%` Holdout, while `TATASTEEL/HINDALCO` swung from `+14.22%` Val to `-4.25%` Holdout) plus tiny trade counts (`2–7` trades per year) keep every pair **`INCONCLUSIVE` or `REJECTED`**.

---

## 4. Benchmark 4 — Phase 4 Autonomous Multi-Agent Adaptation Cycles

Executed with `OrchestratorAgent` on `8` core symbols (`RELIANCE.NS`, `TCS.NS`, `INFY.NS`, `HDFCBANK.NS`, `ICICIBANK.NS`, `SBIN.NS`, `TATASTEEL.NS`, `NTPC.NS`) in isolated scratch state:

| Cycle | Regime (`tradable%`) | Baseline Validation (`v1.0.0`) | Diagnosed Vulnerabilities | Experimental Candidates Tested | Outcome |
|---|---|---|---|---|---|
| `1d_donchian` (`cyc-60e46ea252`) | `SIDEWAYS` (`62.5%`) | `REJECTED`: `-0.89%`, `35` tr, PF `0.64`, Sharpe `-0.68` | `NEGATIVE_GROSS_EDGE` (-76.8 bps/tr), `REGIME_WHIPSAW` (-₹493.13), `LOW_WALKFORWARD_STABILITY` (29.2%), `INSUFFICIENT_SAMPLE` | `v1.1.0-exp` (`entry=30, exit=15`): `-0.71%` (Sharpe `-0.57`)<br>`v1.1.1-exp` (`min_adx=20.0`): `-0.70%` (Sharpe `-0.59`) | **No promotion** (candidates reduced loss vs baseline, still failed OOS gates -> `REJECTED`) |
| `1d_vol_vol` (`cyc-b76117e6d8`) | `SIDEWAYS` (`62.5%`) | `REJECTED`: `-0.95%`, `24` tr, PF `0.35`, Sharpe `-1.55` | `NEGATIVE_GROSS_EDGE` (-111.5 bps/tr), `REGIME_WHIPSAW` (-₹725.51), `LOW_WALKFORWARD_STABILITY` (12.5%), `INSUFFICIENT_SAMPLE` | `v1.1.0-exp` (`vol=1.8, atr=1.5, ema=14`): `-0.20%` (Sharpe `-0.40`)<br>`v1.1.1-exp` (`vol=1.25, atr=1.0`): `-1.17%` (Sharpe `-1.41`) | **No promotion** (`v1.1.0-exp` cut drawdown/loss by 79% relative to `-0.95%` baseline, still failed gates -> `REJECTED`) |
| `5m_donchian` (`cyc-12a1bd5339`) | `SIDEWAYS` (`71.4%`) | `REJECTED`: `-1.74%`, `71` tr, PF `0.47`, Sharpe `-10.55` | `FRICTION_BLEED` (+2.5 bps gross vs 20.6 bps cost), `REGIME_WHIPSAW` (-₹1,284.75), `LOW_WALKFORWARD_STABILITY` (28.6%), `INSUFFICIENT_SAMPLE` | `v1.1.2-exp` (`entry=14, exit=7`): `-2.55%` (Sharpe `-15.36`) | **No promotion** (shorter lookback increased friction bleed -> `REJECTED`) |

---

## 5. Benchmark 5 — Phase 5 Real-Capital Readiness Scorecard (Workspace State)

Evaluated read-only against the actual workspace `.experiments/` and `.reports/` on `2026-12-16`:

| Strategy | Overall Verdict | Current Stage | Checks Passed | Blocking Gates |
|---|---|---|---:|---|
| `donchian_breakout v1.0.0` | **`NOT READY (SANDBOX ONLY)`** | `historical_backtesting` | **4 / 8** | Performance (`BACKTESTING` vs `APPROVED`), Reconciliation (`0` daily reports), Compliance (`not APPROVED`), Independent Monitoring (`0/3` daily reports) |
| `volume_volatility_breakout v1.0.0` | **`NOT READY (SANDBOX ONLY)`** | `historical_backtesting` | **4 / 8** | Same 4 blocking gates |

*(Passing infrastructure gates: realistic slippage `0.0500%`, deterministic risk limits + kill switch inactive, operational recovery config, and pilot capital `₹100,000` within cap.)*

---

## 6. Executive Conclusions

1. **Research Integrity Confirmed:** Across `5m` intraday, `5-year 1d` swing, `5-year 1d` pairs, and autonomous agent repair cycles, **zero strategies currently pass all live-capital quantitative gates**, and the platform honestly classifies every candidate as **`REJECTED`** or **`INCONCLUSIVE`**, while Phase 5 keeps live real-capital trading **hard-blocked**.
2. **`AdaptiveSelectorStrategy` Is Consistently the Strongest Capital Preserver:** It abstained (`NO_TRADE`) when regime edge didn't clear the `20.6 bps` cost hurdle (`61.8%–65.2%` on `5m`, `12.2%–16.5%` on `1d`), turning negative strategy pools into slightly positive Holdout returns (`+0.09%` on `5m`, `+0.07%` on `1d`) — beating every individual single-symbol strategy out-of-sample on **both** horizons.
3. **Why Current Strategies Lose on Unfiltered `5m` & `1d` Runs:**
   - **Cash-equity round-trip friction (~20.6 bps)** destroys high-frequency `5m` signals (`momentum_scalper` 393 trades = `-5.83%` Holdout, `₹2,677` costs; `sma_crossover` 234 trades = `-2.94%`). Even `donchian_breakout` (running live in Sandbox today) had only `+2.5 bps` gross edge on `5m`, resulting in `-1.56%` Holdout.
   - **`rsi_mean_reversion` (`balanced`)** fired `0` trades across all `5m` and `1d` splits because requiring `RSI <= 32` simultaneously with `close >= EMA(50)` rarely triggers.
   - **Next high-ROI research direction:** (a) relax `rsi_mean_reversion`'s macro EMA filter or widen RSI threshold so mean-reversion triggers in `SIDEWAYS` markets (`MarketIntelligenceAgent`'s #1 recommendation), (b) run `AdaptiveSelectorStrategy` as the primary meta-strategy or raise `RiskManager` min reward/cost filters, and (c) incorporate cointegration stability filters / trend filters for multi-pair execution.
