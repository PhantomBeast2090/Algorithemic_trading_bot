# Sector Rotation & Breadth Divergence Report (`H05`, `H08`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Report Hash:** `d0341f08791a2d65` | **Classification:** `REJECTED` (`H05`, `H08`)

---

## 1. `H05_SECTOR_ROTATION` (Causal LOO Sector Leadership & Acceleration)

**Hypothesis:** Stocks belonging to sectors with high 63-day risk-adjusted peer return (`65%`) and 21-day acceleration (`35%`) outperform lagging sectors over 20 sessions. Leave-one-out peer sector returns exclude stock `i`'s own return (`sector_loo_ret`).

| Split | 20d IC (`nw_t`, `BH_q`) | Sec-Neut IC | `Q5` Gross / Net | Net Ex vs EQW | `SN_Q5` Net (`ExEQW`) | `L/S` Gross Spread | Turnover (`Ann Cost`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `TRAIN` | `-0.0014` (`-0.08`, `0.982`) | `+0.0173` (`+3.00`) | `+43.32%` / `+15.63%` | `-69.30%` | `+73.04%` (`-11.89%`) | `-0.165%` (`-0.22`) | `63.6%` (`4.92%`) |
| `VALIDATION` | `+0.0002` (`+0.01`, `0.992`) | `+0.0008` (`+0.09`) | `+123.03%` / `+96.98%` | `-7.45%` | `+97.31%` (`-7.12%`) | `+0.354%` (`+0.52`) | `56.9%` (`4.42%`) |
| `VAL_LATE` | `-0.0109` (`-0.23`, `0.820`) | `+0.0301` (`+1.93`) | `+3.28%` / `-1.56%` | `-4.71%` | `-0.06%` (`-3.21%`) | `-0.591%` (`-0.57`) | `65.1%` (`5.05%`) |
| `ALL_RESEARCH` | `-0.0008` (`-0.05`, `0.971`) | `+0.0108` (`+2.04`) | `+209.84%` / `+121.65%` | `-132.31%` | `+220.83%` (`-33.13%`) | `+0.027%` (`+0.05`) | `60.3%` (`4.67%`) |

### Regime Diagnosis & Why `H05` Failed (`REJECTED`)
- Over `7.5Y`, `H05` shows positive predictive power **only in `BULL_TREND`** (`+0.0335`, `nw_t=+1.90`, `n=940`) and flips sharply negative in **`BEAR_DOWNTREND` (`-0.0545`, `nw_t=-1.89`, `n=242`)** and **`HIGH_VOL_STRESS` (`-0.0452`, `n=234`)**, where prior cyclical leaders sell off hardest.
- Across all horizons (`5d..30d`), `VALIDATION` ICs are near zero (`-0.0089` @ `5d`, `-0.0049` @ `10d`, `+0.0002` @ `20d`, `-0.0111` @ `30d`).
- **Sector Dispersion Finding:** Inside leading sectors (e.g., `ENERGY +0.174`, `BANKING +0.068`, `IT +0.052` vs `AUTO -0.046`, `PHARMA -0.039` in Validation), LOO sector rotation exhibits `rank_autocorr = 0.377` — Indian NSE sector leadership rotates faster than 63d/21d lookbacks during sideways/policy-driven cycles.

---

## 2. `H08_BREADTH_DIVERGENCE` (Breadth-Conditioned Quality & Reclaim)

**Hypothesis:** Shift between defensive resilient quality (`C > SMA50` + low `vol_63d`) during negative breadth divergence and RS reclaimers during breadth expansion.

| Metric | `TRAIN` (`20d`) | `VALIDATION` (`20d`) | `VAL_LATE` (`20d`) | `ALL_RESEARCH` (`20d`) |
|---|---:|---:|---:|---:|
| Non-Overlap IC (`nw_t`, `BH_q`) | `-0.0368` (`-1.92`, `0.201`) | `-0.0254` (`-1.31`, `0.549`) | `-0.0156` (`-0.36`, `0.766`) | **`-0.0323` (`-2.34`, `0.082`)** |
| Sector-Neutral IC (`t`) | `-0.0344` (`-2.53`) | `-0.0131` (`-0.92`) | `-0.0207` (`-0.94`) | `-0.0259` (`-2.59`) |
| Q5 Net Return (`Ex vs EQW`) | `+11.50%` (`-73.44%`) | `+52.14%` (`-52.29%`) | `-1.12%` (`-4.27%`) | `+65.77%` (`-188.19%`) |
| L/S Gross Spread (`t`) | `-0.733%` (`-1.09`) | `-0.914%` (`-1.52`) | `+0.023%` (`+0.02`) | `-0.679%` (`-1.52`) |

### Why `H08` Was Significantly Negative (`REJECTED`)
- Cross-sectional correlation audit proves **`H08` shares `+0.768` rank correlation with `B03_P3_BREAKOUT`** (`+0.656` with `B02_P3_REL_STRENGTH`), because conditioning on `C > SMA50` + `RS_21d` concentrates into already-extended winners!
- Consequently, during `HIGH_VOL_STRESS`, `H08` suffers `-0.1144` IC (`t=-3.27`) — almost identical to `B03` (`-0.1033`).
- **Contrast with Conditioning Value:** While `H08` fails as a cross-sectional stock selector, **market breadth used as a *macro challenge gate* (`MOM_VS_BREADTH` in Competition Engine)** significantly separated `TRAIN` momentum winners (`+1.224%` when breadth healthy vs `-0.110%` when breadth deteriorating, `p=0.0487`). Breadth works as a **risk/allocation filter**, not a single-stock ranker.
