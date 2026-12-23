# Existing Capabilities Assessment

**Audit Date:** 2026-12-17  
**Classification Standard:** Every capability below is verified directly against source modules and classified as **Retain (Production-Grade)**, **Partially Implemented (Extend / Unify)**, or **Absent / Stubbed (Build New)**.

---

## 1. Genuinely Implemented & Production-Grade Capabilities (Retain)

### 1.1 Execution, Broker & Accounting Core
- **Upstox REST Client (`broker/upstox/client.py`, 587 lines):**
  - Cleanly isolates sandbox order execution (`https://api-sandbox.upstox.com/v2` with `UPSTOX_SANDBOX_ACCESS_TOKEN`) from market data endpoints (`https://api.upstox.com/v2` & `/v3` with OAuth token).
  - Never retries ambiguous `POST /order/place` transport failures (`_request_order_submit`); only retries explicit HTTP 429 rate limits.
  - Exposes batched `get_quotes(instrument_tokens)` for multi-symbol LTP reads in 1 API call.
  - Rejects Sandbox's `open pending` + `average_price=0.0` illusion via `FillSource` (`ACTUAL_BROKER`, `SIMULATED`, `UNAVAILABLE`).
- **Idempotent Lifecycle OrderManager (`backend/engine/order_manager.py`, 980 lines):**
  - Deterministic `ups-<12 hex>` client order IDs, persistent idempotency keys in JSON journal, `RateLimitError` retry + `OrderBookBroker` ambiguous-order recovery (`_try_recover_ambiguous`).
  - Raises `InvalidExecutionPriceError` on zero/negative/NaN completed fills unless `allow_simulated_fills=True` (strictly for Sandbox with full `reference_price`, `estimated_slippage_*`, and `estimated_charges` provenance).
- **Double-Entry Portfolio Ledger & Atomic StateStore (`backend/engine/portfolio.py`, `state_store.py`):**
  - Tracks `starting_cash`, `cash`, `realized_pnl`, per-position `entry_cost` (proportionally allocated on `close_partial()`), weighted-average scale-ins (`add_to_position`), `gross_unrealized_pnl`, `unrealized_pnl`, and self-audit `reconcile(marks)`.
  - Writes via `.tmp` + `os.replace()` atomic rename; preserves `.state/engine_state.json` separately from `.state/portfolio_state.json`.
- **Upstox Transaction Cost Models (`backtesting/costs.py`, 147 lines):**
  - Verified itemized schedules: `CostModel.upstox_intraday()` (`0.1%` capped at ₹20 brokerage, `0.025%` sell STT, `0.003%` buy stamp, `0.00297%` NSE txn, `0.0001%` SEBI, `0.0001%` IPFT, `18%` GST) and `CostModel.upstox_delivery()` (`0.1%` buy+sell STT, `0.015%` buy stamp, `₹20` capped brokerage, `₹20 + 18% GST = ₹23.60` sell DP charge).
- **Intraday Reconciliation & Execution Monitoring (`backend/engine/reconciler.py`, `monitoring.py`):**
  - `PositionReconciler` cross-checks internal `Portfolio` against `OrderManager` ledger and broker `get_positions()`/`get_orders()`, auto-engaging `KillSwitch` on drift when `halt_on_drift=True`.
  - `ExecutionMonitor` emits JSONL audit logs (`.reports/audit_*.jsonl`), tracks API latency/error spikes, daily loss/consecutive losses, and produces daily markdown/JSON reports.

### 1.2 Deterministic Risk & Phase-5 Readiness Gates
- **Hard Risk Controls (`risk/limits.py`, `risk/manager.py`, `risk/kill_switch.py`, `risk/sizing.py`):**
  - `RiskLimitChecker` enforces daily loss %, peak drawdown %, max open positions, consecutive-loss cooldown, position exposure %, sector exposure %, total capital allocation %, max order quantity, min volume/turnover, and `max_data_age_seconds` staleness — while permitting risk-reducing `SELL` exits even during halts.
  - Persistent atomic file-backed `KillSwitch` (`.state/kill_switch.json`) overrides all trading decisions.
