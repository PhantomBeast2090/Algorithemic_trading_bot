# Phase 3.10 — Point-in-Time Data Infrastructure & Survivorship-Free Alpha Validation Report

**Date:** 2026-12-18 (IST)  
**Research Scope:** Point-in-Time (`PIT_NIFTY50`) vs Static Survivor-Biased (`STATIC_2025_NIFTY50`) validation (`2016-12-01 .. 2025-06-30`)  
**Frozen PIT Dataset:** [phase3_10_pit_nifty50_dataset.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_10_pit_nifty50_dataset.json) (`dataset_sha256 = 2906803256778ebe`, `72` Yahoo OHLCV symbols + `1` merged delisting `HDFC.NS`)  
**Deterministic Output SHA-256:** `ea39d0f22ab2e80f` (verified identical across consecutive offline CLI runs)  
**Holdout Status:** **100% SEALED (`holdout_locked_out = True`, decision = `KEEP_HOLDOUT_LOCKED_NO_PROMISING_PIT_EDGE`)**  
**Machine-Readable Report:** [phase3_10_pit_validation.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_10_pit_validation.json)  
**Implementation:** [pit_store.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_store.py) & [pit_validation.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_validation.py)

---

## 1. Executive Summary

Phases 3.7–3.9 evaluated hypotheses across a static 2025 roster (`NIFTY75_UNIVERSE` / `NIFTY50_UNIVERSE`). Phase 3.10 eliminated constituent lookahead by reconstructing the **exact historical Nifty 50 membership calendar** across `17` rebalance/corporate-action dates (`2017-03-31 .. 2025-03-28`, `25` 1-for-1 replacements, `75` intervals preserving `N = 50` logical members on every bar), downloading historical OHLCV (`<= 2025-06-30`) for all `72` Yahoo-available historical members, masking sector leave-one-out peers strictly to active members, and testing every prior lead candidate head-to-head against `STATIC_2025_NIFTY50`:

1. **Verdict Counts (`N = 10`):**
   - `PROMISING`: **0**
   - `INCONCLUSIVE`: **2** (`H04_ST_REVERSAL_5D`, `BLEND_R03_N02_50_50`)
   - `REJECTED`: **6** (`N02_AMIHUD_ILLIQUIDITY`, `PURE_NEG_RUPEE_VOL`, `N02_ORTHO_NEG_RVOL`, `R03_NOINT_RESID_MOM_12_1`, `H01_CS_MOM_12_1`, `H12_LOW_VOL_QUALITY_TILT`)
   - `REQUIRES_MORE_DATA`: **2** (`N09_FUNDAMENTAL_QUALITY_ROA_ROE`, `N10_EARNINGS_SURPRISE_PEAD` — gated automatically by `PITDataStore.audit_fundamental_coverage()`)
2. **Severe Survivorship Inflation Quantified:**
   - Equal-weight Nifty 50 benchmark return was inflated by **`+48.44%`** in `TRAIN` (`+103.44%` static vs `+55.00%` PIT) and **`+17.36%`** in `VALIDATION` (`+96.88%` static vs `+79.52%` PIT).
   - **Residual Momentum (`R03`) & Price Momentum (`H01`) Collapse Under PIT:** In `VALIDATION`, `R03` falls from `STATIC IC = +0.0310` to **`PIT IC = +0.0070 (t=+0.23, BH q=0.868)`** (`VAL_LATE = -0.0826`), with `band_hysteresis` net return dropping **`-38.28%`** (`+118.62%` -> `+80.34%`, `ExEQW +22.11% -> +0.82%`). `H01` drops **`-58.24%`** (`+125.71%` -> `+67.47%`, `ExEQW +29.20% -> -12.05%`).
   - **`N02_AMIHUD_ILLIQUIDITY` Reverses in `TRAIN`:** Under static 2025 Nifty 50 survivors, `N02` posted `TRAIN IC = +0.0436` (`Net = +256.51%`, `ExEQW = +153.07%`). Once exited/distressed Nifty 50 stocks (`VEDL.NS`, `INDUSTOWER.NS`, `HINDPETRO.NS`, `IOC.NS`, `ZEEL.NS`) enter on their real membership spans, `N02` `TRAIN IC` flips to **`-0.0139 (t=-0.54)`** (`band_hysteresis` Net falls `+256.51% -> +66.74%`). While `N02` retains `VALIDATION IC = +0.0571 (t=+2.07)` and survives `10 bps/side` slippage (`+24.17%` `ExEQW`), it fails `TRAIN > 0`, `BH q <= 0.10` (`q = 0.294`), and `ExT >= 1.5` (`+1.14`), earning **`REJECTED`**.
   - **Only `H04_ST_REVERSAL_5D` Preserves True Out-of-Sample Statistical IC (`+0.0372, t=+3.22, BH q=0.041`)**, unchanged from `STATIC` (`+0.0335`), confirming 5-day mean reversion is free of long-horizon winner survivorship — yet CNC charges + `81.6%` turnover render it unviable (`ExEQW = -76.80%`).
