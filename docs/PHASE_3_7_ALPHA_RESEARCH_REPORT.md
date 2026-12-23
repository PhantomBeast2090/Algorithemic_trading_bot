# Phase 3.7 — Cross-Sectional Alpha Research Report

**Dataset Fingerprint (`dataset_sha256`):** `6f1a5cb787887fc0` ([`.reports/phase3_7_research_dataset.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_7_research_dataset.json))  
**Report Output Hash (`output_sha256`):** `d0341f08791a2d65` ([`.reports/phase3_7_alpha_research.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_7_alpha_research.json))  
**Research Cutoff & Holdout Guard:** `<= 2025-06-30T23:59:59+00:00` (`holdout_locked_out = true`; Phase 3.6 Final Holdout `2025-07-01 .. 2026-12-16` is physically excluded and programmatically blocked)  
**Universe:** `76` liquid NSE constituents (`NIFTY75_UNIVERSE`), `^NSEI`, `GOLDBEES.NS`, and `9` NSE sector indices (`2,106` daily bars, `2016-12-15 .. 2025-06-30`; `GOLDBEES.NS` had `2` split anomalies repaired)  
**Safeguards:** Pure-NumPy/Pandas (zero ML dependencies), `UPSTOX_SANDBOX=True`, zero broker orders, live CNC and intraday engines untouched.

---

## 1. Chronological Split Structure & Market Regimes

| Split | Date Range | Trading Days | Nifty 50 Return | Universe Eq-Wt Return | Regime Counts (`BULL / CHOPPY / STRESS / BEAR`) |
|---|---|---:|---:|---:|---|
| **Warmup** | `2016-12-15 .. 2017-12-29` | `260` | — | — | 252-bar causal initialization (excluded) |
| **TRAIN** | `2018-01-02 .. 2022-06-30` | `1,107` | `+51.12%` | `+76.20%` | `517 / 242 / 211 / 137` |
| **VALIDATION** | `2022-07-01 .. 2025-06-30` | `739` | `+61.99%` | `+111.07%` | `439 / 151 / 25 / 124` |
| ↳ `VAL_EARLY` | `2022-07-01 .. 2024-06-28` | `490` | `+52.43%` | `+101.30%` | `347 / 83 / 18 / 42` |
| ↳ `VAL_LATE` | `2024-07-01 .. 2025-06-30` | `249` | `+5.70%` | `+5.45%` | `92 / 68 / 7 / 82` |
| **ALL_RESEARCH** | `2018-01-02 .. 2025-06-30` | `1,846` | `+144.37%` | `+262.06%` | `956 / 393 / 236 / 261` |

**Survivorship Bias Disclosure:** `NIFTY75_UNIVERSE` consists of 76 currently active liquid Nifty 50 + Next-50 stocks with complete 2016–2025 Yahoo history. Point-in-time historical index constituents and delisted NSE tickers are unavailable in free feeds, which inflates absolute long-only buy-and-hold CAGR (`EQW = +262.06%` over 7.5y vs Nifty `+144.37%`). All inferences therefore focus on **equal-weight excess returns, cross-sectional Spearman IC, sector-neutral IC, market-neutral IC, and L/S rank spreads**, never raw long-only CAGR.

---

## 2. Executive Summary Across All 17 Hypotheses (12 New + 5 Phase 3 Baselines)

**Status Counts:** `PROMISING: 0` | `INCONCLUSIVE: 2` (`H03_RESID_MOM_CAPM_SEC`, `H07_REL_VOL_PARTICIPATION`) | `REJECTED: 15` (all 5 Phase 3 baselines + 10 candidate hypotheses) | `REQUIRES_MORE_DATA: 0`.  
**Effective Independent Factors (`N_eff`):** `7.296 / 12` for new hypotheses (`7.496` on Validation) vs **`2.181 / 5`** for existing Phase 3 baselines (`6.483 / 17` overall).

