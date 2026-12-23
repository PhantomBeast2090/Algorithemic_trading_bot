# UPSHOT — Critical Issues & Safety Register

**Audit Date:** 2026-12-18  
**Policy:** Read-only audit — **Zero issues silently patched during this assignment.** Issues marked `[VERIFY]` are observed directly in source files and runtime artifacts on disk.  

**Severity Legend:**
- **P0 (Critical):** Financial, capital-accounting, risk-bypass, or execution safety defect that could cause unintended real-money loss, over-leverage, duplicate orders, or trapped positions.
- **P1 (Major):** Architectural or functional defect preventing autonomous multi-horizon intelligence, causal execution, or reliable crash recovery.
- **P2 (Important Gap):** Missing analytical, attribution, or telemetry capability required for profitability optimization.
- **P3 (Hygiene / Technical Debt):** Maintainability, test/repo hygiene, or unused stub debt.

---

## Mandatory Area Coverage Map (Section 14 Phase 6)
| Mandatory Inspection Area | Registered Issue IDs |
|---|---|
| 1. Account-wide capital coordination | `P0-001` |
| 2. Independent engine ledgers | `P0-001`, `P0-003` |
| 3. Order duplication | `P0-005`, `P0-007` |
| 4. Restart recovery | `P0-005`, `P1-002` |
| 5. Broker reconciliation | `P0-003`, `P0-006` |
| 6. Risk bypasses | `P0-004`, `P0-002` |
| 7. Stale market data | `P0-002`, `P1-005` |
| 8. Position monitoring | `P1-004`, `P0-004` |
| 9. Incorrect P&L | `P0-006`, `P0-004`, `P1-009` |
| 10. Simulated vs. actual fills | `P0-006`, `P0-003` |
| 11. Concurrent agent conflicts | `P1-001`, `P1-003`, `P1-007` |

---

## P0 — Critical Safety, Financial & Execution Failures

### `P0-001` — Dual Siloed Engine Ledgers & Capital Double-Counting
- **Severity:** `P0`
- **Location:** `backend/engine/state_store.py:16`, `backend/engine/portfolio_runner.py:62-64`, `backend/cli.py:1296,2468`, `.state/engine_state.json`, `.state/portfolio_state.json`
- **Observed Mechanism:** Intraday (`upshot live`) loads `.state/engine_state.json` (`starting_cash=100,000.0, cash=99,796.06`) while Swing (`upshot portfolio-live`) loads `.state/portfolio_state.json` (`starting_cash=100,000.0, cash=46,434.82, open_positions=6`). Each constructs an isolated `Portfolio` and isolated `RiskManager` instance with zero knowledge of the other's cash, open positions, or sector exposure.
- **Financial / Safety Impact:** Two engines concurrently running on one broker account create **₹200,000 of phantom buying power** on a ₹100,000 account, risking margin rejection or unintended 2x leverage, double concentration on identical stocks/sectors, and simultaneous opposing BUY/SELL trades.
- **Remediation:** Stage 1 (`UnifiedAccountStore` SQLite WAL ledger + `CapitalReservation` table + single `RiskAuthority`).

### `P0-002` — Stale Market Data Checks Masked by Local Wall-Clock Timestamps
- **Severity:** `P0`
- **Location:** `broker/upstox/client.py:439,464-470`, `backend/marketdata/hub.py:373-376`, `risk/manager.py:187-192`
- **Observed Mechanism:** `UpstoxClient.get_quote()` and `get_quotes()` assign `timestamp=datetime.now(UTC)` to `/market-quote/ltp` quotes instead of parsing Upstox's exchange last-traded timestamp (`ltt` / feed timestamp). Downstream `LiveMarketDataHub.fetch_quote_batch()` computes `age_sec = (now_utc - ts).total_seconds()`, which evaluates to `~0.05s` even if the underlying Upstox price is hours old (or frozen in Sandbox/illiquid scrip).
- **Financial / Safety Impact:** Completely defeats `RiskLimits.max_data_age_seconds` (`STALE_DATA` halt) and `LiveMarketDataHub` freshness gates (`max_age_seconds=120.0`), allowing orders against frozen or stale quotes.
- **Remediation:** Stage 2 (switch to `/market-quote/quotes` parsing exchange `last_trade_time` / `ltt` + protobuf `ltt`, treating missing/zero exchange `ltt` outside open hours or stale beyond threshold as non-fresh).

