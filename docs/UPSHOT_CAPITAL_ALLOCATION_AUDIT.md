# UPSHOT — Repository-Wide Capital Allocation Audit

**Audit Date:** `2026-12-23`  
**Mode:** Audit & Architectural Design Only (`UPSTOX_SANDBOX=true`, zero code edits, zero broker orders, sealed holdout `2025-07-01..2026-12-16` untouched)  
**Companion Docs:** [UPSHOT_CAPITAL_UTILISATION_ANALYSIS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_CAPITAL_UTILISATION_ANALYSIS.md) | [UPSHOT_INTELLIGENT_ALLOCATOR_DESIGN.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_INTELLIGENT_ALLOCATOR_DESIGN.md) | [UPSHOT_PORTFOLIO_CAPITAL_MODEL.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_PORTFOLIO_CAPITAL_MODEL.md) | [UPSHOT_ALLOCATION_VALIDATION_PLAN.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_ALLOCATION_VALIDATION_PLAN.md) | [UPSHOT_CAPITAL_ALLOCATION_IMPLEMENTATION_ROADMAP.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_CAPITAL_ALLOCATION_IMPLEMENTATION_ROADMAP.md)

### Provenance Tag Legend
Every claim in this audit is tagged explicitly:
- **`[CODE]`** — Verified directly from repository Python source code (exact file & line cited).
- **`[PERSISTED/LOG]`** — Verified directly from `.state/`, `.reports/`, `.memory/decisions.db`, or `logs/`.
- **`[PRIOR AUDIT]`** — Referenced from earlier audit reports (e.g., [DEC18_INTRADAY_EXECUTION_FORENSICS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/DEC18_INTRADAY_EXECUTION_FORENSICS.md), [UPSHOT_TARGET_ARCHITECTURE.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/UPSHOT_TARGET_ARCHITECTURE.md)).
- **`[ESTIMATED]`** — Derived or computed analytically from verified parameters (no live order-book observation).
- **`[UNMEASURABLE]`** — Not yet measurable with current persisted data or Sandbox limitations.

---

## 1. Executive Summary

Upshot currently has **strong deterministic safety guards** (fixed-fractional risk sizing, exposure/sector/allocation caps, kill switch, strict cash conservation, order-ledger reconciliation) **but no unified portfolio-level capital allocator** `[CODE]`.

- **Split Accounting:** Intraday (`upshot live`) and CNC Swing (`upshot portfolio-live`) maintain **two separate `₹100,000` JSON ledgers** against the same Upstox Sandbox token, using **incompatible instrument keys** (`NSE_EQ|ISIN` vs. `.NS` Yahoo symbols) `[CODE]` `[PERSISTED/LOG]`.
- **No Broker Cash Reconciliation:** [`UpstoxClient.get_funds()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L413-L425) has **zero callers** inside `backend/engine/`, `risk/`, or `agents/` `[CODE]`.
- **No Persistent Cash Reservation:** Concurrent or sequential signals can observe stale `portfolio.cash` before prior pending orders settle `[CODE]`.
- **No Cross-Opportunity Competition in Live Execution:** Both live engines evaluate trades sequentially against fixed rules (`opening_range_breakout` per symbol intraday; `regime_adaptive_portfolio` 21-day rebalance CNC), while shadow intelligence (`agents/strategy_intelligence.py`) evaluates candidates one at a time and never feeds live orders `[CODE]`.
- **Hard-Capped Clamping Dominates Intraday Sizing:** Tight 5m ATR stops (`0.4%–0.5%`) cause 1% fixed-fractional sizing to request `185%–245%` of equity (`PAYTM: 111 sh`, `VEDL: 1,065 sh`), which [`RiskManager.validate_order()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L243-L255) correctly clamps to the `25%` single-position cap (`15 sh`, `108 sh`) — **not a bug, but silently omitted from logs** `[CODE]` `[PERSISTED/LOG]`.

---

## 2. Account Equity, Cash & Capital State Accounting