| ID | Family | H | TRAIN IC (`nw_t`, `BH_q`) | VAL IC (`nw_t`, `BH_q`) | VAL SecNeut IC | VAL Net / Gross Q5 % | VAL Net Ex vs EQW | Ann. Cost (`TO%`) | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`H04_ST_REVERSAL_5D`** | C: 5d Reversal | `5d` | `+0.0157` (`+1.81`, `0.201`) | **`+0.0350` (`+3.46`, `0.009`)** | **`+0.0292`** | `+15.91%` / **`+141.05%`** | **`-93.32%`** | `25.17%` (`81.2%`) | **REJECTED** |
| **`H03_RESID_MOM_CAPM_SEC`** | B: Residual* | `20d` | **`+0.0286` (`+3.28`, `0.017`)** | `+0.0071` (`+0.54`, `0.722`) | `+0.0163` | `+88.54%` / `+124.17%` | `-15.89%` | `6.17%` (`79.5%`) | **INCONCLUSIVE** |
| **`H07_REL_VOL_PARTICIPATION`** | F: Rel Volume | `10d` | `-0.0102` (`-1.49`, `0.331`) | `+0.0141` (`+1.69`, `0.512`) | `+0.0120` | `+27.65%` / `+81.13%` | `-78.48%` | `12.14%` (`78.3%`) | **INCONCLUSIVE** |
| `H01_CS_MOM_12_1` | A: 12-1m Mom | `20d` | `+0.0239` (`+0.87`, `0.654`) | `+0.0182` (`+0.65`, `0.722`) | `+0.0080` | `+102.59%` / `+114.82%` | `-1.84%` | `2.09%` (`26.9%`) | REJECTED |
| `H02_CS_MOM_6_1_FIP` | A: FIP 6m Mom | `20d` | `-0.0005` (`-0.02`, `0.982`) | `-0.0047` (`-0.18`, `0.912`) | `+0.0035` | `+73.02%` / `+87.56%` | `-31.41%` | `2.86%` (`36.8%`) | REJECTED |
| `H05_SECTOR_ROTATION` | D: Sector Rot | `20d` | `-0.0014` (`-0.08`, `0.982`) | `+0.0002` (`+0.01`, `0.992`) | `+0.0008` | `+96.98%` / `+123.03%` | `-7.45%` | `4.42%` (`56.9%`) | REJECTED |
| `H06_VOL_COMPRESSION_BREAK` | E: Vol Squeeze | `10d` | `+0.0193` (`+1.81`, `0.201`) | `-0.0227` (`-1.83`, `0.512`) | `-0.0231` | `+49.27%` / `+107.46%` | `-56.85%` | `11.44%` (`73.7%`) | REJECTED |
| `H08_BREADTH_DIVERGENCE` | G: Breadth Div | `20d` | `-0.0368` (`-1.92`, `0.201`) | `-0.0254` (`-1.31`, `0.549`) | `-0.0131` | `+52.14%` / `+77.16%` | `-52.29%` | `5.39%` (`69.3%`) | REJECTED |
| `H09_UPTREND_DISLOCATION_MR` | H: Uptrend MR | `10d` | `+0.0144` (`+1.07`, `0.538`) | `-0.0132` (`-1.00`, `0.722`) | `+0.0016` | `+42.17%` / `+84.99%` | `-63.96%` | `9.15%` (`58.9%`) | REJECTED |
| `H10_TREND_PERSIST_EXHAUST` | I: Persist-Exh | `20d` | `-0.0020` (`-0.10`, `0.982`) | `-0.0267` (`-1.48`, `0.549`) | `-0.0132` | `+73.89%` / `+100.37%` | `-30.54%` | `5.03%` (`64.8%`) | REJECTED |
| `H11_INTERACT_REGIME_RESID_VOL` | J: Regime Int | `20d` | `+0.0094` (`+0.54`, `0.774`) | `-0.0130` (`-0.72`, `0.722`) | `-0.0076` | `+90.12%` / `+123.27%` | `-14.31%` | `5.73%` (`73.8%`) | REJECTED |
| `H12_LOW_VOL_QUALITY_TILT` | J: Low-Vol | `30d` | `-0.0027` (`-0.09`, `0.982`) | `-0.0458` (`-1.30`, `0.549`) | `-0.0344` | `+68.29%` / `+77.81%` | `-35.41%` | `1.97%` (`38.0%`) | REJECTED |
| `B01_P3_MOMENTUM_CONT` | P3 Baseline | `20d` | `-0.0190` (`-0.77`, `0.662`) | `-0.0241` (`-0.81`, `0.722`) | `-0.0209` | `+91.65%` / `+111.07%` | `-12.78%` | `3.44%` (`44.3%`) | REJECTED |
| `B02_P3_REL_STRENGTH` | P3 Baseline | `20d` | `-0.0376` (`-1.97`, `0.201`) | `-0.0093` (`-0.34`, `0.833`) | `-0.0126` | `+94.21%` / `+121.02%` | `-10.22%` | `4.61%` (`59.4%`) | REJECTED |
| `B03_P3_BREAKOUT` | P3 Baseline | `20d` | `-0.0398` (`-2.66`, `0.066`) | `-0.0141` (`-0.78`, `0.722`) | `-0.0121` | `+49.68%` / `+77.55%` | `-54.75%` | `6.05%` (`78.0%`) | REJECTED |
| `B04_P3_MEAN_REVERSION` | P3 Baseline | `10d` | `+0.0103` (`+0.73`, `0.662`) | `-0.0126` (`-0.92`, `0.722`) | `-0.0007` | `+47.23%` / `+88.67%` | `-58.90%` | `8.62%` (`55.5%`) | REJECTED |
| `B05_P3_VOL_ADJ_TREND` | P3 Baseline | `20d` | `-0.0239` (`-1.20`, `0.485`) | `-0.0144` (`-0.53`, `0.722`) | `-0.0183` | `+93.05%` / `+115.17%` | `-11.38%` | `3.87%` (`49.7%`) | REJECTED |

