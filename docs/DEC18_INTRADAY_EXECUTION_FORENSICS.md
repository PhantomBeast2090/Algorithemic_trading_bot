# December 18, 2026 — Intraday Execution Forensic Audit (`NSE_EQ|INE982J01020`)

**Audit Date:** `2026-12-18` (Snapshot through `07:23:42Z` / `12:53:42 IST`)  
**Environment:** Upstox Sandbox (`UPSTOX_SANDBOX=true`, non-real-money paper/simulated execution)  
**Target Instrument:** `NSE_EQ|INE982J01020` (**PAYTM**)  
**Broker Order ID:** `261218122000360` | **Client Order ID:** `ups-6bbe0731a7db`  
**Active Engine:** `upshot live` (`PID 35943`, strategy=`opening_range_breakout`, profile=`balanced`, interval=`5m`, `trailing_stop=True`, `eod_square_off=True`)  
**Scope Constraint:** Strict read-only forensic inspection — zero strategy edits, zero risk-limit changes, zero new broker orders, and active daemon left untouched.

---

## 1. Executive Summary

| Audit Question | Confirmed Finding | Status |
|---|---|---|
| **1. Qty `111 -> 15` cause** | Fixed-fractional risk (`₹1,000 / ₹8.9859`) requested `111` shares (`₹184.7k` notional = `184.7%` of equity). [`RiskManager.validate_order()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L151-L295) clamped to `15` shares under `max_position_exposure_pct=25.0%` (`₹25,000 / ₹1,663.6314 = 15.027 -> 15`). | **CONFIRMED** |
| **2. Quantity pipeline** | Signal (`111`) -> `validate_order()` (`15`, `clamped:max_position_exposure`) -> 3-slot cash cap (`₹33,333.33 / ₹1,663.6314 = 20`) -> `min(15, 20) = 15` submitted. | **CONFIRMED** *(logging gap)* |
| **3. Entry-price source** | **Simulated Sandbox Fill (`FillSource.SIMULATED`)**, NOT broker-confirmed. Read-only [`UpstoxClient.get_order("261218122000360")`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L388-L390) returned `status=PENDING` (`open pending`), `filled_quantity=0`, `average_price=0.0`. Price `₹1,663.6314` was synthesized as `1662.80 * (1 + 0.0005)`. | **CONFIRMED** |
| **4. Protective stop (`₹1,653.81`)** | Registered in `OpenPosition.stop_price = ₹1,653.8141228270133`, persisted to `.state/engine_state.json`, monitored on every tick via `_check_stop()`, and ratcheted 4 times on subsequent highs to **`₹1,664.0546`** (above simulated entry `₹1,663.6314`). Not breached through `07:23:42Z`. | **CONFIRMED** |
| **5. MTM, exit & realised P&L** | Position remains **OPEN** (`qty=15`, `realized_pnl=₹0.00`). Cash `₹75,035.04248246955` reconciles identically (`100,000 - 24,954.471 - 10.486518`). Equity trough `₹99,956.04` (`06:52Z`), peak `₹100,118.04` (`07:15Z`), latest `₹100,056.54` (`07:23:42Z`, `+₹56.54` net MTM). | **CONFIRMED (OPEN)** |
| **6. Fees, taxes & slippage** | **Major Discrepancy:** [`backend/cli.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499) uses default `CostModel()` (`0.03%` brokerage = `₹7.49`, total buy cost `₹10.49`) instead of `CostModel.upstox_intraday()` (`0.1%` capped at `₹20` = `₹20.00`, total buy cost `₹25.28`), understating buy-leg charges by **`₹14.80` (`-58.5%`)** (`~₹29.60` round-trip). `5 bps` slippage (`₹12.47`) is estimated. | **DISCREPANCY** |
| **7. Ledger vs. broker sync** | Order-ledger reconciliation (`reconciler.py`) is **CLEAN** (`is_clean=True`, `pos_drifts=0`, `ord_drifts=0`, diff `<= 1.46e-11`). Broker reconciliation is **DISABLED** (`reconcile_with_broker=False`); Sandbox broker book still shows `open pending, filled=0, avg=0.0`. | **CONFIRMED (PARTIAL)** |
| **8. Duplicates / extra orders** | **Zero duplicates.** `.state/order_journal.json` contains exactly **1 order** (`ups-6bbe0731a7db` / `261218122000360`, `attempts=1`, idempotency key `buy:NSE_EQ|INE982J01020:2026-12-18T06:45:00+00:00`). | **CONFIRMED** |