- **Phase-5 Real-Capital Boundary (`risk/readiness.py`, 1,000 lines):**
  - `LiveApprovalManager` blocks `UPSTOX_SANDBOX=False` unless an explicit signed human-approval checklist artifact exists and passes Sandbox evidence checks. Currently verified as **SANDBOX ONLY**.

### 1.3 Quantitative Research, Backtesting & Validation Infrastructure
- **Single-Symbol Leak-Free Backtester (`backtesting/engine.py`, `session.py`, `pairs.py`):**
  - Strictly causal `next_open` fills, gap-realistic open stop fills, cash affordability guard, NSE `09:15–15:30 IST` calendar and `15:15 IST` EOD square-off, candle OHLC sanity filtering, and liquidity volume capping.
- **Shared-Capital Multi-Asset Portfolio Backtester (`backtesting/portfolio_engine.py`, 775 lines):**
  - Pools capital across universes (`NIFTY50_UNIVERSE` 47 stocks, `NIFTY75_UNIVERSE` 76 stocks, `^NSEI`, `GOLDBEES.NS`) using `next_open` sell-first execution, causal warmup prefixes across train/validation/holdout splits, and causal corporate-action split-glitch sanitization (`sanitize_split_anomalies` in `backend/marketdata/yahoo.py`).
- **Institutional Validation & Experiment Store (`backtesting/metrics.py`, `walkforward.py`, `monte_carlo.py`, `validation.py`, `diagnostics.py`, `experiments.py`):**
  - Corrected Sharpe/Sortino (`risk_free_rate` support), Profit Factor (`math.inf` when gross loss = 0 and profit > 0), Calmar, drawdown duration, turnover, exposure, streaks, walk-forward windows with 5-bar embargo, 2,000-sim Monte Carlo bootstrap, parameter stability heatmaps, `0.5x..2.0x` cost sensitivity sweeps, and SQLite `ExperimentStore` with holdout single-use lock (`.experiments/experiments.db`).

### 1.4 Strategies & Live Read-Only Terminal
- **CNC Multi-Asset Alpha Portfolio (`strategies/portfolio/`):**
  - `VolScaledMomentumStrategy`, `PortfolioBreakoutStrategy`, `RegimeAdaptivePortfolioStrategy` — validated on 10-year NSE daily data with strict chronological splits (`+93.76%` 4y OOS vs `+41.59%` Nifty 50; `+21.64%` balanced / `+27.58%` conservative Holdout `2024-12..2026-12` remaining profitable at `2.0x` costs; note static universe survivorship bias and `23.88%` Max DD disclosed).
- **Intraday Single-Symbol & Pairs Suite (`strategies/*.py`, `strategies/registry.py`):**
  - 8 intraday strategies (`donchian_breakout`, `ema_trend_following`, `momentum_scalper`, `opening_range_breakout`, `rsi_mean_reversion`, `sma_crossover`, `volume_volatility_breakout`, `vwap_mean_reversion`) + `pairs_trading` (`OLS hedge ratio` + z-score). *Empirical status: intraday 5m strategies failed OOS due to ~25 bps round-trip MIS friction exceeding ~16.8 bps 5m bar range (`REJECTED`/`BACKTESTING` in promotion registry).*
- **Read-Only Live Dashboard (`backend/dashboard/server.py`, `static/index.html`):**
  - Live `http://127.0.0.1:8050` dashboard serving live equity, net MTM, real-time "If-Sold-Now" CNC+DP+slippage liquidation P&L, equity curve, interactive HiDPI OHLCV+VWAP+Entry+Breakeven charts (`1m`/`5m`/`15m`/`1D`), order journal, and log tail.

---

## 2. Partially Implemented Capabilities (Extend / Unify)

