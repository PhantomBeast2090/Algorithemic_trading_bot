# Master Architecture Audit

**Audit Date:** 2026-12-17  
**Repository:** `/Users/rakshanadithyaa/Documents/upshot_trade-main`  
**Host Target:** Apple Silicon `arm64`, 8.0 GB Unified RAM, 8 CPU cores, Python `3.11.15`  
**HEAD Commit:** `ab75098` (plus uncommitted CNC runner, 77-ISIN map, and read-only dashboard changes)

---

## 1. Executive Verdict

The repository has strong deterministic quantitative engineering **subsystems** (leak-free backtesters, exact Upstox MIS/CNC cost schedules, double-entry portfolio accounting, idempotent order lifecycle management, and hard risk gates), **but it is not yet a unified, continuously operating autonomous intelligence network.**

Inspected against actual source code, the system currently operates as **three disconnected subsystems**:

1. **Subsystem A — Intraday 5m/1m Tick Execution & Validation Engine:**  
   `LiveTradingEngine` (`backend/engine/live_engine.py`), `BacktestEngine` (`backtesting/engine.py`), 8 single-symbol intraday strategies (`strategies/*.py`) + `PairsTradingStrategy` (`strategies/pairs_trading.py`), `MarketRegimeClassifier` (`strategies/regime.py`), `StrategySelector` (`strategies/selector.py`), `PositionReconciler`, `ExecutionMonitor`.
2. **Subsystem B — Daily Multi-Asset CNC Portfolio Engine (Active Live Runner):**  
   `upshot portfolio-live` (`backend/cli.py:1202`), `portfolio_runner.py`, `PortfolioRebalancePlanner` (`backend/engine/rebalance_planner.py`), `PortfolioBacktestEngine` (`backtesting/portfolio_engine.py`), 3 daily portfolio strategies (`strategies/portfolio/*.py`), and read-only HTML5 Canvas live dashboard (`backend/dashboard/`).
3. **Subsystem C — Offline Batch Multi-Agent Loop (Phase 4):**  
   `OrchestratorAgent` (`agents/orchestrator.py`) + 6 specialist modules (`market_intelligence.py`, `research_agent.py`, `risk_agent.py`, `evaluation_agent.py`, `repair_agent.py`, `memory.py`, `promotion.py`), invoked only synchronously on-demand via `upshot agents ...` CLI commands and disconnected from live order execution.

Meanwhile, `ml/`, `database/`, and `dashboard/` (Next.js placeholder) remain stubs, and `SQLAlchemy` / `psycopg` / `redis` dependencies are unused at runtime.

---

## 2. Current System Architecture Diagram (As-Is)

