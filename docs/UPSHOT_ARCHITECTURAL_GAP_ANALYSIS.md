# UPSHOT — Architectural Gap Analysis

**Comparison Baseline:** Existing repository state vs. Target Autonomous Multi-Horizon Trading Intelligence System (Sections 4–13)  
**Audit Date:** 2026-12-18  

---

## 1. Executive Comparison Summary

Upshot currently consists of **three disconnected subsystems**: (1) a legacy synchronous Intraday bot (`upshot live`), (2) a synchronous Swing CNC portfolio rebalancer (`upshot portfolio-live`), and (3) a non-trading shadow/research event network (`upshot shadow-run` / `agents/`). Transforming this codebase into an autonomous trading product does **not** require discarding `RiskManager`, `OrderManager`, `CostModel`, `AsyncEventBus`, or `LiveMarketDataHub`; it requires **unifying account state**, **eliminating silent risk/freshness bypasses**, **replacing disconnected heuristics with a Central Decision Engine**, **building living Position Intelligence**, and **wiring Loops A–J end-to-end across Intraday and Swing engines**.

---

## 2. Detailed Gap Analysis (13 Required Dimensions)

### 2.1 Missing Components
1. **Unified `AccountLedger` & `CapitalAllocator`:** No single shared ledger tracks total account cash, capital reserved for pending orders, Engine A (Intraday) allocations, Engine B (Swing) allocations, or cross-horizon opportunity cost.
2. **`CentralDecisionEngine` (Loop F):** No central coordinator combines MarketState, OpportunityCandidates, ResearchDossiers, ML forecasts, StrategyCompetition, Portfolio impact, Position theses, and Risk approval into executable decisions.
3. **`PositionIntelligenceAgent` (Loop H — Living Thesis Manager):** No component stores or monitors the living investment thesis for open positions (`HOLD / REDUCE / EXIT / ROTATE` based on thesis invalidation, expected-return decay, regime shifts, or better capital opportunities).
4. **Canonical Security Identity & Cross-Venue Resolver (`ISIN` Registry):** Only a static 77-entry dict `NSE_SYMBOL_TO_UPSTOX_TOKEN` (`strategies/portfolio/base.py:109`) exists for live trading; intraday uses `NSE_EQ|INE...` while swing uses `SYMBOL.NS`, causing reconciliation/sector mismatches. (Phase 3.11 `pit_universe.py` is research-only and unverified.)
5. **Intraday Intelligence Pipeline:** `OpportunityDiscoveryAgent`, `StockResearchAgent`, and `StrategyIntelligenceAgent` have no 1m/5m/15m intraday equivalent (e.g., VWAP/ORB/gap/volume-surge intraday scanner or microstructure timing).
6. **Live Predictive Service (`Loop D`):** Zero trained ML/statistical predictors exist (`PredictorProtocol` has no active implementation).
7. **Unified Performance Attribution & Learning Service (Loops I & J):** No live attribution compares Intraday vs. Swing net return on deployed capital, prediction calibration error, execution slippage drag, or controlled drift/adaptation alerts.

