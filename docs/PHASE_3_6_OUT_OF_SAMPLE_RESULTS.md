# Phase 3.6 Out-of-Sample Results & Final Ablation Verdict

**Immutable Baseline Reference:** Git `ab75098b69526d9c1aa2783f9d3df4a1ecd6771d` | Phase 3.5 Ref Hash `3001d03d468a6e56` | Frozen Dataset `2e11d5bd185afb18` (`<= 2026-12-16`, `30` Nifty 50 symbols, `9` NSE Sector Indices, `1,233` benchmark bars)  
**Determinism Proof:** `A_baseline` (`8d659d19884be207 == 8d659d19884be207`), `F_combined` (`fd9337f246796f5b == fd9337f246796f5b`)  
**Machine-Readable Report:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json)

---

## 1. Chronological Split Benchmark Comparison

| Split | Dates | Nifty 50 Buy & Hold | Equal-Weight Univ (30) | Random 20d (`₹15k`) | Random 30d (`₹25k`) |
|---|---|---:|---:|---:|---:|
| **TRAIN** | `2022-10-10 .. 2024-06-30` | `+39.26%` (`DD 9.93%`, Sharpe `1.722`) | `+56.69%` | `+1.491%` (`60.5%` WR, `N=43`) | `+2.104%` (`55.8%` WR, `N=43`) |
| **VALIDATION** | `2024-07-01 .. 2025-06-30` | `+5.70%` (`DD 15.77%`, Sharpe `0.481`) | `+5.11%` | `-2.115%` (`40.0%` WR, `N=25`) | `-1.861%` (`36.0%` WR, `N=25`) |
| **FINAL HOLDOUT** | `2025-07-01 .. 2026-12-16` | `+0.49%` (`DD 15.56%`, Sharpe `0.091`) | `+4.73%` | **`+1.113%`** (`57.1%` WR, `N=35`) | **`+1.381%`** (`61.8%` WR, `N=34`) |
| **FULL** | `2022-10-10 .. 2026-12-16` | `+48.87%` (`DD 15.77%`, Sharpe `0.826`) | `+72.19%` | `+0.378%` (`52.0%` WR, `N=102`) | `+0.282%` (`52.5%` WR, `N=101`) |

---

## 2. Complete 6-Way Ablation Matrix (`A`–`F` With Exposure & Significance)