| Capability | Current Implementation | Exact Limitation Preventing Autonomous Operation |
|---|---|---|
| **Multi-Agent System** | 7 classes in `agents/` (`Orchestrator`, `MarketIntelligence`, `Research`, `Risk`, `Evaluation`, `Repair`, `Memory` + `PromotionRegistry`) | Synchronous batch CLI (`upshot agents ...`) only. No live event bus, no continuous runtime loops, no Execution/Portfolio/Position/Discovery/Prediction/Attribution agents. `MemoryAgent` (`.memory/memory.db`) does not even exist at runtime until `agents` CLI is invoked. |
| **Regime Classification & Selection** | Two separate engines: (1) 6-state intraday `MarketRegimeClassifier` (`strategies/regime.py`) + `StrategySelector` (`strategies/selector.py`); (2) 4-state daily `classify_macro_allocation` (`strategies/portfolio/base.py`) | Neither publishes shared events, estimates probabilistic state transitions / change points, tracks sector rotation, or integrates cross-asset breadth/liquidity into a common framework. |
| **Live Market Data Layer** | `UpstoxClient.get_quotes()` (batched), `QuotePollingProvider`, `CandleAggregator`, `UpstoxLiveProvider` (WebSocket shell), `YahooHistoricalProvider` | `UpstoxLiveProvider._connector` is unwired (`RuntimeError`); `portfolio_runner.fetch_live_marks()` calls `broker.get_quote()` sequentially (48 calls) instead of `get_quotes()` and silently uses unvalidated `yfinance` `1m` bars when OAuth is expired. |
| **Portfolio Rebalance Planner** | `PortfolioRebalancePlanner` (`backend/engine/rebalance_planner.py`) | Never calls `risk_manager.validate_order()` or enforces `sector_map`, leaving Dec 17 portfolio 54.2% concentrated in Banks and 46.4% idle in cash when `APOLLOHOSP`/`DIVISLAB` hit `zero_integer_qty`. |
| **LLM Integration** | `agents/llm.py` (`OpenAICompatibleLLMProvider` + `NullLLMProvider` fallback) | Optional 2-sentence commentary appended onto `MarketIntelligenceBrief` and `ResearchProposal`; lacks structured JSON hypothesis evaluation, thesis critique, or diagnostic synthesis loops. |
| **Configuration Management** | `backend/config.py` reads `.env`; `configs/default.yaml` documents defaults | Dual source of truth risk if operators edit `default.yaml` expecting live runtime changes. |

---

## 3. Absent / Stubbed Capabilities (Build Fresh)

1. **`ml/` Prediction, Calibration & Drift Engine (`ml/__init__.py` = 1 line):**
   - Zero ML/statistical packages installed (`scikit-learn`, `lightgbm`, `scipy`, `statsmodels` missing). Zero return/volatility/direction/regime/anomaly models, zero probability calibration, zero uncertainty quantification, zero pre-outcome prediction logs, zero feature/concept drift detection.
2. **Event-Driven Autonomous Loop Runtime (Loops A–J):**
   - No `asyncio` coordinator, typed `EventEnvelope` schema, priority/dedup queues, event expiry, or background loops continuously connecting market observation -> opportunity discovery -> research -> strategy selection -> prediction -> portfolio optimization -> risk audit -> execution -> thesis monitoring -> attribution -> adaptation.
3. **Separated Opportunity Discovery, Stock Research & 25-Field Decision Framework:**
   - Signal generation currently goes straight to `PortfolioRebalancePlanner` orders (`portfolio-live`) or `LiveTradingEngine._on_candle` orders. No structured `TradeDecisionRecord` (expected gross return - costs vs uncertainty, rejected-opportunity explanations, `BUY/WAIT/REDUCE/REJECT/REASSESS` semantics).
4. **Position Thesis Lifecycle Intelligence:**
   - `OpenPosition` stores only `(instrument_token, quantity, entry_price, stop_price, entry_cost)` — no entry thesis, expected horizon, invalidation rules, dynamic thesis re-scoring, or capital opportunity-cost comparisons.
5. **NSE Calendar, Corporate Actions, Fundamentals & Persistence DB (`database/__init__.py` = 1 line):**
   - Only weekend checks + 15:15 square-off exist (no NSE exchange holidays); zero corporate announcement/earnings/fundamental feeds; `SQLAlchemy`/`psycopg`/`redis` are unused.
