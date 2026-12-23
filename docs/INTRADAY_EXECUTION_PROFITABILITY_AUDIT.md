# UPSHOT — Intraday Execution Profitability Audit

**Audit Date:** `2026-12-23`  
**Scope:** **INTRADAY ENGINE ONLY** (`backend/engine/order_manager.py`, `broker/upstox/client.py`, `backtesting/costs.py`, `backend/cli.py:2499`).  
**Status:** Read-only Audit (`UPSTOX_SANDBOX=true`, zero code edits, zero broker orders).

---

## 1. Confirmed Critical Fee Mismatch (`CostModel()` vs. `CostModel.upstox_intraday()`)

[`backend/cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499) passes `CostModel()` instead of [`CostModel.upstox_intraday()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L58-L70):

| Fee Component | `CostModel()` (Currently Used) | `CostModel.upstox_intraday()` (Actual) |
|---|---:|---:|
| Brokerage | `min(₹20, 0.03%)` | **`min(₹20, 0.10%)`** |
| STT (sell side only) | `0.025%` | `0.025%` |
| Exchange Txn (NSE) | `0.00297%` | `0.00297%` |
| SEBI Turnover | `0.0001%` | `0.0001%` |
| NSE IPFT | `0.0%` | **`0.0001%`** |
| Stamp Duty (buy side only) | `0.003%` | `0.003%` |
| GST (on Brok + Exch + SEBI + IPFT) | `18%` | `18%` |

### Verified Impact on Dec 18, 2026 Intraday Trades (`₹25k` Tickets)
| Trade | Qty | Gross P&L | Recorded Fees (`CostModel()`) | True Upstox Fees (`upstox_intraday()`) | Understatement | Recorded Net | True Net |
|---|---:|---:|---:|---:|---:|---:|---:|
| **PAYTM** (`INE982J01020`) | 15 | `−₹8.45` | `₹26.46` | **`₹56.05`** | **`−₹29.59`** | `−₹34.91` | **`−₹64.50`** |
| **VEDL** (`INE205A01025`) | 108 | `−₹151.10` | `₹26.21` | **`₹55.96`** | **`−₹29.75`** | `−₹177.31` | **`−₹207.06`** |
| **Dec 18 Total** | — | **`−₹159.55`** | **`₹52.67`** | **`₹112.01`** | **`−₹59.34` (`−53.0%`)** | **`−₹212.22`** | **`−₹271.56`** |

### Upstox MIS Ticket-Size Breakeven Curve (Fees Only, Excl. Slippage)
- **`₹3,500`–`₹15,000`:** `27.1 bps` RT (scales linearly; below `₹20k` brokerage cap)
- **`₹25,000` (current cap):** **`22.4 bps` RT** (`₹56.07`) — **`~32.4 bps` (`₹81`)** with `5 bps`/side slippage
- **`₹50,000`:** **`13.0 bps` RT** (`₹64.94`) — **`~23.0 bps` (`₹115`)** with `5 bps`/side slippage
- **Takeaway:** Above `₹20,000` per order leg, brokerage caps flat at `₹20`, slashing percentage fee drag steeply! Splitting one `₹25k` order into two `₹12.5k` partial exits **wastes** brokerage.

---

## 2. Order Lifecycle & Fill-Provenance Audit

Verified in [`backend/engine/order_manager.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/order_manager.py):
- **Strong Safeguards (Retain):**
  - Strict idempotency keys (`buy:{token}:{bar_time}`, `sell:{token}:{reason}:{ts}:{qty}`).
  - Explicit separation of `FillSource.ACTUAL_BROKER` vs. `FillSource.SIMULATED` (`is_simulated_fill=True`, `broker_average_price=0.0`).
  - Zero-price completed fills are rejected (`InvalidExecutionPriceError`) instead of silently substituting LTP.
  - `OrderAmbiguousError` prevents blind duplicate retry on network timeout.
- **Confirmed Execution Limitations:**
  1. **Sandbox Non-Execution:** Upstox Sandbox leaves every order `open pending, filled_quantity=0, average_price=0.0` (verified read-only on `261218122000360`). Simulated fills **do not** prove real order-book liquidity, queue priority, partial-fill behaviour, or actual market impact.
  2. **Unverified `5 bps` Slippage Assumption:** Fixed `0.0005` (`ExecutionSettings.slippage_pct`) is applied symmetrically regardless of stock volatility, spread, or time of day (e.g., `09:15–09:30` spreads are far wider than `11:30`).
  3. **`MARKET` Orders Only:** No marketable `LIMIT` order with collar protection — exposed to spike fills during breakout surges or stop cascades.
  4. **REST Polling Latency:** Order status & exit stops rely on 5s polling instead of Upstox WebSocket order updates.
  5. **No Partial-Fill Cash Reservation / Pre-Trade Spread Gate:** No L1 bid-ask check exists because `/market-quote/ltp` returns neither bid nor ask.

---

## 3. Target Execution Intelligence Upgrades
1. **Fix Fee Model Immediately (Phase I-0):** Wire `CostModel.upstox_intraday()` as default in `backend/cli.py:2499` and persist `cost_schedule_name` in `.state/order_journal.json`.
2. **Capture Real L1 Spread & Depth (WSS v3 `mode="full"`):** Log `(bid_1, ask_1, spread_bps, top5_depth)` at every signal, submission, and fill timestamp — building an empirical NSE slippage model to replace fixed `5 bps`.
3. **Pre-Trade Spread-vs-Edge Gate:** Reject entry if `live_spread_bps > max_spread_bps` or `(spread + fees) > 30%` of expected gross move.
4. **Marketable `LIMIT` Collar Orders (Non-Emergency Entries/Targets):** Place `LIMIT` at `ask_1 + collar` (long) / `bid_1 - collar` (short) to cap adverse slippage; reserve `MARKET` strictly for emergency stop/kill-switch/15:14 square-off exits.
5. **Broker-Reported Slippage Attribution (Live Mode Only):** Once ever approved beyond Sandbox, compute `realized_slippage_bps = (broker_avg_price - signal_mid_price) / signal_mid_price * 10000` per trade, session, and time bucket.