3. **Final Holdout Remains 100% Sealed:** `KEEP_HOLDOUT_LOCKED_NO_PROMISING_PIT_EDGE`.

---

## 2. Classification Matrix (Survivorship-Free `PIT_NIFTY50`)

| Factor ID | H | PIT TR IC (t) | PIT VA IC (t) | PIT BH q | VE / VL | Best CNC Mode | PIT VA ExEQW (Sh) | ExT | Status |
|---|---:|---:|---:|---:|---|---:|---:|---:|---|
| `N02_AMIHUD_ILLIQUIDITY` | 30d | `-0.0139` (`-0.54`) | `+0.0571` (`+2.07`) | `0.294` | `+0.0578 / +0.0551` | `raw_eqw` | `+25.89%` (`1.56`) | `+1.14` | `REJECTED` |
| `PURE_NEG_RUPEE_VOL` | 30d | `-0.0023` (`-0.09`) | `+0.0455` (`+1.55`) | `0.386` | `+0.0429 / +0.0510` | `raw_eqw` | `+0.01%` (`1.33`) | `+0.00` | `REJECTED` |
| `N02_ORTHO_NEG_RVOL` | 30d | `-0.0182` (`-0.59`) | `+0.0074` (`+0.29`) | `0.868` | `-0.0080 / +0.0429` | `band_hysteresis` | `+9.91%` (`1.32`) | `+0.61` | `REJECTED` |
| `R03_NOINT_RESID_MOM_12_1` | 30d | `+0.0381` (`+1.23`) | `+0.0070` (`+0.23`) | `0.868` | `+0.0463 / -0.0826` | `band_inv_vol` | `+5.63%` (`1.24`) | `+0.43` | `REJECTED` |
| `H01_CS_MOM_12_1` | 30d | `+0.0387` (`+1.10`) | `+0.0063` (`+0.20`) | `0.868` | `+0.0585 / -0.1128` | `raw_eqw` | `-7.30%` (`1.09`) | `-0.27` | `REJECTED` |
| `H04_ST_REVERSAL_5D` | 5d | `+0.0112` (`+1.11`) | `+0.0372` (`+3.22`) | **`0.041`** | `+0.0525 / +0.0063` | `raw_eqw` | `-76.80%` (`0.29`) | `-4.41` | `INCONCLUSIVE` |
| `H12_LOW_VOL_QUALITY_TILT` | 30d | `+0.0177` (`+0.50`) | `-0.0116` (`-0.32`) | `0.868` | `-0.0399 / +0.0517` | `raw_eqw` | `-19.60%` (`1.08`) | `-0.99` | `REJECTED` |
| `BLEND_R03_N02_50_50` | 30d | `+0.0017` (`+0.08`) | `+0.0559` (`+1.88`) | `0.294` | `+0.0836 / -0.0074` | `band_hysteresis` | `+10.48%` (`1.28`) | `+0.57` | `INCONCLUSIVE` |
| `N09_FUNDAMENTAL_QUALITY_ROA_ROE` | 30d | — | — | — | — | `N/A` | — | — | `REQUIRES_MORE_DATA` |
| `N10_EARNINGS_SURPRISE_PEAD` | 20d | — | — | — | — | `N/A` | — | — | `REQUIRES_MORE_DATA` |

