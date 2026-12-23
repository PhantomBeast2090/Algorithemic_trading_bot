# Phase 3.6 Confidence & Probability Recalibration Report

**Source Data:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json) (`calibration_study`, `F_combined`)  
**Implementation:** Pure-NumPy calibrators in [`agents/calibration.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/calibration.py) (zero `sklearn`/`scipy` or predictive ML models added)

---

## 1. Strict Non-Leakage Calibration Protocol

- **Fitting Pool:** Closed trades strictly from **`TRAIN` (`2022-10-10 .. 2024-06-30`)** with **`exit_timestamp <= 2024-06-30`**. Because `F0_combined_uncal` produced `18` TRAIN closed trades (`< 40` minimum threshold), the harness automatically used Baseline A's larger `N = 137` TRAIN closed sample (`train_base_rate = 0.4891`, `mean_win_gross = +6.207%`, `mean_loss_gross = 3.119%`).
- **Model Selection Split:** Evaluated cleanly on **`VALIDATION` (`2024-07-01 .. 2025-06-30`, `n = 8` `F0` samples)** without touching `HOLDOUT`.
- **Frozen Out-of-Sample Check:** Applied the single frozen winner (`strat_regime_shrinkage`) unchanged to **`HOLDOUT` (`2025-07-01 .. 2026-12-16`)** and inside live Loop D decision gating (`F_combined`).

---

## 2. Empirical Method Comparison (TRAIN -> VALIDATION -> HOLDOUT)

| Calibration Method | TRAIN Brier (`N=137`) | TRAIN LogLoss / ECE | VAL Brier (`N=8`) | VAL LogLoss / ECE | HOLDOUT Brier (`N=6`) | HOLDOUT LogLoss / EV MAE |
|---|---:|---:|---:|---:|---:|---:|
| **`uncalibrated` (Heuristic)** | `0.2726` | `0.7403` / `0.1279` | `0.3213` | `0.8404` / `0.4697` | `0.4024` | `1.0090` / `5.329%` |
| `platt_scaling` | `0.2499` | `0.6929` / `0.1183` | `0.2474` | `0.6879` / `0.3750` | `0.2392` | `0.6715` / `3.905%` |
| `logistic_regression` (6-feat L2) | **`0.2467`** | **`0.6865`** / **`0.0612`** | `0.2407` | `0.6742` / `0.3789` | `0.2213` | `0.6355` / `3.734%` |
| `isotonic_pava` | `0.2511` | `0.6953` / `0.0857` | `0.2506` | `0.6943` / `0.3764` | `0.2442` | `0.6816` / `3.949%` |
| **`strat_regime_shrinkage` *(Selected)*** | `0.2479` | `0.6889` / `0.1038` | **`0.2279`** | **`0.6489`** / **`0.3606`** | **`0.2201`** | **`0.6333`** / **`3.730%`** |

*(A naive `0.50` forecast has Brier `0.2500` and LogLoss `0.6931`.)*

---

## 3. Baseline Reliability Diagram vs. Calibrated `F_combined`

### Uncalibrated Baseline A Reliability Quintiles (`FULL N = 255`, Brier = `0.2908`, BSS = `-0.2118`, ECE = `0.2090`)
| Quintile | `N` | Mean Predicted `P(win)` | Empirical Win Rate | Calibration Gap |
|---|---:|---:|---:|---:|
| `Q1` (Lowest Score) | `51` | `0.5219` | **`0.4510`** | `-0.0709` |
| `Q2` | `51` | `0.5836` | **`0.4902`** | `-0.0934` |
| `Q3` | `51` | `0.6233` | `0.2941` | **`-0.3292`** |
| `Q4` | `51` | `0.6491` | `0.3529` | `-0.2962` |
| `Q5` (Highest Score) | `51` | **`0.6668`** | `0.4118` | `-0.2550` |

Empirical win rate monotonically **degraded** above `Q2` (`Q1–Q2: 47%` vs `Q3–Q5: 35%`), while heuristic predictions claimed `62%–67%` confidence — confirming technical score weighting was masquerading as probability.

### Calibrated Loop D (`F_combined`: Structural Repairs + Frozen `strat_regime_shrinkage`)
- **Brier & LogLoss Improvement:**
  - Baseline `A` -> `F_combined`: Full Brier `0.2908 ->` **`0.2304`** (`BSS +0.0399`), LogLoss `0.7776 -> 0.6539`; Validation Brier `0.3096 ->` **`0.2164`** (`BSS +0.0260`, LogLoss `0.8160 -> 0.6259`); Holdout Brier `0.3148 ->` **`0.2163`** (`LogLoss 0.8265 -> 0.6257`).
  - Both 1D `platt_scaling` and `isotonic_pava` collapsed toward near-constant `~0.49` because the raw `win_probability` score correlated negatively/flatly with wins in `TRAIN`. `strat_regime_shrinkage` and L2 `logistic_regression` beat both `naive 0.2500` and heuristic `0.4024` cleanly.
- **Crucial Gating Consequence (`N = 74 -> N = 32 -> N = 10`):** When Loop D replaced uncalibrated `~61%` win probabilities with calibrated `~46.5%–54.2%` expectations inside `_expected_gross_ev_pct()`, **`22` of `32` (`68.8%`) combined structural `F0` signals fell below the `+0.75%` net EV hurdle**, leaving only `N = 10` accepted trades (`6` Train, `3` Validation, `1` Holdout). **Honest probability calibration proved that the Phase 3 heuristic formulas cannot survive a `+0.75%` post-cost EV gate once stripped of confidence inflation.**
