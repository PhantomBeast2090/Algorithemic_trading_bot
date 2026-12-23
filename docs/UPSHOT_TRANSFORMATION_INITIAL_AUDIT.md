# UPSHOT — Repository-Wide Transformation Initial Audit & Capability Verification

**Audit Date:** 2026-12-18  
**Scope:** Read-only repository-wide architectural discovery (Phase 0) and verified capability matrix (Phase 1)  
**Product Target:** Autonomous multi-horizon (Intraday + Swing) quantitative trading intelligence system on NSE via Upstox (`UPSTOX_SANDBOX=True`)  
**Environment:** Python `>=3.11`, local macOS (Apple Silicon / CPU-first ~8 GB RAM constraint), `.venv`  

> **Integrity Notice:** Every claim below is verified directly against source files, disk artifacts, and installed package metadata inspected during this audit. Capabilities documented in historical reports but not wired into live execution or lacking runtime/install prerequisites are classified explicitly as `DISCONNECTED`, `PARTIALLY_IMPLEMENTED`, `IMPLEMENTED_BUT_UNVERIFIED`, `DEFECTIVE`, or `MISSING`.

---

## 1. Phase 0 — Repository Discovery

### 1.1 Top-Level Repository Footprint
| Directory / File | `.py` Count | Role in Repository | Git Status Summary |
|---|---:|---|---|
| `backend/` | 30 | CLI (`cli.py`), Pydantic config (`config.py`), intraday & swing engines (`engine/`), data hub & feeds (`marketdata/`), async runtime (`runtime/`), read-only HTTP dashboard (`dashboard/`) | Modified + untracked additions |
| `agents/` | 38 | Gen-1 batch adaptation agents (`orchestrator.py`, etc.), Gen-2 event-driven intelligence agents (Loops B–D, Research, Shadow), Phase 3.7–3.11 alpha/PIT research (`alpha_research/`) | Mostly untracked (Phases 2–3.11) |
| `strategies/` | 21 | Intraday per-instrument & pairs strategies, `MarketRegimeClassifier`, `StrategySelector`, and Swing `portfolio/` sleeve strategies | Modified (`portfolio/`) |
| `risk/` | 6 | `RiskManager`, `RiskLimitChecker`/`RiskLimits`, `KillSwitch`, `sizing.py`, `LiveApprovalManager` (`readiness.py`) | Modified (`manager.py`) |
| `broker/` | 8 | `Broker` / `OrderBookBroker` protocols, `UpstoxClient`, `UpstoxAuth`, `TokenStore`, typed `Order`/`FillSource` models | Tracked |
| `backtesting/` | 13 | Intraday backtester, multi-symbol & pairs engines, `portfolio_engine.py`, `CostModel`, NSE session rules, walk-forward/Monte Carlo, experiment store | Tracked |
| `database/` | 2 | `SQLiteKnowledgeStore` (WAL-mode persistence for decisions, events, `MarketState`, dossiers, competitions, shadow outcomes) | Untracked `store.py` |
| `ml/` | 2 | `ModelRegistry` (`registry.py`) JSON metadata catalog (zero ML models or training code) | Untracked `registry.py` |
| `tests/` | 62 | Unit, integration, Phase 1–3.11 test suites (`pytest.ini_options` runs with coverage) | 12+ untracked phase test files |
| `docs/` | 0 | 64 existing Phase 1–3.11 reports/audits (plus the 7 audit/blueprint docs created in this assignment) | Mixed tracked & untracked |
| `.state/` | 0 | Runtime JSON state & journals (`engine_state.json`, `order_journal.json`, `portfolio_state.json`, `portfolio_order_journal.json`) + `pit_research.db` | Runtime data (preserved untouched) |
| `.memory/` | 0 | `promotion_registry.json` (6,453 B). Note: `.memory/decisions.db` and `.memory/model_registry.json` do NOT exist on disk | Runtime data (preserved untouched) |
| `.reports/` | 0 | Live audit JSONL (`audit_2026-12-16.jsonl`), live CNC snapshot (`portfolio_live_2026-12-17.json`), Phase 3.5–3.10 frozen JSON datasets | Historical evidence (untouched) |
| `pyproject.toml`, `Makefile`, `Dockerfile`, `docker-compose.yml` | 0 | Build, strict `mypy`/`ruff`/`pytest` config, optional Postgres/Redis compose stubs | Tracked |

