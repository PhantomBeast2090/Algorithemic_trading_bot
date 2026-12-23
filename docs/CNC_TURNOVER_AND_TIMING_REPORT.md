# Track 2 Report — CNC Turnover Regulation, Contrarian Timing & Risk Overlays (`R04`–`R08`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Output Hash:** `38babe4150397627` | **Reference CNC Slot:** `₹25,000` (`Upstox delivery + 5 bps/side slip`)

---

## 1. Execution Overlay Comparison (`30d` Non-Overlapping Rebalance)

| Factor | Overlay Mode | Avg `VAL` TO% (`Cost%/y`) | `TRAIN` Net (`ExEQW`) | `VAL` Net (`ExEQW`, `Sh`, `DD`) | `VAL_LATE` Net (`ExEQW`) | `7.5Y` Net (`ExEQW`, `Sh`) |
|---|---|---:|---:|---:|---:|---:|
| **`R03` (12-1m Resid)** | `raw_eqw` | `29.7%` (`1.53%`) | `+67.73%` (`-21.57%`) | `+97.73%` (`-5.97%`, `1.36`, `20.3%`) | `+0.32%` (`-3.17%`) | `+253.33%` (`-25.01%`, `0.95`) |
| **`R03` (12-1m Resid)** | **`band_hysteresis` (`R06`)** | **`15.9%` (`0.82%`)** | `+86.75%` (`-2.56%`) | **`+139.18%` (`+35.48%`, `1.73`, `17.6%`)** | `+2.61%` (`-0.88%`) | **`+345.46%` (`+67.12%`, `1.09`)** |
| **`R03` (12-1m Resid)** | `band_inv_vol` (`R07`) | `19.7%` (`0.98%`) | **`+93.73%` (`+4.42%`)** | `+129.11%` (`+25.41%`, `1.69`, `18.0%`) | `+4.21%` (`+0.72%`) | `+341.60%` (`+63.26%`, **`1.10`**) |
| **`R03` (12-1m Resid)** | `band_invvol_gold` (`R08`) | `43.0%` (`1.84%`) | `+43.90%` (`-45.41%`) | `+104.10%` (`+0.40%`, **`2.09`**, **`7.7%`**) | **`+9.88%` (`+6.38%`)** | `+201.36%` (`-76.98%`, `0.89`) |
| **`R04` (`R03+0.25*H04`)** | `raw_eqw` | `38.3%` (`1.97%`) | `+58.60%` (`-29.08%`) | `+105.62%` (`+2.17%`, `1.48`, `18.9%`) | `+0.73%` (`-2.76%`) | `+251.25%` (`-23.33%`, `0.94`) |
| **`R04` (`R03+0.25*H04`)** | **`band_hysteresis` (`R06`)** | `20.6%` (`1.05%`) | `+82.29%` (`-5.39%`) | **`+127.79%` (`+24.34%`, `1.68`, `17.6%`)** | `+7.51%` (`+4.02%`) | `+327.22%` (`+52.64%`, `1.04`) |
| **`R04` (`R03+0.25*H04`)** | `band_inv_vol` (`R07`) | `24.6%` (`1.21%`) | `+90.29%` (`+2.61%`) | `+115.34%` (`+11.89%`, `1.60`, `18.0%`) | `+10.07%` (`+6.57%`) | **`+329.90%` (`+55.32%`, `1.05`)** |
| **`R04` (`R03+0.25*H04`)** | `band_invvol_gold` (`R08`) | `45.1%` (`1.94%`) | `+37.52%` (`-50.16%`) | `+93.42%` (`-10.03%`, **`2.06`**, **`7.2%`**) | **`+13.33%` (`+9.84%`)** | `+181.63%` (`-92.95%`, `0.83`) |
| `R05` (`H01+0.25*H04`) | `band_hysteresis` (`R06`) | `19.5%` (`1.01%`) | `+86.54%` (`-1.14%`) | `+113.16%` (`+9.70%`, `1.44`, `23.2%`) | `+3.61%` (`+0.12%`) | `+323.86%` (`+49.28%`, `1.04`) |
| `H01` (Control) | `band_hysteresis` (`R06`) | `16.7%` (`0.86%`) | `+71.52%` (`-17.78%`) | `+104.28%` (`+0.58%`, `1.34`, `24.5%`) | `-1.88%` | `+281.79%` (`+3.45%`, `0.99`) |

*Benchmarks Equal-Weight (`30d` sample dates): `TRAIN +89.31%`, `VAL +103.70%`, `VAL_LATE +3.49%`, `7.5Y +278.34%`.*

---

## 2. Diagnostic Breakdown of Overlays `R06`–`R08` & Contrarian Timing `R04`–`R05`

1. **Rank Hysteresis (`R06`, Keep Top `40%`) Was the Biggest Operational Upgrade:**
   - Halved turnover (`29.7% -> 15.9%`), lowered annual CNC cost drag to `0.82%/yr` (`9.77 bps`/rebal at `₹25k`), and worked across **all 5 calendar start offsets** for `R03 @ 30d` (`+139.18%`, `+137.26%`, `+152.90%`, `+149.15%`, `+131.46%` vs `EQW +103.70%`), with period excess `nw_t = +1.95` (95% block bootstrap CI `[-0.023%, +1.514%]`).
   - Cost sensitivity across lot sizes confirms hysteresis eliminates small-lot DP drag sensitivity (`R03` `VALIDATION` `30d`: `₹15k = +137.36%` [`1.10%/y`], `₹25k = +139.18%` [`0.82%/y`], `₹50k = +140.45%` [`0.63%/y`]).
2. **Contrarian Pullback Timing (`R04` = `R03 + 0.25*H04`):**
   - Improved short/medium predictive IC (`VAL 5d: +0.0197 -> +0.0272 t=+2.62`) and shielded `VAL_LATE` choppy markets (`+4.02%` / `+6.57%` net excess above EQW in `2024–2025`, where raw `H01` lost `-1.88%`).
   - Trade-off: increases `30d` turnover slightly (`15.9% -> 20.6%`) and reduces early-bull momentum capture (`VAL +24.34%` vs `R03 +35.48%`).
3. **Inverse-Volatility Sizing (`R07`) & Breadth-Gold Defensive Gate (`R08`):**
   - `R07` stabilized `TRAIN` excess (`R03`: `-2.56% -> +4.42%`; `R04`: `-5.39% -> +2.61%`) and `VAL_LATE` (`+4.21%` / `+10.07%`) while preserving `7.5Y` Sharpe `1.10` / `1.05`.
   - `R08` (`50% GOLDBEES`) halved `VALIDATION` drawdown (`17.6% -> 7.7%`, Sharpe `2.09`) and shone in `VAL_LATE` (`+9.88%` / `+13.33%`), **but hurt `TRAIN` sharply (`-45.4%` vs EQW)** because `breadth < 45%` kept the portfolio 50% in gold during early post-crash recoveries (`2020–2021`). Broad breadth thresholds are too blunt for CNC equity/gold switching.
