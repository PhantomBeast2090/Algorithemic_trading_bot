# Upshot Sandbox Session Progress — December 18, 2026

**Snapshot Time:** `2026-12-18 15:20:28 IST` (`09:50:51 UTC`)  
**Environment:** Upstox Sandbox (`UPSTOX_SANDBOX=true`, simulated fills — **not** real-money execution)  
**Market Status at Snapshot:** 10 minutes before the `15:30 IST` NSE cash-market close (the intraday ORB engine is already flat past its `15:15 IST` square-off window; the CNC swing portfolio remains open).  
**Machine-Readable Snapshot:** [session_summary_2026-12-18.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/session_summary_2026-12-18.json)

---

## 1. Combined Sandbox Summary

| Engine | Account Capital | Open Positions | Realised P&L | Unrealised MTM | Combined Net (`CostModel()`) | Upstox-Fee-Adjusted Net* |
|---|---:|---:|---:|---:|---:|---:|
| **CNC Swing Portfolio** (`portfolio-live`) | ₹100,000.00 | 6 | ₹0.00 | **+₹389.91** (+0.39%) | **+₹389.91** | **+₹389.91** |
| **Intraday ORB Engine** (`upshot live`) | ₹100,000.00 | 0 | **−₹212.22** (−0.21%) | ₹0.00 | **−₹212.22** | **−₹271.56** |
| **Combined Sandbox Total** | **₹200,000.00** | **6** | **−₹212.22** | **+₹389.91** | **+₹177.69** | **+₹118.35** |

> *Peak combined recorded net observed earlier at `15:19:27 IST`: **`+₹185.44`** (when CNC swing equity reached `₹100,397.66`).*  
> *\*Intraday Upstox-fee-adjusted column replaces default `CostModel()` (`0.03%` brokerage) with [`CostModel.upstox_intraday()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L58-L70) (`0.1%` capped at ₹20 + IPFT + GST), as identified in [DEC18_INTRADAY_EXECUTION_FORENSICS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/DEC18_INTRADAY_EXECUTION_FORENSICS.md).*

---

## 2. CNC Swing Portfolio (`portfolio-live`) — +₹389.91 (+0.39% Unrealised)

- **State & Meta Sources:** [portfolio_state.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/portfolio_state.json), [portfolio_meta.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/portfolio_meta.json), [portfolio_live_2026-12-18.log](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/logs/portfolio_live_2026-12-18.log)
- **Active Regime:** `TRENDING_BULL` | **Cash:** `₹35,601.01` | **Latest Equity (`15:20:28 IST`):** `₹100,389.91` | **Peak Equity:** `₹100,397.66`

| Symbol | Qty | Avg Entry (`₹`) | Entry Cost (`₹`) | Protective Stop (`₹`) | Peak Price (`₹`) |
|---|---:|---:|---:|---:|---:|
| `KOTAKBANK.NS` | 21 | 516.26 | 36.47 | 484.66 | 526.80 |
| `SBIN.NS` | 19 | 1,084.72 | 71.67 | 1,018.90 | 1,107.50 |
| `EICHERMOT.NS` | 1 | 8,357.68 | 33.52 | 7,808.04 | 8,487.00 |
| `TITAN.NS` | 2 | 4,717.06 | 34.80 | 4,340.38 | 4,717.80 |
| `ICICIBANK.NS` | 5 | 1,655.73 | 33.43 | 1,525.18 | 1,657.80 |
| `TECHM.NS` | 7 | 948.02 | 31.48 | 876.85 | 953.10 |

- **Key MTM Attribution (`15:20:28 IST`):** `SBIN` `+₹361`, `KOTAKBANK` `+₹124`, `EICHERMOT` `+₹90`, `ICICIBANK` `−₹100` (plus `TITAN` & `TECHM` making up the remainder to `+₹389.91`).

---

## 3. Intraday ORB Engine (`upshot live`) — −₹212.22 (−0.21% Realised)

- **State & Order Sources:** [engine_state.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/engine_state.json), [order_journal.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/order_journal.json), [intraday_live_2026-12-18.log](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/logs/intraday_live_2026-12-18.log)
- **Ending Cash / Equity:** `₹99,787.78` (`0` open positions, order-ledger reconciliation clean)
- **First Intraday Trades After Warmup Fix ([INTRADAY_WARMUP_FIX_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_WARMUP_FIX_REPORT.md)):**

| Symbol | Token | Qty | Entry (IST / ₹) | Exit (IST / ₹) | Reason | Gross P&L | Recorded Net (`CostModel()`) | True Upstox-Fee Net |
|---|---|---:|---:|---:|---|---:|---:|---:|
| **PAYTM** | `NSE_EQ\|INE982J01020` | 15 | `12:20:00` / ₹1,663.63 | `13:01:09` / ₹1,663.07 | `stop_loss` (trailing) | −₹8.45 | **−₹34.91** | −₹64.50 |
| **VEDL** | `NSE_EQ\|INE205A01025` | 108 | `14:38:19` / ₹229.73 | `14:41:08` / ₹228.34 | `stop_loss` | −₹151.10 | **−₹177.31** | −₹207.06 |
| **Total** | — | — | — | — | — | **−₹159.55** | **−₹212.22** | **−₹271.56** |

---

## 4. Related Audit & Engineering Milestones
- [INTRADAY_WARMUP_FIX_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_WARMUP_FIX_REPORT.md) — Fixed mid-session ORB warmup lockout (`prepare_history` & 8-state ORB lifecycle).
- [DEC18_INTRADAY_EXECUTION_FORENSICS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/DEC18_INTRADAY_EXECUTION_FORENSICS.md) — Verified PAYTM quantity clamping (`111 -> 15`), simulated Sandbox fill provenance, trailing stops, and the `CostModel()` vs. `CostModel.upstox_intraday()` fee discrepancy.
