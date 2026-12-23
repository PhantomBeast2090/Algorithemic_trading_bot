# Phase 3.5 Prediction Calibration Report

**Empirical Dataset:** 30 Liquid Nifty 50 Symbols, `^NSEI`, `GOLDBEES.NS`, 9 NSE Sector Indices (`2022-10-10` to `2026-12-17`, 4.19 years OOS, 206 causal weekly scan steps, `N = 254` non-overlapping collective executed trades; source: [`.reports/phase3_5_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_5_validation.json))  
**Cost Model:** `CostModel.upstox_delivery()` (Brokerage capped `₹20`/order, `0.1%` buy+sell STT, `0.00297%` NSE txn, `0.0001%` SEBI/IPFT, `0.015%` buy stamp duty, `₹20` sell DP fee, `18%` GST on charges + DP) + `>= 5 bps/side` dynamic slippage.

---

## 1. Root-Cause Discrepancy Analysis (Phase 3 `+3.595%` Pred vs. `-0.002%` Realized)

Inspecting [`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py) and [`agents/shadow_evaluator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/shadow_evaluator.py) exposed **four structural drivers** behind the Phase 3 prediction-to-outcome gap:

| Driver | Pre-Fix Mechanism | Empirical Magnitude | Fixed Phase 3.5 State |
|---|---|---|---|
| **1. Target-as-EV Defect (`DEFECT-3.5-01`)** | Strategies equated `expected_gross_return_pct = target_return_pct`, assuming 100% target hit probability and zero stop-loss weight. | Overstated predicted net return across 254 OOS trades by **`+7.482%`** (`+7.096%` predicted vs. `-0.386%` realized). | Replaced with `p * target_ret - (1 - p) * risk_pct`, cutting mean bias from **`-7.482%`** to **`-2.817%`**. |
| **2. Upstox Delivery Cost Drag on `₹15k` Lots** | Small-lot delivery trades (`~₹10k–₹15k` notional) incur `₹23.60` fixed sell DP fee (`~0.16%–0.24%`), `0.20%` round-trip STT, `₹47.20` capped brokerage/fees, and `0.10%+` two-way slippage (`~0.90%` total). | Turn positive **`+0.514%`** collective gross move into **`-0.386%`** mean net return (`₹28,889.42` total costs across `₹6.58M` turnover). | Modeled identically on both prediction sizing & `ShadowOutcomeEvaluator` itemized fills. |
| **3. Close-vs-Next-Open & Stop-Out Churn (`DEFECT-3.5-02/03`)** | Pre-fix replay filled at bar-`t` close and skipped intermediate bars between `step_bars=5` scans. | Re-simulating causally on next-bar open & checking every intermediate candle yields `12.2d` average holding period (`102` wins / `152` losses) with `40.16%` win rate vs. `60.9%` modeled `win_prob`. | Next-bar open entry + gap-stop + conservative stop-before-target tiebreak enforced on all 254 trades. |
| **4. Uncalibrated Static Win-Probability & Target Formulas** | Heuristic `win_prob = 0.44 + 0.16 * R^2` assumes ~`61%` hit rate while fixed `1.8–2.2x ATR` stops get triggered on `~59.8%` of trades before reaching `7–12%` trend targets. | Residual calibration bias of **`-2.817%`** (`+2.431%` predicted net vs. `-0.386%` realized net; `95% CI: [-1.006%, +0.201%]`). | Documented cleanly as an empirical target for post-3.5 stop/horizon refinement & Phase 4 probability calibration. |

---

## 2. Decomposition of Expected vs. Realized Return (`N = 254` Collective Trades)

| Component | Expected / Modeled (Post-Fix) | Expected (Pre-Fix Target Bug) | Realized Causal OOS Simulation |
|---|---:|---:|---:|
| Entry Assumption | Last close signal `C[t]` | Last close `C[t]` | First subsequent open `O[t+1] * (1 + slip)` |
| Mean Target Upside | `+8.0%` avg `target_return_pct` | `+8.0%` | Target hit or `12.2d` avg hold exit (`82` expired) |
| Mean Gross Return | `+3.33%` (`p*target - (1-p)*stop`) | `+8.00%` | **`+0.514%`** |
| Avg Transaction Cost + Slippage | `~0.90%` (`CostModel.upstox_delivery()`) | `~0.90%` | **`0.900%`** (`₹28,889.42 / 254 = ₹113.74/trade`) |
| Mean Net Return | **`+2.431%`** | **`+7.096%`** | **`-0.386%`** (`95% CI: [-1.006%, +0.201%]`) |

---

## 3. Collective & Per-Strategy Calibration Metrics

| Group | `N` | Pred Net % | Pre-Fix Target Net % | Real Net % (95% CI) | Bias (`Real-Pred`) | MAE % | RMSE % | Dir Acc (Gross / Net) | Pred `P(win)` / Actual Win | Brier Score |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Collective Network** | **254** | `+2.431%` | `+7.096%` | **`-0.386%`** `[-1.006, +0.201]` | `-2.817%` | `5.103%` | `5.822%` | `44.49%` / `40.16%` | `0.609` / `0.402` | `0.2909` |
| `momentum_continuation` | 254 | `+2.900%` | `+7.229%` | **`-0.572%`** `[-1.150, +0.030]` | `-3.472%` | `5.251%` | `6.041%` | `44.88%` / `39.76%` | `0.633` / `0.398` | `0.2975` |
| `relative_strength` | 111 | `+1.728%` | `+7.733%` | **`-0.343%`** `[-1.381, +0.725]` | `-2.071%` | `5.421%` | `6.054%` | `44.14%` / `43.24%` | `0.543` / `0.432` | `0.2608` |
| `mean_reversion` | 16 | `+1.151%` | `+5.118%` | **`-0.217%`** `[-1.478, +1.068]` | `-1.368%` | `2.527%` | `2.986%` | `56.25%` / `50.00%` | `0.578` / `0.500` | `0.2579` |
| `vol_adjusted_trend` | 5 | `+1.070%` | `+5.668%` | `+0.683%` `[-3.286, +4.653]` | `-0.387%` | `3.976%` | `4.447%` | `60.00%` / `60.00%` | `0.543` / `0.600` | `0.2391` |
| `breakout` | 0 | — | — | Insufficient (`0` cost-gated trades) | — | — | — | — | — | — |

*(Note: A naive uniform `0.50` coin-flip baseline yields Brier score `0.2500`; `momentum_continuation` (`0.2975`) and the collective network (`0.2909`) currently perform **worse than uncalibrated 50% probability forecasting** because their heuristic `P(win)` is systematically ~20 percentage points above actual win rates under current tight stop/target geometry.)*

---

## 4. Confidence Monotonicity Test (Confidence Terciles)

Does higher deterministic confidence imply better realized OOS performance?

| Group | Tercile | `N` | Mean Confidence | Mean Pred Net % | Mean Real Net % | Actual Win Rate | MAE % |
|---|---|---:|---:|---:|---:|---:|---:|
| **Collective Network** | `LOW` | 84 | `0.576` | `+1.721%` | `-0.549%` | `39.29%` | `4.397%` |
| **Collective Network** | `MID` | 84 | `0.733` | `+2.526%` | `-0.123%` | **`45.24%`** | `5.156%` |
| **Collective Network** | **`HIGH`** | 86 | **`0.854`** | **`+3.031%`** | **`-0.483%`** | **`36.05%`** | **`5.740%`** |
| `momentum_continuation` | `LOW` | 84 | `0.655` | `+2.210%` | `-0.392%` | `44.05%` | `4.730%` |
| `momentum_continuation` | `HIGH` | 86 | `0.882` | `+3.864%` | `-0.526%` | `37.21%` | `5.861%` |
| `relative_strength` | `LOW` | 37 | `0.646` | `+1.323%` | `-0.302%` | `45.95%` | `4.862%` |
| `relative_strength` | `HIGH` | 37 | `0.882` | `+2.183%` | `-0.582%` | `37.84%` | `6.131%` |

**Conclusion:** Confidence monotonicity fails across both the collective network and the two primary active strategies (`momentum_continuation`, `relative_strength`). `HIGH` confidence selections exhibited the **lowest win rates** (`36.05%` vs. `45.24%` MID) and **highest MAE** (`5.74%`), showing that high trailing 63d $R^2$ + high 21d RS often identifies **late-cycle stretched moves** already prone to short-term mean reversion over the next 10–20 days.
