# Transaction Cost & Slippage Forensic Audit (Dec 16, 2026)

**Audit Scope:** Verification of slippage assumptions, statutory/brokerage calculations, duplicate-charge checks, and actual Upstox NSE Equity Intraday schedule fidelity for `HDFCBANK` (`28` sh) and `INFY` (`22` sh) executed on `2026-12-16`.

---

## 1. Duplicate Charge & Conservation Audit

- Audited `Portfolio.open`, `Portfolio.add_to_position`, `Portfolio.close`, `Portfolio.close_partial` (`backend/engine/portfolio.py`) and `LiveTradingEngine._apply_buy_fill` / `_apply_sell_fill` (`backend/engine/live_engine.py`):
  - Buy side subtracts `fill_price * qty + entry_cost` once and stores `entry_cost` on `OpenPosition`.
  - Sell side credits `exit_price * qty - exit_cost` once and computes `pnl = (exit_price - entry_price) * qty - allocated_entry_cost - exit_cost`.
  - No double subtraction occurs across `cash`, `realized_pnl`, or `order_journal`.
  - **Verification:** Reconstructed P&L and cash match `.state/engine_state.json` to **`0.00e+00`**.

---

## 2. Leg-by-Leg Itemized Fee Audit (`CostModel` Active Schedule)

Exact formulas used by the engine during the Dec 16 session (`brokerage = min(20, 0.0003 * turnover)`, `exchange_txn = 0.0000297 * turnover`, `sebi = 0.000001 * turnover`, `gst = 0.18 * (brokerage + exchange_txn + sebi)`, `stt_sell = 0.00025 * turnover`, `stamp_buy = 0.00003 * turnover`, applied to slipped fill turnover):

| Component | `HDFCBANK BUY` (`28 @ 877.388475`) | `HDFCBANK SELL` (`28 @ 876.811375`) | `INFY BUY` (`22 @ 1124.562000`) | `INFY SELL` (`22 @ 1122.438500`) |
|---|---:|---:|---:|---:|
| Leg Turnover (₹) | `24,566.8773` | `24,550.7185` | `24,740.3640` | `24,693.6470` |
| Brokerage (`0.03%`, cap ₹20) | `₹7.370063` | `₹7.365216` | `₹7.422109` | `₹7.408094` |
| NSE Txn Charge (`0.00297%`) | `₹0.729636` | `₹0.729156` | `₹0.734789` | `₹0.733401` |
| SEBI Fee (`0.0001%`) | `₹0.024567` | `₹0.024551` | `₹0.024740` | `₹0.024694` |
| NSE IPFT *(not modeled)* | `₹0.000000` | `₹0.000000` | `₹0.000000` | `₹0.000000` |
| GST (`18%` on Brok+Exch+SEBI) | `₹1.462368` | `₹1.461406` | `₹1.472695` | `₹1.469914` |
| STT (`0.025%` sell only) | `₹0.000000` | `₹6.137680` | `₹0.000000` | `₹6.173412` |
| Stamp Duty (`0.003%` buy only) | `₹0.737006` | `₹0.000000` | `₹0.742211` | `₹0.000000` |
| **Total Modeled Charges** | **`₹10.323641`** | **`₹15.718008`** | **`₹10.396544`** | **`₹15.809515`** |

- **HDFCBANK round-trip charges:** `₹26.041649` (`0.053%` of two-way notional) + `₹24.558800` slippage = **`₹50.600449`** (`20.60 bps` round-trip total friction).
- **INFY round-trip charges:** `₹26.206059` (`0.053%`) + `₹24.717000` slippage = **`₹50.923059`** (`20.60 bps` round-trip total friction).

---

## 3. Slippage & Statutory Schedule Discrepancy Audit

1. **Slippage Assumption (`0.05%` = `5 bps` per leg / `10 bps` round-trip):**
   - `HDFCBANK` (`~₹877`, NSE tick `₹0.05 = 0.57 bps`) and `INFY` (`~₹1,124`, tick `₹0.10 = 0.89 bps`) are Tier-1 Nifty 50 stocks whose typical market-hours top-of-book spreads are `1–2 bps`.
   - Using `5 bps/leg` acted as a conservative market-impact floor (`~3–5×` normal spread), subtracting `-₹24.56` (`HDFCBANK`) and `-₹24.72` (`INFY`) from today's P&L.
2. **Brokerage Rate Mismatch (`CostModel` Default vs Actual Upstox Equity Intraday):**
   - `CostModel()` defaulted to **`brokerage_pct = 0.0003` (`0.03%`, cap ₹20)** — which matches Zerodha's discount rate, **not Upstox's Equity Intraday rate of `0.1%` (or ₹20 flat cap, whichever is lower)** (`min(20, 0.001 * ₹24,567) = ₹20.00` vs `₹7.37`).
   - On a ~`₹24.6k` position leg, Upstox live brokerage would be **`₹20.00`** per leg (`₹40.00` round-trip + `₹7.20` GST) instead of `₹14.74` + `₹2.65` GST — an **understatement of `₹29.81` per round-trip** (`₹59.62` across today's two trades).
3. **Omitted NSE IPFT Fee:**
   - NSE levies **`₹10 / crore` (`0.0001%`) IPFT** on cash equity turnover (subject to 18% GST), adding ~`₹0.058` per ₹25k round-trip (`₹0.12` across today's two trades).
4. **Charges Base (Slipped vs Unslipped Turnover):**
   - Slippage altered turnover by `±0.05%` (`~₹12.3k`), changing statutory/brokerage charges by < `₹0.005` per trade (negligible).
5. **Remediation Implemented (`backtesting/costs.py`):**
   - Added `CostModel.upstox_intraday()` (`brokerage_pct=0.001`, `ipft_pct=0.000001`), itemized `ChargeBreakdown(is_estimated=True)`, input validation (`ValueError` on negative or non-finite prices/quantities), and explicit breakdown logging (`charges_breakdown`, `costs_are_estimated=True`) on execution events.

---

## 4. Counterfactual Sensitivity Comparison (Dec 16 Trades)

| Cost & Slippage Basis | `HDFCBANK` (`+₹8.40` gross) | `INFY` (`-₹22.00` gross) | Combined Day P&L |
|---|---:|---:|---:|
| **Session Logged (`0.03%` Brok + `5 bps/leg` Slip)** | **`-₹42.20`** | **`-₹72.92`** | **`-₹115.12`** |
| Zero Slippage (`0.03%` Brok, Raw Quotes) | `-₹17.64` | `-₹48.21` | `-₹65.85` |
| Actual Upstox (`0.1%/₹20` + IPFT) + `1 bp/leg` Liquid Slip | `-₹52.43` | `-₹82.91` | `-₹135.34` |
| Actual Upstox (`0.1%/₹20` + IPFT) + `5 bps/leg` Slip | `-₹72.07` | `-₹102.68` | `-₹174.75` |

**Audit Conclusion:** Even with zero slippage and lower `0.03%` brokerage, `HDFCBANK`'s `₹0.30/sh` (`+₹8.40`) move prior to `15:15` square-off would still have closed net negative (`-₹17.64`) once statutory/brokerage costs (`₹26.04`) are deducted. Live intraday break-even on a ₹25k Upstox cash-equity trade (~`₹56` round-trip charges + `2 bps` spread ≈ `₹61`) requires **~`0.25%` (`25 bps`)** favorable movement.