### 1.2 Application Entry Points & Three Siloed Execution Paths
Package entry point is `upshot = "backend.cli:app"` (`pyproject.toml:40`) exposing **26 Typer commands** in `backend/cli.py`. Structurally, the codebase operates as **three disconnected runtime paths** plus offline research commands:

1. **Intraday Execution Path (`upshot live`, `backend/cli.py:2210`)**
   - Data feed: `QuotePollingProvider` (`backend/marketdata/quote_poller.py`) calling `UpstoxClient.get_quotes()`.
   - Loop: `run_live()` (`backend/engine/runner.py`) feeding `LiveTradingEngine.on_tick()` (`backend/engine/live_engine.py`).
   - Strategy: Single static per-instrument strategy (`create_per_instrument_strategy(strategy, profile)`). Does NOT use `AdaptiveSelectorStrategy`, `LiveMarketDataHub`, `AsyncEventBus`, or any `agents/` intelligence.
   - Ledger & Journal: `.state/engine_state.json` (`StateStore`) and `.state/order_journal.json` (`OrderManager`), `ProductType.INTRADAY` (`I`), `CostModel()` (not `CostModel.upstox_intraday()`).
   - Latest disk state: `starting_cash=100,000.0`, `cash=99,796.06`, `realized_pnl=-203.94`, `positions=0`, 4 orders (`broker_average_price=0.0`, legacy `fill_source='None'`).

2. **Swing CNC Execution Path (`upshot portfolio-live`, `backend/cli.py:1198`)**
   - Data feed: `_load_portfolio_data()` (2y daily OHLCV via Yahoo Finance) + one-shot `fetch_validated_live_quotes()` (`LiveMarketDataHub`) + synchronous 60s MTM loop `monitor_portfolio_session()` (`backend/engine/portfolio_runner.py`).
   - Strategy: `RegimeAdaptivePortfolioStrategy` (`strategies/portfolio/regime_allocator.py`) blending `VolScaledMomentumStrategy`, `PortfolioBreakoutStrategy`, and `GOLDBEES.NS` safe haven via `classify_macro_allocation()`.
   - Planner & Executor: `PortfolioRebalancePlanner.build_plan()` (`backend/engine/rebalance_planner.py`) → `execute_rebalance_plan()` (`backend/engine/portfolio_runner.py`).
   - Ledger, Journal & Metadata: `.state/portfolio_state.json`, `.state/portfolio_order_journal.json`, `.state/portfolio_meta.json`, `ProductType.DELIVERY` (`D`), `CostModel.upstox_delivery()`.
   - Latest disk state: `starting_cash=100,000.0`, `cash=46,434.82`, `realized_pnl=0.0`, `positions=6` (`KOTAKBANK.NS`, `SBIN.NS`, `EICHERMOT.NS`, `TITAN.NS`, `ICICIBANK.NS`, `TECHM.NS`), 6 orders (`fill_source='simulated'`, `broker_average_price=0.0`). `.state/portfolio_meta.json` is absent on disk.

3. **Non-Trading Intelligence & Shadow Runtime (`upshot intelligence-run` & `upshot shadow-run`, `backend/cli.py:1679`)**
   - Runtime: `IntelligenceRuntime` (`backend/runtime/coordinator.py`) + `AsyncEventBus` (`backend/runtime/bus.py`) backed by `SQLiteKnowledgeStore(".memory/decisions.db")` (`database/store.py`).
   - Agents: `DataAcquisitionLoop` (`Loop A`) → `ContinuousMarketIntelligenceAgent` (`Loop B`) → `OpportunityDiscoveryAgent` (`Loop C`) → `StockResearchAgent` → `StrategyIntelligenceAgent` (`Loop D`) → `ShadowOutcomeEvaluator`.
   - Trading connection: **Zero.** Submits zero orders and is never subscribed to by `live` or `portfolio-live`. Moreover, `.memory/decisions.db` does not exist on disk, indicating no active live shadow persistence has occurred on disk in this workspace.

4. **Gen-1 Batch Agents (`agents/orchestrator.py`, etc. — Disconnected)**
   - `OrchestratorAgent`, `MarketIntelligenceAgent`, `ResearchAgent`, `RiskAgent`, `EvaluationAgent`, `RepairAgent`, `MemoryAgent`, `PromotionRegistry`, `LLMProvider` form an older synchronous backtest-repair cycle. `PromotionRegistry` has `.memory/promotion_registry.json` on disk, but the loop is disconnected from `AsyncEventBus` and live trading.

