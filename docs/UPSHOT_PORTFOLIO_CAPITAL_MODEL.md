# UPSHOT — Shared Portfolio Capital Model (Intraday + Swing)

**Design Version:** `v1.0` (Design Only — **Not Implemented**)  
**Alignment:** Extends [UPSHOT_TARGET_ARCHITECTURE.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_TARGET_ARCHITECTURE.md) §2.2 with exact accounting identities, cross-engine reservation lifecycles, and broker-funds reconciliation.  
**Current Reality Preserved:** Today, Upshot runs **two separate `₹100,000` Sandbox JSON ledgers** against one Upstox Sandbox token. **Nothing in this design pretends they are already unified.**

---

## 1. Current State vs. Target Shared-Account Model

| Attribute | Current Implementation `[CODE]` `[PERSISTED/LOG]` | Target Shared-Account Model |
|---|---|---|
| **Cash Ledger** | Two isolated JSON files ([`engine_state.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/engine_state.json) & [`portfolio_state.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/portfolio_state.json)) | Single ACID SQLite WAL `account_ledger` (`.state/upshot_account.db`) |
| **Starting Capital Assumption** | `₹100,000` in Intraday **+** `₹100,000` in CNC (implicitly double-counted!) | One consolidated `settled_cash` matching broker `get_funds()` |
| **Instrument Key** | Intraday: `NSE_EQ\|ISIN`; CNC: `TICKER.NS` | Single canonical `NSE_EQ\|INE...` via `InstrumentRegistry` |
| **Position Key** | `token` (single dict per process) | Composite `(canonical_token, product_type)` (`I` = MIS, `D` = CNC) |
| **Pending Order Cash Lock** | None across orders/engines | Transactional `capital_reservations` (`LOCKED` / `CONSUMED` / `RELEASED`) |
| **Broker Cash Recon** | None (`get_funds()` has 0 callers) | Periodic `reconcile_funds()` comparing ledger vs. Upstox `available_margin` |
| **Risk Authority Scope** | One `RiskManager` instance per process | One consolidated `RiskAuthority` summing `MIS + CNC` exposure per symbol & sector |

### Why Naive Merging Without Reservations Is Unsafe
If Intraday and Swing simply shared a single JSON file without ACID reservations:
- Concurrent signals from both engines could read `cash = ₹40,000` simultaneously and submit `₹25,000` MIS + `₹25,000` CNC = `₹50,000` (insufficient cash / margin rejection).
- An intraday exit at `15:15 IST` could overwrite a CNC position stored under the same symbol key if `product_type` is not part of the primary key.
- Risk checks in one process would ignore open exposure in the other, allowing `25%` MIS + `25%` CNC = `50%` single-stock concentration.

---

## 2. Consolidated `AccountLedger` & SQLite WAL Schema

```sql
-- Single source of truth for consolidated equity & cash
CREATE TABLE account_ledger (
    account_id TEXT PRIMARY KEY,          -- 'sandbox_primary' | 'live_primary'
    currency TEXT NOT NULL DEFAULT 'INR',
    starting_cash REAL NOT NULL,
    settled_cash REAL NOT NULL,
    unsettled_sale_proceeds REAL NOT NULL DEFAULT 0.0,
    realized_pnl REAL NOT NULL DEFAULT 0.0,
    peak_equity REAL NOT NULL,
    daily_start_equity REAL NOT NULL,
    broker_available_margin REAL,         -- last Upstox get_funds() snapshot
    broker_margin_synced_at TEXT,
    updated_at TEXT NOT NULL
);

-- Prevents double-spending across Intraday (MIS) and Swing (CNC)
CREATE TABLE capital_reservations (
    reservation_id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL,
    engine TEXT NOT NULL CHECK (engine IN ('INTRADAY', 'SWING')),
    canonical_token TEXT NOT NULL,
    product_type TEXT NOT NULL CHECK (product_type IN ('I', 'D')),
    reserved_inr REAL NOT NULL CHECK (reserved_inr >= 0),
    consumed_inr REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL CHECK (status IN ('LOCKED','CONSUMED','PARTIAL_RELEASE','RELEASED','EXPIRED')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Composite key separates MIS vs CNC attribution while summing exposure
CREATE TABLE positions (
    canonical_token TEXT NOT NULL,
    product_type TEXT NOT NULL CHECK (product_type IN ('I', 'D')),
    engine TEXT NOT NULL CHECK (engine IN ('INTRADAY', 'SWING')),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    avg_entry_price REAL NOT NULL,
    entry_cost REAL NOT NULL DEFAULT 0.0,
    stop_price REAL NOT NULL DEFAULT 0.0,
    thesis_id TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (canonical_token, product_type)
);
```

### Mandatory Accounting Identities (Verified After Every Commit)
1. **Available Cash:**
   $$\text{AvailableCash} = \text{SettledCash} - \sum_{\text{status}=\text{'LOCKED'}} \text{reserved\_inr} - \text{RiskLiquidityBuffer}$$
2. **Consolidated Equity:**
   $$\text{TotalEquity} = \text{SettledCash} + \text{UnsettledProceeds} + \sum_{(t, p) \in \text{MIS} \cup \text{CNC}} \text{qty}_{t,p} \times \text{mark}_t$$
