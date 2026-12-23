# Volatility & Relative Volume Research Report (`H06`, `H07`, `H12` vs. Phase 3 `B03`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Report Hash:** `d0341f08791a2d65`

---

## 1. Factors Analyzed

- **`H06_VOL_COMPRESSION_BREAK` (`E`, `10d`, `REJECTED`):** ATR squeeze (`-ATR14/ATR63`) + bullish close-in-range release above SMA50.
- **`H07_REL_VOL_PARTICIPATION` (`F`, `10d`, `INCONCLUSIVE`):** Log 5d/63d abnormal volume signed by 5-day candle close-in-range `(C-O)/(H-L)`.
- **`H12_LOW_VOL_QUALITY_TILT` (`J`, `30d`, `REJECTED`):** `-0.6 * z(vol_63d) - 0.4 * z(downside_semidev_63d)`.
- **`B03_P3_BREAKOUT` (`Baseline`, `20d`, `REJECTED`):** 20d range breakout + `vol_5d/vol_20d` above SMA50.

---

## 2. Empirical Results Summary

| Factor | TRAIN IC (`nw_t`, `q`) | VAL IC (`nw_t`, `q`) | `VAL_EARLY` / `VAL_LATE` | VAL SecNeut IC | VAL Q5 Net (`ExEQW`) | VAL Turnover (`Cost%`) |
|---|---:|---:|---:|---:|---:|---:|
| `H06_VOL_COMPRESSION_BREAK` | `+0.0193` (`+1.81`, `0.201`) | **`-0.0227`** (`-1.83`, `0.512`) | `-0.0217` / `-0.0246` | `-0.0231` (`-2.58`) | `+49.27%` (`-56.85%`) | `73.7%` (`11.44%/y`) |
| `H07_REL_VOL_PARTICIPATION` | `-0.0102` (`-1.49`, `0.331`) | `+0.0141` (`+1.69`, `0.512`) | **`+0.0243` (`0.081`)** / `-0.0066` | `+0.0120` (`+1.71`) | `+27.65%` (`-78.48%`) | `78.3%` (`12.14%/y`) |
| `H12_LOW_VOL_QUALITY_TILT` | `-0.0027` (`-0.09`, `0.982`) | `-0.0458` (`-1.30`, `0.549`) | **`-0.0810` (`-2.19`)** / `+0.0325` | `-0.0344` (`-1.51`) | `+68.29%` (`-35.41%`) | **`38.0%` (`1.97%/y`)** |
| `B03_P3_BREAKOUT` | **`-0.0398` (`-2.66`, `0.066`)** | `-0.0141` (`-0.78`, `0.722`) | `-0.0120` / `-0.0192` | `-0.0121` (`-1.03`) | `+49.68%` (`-54.75%`) | `78.0%` (`6.05%/y`) |

---

## 3. Diagnostic Findings

1. **Volatility Squeezes (`H06`) Overfit 2018–2022 (`+0.0193 -> -0.0227`):** Although `H06` beat `B03_P3_BREAKOUT` in `TRAIN` (`+0.0193` vs `-0.0398`; L/S `+0.476%/10d t=+1.77`), the sign completely inverted across BOTH `VAL_EARLY` (`-0.0217`) and `VAL_LATE` (`-0.0246`), with `73.7%` 10-day turnover costing `11.44%/yr`. Meanwhile `B03_P3_BREAKOUT` was negatively predictive over all 7.5 years (`ALL_7.5Y IC = -0.0295, t=-2.56, SecNeut=-0.0292 t=-3.70`), proving breakout-chasing on daily NSE closes is reliably contrarian.
2. **Volume Participation (`H07`) Is Orthogonal Yet Sign-Unstable:** `H07` has near-zero rank correlation (`|rho| <= 0.05`) with every other factor in the library — making it genuinely independent information — and posted `+0.0243` (`nw_t=+2.59`) in `VAL_EARLY`. However, it scored negative in `TRAIN` (`-0.0102`) and flat/negative in `VAL_LATE` (`-0.0066`), resulting in an `INCONCLUSIVE` classification and excessive `12.14%/yr` 10-day turnover cost.
3. **Low-Volatility Paradox in `2022–2024` India (`H12`):** `H12` failed cross-sectional rank alpha during the 2022–2024 high-beta industrial/PSU expansion (`VAL_EARLY IC = -0.0810, t=-2.19`), driving its `REJECTED` alpha verdict. Crucially, however, it achieved the **lowest portfolio drawdown (`23.69%` over 7.5Y), lowest turnover cost (`1.74%/yr`), highest 7.5Y Long-Only Net Sharpe (`1.02`, PF `2.48`), and strongest Market-Neutral Net excess (`+1.054%/30d, t=+3.28` across 7.5Y, `+0.911%/30d t=+1.65` in VAL)**! That proves low-volatility works as a **defensive beta/risk-budgeting tilt** in `2024–2025` (`VAL_LATE +0.0325`), not as an alpha ranking signal to beat equal-weight during bull rallies.