### `P0-003` — Incomplete Broker Reconciliation (CNC Blind Spot + Unnormalized Keys + Unused Broker Check)
- **Severity:** `P0`
- **Location:** `broker/upstox/client.py:404-411`, `backend/engine/portfolio_runner.py:575,992`, `backend/engine/live_engine.py:871-885`
- **Observed Mechanism:**
  1. `UpstoxClient.get_positions()` calls only `/portfolio/short-term-positions` (MIS/intraday/BTST day positions) and never fetches `/portfolio/long-term-holdings` (T+1/CNC delivery holdings).
  2. `portfolio_runner.py` only invokes `reconcile_with_order_ledger()`, never `reconcile_with_broker()` (and CLI live loop runs with `reconcile_with_broker=False` by default in `backend/config.py:77`).
  3. Intraday stores `NSE_EQ|INE...` keys while Swing stores `SYMBOL.NS` keys, requiring ad-hoc normalizers.
- **Financial / Safety Impact:** Silent drift between actual broker CNC holdings / Sandbox positions and internal SQLite/JSON state goes undetected during live sessions.
- **Remediation:** Stage 1 (`InstrumentRegistry` canonical `ISIN` key) & Stage 2 (`UpstoxClient.get_holdings()` + unified `reconcile_with_broker()`).

### `P0-004` — Unrealized MTM Drawdown Blind Spot & Risk Bypass Surfaces
- **Severity:** `P0`
- **Location:** `risk/limits.py:90-110,166-192`, `backend/engine/live_engine.py:590-615`, `backend/engine/portfolio_runner.py:503-513`, `backend/engine/rebalance_planner.py:204-214`, `backend/cli.py:2278,2499`
- **Observed Mechanism:**
  1. `RiskLimitChecker._evaluate()` checks `daily_realized_pnl` and realized `state.equity` **only inside `register_trade_result()` when a trade closes**. Open positions losing `-10%` MTM never trip `RiskManager`'s `DAILY_LOSS` (`3%`) or `MAX_DRAWDOWN` (`10%`) halts. (`portfolio_runner.py` has a separate `15%` monitor exit, but `RiskManager` itself stays green!)
  2. `LiveTradingEngine._close_position()` does **not** call `self._risk.validate_order(side="SELL", ...)`, bypassing uniform order-size clamping (`max_order_quantity`).
  3. `PortfolioRebalancePlanner.build_plan()` and `execute_rebalance_plan()` synthesize permissive fallback `RiskLimits(max_position_exposure_pct=40, max_sector_exposure_pct=45, max_capital_allocation_pct=98, max_open_positions=25)` when `risk_manager=None` is passed.
  4. `upshot live --zero-costs` passes `cost_model=None`, disabling transaction cost tracking in live paper runs.
  5. `RiskLimits` lacks `max_order_notional` and fat-finger price-deviation collar checks.
- **Financial / Safety Impact:** Allows continued buying while open positions bleed past daily loss limits, permits silent overly permissive defaults if a caller omits `RiskManager`, and risks fat-finger/oversized orders.
- **Remediation:** Stage 1 (`RiskAuthority` live MTM equity check, mandatory injected `RiskAuthority`, removal of `--zero-costs` in trading modes, `max_order_notional` & price collar).

### `P0-005` — Non-Transactional JSON State, Per-Call `OrderManager`, & Missing `.state/portfolio_meta.json` Restart Trap
- **Severity:** `P0`
- **Location:** `backend/engine/state_store.py:23-27`, `backend/engine/order_manager.py:288-296`, `backend/engine/portfolio_runner.py:517,583-608,984`, `.state/`
- **Observed Mechanism:**
  1. `StateStore`, `OrderManager`, and `PortfolioMetadataStore` persist state via separate JSON files using fixed `.tmp` sibling names (`f".{name}.tmp"`) without cross-process locking (`fcntl`) or multi-entity atomicity (`Portfolio` + `OrderJournal` + `Metadata` can diverge mid-crash).
  2. `portfolio_runner.py` (`execute_rebalance_plan` line 517 & `monitor_portfolio_session` line 984) instantiates a new `OrderManager` per call, losing `_in_flight` order locks if concurrent threads/processes run.
  3. Disk verification shows `.state/portfolio_state.json` has 6 open CNC positions (`Dec 17`), **yet `.state/portfolio_meta.json` does NOT exist**. On the next `upshot portfolio-live` invocation, `compute_effective_eval_bar_index(None, ...)` (`portfolio_runner.py:142`) returns `0`, triggering an unintended immediate rebalance!
- **Financial / Safety Impact:** Crash mid-fill or restart on Dec 18 risks duplicate rebalancing, orphaned protective stops, or partial-write corruption.
- **Remediation:** Stage 1 (single transactional SQLite WAL `UnifiedAccountStore` + Dec 17 metadata backfill migration) & Stage 2 (singleton `ExecutionService`).

