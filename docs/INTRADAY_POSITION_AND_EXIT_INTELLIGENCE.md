# UPSHOT — Intraday Position & Exit Intelligence Design

**Scope:** **INTRADAY ENGINE ONLY** (Zero changes to CNC swing positions or stops).  
**Status:** Design Blueprint Only (`UPSTOX_SANDBOX=true`, no code edits).

---

## 1. Current Position Lifecycle Audit & Dec 18 Forensic Lesson

Audited in [`backend/engine/live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L293-L332) and [`L589-L830`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L589-L830):
- **Entry:** `_enter_long()` submits `MARKET` order -> books immediately on simulated Sandbox fill (`FillSource.SIMULATED`) or polls `_pending_fills`.
- **Stop Registration:** Client-side `OpenPosition.stop_price` only — **no broker-side `SL` / `SL-M` order** rests at Upstox! If the Python daemon crashes, sleeps, or loses network, open real-money positions are unprotected.
- **Stop Monitoring:** Every 5-second REST poll checks `last_price <= position.stop_price`. On Dec 18, host sleep skipped 5 bars (`06:15–06:40Z`), creating ~16-minute blind spots.
- **Trailing Stop Rule:** Every completed post-entry bar raises stop to `candle.high - 2.0 * ATR`.
- **Square-Off:** Hard intraday close at `15:15 IST` (`backtesting/session.py:55`).

### Dec 18 PAYTM Forensic Lesson (Why Naive Trails Hurt Net Profit)
- Entry (simulated): `₹1,663.63` (15 sh) | Peak MTM (`07:15Z`): **`+₹118.04` net unrealized** (`~₹1,672.20`).
- Naive `high - 2×ATR` trail ratcheted to `₹1,664.05` (`+₹0.42/sh` gross — **below round-trip Upstox breakeven `₹1,667.37`!**).
- Exited on stop at `₹1,663.07` (`13:01 IST`): **`−₹34.91` recorded (`−₹64.50` true Upstox fees)**!
- **Lesson:** Naive trailing stops do **not** account for round-trip fees + slippage (`~₹56` fees + `~₹25` slippage = `~32 bps` on `₹25k`) and can choke winners prematurely or exit into net losses after being solidly green.

---

## 2. Target Position Lifecycle State Machine

```mermaid
stateDiagram-v2
    [*] --> ENTRY_PENDING : Approved order submitted (cash reserved)
    ENTRY_PENDING --> ACTIVE : Actual/Sim fill confirmed -> Place Broker SL
    ENTRY_PENDING --> CANCELLED : Rejected / expired -> Release cash
    ACTIVE --> PROTECTED_BE : MFE >= Fee-Aware Breakeven Trigger
    PROTECTED_BE --> RUNNER : Momentum/RVOL persists (adaptive trail)
    ACTIVE --> PARTIAL_EXIT : Optional scale-out at +1.5R/+2R (OOS-gated)
    PARTIAL_EXIT --> RUNNER : Remaining qty trailed for large move
    ACTIVE --> CLOSED : Stop / Time-Stop / Thesis Exit / 15:15 Square-Off
    PROTECTED_BE --> CLOSED : Protected Stop / Time-Stop / 15:15 Square-Off
    RUNNER --> CLOSED : Trailing Stop / Reversal / 15:15 Square-Off
    CLOSED --> ATTRIBUTED : Exact gross, fees, slippage, MAE/MFE logged
```

---

## 3. Core Position & Exit Intelligence Components

1. **Broker-Side Protective Stop + Sub-Second WSS Monitor:**
   - Immediately upon confirmed fill, place a broker-side `SL` / `SL-M` protective order at Upstox (covering daemon crashes & network drops), mirrored by sub-second WSS v3 monitoring.
   - Modify broker stop cleanly whenever trailing stop ratchets upward (with cancel/replace idempotency and race protection so a position is never left doubled-short).
   - *(Note: In Sandbox mode, preserve `FillSource.SIMULATED` isolation where Upstox Sandbox leaves `open pending`.)*
2. **Fee-Aware Breakeven Protection:**
   - True breakeven price for a long is: `entry_price * (1 + round_trip_cost_and_slippage_pct)` (symmetric `-` for shorts).
   - Only consider a trade "risk-free / breakeven-protected" once stop clears **true Upstox MIS fees + expected exit slippage**, never raw entry price.
3. **Winner Maximisation — Five Exit Methodologies (Must Compete Head-to-Head OOS!):**
   *Do NOT assume trailing stops, partial exits, or tighter stops automatically boost INR profit — benchmark all 5 on purged walk-forward data:*
   - **E0 — Fixed ATR Stop + EOD Square-Off** (baseline; lets winners run all day).
   - **E1 — Raw `high - 2×ATR` Trail** (current engine baseline).
   - **E2 — Fee-Aware Breakeven + Adaptive Chandelier** (uses tighter `1.5×ATR` after weak extension, **widens to `2.5–3.0×ATR`** during high-RVOL trend acceleration so big trend-day winners aren't shaken out early).
   - **E3 — Scaled Partial Exit + Runner** (e.g., bank `50%` at `+1.5R` or `+2.0R`, move remaining `50%` stop to fee-aware BE + adaptive trail). *Caveat: on ₹25k tickets, splitting into two `₹12.5k` sell legs adds an extra `~₹10` brokerage vs. single sell above ₹20k — include exact fee impact!*
   - **E4 — Time-Stop / Opportunity-Cost Exit** (if trade has not cleared `+0.5R` after `N` stagnant bars and a higher-utility setup needs capital, exit to recycle equity).
4. **Pre-Close Liquidity Ramp (`15:05–15:15 IST`):**
   - Block new intraday entries after `14:45 IST` (no time to cover `~32 bps` friction).
   - Transition exiting orders from marketable `LIMIT` (`15:05–15:13 IST`) to guaranteed flatten (`15:13–15:15 IST`) so zero accidental MIS overnight carry or broker auto-square-off penalty (`₹50 + GST`!) occurs.
5. **Exact Per-Leg Attribution Record:**
   - Track **MAE** (max adverse excursion), **MFE** (max favorable excursion), **Capture Ratio** (`realized_gross / MFE`), fill provenance (`ACTUAL_BROKER` vs `SIMULATED`), brokerage, STT, exchange, SEBI, IPFT, GST, stamp duty, and realized vs. estimated slippage.