5. **Read-Only Dashboard (`upshot dashboard`, `backend/dashboard/server.py`)**
   - Serves 12 read-only `/api/*` JSON routes (`/api/health`, `/api/overview`, `/api/charts`, `/api/intelligence`, `/api/opportunities`, `/api/validation`, `/api/validation/phase36`, `/api/research/phase37`..`311`). Strictly read-only.

6. **Alpha Research & Uncommitted Phase 3.11 Modules (`agents/alpha_research/`)**
   - Phases 3.7–3.10 research outputs exist in `.reports/phase3_{7..10}_*.json`.
   - Partial uncommitted Phase 3.11 files (`pit_provenance.py`, `pit_universe.py`, `pit_audit.py`, `tests/test_phase3_11_pit_universe.py`, `docs/PHASE_3_11_INITIAL_AUDIT.md`) exist in working tree and are **UNVERIFIED**.

### 1.3 Installed Python Environment vs. `pyproject.toml`
Verified directly via `.venv/bin/python`:
- **Installed Core:** `numpy==2.4.6`, `pandas==3.0.3`, `yfinance==1.5.1`, `httpx==0.28.1`, `websockets==16.1`, `protobuf==7.35.1`, `pydantic==2.13.4`, `sqlalchemy==2.0.51`, `typer==0.26.8`, `pytest==9.1.1`, `ruff==0.15.21`, `mypy==2.2.0`.
- **Missing ML & Statistical Stack:** `scikit-learn`, `scipy`, `lightgbm`, `xgboost`, `catboost`, `statsmodels`, `arch`, `hmmlearn`, `torch`, `chronos-forecasting` are **ALL NOT INSTALLED**.
- **Config Status:** `get_settings()` confirms `UPSTOX_SANDBOX=True`, `initial_capital=100000.0`, and `PostgresSettings` / `RedisSettings` present in `backend/config.py` without active DB/Redis services required by current runtime.

---

## 2. Phase 1 — Existing Capability Verification Matrix

Classification vocabulary:
- `IMPLEMENTED_AND_VERIFIED`: Implemented in source, wired into active path, verified in code/tests/artifacts.
- `IMPLEMENTED_BUT_UNVERIFIED`: Implemented in code, but lacks live execution verification or post-edit test confirmation.
- `PARTIALLY_IMPLEMENTED`: Core scaffolding exists, but critical functional requirements are incomplete.
- `DISCONNECTED`: Exists in repository (often tested in isolation), but not wired into live intraday or swing trading engines.
- `MISSING`: Not present in codebase.
- `DEFECTIVE`: Implemented in active path, but contains safety, correctness, or architectural bugs.