### `P0-006` — Broker Fill Truth Gaps & Sandbox `average_price=0.0` Handling
- **Severity:** `P0`
- **Location:** `.state/order_journal.json`, `.state/portfolio_order_journal.json`, `broker/upstox/client.py:331-360`, `backend/engine/order_manager.py:572-655`
- **Observed Mechanism:** All 4 Intraday orders (`Dec 16`, legacy `fill_source='None'`) and all 6 Swing orders (`Dec 17`, `fill_source='simulated'`) have `broker_average_price=0.0` because Upstox Sandbox leaves orders `"open pending"` without exchange fill prices. Phase 1 fixes (`InvalidExecutionPriceError` when `allow_simulated_fills=False`, explicit `FillSource.SIMULATED`) now guard against silent fallback, **however** `UpstoxClient` still lacks `/order/trades/get-trades-for-order` to inspect real multi-fill VWAP/partial executions and lacks order-update WebSocket support.
- **Financial / Safety Impact:** In real-capital transition (`UPSTOX_SANDBOX=False`), relying solely on 2–3 synchronous `0.2s` polls on `/order/details` without tradebook verification or Order WebSocket increases `OrderAmbiguousError` / untracked partial-fill risk.
- **Remediation:** Stage 2 (`get_trades_for_order()` + async `ExecutionService` + Portfolio WebSocket stream).

### `P0-007` — Missing Pre-Execution Capital Reservation Locking
- **Severity:** `P0`
- **Location:** `backend/engine/live_engine.py:441-460`, `backend/engine/rebalance_planner.py:389-460`
- **Observed Mechanism:** Cash affordability is checked locally at planning/candle time (`cash // ref_entry`) without reserving cash in a shared store before async/concurrent order submission.
- **Financial / Safety Impact:** Under concurrent multi-strategy or multi-horizon signals, two BUYs simultaneously read the same free `cash` and overspend account cash/margin.
- **Remediation:** Stage 1 (`capital_reservations` ACID locking inside `UnifiedAccountStore`).

---

## P1 — Major Functional & Architectural Defects

