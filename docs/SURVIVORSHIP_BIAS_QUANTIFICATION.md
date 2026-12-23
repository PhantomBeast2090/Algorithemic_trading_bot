# Phase 3.10 — Survivorship Bias Quantification & Distressed Exit Audit

**Date:** 2026-12-18 (IST)  
**Canonical Dataset:** [phase3_10_pit_nifty50_dataset.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_10_pit_nifty50_dataset.json) (`2906803256778ebe`)  
**Canonical Results:** [phase3_10_pit_validation.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_10_pit_validation.json) (`ea39d0f22ab2e80f`)

---

## 1. Benchmark & Cross-Sectional Survivorship Bias (`STATIC_2025_NIFTY50 − PIT_NIFTY50`)

Using identical evaluation dates (`2018-01 .. 2025-06`), identical signal code, and identical Upstox CNC fee schedules, the only difference between `STATIC_2025_NIFTY50` and `PIT_NIFTY50` is replacing the ex-post June 2025 Nifty 50 list with the true historical Nifty 50 constituents (`50` active members per day, `HDFC.NS` merger disclosed). All portfolio deltas below compare `band_hysteresis` (`H = primary_horizon`) in `VALIDATION` (`2022-07-01 .. 2025-06-30`):

| Factor (H) | EQW VA (`PIT` vs `STA`) | `IC` TR (`PIT` -> `STA`, `Δ`) | `IC` VA (`PIT` -> `STA`, `Δ`) | Net Return VA (`PIT` -> `STA`, `ΔNet`) | Excess vs EQW VA (`PIT` -> `STA`, `ΔEx`) | Sharpe (`PIT` -> `STA`) |
|---|---:|---:|---:|---:|---:|---:|
| `N02_AMIHUD_ILLIQUIDITY` (30d) | `+79.52%` / `+96.88%` | `-0.0139 -> +0.0436` (`+0.0575`) | `+0.0571 -> +0.0884` (`+0.0313`) | `+97.83% -> +141.63%` (**`+43.80%`**) | `+18.31% -> +44.76%` (**`+26.45%`**) | `1.52 -> 1.77` |
| `PURE_NEG_RUPEE_VOL` (30d) | `+79.52%` / `+96.88%` | `-0.0023 -> +0.0398` (`+0.0421`) | `+0.0455 -> +0.0670` (`+0.0215`) | `+65.37% -> +125.54%` (**`+60.17%`**) | `-14.15% -> +28.66%` (**`+42.81%`**) | `1.18 -> 1.62` |
| `N02_ORTHO_NEG_RVOL` (30d) | `+79.52%` / `+96.88%` | `-0.0182 -> +0.0322` (`+0.0504`) | `+0.0074 -> +0.0440` (`+0.0366`) | `+89.43% -> +119.22%` (**`+29.79%`**) | `+9.91% -> +22.34%` (**`+12.44%`**) | `1.32 -> 1.41` |
| `R03_NOINT_RESID_MOM_12_1` (30d) | `+79.52%` / `+96.51%` | `+0.0381 -> +0.0405` (`+0.0023`) | `+0.0070 -> +0.0310` (**`+0.0240`**) | `+80.34% -> +118.62%` (**`+38.28%`**) | `+0.82% -> +22.11%` (**`+21.29%`**) | `1.15 -> 1.51` |
| `H01_CS_MOM_12_1` (30d) | `+79.52%` / `+96.51%` | `+0.0387 -> +0.0324` (`-0.0063`) | `+0.0063 -> +0.0304` (**`+0.0241`**) | `+67.47% -> +125.71%` (**`+58.24%`**) | `-12.05% -> +29.20%` (**`+41.25%`**) | `1.05 -> 1.49` |
| `H04_ST_REVERSAL_5D` (5d) | `+86.14%` / `+103.61%` | `+0.0112 -> +0.0061` (`-0.0051`) | `+0.0372 -> +0.0335` (`-0.0037`) | `+2.10% -> +7.71%` (`+5.61%`) | `-84.04% -> -95.90%` (`-11.86%`) | `0.12 -> 0.25` |
| `H12_LOW_VOL_QUALITY_TILT` (30d) | `+79.52%` / `+97.25%` | `+0.0177 -> -0.0200` (`-0.0377`) | `-0.0116 -> -0.0575` (`-0.0459`) | `+57.75% -> +53.65%` (`-4.10%`) | `-21.77% -> -43.60%` (`-21.83%`) | `1.16 -> 1.10` |
| `BLEND_R03_N02_50_50` (30d) | `+79.52%` / `+96.51%` | `+0.0017 -> +0.0600` (`+0.0583`) | `+0.0559 -> +0.0813` (`+0.0254`) | `+90.00% -> +172.52%` (**`+82.52%`**) | `+10.48% -> +76.01%` (**`+65.53%`**) | `1.28 -> 1.69` |

### Why Static Membership Misled Momentum & Liquidity Studies
1. **`TRAIN` Benchmark Inflation (`+48.44%`):** Static 2025 equal-weight benchmark (`+103.44%`) almost doubled true PIT Nifty 50 equal-weight (`+55.00%`) by retroactively owning future index winners (`TRENT.NS`, `BEL.NS`, `ADANIENT.NS`, `APOLLOHOSP.NS`) during `2018–2022`.
2. **`R03` & `H01` Out-of-Sample Collapse (`-77%` / `-79%` IC Drop):** Replacing `UPL.NS`, `DIVISLAB.NS`, `LTM.NS`, `BPCL.NS`, `BRITANNIA.NS`, `IOC.NS`, `SHREECEM.NS` retroactively with `TRENT.NS`, `BEL.NS`, `JIOFIN.NS`, `ETERNAL.NS` artificially fed momentum strategies the exact stocks whose rallies earned index inclusion in 2024–2025! Under strict PIT membership, `R03` `VALIDATION IC` collapses from `+0.0310` to `+0.0070` (`ExEQW +0.82%`).
3. **`N02` Sign Inversion in `TRAIN` (`+0.0436 -> -0.0139`):** Because low-rupee-volume large-caps about to be expelled from Nifty 50 are disproportionately failing businesses, forcing `N02` to rank actual incumbents in 2018–2022 drags it into `VEDL.NS`, `INDUSTOWER.NS`, `HINDPETRO.NS`, `IOC.NS`, and `ZEEL.NS`.