```mermaid
flowchart TD
    subgraph DATA["Data Sources & Feeds"]
        YF["YahooHistoricalProvider / yfinance 1m<br/>(backend/marketdata/yahoo.py)"]
        UPX_DATA["Upstox REST /market-quote/ltp & v3 candles<br/>(broker/upstox/client.py — OAuth expired 12-16)"]
        UPX_WS["UpstoxLiveProvider WebSocket<br/>(STUB: no connector wired)"]
    end

    subgraph SUB_B["Subsystem B: Active Live CNC Runner (portfolio-live)"]
        CLI_PL["CLI upshot portfolio-live<br/>(backend/cli.py:1202)"]
        PORT_STRAT["RegimeAdaptivePortfolioStrategy<br/>(VolScaledMomentum + PortfolioBreakout + GOLDBEES)"]
        PLANNER["PortfolioRebalancePlanner<br/>(Sell-first integer lots, NO validate_order call)"]
        PRUNNER["portfolio_runner.py<br/>(execute_rebalance_plan + 60s MTM poller)"]
        DASH["Read-Only Dashboard Server<br/>(backend/dashboard/server.py :8050)"]
    end

    subgraph SUB_A["Subsystem A: Intraday Engine (Inactive on Dec 17)"]
        LIVE_ENG["LiveTradingEngine<br/>(CandleAggregator + ATR Stops + EOD Square-Off)"]
        SEL["StrategySelector + MarketRegimeClassifier<br/>(6-state ADX/ATR/ER regime, 8 intraday strats)"]
        RECON["PositionReconciler + ExecutionMonitor"]
    end

    subgraph SUB_C["Subsystem C: Offline Phase-4 Agents (CLI-only)"]
        ORCH["OrchestratorAgent<br/>(Synchronous train/val/repair batch cycle)"]
        MEM["MemoryAgent + PromotionRegistry<br/>(.memory/promotion_registry.json, memory.db)"]
        EXP["ExperimentStore<br/>(.experiments/experiments.db + holdout lock)"]
    end

    subgraph EXEC["Shared Order, Risk & Accounting Core"]
        RISK["RiskManager + KillSwitch<br/>(risk/manager.py, risk/kill_switch.py)"]
        OM["OrderManager<br/>(Idempotent journal + zero-price fill guard)"]
        UPX_ORD["UpstoxClient Sandbox REST<br/>(/order/place -> 'open pending', avg_price=0)"]
        STATE["StateStore (.state/portfolio_state.json<br/>& .state/engine_state.json)"]
    end

    YF --> CLI_PL
    UPX_DATA -.->|"48 sequential calls when OAuth valid"| PRUNNER
    UPX_WS -.->|"unwired"| LIVE_ENG

    CLI_PL --> PORT_STRAT --> PLANNER --> PRUNNER
    PLANNER -.->|"only reads limits & halted flag"| RISK
    PRUNNER --> OM --> UPX_ORD
    PRUNNER --> STATE
    PRUNNER -->|"logs/*.log & .reports/*.json"| DASH

    SEL --> LIVE_ENG --> OM
    LIVE_ENG --> RECON
    LIVE_ENG --> RISK

    ORCH --> EXP
    ORCH --> MEM
    ORCH -.->|"no live trigger or runtime loop"| PRUNNER
    ORCH -.->|"no live trigger"| LIVE_ENG
```

---

## 3. Complete Trace of the Active Live Runner (`upshot portfolio-live`)

### Verified Runtime Invocation (December 17, 2026)
Started at `11:56 IST` as background daemon `task-1584`:
```bash
PYTHONUNBUFFERED=1 .venv/bin/upshot portfolio-live \
  --strategy regime_adaptive_portfolio --profile balanced \
  --universe nifty50 --capital 100000 --poll-seconds 60 \
  --until-close --reset > logs/portfolio_live_2026-12-17.log 2>&1
```

### Step-by-Step Execution Path
1. **CLI Entry & Phase 5 Gate (`backend/cli.py:1267-1283`):**  
   Verifies `UPSTOX_SANDBOX=True` and non-empty `UPSTOX_SANDBOX_ACCESS_TOKEN`. When `UPSTOX_SANDBOX=False`, hard-blocks via `LiveApprovalManager.verify_live_deployment()`.
2. **State Reset / Restore (`backend/cli.py:1285-1297`):**  
   `--reset` cleared `.state/portfolio_state.json` and `.state/portfolio_order_journal.json` only (preserving `.state/engine_state.json` and `.state/order_journal.json` from Dec 16 untouched).
3. **Historical Load & Sanitization (`backend/cli.py:1303-1320`):**  
   `_load_portfolio_data()` downloads 2 years of adjusted `1d` bars via `YahooHistoricalProvider(auto_adjust=True)` for `NIFTY50_UNIVERSE` (**47** unique symbols, not 50 — verified), `^NSEI`, and `GOLDBEES.NS`. `_align_multi_asset_bars()` applies causal `sanitize_split_anomalies()` and forward-fills missing dates causally.
4. **Live Mark Fetch (`backend/cli.py:1326`, `backend/engine/portfolio_runner.py:81-155`):**  
   `fetch_live_marks()` tries sequential `broker.get_quote(tok)` per symbol. On Dec 17, the daily Upstox OAuth data token had expired (`2026-12-16T22:00:00Z`), triggering `BrokerError` (`TokenExpiredError`) on symbol 1 and falling back to batched `yfinance.download(..., period="1d", interval="1m")` (`yfinance_1m_live`) for all 48 symbols.
5. **Single-Shot Strategy Decision (`backend/cli.py:1331-1360`):**  
   `RegimeAdaptivePortfolioStrategy.decide(ctx)` runs once with `eval_bar_index=0`. Since `0 % 21 == 0`, it classifies macro regime (`TRENDING_BULL`), allocates `75%` momentum (`top_n=8`) + `25%` breakout (`top_n=4`), and skips `GOLDBEES.NS` because gold was below its 100-day SMA.
