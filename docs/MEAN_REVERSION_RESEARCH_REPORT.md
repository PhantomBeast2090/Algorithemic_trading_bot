# Mean-Reversion Research Report (`H04`, `H09` vs. Phase 3 `B04`)

**Dataset:** `6f1a5cb787887fc0` (`<= 2025-06-30`) | **Report Hash:** `d0341f08791a2d65` | **Classification:** All `REJECTED` for CNC execution (critical statistical vs. economic divergence documented)

---

## 1. Hypotheses Compared

| ID | Feature | Primary H | Key Safeguard |
|---|---|---|---|
| `H04_ST_REVERSAL_5D` | `-(C[t]/C[t-5] - 1) / vol_20d[t]` | `5d` | Liquidity `>= ₹20Cr`/day; strict next-open `O[t+1] -> O[t+6]` execution |
| `H09_UPTREND_DISLOCATION_MR` | `-(C[t] - EMA20[t]) / ATR14[t]` gated `C > SMA200` & `vol < p90` | `10d` | Prevents falling-knife downtrends |
| `B04_P3_MEAN_REVERSION` | Phase 3 `(50 - RSI14)` gated `C > SMA200` | `10d` | Phase 3 baseline (`0.884` rank corr with `H09`) |

---

## 2. Gross Predictability vs. Executable CNC Economics

| Metric | `H04_ST_REVERSAL_5D` (`5d`) | `H09_UPTREND_DISLOCATION_MR` (`10d`) | `B04_P3_MEAN_REVERSION` (`10d`) |
|---|---:|---:|---:|
| **`TRAIN` Non-Overlap IC (`nw_t`, `BH_q`)** | `+0.0157` (`+1.81`, `0.201`) | `+0.0144` (`+1.07`, `0.538`) | `+0.0103` (`+0.73`, `0.662`) |
| **`VALIDATION` Non-Overlap IC (`nw_t`, `BH_q`)** | **`+0.0350` (`+3.46`, `0.0091`)** | `-0.0132` (`-1.00`, `0.722`) | `-0.0126` (`-0.92`, `0.722`) |
| ↳ `VAL_EARLY` / `VAL_LATE` IC | **`+0.0409` (`0.013`)** / `+0.0231` | `-0.0136` / `-0.0123` | `-0.0086` / `-0.0211` |
| **`ALL_RESEARCH` (`7.5Y`) Sec-Neut IC (`t`)** | **`+0.0321` (`+7.17`, `100%` sectors)** | `+0.0034` (`+1.71` SecNeut, `+0.35` Raw) | `+0.0011` (`+0.11`) |
| `VAL` Sector-Neutral Spread `SN_Q5-Q1` (`7.5Y`) | `+0.104%/5d` (**`+0.281%/5d, t=+4.27`**) | `-0.204%/10d` (`+0.070%` 7.5Y) | `-0.164%/10d` (`-0.063%` 7.5Y) |
| **`VAL` Gross Q5 Total Return** | **`+141.05%`** (`EQW +109.23%`, **`+31.82%` gross**) | `+84.99%` (`EQW +106.12%`) | `+88.67%` (`EQW +106.12%`) |
| **Turnover / Annual CNC Cost (`₹25k`)** | **`81.2%` / `25.17%/yr`** (`49.9 bps`/reb) | `58.9%` / `9.15%/yr` (`36.3 bps`/reb) | `55.5%` / `8.62%/yr` (`34.2 bps`/reb) |
| **`VAL` Net Q5 Return (`Ex vs EQW`)** | **`+15.91%`** (`-93.32%`) | `+42.17%` (`-63.96%`) | `+47.23%` (`-58.90%`) |
| `TRAIN` Net Q5 Return (`Ex vs EQW`) | `-31.98%` (`-118.34%`, cost `24.83%/yr`) | `+25.08%` (`-60.17%`) | `+19.72%` (`-65.52%`) |

### Cost Sensitivity on `H04_ST_REVERSAL_5D` (`VALIDATION`, `5d` Horizon)
- `₹15,000`/slot (`66.44 bps`/rebal): `33.48%/yr` cost drag -> Net **`-9.05%`**
- `₹25,000`/slot (`49.9 bps`/rebal): `25.17%/yr` cost drag -> Net **`+15.91%`**
- `₹50,000`/slot (`38.07 bps`/rebal): `19.19%/yr` cost drag -> Net **`+38.00%`** (still `-71.23%` behind EQW `+109.23%`)

---

## 3. Crucial Insights for Strategy Architecture

1. **`H04_ST_REVERSAL_5D` Is India's Strongest Gross Anomaly — Yet Untradeable in CNC Delivery:** It wins BH-FDR significance (`q = 0.0091`), works across `100%` of all `11` NSE sectors in 7.5Y (`+0.0321` SecNeut IC, `t=+7.17`), works in every market regime (`BULL +0.0091`, `CHOPPY +0.0234`, `STRESS +0.0577 t=+2.78`, `BEAR +0.0450 t=+2.62`), and retains incremental IC (`+0.0215 t=+2.28`) after orthogonalizing against `H03`. Yet `0.1%` STT buy + `0.1%` STT sell + `₹23.60` DP fee × `~50` annual rebalances (`~25%/yr` fee drag) destroys the `~28 bps` gross per-rebalance edge.
2. **Slow Horizon Decay:** `H04` IC decays rapidly with horizon (`VAL`: `+0.0350` @ 5d -> `+0.0295` @ 10d -> `+0.0083` @ 20d -> `+0.0045` @ 30d), proving it is strictly a 5-to-10-session microstructure bounce, not a 30-day swing factor.
3. **Why Uptrend Pullbacks (`H09`, `B04`) Underperformed Unconditioned `H04`:** Counterfactual `REVERSAL_VS_TREND` revealed that `H04` setups *below* SMA200 or with weak residual drift (`C < SMA200`) actually bounced *more* over 10 days (`TRAIN +0.325%`, `VAL +0.634%`) than "safe" `C > SMA200` pullbacks (`-0.083%` / `+0.389%`). Meanwhile, `H09` correlated `0.884` with `B04` and carried negative `20d–30d` trend lag (`VAL 30d IC = -0.0514, t=-2.61`).
4. **Actionable Role in CNC Systems:** Use `H04` as a **contrarian entry-timing gate** (avoid buying 5d overbought surges; stage monthly momentum buys after 5d pullbacks) OR reserve standalone reversal for **low-fee intraday / MIS equity / F&O execution** (separate from CNC delivery).