---

## 2. Exited & Distressed Constituent Holding Attribution (`PIT_NIFTY50`, 30d `band_hysteresis`)

Total PIT rebalances evaluated across `TRAIN + VALIDATION`: `61`.

| Symbol | Membership Span | Exit Reason | Bars Active | Return in Index | Pre-Exit 60d Ret | Held by `N02` | Held by `R03` | Held by `BLEND` |
|---|---|---|---:|---:|---:|---:|---:|---:|
| `BHEL.NS` | `2016-01-01..2017-03-31` | Inadequate market cap | `83` | `+28.39%` | `+34.94%` | `0` | `0` | `0` |
| `IDEA.NS` | `2016-01-01..2017-03-31` | Inadequate market cap | `83` | `+19.57%` | `+16.14%` | `0` | `0` | `0` |
| `GRASIM.NS` (span 1) | `2016-01-01..2017-05-26` | Demerger (re-entered 2018) | `1907` | `+342.84%` | `+8.61%` | `39` | `15` | `34` |
| `ACC.NS` | `2016-01-01..2017-09-29` | Inadequate market cap | `207` | `+24.32%` | `+4.79%` | `0` | `0` | `0` |
| `BANKBARODA.NS` | `2016-01-01..2017-09-29` | Inadequate market cap | `207` | `-13.64%` | `-13.05%` | `0` | `0` | `0` |
| `TATAPOWER.NS` | `2016-01-01..2017-09-29` | Inadequate market cap | `207` | `+7.84%` | `-3.25%` | `0` | `0` | `0` |
| `AMBUJACEM.NS` | `2016-01-01..2018-04-02` | Inadequate market cap | `329` | `+13.87%` | `-14.23%` | `2` | `0` | `2` |
| `AUROPHARMA.NS` | `2016-01-01..2018-04-02` | Inadequate market cap | `329` | `-24.49%` | `-18.23%` | `0` | `0` | `0` |
| `BOSCHLTD.NS` | `2016-01-01..2018-04-02` | Inadequate market cap | `329` | `-10.97%` | `-10.24%` | `2` | `0` | `0` |
| `LUPIN.NS` | `2016-01-01..2018-09-28` | Inadequate market cap | `453` | `-39.99%` | `-0.21%` | `0` | `0` | `0` |
| `HINDPETRO.NS` | `2017-09-29..2019-03-29` | Inadequate market cap | `367` | `-31.19%` | `+9.51%` | **`11`** | `0` | `3` |
| `SAMMAANCAP.NS` | `2017-03-31..2019-09-27` | Inadequate market cap | `611` | **`-53.84%`** | `-30.91%` | `0` | `4` | `4` |
| `YESBANK.NS` | `2016-01-01..2020-03-19` | RBI reconstruction | `810` | **`-73.18%`** | `+17.61%` | `0` | `0` | `0` |
| `VEDL.NS` | `2017-05-26..2020-07-31` | Proposed delisting | `780` | **`-44.48%`** | `+39.58%` | **`16`** | `0` | `11` |
| `INDUSTOWER.NS` | `2016-01-01..2020-09-25` | Merger | `940` | **`-45.90%`** | `-23.02%` | **`23`** | `0` | `22` |
| `ZEEL.NS` | `2016-01-01..2020-09-25` | Inadequate market cap | `940` | **`-57.48%`** | `+9.29%` | `4` | `0` | `3` |
| `GAIL.NS` | `2016-01-01..2021-03-31` | Inadequate market cap | `1066` | `+25.87%` | `+11.45%` | `16` | `0` | `15` |
| `IOC.NS` | `2017-03-31..2022-03-31` | Inadequate market cap | `1231` | `-12.75%` | `+8.70%` | **`25`** | `0` | `11` |
| `SHREECEM.NS` | `2020-03-19..2022-09-30` | Inadequate market cap | `629` | `+20.79%` | `+10.59%` | `19` | `0` | `9` |
| `HDFC.NS` | `2016-01-01..2023-07-13` | HDFC-HDFC Bank merger | `0` *(delisted)* | — | — | `0` | `0` | `0` |
| `UPL.NS` | `2017-09-29..2024-03-28` | Inadequate market cap | `1599` | `-5.73%` | `-22.72%` | `14` | `3` | `8` |
| `DIVISLAB.NS` | `2020-09-25..2024-09-30` | Inadequate market cap | `990` | `+82.99%` | `+20.45%` | `10` | `9` | `7` |
| `LTM.NS` | `2023-07-13..2024-09-30` | Inadequate market cap | `298` | `+27.01%` | `+12.25%` | `0` | `0` | `2` |
| `BPCL.NS` | `2016-01-01..2025-03-28` | Inadequate market cap | `2054` | `+125.16%` | `-4.67%` | `29` | `2` | `23` |
| `BRITANNIA.NS` | `2019-03-29..2025-03-28` | Inadequate market cap | `1480` | `+76.39%` | `+0.97%` | `20` | `11` | `16` |
