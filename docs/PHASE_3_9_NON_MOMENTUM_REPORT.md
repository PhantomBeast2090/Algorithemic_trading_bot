# Phase 3.9 — Orthogonal Non-Momentum Alpha Discovery Report

**Date:** 2026-12-18 (IST)  
**Research Scope:** Non-Momentum Cross-Sectional Anomalies (`N01`–`N08` testable OHLCV + `N09`–`N10` fundamental/PEAD audit)  
**Frozen Dataset SHA-256:** `6f1a5cb787887fc0` (`<= 2025-06-30T23:59:59+00:00`, `76` stocks, `2,106` bars)  
**Deterministic Output SHA-256:** `312ffab897c7f67a` (verified identical across consecutive CLI runs)  
**Holdout Status:** **100% SEALED (`holdout_locked_out = True`, decision = `KEEP_HOLDOUT_LOCKED_NO_PROMISING_NONMOM_EDGE`)**  
**Machine-Readable Report:** [phase3_9_non_momentum.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_9_non_momentum.json)  
**Implementation Module:** [non_momentum.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/non_momentum.py)

---

## 1. Executive Summary

Following Phases 3.7 and 3.8—which showed that cross-sectional price-trend signals cluster tightly into a single momentum factor—Phase 3.9 evaluated **10 non-momentum cross-sectional equity anomalies** strictly within the pre-cutoff research dataset (`<= 2025-06-30`), zero-lookahead verified, with zero Phase 3.6 Final Holdout bars touched.

1. **Verdict Counts (`N = 10`):**
   - `PROMISING`: **0**
   - `INCONCLUSIVE`: **1** (`N02_AMIHUD_ILLIQUIDITY`)
   - `REJECTED`: **7** (`N01`, `N03`, `N04`, `N05`, `N06`, `N07`, `N08`)
   - `REQUIRES_MORE_DATA`: **2** (`N09_FUNDAMENTAL_QUALITY_ROA_ROE`, `N10_EARNINGS_SURPRISE_PEAD`)
2. **True Orthogonality Achieved, Standalone Non-Momentum Edge Lacking:**
   - All 8 OHLCV non-momentum candidates exhibit near-zero rank correlation with Phase 3.8 `R03_NOINT_RESID_MOM_12_1` (`VALIDATION` `|r| <= 0.096`), lifting effective independent factors $N_{\text{eff}}$ to **`6.208`** across `N01`–`N08` and **`8.100`** across all 12 factors (up from `3.86` in Phase 3.7).
   - However, statistical predictive power fails out-of-sample across `N01`, `N03`, `N04`, `N05`, `N06`, `N07`, and `N08`. No candidate satisfies joint BH-FDR (`q <= 0.10`), multi-subsplit consistency (`VAL_EARLY` & `VAL_LATE`), and statistically significant CNC excess return (`ExT >= 1.5`).
3. **Forensic Size/Survivorship Finding on `N02_AMIHUD_ILLIQUIDITY`:**
   - Raw `N02` achieves `TRAIN IC = +0.0474 (t=+2.94)` and `VALIDATION IC = +0.0493 (t=+2.05)`, and survives the `10 bps/side` slippage stress test (`ExEQW = +21.64%`, `Sh = 1.62`), **but fails BH-FDR (`q = 0.163 > 0.10`), `VAL_LATE` durability (`IC = +0.0062`), and excess-return significance (`ExT = +0.99`)**.
   - Crucially, forensic decomposition shows `Corr(N02, -log(rupee_vol)) = +0.9431` in `VALIDATION` and **`92.27%` Nifty Next 50 portfolio share** (vs `38.16%` universe base rate). `N02_NEXT50_ONLY` spikes to `TRAIN IC = +0.1220 (t=+5.34)` due to survivorship in today's Nifty Next 50 roster (`TRENT.NS`, `ABB.NS`, `PIIND.NS`) and collapses to `VAL IC = +0.0119 (t=+0.30)`. Meanwhile `N02_NIFTY50_ONLY` holds `VAL IC = +0.0902 (t=+2.97)`. Thus `N02` is classified **`INCONCLUSIVE`**, not `PROMISING`.
4. **Holdout Decision:** Keep the Phase 3.6 Final Holdout (`2025-07-01 .. 2026-12-16`) **100% locked**.

---

## 2. Classification Matrix (All 10 Candidates)

