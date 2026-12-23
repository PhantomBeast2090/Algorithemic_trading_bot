# Track 3 Report — SEBI-Compliant Execution-Venue & Break-Even Friction Audit

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Output Hash:** `38babe4150397627`

---

## 1. Indian Execution Venue Friction Schedule

| Venue | SEBI Regulatory Boundary | Est. Round-Trip Cost | Notes |
|---|---|---:|---|
| **`CNC_DELIVERY_25K`** | Equity Delivery Long-Only (`T+1`+) | **`60.57 bps`** | `0.1%` STT buy+sell + `₹20`/leg brok + `₹23.60` DP/sell + stamp + `10 bps` slip |
| **`CNC_STATUTORY_FLOOR_100K`** | Zero-Brokerage CNC (`₹100k`/slot) | **`34.61 bps`** | Irreducible `0.20%` STT + `0.015%` stamp + `₹23.60` DP + `10 bps` slip |
| **`MIS_INTRADAY_1D_50K`** | Same-Day Intraday ONLY (L/S legal) | **`22.99 bps`** (`₹50k`) | `0.025%` sell-only STT + `₹20`/leg + `0` DP + `10 bps` slip (`12.99 bps` zero-slip) |
| **`NSE_FO_FUTURES_600K`** | Multi-Day Equity Futures (L/S legal) | **`13.42 bps`** | `0.02%` sell STT + `₹20`/leg + `0` DP + `10 bps` slip (**requires `₹5–10L`/lot vs `₹1L` cap**) |

---

## 2. Break-Even Round-Trip Friction Curves (`H04` & `H03`)

Analytically solves the maximum round-trip cost (`bps`) at which `Q5` matches Equal-Weight (`BE_Q5`) or theoretical `Q5 - Q1` matches `0.0%` (`BE_L/S`):

| Signal & Horizon | Split | Avg TO% | Gross Q5 Ex (`bps/reb`) | Gross L/S (`bps/reb`) | Break-Even `Q5` (`bps`) | Break-Even `L/S` (`bps`) | Viable Under `CNC` (`34.6+` bps)? |
|---|---|---:|---:|---:|---:|---:|---|
| `H04_ST_REVERSAL_5D` (`5d`) | `TRAIN` | `80.2%` | `+4.48` | `+7.48` | **`5.59`** | **`4.66`** | **NO** |
| `H04_ST_REVERSAL_5D` (`5d`) | `VAL` | `81.2%` | `+10.04` | `+20.79` | **`12.37`** | **`12.80`** | **NO** |
| `H04_ST_REVERSAL_5D` (`5d`) | `7.5Y` | `80.2%` | `+5.86` | `+14.21` | **`7.31`** | **`8.85`** | **NO** |
| `H04_ST_REVERSAL_5D` (`10d`) | `VAL` (`7.5Y`) | `79.8%` | `+7.58` (`+6.26`) | `+33.84` (`-0.04`) | `9.51` (`7.84`) | `21.21` (`-0.03`) | **NO** |
| `H03` (`10d` Resid Rev) | `TRAIN` / `VAL` | `81.2%` / `80.5%` | `+17.01` / `+11.41` | `+81.03` / `+24.84` | `20.95` / `14.18` | `49.90` / `15.43` | Long `Q5` **NO**; L/S margin-blocked |
| `H03` (`20d` Resid Rev) | `TRAIN` / `VAL` | `79.5%` / `79.5%` | `-29.42` / `+27.49` | `+76.94` / `+36.93` | `-36.98` / `34.57` | `48.36` / `23.22` | **NO** (`7.5Y` `Q5` `-7.48 bps`) |

---

## 3. Genuine 1-Day Intraday MIS Test (`O[t+1] -> C[t+1]`, Zero Overnight Hold)

To comply strictly with SEBI MIS rules, every daily position enters at next session open `O[t+1]` and exits flat at same-day close `C[t+1]` (`CostModel.upstox_intraday()` on `₹50k`/slot = `12.99 bps` statutory + brokerage, tested at `5 bps/side` = `22.99 bps` and `2 bps/side` = `16.99 bps` slippage):

| Factor | Split (`N` days) | 1d `O->C` IC (`nw_t`) | EQW `O->C` (`bps/d`) | Q5 Gross `Ex` (`bps/d`) | L/S Gross (`bps/d`, `t`) | Net Q5 (`5bps` Tot%) | Net L/S (`5bps` / `2bps` `bps/d`) | Verdict |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `H04` (5d Rev) | `TRAIN` (`1106`) | `+0.0068` (`+1.40`) | **`-8.56`** | `-0.11` | `+1.85` (`+0.65`) | `-97.32%` | `-44.53` / `-32.53` | `REJECTED` |
| `H04` (5d Rev) | `VAL` (`738`) | **`+0.0197` (`+3.22`)** | **`-4.48`** | `+1.11` | `+5.08` (`+1.83`) | `-86.45%` | `-41.56` / `-29.56` | `REJECTED` |
| `H03` (10d ResRev) | `TRAIN` / `VAL` | `+0.0103` / `+0.0103` | `-8.48` / `-4.47` | `+0.81` / `-0.82` | `+2.94` / `+2.07` | `-96.96%` / `-88.25%` | `-43.47` / `-44.58` (`5bps`) | `REJECTED` |
| `R09` (1d Rev) | `TRAIN` (`1106`) | **`+0.0266` (`+5.26`)** | `-8.56` | `-1.38` | `+5.81` (`+2.20`) | `-97.64%` | `-40.58` / `-28.58` | `REJECTED` |
| `R09` (1d Rev) | `VAL` (`738`) | **`+0.0338` (`+6.25`)** | `-4.48` | `+1.32` | **`+8.52` (`+3.39`)** | `-86.20%` | `-38.09` / `-26.09` | `REJECTED` |

### Why Standalone Fast Reversal Fails Across All Indian Retail Venues
1. **Intraday vs. Overnight Drift Structural Trap:** Indian NSE large-caps suffer **negative open-to-close mean drift** (`-8.56 bps/day` in 2018–2022, `-4.48 bps/day` in 2022–2025) because risk premia accrue predominantly overnight (`C[t] -> O[t+1]`). Even though `R09` (`t=+6.25`) and `H04` (`t=+3.22`) strongly rank intraday winners vs losers, a daily L/S gross spread of `5–8.5 bps/day` loses badly against `34–46 bps/day` two-way MIS fees + slippage (`~26 bps` statutory/brok alone for `Long+Short`).
2. **NSE F&O Proxy (`~13.42 bps` RT) Also Fails:** At `13.42 bps` round-trip, `H04` 5d `Q5 - Q1` (`12.80 bps` break-even) STILL nets **`-1.13 bps/period`** in Validation (and `-10.0 bps` in Train) — and single-stock F&O contracts (`₹5–10L`/lot, `₹1.25–2.5L` SPAN margin) exceed the platform's `₹100,000` sandbox equity.
3. **Final Economic Rule:** 5-day reversal (`H04`) must **never** be traded standalone; it adds value solely as a zero-extra-trade contrarian timing overlay inside low-turnover (`< 21%`) `30d` CNC momentum portfolios (`R04`).