3. **Double-Entry Reconciliation:**
   $$\left|\text{TotalEquity} - \left(\text{StartingCash} + \text{RealizedPnL} + \text{NetUnrealizedPnL}_{\text{MIS+CNC}}\right)\right| \le 10^{-6}$$
4. **Consolidated Single-Symbol Exposure (for `RiskAuthority`):**
   $$\text{Exposure}(t) = \left(\text{qty}_{t,\text{I}} + \text{qty}_{t,\text{D}}\right) \times \text{mark}_t$$
   *(Sector exposure sums `Exposure(t)` over all `t` in sector `s` across both `MIS` and `CNC`.)*

---

## 3. Intraday (MIS) vs. Swing (CNC) Capital Coordination

Rather than hard silos that trap unused capital in one idle engine, use **Soft Horizon Envelopes + Shared Overflow Pool** (configurable defaults; illustrative values shown for future approval):

| Envelope | Role | Illustrative Soft Share | Settlement & Ownership Rule |
|---|---|---:|---|
| **Risk & Liquidity Buffer** | Slippage, statutory charges, intraday margin protection | `5%` | Non-deployable reserve |
| **Swing Core Envelope (CNC)** | Multi-day positions (`product='D'`, T+1 settlement) | `55%` | Cannot be liquidated by Intraday engine; capital persists overnight |
| **Intraday Working Envelope (MIS)** | Same-day setups (`product='I'`, mandatory `15:15 IST` square-off) | `20%` | Auto-releases cash every day at `15:15 IST` |
| **Shared Opportunistic Pool** | Flows dynamically to whichever horizon has higher risk-adjusted **net EV after costs** | `20%` | First-come reservation subject to consolidated `RiskLimits`; if Swing borrows intraday overflow overnight, next day's Intraday envelope starts smaller until freed |

### Cross-Engine Rules
1. **No Silent Ownership Collision:** Neither engine reads `settled_cash` directly to size orders; both submit `CapitalReservationRequest` through `AccountLedger` inside `BEGIN IMMEDIATE` SQLite transactions.
2. **Product-Type Isolation:** Intraday EOD square-off (`15:15 IST`) queries `WHERE product_type = 'I'` only — it **can never accidentally sell a CNC holding** of the same symbol.
3. **Broker-Side T+1 / Unsettled Cash Awareness:** Proceeds from a CNC `SELL` enter `unsettled_sale_proceeds` (or follow Upstox's actual `available_margin` breakdown) and are not re-spent intraday if the broker restricts reuse.
4. **Sandbox Transition Policy:** While running in separate Sandbox mode today (`engine_state.json` + `portfolio_state.json`), keep an explicit `mode = "dual_sandbox_legacy"` flag; never merge historical Dec 16–18 balances silently without creating a clean `v2` migration snapshot and archiving legacy JSON files.

---

## 4. Pending-Order Reservation Lifecycle

```mermaid
stateDiagram-v2
    [*] --> LOCKED : BEGIN IMMEDIATE (cash >= notional + est_fees)
    LOCKED --> CONSUMED : Full fill confirmed -> debit settled_cash, upsert position
    LOCKED --> PARTIAL_RELEASE : Partial fill terminal -> debit filled, release remainder
    LOCKED --> RELEASED : Order REJECTED / CANCELLED -> release 100% locked cash
    LOCKED --> EXPIRED : TTL exceeded & broker confirms NOT filled -> release
    LOCKED --> LOCKED : OrderAmbiguousError -> HOLD LOCK until broker reconciles!
```

### Crash & Ambiguity Safety Rules
- **Order Submission Crash:** Reservation is written **before** HTTP `POST /order/place`. On restart, startup reconciliation queries broker order status by `client_order_id` (`tag`) before releasing any `LOCKED` row.
- **`OrderAmbiguousError` (Timeout):** Reservation **remains `LOCKED`** so the engine cannot double-spend cash on a retry while the first order's fate is unknown.
- **Estimated Fee Cushion:** Reservations lock `qty * ref_price * (1 + slippage_buffer) + estimated_buy_charges` so small market moves or charges cannot cause negative `settled_cash`.

---

## 5. Broker Cash & Margin Reconciliation (`UpstoxClient.get_funds()`)

To close the zero-caller gap on [`UpstoxClient.get_funds()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L413-L425):

| Mode | Behaviour of `reconcile_funds()` | Drift Action |
|---|---|---|
| **Upstox Sandbox (`UPSTOX_SANDBOX=true`)** | Logs broker `available_margin` alongside simulated `AccountLedger.available_cash`; marks comparison `sandbox_divergent_expected` when `allow_simulated_fills=True` | Informational telemetry only (never confuses simulated fills with real margin) |
| **Live Real-Money (`UPSTOX_SANDBOX=false`)** | Mandatory check pre-session, every `N` minutes, and after every fill settlement | If `|internal_cash - broker_available_margin| > max(₹50, 0.5%)` → engage `KillSwitch` (`RECONCILIATION_DRIFT`), block all new BUYs, allow defensive SELLs |

*(Note: Live real-money remains strictly disabled and requires separate explicit human approval.)*