| Factor ID | Family | H | TRAIN IC (NW t) | VAL IC (NW t) | BH q | VAL ExEQW (Best CNC) | ExT | Status |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `N01_OVN_INTRADAY_DECOMP` | Microstructure | 20d | `+0.0006` (`+0.04`) | `+0.0060` (`+0.31`) | `0.823` | `+10.54%` (`band_hysteresis`) | `+0.51` | `REJECTED` |
| `N02_AMIHUD_ILLIQUIDITY` | Liquidity Premium | 30d | `+0.0474` (`+2.94`) | `+0.0493` (`+2.05`) | `0.163` | `+22.00%` (`band_hysteresis`) | `+0.99` | `INCONCLUSIVE` |
| `N03_SEASONAL_SAME_CAL_MONTH` | Seasonality | 20d | `-0.0020` (`-0.13`) | `-0.0060` (`-0.34`) | `0.823` | `-38.89%` (`band_hysteresis`) | `-1.47` | `REJECTED` |
| `N04_BETA_LOW_RISK_BAB` | Low-Risk Anomaly | 30d | `+0.0059` (`+0.16`) | `-0.0140` (`-0.47`) | `0.823` | `-22.83%` (`band_hysteresis`) | `-1.05` | `REJECTED` |
| `N05_RANGE_TAIL_IDIOSYNCRATIC` | Lottery Demand | 30d | `+0.0249` (`+1.26`) | `-0.0450` (`-1.59`) | `0.257` | `-36.56%` (`band_inv_vol`) | `-1.75` | `REJECTED` |
| `N06_CLV_VOLUME_FLOW` | Order Flow | 10d | `-0.0063` (`-0.56`) | `-0.0022` (`-0.14`) | `0.915` | `-28.85%` (`band_hysteresis`) | `-1.53` | `REJECTED` |
| `N07_VOLUME_STABILITY_TURNOVER` | Liquidity Stability | 30d | `-0.0197` (`-0.88`) | `-0.0497` (`-2.30`) | `0.163` | `-28.71%` (`raw_eqw`) | `-1.55` | `REJECTED` |
| `N08_IDIO_SKEW_REV` | Skewness Pref. | 20d | `+0.0093` (`+0.68`) | `-0.0357` (`-1.95`) | `0.175` | `-36.26%` (`band_hysteresis`) | `-1.98` | `REJECTED` |
| `N09_FUNDAMENTAL_QUALITY_ROA_ROE` | Quality | 30d | N/A | N/A | N/A | N/A | N/A | `REQUIRES_MORE_DATA` |
| `N10_EARNINGS_SURPRISE_PEAD` | Event PEAD | 20d | N/A | N/A | N/A | N/A | N/A | `REQUIRES_MORE_DATA` |

---

## 3. Full Horizon & Sub-Split Diagnostics (`5d`, `10d`, `20d`, `30d` in `VALIDATION`)

| Factor | 5d IC (t) | 10d IC (t) | 20d IC (t) | 30d IC (t) | 30d SecNeut | 30d MktNeut | 30d VE / VL | 30d RAC |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `N01` | `+0.0084` (`+0.79`) | `+0.0057` (`+0.39`) | `+0.0060` (`+0.31`) | `+0.0125` (`+0.60`) | `-0.0052` | `-0.0008` | `+0.0326 / -0.0335` | `0.166` |
| `N02` | `+0.0115` (`+1.13`) | `+0.0158` (`+1.15`) | `+0.0330` (`+1.75`) | `+0.0493` (`+2.05`) | `+0.0454` | `+0.0684` | `+0.0686 / +0.0062` | `0.927` |
| `N03` | `+0.0049` (`+0.46`) | `+0.0040` (`+0.29`) | `-0.0060` (`-0.34`) | `-0.0189` (`-0.92`) | `-0.0056` | `-0.0229` | `-0.0066 / -0.0457` | `-0.014` |
| `N04` | `-0.0139` (`-0.92`) | `-0.0161` (`-0.80`) | `-0.0213` (`-0.81`) | `-0.0140` (`-0.47`) | `-0.0184` | `+0.0627` | `-0.0296 / +0.0200` | `0.926` |
| `N05` | `-0.0191` (`-1.71`) | `-0.0295` (`-1.92`) | `-0.0504` (`-2.23`) | `-0.0450` (`-1.59`) | `-0.0265` | `-0.0256` | `-0.0773 / +0.0265` | `0.313` |
| `N06` | `-0.0038` (`-0.37`) | `-0.0022` (`-0.14`) | `-0.0009` (`-0.04`) | `-0.0172` (`-0.89`) | `+0.0043` | `-0.0102` | `-0.0158 / -0.0192` | `-0.056` |
| `N07` | `-0.0193` (`-2.16`) | `-0.0281` (`-2.27`) | `-0.0418` (`-2.45`) | `-0.0497` (`-2.30`) | `-0.0367` | `-0.0562` | `-0.0804 / +0.0195` | `0.686` |
| `N08` | `-0.0194` (`-2.06`) | `-0.0285` (`-2.05`) | `-0.0357` (`-1.95`) | `-0.0362` (`-1.73`) | `-0.0286` | `-0.0503` | `-0.0373 / -0.0336` | `0.497` |

