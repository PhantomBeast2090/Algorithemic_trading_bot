# December 16, 2026 Upstox Sandbox Execution Forensics

**Audit Date:** `2026-12-16`  
**Preserved Session State:** `.state/engine_state.json` & `.state/order_journal.json` (read-only audited; historical records preserved intact)  
**Scope:** Forensic investigation of `4` Upstox Sandbox orders (`261216145501143`, `261216151001456`, `261216151500437`, `261216151500554`) where `.state/order_journal.json` recorded `status="COMPLETE"`, `filled_quantity > 0`, and `average_price=0.0`.

---

## 1. Executive Summary

1. **No actual exchange fill prices exist in Upstox Sandbox.** Live read-only queries against `https://api-sandbox.upstox.com/v2` after session close confirmed that all four orders sit permanently in **`status="open pending"`**, **`filled_quantity=0`**, **`average_price=0.0`**, **`exchange_order_id=""`**, and **`exchange_timestamp=null`**.
2. **Why `order_journal.json` showed `COMPLETE` with `average_price=0.0`:** `UpstoxClient.place_order` (`broker/upstox/client.py` prior to fix) ran with `verify_sandbox_order=False` and fabricated an `Order` returning `status=COMPLETE`, `filled_quantity=request.quantity`, and `average_price=request.price` (`0.0` for `MARKET` orders). `OrderManager` persisted `average_price: 0.0` directly to `.state/order_journal.json`, and `LiveTradingEngine._effective_fill_price()` silently fell back to `ref_price * (1 ± 0.0005)` without marking the fill as simulated or blocking real-broker zero-price anomalies.
3. **Accounting integrity check:** Internal portfolio accounting (`-₹42.200449` on `HDFCBANK` and `-₹72.923059` on `INFY`, cumulative `-₹203.943508`, final cash `₹99,796.056492`) matches our independent double-entry reconstruction to **`0.00e+00`** (`0` duplicate charges, `0` leaked rounding drifts). Only the fill provenance, validation barrier, and cost-model schedule needed hardening.

---

## 2. Live Upstox Sandbox API Probe Results (`2026-12-16`)

Read-only queries executed against `https://api-sandbox.upstox.com` using the active Sandbox token:

| Endpoint | HTTP | Sandbox API Response Summary |
|---|---:|---|
| `GET /v2/order/details?order_id=<id>` *(all 4 IDs)* | `200` | `status="open pending"`, `filled_quantity=0`, `pending_quantity=0`, `average_price=0.0`, `price=0.0`, `exchange_order_id=""`, `exchange_timestamp=null` |
| `GET /v2/order/history?order_id=<id>` *(all 4 IDs)* | `200` | 3 identical transition events per order: `put order req received` → `validation pending` → `open pending` (all `filled_quantity=0`, `average_price=0.0`) |
| `GET /v2/order/retrieve-all` | `200` | Returns all 4 orders matching `/order/details` (`open pending`, `average_price=0.0`) |
| `GET /v2/order/trades?order_id=<id>` | `500` | `UDAPI100500`: `"Something went wrong... please contact us"` |
| `GET /v2/order/trades/get-trades-for-day` | `500` | `UDAPI100500`: `"Something went wrong... please contact us"` |
| `GET /v2/portfolio/short-term-positions` | `404` | `UDAPI100060`: `"Resource not Found."` |
| `GET /v3/*` *(all order/trade/position paths)* | `404` | `UDAPI100060`: `"Resource not Found."` |

**Conclusion:** Upstox Sandbox validates request schemas, assigns an order ID + `UDAPI-*` request ID, and holds orders in `open pending` without an exchange matching engine. **Actual execution prices are not available from Sandbox endpoints.**

---

## 3. Broker vs. Internal Execution Price Comparison

| Order ID | Symbol (`Side`, `Qty`) | Sandbox Broker Reported Price | Sandbox Raw Status | Internal Engine Used Price | Valuation Basis (`fill_source`) |
|---|---|---:|---|---:|---|
| `261216145501143` | `HDFCBANK` (`BUY`, `28`) | `0.0` (`filled_quantity=0`) | `open pending` | `₹877.388475` | Simulated (`876.95 * 1.0005` on 14:55 `5m` close) |
| `261216151001456` | `INFY` (`BUY`, `22`) | `0.0` (`filled_quantity=0`) | `open pending` | `₹1,124.562000` | Simulated (`1124.00 * 1.0005` on 15:10 `5m` close) |
| `261216151500437` | `HDFCBANK` (`SELL`, `28`) | `0.0` (`filled_quantity=0`) | `open pending` | `₹876.811375` | Simulated (`877.25 * 0.9995` on 15:15 EOD mark) |
| `261216151500554` | `INFY` (`SELL`, `22`) | `0.0` (`filled_quantity=0`) | `open pending` | `₹1,122.438500` | Simulated (`1123.00 * 0.9995` on 15:15 EOD mark) |