### 2.2 Duplicate & Overlapping Components
| Domain | Existing Duplicates / Overlaps | Conflict / Debt Created | Target Consolidation |
|---|---|---|---|
| **Agent Frameworks** | **Gen-1 Batch Agents** (`agents/orchestrator.py`, `market_intelligence.py`, `research_agent.py`, `risk_agent.py`, `evaluation_agent.py`, `repair_agent.py`, `memory.py`) vs. **Gen-2 Async Agents** (`agents/continuous_market_intel.py`, `opportunity_discovery.py`, `stock_research.py`, `strategy_intelligence.py`, `shadow_evaluator.py`) | Confusing overlapping class names; Gen-1 reads `.memory/promotion_registry.json`, Gen-2 uses `.memory/decisions.db`; neither drives live engines | Retire/archive Gen-1 synchronous repair loop or fold hypothesis promotion into **Loop J (`LearningAgent`)** backed by `SQLiteKnowledgeStore` |
| **Regime Detection** | 3 separate implementations: `RegimeDetector` + `MarketRegimeClassifier` (`strategies/regime.py`), `classify_macro_allocation()` (`strategies/portfolio/base.py`), `ContinuousMarketIntelligenceAgent` (`agents/continuous_market_intel.py`) | Intraday, Swing, and Intelligence loops disagree on what the current market regime is | **Loop B** maintains unified `MarketState` with distinct intraday + swing sub-states fed to both engines |
| **Strategy Registries & Selection** | `strategies/registry.py` (intraday), `strategies/portfolio/registry.py` (swing), `strategies/selector.py` (`AdaptiveSelectorStrategy`), `agents/strategy_intelligence.py` (`Loop D`) | `AdaptiveSelectorStrategy` is disconnected from `upshot live`; `Loop D` is shadow-only; `portfolio_runner.py` uses neither | Separate horizon-scoped registries (**Engine A** & **Engine B**), both registered under unified `StrategyIntelligence` |
| **Cost Models & Slippage** | `CostModel()` vs `CostModel.upstox_intraday()` vs `CostModel.upstox_delivery()` (`backtesting/costs.py`) + `agents/_quant_helpers.py:estimate_delivery_round_trip_cost()` | `upshot live` (`backend/cli.py:2499`) uses default `CostModel()` (0.03% brokerage, 0 IPFT) instead of `CostModel.upstox_intraday()` (0.1% brokerage + IPFT) | Mandatory single cost-estimation interface parameterized by `ProductType` (`INTRADAY` vs `DELIVERY`) |
| **State & Persistence Stores** | JSON files (`StateStore`, `OrderManager` journal, `PortfolioMetadataStore`, `PromotionRegistry`, `ModelRegistry`, `ExperimentStore`) + SQLite (`SQLiteKnowledgeStore`, `pit_research.db`) | Multi-writer JSON race conditions; crash/restart desync between state JSON, journal JSON, and metadata JSON | **Single SQLite WAL transactional state DB** for ledger, orders, reservations, theses, and intelligence logs |

### 2.3 Disconnected Components
- **`AsyncEventBus` & `IntelligenceRuntime` (`backend/runtime/`):** Operational only under `upshot intelligence-run` / `upshot shadow-run`, completely isolated from `upshot live` and `upshot portfolio-live`.
- **`UpstoxLiveProvider` & `UpstoxV3WebSocketConnector` (`backend/marketdata/upstox_live.py`):** Protobuf WebSocket v3 decoder exists (`upstox_v3_proto.py`), yet `upshot live` still defaults to `QuotePollingProvider` every 3s, and `shadow-run` leaves `live_provider=None`.
- **`AdaptiveSelectorStrategy` (`strategies/selector.py`):** Designed for regime-conditioned intraday strategy selection with `NO_TRADE` support, yet `upshot live` still forces one CLI `--strategy`.
- **`ModelRegistry` (`ml/registry.py`) & `FrozenProbabilityCalibrator` (`agents/calibration.py`):** Never queried by either live trading engine.

### 2.4 Conflicting Responsibilities & Capital Accounting Conflicts
- **Phantom Capital Double-Counting (₹200,000 vs ₹100,000):** `backend/cli.py:2468` initializes Intraday `LiveTradingEngine` with `starting_cash=100,000.0` in `.state/engine_state.json`; `backend/cli.py:1298` initializes Swing `Portfolio` with `init_cap=100,000.0` in `.state/portfolio_state.json`. Both engines believe they own 100% of account cash simultaneously.
- **Conflicting Order Intent on Same Stock:** Intraday (`NSE_EQ|INE090A01021`) and Swing (`ICICIBANK.NS`) can concurrently hold or trade the exact same underlying equity in opposite directions or breach combined single-stock / sector exposure limits without mutual visibility.
- **Missing Capital Reservation:** Neither engine reserves cash while orders are `PENDING` or `OPEN`; in async/concurrent execution, two simultaneous signals can overspend cash before fills settle.

### 2.5 Risk Bypasses & Safety Weaknesses
1. **Unrealized MTM Blind Spot (`risk/limits.py:166-192`):** `RiskLimitChecker._evaluate()` only inspects `daily_realized_pnl` and realized `equity` updated inside `register_trade_result()` on trade close. Open positions bleeding `-10%` intraday do **not** trip `RiskManager`'s `DAILY_LOSS` or `MAX_DRAWDOWN` circuit breakers until closed.
2. **Exit Risk Validation Asymmetry:** `LiveTradingEngine._close_position()` (`backend/engine/live_engine.py:590-615`) bypasses `RiskManager.validate_order(side="SELL")`, whereas `portfolio_runner.py:304` calls it.
3. **Permissive Planner/Runner Fallbacks:** `PortfolioRebalancePlanner.build_plan()` (`backend/engine/rebalance_planner.py:204-214`) and `execute_rebalance_plan()` (`backend/engine/portfolio_runner.py:503-513`) fabricate fallback `RiskManager` defaults (`40%` single position, `45%` sector, `98%` allocation, `25` positions) if omitted by a caller.
4. **CLI Zero-Cost Override:** `upshot live --zero-costs` (`backend/cli.py:2278,2499`) disables `CostModel` completely during paper runs, distorting strategy edge and realized P&L.
5. **Missing Pre-Trade Guardrails:** `RiskLimits` has no `max_order_notional`, no price-deviation / fat-finger collar vs. reference LTP / circuit limits, and `LiveTradingEngine` passes `data_timestamp=self._last_tick_time.get(token)` where Upstox quote polling timestamps were stamped locally (`datetime.now(UTC)`), neutralizing stale-data checks.

