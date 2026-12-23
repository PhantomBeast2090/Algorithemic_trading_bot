# Phase 3.8 — Alpha Refinement & Execution-Venue Separation Report

**Dataset Fingerprint (`dataset_sha256`):** `6f1a5cb787887fc0` ([`.reports/phase3_7_research_dataset.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_7_research_dataset.json))  
**Report Output Hash (`output_sha256`):** `38babe4150397627` ([`.reports/phase3_8_alpha_refinement.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_8_alpha_refinement.json))  
**Holdout Lockout Status:** `holdout_locked_out = true` (`<= 2025-06-30T23:59:59+00:00`; Phase 3.6 Final Holdout untouched)  
**Safeguards:** Pure-NumPy/Pandas, `UPSTOX_SANDBOX=True`, zero broker orders, zero mutations to live CNC/intraday engines.

---

## 1. Executive Decision & Holdout Unlock Gate

> **Holdout Unlock Verdict:** **`KEEP_HOLDOUT_LOCKED_NO_PROMISING_CNC_EDGE`** (`PROMISING = 0`, `INCONCLUSIVE = 3`, `REJECTED = 3`).

Phase 3.8 delivered major structural improvements in **portfolio construction and venue diagnosis**, yet did **not** yield an independently statistically significant (`PROMISING`) alpha signal across both `2018–2022` (`TRAIN`) and `2022–2025` (`VALIDATION`):

| Candidate / Overlay | Track | H | TRAIN IC (`nw_t`) | VAL IC (`nw_t`, `BH_q`) | VAL `raw_eqw` ExEQW | VAL Best Mode (`ExEQW`, `Sh`) | Status |
|---|---|---:|---:|---:|---:|---|---|
| **`R03_NOINT_RESID_MOM_12_1`** | 1: Resid Mom | `30d` | `+0.0362` (`+1.45`) | `+0.0248` (`+0.72`, `0.767`) | `-5.97%` | `band_hysteresis` (**`+35.48%`**, `1.73`) | **`INCONCLUSIVE`** |
| **`R04_RESID_MOM_PLUS_REV_TIMING`** | 2: Timing | `30d` | `+0.0364` (`+1.53`) | `+0.0238` (`+0.73`, `0.767`) | `+2.17%` | `band_hysteresis` (**`+24.34%`**, `1.68`) | **`INCONCLUSIVE`** |
| **`R05_CS_MOM_12_1_PLUS_REV_TIMING`** | 2: Timing | `30d` | `+0.0345` (`+1.10`) | `+0.0191` (`+0.53`, `0.767`) | `-5.74%` | `band_hysteresis` (`+9.70%`, `1.44`) | **`INCONCLUSIVE`** |
| `R01_NOINT_RESID_MOM_6M` | 1: Resid Mom | `20d` | `+0.0009` (`+0.05`) | `+0.0012` (`+0.05`, `0.957`) | `-29.49%` | `band_inv_vol_breadth_gold` (`+0.12%`, `2.19`) | `REJECTED` |
| `R02_OOS_BETA_RESID_MOM_6M` | 1: Resid Mom | `20d` | `-0.0030` (`-0.16`) | `+0.0018` (`+0.08`, `0.957`) | `-24.64%` | `band_inv_vol_breadth_gold` (`+0.08%`, `2.05`) | `REJECTED` |
| `R09_PRIOR_1D_REV_INTRADAY` | 3: MIS 1d | `1d` | `1d:+0.0266 (+5.26)` | `1d:+0.0338 (+6.25)` | — | `MIS L/S net -38.09 bps/d` | `REJECTED` |

*(For Track 3 venues on `H04_ST_REVERSAL_5D`: `H04_MIS_INTRADAY_1D = REJECTED` at `-41.56 bps/day`; `H04_FO_5D_PROXY = REJECTED` at `-1.13 bps/period` plus `₹5–10L/lot` margin barrier.)*

---

## 2. Synthesis of Core Discoveries

1. **Intercept Fix Verified, Horizon Sensitivity Revealed:** Eliminating the in-sample OLS intercept restored medium-term drift cleanly (`R01`/`R02` vs `ret_126d`: `+0.799`/`+0.802`; `R03` vs `ret_252_21d`: `+0.840`; vs `-ret_10d`: `~0.01` vs Phase 3.7 `H03`'s `+0.812`). Critically, `6m` residual drift (`R01`, `R02`) carries zero NSE alpha (`IC ≈ 0.001`), whereas **`12-1m` zero-intercept residual momentum (`R03`) outperforms raw 12-1m `H01` in both `TRAIN` (`+0.0362` vs `+0.0332`) and `VALIDATION` (`+0.0248` vs `+0.0185`)**, though `VAL_LATE` (`2024–2025`, `-0.0701`) still drags 30d `t`-stats below significance.
2. **Band Hysteresis (`R06`) Cut CNC Friction Below `1%/yr` & Reversed `EQW` Underperformance:** Keeping held positions inside top `40%` halved `30d` turnover (`29.7% -> 15.9%` Val, `13.5%` 7.5Y) and slashed Upstox CNC cost drag to **`0.82%/yr` (`9.77 bps`/rebal at `₹25k`)**. Applied to `R03` (`30d`), `VALIDATION` surged from `-5.97%` to **`+35.48%` above Equal-Weight** (`+139.18%` net, `nw_t = +1.95`, Sharpe `1.73`, positive across **all 5 calendar offsets** `+131.5%..+152.9%`), and `ALL_RESEARCH` (`7.5Y`) hit **`+345.46%` (`+67.12%` above EQW, Sharpe `1.09`)**. Adding 5d pullback timing (`R04`) further stabilized `VAL_LATE` (`+4.02%` / `+6.57%` net excess in `2024–2025` choppy conditions).
3. **Why Fast Reversal (`H04`, `R09`) Cannot Survive ANY Retail Cash/MIS Venue:**
   - Under `CNC`: `H04` (`5d`) breaks even at `5.6 bps` (Train) / `12.4 bps` (Val) round-trip — far below the **`34.61 bps` irreducible Indian CNC statutory tax floor** (`0.20%` STT + stamp + DP + slip).
   - Under **1-day Intraday MIS (`O[t+1] -> C[t+1]`)**: Next-day `O->C` equal-weight return is **negative** (`-8.56 bps/d` Train, `-4.48 bps/d` Val) because overnight gaps capture equity drift! Thus gross `Q5 - Q1` intraday spreads (`+5.08 bps/d` `H04`, `+8.52 bps/d` `R09`) cannot cover **`34–46 bps/day`** intraday MIS friction, causing `-26` to `-45 bps/day` losses.

---

## 3. Companion Phase 3.8 Reports

- [TRUE_RESIDUAL_MOMENTUM_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/TRUE_RESIDUAL_MOMENTUM_REPORT.md)
- [CNC_TURNOVER_AND_TIMING_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/CNC_TURNOVER_AND_TIMING_REPORT.md)
- [EXECUTION_VENUE_ECONOMICS_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/EXECUTION_VENUE_ECONOMICS_REPORT.md)