6. **Plan Construction (`backend/cli.py:1361-1381`, `backend/engine/rebalance_planner.py:92-289`):**  
   `PortfolioRebalancePlanner.build_plan()` reads `max_position_exposure_pct` (30%), `max_capital_allocation_pct` (98%), `min_trade_notional` (`₹3,500`), and `min_weight_drift` (`5%`).  
   - **Observed Dec 17 Result:** Planned `6` CNC `BUY` orders (`₹53,333.55` planned notional, `₹204.93` est. fees), skipped `APOLLOHOSP.NS` and `DIVISLAB.NS` (`zero_integer_qty` because target budget `< 1` share price), and left `₹46,434.82` (`46.4%`) idle in cash.  
   - **Gap:** `RiskManager` is constructed **without `sector_map`** (`backend/cli.py:1361-1368`), and `build_plan()` never calls `risk_manager.validate_order()`. Consequently, 3 banking stocks (`KOTAKBANK`, `SBIN`, `ICICIBANK`) account for `₹28,925` (`54.2%` of invested equity), exceeding `RISK_MAX_SECTOR_EXPOSURE_PCT=40%`.
7. **Order Submission (`backend/engine/portfolio_runner.py:158-372`, `OrderManager.submit_order`):**  
   Submits 6 `ProductType.DELIVERY` (`D`) `MARKET` orders sequentially to Upstox Sandbox `POST /order/place`. All 6 return HTTP 200 with Sandbox IDs (`261217115638752`..`261217115639199`) and raw status `"open pending"`, `average_price=0.0`. Because `allow_simulated_fills=True` in Sandbox mode, `OrderManager._apply_simulated_sandbox_fill()` records `fill_source="simulated"`, `is_simulated_fill=true`, simulated fill price `reference_price * (1 + 0.0005)`, and exact `CostModel.upstox_delivery()` charges.
8. **Passive Intraday Monitor (`backend/engine/portfolio_runner.py:429-513`):**  
   Loops every `60s` until `15:30 IST`, updating `logs/portfolio_live_2026-12-17.log` and `.reports/portfolio_live_2026-12-17.json`. **No intelligence, regime re-checks, kill-switch polling, stop-losses, or broker reconciliation run inside this loop.**

---

## 4. Verification of Universe, Execution Provenance, Costs & Accounting

### 4.1 Universe & Upstox Instrument Mapping (Directly Verified)
| Metric | Result | Code Reference | Notes |
|---|---:|---|---|
| `NIFTY50_UNIVERSE` | **47** | `strategies/portfolio/base.py:24-72` | 3 current Nifty 50 names excluded due to 10y 2016–2026 data requirement; static 2026 list introduces survivorship bias |
| `NIFTY75_UNIVERSE` | **76** | `strategies/portfolio/base.py:75-105` | Unique symbols, `PNB.NS` excluded due to unadjusted data spike |
| `NSE_SYMBOL_TO_UPSTOX_TOKEN` | **77** | `strategies/portfolio/base.py:109-187` | All 76 `NIFTY75` + `GOLDBEES.NS` (`NSE_EQ|INF204KB17I5`); **0 missing** |

