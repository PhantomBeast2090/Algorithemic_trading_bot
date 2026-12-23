# Phase 3.6 Structural Repair, Decision Quality & Independent Revalidation Report

**Baseline Git Commit:** `ab75098b69526d9c1aa2783f9d3df4a1ecd6771d`  
**Phase 3.5 Reference Hash:** `3001d03d468a6e56` (includes 2026-12-17 live intraday bar `~₹0.01` tick delta; closed daily freeze `<= 2026-12-16` yields `9658d9b44c307e4d`)  
**Frozen Dataset SHA-256:** `2e11d5bd185afb18` (`30` Nifty 50 symbols, `1,233` `^NSEI` daily bars, `GOLDBEES.NS`, `9` NSE Sector Indices, `2021-12-20 .. 2026-12-16`)  
**Determinism Verified:** Baseline `A` (`8d659d19884be207 == 8d659d19884be207`), Combined `F` (`fd9337f246796f5b == fd9337f246796f5b`)  
**Machine-Readable Evidence:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json)

---

## 1. Chronological Split Design & Non-Negotiable Safeguards

| Window | Dates | Role | Strict Non-Leakage Rule |
|---|---|---|---|
| **Warmup** | `2021-12-20 .. 2022-10-09` | 200-bar technical initialization | Excluded from evaluation |
| **TRAIN** | `2022-10-10 .. 2024-06-30` | Structural diagnostics & calibrator fitting | Only trades with `exit_timestamp <= 2024-06-30` enter calibrators |
| **VALIDATION** | `2024-07-01 .. 2025-06-30` | Calibrator selection & ablation check | Read-only check; zero parameter optimization on Validation |
| **FINAL HOLDOUT** | `2025-07-01 .. 2026-12-16` | Strictly untouched out-of-sample verdict | Zero threshold fitting; zero ML libraries (`UPSTOX_SANDBOX=True`) |

Live CNC execution (`backend/engine/portfolio_runner.py`, `rebalance_planner.py`, `order_manager.py`, `reconciler.py`, `risk/manager.py`) and the separate intraday engine remain completely untouched.

---

## 2. Architecture & Structural Modules Delivered

1. **Composable Policy & Presets ([`agents/structural_policy.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/structural_policy.py)):** Added immutable presets `phase3_5_baseline()` through `phase3_6_combined()` preserving 100% backward compatibility when disabled.
2. **Structured 6-Action Challenge Enforcement ([`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py), [`agents/opportunity_contracts.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/opportunity_contracts.py)):** Replaced scalar `adjusted_score` nudges with `evaluate_challenge_policy()` supporting `HARD_VETO`, `REQUIRE_ADDITIONAL_EVIDENCE`, `INCREASE_REQUIRED_EXPECTED_RETURN`, `REDUCE_CONFIDENCE`, `ALLOW_WITH_RESTRICTIONS`, and `NO_ACTION` (for non-winner challenges).
3. **Causal Entry-Timing Geometry ([`agents/stock_research.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/stock_research.py), [`agents/opportunity_discovery.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/opportunity_discovery.py), `agents/strategy_intelligence.py`):** Added causal 20d high pullback, ATR-normalized SMA20/SMA50 extensions, 5d range contraction, and breakout-retest detection with `WAIT` deferrals via `_check_entry_timing()`.
4. **7-Substate Market Regime Intelligence ([`agents/continuous_market_intel.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/continuous_market_intel.py), [`agents/market_state.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/market_state.py)):** Classified `HEALTHY_DIRECTIONAL_BULL`, `WEAKENING_BULL`, `CHOPPY_BULL`, `ROTATIONAL_MARKET`, `NARROW_PARTICIPATION_RALLY`, `VOLATILITY_DRIVEN_RECOVERY`, and `CONFIRMED_BEAR`, cut EMA lag (`0.35 -> 0.15` / `0.0` on stress), and permitted MR pullback evaluation during volatility recoveries.
5. **CNC Trade Economics & Causal Trailing Stop ([`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py), [`agents/shadow_evaluator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/shadow_evaluator.py)):** Enforced `₹25,000` reference slot (`₹20,000` min viable notional, `<= 0.80%` cost ceiling), `2.5x ATR` / `3.5%` stop geometry, `30d` swing horizon, and strictly next-bar causal ATR trailing stops.
6. **Pure-NumPy Probability Calibration ([`agents/calibration.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/calibration.py)):** Implemented L2 Platt scaling, L2 multi-feature logistic regression, PAVA isotonic regression, and Empirical-Bayes `(strategy, regime)` shrinkage — strictly separating predictive reliability (`Brier`, `Log Loss`, `ECE`) from future Phase 4 ML modeling.
7. **Chronological Ablation Harness & Read-Only Dashboard ([`agents/phase3_6_validation.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/phase3_6_validation.py), [`backend/dashboard/server.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py)):** Executed A–F comparisons with permutation tests, exact algebraic trade reconciliation, and read-only `GET /api/validation/phase36`.

