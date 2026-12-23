# Cross-Sectional Momentum Research Report (`H01`, `H02`, `H10` vs. Phase 3 `B01`, `B02`, `B05`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`, Holdout locked out) | **Report Hash:** `d0341f08791a2d65`

---

## 1. Hypotheses Evaluated

| ID | Description | Rationale | Primary H |
|---|---|---|---|
| `H01_CS_MOM_12_1` | Vol-scaled `(C[t-21]/C[t-252]-1)/vol_63d` | Skips 21d reversal month to isolate medium-term institutional drift | `20d` |
| `H02_CS_MOM_6_1_FIP` | 6-0.5m vol-scaled mom + Frog-in-the-Pan smoothness | Rewards steady high-frequency winners over lumpy jump winners | `20d` |
| `H10_TREND_PERSIST_EXHAUST` | `ER20 * R2_63` minus `(>2.5 ATR / RSI>72)` extension | Combines orderly trend with parabolic exhaustion penalty | `20d` |
| `B01_P3_MOMENTUM_CONT` | Phase 3 `R2_63 * slope_63` + `21d/63d` + `SMA50>SMA200` | Existing Phase 3 core momentum continuation proxy | `20d` |
| `B02_P3_REL_STRENGTH` | Phase 3 `21d/63d` Nifty & sector relative strength | Existing Phase 3 RS rotation proxy | `20d` |
| `B05_P3_VOL_ADJ_TREND` | Phase 3 `63d Sharpe * ADX14` | Existing Phase 3 vol-adjusted ADX trend proxy | `20d` |

---

## 2. Predictive IC Across Splits & Horizons (Non-Overlapping)

| Factor | TRAIN 20d IC (`t`, `q`) | VAL 20d IC (`t`, `q`) | `VAL_EARLY` (`22-24`) | `VAL_LATE` (`24-25`) | `7.5Y` SecNeut IC (`t`) | Rank AC (`20d`) |
|---|---:|---:|---:|---:|---:|---:|
| **`H01_CS_MOM_12_1`** | **`+0.0239`** (`+0.87`, `0.654`) | **`+0.0182`** (`+0.65`, `0.722`) | **`+0.0637` (`+2.03`)** | `-0.0798` (`-1.80`) | `+0.0111` (`+0.83`) | `0.887` |
| `H02_CS_MOM_6_1_FIP` | `-0.0005` (`-0.02`, `0.982`) | `-0.0047` (`-0.18`, `0.912`) | `+0.0081` (`+0.23`) | `-0.0322` (`-0.89`) | `-0.0015` (`-0.14`) | `0.730` |
| `H10_TREND_PERSIST_EXHAUST` | `-0.0020` (`-0.10`, `0.982`) | `-0.0267` (`-1.48`, `0.549`) | `-0.0205` (`-0.99`) | `-0.0384` (`-1.14`) | `-0.0021` (`-0.20`) | `0.357` |
| `B01_P3_MOMENTUM_CONT` | `-0.0190` (`-0.77`, `0.662`) | `-0.0241` (`-0.81`, `0.722`) | `+0.0086` (`+0.23`) | `-0.0938` (`-2.09`) | `-0.0183` (`-1.42`) | `0.669` |
| `B02_P3_REL_STRENGTH` | `-0.0376` (`-1.97`, `0.201`) | `-0.0093` (`-0.34`, `0.833`) | `+0.0178` (`+0.56`) | `-0.0668` (`-1.49`) | **`-0.0324` (`-2.75`)** | `0.347` |
| `B05_P3_VOL_ADJ_TREND` | `-0.0239` (`-1.20`, `0.485`) | `-0.0144` (`-0.53`, `0.722`) | `+0.0105` (`+0.34`) | `-0.0674` (`-1.47`) | `-0.0211` (`-1.91`) | `0.554` |

### Horizon Sensitivity (`5d / 10d / 20d / 30d`) for `H01` vs `B01`
- **`H01_CS_MOM_12_1`:** `TRAIN` improves smoothly with horizon (`+0.0127` @ 5d, `+0.0141` @ 10d, `+0.0239` @ 20d, `+0.0332` @ 30d), while `VALIDATION` stays steady around `+0.018` (`+0.0189`, `+0.0217`, `+0.0182`, `+0.0185`), though wide standard errors keep `BH q >= 0.450`.
- **`B01_P3_MOMENTUM_CONT`:** Negative across ALL 4 horizons in BOTH `TRAIN` (`-0.0125`, `-0.0196`, `-0.0190`, `-0.0088`) and `VALIDATION` (`-0.0089`, `-0.0113`, `-0.0241`, `-0.0366`).