### 4.2 Dec 17 Accounting & Transaction-Cost Reconciliation (Verified to `₹0.000000`)
Reconciliation script executed directly against `.state/portfolio_state.json`, `.state/portfolio_order_journal.json`, and `.reports/portfolio_live_2026-12-17.json` on `2026-12-17`:
- `Portfolio.reconcile(marks)`: `expected_equity = 99766.0230`, `actual_equity = 99766.0230`, **`discrepancy = 0.0`**, **`is_reconciled = True`**.
- **Order-by-order fee & fill provenance check (`CostModel.upstox_delivery()`):**
  - `KOTAKBANK.NS` BUY `21` @ `₹516.2580` (ref `516.00`, `broker_px=0.0`, `src=simulated`): `fee_journal = ₹36.4732`, `fee_recalc = ₹36.4732` (`diff = 0.000000`).
  - `SBIN.NS` BUY `9` @ `₹1,090.2448` (`broker_px=0.0`, `src=simulated`): `fee_journal = ₹35.2511`, `fee_recalc = ₹35.2511` (`diff = 0.000000`).
  - `EICHERMOT.NS` BUY `1` @ `₹8,357.6767` (`broker_px=0.0`, `src=simulated`): `fee_journal = ₹33.5240`, `fee_recalc = ₹33.5240` (`diff = 0.000000`).
  - `TITAN.NS` BUY `2` @ `₹4,717.0575` (`broker_px=0.0`, `src=simulated`): `fee_journal = ₹34.8021`, `fee_recalc = ₹34.8021` (`diff = 0.000000`).
  - `ICICIBANK.NS` BUY `5` @ `₹1,655.7275` (`broker_px=0.0`, `src=simulated`): `fee_journal = ₹33.4301`, `fee_recalc = ₹33.4301` (`diff = 0.000000`).
  - `TECHM.NS` BUY `7` @ `₹948.0238` (`broker_px=0.0`, `src=simulated`): `fee_journal = ₹31.4798`, `fee_recalc = ₹31.4798` (`diff = 0.000000`).
- **Cash conservation:** Total outflow `₹53,565.1770`; Expected cash `₹46,434.8230` vs Actual cash `₹46,434.8230` (`diff = 0.000000`).
- **Why MTM showed `-0.22%` to `-0.30%` and `real=+0.00`:** All 6 positions were opened at `11:56 IST` incurring `-0.205%` upfront CNC fees (`₹204.96`) plus `-0.05%` modeled entry slippage (`₹26.67`) = `-₹231.63` immediate friction drag, with zero sell legs triggered intraday.

### 4.3 Residual Provenance & Data Risks
1. **Unvalidated Fallback Reference Pricing:** Because `yfinance` `1m` bars were used without checking candle age (`max_data_age_seconds`) or bid-ask spread, simulated fills depend on external Yahoo quotes rather than live Upstox market depth.
2. **No Broker Position Reconciliation in CNC Runner:** `PositionReconciler` (`backend/engine/reconciler.py`) is wired only into `LiveTradingEngine`, never into `portfolio_runner.py`.

---

## 5. Module-by-Module Structural Inventory

| Package | Files | Source Lines | Coverage | Current Maturity & Architectural Status |
|---|---:|---:|---:|---|
| `agents/` | 11 | 4,417 | 78% avg | Batch Phase-4 orchestrator + SQLite memory + gated promotion registry; **not connected to live execution or event bus**. |
| `backend/` | 18 | 6,070 | 64% avg | Robust intraday `LiveTradingEngine`, idempotent `OrderManager`, atomic `StateStore`, `PortfolioRebalancePlanner`, read-only dashboard, CLI. |
| `backtesting/` | 13 | 3,347 | 89% avg | Leak-free single-symbol & multi-asset engines, institutional metrics, walk-forward, Monte Carlo, SQLite experiments. |
| `broker/` | 7 | 875 | 83% avg | Clean `Broker` protocol, hardened `UpstoxClient` with split order/data scopes and zero-price guard. |
| `risk/` | 5 | 1,714 | 90% avg | Deterministic `RiskManager`, `RiskLimitChecker`, file-backed `KillSwitch`, `LiveApprovalManager`. Under-utilized by CNC runner. |
| `strategies/` | 18 | 3,004 | 90% avg | 8 intraday + pairs + 3 CNC portfolio strategies + 2 separate regime classifiers + intraday `StrategySelector`. |
| `ml/` | 1 | 1 | N/A | **Empty stub.** No ML models, dependencies, calibration, or drift monitoring installed. |
| `database/` | 1 | 1 | N/A | **Empty stub.** Runtime uses atomic JSON files + SQLite `.db` files; `psycopg`/`SQLAlchemy` unused. |
| `dashboard/` | 1 (README) | 3 | N/A | Dead Next.js README; actual live dashboard lives in `backend/dashboard/`. |
| `configs/` | 1 | 50 | N/A | `configs/default.yaml` — documentation reference only; runtime reads `.env` via `backend/config.py`. |
| `tests/` | 50 | ~13,700 | **205 passed** | Strong unit coverage on core math/execution; 0 tests yet for continuous loops or ML models. |