### `P1-001` — Complete Disconnect of Intelligence Network (Loops A–D) from Live Engines
- **Severity:** `P1`
- **Location:** `backend/cli.py:1679` (`shadow_run`) vs `backend/cli.py:1198,2210` (`portfolio_live`, `live`)
- **Details:** `ContinuousMarketIntelligenceAgent`, `OpportunityDiscoveryAgent`, `StockResearchAgent`, and `StrategyIntelligenceAgent` run only in non-trading `shadow-run` (and `.memory/decisions.db` doesn't even exist on disk). Both live engines ignore `MarketState`, research dossiers, and competition challenges.
- **Remediation:** Stages 3–5.

### `P1-002` — `AsyncEventBus` WAL Replay Deserialization Bug & Tick Write Storm
- **Severity:** `P1`
- **Location:** `backend/runtime/data_loop.py:149,184-204`, `database/store.py:301`, `agents/continuous_market_intel.py:110-112`
- **Details:** `DataAcquisitionLoop.poll_once()` stores a live Python `MarketObservationBundle` inside `payload["bundle"]`; `SQLiteKnowledgeStore` stringifies it via `json.dumps(..., default=str)`, breaking crash-recovery replay in `Loop B`. Meanwhile `_run_ws_stream()` fires unawaited `loop.create_task()` and writes every raw tick to SQLite WAL (`MARKET_TICK_RECEIVED`), risking lock contention/DB bloat.
- **Remediation:** Stage 3.

### `P1-003` — Missing Central Decision Engine & Incomplete `TradeDecisionRecord`
- **Severity:** `P1`
- **Location:** `agents/contracts.py:15-175`, `backend/engine/rebalance_planner.py:102,134,146`
- **Details:** No `CentralDecisionEngine` arbitrates multi-horizon signals or capital opportunity cost. `DecisionAction` omits `EXIT`; `TradeDecisionRecord` omits lifecycle transitions, `expected_adverse_move_pct`, model agreement, portfolio correlation, and order/attribution linkage; Swing planner hardcodes `expected_swing_gross_return_pct=2.5` and `ml_ensemble_active=False`.
- **Remediation:** Stage 4.

### `P1-004` — Absence of Living Position Intelligence (`PositionThesis`)
- **Severity:** `P1`
- **Location:** `backend/engine/portfolio_runner.py:759-1042`, `backend/engine/live_engine.py:267-306`
- **Details:** Both engines perform mechanical price-stop / MTM monitoring only. Neither maintains an investment thesis (`original hypothesis`, `regime compatibility`, `expected net return decay`, `opportunity cost vs better candidates`, `HOLD/REDUCE/EXIT/ROTATE`).
- **Remediation:** Stage 4.

### `P1-005` — Intraday Engine Structural Limitations & Misconfigured Cost Schedule
- **Severity:** `P1`
- **Location:** `backend/cli.py:2223,2470,2499`, `backend/engine/live_engine.py:207,459`
- **Details:** `upshot live` locks a single static strategy & watchlist, defaults to REST polling (`QuotePollingProvider`) instead of wired `UpstoxLiveProvider` (WSS v3), performs blocking sync HTTP/sleep inside `asyncio` callbacks, leaves `AdaptiveSelectorStrategy` (`strategies/selector.py`) unused, and passes `CostModel()` (`0.03%` brokerage, `0` IPFT) instead of `CostModel.upstox_intraday()` (`0.1%` brokerage cap ₹20 + IPFT).
- **Remediation:** Stages 1, 3, 5.

### `P1-006` — Swing Engine Rigid Cadence, Non-PIT Live Universe & Unverified Alpha
- **Severity:** `P1`
- **Location:** `strategies/portfolio/{regime_allocator,base}.py`
- **Details:** Locked to static 21-day cadence (`eval_bar_index % 21 == 0`), 4-label macro regime switch, and survivorship-biased 47-stock `NIFTY50_UNIVERSE` whose momentum edge failed Phase 3.10 PIT validation; no corporate-action/earnings blackout guard.
- **Remediation:** Stage 5.

### `P1-007` — Duplicate Agent Generations & Regime Classifiers
- **Severity:** `P1`
- **Location:** `agents/{orchestrator,market_intelligence,research_agent,risk_agent,evaluation_agent,repair_agent,memory}.py` vs `agents/{continuous_market_intel,opportunity_discovery,stock_research,strategy_intelligence}.py`
- **Details:** Gen-1 batch agents and Gen-2 async agents duplicate responsibilities with incompatible schemas and stores (`promotion_registry.json` vs `decisions.db`), alongside 3 independent regime classifiers.
- **Remediation:** Stage 5 consolidation.

### `P1-008` — Zero Installed ML Stack & Historical Intraday/Event Data Deficits
- **Severity:** `P1`
- **Location:** `pyproject.toml`, `.venv`, `ml/registry.py`, `backend/marketdata/`
- **Details:** Zero ML/stats libraries installed (`scikit-learn`, `lightgbm`, `scipy`, `statsmodels`, `hmmlearn`, `arch` missing); `.memory/model_registry.json` absent; `UpstoxClient` has no multi-day historical candle endpoint (`get_historical_candles`); zero India VIX, bid/ask L2, fundamentals, or NSE earnings event feeds.
- **Remediation:** Stages 2, 3, 6.

---

## P2 & P3 — Attribution, Telemetry & Repository Hygiene Issues

### `P2-001` — Fragmented Live Performance & Decision-Quality Attribution
- **Location:** `backend/engine/monitoring.py`, `agents/shadow_evaluator.py`, `backtesting/metrics.py`
- **Impact:** Cannot decompose live/paper P&L across Intraday vs. Swing, strategy vs. strategy, prediction error vs. timing vs. execution slippage vs. fee drag. **Remediation:** Stage 7.

### `P2-002` — Dashboard Lacks Unified Account, Reservation & Thesis Visibility
- **Location:** `backend/dashboard/server.py`, `dashboard/`
- **Impact:** Operator cannot inspect consolidated MIS + CNC cash/reservations or active `PositionThesis` invalidations in one screen. **Remediation:** Stage 7.

### `P3-001` — Large Uncommitted Working Tree & Unverified Phase 3.11 Research Code
- **Location:** `git status -s` (13 modified tracked files + ~70 untracked files including `agents/alpha_research/pit_{provenance,universe,audit}.py` & `tests/test_phase3_11_pit_universe.py`)
- **Impact:** High risk of regressions or lost context across iterations until cleanly committed/verified. **Remediation:** Stage 0.

### `P3-002` — Unused Postgres/Redis Config & Compose Scaffolding
- **Location:** `pyproject.toml:21-22`, `backend/config.py:28-55`, `docker-compose.yml`
- **Impact:** Minor dependency weight (`psycopg`, `redis`) configured in Settings despite SQLite WAL + in-memory asyncio architecture. Keep optional/untouched until scale requires out-of-process state. **Remediation:** Stage 5/7 cleanup review.