---

## 3. Executive Ablation Snapshot (`A`–`F` Across Splits)

| Variant | Full `N` / Mean % / PF / Net P&L | Validation `N` / Mean % / Brier | Holdout `N` / Mean % / PF / Brier | Holdout vs Base `p` |
|---|---:|---:|---:|---:|
| **`A_baseline`** | `255` / `-0.401%` / `0.844` / `-₹11,871.02` | `64` / `-1.568%` / `0.3096` | `54` / `-1.441%` / `0.498` / `0.3148` | `—` |
| **`B_challenge_only`** | `186` / `-0.462%` / `0.854` / `-₹8,292.35` | `43` / `-1.700%` / `0.3170` | `39` / `-2.424%` / `0.309` / `0.3405` | `0.2581` |
| **`C_entry_only`** | `124` / `-0.073%` / `0.973` / `-₹906.84` | `33` / `-0.775%` / `0.3037` | `28` / `-1.969%` / `0.330` / `0.3470` | `0.5749` |
| **`D_regime_only`** | `130` / `-0.646%` / `0.768` / `-₹9,533.96` | `36` / `-2.264%` / `0.3369` | `20` / `-1.989%` / `0.354` / `0.3067` | `0.6037` |
| **`E_economics_only`** | **`170` / `+0.274%` / `1.139` / `+₹12,468.07`** | `41` / `-2.184%` / `0.3141` | `37` / `-0.867%` / `0.651` / `0.2932` | `0.5431` |
| **`F0_combined_uncal`** | `32` / `-0.286%` / `0.876` / `-₹2,193.02` | `8` / `-1.604%` / `0.3213` | `6` / `-3.191%` / `0.000` / `0.4024` | `0.3253` |
| **`F_combined` (Calibrated)** | `10` / `+0.348%` / `1.099` / `+₹455.65` | `3` / `+0.350%` / **`0.2164`** | `1` / `-4.122%` / `0.000` / **`0.2163`** | *n=1* |

---

## 4. Final Decision & Key Diagnosis

> **Final Decision: `B. Improvements are inconclusive; further research is necessary.`**

Individual structural fixes solved critical engineering defects: larger CNC lots + `30d` holds (`E`) swung the 4.19-year full study positive (`+₹12,468.07`, PF `1.139`), entry timing (`C`) halved Max DD (`24.45% -> 10.75%`), regime substate intelligence (`D`) ended 96% `TRENDING_BULL` stickiness, and TRAIN-fitted calibration cut Holdout Brier from `0.3148 -> 0.2163`. However:
1. No individual repair or combination beat Baseline A with statistical significance (`p >= 0.19` full, `p >= 0.25` Holdout) or beat random 20d/30d Holdout benchmarks (`+1.113%` / `+1.381%`).
2. **Core Economic Revelation:** Once Empirical-Bayes shrinkage calibrated `P(win)` from an inflated `60.9%` to an honest `~46.5%–54.2%`, **only `10` signals over 4.19 years (`3` Validation, `1` Holdout) genuinely cleared `net_ev >= +0.75%` after Upstox CNC fees** — proving the underlying Phase 3 heuristic alpha features (`63d R^2 + 21d RS + SMA trend`) lack reliable out-of-sample expectancy during 2024–2026 choppy/rotational NSE regimes.
3. Detailed findings follow in the 7 companion reports linked across `docs/`.