---

## 2. Chronological Event Timeline (UTC & IST)

All timestamps below come directly from `logs/intraday_live_2026-12-18.log`, `.reports/audit_2026-12-18.jsonl`, `.state/order_journal.json`, and `.state/engine_state.json`.

### Phase A — Pre-Fix Session Context (Same Log Date, Prior Run)
- **`05:18:13.462Z` (`10:48:13 IST`):** Earlier intraday daemon started, restored prior Dec 16 state (`cash=₹99,796.05649207087`, `open_positions=0`), and repeatedly emitted `CRITICAL reconciliation_drift` alerts on the 4 Dec 16 zero-price orders (`261216145501143`, `261216151001456`, `261216151500437`, `261216151500554`). That process was cleanly stopped before resetting state and deploying the warmup fix.

### Phase B — Fixed Daemon Startup, Warmup & Pre-Entry Bars
- **`05:45:34.290Z` (`11:15:34 IST`):** Fixed daemon (`PID 35943`) started with `starting_cash=₹100,000.00`, `max_open_positions=3`, `risk_per_trade_pct=1.0`, `atr_multiple=2.0`, `atr_period=14`, `trailing_stop=True`, `eod_square_off=True`, 13 symbols.
- **`05:45:34.290Z` (`11:15:34 IST`):** `warmup_complete` for `NSE_EQ|INE982J01020`: `24` historical 5m candles loaded, `ATR(14)=5.45`, opening range `or_high=1662.50`, `or_low=1645.00`, `historical_breakout_seen=False`, `strategy_state=READY`.
- **`05:45`–`06:10` bars (`11:15`–`11:40 IST`):** 6 completed 5m bars (`05:45`, `05:50`, `05:55`, `06:00`, `06:05`, `06:10`) kept PAYTM between `₹1,648.60` and `₹1,653.60`; all returned `HOLD | PRICE_BELOW_BREAKOUT_LEVEL`.
- **`06:15`–`06:28:14Z` & `06:28:46`–`06:45:01Z` (Polling / Host Sleep Gaps):**
  - The `06:10:00` bar was not emitted until `06:28:14.93Z` (missing `06:15` and `06:20` bars).
  - After tick `3920` at `06:28:46.290Z`, no status or candle events were logged until `06:45:01.899Z`, when the `06:25:00` bar (`O=1652.60, H=1652.60, L=1652.50, C=1652.60, ATR=3.88`) closed (`HOLD | PRICE_BELOW_BREAKOUT_LEVEL`). Bars `06:30`, `06:35`, `06:40` were skipped. During that 16-minute gap, PAYTM gapped/rallied from `₹1,652.60` to `₹1,664.00` (above `or_high=1662.50`).

### Phase C — Entry Signal, Sizing, Order Submission & Subsequent Bars