| # | Required Capability | Classification | Source Files & Symbols | Current Data Flow | Test / Runtime Evidence | Key Limitations / Findings |
|---|---|---|---|---|---|---|
| 1 | **Event-Driven Runtime & Persistent Bus** | `PARTIALLY_IMPLEMENTED` | `backend/runtime/bus.py` (`AsyncEventBus`), `coordinator.py` (`IntelligenceRuntime`), `events.py` (`EventType`, `EventPriority`), `database/store.py` (`SQLiteKnowledgeStore`) | `Loop A` -> `AsyncEventBus` -> `PriorityQueue` + SQLite `event_log` -> subscribers | Covered by `tests/test_phase2_intelligence.py`; **no `.memory/decisions.db` on disk** | Unserializable Python object `MarketObservationBundle` stored via `default=str` breaks replay recovery; `_run_ws_stream` triggers per-tick WAL writes & unawaited `create_task` |
| 2 | **Market Data Hub & Live Quotes** | `DEFECTIVE` | `backend/marketdata/hub.py` (`LiveMarketDataHub`), `broker/upstox/client.py` (`get_quote`, `get_quotes`), `quote_poller.py` (`QuotePollingProvider`) | `UpstoxClient.get_quotes()` -> `LiveMarketDataHub.fetch_quote_batch()` -> freshness check | Used in `portfolio_live` & `shadow_run`; unit-tested with fakes | `UpstoxClient.get_quote(s)` stamps `datetime.now(UTC)` instead of exchange `ltt`, defeating stale-quote detection; no bid/ask/L2 or Upstox multi-day history |
| 3 | **WebSocket v3 Streaming** | `DISCONNECTED` | `backend/marketdata/upstox_live.py` (`UpstoxV3WebSocketConnector`, `UpstoxLiveProvider`), `upstox_v3_proto.py` (`decode_feed_response`) | Protobuf `FeedResponse` -> `Tick` async iterator | Tested with injected mock connectors in `tests/`; **not used by `upshot live` or `portfolio-live`** | `upshot live` still hardcodes REST `QuotePollingProvider`; `DataAcquisitionLoop._run_ws_stream` requires explicit `live_provider` & `ws_tokens` (none passed in CLI) |
| 4 | **Market Intelligence & Evolving `MarketState`** | `DISCONNECTED` | `agents/continuous_market_intel.py` (`ContinuousMarketIntelligenceAgent`), `agents/market_state.py` (`MarketState`), `strategies/regime.py` | Loop A snapshot -> Loop B -> `MarketState` snapshot + delta events | Unit-tested in Phase 2 suite; **not consumed by trading engines** | Swing engine still uses static 4-label `classify_macro_allocation()`; intraday `upshot live` does not subscribe to `MarketState`; heuristic soft-scores, not HMM |
| 5 | **Opportunity Intelligence (Discovery & Research)** | `DISCONNECTED` | `agents/opportunity_discovery.py` (`OpportunityDiscoveryAgent`), `agents/stock_research.py` (`StockResearchAgent`), `agents/opportunity_contracts.py` | `MARKET_OBSERVATION_UPDATED` -> Loop C -> `StockResearchAgent` -> `StockResearchDossier` | Phase 3 / 3.5 / 3.6 shadow tests; **swing-only universe** | No intraday 1m/5m scanner; no live trading hook; Phase 3.5–3.10 research showed heuristic rules lack PIT edge |
| 6 | **Strategy Intelligence & Competition** | `DISCONNECTED` | `agents/strategy_intelligence.py` (`StrategyIntelligenceAgent`), `agents/structural_policy.py`, `strategies/selector.py` (`AdaptiveSelectorStrategy`) | Dossier -> 5 strategy hypotheses -> challenges -> competition result | Phase 3 / 3.6 shadow validation | Disconnected from both `live` and `portfolio-live`; 5 shadow hypotheses hardcoded for ~20d swing; `AdaptiveSelectorStrategy` unused by `upshot live` |
| 7 | **Predictive ML Ensemble & Calibration** | `MISSING` | `ml/registry.py` (`ModelRegistry`, `ModelSpec`), `agents/calibration.py` (`FrozenProbabilityCalibrator`), `agents/opportunity_contracts.py` (`PredictorProtocol`) | Only `PredictorProtocol` & metadata JSON class exist | `.memory/model_registry.json` does not exist; **0 ML libs in `.venv`** | No LightGBM/XGBoost/sklearn/HMM/GARCH/TSFM installed or implemented; `rebalance_planner.py` hardcodes `ml_ensemble_active=False` |
| 8 | **Central Decision Engine & `TradeDecisionRecord`** | `PARTIALLY_IMPLEMENTED` | `agents/contracts.py` (`TradeDecisionRecord`, `DecisionAction`), `backend/engine/rebalance_planner.py` | `PortfolioRebalancePlanner` emits records (25 fields); `Loop D` emits shadow records | Tested in Phase 1 & Phase 3 suites | No central coordinator fusing Market + Opportunity + Predictive + Strategy + Portfolio + Position + Risk; lacks `EXIT` action, `expected_adverse_move_pct`, model agreement, portfolio correlation, lifecycle state machine |
| 9 | **Portfolio & Capital Management (Unified)** | `DEFECTIVE` | `backend/engine/portfolio.py` (`Portfolio`), `state_store.py`, `rebalance_planner.py`, `portfolio_runner.py` | Intraday uses `.state/engine_state.json`; Swing uses `.state/portfolio_state.json` | Both JSON state files exist separately on disk | **No unified ledger/allocator.** Intraday & Swing double-count ₹100k cash, ignore each other's positions/sector exposure, and lack capital reservation & opportunity-cost optimization |
| 10 | **Position Intelligence (Living Thesis)** | `MISSING` | `backend/engine/portfolio_runner.py` (`monitor_portfolio_session`), `live_engine.py` (`_check_stop`, trailing ATR stop) | Intraday: ATR trailing stop + 15:15 square-off. Swing: 8% trailing stop + 15% DD + crash check | MTM monitor ran Dec 17 (`portfolio_live_2026-12-17.json`) | Pure price-stop/MTM monitoring only; no persistent `PositionThesis`, no expected-return decay check, no HOLD/REDUCE/EXIT/ROTATE reassessment, no opportunity-cost rotation |
| 11 | **Engine A — Intraday Execution Engine** | `PARTIALLY_IMPLEMENTED` | `backend/engine/live_engine.py` (`LiveTradingEngine`), `runner.py` (`run_live`), `strategies/{orb,vwap,rsi,donchian,ema,sma,vol_vol,pairs}` | Poll ticks -> `CandleAggregator` -> 1 fixed `Strategy` -> `RiskManager` -> `OrderManager` | Tested in `tests/`; Dec 16 sandbox run recorded (`-₹203.94` net) | Single static strategy & watchlist per process; `cli.py:2499` passes `CostModel()` instead of `CostModel.upstox_intraday()`; `_close_position()` skips `validate_order("SELL")` |
| 12 | **Engine B — Swing Execution Engine** | `PARTIALLY_IMPLEMENTED` | `backend/engine/portfolio_runner.py`, `rebalance_planner.py`, `strategies/portfolio/{regime_allocator,vol_scaled_momentum,trend_breakout}.py` | Daily alignment -> 21d rebalance check -> `PortfolioRebalancePlanner` -> `OrderManager` (CNC) -> MTM loop | Tested in `tests/test_portfolio_runner.py`; Dec 17 sandbox run recorded (6 holdings) | Static 21d cadence; survivorship-biased `NIFTY50_UNIVERSE` (momentum edge collapsed in Phase 3.10 PIT test); missing `.state/portfolio_meta.json` causes restart rebalance risk |
| 13 | **Execution & Broker Integration (Upstox)** | `DEFECTIVE` | `broker/upstox/client.py` (`UpstoxClient`), `auth.py`, `backend/engine/order_manager.py` (`OrderManager`), `reconciler.py` (`PositionReconciler`) | `OrderManager` -> `UpstoxClient.place_order()` -> idempotent journal + `FillSource` provenance | Unit tests + Dec 16/17 journals confirm sandbox `average_price=0.0` | `get_positions()` omits CNC `/portfolio/long-term-holdings`; lacks tradebook endpoint `/order/trades/get-trades-for-order`, multi-day history endpoint, Portfolio WS; `portfolio_runner.py` never calls `reconcile_with_broker()` |
| 14 | **Independent Risk Authority & Safeguards** | `PARTIALLY_IMPLEMENTED` | `risk/manager.py` (`RiskManager`), `limits.py` (`RiskLimitChecker`), `kill_switch.py` (`KillSwitch`), `readiness.py` (`LiveApprovalManager`) | `approve_entry()`, `size_position()`, `validate_order()` + file-backed `KillSwitch` | Tested in `tests/test_phase1_foundation.py` & risk tests | Evaluates `DAILY_LOSS`/`MAX_DRAWDOWN` **only on realized trade closes** (ignores open MTM losses); planner/runner fallback permits `40%/45%/98%/25` limits; lacks max notional & fat-finger price-band checks; `ISIN` vs `.NS` token normalization gaps |
| 15 | **Data Foundation (Historical & Live)** | `PARTIALLY_IMPLEMENTED` | `backend/marketdata/{hub,yahoo,upstox_live}.py`, `agents/alpha_research/pit_*` | Daily OHLCV via `yfinance` + split sanitizer; live quotes via Upstox LTP | Phase 3.10 PIT calendar verified; Phase 3.11 files **UNVERIFIED** | No L2/bid-ask, no India VIX feed, no PIT fundamentals/earnings/news; `yfinance` intraday capped (~7d 1m / 60d 5m); `UpstoxClient` lacks historical daily/intraday multi-day candles |
| 16 | **Performance Attribution & Controlled Learning** | `PARTIALLY_IMPLEMENTED` | `backend/engine/monitoring.py` (`ExecutionMonitor`), `agents/shadow_evaluator.py`, `agents/orchestrator.py`, `agents/promotion.py` | Intraday JSONL audit + daily report; Shadow evaluator for Loop D | Individual reports exist; no unified live attribution | Fragmented attribution; cannot compare Intraday vs Swing vs Predictive model contributions in one view; Gen-1 `OrchestratorAgent` disconnected from Gen-2 |
| 17 | **Read-Only Dashboard** | `IMPLEMENTED_AND_VERIFIED` | `backend/dashboard/server.py`, `dashboard/` | ThreadingHTTPServer reading `.state/`, `.reports/`, `.memory/` JSON/SQLite | `tests/test_dashboard.py` covers endpoints | Read-only (good), but shows siloed intraday/swing/research panels rather than unified account ledger, reservations, and living position theses |