| Dimension | Intraday Engine (`upshot live`) | CNC Swing Engine (`upshot portfolio-live`) | Shadow Intelligence (`shadow-run`) |
|---|---|---|---|
| **State Store** | [`.state/engine_state.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/engine_state.json) `[PERSISTED/LOG]` | [`.state/portfolio_state.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/portfolio_state.json) + `portfolio_meta.json` `[PERSISTED/LOG]` | `.memory/decisions.db` (non-trading) `[PERSISTED/LOG]` |
| **Starting Cash** | `₹100,000.00` (`INITIAL_CAPITAL`) `[PERSISTED/LOG]` | `₹100,000.00` (`INITIAL_CAPITAL`) `[PERSISTED/LOG]` | `self._capital_inr` reference param `[CODE]` |
| **Broker Token Shared?** | Yes (`UPSTOX_SANDBOX_ACCESS_TOKEN`) `[PERSISTED/LOG]` | Yes (same Sandbox token) `[PERSISTED/LOG]` | No orders submitted `[CODE]` |
| **Canonical Key** | `NSE_EQ\|INE...` (`ISIN`) `[CODE]` | `TICKER.NS` (`yfinance`) `[CODE]` | `TICKER.NS` (resolved at risk check) `[CODE]` |
| **Equity Formula** | `cash + sum(marks.get(t, entry) * qty)` ([`portfolio.py:153-158`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/portfolio.py#L153-L158)) `[CODE]` | Same `Portfolio.equity()` class `[CODE]` | Not tracked (stateless slot cap) `[CODE]` |
| **Unrealised P&L** | Gross & net (`- entry_cost`) separated ([`portfolio.py:139-151`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/portfolio.py#L139-L151)) `[CODE]` | Same `[CODE]` | N/A |
| **Broker Cash Check** | **None** (`get_funds()` never called) `[CODE]` | **None** (`get_funds()` never called) `[CODE]` | N/A |
| **Position Recon** | Order-ledger only (`reconcile_with_broker=False`, [`config.py:77`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L77)) `[CODE]` | Order-ledger only (`reconcile_with_order_ledger`, [`portfolio_runner.py:553`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/portfolio_runner.py#L553)) `[CODE]` | N/A |
| **Pending Cash Lock** | **None** (`_pending_fills` at [`live_engine.py:577-587`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L577-L587) tracks fills post-submit; does **not** lock cash) `[CODE]` | Sequential deduction inside one batch ([`rebalance_planner.py:575`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L575)); **no cross-engine lock** `[CODE]` | N/A |

### Key Accounting Findings
1. **Duplicated Capital Representation `[CODE]` `[PERSISTED/LOG]`:** Both `upshot live` and `upshot portfolio-live` assume exclusive ownership of `INITIAL_CAPITAL=₹100,000` (effectively simulating `₹200,000` total across one Sandbox account). In real-money trading, this would double-spend buying power and allow combined exposure up to `160%–196%` of actual account equity.
2. **Unused Broker Margin API `[CODE]`:** [`UpstoxClient.get_funds()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L413-L425) exists and queries `/user/get-funds-and-margin`, returning `available_margin`, but `grep` confirms **zero callers** in `backend/engine/`, `risk/`, or `agents/`. [`PositionReconciler.reconcile_with_broker()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/reconciler.py#L208-L311) checks positions and orders only, never cash/margin.
3. **Stale Fallback Mark Exposure During Rebalance `[CODE]`:** When `KOTAKBANK.NS` was rejected as stale (`72.9s > 60.0s`) on Dec 18 (`portfolio_live_2026-12-18.log:L4`), `display_marks` fell back to `entry_price` (`₹516.26`) for equity display and risk exposure accounting (`cli.py:1367`), while `PortfolioRebalancePlanner` correctly rejected any order on `KOTAKBANK.NS` (`invalid_or_missing_mark`).
4. **Pending-Order Cash Gap `[CODE]`:** In `LiveTradingEngine`, if two symbols signal simultaneously while the first order stays `PENDING`/`ACTIVE` in a real broker matching engine, `self._portfolio.cash` has not yet been debited when the second symbol computes `cash_budget = self._portfolio.cash / slots` ([`live_engine.py:507`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L507)).

---

## 3. Opportunity Generation & Disconnect from Allocation

| Pipeline | How Trades Are Proposed | Ranking? | Net Cost-Adjusted EV? | Uncertainty / Calibration? | Sees Competing Batch? | Early Rejection Before Allocator? |
|---|---|---|---|---|---|---|
| **Intraday Live** ([`live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L311-L535)) `[CODE]` | One strategy (`opening_range_breakout`) emits `ENTER_LONG` per 5m bar close | **No** (FIFO bar order) | **No** (no EV calculation; uses `CostModel()` `0.03%` brokerage at [`cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499)) | **No** | **No** | Yes (ORB 1-trade/day, late-entry gate) |
| **CNC Swing Live** ([`regime_allocator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/portfolio/regime_allocator.py), [`rebalance_planner.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py)) `[CODE]` | 75% `VolScaledMomentum` (top-8, 6M/12M) + 25% `PortfolioBreakout` (top-4/6, 50H/30L) + `GOLDBEES.NS` | Yes (inside sleeves: vol-scaled mom & `r6/v63`) | **Placeholder only:** hardcoded `expected_swing_gross_return_pct = 2.5` ([`rebalance_planner.py:114`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L114)) | **No** (`probability_positive=None`, `uncertainty_pct=None`) | **Partial** (inverse-63d-vol weights inside sleeves; sequential greedy execution in planner) | Yes (21d cadence lock, `min_weight_drift=5%`, `min_trade_notional=₹3,500`, `zero_integer_qty`) |
| **Shadow Intelligence** ([`opportunity_discovery.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/opportunity_discovery.py), [`strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py#L1720-L1820)) `[CODE]` | Loop C scores & filters universe; Loop D competes 5 strategies per symbol | Yes (`composite_score` per scan) | **Yes** (`estimate_delivery_round_trip_cost`, `min_net_ret` hurdle) | Yes when `FrozenProbabilityCalibrator` enabled | **No** (sized independently via `max_slot_frac=15% * vol_scale`) | Yes (`net_ev_below_hurdle`, `active_shadow_position_exists`, `challenge_policy`) |

**Critical Disconnect `[CODE]`:** The richest quantitative evaluation (`agents/opportunity_discovery.py` + `agents/strategy_intelligence.py`) runs in **non-trading shadow mode** (`SHADOW_CNC_PROPOSAL`), while the live CNC engine uses hardcoded `2.5%` gross return and the live intraday engine has no EV/uncertainty model at all.

---

## 4. Complete Position Sizing & Reduction Pipeline Trace

```mermaid
flowchart LR
    P["Signal / Target Weight"] --> S1["Initial Sizing<br/>(Intraday: ATR Fixed-Frac<br/>CNC: Inv-63d-Vol Weight)"]
    S1 --> S2["Pre-Risk Filters<br/>(drift >= 5%, notional >= 3.5k,<br/>stale quote <= 60s, int floor)"]
    S2 --> S3["RiskManager.validate_order()<br/>(pos 25%, sec 40%, alloc 80%,<br/>max_open, liquidity, kill_switch)"]
    S3 --> S4["Cash / Slot Cap<br/>(Intraday: cash / open_slots<br/>CNC: cash * 0.99 & fee loop)"]
    S4 --> S5["CNC Only: cash_realloc<br/>(ONLY buy_order_indices!)"]
    S5 --> O["OrderManager.submit_order()"]
```

### Every Quantity / Notional Reduction Point Verified in Code `[CODE]`

| # | Reduction Point | File & Line | Intraday Live | CNC Swing Live | Active Default / Value |
|---|---|---|---|---|---|
| 1 | **Risk-based stop sizing** | [`risk/sizing.py:11-29`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/sizing.py#L11-L29), [`risk/manager.py:111-149`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L111-L149) | Yes | No (weight-based) | `1.0%` equity / `2.0 * ATR(14)` |
| 2 | **Hard risk % ceiling** | [`risk/manager.py:130-131`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L130-L131) | Yes | No | `max_risk_per_trade_pct_hard = 5.0%` |
| 3 | **Hard rupee risk cap** | [`risk/manager.py:144-146,221-228`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L221-L228) | Optional | Optional | `0.0` (disabled) |
| 4 | **Max share quantity cap** | [`risk/manager.py:216-219`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L216-L219) | Optional | Optional | `0` (disabled) |
| 5 | **Max concurrent positions** | [`risk/manager.py:232-240`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L232-L240) | Yes | Yes | Intraday: `3`; CNC: `15` ([`cli.py:1403`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L1403)) |
| 6 | **Single-position exposure cap** | [`risk/manager.py:243-255`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L243-L255), [`config.py:60`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L60) | Yes | Yes | **`25.0%`** of equity |
| 7 | **Total capital allocation cap** | [`risk/manager.py:258-269`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L258-L269), [`config.py:62`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L62) | Yes | Yes | **`80.0%`** of equity |
| 8 | **Sector exposure cap** | [`risk/manager.py:272-285`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L272-L285), [`config.py:61`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L61) | Yes (when mapped) | Yes (`NSE_SYMBOL_TO_SECTOR`) | **`40.0%`** of equity |
| 9 | **Liquidity / stale-data gate** | [`risk/manager.py:187-206`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L187-L206) | Yes (`vol=0` unblocked because min=0) | Yes (`stale_data > 60s`) | `max_data_age_seconds = 60.0s`, `min_vol=0` |
| 10 | **Per-slot cash affordability** | [`live_engine.py:506-509`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L506-L509) | Yes | No | `cash / max(1, open_slots)` |
| 11 | **Min weight drift deadband** | [`rebalance_planner.py:111,424`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L424) | No | Yes | **`5.0%`** (`0.05`) |
| 12 | **Min trade notional hurdle** | [`rebalance_planner.py:110,446`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L446) | No | Yes | **`₹3,500.00`** |
| 13 | **Cash safety buffer & fee loop** | [`rebalance_planner.py:482,550-556`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L482) | No (no fee check pre-submit) | Yes | `cash * 0.99` (pass 2) / `0.98` (pass 3) |
| 14 | **Integer rounding (`// px`)** | [`rebalance_planner.py:483`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L483), [`risk/sizing.py:29`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/sizing.py#L29) | Yes | Yes | Floor integer (`zero_integer_qty` if `< 1`) |
| 15 | **Reallocation target filter** | [`rebalance_planner.py:617-635`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L617-L635) | No | Yes | **Only `buy_order_indices`** (ignores `HOLD` stocks!) |

---

## 5. Portfolio-Level Allocation Capability Audit

| Capability | Current Status | Evidence |
|---|---|---|
| Compares competing opportunities simultaneously | **Partial (CNC sleeves only)**; **No** (Intraday & Shadow) | `VolScaledMomentum` ranks cross-sectionally; Intraday & Loop D evaluate symbols independently `[CODE]` |
| Considers correlation between positions | **No** | Neither `VolScaledMomentum`, `PortfolioBreakout`, `RebalancePlanner`, nor `LiveTradingEngine` computes a covariance/correlation matrix `[CODE]` |
| Considers sector & factor concentration | **Post-hoc cap only** (no pre-selection penalty) | `RiskManager.validate_order()` clamps sector at 40% (`BANKING` hit `40.10%` on Dec 18); selection ignores sector overlap `[CODE]` `[PERSISTED/LOG]` |
| Consolidates Intraday + Swing exposure/cash | **No** | Two separate JSON files, incompatible keys, no shared reservation ledger `[CODE]` `[PERSISTED/LOG]` |
| Reallocates capital when positions close | **No (Intraday)** / **Only every 21d (CNC)** | Freed cash simply sits until next signal or 21-day rebalance `[CODE]` |
| Reserves capital for higher-quality future setups | **No** | Pure FIFO order acceptance; `LiveTradingEngine` uses static `cash / open_slots` `[CODE]` |
| Distinguishes capital vs. risk constraints | **Partially conflated** | `max_position_exposure_pct` (25%) acts as both notional concentration cap and de-facto leverage ban; `validate_order` clamps are not logged in `LiveTradingEngine` `[CODE]` |
| Logs explicit rationale for idle cash | **No** | No cash-bucket attribution or `CashRetentionRationale` emitted `[CODE]` |

---

## 6. 12-Category Idle Capital Taxonomy

| # | Category | Observed in Upshot? | Exact Mechanism / Evidence | Classification |
|---|---|---|---|---|
| 1 | No qualifying opportunities | **Yes** | Dec 18 intraday: 11 of 13 symbols never broke OR high (`HOLD`). Dec 18 CNC: `GOLDBEES.NS` `gold=0%` (downtrend) `[PERSISTED/LOG]` | **Intentional / Justified** |
| 2 | Rejected by strategy filters | **Yes** | Intraday: `BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP` (RELIANCE, HINDALCO), `DAILY_TRADE_LIMIT_REACHED`. Shadow: `92` `net_ev_below_hurdle`, `30` `no_strategy_proposal_survived` `[PERSISTED/LOG]` | **Intentional / Justified** |
| 3 | Very small risk-sized quantities | No (opposite intraday) | Intraday tight 5m stops inflated initial qty (`111`, `1,065`) `[PERSISTED/LOG]` | Not observed as bottleneck |
| 4 | Max position exposure (`25%`) | **Yes (Dominant Intraday)** | Clamped PAYTM `111 -> 15` (`24.95%`) and VEDL `1,065 -> 108` (`24.82%`) `[PERSISTED/LOG]` | **Intentional risk cap** (needs observability + leverage-aware design review) |
| 5 | Sector (`40%`) / portfolio (`80%`) caps | **Yes (CNC Dec 18)** | `BANKING` hit `40.10%` (`SBIN` + `KOTAKBANK` + `ICICIBANK`), halting `cash_realloc` into `SBIN` `[PERSISTED/LOG]` | **Intentional risk cap** (interaction with `buy_order_indices` is an inefficiency) |
| 6 | Max concurrent positions (`3` / `15`) | Not binding yet | Peak 2 open intraday (Dec 16), 6 open CNC (Dec 17–18) `[PERSISTED/LOG]` | **Intentional risk cap** |
| 7 | Insufficient available cash | Not binding yet | Cash stayed `≥ 35.47%` (CNC) and `≥ 50.64%` (Intraday) `[PERSISTED/LOG]` | Not yet observed |
| 8 | Min notional / integer rounding | **Yes (Major CNC)** | `zero_integer_qty` skipped `APOLLOHOSP` (`8.5%`), `DIVISLAB` (`7.0%`), `EICHERMOT` delta (`5.9%`) on Dec 18 (`~₹21.4k` blocked on `₹100k` account!) `[PERSISTED/LOG]` | **Structural inefficiency** (account-size vs. stock-price granularity + `buy_order_indices` bug) |
| 9 | Capital reserved for pending orders | **Not implemented** | No persistent reservation table exists `[CODE]` | **Architectural gap** |
| 10 | Data-quality / staleness restrictions | **Yes (CNC Dec 18)** | `KOTAKBANK.NS` rejected (`stale_data:72.9s>60.0s`), blocking `~₹4.5k` top-up `[PERSISTED/LOG]` | **Intentional / Justified safety gate** |
| 11 | Engine-level allocation restrictions | **Yes** | `min_weight_drift=5%` trapped `~₹13.3k` (`TITAN`, `TECHM`, `ICICIBANK`); `cash_realloc` skipped `HOLD` stocks; Intraday splits cash `1/3` per slot (`live_engine.py:507`) `[CODE]` `[PERSISTED/LOG]` | **Allocation inefficiency** |
| 12 | Other: Duplicate ledgers & Sandbox gaps | **Yes** | Split `₹100k`/`₹100k` accounts, 5 skipped 5m bars (`06:15–06:40Z`), `CostModel()` fee understatement `[PERSISTED/LOG]` `[PRIOR AUDIT]` | **Architectural / Ops defect** |

---

## 7. Verified Case Study — PAYTM (`NSE_EQ|INE982J01020`, Order `261218122000360`)

Re-verified directly against [`risk/sizing.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/sizing.py#L11-L41), [`risk/manager.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L111-L295), [`backend/engine/live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L437-L535), [`.state/order_journal.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.state/order_journal.json), `logs/intraday_live_2026-12-18.log`, and [DEC18_INTRADAY_EXECUTION_FORENSICS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/DEC18_INTRADAY_EXECUTION_FORENSICS.md):

### Exact Arithmetic Verified `[CODE]` `[PERSISTED/LOG]`
- **Equity:** `₹100,000.00` | **Signal close (`06:45Z`):** `₹1,662.80` | **Reference entry (`+5 bps`):** `₹1,663.6314`
- **Wilder `ATR(14)`:** `4.49293858649335` (`2.0 × ATR = ₹8.9858771730`, i.e., `0.54%` stop distance)
- **Stop:** `1662.80 - 8.9858771730 = ₹1,653.8141`
- **Initial sizing (`size_position`):** `int((100,000 × 0.01) // 8.9858771730) = 111` shares → notional **`₹184,570.80`** (`184.6%` of equity — un-leveraged CNC/cash impossible)
- **Binding cap (`max_position_exposure_pct = 25.0%`):** `int((25,000.00 + 1e-9) // 1663.6314) = 15` shares → notional **`₹24,954.47`** (`24.95%` of equity, actual dollar stop risk `₹147.26` = `0.147%` of equity)
- **Non-binding caps:** `max_capital_allocation_pct = 80%` (`48` sh), `max_sector_exposure_pct = 40%` (`24` sh), 3-slot cash budget `₹33,333.33` (`20` sh)

### Answers to All 7 Case-Study Questions
1. **Why 111 shares?** Tight 5m `2×ATR` stop (`0.54%`) divided into a `1.0%` (`₹1,000`) equity risk budget produces `1.0% / 0.54% ≈ 1.85×` equity notional (`111` sh).
2. **Why reduced to 15 shares?** `RiskManager.validate_order()` enforced `max_position_exposure_pct = 25.0%` (`₹25,000 / ₹1,663.63 = 15.027 -> 15`).
3. **Which constraint was binding?** `max_position_exposure_pct = 25.0%` (`clamped:max_position_exposure`). *(Defect: `live_engine.py` does not log this warning!)*
4. **Was 15 shares appropriately sized?** **Yes as a concentration & un-leveraged cash safeguard — this reduction is NOT a bug.** Clamping prevented a `184.6%` single-stock bet. However, actual stop risk shrank to `0.147%` while Upstox round-trip fees (`₹56.05`) became `38%` of initial stop risk — highlighting a mismatch between intraday stop-distance sizing, `25%` un-leveraged notional cap, and fixed ₹20/leg brokerage.
5. **Was the remaining `₹75,035` intentionally reserved?** **No.** It sat passively unallocated because no other symbol signaled.
6. **Could other intraday opportunities have used it?** **No.** A direct scan of `logs/intraday_live_2026-12-18.log` confirms **`0` other `SIGNAL`, `entry_blocked`, or `entry_skipped` events** across all 13 watched symbols during PAYTM's entire hold (`12:20–13:01 IST`).
7. **Did an allocator consider alternatives?** **No.** `LiveTradingEngine` processes bar closes sequentially and has no cross-opportunity allocator.

### Corroboration: VEDL (`NSE_EQ|INE205A01025`, Order `261218143819923`, `14:38 IST`) `[PERSISTED/LOG]`
- Signal close `₹229.62`, `ATR(14) = 0.47`, `stop = ₹228.68` (`0.41%` stop distance).
- `size_position()` requested **`1,065` shares** (`₹244,545` implied notional = **`244.6%` of equity**).
- `validate_order()` silently clamped to **`108` shares** (`₹24,811.36` = **`24.82%` of equity**, `-89.9%` reduction).
- Stopped out 3 minutes later (`14:41 IST`) for **`−₹177.31` recorded (`−₹207.06` Upstox-fee-adjusted)**.
- **Systemic takeaway:** On 5-minute intraday bars with `1.0%` risk-per-trade and `2×ATR` stops, **every single entry hits the `25%` notional cap** (making effective intraday sizing purely a flat `25%` notional rule, regardless of ATR or conviction).