### 2.6 Broker Execution Weaknesses
- **Local Timestamp Masking:** `UpstoxClient.get_quote()` (`broker/upstox/client.py:439`) and `get_quotes()` (`lines 464-470`) ignore market feed timestamps and attach `datetime.now(UTC)`.
- **Incomplete Position Fetch:** `UpstoxClient.get_positions()` (`broker/upstox/client.py:404-411`) queries only `/portfolio/short-term-positions` (MIS/day positions), completely missing CNC delivery holdings (`/portfolio/long-term-holdings`).
- **Missing Broker Reconciliation in Swing Engine:** `portfolio_runner.py:575,992` only calls `reconcile_with_order_ledger()`, never `reconcile_with_broker()`.
- **No Tradebook / Execution Fill Query or Order WebSocket:** `UpstoxClient` omits `/order/trades/get-trades-for-order` and Upstox Portfolio Stream WebSocket, relying on synchronous polling loops with blocking `time.sleep()`.
- **Per-Call `OrderManager` Instantiation:** `portfolio_runner.py:517,984` constructs a new `OrderManager` per execution/poll tick, losing in-memory `_in_flight` locks across calls.
- **Unnormalized Token Reconciliation:** Intraday journals record `NSE_EQ|INE...`; Swing journals record `NSE_EQ|INE...` while `Portfolio` holds `SYMBOL.NS` (`resolve_nse_symbol` bridges them inside `portfolio_runner.py`, but any symbol outside the 77-entry dict fails silently or drifts).

### 2.7 Incorrect Dependencies & Event Bus Bugs
- **Blocking Sync I/O in Async Event Loop:** `LiveTradingEngine._enter_long()` / `_close_position()` execute synchronous `httpx` REST calls and `time.sleep` inside `on_tick()`, which runs inside `asyncio`'s event loop in `run_live()`.
- **Broken WAL Recovery Serialization (`backend/runtime/data_loop.py:149`):** `DataAcquisitionLoop.poll_once()` puts a Python `MarketObservationBundle` instance inside `EventEnvelope.payload["bundle"]`. `SQLiteKnowledgeStore._upsert_event()` serializes payloads with `json.dumps(..., default=str)`, turning `bundle` into `"<MarketObservationBundle ...>"`. On restart, `AsyncEventBus.recover_pending()` reloads the event, and `ContinuousMarketIntelligenceAgent.on_event()` silently drops it (`isinstance(bundle, MarketObservationBundle)` is `False`).
- **Tick Flood & Unawaited Tasks (`backend/runtime/data_loop.py:184-204`):** `_run_ws_stream()` uses fire-and-forget `loop.create_task()` and writes **every raw tick** to SQLite WAL (`MARKET_TICK_RECEIVED`), risking SQLite write contention and unbounded DB growth during active market hours.

### 2.8 Decision Coordination, Position Intelligence & ML Gaps
- **Hardcoded Economics in Swing Decisions:** `PortfolioRebalancePlanner._build_decision_record()` (`backend/engine/rebalance_planner.py:102,134,146`) hardcodes `expected_swing_gross_return_pct=2.5` for every LONG regardless of signal strength or regime, and sets `probability_positive=None`, `uncertainty_pct=None`, `ml_ensemble_active=False`.
- **Missing `TradeDecisionRecord` Fields:** Lacks `DecisionAction.EXIT` (`DecisionAction` only has `SELL` and `REDUCE`), lifecycle state transitions, `expected_adverse_move_pct`, `model_agreement`, `opportunity_rank`, `portfolio_correlation`, `capital_opportunity_cost`, linked `order_ids`, and realized `attribution_id`.
- **ML Integration Gap:** `ml/registry.py` exists on disk unused, `.memory/model_registry.json` does not exist, and `.venv` contains zero ML/statistical packages (`scikit-learn`, `lightgbm`, `scipy`, `statsmodels`, etc.).