### A. Full Span (`2022-10-10 .. 2026-12-16`)
| Variant | `N` | WR | Mean Net (`95% CI`) | PF | Sharpe | Max DD | Total Net P&L | Avg Dep % | Brier | $\Delta$ vs Base (`p`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `A_baseline` | `255` | `40.0%` | `-0.401%` `[-0.997, +0.217]` | `0.844` | `-0.630` | `24.45%` | `-₹11,871.02` | `28.2%` | `0.2908` | `—` |
| `B_challenge_only` | `186` | `38.7%` | `-0.462%` `[-1.194, +0.289]` | `0.854` | `-0.584` | `19.80%` | `-₹8,292.35` | `20.6%` | `0.2975` | `-0.061%` (`0.8976`) |
| `C_entry_only` | `124` | `44.4%` | `-0.073%` `[-0.893, +0.790]` | `0.973` | `-0.082` | **`10.75%`** | `-₹906.84` | `13.2%` | `0.2893` | `+0.328%` (`0.5387`) |
| `D_regime_only` | `130` | `37.7%` | `-0.646%` `[-1.484, +0.241]` | `0.768` | `-0.731` | `15.13%` | `-₹9,533.96` | `14.9%` | `0.2949` | `-0.245%` (`0.6417`) |
| **`E_economics_only`** | `170` | **`45.3%`** | **`+0.274%`** `[-0.546, +1.105]` | **`1.139`** | **`0.311`** | `23.45%` | **`+₹12,468.07`** | `48.4%` | `0.2780` | `+0.675%` (`0.1904`) |
| `F0_combined_uncal` | `32` | `37.5%` | `-0.286%` `[-2.059, +1.529]` | `0.876` | `-0.151` | `9.04%` | `-₹2,193.02` | `9.9%` | `0.2967` | `+0.115%` (`0.9036`) |
| `F_combined` (Calibrated) | `10` | `40.0%` | `+0.348%` `[-2.950, +3.431]` | `1.099` | *n<15* | `2.01%` | `+₹455.65` | `3.2%` | **`0.2304`** | `+0.749%` (`0.6409`) |

### B. Validation (`2024-07-01 .. 2025-06-30`) & Untouched Final Holdout (`2025-07-01 .. 2026-12-16`)
| Variant | VALIDATION (`N` / Mean Net / PF / Net P&L / Brier / `p`) | UNTOUCHED HOLDOUT (`N` / Mean Net / `95% CI` / PF / Net P&L / Brier / `p`) |
|---|---|---|
| `A_baseline` | `64` / `-1.568%` / `0.467` / `-₹12,471.85` / `0.3096` / `—` | `54` / `-1.441%` `[-2.495, -0.286]` / `0.498` / `-₹8,643.64` / `0.3148` / `—` |
| `B_challenge_only` | `43` / `-1.700%` / `0.479` / `-₹8,331.14` / `0.3170` / `0.8834` | `39` / `-2.424%` `[-3.623, -1.093]` / `0.309` / `-₹11,054.78` / `0.3405` / `0.2581` |
| `C_entry_only` | **`33` / `-0.775%` / `0.608` / `-₹3,612.52` / `0.3037` / `0.3743`** | `28` / `-1.969%` `[-3.257, -0.500]` / `0.330` / `-₹6,703.14` / `0.3470` / `0.5749` |
| `D_regime_only` | `36` / `-2.264%` / `0.332` / `-₹10,286.93` / `0.3369` / `0.4613` | `20` / `-1.989%` `[-3.578, -0.240]` / `0.354` / `-₹4,434.47` / `0.3067` / `0.6037` |
| `E_economics_only` | `41` / `-2.184%` / `0.349` / `-₹21,300.18` / `0.3141` / `0.5005` | **`37` / `-0.867%` `[-2.291, +0.645]` / `0.651` / `-₹7,482.71` / `0.2932` / `0.5431`** |
| `F0_combined_uncal` | `8` / `-1.604%` / `0.530` / `-₹3,171.44` / `0.3213` / `0.9820` | `6` / `-3.191%` `[-4.111, -2.218]` / `0.000` / `-₹4,528.68` / `0.4024` / `0.3253` |
| `F_combined` (Calibrated) | `3` / `+0.350%` / `0.947` / `-₹108.52` / **`0.2164`** / `0.4869` | `1` / `-4.122%` `[-4.122, -4.122]` / `0.000` / `-₹958.53` / **`0.2163`** / *n=1* |

---

## 3. Final Phase 3.6 Decision

> **Final Decision: `B. Improvements are inconclusive; further research is necessary.`**

### Evidence Supporting Conclusion `B` (Not `D`, `A`, or `C`)
1. **Why NOT `D` (Proceed to Phase 4 Predictive Modelling):** On the untouched final Holdout (`2025-07-01 .. 2026-12-16`), **zero** structural variants achieved positive mean net return (`A: -1.441%`, `B: -2.424%`, `C: -1.969%`, `D: -1.989%`, `E: -0.867%`, `F0: -3.191%`, `F: -4.122%` at `N=1`), and every variant trailed unconditional random 20d/30d entries (`+1.113%` / `+1.381%`) and exposure-matched Nifty 50.
2. **Why `B` (Inconclusive) Over `A` (Credible) or `C` (Total Redesign):** Four genuine structural gains were demonstrated:
   - Economics scaling (`E`) lifted the 4.19-year full profit factor from `0.844 -> 1.139` (`+₹12,468.07`),
   - Entry timing (`C`) halved Max DD (`24.45% -> 10.75%`) and improved Validation by `+0.793%`,
   - Regime substate intelligence (`D`) removed 96% `TRENDING_BULL` bias and cut Holdout trades `54 -> 20`,
   - Pure-NumPy Empirical-Bayes probability calibration dropped Holdout Brier score `0.3148 -> 0.2163`.
   However, stacking all four filters left `F0` with only `N=8/6` and `F` with `N=3/1` on Validation/Holdout, all permutation `p`-values exceeded `0.19`, and none of the trend/RS continuation rules held up cleanly during the sideways/choppy 2024–2026 NSE market.

**Next Step Gate:** Paused here after Phase 3.6 awaiting user review and explicit approval before designing any strategy hypothesis revision or Phase 4 modeling.