**Note on `N07_VOLUME_STABILITY_TURNOVER`:** Under the pre-registered Chordia et al. (2001) negative dollar-volume dispersion direction (`-std_63d(log(rupee_vol))`), `N07` produced negative `IC` in both `TRAIN` (`-0.0197`) and `VALIDATION` (`-0.0497`, `t=-2.30`), driven by `VAL_EARLY` (`-0.0804` vs `VAL_LATE` `+0.0195`). To preserve strict anti-HARKing discipline, no post-hoc sign reversal was applied.

---

## 4. CNC Portfolio Economics, Slippage Stress & Slot-Size Sensitivity

Baseline execution assumes Upstox equity delivery charges (`CostModel.upstox_delivery()`), `slot_notional_inr = ₹25,000`, `5 bps/side` slippage, `raw_eqw` vs `band_hysteresis` (keep top 40%) vs `band_inv_vol`:

| Factor (H) | Mode | TRAIN Net (ExEQW) | VAL Net | VAL ExEQW | VAL Sh | VAL DD | VAL TO | ExT |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `R03_NOINT_RESID_MOM_12_1` (30d) | `band_hysteresis` | `+86.75%` (`-2.56%`) | `+139.18%` | `+35.48%` | `1.73` | `17.55%` | `15.9%` | `+1.74` |
| `N02_AMIHUD_ILLIQUIDITY` (30d) | `raw_eqw` | `+119.91%` (`+30.60%`) | `+120.45%` | `+16.75%` | `1.54` | `16.29%` | `30.2%` | `+0.92` |
| `N02_AMIHUD_ILLIQUIDITY` (30d) | `band_hysteresis` | `+181.39%` (`+92.08%`) | `+125.70%` | `+22.00%` | `1.63` | `16.95%` | `7.0%` | `+0.99` |
| `N02_AMIHUD_ILLIQUIDITY` (30d) | `band_inv_vol` | `+161.48%` (`+72.18%`) | `+114.02%` | `+10.32%` | `1.56` | `17.32%` | `11.5%` | `+0.52` |
| `N01_OVN_INTRADAY_DECOMP` (20d) | `band_hysteresis` | `+45.17%` (`-39.77%`) | `+114.97%` | `+10.54%` | `1.58` | `22.48%` | `44.8%` | `+0.51` |
| `N04_BETA_LOW_RISK_BAB` (30d) | `band_hysteresis` | `+99.69%` (`+10.38%`) | `+80.87%` | `-22.83%` | `1.34` | `18.47%` | `9.6%` | `-1.05` |
| `N05_RANGE_TAIL_IDIOSYNCRATIC` (30d) | `band_inv_vol` | `+72.69%` (`-16.62%`) | `+67.14%` | `-36.56%` | `1.33` | `15.77%` | `44.6%` | `-1.75` |
| `N06_CLV_VOLUME_FLOW` (10d) | `band_hysteresis` | `+48.49%` (`-36.76%`) | `+77.27%` | `-28.85%` | `1.46` | `17.47%` | `36.9%` | `-1.53` |
| `N07_VOLUME_STABILITY_TURNOVER` (30d) | `raw_eqw` | `+50.32%` (`-38.99%`) | `+74.99%` | `-28.71%` | `1.21` | `13.79%` | `47.1%` | `-1.55` |
| `N08_IDIO_SKEW_REV` (20d) | `band_hysteresis` | `+74.96%` (`-9.97%`) | `+68.17%` | `-36.26%` | `1.46` | `12.95%` | `28.8%` | `-1.98` |
| `N03_SEASONAL_SAME_CAL_MONTH` (20d) | `band_hysteresis` | `+31.47%` (`-53.46%`) | `+65.54%` | `-38.89%` | `1.15` | `22.85%` | `57.1%` | `-1.47` |

**`N02` `10 bps/side` Illiquidity Slippage Stress Test (`VALIDATION`, 30d):**
- `raw_eqw`: Net `+118.91%`, ExEQW `+15.21%`, Sharpe `1.52`, Cost/yr `1.80%`, ExT `+0.84`
- `band_hysteresis`: Net `+125.34%`, ExEQW `+21.64%`, Sharpe `1.62`, Cost/yr `0.42%`, ExT `+0.98`
- `band_inv_vol`: Net `+113.46%`, ExEQW `+9.76%`, Sharpe `1.56`, Cost/yr `0.68%`, ExT `+0.50`

