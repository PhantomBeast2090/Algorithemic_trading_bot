# Residual Momentum Research Report (`H03_RESID_MOM_CAPM_SEC`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Report Hash:** `d0341f08791a2d65` | **Classification:** `INCONCLUSIVE`

---

## 1. Specification & Critical Econometric Discovery

`H03_RESID_MOM_CAPM_SEC` fits a causal 126-day rolling OLS regression for each stock $i$ on `[1, bench_ret, sector_loo_ret]` (using strictly leave-one-out peer sector returns with zero own-stock leakage) and scores:
$$\text{H03}_t = \frac{\sum_{s=t-125}^{t-10} e_{i,s}}{\sigma(e_i)\sqrt{116}}$$

### Mathematical Identity Discovered in Audit
Because the 126-day OLS regression included an in-sample constant intercept (`1`) across `[t-125..t]`, the OLS normal equations enforce $\sum_{s=t-125}^{t} e_{i,s} \equiv 0$. Consequently:
$$\sum_{s=t-125}^{t-10} e_{i,s} \equiv -\sum_{s=t-9}^{t} e_{i,s}$$
Direct verification on the aligned 76-stock panel confirms that `H03_RESID_MOM_CAPM_SEC` has:
- **Rank correlation `+0.8116` with 10-day reversal (`-ret_10d`)**,
- **Rank correlation `+0.0057` with 6-month return (`ret_126d`)**,
- **Rank correlation `+0.5492` with 5-day reversal (`H04`)** and `-0.018` `20d` rank autocorrelation.

Thus, `H03` empirically tested **market- and sector-neutralized 10-day idiosyncratic reversal** rather than true 6-month drift-preserving Blitz-Huij-Martens residual momentum (which requires either a zero-intercept factor regression `[bench_ret, sector_loo_ret]` or out-of-sample trailing betas `[t-251..t-126]`). This finding is documented explicitly rather than silently altered after observing results.

---

## 2. Empirical Results Across Splits & Horizons

| Split / Horizon | Non-Overlap IC | `nw_t` (`med_t`) | `BH_q` | Mkt-Neut IC | Sec-Neut IC (`t`) | `% Pos Sectors` | Q5 Gross / Net | Net Ex vs EQW |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`TRAIN` (`20d`)** | **`+0.0286`** | **`+3.28`** (`+1.69`) | **`0.0174`** | `+0.0265` | **`+0.0362` (`+3.43`)** | **`81.8%`** | `+56.19%` / `+19.46%` | `-65.48%` |
| **`VALIDATION` (`20d`)** | `+0.0071` | `+0.54` (`+0.25`) | `0.7215` | `-0.0007` | `+0.0163` (`+1.20`) | `63.6%` | `+124.17%` / `+88.54%` | `-15.89%` |
| ↳ `VAL_EARLY` (`20d`) | `+0.0019` | `+0.11` (`+0.07`) | `0.9127` | `-0.0052` | `+0.0055` (`+0.31`) | `54.5%` | — | — |
| ↳ `VAL_LATE` (`20d`) | `+0.0177` | `+0.90` (`+0.40`) | `0.7087` | `+0.0088` | **`+0.0396` (`+2.38`)** | `63.6%` | `+8.69%` / `+2.50%` | `-0.65%` |
| **`ALL_RESEARCH` (`20d`)** | **`+0.0200`** | **`+2.68`** (`+1.48`) | `0.0586` | `+0.0157` | **`+0.0283` (`+3.33`)** | `72.7%` | `+232.25%` / `+113.57%` | `-140.39%` |
| `TRAIN` / `VAL` (`5d`) | `+0.0232` / **`+0.0265`** | `+3.34` / **`+3.18`** | `0.051` (VAL) | — | — | — | — | — |
| `TRAIN` / `VAL` (`10d`) | `+0.0256` / `+0.0201` | `+2.94` / `+2.05` | `0.252` (VAL) | — | — | — | — | — |

### Spread Portfolios & Factor Orthogonality
- **Theoretical `Q5 - Q1` Gross Spread (`20d`):** **`+0.769%/period`** (`t=+2.01`, Sharpe `0.91`) in `TRAIN`, `+0.369%` (`t=+0.94`) in `VALIDATION`, and **`+0.580%/period`** (`t=+2.15`, Sharpe `0.76`) over `7.5Y`.
- **Sector-Neutral `SN_Q5 - SN_Q1` Gross Spread (`20d`):** **`+0.796%`** (`t=+2.76`) in `TRAIN`, `+0.746%` (`t=+1.65`) in `VAL_LATE`, and **`+0.487%`** (`t=+2.12`) over `7.5Y`.
- **Orthogonalization vs. `H01_CS_MOM_12_1`:** Retains `+0.0259` (`t=+3.08`) in `TRAIN` after regressing out 12-1m momentum, confirming genuine orthogonality.
- **Anti-Crash Regime Profile (`7.5Y`):** Unlike `H01` and `B01..B03`, `H03` thrives during hostile/choppy periods: `BULL_TREND -0.0022 (t=-0.21)`, **`CHOPPY_SIDEWAYS +0.0431 (t=+3.52)`**, **`HIGH_VOL_STRESS +0.0490 (t=+2.75)`**, **`BEAR_DOWNTREND +0.0416 (t=+2.46)`**.

---

## 3. Why `INCONCLUSIVE` & Next Research Action

1. **Statistical Decay at `20d` in `VAL_EARLY` (`2022–2024`):** Beta-driven mega-cap/PSU rallies diluted idiosyncratic reversal (`VAL IC=+0.0071, q=0.722`), even though `5d` (`VAL IC=+0.0265, t=+3.18`) and `VAL_LATE` within-sector `20d` (`+0.0396, t=+2.38`) stayed strong.
2. **CNC Turnover Cost Drag (`79.5%` turnover):** Incurs **`6.17%/yr`** (`48.9 bps`/rebal at `₹25k` slot; `8.22%/yr` at `₹15k`), pulling `VAL` net return (`+88.54%`) below `EQW` (`+104.43%`).
3. **Priority Next Test:** Evaluate **true zero-intercept / out-of-sample beta residual momentum** ($e_s = r_{i,s} - \hat{\beta}_m r_{m,s} - \hat{\beta}_{sec} r_{sec,s}$ without subtracting full-window alpha $\hat{a}_i$) to recover low-turnover medium-horizon idiosyncratic trend alongside `H03`'s short-horizon residual reversal.