---

## 3. CNC Execution & `10 bps/side` Stress Test (`PIT_NIFTY50`)

All portfolio backtests trade causal next-open (`O[t+1] -> O[t+1+H]`), charging full `CostModel.upstox_delivery()` CNC statutory levies (`slot_notional_inr = ₹25,000`) plus `5 bps/side` baseline slippage (`10 bps/side` stressed):

| Factor | Mode | PIT TRAIN Net (ExEQW) | PIT VAL Net | PIT VAL ExEQW | PIT VAL Sh | DD | TO | 10bps VAL Net (ExEQW) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `N02_AMIHUD_ILLIQUIDITY` | `raw_eqw` | `+17.16%` (`-37.83%`) | `+105.41%` | `+25.88%` | `1.56` | `10.22%` | `35.8%` | `+103.69%` (`+24.17%`) |
| `N02_AMIHUD_ILLIQUIDITY` | `band_hysteresis` | `+66.74%` (`+11.74%`) | `+97.83%` | `+18.31%` | `1.52` | `10.93%` | `11.7%` | `+97.30%` (`+17.77%`) |
| `R03_NOINT_RESID_MOM_12_1` | `raw_eqw` | — | `+63.63%` | `-15.89%` | `1.00` | `20.84%` | `35.0%` | — |
| `R03_NOINT_RESID_MOM_12_1` | `band_hysteresis` | — | `+80.34%` | `+0.82%` | `1.15` | `20.55%` | `16.7%` | — |
| `R03_NOINT_RESID_MOM_12_1` | `band_inv_vol` | — | `+85.15%` | `+5.63%` | `1.24` | `19.04%` | `19.7%` | — |
| `H01_CS_MOM_12_1` | `band_hysteresis` | — | `+67.47%` | `-12.05%` | `1.05` | `22.86%` | `16.7%` | — |
| `BLEND_R03_N02_50_50` | `raw_eqw` | `+34.56%` (`-20.43%`) | `+57.74%` | `-21.78%` | `0.93` | `20.77%` | `36.7%` | `+56.39%` (`-23.14%`) |
| `BLEND_R03_N02_50_50` | `band_hysteresis` | `+36.94%` (`-18.05%`) | `+90.00%` | `+10.48%` | `1.28` | `22.08%` | `17.5%` | `+89.23%` (`+9.71%`) |

*(See [SURVIVORSHIP_BIAS_QUANTIFICATION.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/SURVIVORSHIP_BIAS_QUANTIFICATION.md) for the exact per-factor survivorship deltas and distressed-exit holding attribution.)*

---

## 4. Path Forward

1. **Do NOT unlock the Phase 3.6 Final Holdout:** Zero price/volume/momentum factors survive survivorship-free testing on Nifty 50 with reliable statistical + economic significance.
2. **Ingest Real Historical PIT Fundamental & Earnings Data into [PITDataStore](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_store.py):** Both `N09_FUNDAMENTAL_QUALITY_ROA_ROE` and `N10_EARNINGS_SURPRISE_PEAD` are now coded, unit-tested for zero filing-date/restatement leakage (`compute_pit_quality_scores`, `compute_pit_pead_scores`), and ready to evaluate the moment multi-year NSE XBRL/BSE filing-dated CSVs (`2017–2025`, `>=30` symbols across `>=5` years) are supplied.
3. **Expand PIT Universe Constituents Beyond Large-Cap 50:** Reconstruct historical PIT Nifty Next 50 / Nifty 100 / Nifty Midcap 150 constituent calendars to test cross-sectional anomalies in broader, less-efficient NSE breadth without survivorship bias.
