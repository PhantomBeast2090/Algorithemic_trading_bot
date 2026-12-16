# Architecture Audit — Upshot Trade

**Audit Date:** 2026-12-15  
**Repository:** `/Users/rakshanadithyaa/Documents/upshot_trade-main` (not currently a Git repository)  
**Package:** `upshot-trade` v0.1.0 (Python >=3.11)  

---

## 1. Architecture Overview

Upshot Trade is an intraday equity paper-trading and research CLI application targeting Indian NSE equities (`NSE_EQ`) via the Upstox API (for live quotes and sandbox paper orders) and Yahoo Finance (`yfinance`) for historical backtests.

The application entry point is the Typer CLI `backend.cli:app` (`upshot` console script defined in [pyproject.toml](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/pyproject.toml#L40)). It supports two primary operational pipelines:

1. **Live Paper-Trading Pipeline (`upshot live`)**: Polls Upstox LTP quotes every 3 seconds (`QuotePollingProvider`), aggregates ticks into OHLCV candles (`CandleAggregator`), runs per-instrument rule-based strategies (`PerInstrumentStrategy`), checks tick-level stop-losses, applies risk-based sizing (`RiskManager`), places market orders via `OrderManager` -> `UpstoxClient` (sandbox host `https://api-sandbox.upstox.com/v2`), updates `Portfolio`, and persists JSON state to `.state/engine_state.json`.
2. **Offline Research & Validation Pipeline (`upshot backtest`, `backtest-multi`, `validate`)**: Fetches historical candles via `YahooHistoricalProvider`, replays them through `BacktestEngine` (with `CostModel`, optional `RiskManager`, and `build_report`), and computes walk-forward windows (`backtesting/walkforward.py`) and trade bootstrap intervals (`backtesting/monte_carlo.py`).

---

## 2. Module Dependency Map

```mermaid
flowchart TD
    CLI["backend/cli.py (Typer CLI)"] --> CFG["backend/config.py (Settings)"]
    CLI --> LOG["backend/logging_config.py"]
    CLI --> LIVE["backend/engine/live_engine.py"]
    CLI --> RUNNER["backend/engine/runner.py"]
    CLI --> POLLER["backend/marketdata/quote_poller.py"]
    CLI --> YAHOO["backend/marketdata/yahoo.py"]
    CLI --> AUTH["broker/upstox/auth.py"]
    CLI --> CLIENT["broker/upstox/client.py"]
    CLI --> BT["backtesting/engine.py"]
    CLI --> MS["backtesting/multi_symbol.py"]
    CLI --> WF["backtesting/walkforward.py"]
    CLI --> MC["backtesting/monte_carlo.py"]
    CLI --> REG["strategies/registry.py"]
    CLI --> RISK["risk/manager.py"]

    LIVE --> OM["backend/engine/order_manager.py"]
    LIVE --> PF["backend/engine/portfolio.py"]
    LIVE --> SS["backend/engine/state_store.py"]
    LIVE --> AGG["backend/marketdata/aggregator.py"]
    LIVE --> BPROT["broker/base.py (Protocol)"]
    LIVE --> RISK
    LIVE --> STRAT["strategies/base.py"]
    LIVE --> IND["strategies/indicators.py"]

    BT --> COST["backtesting/costs.py"]
    BT --> MET["backtesting/metrics.py"]
    BT --> RISK
    BT --> STRAT
    BT --> IND

    MS --> BT
    MS --> MET
    WF --> BT
    WF --> MET

    RISK --> LIM["risk/limits.py"]
    RISK --> SIZ["risk/sizing.py"]

    REG --> STRAT
    REG --> REGIME["strategies/regime.py"]
    REG --> MS_STRAT["strategies/momentum_scalper.py"]
    REG --> ORB["strategies/opening_range_breakout.py"]
    REG --> VWAP["strategies/vwap_mean_reversion.py"]
    REG --> SMA["strategies/sma_crossover.py"]

    CLIENT --> BPROT
    CLIENT --> BMOD["broker/models.py"]
    CLIENT --> BERR["broker/errors.py"]
    CLIENT --> TSTORE["broker/token_store.py"]
```

---

## 3. Execution-Flow Diagrams

### 3.1 Live Paper-Trading Execution Flow

```mermaid
flowchart LR
    UP_DATA["Upstox Live Data API (api.upstox.com)"] --> QP["QuotePollingProvider"]
    QP -->|"Tick(token, ltp, vol, ts)"| RUN["runner.run_live()"]
    RUN --> TICK["LiveTradingEngine.on_tick()"]
    TICK --> STOP{"last_price <= stop_price?"}
    STOP -->|Yes| SELL_STOP["OrderManager.sell() -> Portfolio.close() -> StateStore.save()"]
    STOP -->|No| AGG["CandleAggregator.add_tick()"]
    AGG -->|"On bucket close"| CANDLE["LiveTradingEngine._on_candle()"]
    CANDLE --> ATR["Per-instrument ATR.update()"]
    CANDLE --> SIG["PerInstrumentStrategy.on_candle()"]
    SIG -->|ENTER_LONG| RGATE{"ATR ready & RiskManager.approve_entry()?"}
    RGATE -->|Yes| SIZE["RiskManager.size_position() + cash/slots cap"]
    SIZE --> BUY["OrderManager.buy() -> UpstoxClient (api-sandbox.upstox.com)"]
    BUY --> PF_OPEN["Portfolio.open() -> StateStore.save()"]
    SIG -->|EXIT_LONG| SELL_SIG["OrderManager.sell() -> Portfolio.close() -> StateStore.save()"]
```

### 3.2 Backtesting & Validation Execution Flow

```mermaid
flowchart LR
    YF["YahooHistoricalProvider (yfinance)"] -->|"list[Candle]"| VAL["cli.validate() / BacktestEngine.run()"]
    VAL --> LOOP["For each candle: ATR -> Stop Check -> Strategy.on_candle() -> Signal"]
    LOOP --> FILL["Fill at candle.close +/- slippage + CostModel"]
    FILL --> REPORT["metrics.build_report()"]
    YF --> WF["walkforward.walk_forward() (split by bar count)"]
    WF --> REPORT
    REPORT --> MC["monte_carlo() (2000 trade resamples)"]
```

---

## 4. Existing Feature Inventory

| Package / Module | Role | Status |
|---|---|---|
| `backend/cli.py` | Typer CLI (`version`, `check`, `auth-*`, `strategies`, `watchlists`, `backtest`, `backtest-multi`, `validate`, `live`) | Active; 3 `mypy` errors & 1 `ruff` error in `validate` |
| `backend/config.py` | `pydantic-settings` (`Settings`, `UpstoxSettings`, `PostgresSettings`, `RedisSettings`) | Active; `.env` leaks into unit tests run from root |
| `backend/logging_config.py` | `structlog` JSON + stdlib logging setup | Active; hardcodes `INFO` filter in `structlog` |
| `backend/engine/live_engine.py` | Tick/candle orchestration, warmup, tick stops, sizing, persistence | Active; `_trailing` dead code; no risk-state sync on restore |
| `backend/engine/order_manager.py` | Order submission wrapper with in-flight `(token:side)` deduplication | Active; basic |
| `backend/engine/portfolio.py` | Cash, `OpenPosition`, `realized_pnl`, JSON serialization | Active; `close()` omits `entry_cost`, `open()` overwrites duplicates |
| `backend/engine/state_store.py` | JSON file persistence (`.state/engine_state.json`) | Active; non-atomic `write_text` |
| `backend/engine/runner.py` | Async tick loop, periodic status, duration timeout | Active |
| `backend/marketdata/models.py` | `Interval`, `Tick`, `Candle` | Active |
| `backend/marketdata/aggregator.py` | Tick-to-candle bucketing per instrument | Active; folds late/out-of-order ticks |
| `backend/marketdata/quote_poller.py` | Batched REST polling (`get_quotes`) with backoff | Active; sums cumulative volume repeatedly |
| `backend/marketdata/upstox_live.py` | WebSocket feed stub with reconnect backoff | Unused in CLI; connector unimplemented |
| `backend/marketdata/yahoo.py` | `yfinance` historical candle adapter | Active; 0% unit test coverage |
| `broker/upstox/auth.py` | OAuth2 authorization URL & code exchange (~03:30 IST expiry) | Active |
| `broker/upstox/client.py` | `UpstoxClient` (`Broker` protocol), live data + sandbox order routing | Active; synthetic `COMPLETE` in sandbox, retry on non-idempotent POST |
| `broker/token_store.py` | JSON token persistence (`.secrets/upstox_token.json`) | Active |
| `strategies/base.py` | `Strategy`, `Signal`, `SignalType` | Active; `ENTER_SHORT`/`EXIT_SHORT` unused |
| `strategies/indicators.py` | Streaming `EMA`, `RSI`, `ATR`, `SessionVWAP` | Active; flat-price `RSI` returns `100.0` |
| `strategies/momentum_scalper.py` | Fast/slow EMA crossover with optional ATR% floor | Active |
| `strategies/opening_range_breakout.py` | First-N-candle range high breakout | Active; no 09:15 IST clock anchor; re-entry bugs on stop-out |
| `strategies/vwap_mean_reversion.py` | Session VWAP deviation + RSI floor | Active |
| `strategies/sma_crossover.py` | Fast/slow SMA level comparison | Active |
| `strategies/regime.py` | Kaufman Efficiency Ratio `RegimeDetector` & `RegimeFilteredStrategy` | Implemented, not wired into CLI, 41% test coverage |
| `strategies/registry.py` | Strategy + profile (`conservative`, `balanced`, `aggressive`) factory & `PerInstrumentStrategy` | Active |
| `risk/limits.py` | `RiskLimitChecker` (daily loss, max drawdown, consecutive loss cooldown, max open) | Active; daily loss never resets across days |
| `risk/sizing.py` | `fixed_fractional_quantity`, `atr_stop_price`, `fractional_kelly_fraction` | Active (`fractional_kelly_fraction` unused) |
| `risk/manager.py` | `RiskManager` facade (`approve_entry`, `size_position`, `record_trade`) | Active |
| `backtesting/costs.py` | Indian intraday equity `CostModel` (brokerage, STT, NSE txn, SEBI, stamp, GST) | Active |
| `backtesting/engine.py` | Event-driven bar backtester | **Critical flaws**: no EOD square-off, no cash cap, look-ahead fills, gap-stop bug |
| `backtesting/metrics.py` | `PerformanceReport`, `build_report`, interval annualization | **Flaws**: PF=0 on zero loss, Sortino denominator, holding duration, `mypy` error |
| `backtesting/multi_symbol.py` | Multi-symbol runner | **Flaw**: sequential equity concatenation without `interval` |
| `backtesting/walkforward.py` | Window slicer & summary | **Flaws**: bar-count split, no `atr_period`, unused import |
| `backtesting/monte_carlo.py` | Bootstrap/shuffle trade resampling | Active |
| `configs/default.yaml` | YAML config file | Unused by runtime; contradicts CLI defaults |
| `ml/`, `database/`, `dashboard/` | Phase 2/3 placeholder directories | Empty placeholders |

---

## 5. Unused Modules, Duplicated Logic & Technical Debt

1. **Unused Infrastructure & Placeholders**:
   - `ml/__init__.py`, `database/README.md`, `dashboard/README.md` are empty scaffolds.
   - `PostgresSettings`, `RedisSettings`, and `docker-compose.yml` (`postgres`, `redis`) are never connected to any runtime engine or store.
   - `configs/default.yaml` is never loaded anywhere in Python; its values (`initial_capital: 10000`, `max_open_positions: 5`) diverge from `.env` and `backend/cli.py` (`max_open_positions: 10` for `aggressive`).
2. **Dead / Unwired Code**:
   - `LiveTradingEngine._trailing` (`backend/engine/live_engine.py:57`) is stored in `__init__` and never referenced.
   - `risk/sizing.py:fractional_kelly_fraction` is never called outside unit tests.
   - `strategies/regime.py` (`RegimeDetector`, `RegimeFilteredStrategy`) has `regime_filter: bool = False` in `strategies/registry.py`, but CLI commands never expose it and `tests/` has no unit test for `regime.py`.
   - `backend/marketdata/upstox_live.py` lacks a concrete WebSocket connector.
3. **Duplicated Logic**:
   - Multi-symbol orchestration is implemented separately in `backtesting/multi_symbol.py` (which lacked `RiskManager` and concatenated trade curves) and `backend/cli.py:validate` (which zipped curves by positional index).
4. **Baseline Tooling & Coverage Findings (Verified Before Edits)**:
   - Running `pytest` from repo root fails 2 tests (`test_defaults`, `test_sandbox_order_requires_sandbox_token`, with the latter making an unintended real HTTP call to Upstox Sandbox!).
   - Running `pytest` from `/tmp` yields **92 passed in 0.64s**, **78% combined coverage** across `backend`, `backtesting`, `broker`, `risk`, `strategies`.
   - `ruff check backend backtesting broker risk strategies tests` reports **3 lint errors** (`backend/cli.py:477`, `backtesting/metrics.py:20`, `backtesting/walkforward.py:22`).
   - `mypy backend backtesting broker risk strategies` reports **4 strict type errors** (`backtesting/metrics.py:154`, `backend/cli.py:523,535,547`), and `mypy .` fails on duplicate module `build/lib/backend/__init__.py`.
   - `pyproject.toml` only measures coverage on `backend`, and `Makefile`/`gitlab-ci.yml` only type-check `backend`, leaving `backtesting/`, `risk/`, `strategies/`, and `broker/` unchecked in CI.
   - No Git history exists in the workspace.
