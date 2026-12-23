# Phase 3.9 — Orthogonal Factor Evaluation (`N01`–`N08` vs `R03`, `H01`, `H04`, `H12`)

**Date:** 2026-12-18 (IST)  
**Frozen Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Canonical Output SHA-256:** `312ffab897c7f67a`  
**Source Data:** [phase3_9_non_momentum.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_9_non_momentum.json)  
**Orthogonality Implementation:** [`audit_non_momentum_orthogonality()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/non_momentum.py#L483-L575)

---

## 1. Effective Independent Factor Count ($N_{\text{eff}}$ Eigenvalue Participation Ratio)

Phase 3.7 documented severe multicollinearity across price-trend factors ($N_{\text{eff}} = 3.86$). Adding `N01`–`N08` genuinely expands structural cross-sectional dimensionality:

| Matrix Scope | TRAIN $N_{\text{eff}}$ | VALIDATION $N_{\text{eff}}$ | Eigenvalue Spectrum (`VALIDATION`) |
|---|---:|---:|---|
| Phase 3.7 `H01`–`H12` (reference) | `~3.86` | `~3.86` | Dominated by single momentum factor |
| Phase 3.9 `N01`–`N08` only (`8×8`) | **`6.339`** | **`6.208`** | `[1.9188, 1.5969, 1.3147, 0.9607, 0.9341, 0.4704, 0.4653, 0.3390]` |
| Phase 3.9 `12×12` (`N01`–`N08` + `[R03, H01, H04, H12]`) | **`8.106`** | **`8.100`** | `[2.1937, 1.9934, 1.7760, 1.6349, 0.9744, 0.9533, 0.8268, 0.4712, 0.4465, 0.3541, 0.2388, 0.1371]` |

---

## 2. Pairwise Rank Correlations & Incremental Orthogonalized IC (`⊥ R03, H12`)

Every `N01`–`N08` factor was two-stage cross-sectionally OLS-orthogonalized against Phase 3.8 `R03_NOINT_RESID_MOM_12_1` and Phase 3.7 `H12_LOW_VOL_QUALITY_TILT` (`_orthogonalize_scores`) and re-tested for incremental 30-day predictive power:

| Factor ID | Corr vs `R03` (TR / VA) | Corr vs `H01` (VA) | Corr vs `H04` (VA) | Corr vs `H12` (VA) | 30d Ortho IC (TR) | 30d Ortho IC (VA) | Ortho VAL `NW t` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `N01_OVN_INTRADAY_DECOMP` | `+0.010 / +0.096` | `+0.147` | `+0.174` | `-0.238` | `+0.0081` | `+0.0071` | `+0.37` |
| `N02_AMIHUD_ILLIQUIDITY` | `-0.101 / -0.024` | `-0.042` | `+0.002` | `-0.191` | `+0.0543` | `+0.0354` | `+1.53` |
| `N03_SEASONAL_SAME_CAL_MONTH` | `+0.200 / +0.054` | `+0.065` | `-0.016` | `-0.068` | `-0.0107` | `-0.0178` | `-0.96` |
| `N04_BETA_LOW_RISK_BAB` | `+0.100 / +0.032` | `-0.009` | `-0.007` | **`+0.502`** | `+0.0076` | `-0.0176` | `-0.82` |
| `N05_RANGE_TAIL_IDIOSYNCRATIC` | `+0.053 / -0.077` | `-0.091` | `+0.235` | **`+0.511`** | `+0.0313` | `-0.0220` | `-1.13` |
| `N06_CLV_VOLUME_FLOW` | `+0.002 / -0.033` | `-0.038` | `-0.304` | `+0.006` | `-0.0209` | `-0.0063` | `-0.35` |
| `N07_VOLUME_STABILITY_TURNOVER` | `-0.060 / -0.035` | `-0.013` | `+0.030` | `+0.299` | `-0.0147` | `-0.0292` | `-1.47` |
| `N08_IDIO_SKEW_REV` | `-0.080 / -0.064` | `-0.076` | `+0.078` | `-0.182` | `+0.0175` | `-0.0243` | `-1.34` |

### Key Structural Findings
1. **True Orthogonality vs Momentum:** All 8 non-momentum candidates exhibit `|r| < 0.10` vs `R03_NOINT_RESID_MOM_12_1` in `VALIDATION` (`max |r| = 0.096` for `N01`). `R03` and `H01` remain `r = +0.8594`.
2. **Moderate Loadings on Low-Volatility (`H12`):** `N04` (`-beta_126d`) correlates `+0.5025` with `H12` (`-vol_63d`), and `N05` (`-MAX_5`) correlates `+0.5112` with `H12`. Notice also internal cluster pairs `N02 vs N07 = -0.5225` (illiquidity vs low dollar-volume variance) and `N01 vs N06 = -0.5186` (overnight minus intraday return vs upper-close CMF).
3. **Only `N02` Retains Positive Incremental Alpha After Controlling for `R03 + H12`:** After regressing out both `R03` and `H12`, `N02`'s 30d `IC` drops slightly from `+0.0493` to `+0.0354 (t=+1.53)` (`TRAIN`: `+0.0543`); every other factor is flat or negative out-of-sample.

---

## 3. Strictly TRAIN-Only Selected Orthogonal Blend (Out-of-Sample `VALIDATION`)

To prevent validation leakage, `_build_train_only_orthogonal_blend()` selected up to 3 factors strictly using `TRAIN` 30d orthogonalized `IC > 0.005`, `|corr(R03)| < 0.35`, and `|corr(H12)| < 0.50` (`selection_rule = TRAIN_ORTHO_IC_GT_0.005_AND_LOW_CORR`):

- **Frozen Selection (Zero Validation Peeking):** `['N02_AMIHUD_ILLIQUIDITY', 'N08_IDIO_SKEW_REV', 'N01_OVN_INTRADAY_DECOMP']`

| Portfolio Strategy (30d CNC) | 30d IC (TR / VA) | Corr vs `R03` / `H12` (VA) | TRAIN Net (ExEQW) | VAL Net | VAL ExEQW | VAL Sh | VAL DD | VAL TO | ExT |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`R03_NOINT_RESID_MOM_12_1` (`band_hysteresis` baseline)** | `+0.0362 / +0.0248` | `+1.000 / -0.045` | `+86.75%` (`-2.56%`) | **`+139.18%`** | **`+35.48%`** | **`1.73`** | `17.55%` | **`15.9%`** | `+1.74` |
| **`ORTHO_BLEND_ONLY` (`band_hysteresis`)** | `+0.0426 / +0.0131` (`t=+0.50`) | `-0.016 / -0.315` | `+116.22%` (`+26.92%`) | `+128.60%` | `+24.90%` | `1.53` | `16.73%` | `31.8%` | `+1.21` |
| **`ORTHO_BLEND_ONLY` (`band_inv_vol`)** | `+0.0426 / +0.0131` | `-0.016 / -0.315` | `+106.33%` (`+17.03%`) | `+123.64%` | `+19.94%` | `1.56` | **`15.82%`** | `34.9%` | `+1.17` |
| **`R03 + 0.35*ORTHO_BLEND` (`band_hysteresis`)** | `+0.0440 / +0.0298` (`t=+0.91`) | `+0.933 / -0.139` | `+93.89%` (`+4.59%`) | `+124.11%` | `+20.41%` | `1.57` | `18.63%` | `18.0%` | `+1.17` |
| **`R03 + 0.35*ORTHO_BLEND` (`raw_eqw`)** | `+0.0440 / +0.0298` | `+0.933 / -0.139` | `+56.48%` (`-32.83%`) | `+104.87%` | `+1.17%` | `1.42` | `18.84%` | `34.4%` | `+0.17` |

### Empirical Takeaway on Orthogonal Blending
1. **Diversification Without Alpha Dilutes Returns:** The `ORTHO_BLEND_ONLY` (`rR03 = -0.016`) improves `TRAIN` dramatically (`+116.22%`, `ExEQW +26.92%` vs `R03`'s `-2.56%`) and reduces `band_inv_vol` `VALIDATION` drawdown slightly (`15.82%` vs `17.55%`), because `N02` adds genuinely uncorrelated exposure.
2. **Composite Does Not Beat Standalone `R03` Out-of-Sample:** Adding the 3-factor blend to `R03` (`R03 + 0.35*Blend`) raises headline 30d `IC` (`+0.0298` vs `+0.0248`) and improves `TRAIN` (`+4.59%` ExEQW vs `-2.56%`), **but reduces `VALIDATION` net return (`+124.11%` vs `+139.18%`), Sharpe (`1.57` vs `1.73`), and excess return (`+20.41%` vs `+35.48%`)** because `N08` inverted (`-0.0362`) and `N01` stalled (`+0.0125`) in 2022–2025.
3. Blending multiple weak OHLCV proxies cannot substitute for acquiring true fundamental/earnings orthogonal alpha (`N09`, `N10`) or fixing `N02`'s survivorship boundary.