---

## 4. Independent P&L Reconstruction & State Reconciliation

Using raw market prices from `logs/live_2026-12-16_part2.log` and `CostModel()` rates applied in `.reports/audit_2026-12-16.jsonl`:

| Trade | Qty | Raw Buy / Sell | Slipped Entry / Exit | Gross Raw P&L | Slippage Drag | Statutory + Brokerage | Reconstructed Net P&L |
|---|---:|---|---|---:|---:|---:|---:|
| `HDFCBANK` | 28 | `876.95` / `877.25` | `877.388475` / `876.811375` | `+₹8.400000` | `-₹24.558800` | `-₹26.041649` | **`-₹42.200449`** |
| `INFY` | 22 | `1,124.00` / `1,123.00` | `1,124.562000` / `1,122.438500` | `-₹22.000000` | `-₹24.717000` | `-₹26.206059` | **`-₹72.923059`** |
| **Today Subtotal** | **50** | — | — | **`-₹13.600000`** | **`-₹49.275800`** | **`-₹52.247708`** | **`-₹115.123508`** |

**Double-Entry Reconciliation vs `.state/engine_state.json`:**

| Metric | Reconstructed Value | `engine_state.json` Value | Discrepancy |
|---|---:|---:|---:|
| Starting Capital | `₹100,000.000000` | `₹100,000.000000` | `₹0.00` |
| Prior Session Realized P&L | `-₹88.820000` | `-₹88.820000` *(cumulative diff base)* | `₹0.00` |
| Dec 16 Session Net P&L | `-₹115.123508` | `-₹115.123508` | `0.00e+00` |
| Cumulative Realized P&L | **`-₹203.943508`** | **`-₹203.94350792913406`** | **`0.00e+00`** |
| Final Cash | **`₹99,796.056492`** | **`₹99,796.05649207087`** | **`0.00e+00`** |

*(Exact accounting parity verified; see `docs/TRANSACTION_COST_AUDIT.md` for full leg-by-leg fee breakdowns.)*

---

## 5. Bugs Discovered & Remediated

| ID | Module | Bug Found | Remediation Applied |
|---|---|---|---|
| **F-01** | `broker/upstox/client.py` (`place_order`) | Sandbox shortcut returned fabricated `OrderStatus.COMPLETE, filled_quantity=request.quantity, average_price=0.0` for `MARKET` orders. | Replaced with truthful `OrderStatus.PENDING, filled_quantity=0, average_price=0.0, fill_source=FillSource.SIMULATED, broker_status_raw="open pending"`. |
| **F-02** | `broker/upstox/client.py` (`_map_status`) | Sandbox strings `"open pending"`, `"validation pending"`, `"put order req received"` mapped to `OrderStatus.UNKNOWN`. | Added explicit mappings to `OrderStatus.PENDING` and preserved `broker_status_raw` + `get_order_history()`. |
| **F-03** | `backend/engine/order_manager.py` | Accepted `COMPLETE`/`filled > 0` orders with `average_price <= 0`, writing misleading `average_price: 0.0` to `order_journal.json`. | Added `InvalidExecutionPriceError` validation rejecting non-positive/NaN fill prices, plus explicit `allow_simulated_fills` gating & provenance metadata (`fill_source`, `broker_average_price`, `estimated_slippage_*`, `estimated_charges`). |
| **F-04** | `backend/engine/live_engine.py` | `_effective_fill_price` silently substituted market price whenever `order_avg_price == 0.0`, masking potential live-broker failures. | Replaced with strict `_validated_fill_price()`, explicit `InvalidExecutionPriceError` halt (`HaltReason.RECONCILIATION_DRIFT`), explicit sandbox reference pricing only when `is_sandbox=True`, and labeled `costs_are_estimated` + `charges_breakdown` events. |
| **F-05** | `backend/engine/reconciler.py` | `reconcile_with_order_ledger` always returned `order_discrepancies=[]`, ignoring completed/filled orders with `average_price <= 0`. | Added ledger scan emitting `OrderDiscrepancy(..., kind="invalid_execution_price")` so corrupt or zero-price completed records fail reconciliation (`is_clean=False`). |
| **F-06** | `backtesting/costs.py` | Default `brokerage_pct=0.0003` (0.03%) understates Upstox NSE Intraday pricing (`0.1%` cap ₹20) by ₹29.81/round-trip on ₹25k legs, omits NSE IPFT, and lacks `ChargeBreakdown`/validation. | Added input validation (`ValueError`), itemized `ChargeBreakdown`, `ipft_pct` in GST base, and `CostModel.upstox_intraday()`. |