| Bar Start (UTC) | Emitted Time (UTC / IST) | PAYTM 5m OHLC (V=0) | Wilder ATR(14) | Signal / Event | Stop Price (`₹`) | Notes / Account Impact |
|---|---|---|---|---|---|---|
| `06:25:00` | `06:45:01.907Z` (`12:15:01`) | `1652.60 / 1652.60 / 1652.50 / 1652.60` | `3.88` | `HOLD` (`PRICE_BELOW_BREAKOUT_LEVEL`) | `—` | Last bar before breakout |
| **`06:45:00`** | **`06:50:00.086Z` (`12:20:00`)** | **`1664.00 / 1665.00 / 1662.50 / 1662.80`** | **`4.4929`** (`4.49`) | **`ENTER_LONG`** (`break above OR high 1662.50`) | **`1,653.8141`** | Plan qty `111` -> clamped `15`; submitted `06:50:00.092Z` (`ups-6bbe0731a7db` / `261218122000360`) |
| `06:45:00` | `06:50:00.312Z` (`12:20:00`) | `—` | `—` | `simulated_sandbox_fill` (`COMPLETE`) | `1,653.8141` | `qty=15`, `avg=₹1,663.6314`, `chg=₹10.4865`, `cash=₹75,035.0425` |
| `06:50:00` | `06:55:02.982Z` (`12:25:03`) | `1662.80 / 1663.20 / 1660.80 / 1663.20` | `4.34` | `HOLD` (`IN_POSITION_HOLDING`) | **`1,654.5131`** (`1,654.51`) | Trail ratcheted (`1663.20 - 2*4.3434`) |
| `06:55:00` | `07:00:03.984Z` (`12:30:04`) | `1663.00 / 1668.20 / 1663.00 / 1668.20` | `4.40` | `HOLD` (`IN_POSITION_HOLDING`) | **`1,659.3907`** (`1,659.39`) | Trail ratcheted (`1668.20 - 2*4.4047`) |
| `07:00:00` | `07:05:00.255Z` (`12:35:00`) | `1670.00 / 1671.80 / 1669.40 / 1670.80` | `4.35` | `HOLD` (`IN_POSITION_HOLDING`) | **`1,663.1057`** (`1,663.11`) | Trail ratcheted (`1671.80 - 2*4.3472`) |
| `07:05:00` | `07:10:04.569Z` (`12:40:05`) | `1670.80 / 1670.80 / 1668.60 / 1668.90` | `4.19` | `HOLD` (`IN_POSITION_HOLDING`) | `1,663.1057` | Candidate `1662.42 < 1663.11` -> stop unchanged |
| `07:10:00` | `07:15:25.738Z` (`12:45:26`) | `1669.00 / 1670.00 / 1667.10 / 1669.60` | `4.10` | `HOLD` (`IN_POSITION_HOLDING`) | `1,663.1057` | Equity peak **`₹100,118.04`** observed at tick `8040` |
| `07:15:00` | `07:20:00.160Z` (`12:50:00`) | `1672.20 / 1672.20 / 1668.50 / 1669.50` | `4.07` | `HOLD` (`IN_POSITION_HOLDING`) | **`1,664.0546`** (`1,664.05`) | Trail locked **above** entry (`1663.6314`) |
| `—` | `07:23:42.017Z` (`12:53:42`) | Tick `9240` mark `~₹1,668.10` | `—` | Position still **OPEN** | `1,664.0546` | `equity=₹100,056.54`, `realized=₹0.00`, `open=1` |

---

## 3. Question 1 & 2 — Quantity Calculation Trace (`111` Approved -> `15` Submitted/Filled)

### Why did `PositionPlan` approve `111` shares while only `15` were ordered?
`LiveTradingEngine._enter_long()` ([`backend/engine/live_engine.py:437-535`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L437-L535)) computes position size in **three separate stages**, and logs the `position_plan` event **after Stage 1** — before Stage 2 (`validate_order`) clamps the quantity for exposure caps:

1. **Stage 1 — Fixed-Fractional Risk Sizing (`size_position` -> `111` shares)**  
   Implemented in [`RiskManager.size_position()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L111-L149) and [`risk/sizing.py:11-41`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/sizing.py#L11-L41):
   - Signal bar (`06:45:00Z`) close: `entry_price = ₹1,662.80`
   - Unrounded Wilder `ATR(14)`: `4.49293858649335` (logged rounded as `4.49`; True Range jumped to `1665.00 - 1652.60 = 12.40` across the `06:25`->`06:45` bar gap)
   - `atr_multiple = 2.0` -> `stop_price = 1662.80 - 2.0 * 4.49293858649335 = ₹1,653.8141228270133` (`₹1,653.81`)
   - `per_share_risk = 1662.80 - 1653.8141228270133 = ₹8.9858771729867`
   - `risk_budget = equity (₹100,000.00) * 1.0% = ₹1,000.00`
   - `plan.quantity = int(1000.00 // 8.9858771729867) = 111` shares  
   *(Implied un-capped notional: `111 * ₹1,662.80 = ₹184,570.80` — `184.6%` of account equity, impossible without leverage.)*
   - At [`live_engine.py:455-464`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L455-L464), the engine emits:
     `PLAN NSE_EQ|INE982J01020 approved=True qty=111 stop=1,653.81`.

2. **Stage 2 — Risk Exposure Clamping (`validate_order` -> `15` shares)**  
   At [`live_engine.py:469-483`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L469-L483), `ref_entry = 1662.80 * (1 + 0.0005) = ₹1,663.6314` is passed into [`RiskManager.validate_order()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L151-L295) using active defaults from [`RiskSettings`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L57-L68):
   - **Single-position cap (`max_position_exposure_pct = 25.0%`, [`risk/manager.py:243-255`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L243-L255)):**
     - `max_pos_notional = ₹100,000.00 * 0.25 = ₹25,000.00`
     - `cap_qty = int((25,000.00 + 1e-9) // 1663.6314) = int(15.02736...) = 15` shares
     - Appends warning `"clamped:max_position_exposure"`, clamping `approved_quantity` from **`111` -> `15`**.
   - **Total portfolio allocation cap (`max_capital_allocation_pct = 80.0%`):** `₹80,000.00 // 1663.6314 = 48` shares (non-binding).
   - **Sector exposure cap (`max_sector_exposure_pct = 40.0%`):** `₹40,000.00 // 1663.6314 = 24` shares (non-binding; sector check passes).
   - **Risk check returns:** `OrderCheckResult(approved=True, approved_quantity=15, warnings=("clamped:max_position_exposure",))`.

3. **Stage 3 — Per-Slot Cash Affordability Cap (`min(15, 20) = 15` shares)**  
   At [`live_engine.py:506-509`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L506-L509):
   - `slots = max(1, self._risk.open_slots) = 3` (`max_open_positions=3`, `0` open positions)
   - `cash_budget = ₹100,000.00 / 3 = ₹33,333.3333`
   - `affordable = int(33,333.3333 // 1663.6314) = 20` shares
   - `quantity = min(15, 20) = 15` shares.

4. **Order Construction & Broker Submission (`qty=15`)**  
   `OrderManager.submit_order()` ([`backend/engine/order_manager.py:330`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/order_manager.py#L330)) submitted `MARKET BUY` for `15` shares (notional `₹24,954.471`, `24.95%` of equity, actual dollar stop risk `15 * ₹9.8173 = ₹147.26` or `0.147%` of equity from simulated entry `₹1,663.6314` to `₹1,653.8141`).

> **Observability Gap Found:** `LiveTradingEngine._enter_long()` logs `position_plan` (`qty=111`) but **never logs `risk_check.warnings` or `approved_quantity=15`** before submitting the order. In `audit_2026-12-18.jsonl` and `intraday_live_2026-12-18.log`, `PLAN ... qty=111` jumps directly to `BUY ... qty=15` with no explanation.

---

## 4. Question 3 — Entry-Price Provenance (Broker-Confirmed vs. Simulated)

| Field | Broker Response (`UpstoxClient.get_order`) | Order Journal / Engine (`OrderManager`) |
|---|---|---|
| Broker Order ID | `261218122000360` | `261218122000360` |
| Client Tag / ID | `ups-6bbe0731a7db` | `ups-6bbe0731a7db` |
| Status | `PENDING` (`broker_status_raw="open pending"`) | `COMPLETE` (`status_message="simulated_sandbox_fill"`) |
| Filled Quantity | **`0`** (of `15` requested) | **`15`** |
| Average Price | **`0.0`** | **`1663.6313999999998`** (`₹1,663.6314`) |
| Fill Source | N/A (unfilled in Sandbox matching engine) | **`fill_source="simulated"`, `is_simulated_fill=True`** |
| Broker Timestamp | `2026-12-18 12:20` (IST) | `2026-12-18T06:50:00.312012+00:00` |

- **Direct Broker Verification:** Read-only `UpstoxClient.get_order("261218122000360")` ([`broker/upstox/client.py:388-390`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L388-L390)) confirmed Upstox Sandbox returned `status=PENDING`, `raw="open pending"`, `filled=0`, `average_price=0.0`.
- **Simulated Fill Mechanism:** Because `allow_simulated_fills=True` in Sandbox mode, [`OrderManager._apply_simulated_sandbox_fill()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/order_manager.py#L572-L672) rejected using `average_price=0.0` as an execution price and instead calculated:
  - `reference_price = ₹1,662.80` (`06:45:00Z` candle close)
  - `estimated_slippage_pct = 0.0005` (`5 bps`, from [`ExecutionSettings.slippage_pct`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L73))
  - `average_price = 1662.80 * 1.0005 = ₹1,663.6314`
  - `estimated_slippage_amount = (1663.6314 - 1662.80) * 15 = ₹12.471`
- **Conclusion:** Entry price `₹1,663.6314` is **100% simulated**, properly isolated and labeled (`broker_average_price=0.0`, `fill_source="simulated"`, `is_simulated_fill=True`), and is **not** a broker-confirmed fill.

---

## 5. Question 4 — Protective Stop Registration, Monitoring & Enforcement

1. **Initial Registration:** At entry (`06:50:00.312Z`), `OpenPosition` for `NSE_EQ|INE982J01020` stored `stop_price = 1653.8141228270133` (`1662.80 - 2.0 * 4.49293858649335`) in memory and persisted it to `.state/engine_state.json`. (This is an **engine-managed client stop**, not a broker-side `SL`/`SL-M` order; Upstox Sandbox only holds the entry order.)
2. **Tick-Level Monitoring:** Every 5-second poll tick invokes `LiveTradingEngine._check_stop()` ([`backend/engine/live_engine.py:293-309`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L293-L309)), comparing `last_price <= position.stop_price`.
3. **Bar-Close Trailing Ratchet:** With `trailing_stop=True`, on every completed bar strictly after the entry bar (`06:45:00Z`), [`live_engine.py:318-332`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L318-L332) computes `candidate_stop = candle.high - 2.0 * atr_value` and raises `pos.stop_price`:
   - `06:50:00Z` entry: `₹1,653.8141`
   - `06:55:02Z` (bar `06:50`, `H=1663.20, L=1660.80, ATR=4.34`): **`₹1,654.5131`** (`TRAIL ... stop=1,654.51`)
   - `07:00:03Z` (bar `06:55`, `H=1668.20, L=1663.00, ATR=4.40`): **`₹1,659.3907`** (`TRAIL ... stop=1,659.39`)
   - `07:05:00Z` (bar `07:00`, `H=1671.80, L=1669.40, ATR=4.35`): **`₹1,663.1057`** (`TRAIL ... stop=1,663.11`)
   - `07:10:04Z` & `07:15:25Z` (bars `07:05`, `07:10`, lows `1668.60`, `1667.10`): held at `₹1,663.1057`
   - `07:20:00Z` (bar `07:15`, `H=1672.20, L=1668.50, ATR=4.07`): **`₹1,664.0546`** (`TRAIL ... stop=1,664.05`, persisted in `.state/engine_state.json`)
4. **Breach Check:** Across all post-entry ticks and completed bars through `07:23:42Z`, no bar low or polled tick touched the active stop (lowest bar low was `₹1,660.80` during bar `06:50` while stop was `₹1,653.81`, and `₹1,667.10` during bar `07:10` while stop was `₹1,663.11`). Notice that `₹1,664.0546` is `+₹0.4232/share` (`+₹6.35` gross) above simulated entry `₹1,663.6314`, though an exit at exactly `₹1,664.05` would still be slightly negative net of estimated round-trip fees (`~₹26.47` under `CostModel()` or `~₹56.06` under `CostModel.upstox_intraday()`) and exit slippage.

---

## 6. Question 5 — MTM, Exit & Realised P&L Reconstruction

- **Exit Status (as of `07:23:42Z` / `12:53:42 IST`):** No exit order has fired; position remains **OPEN** (`quantity=15`). **`realized_pnl = ₹0.00`**.
- **Cash Accounting Proof:**
  $$\text{Cash} = 100{,}000.00 - (15 \times 1{,}663.6313999999998) - 10.486517530445997 = 100{,}000.00 - 24{,}954.471 - 10.486517530445997 = ₹75{,}035.04248246955$$
  Matches `.state/engine_state.json` to full IEEE-754 double precision.
- **MTM Trajectory Across `236` Open-Position Status Snapshots:**
  - **Initial post-fill snapshot (`06:50:05Z`, tick `4540`):** `equity=₹99,977.04` (implied mark `₹1,662.80`), net unrealized **`-₹22.96`** (`-₹12.47` entry slippage + `-₹10.49` entry fees).
  - **Intraday trough (`06:52:19Z`, tick `4880`):** `equity=₹99,956.04` (implied mark `₹1,661.40`), net unrealized **`-₹43.96`** (`-0.04%`).
  - **Intraday peak (`07:15:26Z`, tick `8040`):** `equity=₹100,118.04` (implied mark `₹1,672.20`), gross unrealized `+₹128.53`, net unrealized **`+₹118.04`** (`+0.12%`).
  - **Latest snapshot (`07:23:42Z`, tick `9240`):** `equity=₹100,056.54` (implied mark `₹1,668.10`), gross unrealized `+₹67.03`, net unrealized **`+₹56.54`** (`+0.06%` account / `+0.23%` position; before hypothetical exit slippage & sell charges).

---

## 7. Question 6 — Fees, Brokerage, Taxes & Slippage Audit

### Critical Fee Schedule Discrepancy (`CostModel()` vs. `CostModel.upstox_intraday()`)
In [`backend/cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499), `upshot live` instantiates `cost_model=CostModel()` instead of [`CostModel.upstox_intraday()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L43-L70):

| Fee Component | Rate in `CostModel()` (`nse_intraday_estimated`) | Rate in `CostModel.upstox_intraday()` (`upstox_nse_intraday_estimated`) | Recorded Buy (`₹`) | Upstox Buy (`₹`) | Delta (`₹`) |
|---|---:|---:|---:|---:|---:|
| Turnover (`15 * ₹1,663.6314`) | `—` | `—` | `24,954.4710` | `24,954.4710` | `0.0000` |
| Brokerage | `min(₹20, 0.03%)` | `min(₹20, 0.10%)` | `7.4863` | **`20.0000`** | **`+12.5137`** |
| Exchange Txn (NSE) | `0.00297%` | `0.00297%` | `0.7411` | `0.7411` | `0.0000` |
| SEBI Turnover Fee | `0.0001%` | `0.0001%` | `0.0250` | `0.0250` | `0.0000` |
| NSE IPFT | `0.0%` | `0.0001%` | `0.0000` | **`0.0250`** | **`+0.0250`** |
| GST (`18%` on Brok+Exch+SEBI+IPFT) | `18%` | `18%` | `1.4854` | **`3.7424`** | **`+2.2570`** |
| STT (buy side intraday) | `0.0%` | `0.0%` | `0.0000` | `0.0000` | `0.0000` |
| Stamp Duty (buy side) | `0.003%` | `0.003%` | `0.7486` | `0.7486` | `0.0000` |
| **Buy-Leg Total** | **`4.20 bps`** | **`10.13 bps`** | **`10.4865`** | **`25.2821`** | **`+14.7956`** |

- **Buy-Leg Fee Understatement:** **`₹14.7956` (`-58.5%`)**.
- **Projected Sell-Leg (at `~₹1,668.10` mark, turnover `₹25,021.50`):**
  - `CostModel()`: Brokerage `₹7.5064` + Exch `₹0.7431` + SEBI `₹0.0250` + GST `₹1.4894` + STT (`0.025%`) `₹6.2554` = **`₹16.0194`** (**Round-trip fees: `₹26.5059`**).
  - `CostModel.upstox_intraday()`: Brokerage `₹20.0000` + Exch `₹0.7431` + SEBI `₹0.0250` + IPFT `₹0.0250` + GST `₹3.7428` + STT `₹6.2554` = **`₹30.7913`** (**Round-trip fees: `₹56.0734`**).
  - **Round-trip fee understatement:** **`₹29.5675`** (`-52.7%`). Combined with `~₹24.98` simulated round-trip slippage (`5 bps` per leg), true round-trip Upstox intraday friction on this `₹25k` trade is **`~₹81.05` (`~32.4 bps`)**, exceeding current unrealized gain (`₹56.54`) if exited at current mark once realistic fees and exit slippage are included.
- **Slippage Audit:** `0.05%` (`5 bps`, `₹12.471` on buy) is explicitly flagged as simulated (`estimated_slippage_pct=0.0005`, `estimated_slippage_amount=12.471`). Because Upstox Sandbox does not execute against a live order book, actual bid-ask spread / market impact is unobservable in Sandbox.

---

## 8. Question 7 & 8 — Reconciliation & Duplicate Order Check

### Ledger vs. Broker State Reconciliation
- **Internal Order-Ledger Reconciliation ([`PositionReconciler.reconcile_with_order_ledger()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/reconciler.py#L117)):** Executed every `50` ticks; **100% CLEAN** on every post-startup check (`is_clean=True`, `pos_drifts=0`, `ord_drifts=0`, `accounting_report.discrepancy` `0.0` or `-1.455e-11` IEEE-754 float noise).
- **Broker-Side Reconciliation ([`PositionReconciler.reconcile_with_broker()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/reconciler.py#L208)):** **DISABLED** (`ExecutionSettings.reconcile_with_broker=False` in [`backend/config.py:77`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L77), wired at [`backend/cli.py:2504`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2504)).
- **Sandbox Structural Divergence:** Internal state holds `15` shares of `NSE_EQ|INE982J01020` (`COMPLETE`), whereas Upstox Sandbox holds order `261218122000360` at `open pending, filled_quantity=0, average_price=0.0`. This divergence is expected under `allow_simulated_fills=True` in Sandbox, **but** would be unsafe if `reconcile_with_broker=False` persisted into real-money live trading.

### Duplicate / Additional Orders
- `.state/order_journal.json` contains **exactly 1 order** (`ups-6bbe0731a7db` / `261218122000360`), `attempts=1`, idempotency key `buy:NSE_EQ|INE982J01020:2026-12-18T06:45:00+00:00`. **Zero duplicates and zero additional orders occurred.**

---

## 9. Confirmed Facts, Unresolved Discrepancies & Recommended Corrections

### Confirmed Facts
1. Dec 16 forensic protections held: `average_price=0.0` from Upstox Sandbox was **never** recorded as a valid execution price; `.state/order_journal.json` cleanly separated `broker_average_price=0.0` (`open pending`) from simulated fill `₹1,663.6314` (`fill_source="simulated"`, `is_simulated_fill=True`).
2. `RiskManager.validate_order()` properly enforced the `25%` single-position notional cap (`111 -> 15` shares), preventing an un-leveraged `₹184.7k` position.
3. Trailing ATR stop (`₹1,653.81` -> `₹1,664.05`) persisted and updated cleanly on every post-entry bar without phantom fills or order duplication.

### Unresolved Discrepancies & Recommended Corrections (Not Applied Here — Read-Only Audit)

| Priority | Discrepancy / Defect | Code Location | Impact | Recommended Correction |
|---|---|---|---|---|
| **HIGH** | Wrong intraday brokerage/IPFT schedule (`CostModel()` instead of `CostModel.upstox_intraday()`) | [`backend/cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499), [`backtesting/costs.py:43-70`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L43-L70) | Understates brokerage by `₹12.51` + GST + IPFT = **`₹14.80`/leg (`~₹29.60` RT)** on ₹25k orders, overstating simulated net PnL. | Default `upshot live` (when not `--zero-costs`) to `CostModel.upstox_intraday()` and persist `cost_schedule_name` in journal/state. |
| **MEDIUM** | Silent `111 -> 15` quantity clamping in logs/audit stream | [`backend/engine/live_engine.py:455-510`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L455-L510) | `PLAN qty=111` followed immediately by `BUY qty=15` hides which risk/cash limit bound the order. | Emit `risk_check.approved_quantity`, `risk_check.warnings`, and slot `affordable` cap in structured log and audit event before `submit_order()`. |
| **MEDIUM** | Zero live 5m candle volume (`volume=0` on every candle) | [`broker/upstox/client.py:451-471`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L451-L471) | `/market-quote/ltp` returns no `volume`; `min_candle_volume` / VWAP / volume filters receive `0` on all live bars. | Switch quote polling to `/market-quote/quotes` (or WebSocket v3) using incremental cumulative volume deltas, or fail closed for volume-dependent strategies. |
| **MEDIUM** | Polling / host sleep gaps (`06:15–06:28Z`, `06:28–06:45Z`) | Runtime environment / [`live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L311-L355) | 5 skipped 5m bars distorted candle timing and spiked `ATR(14)` on the `06:45Z` gap bar (`TR=12.40`). | Log explicit candle-gap warnings and run intraday daemons under `caffeinate -i` / always-on host during NSE hours (`09:15–15:30 IST`). |
| **MEDIUM** | `reconcile_with_broker=False` with no live-mode guard | [`backend/config.py:77`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L77), [`backend/cli.py:2504`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2504) | Telemetry reads `RECONCILE source=order_ledger clean=True`, masking that broker state is never checked. | Require `reconcile_with_broker=True` (and `allow_simulated_fills=False`) automatically whenever `UPSTOX_SANDBOX=False`. |

---

## 10. Verification & Test Execution (Read-Only)

Command run against unmodified code during this audit:
```bash
.venv/bin/pytest --no-cov \
  tests/test_sizing.py \
  tests/test_risk_manager.py \
  tests/test_engine_risk_sizing.py \
  tests/test_costs.py \
  tests/test_order_manager.py \
  tests/test_reconciler.py \
  tests/test_live_engine.py \
  tests/test_live_engine_stops.py \
  tests/test_execution_forensics.py \
  tests/test_intraday_warmup_and_orb.py
```
**Observed Output:** `50 passed in 0.26s` (exit code `0`).  
**Environment Integrity:** `UPSTOX_SANDBOX=true`, zero `.py` files modified during this audit, and `PID 35943` (`upshot live`) remained running undisturbed.