*\*Important Econometric Discovery on `H03`:* Because 126-day OLS regression included an in-sample intercept `[1, Mkt, SecLOO]`, normal equations enforce $\sum_{s=t-125}^t e_s = 0$, causing `sum(e[t-125..t-10])` to behave as `-sum(e[t-9..t])` (`rho = +0.8116` with 10-day reversal `-ret_10d`, `rho = +0.0057` with 6m momentum). See [RESIDUAL_MOMENTUM_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/RESIDUAL_MOMENTUM_REPORT.md).

---

## 3. Core Scientific Conclusions

1. **Phase 3 Heuristics Were Systematically Contrarian-Negative:** `B01`, `B02`, `B03`, and `B05` scored **negative mean non-overlapping IC in BOTH `TRAIN` (2018–2022) and `VALIDATION` (2022–2025)**. Over `ALL_RESEARCH` (7.5 years), `B03_P3_BREAKOUT` (`-0.0295, t=-2.56`) and `B02_P3_REL_STRENGTH` (`-0.0263, SecNeut=-0.0324 t=-2.75`) lost significantly across `CHOPPY_SIDEWAYS`, `HIGH_VOL_STRESS`, and `BEAR_DOWNTREND`. This fully explains why Phases 3.5 and 3.6 struggled.
2. **Real Gross Statistical Alpha Exists — Predominantly Short-Horizon Mean Reversion:** `H04_ST_REVERSAL_5D` (`VAL IC=+0.0350, t=+3.46, BH q=0.0091`; `7.5y SecNeut=+0.0321 t=+7.17`, `100%` positive sectors) and `H03` (`10d` market+sector-neutralized reversal, `TRAIN 20d q=0.0174`; `7.5y 20d SecNeut=+0.0283 t=+3.33`, `5d VAL IC=+0.0265 t=+3.18 q=0.051`) deliver genuine, reproducible rank separation across NSE sectors and regimes.
3. **CNC Delivery Friction Destroys Fast Reversal Economics:** At `₹25,000` per slot, Upstox CNC statutory fees (`0.1%` STT buy & sell, brokerage, stamp, `₹20+GST` sell DP fee, `5 bps/side` slippage = `~49.9 bps` round-trip) consume **`25.17%/yr`** on `H04` (`81.2%` 5d turnover), converting `+141.05%` gross Validation gain into `+15.91%` net (`-93.32%` vs EQW). Predictive IC is necessary but insufficient for CNC tradeability.
4. **Classical 12-1m Momentum Works Only in Smooth Bull Phases:** `H01_CS_MOM_12_1` is the strongest Phase 3 replacement in `VAL_EARLY` (`+0.0637, t=+2.03`), keeps turnover low (`26.9%`, `2.09%/yr` cost), and beats Nifty 50 by `+45.42%` in `VALIDATION`, yet reverses sharply in `VAL_LATE` (`-0.0798, t=-1.80`) and fails significance (`q=0.722`), trailing Equal-Weight (`-1.84%` Val, `-30.44%` Train).

---

## 4. Companion Reports Index

- [CROSS_SECTIONAL_MOMENTUM_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/CROSS_SECTIONAL_MOMENTUM_REPORT.md)
- [RESIDUAL_MOMENTUM_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/RESIDUAL_MOMENTUM_REPORT.md)
- [SECTOR_ROTATION_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/SECTOR_ROTATION_REPORT.md)
- [MEAN_REVERSION_RESEARCH_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/MEAN_REVERSION_RESEARCH_REPORT.md)
- [VOLATILITY_AND_VOLUME_RESEARCH_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/VOLATILITY_AND_VOLUME_RESEARCH_REPORT.md)
- [FACTOR_INDEPENDENCE_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/FACTOR_INDEPENDENCE_REPORT.md)
- [ALPHA_HYPOTHESIS_REGISTRY.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/ALPHA_HYPOTHESIS_REGISTRY.md)
- [PHASE_3_7_RECOMMENDATIONS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/PHASE_3_7_RECOMMENDATIONS.md)