**Slot-Size Sensitivity (`VALIDATION`, 30d `band_hysteresis`):**
- `N02_AMIHUD_ILLIQUIDITY`: `₹15k` -> Net `+125.00%` (`ExEQW +21.30%`, Cost/yr `0.47%`); `₹25k` -> `+125.70%` (`+22.00%`, `0.36%`); `₹50k` -> `+126.20%` (`+22.50%`, `0.28%`).
- `N01_OVN_INTRADAY_DECOMP` (30d): `₹15k` -> `+121.07%` (`+17.37%`, Cost/yr `3.35%`); `₹25k` -> `+126.34%` (`+22.64%`, `2.50%`); `₹50k` -> `+130.20%` (`+26.50%`, `1.89%`).
- `N05_RANGE_TAIL_IDIOSYNCRATIC`: `₹15k` -> `+59.88%` (`-43.82%`, `2.98%`); `₹25k` -> `+63.28%` (`-40.42%`, `2.23%`); `₹50k` -> `+65.76%` (`-37.94%`, `1.69%`).

---

## 5. Forensic Decomposition of `N02_AMIHUD_ILLIQUIDITY`: Size & Survivorship Audit

Because `N02` is the sole factor clearing nominal positive `IC` in both `TRAIN` and `VALIDATION`, [non_momentum.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/non_momentum.py) decomposes what `N02` actually captures:

1. **Near-Identity with Inverse Dollar Volume:** Spearman rank correlation between `N02_AMIHUD_ILLIQUIDITY` and `-log(21d close * volume)` is **`+0.9466` (`TRAIN`)** and **`+0.9431` (`VALIDATION`)**.
2. **Extreme Nifty Next 50 Tilt:** Although Nifty Next 50 stocks are `38.16%` (`29/76`) of the static research universe, they constitute **`85.05%` (`TRAIN`)**, **`90.59%` (`VAL_EARLY`)**, **`97.78%` (`VAL_LATE`)**, and **`92.27%` (`VALIDATION`)** of `N02`'s Q5 top bucket (frequent holdings: `BOSCHLTD.NS`, `BERGEPAINT.NS`, `TORNTPHARM.NS`, `PIIND.NS`, `MUTHOOTFIN.NS`, `MARICO.NS`, `COLPAL.NS`, `SHREECEM.NS`).
3. **Sub-Universe & Residual Disaggregation (`30d` Non-Overlapping IC):**

| Variant | TRAIN IC (t) | VAL IC (t) | VAL_EARLY | VAL_LATE | Interpretation |
|---|---:|---:|---:|---:|---|
| `N02_NEXT50_ONLY` (`29` stocks) | `+0.1220` (`+5.34`) | `+0.0119` (`+0.30`) | `-0.0326` | `+0.1120` | Huge `TRAIN` survivorship spike collapses in `VAL` |
| `N02_NIFTY50_ONLY` (`47` stocks) | `+0.0385` (`+1.71`) | `+0.0902` (`+2.97`) | `+0.1146` | `+0.0353` | Strongest large-cap OOS signal (`t = +2.97`) |
| `PURE_NEG_RUPEE_VOL` (`-log RV`) | `+0.0453` (`+2.79`) | `+0.0389` (`+1.61`) | `+0.0516` | `+0.0099` | Pure size proxy captures ~79% of raw `N02` `VAL IC` |
| `N02_ORTHO_NEG_RVOL` (`⊥ -log RV`) | `+0.0208` (`+0.95`) | `+0.0169` (`+0.75`) | `+0.0058` | `+0.0433` | Residual Amihud price-impact is statistically flat |

**Conclusion on `N02`:** Raw `N02` across the full 76-stock universe acts primarily as a size tilt into current Nifty Next 50 constituents that carries unquantified index-inclusion survivorship bias (`TRAIN +0.1220 -> VAL +0.0119`). Yet inside `NIFTY50_UNIVERSE` alone (`47` stocks), low rupee-volume / Amihud liquidity yields `+0.0902 (t=+2.97)` out-of-sample. Acquiring point-in-time historical NSE index constituent rosters is required before promoting any liquidity factor.

---

## 6. Recommendation & Next Steps

- **Keep Final Holdout Sealed:** `0` non-momentum factors cleared `PROMISING`; only `R03_NOINT_RESID_MOM_12_1` (`band_hysteresis`, `ExEQW +35.48%`, `Sh 1.73`, `BH q=0.228`) and `N02` (`INCONCLUSIVE`) remain active research candidates.
- **Targeted Follow-Up Before Any Phase 4 or Holdout Decision:**
  1. Source historical point-in-time Nifty 50 / Nifty Next 50 constituent membership (`2017–2025`) to eliminate static-roster survivorship bias in `N02`.
  2. Source point-in-time quarterly NSE financial statements and announcement dates (`2017–2025`) to unlock `N09` (Quality) and `N10` (PEAD) — see [FUNDAMENTAL_DATA_AUDIT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/FUNDAMENTAL_DATA_AUDIT.md).
  3. Investigate orthogonal cross-factor combinations only after resolving the survivorship and fundamental data gaps (see [ORTHOGONAL_FACTOR_EVALUATION.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/ORTHOGONAL_FACTOR_EVALUATION.md)).