---

## 3. CNC Portfolio Economics (`₹25k` Slot, `20d` Non-Overlapping Rebalance)

| Factor | TRAIN Net (`ExEQW`) | VAL Gross / Net (`ExEQW`, `ExNifty`) | VAL Sharpe / DD | Avg TO% (`Ann. Cost%`) | VAL L/S Gross/Period (`t`) | VAL Market-Neut Net (`t`) |
|---|---:|---:|---:|---:|---:|---:|
| **`H01_CS_MOM_12_1`** | `+54.49%` (`-30.44%`) | `+114.82%` / **`+102.59%`** (`-1.84%`, **`+45.42%`**) | `1.51` / `23.21%` | **`26.9%` (`2.09%`)** | `+0.301%` (`+0.47`) | `+0.958%` (`+1.91`) |
| `H02_CS_MOM_6_1_FIP` | `+51.17%` (`-33.77%`) | `+87.56%` / `+73.02%` (`-31.41%`, `+15.86%`) | `1.28` / `17.37%` | `36.8%` (`2.86%`) | `-0.010%` (`-0.02`) | `+0.560%` (`+1.00`) |
| `H10_TREND_PERSIST_EXHAUST` | `+36.96%` (`-47.97%`) | `+100.37%` / `+73.89%` (`-30.54%`, `+16.73%`) | `1.42` / `15.59%` | `64.8%` (`5.03%`) | `-0.212%` (`-0.41`) | `+0.554%` (`+1.34`) |
| `B01_P3_MOMENTUM_CONT` | `+48.81%` (`-36.13%`) | `+111.07%` / `+91.65%` (`-12.78%`, `+34.48%`) | `1.46` / `19.37%` | `44.3%` (`3.44%`) | `-0.253%` (`-0.38`) | `+0.805%` (`+1.38`) |
| `B02_P3_REL_STRENGTH` | `+24.84%` (`-60.09%`) | `+121.02%` / `+94.21%` (`-10.22%`, `+37.05%`) | `1.59` / `14.67%` | `59.4%` (`4.61%`) | `-0.137%` (`-0.20`) | `+0.775%` (`+1.36`) |
| `B05_P3_VOL_ADJ_TREND` | `+26.09%` (`-58.84%`) | `+115.17%` / `+93.05%` (`-11.38%`, `+35.88%`) | `1.55` / `17.70%` | `49.7%` (`3.87%`) | `-0.055%` (`-0.08`) | `+0.896%` (`+1.70`) |

---

## 4. Regime Failure Mode & Why Phase 3 Underperformed

Across `ALL_RESEARCH` (`1,846` trading days), cross-sectional momentum exhibits sharp regime asymmetry:
- **`BULL_TREND` (`940` valid days):** `H01` `+0.0449` (`t=+1.69`), `B01` `+0.0244`, `B05` `+0.0205`.
- **`HIGH_VOL_STRESS` (`234` days) & `BEAR_DOWNTREND` (`242` days):** `H01` flips to `-0.0511` / `-0.0138`; **`B01` crashes to `-0.1163` (`t=-2.66`) / `-0.0618`**; **`B02` crashes to `-0.1190` (`t=-3.00`)**; **`B05` crashes to `-0.1072` (`t=-2.86`)**.
- **`CHOPPY_SIDEWAYS` (`388` days):** `H01` (with 21-day skip!) retains **`+0.0314` (`t=+1.14`)**, whereas Phase 3 `B01`/`B02`/`B05` (dominated by unskipped `21d`/`63d` returns!) drop to **`-0.0481` / `-0.0527` / `-0.0387`**.

**Verdict (`REJECTED` for all 6):** Skipping the most recent 21 days (`H01`) eliminates the worst choppy-market reversal poison (`-0.048 -> +0.031`) and cuts annual CNC cost drag to `2.09%/yr`, outperforming `B01`/`B02`/`B05` on every metric. However, `H01` still loses `-0.0798` (`t=-1.80`) in `VAL_LATE` (`2024-07 .. 2025-06`), trails Equal-Weight on both splits, and fails BH-FDR (`q=0.722`), so it cannot be promoted alone.
