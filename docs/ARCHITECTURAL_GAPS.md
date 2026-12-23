# Architectural Gaps & Target Design Analysis

**Audit Date:** 2026-12-17  
**Target Host Constraint:** Apple Silicon `arm64`, **8.0 GB Unified RAM**, 8 CPU cores, Python `3.11.15`, **no GPU training**.

---

## 1. Core Architectural Shift Required

| Dimension | Current System (`ab75098` + `portfolio-live`) | Target Autonomous Intelligence System |
|---|---|---|
| **Control Flow** | Single-shot rebalance at startup -> passive 60s MTM poll (`portfolio_runner.py`), OR linear candle loop (`LiveTradingEngine`), OR offline CLI batch agents (`OrchestratorAgent`). | Concurrent `asyncio` event-driven network of 10 interconnected loops (`Loops A–J`) sharing SQLite WAL state and structured event envelopes. |
| **Decision Gate** | Indicator/rank filter directly outputs target weights -> integer order plan. | Separated **Discovery -> Research -> Strategy Competition -> Predictive Ensemble -> Portfolio Optimization -> Risk Veto -> Execution -> Thesis Monitoring**, producing a 25-field `TradeDecisionRecord` (`BUY / SELL / HOLD / WAIT / REDUCE / REJECT / REASSESS`). |
| **Doing Nothing** | `StrategySelector` can output `NO_TRADE` for intraday only; CNC runner forces buys at `eval_bar_index=0` regardless of spread/cost edge or idle-cash inefficiency. | Explicit `Expected Net Return = Expected Gross Return - Brokerage - Statutory Charges - Slippage` gate; `WAIT` or `REJECT` with recorded reason is a first-class outcome. |
| **Open Positions** | `OpenPosition` has `(qty, entry_price, stop_price, entry_cost)` — no thesis or continuous re-scoring. | Every open position owns a live `PositionThesis` (entry rationale, expected horizon, invalidation rules, opportunity cost) continuously reassessed against new evidence. |

---

## 2. Agent-by-Agent Gap Matrix (Target Agents 1–11)

| # | Target Agent | Existing Equivalent | Verified Gap |
|---|---|---|---|
| **1** | **Market Intelligence Agent** | `agents/market_intelligence.py` + `strategies/regime.py` + `classify_macro_allocation` | Missing breadth (advance/decline, % > SMA50/200), NSE sector indices & sector rotation, rolling correlation structure, liquidity conditions, probabilistic regime probabilities / change-point detection, and continuous event emission. |
| **2** | **Opportunity Discovery Agent** | *None* (ranking is embedded inside `VolScaledMomentumStrategy` & `PortfolioBreakoutStrategy`) | Missing multi-horizon universe scanner (RS acceleration, volume-price breakouts, pullbacks, volatility contractions, correlation shifts, catalysts) that emits **investigation candidates** with rationale rather than direct orders. |
| **3** | **Stock & Asset Research Agent** | `agents/research_agent.py` (analyzes strategy families on bar range/ER/autocorr, not individual stocks) | Missing per-stock deep dive: benchmark/sector peer relative strength, trend structure, volume confirmation, liquidity/turnover check, corporate announcements/earnings risk, downside scenarios, separating verified facts vs estimates. |
| **4** | **Strategy Intelligence Agent** | `strategies/selector.py` (`StrategySelector`, intraday-only) | Intraday and CNC portfolio strategies are split across two registries (`strategies/registry.py` vs `strategies/portfolio/registry.py`). Selector does not score competing strategies *for a specific stock/opportunity* with suitability, downside invalidation, and net EV after costs. |
| **5** | **Prediction & Model Intelligence Agent** | *None* (`ml/__init__.py` = 1 line) | Missing pretrained/lightweight forecasting models, directional probability, return distribution, volatility estimation, anomaly detection, probability calibration (isotonic/Platt), ensemble weighting, and PSI/performance drift monitoring. |
| **6** | **Portfolio Intelligence Agent** | `backend/engine/rebalance_planner.py` (mechanical target-weight-to-lot converter) | Missing correlation matrix, sector exposure budgeting (Dec 17 = 54.2% Banks), drawdown/expected-shortfall risk budgeting, opportunity-cost comparison across holdings vs new candidates, and cash-redistribution optimization. |
| **7** | **Risk Intelligence Agent** | `agents/risk_agent.py` + `risk/manager.py` + `risk/kill_switch.py` | Exists and is strong for intraday, **but bypassed by `portfolio_live`** (`no validate_order`, `sector_map=None`, zero intraday stop/kill-switch checks in `monitor_portfolio_session`). Missing portfolio VaR/Expected Shortfall, gap risk, correlation concentration, and model-uncertainty caps. |
| **8** | **Execution Intelligence Agent** | `backend/engine/order_manager.py` + `broker/upstox/client.py` | Handles idempotency and Dec 16 zero-price safety well, **but always sends immediate `MARKET` orders sequentially**. Missing limit vs market selection, bid-ask spread / order-book liquidity checks, staged execution, wait/skip logic, and CNC broker position reconciliation. |
| **9** | **Position Intelligence Agent** | Partial (`_check_stop` ATR trailing stop in `LiveTradingEngine`; *absent* in `portfolio_runner.py`) | Missing persistent `PositionThesis`, thesis invalidation detection, expected-return decay monitoring, regime-shift exit alerts, and capital-rotation triggers. |
| **10** | **Performance & Attribution Agent** | `agents/evaluation_agent.py` + `backtesting/metrics.py` | Works offline for backtests and live dashboard computes MTM + liquidation P&L, **but lacks pre-outcome prediction logging**, Brier/IC calibration tracking, strategy/model/sector P&L attribution, and forecast-vs-realized skill separation. |
| **11** | **Research & Adaptation Agent** | `agents/orchestrator.py` + `repair_agent.py` + `promotion.py` + `memory.py` | Works in batch CLI (`agent-cycle`, `run-portfolio-cycle`) cleanly, **but is never triggered automatically** by Loop I attribution findings (strategy degradation, cost drag, prediction drift). |

---

## 3. Continuous Loops Gap Matrix (Loops A–J)

| Loop | Function | Current State | Required Autonomous Target |
|---|---|---|---|
| **A: Data Acquisition** | Fetch, validate, detect stale/missing data, publish observations | One-shot Yahoo download + 60s sequential/fallback poll (`portfolio_runner`); unwired WebSocket (`UpstoxLiveProvider`) | Async continuous adapter separating `historical / backtest / live / broker / derived`; enforces `max_data_age_seconds`, NSE holiday calendar, split hygiene |
| **B: Market Understanding** | Update regime, breadth, sector rotation, correlations | Computed once at startup in `portfolio_live` | Continuous periodic + volatility-shock triggered recalculation emitting `MarketStateUpdated` events |
| **C: Opportunity Discovery** | Scan universe across horizons; prioritize candidates | Absent (folded into monthly ranker) | Continuous scan on validated candle close / intraday anomaly emitting `OpportunityDiscovered` events |
| **D: Strategy Research** | Track strategy suitability & regime-conditioned edge | Intraday `RegimePerformanceTable` is static offline | Continuous regime-conditioned strategy scorecard updating `StrategySuitabilityUpdated` |
| **E: Prediction** | Generate timestamped forecasts & uncertainty; detect drift | **Absent** | Continuous CPU inference when features refresh; logs timestamped forecasts pre-outcome & tracks rolling IC/Brier |
| **F: Portfolio Decision** | Optimize portfolio weights, concentration, opportunity cost | One-shot integer sizing at startup (`eval_bar_index=0`) | Event-triggered reassessment with anti-churn cost hurdles + full `RiskManager` & `RiskAgent` veto gate |
| **G: Execution** | Submit, stage, monitor fills, reconcile | Sequential immediate market buys only; no reconciler in CNC runner | Asynchronous lifecycle execution, spread/liquidity check, continuous `PositionReconciler` |
| **H: Position Monitoring** | Re-evaluate open thesis, downside, capital use | 60s MTM log print only (`portfolio_runner`) | Evaluates every open `PositionThesis` + hard stop/kill-switch continuously |
| **I: Evaluation & Learning** | Compare forecasts/decisions vs outcomes; attribution | Offline metrics + dashboard display | Continuous outcome matcher closing logged predictions against realized fills & feeding Loop J |
| **J: Adaptation** | Hypothesize, test (Train -> OOS), gate promotions | Manual CLI `upshot agents run-portfolio-cycle` | Triggered asynchronously by degradation/drift alerts; writes candidate evidence to `PromotionRegistry` & `MemoryAgent` (never auto-enables real money) |

---

## 4. Data & Infrastructure Gaps

1. **Zero Data Tier Separation & Calendar Awareness:** No centralized `DataHub` separating `historical_research`, `backtest_snapshot`, `live_market`, `broker_execution`, and `derived_features`. No NSE holiday calendar (`NSE_SESSION` only checks Mon–Fri and `09:15–15:30 IST`).
2. **Stale Fallback Execution Risk:** `portfolio_runner` uses `yfinance` `1m` fallback closes as simulated execution `reference_price` without checking candle timestamp age or volume > 0.
3. **Survivorship Bias & Universe Coverage:** `NIFTY50_UNIVERSE` covers 47/50 stocks using 2026 survivorship-biased membership across 2016–2026 backtests.
4. **Missing Market Context Feeds:** Sector mappings exist partially in watchlists for intraday (`_sector_map_from_watchlists()` in CLI — never passed to `portfolio_live`), and zero NSE sector indices (`^CNXBANK`, `^CNXIT`, etc.), corporate earnings dates, or bid-ask depth are ingested into live decisions.
5. **Unused Dependencies & Storage Split:** `.state/` (JSON), `.experiments/` (SQLite), `.memory/` (SQLite + JSON), `.reports/` (JSON/JSONL) sit across 4 silos while `SQLAlchemy`/`psycopg`/`redis` are installed yet unused.

---

## 5. ML & Pretrained Model Feasibility Research (8.0 GB Apple Silicon `arm64`)

Inspection of `.venv` confirmed **no ML or statistical packages are installed today**. Research evaluated lightweight CPU-compatible libraries against an **8.0 GB RAM MacBook budget** (leaving ~3–4 GB headroom for macOS, Python processes, dashboard, and Upstox/Yahoo buffers):

| Candidate | What It Predicts | Pretrained Weights? | Fine-Tuning Needed? | Estimated RAM & CPU Latency (`arm64`) | License | Suitability for NSE & Recommendation |
|---|---|---|---|---|---|---|
| **scikit-learn (`Ridge`, `LogisticRegression`, `HistGradientBoosting`, `CalibratedClassifierCV`, `IsolationForest`)** | Linear/tree baselines, calibrated directional prob, anomaly score | No (fast local walk-forward fit) | Yes (<1s fit on 2–5y NSE cross-sectional features) | **~40–120 MB RAM**, `<5 ms` inference for 75 stocks | BSD-3 | **TIER 1 (ADOPT IMMEDIATELY — Phase 4):** Mandatory interpretable baseline + probability calibration + anomaly detection. |
| **LightGBM (`lightgbm`)** | Cross-sectional 5d/21d excess return rank, directional prob, quantile bounds (P10/P50/P90) | No (walk-forward fit on causal tabular features) | Yes (`1–4s` rolling retrain) | **~80–200 MB RAM**, `<10 ms` inference across 75 stocks | MIT | **TIER 1 (ADOPT IMMEDIATELY — Phase 4):** Best accuracy-to-compute ratio for tabular NSE equity alpha & cost-hurdle prediction. |
| **Statsmodels / SciPy (`statsmodels`, `scipy`)** | EWMA/GARCH-like volatility, ADF/cointegration (pairs), OLS, statistical tests (`t-stat`, Deflated Sharpe) | N/A (statistical models) | Analytical / fast MLE | **~50–100 MB RAM**, `<20 ms` | BSD-3 | **TIER 1 (ADOPT IMMEDIATELY — Phase 4):** Essential for pairs cointegration, vol forecasting, and overfitting guards. |
| **HMM / Change-Point (`hmmlearn` / `ruptures`)** | Probabilistic latent regime posteriors `P(Bull/Stress/Bear)` & structural break detection | No (fit on daily benchmark/breadth) | Fast fit (`<1s` EM / PELT) | **~50–100 MB RAM**, `<10 ms` | BSD-3 / BSD-2 | **TIER 1 (ADOPT — Phase 2/4):** Directly solves deterministic 4-regime rigidity (`CRIT-011`). |
| **XGBoost / CatBoost** | Alternative gradient-boosted trees for ensemble diversity | No | Yes (`2–8s` rolling fit) | **~150–300 MB RAM** | Apache 2.0 | **TIER 2 (BENCHMARK ONLY IF NEEDED):** Test against LightGBM; retain only if OOS ensemble stacking improves Sharpe/Brier. |
| **Amazon Chronos-Bolt (`tiny` 9M / `mini` 20M via ONNX/CPU)** | Zero-shot univariate multi-step price/return quantile distributions (`[0.1, 0.5, 0.9]`) | **Yes** (`amazon/chronos-bolt-tiny` ~36 MB, `mini` ~80 MB weights) | Zero-shot (calibration recommended) | **~350–700 MB RAM**, ~50–150 ms/batch CPU (~250x faster than original Chronos) | Apache 2.0 | **TIER 2 (BENCHMARK WITH SKEPTICISM):** Univariate price-only TS foundation models often underperform cross-sectional tabular GBDTs on noisy daily NSE returns; benchmark strictly vs Ridge + LightGBM before keeping. |
| **Amazon Chronos-2 (120M)** | Multivariate / covariate-informed zero-shot forecasting | **Yes** (~480 MB weights) | Zero-shot | **~1.2–1.8 GB RAM** with PyTorch runtime | Apache 2.0 | **TIER 3 (DEFER ON 8 GB MAC):** Tight memory headroom when running alongside continuous loops & dashboard. |
| **Google TimesFM 2.0/2.5 (200M–500M)** | Patch-based univariate quantile forecasting | **Yes** (~800 MB–2.0 GB weights) | Zero-shot | **~1.5–3.5 GB RAM** (`pytorch`/`mlx`) | Apache 2.0 | **TIER 3 (DO NOT INSTALL BY DEFAULT):** Exceeds comfortable 8 GB live multi-loop RAM budget with unverified NSE alpha edge. |
| **TabPFN v2** | In-context tabular regression/classification on small tables | **Yes** | Forward pass over context matrix | Scales quadratically with context rows (`1–3+ GB RAM` on CPU) | Prior Labs License (check commercial) | **TIER 3 (DEFER):** Slower inference & quadratic attention RAM growth makes rolling 75-stock backtests heavy on 8 GB CPU. |

**Key ML Rule:** Never install `torch` / `chronos` / `timesfm` into core runtime until the `scikit-learn` + `lightgbm` + `hmmlearn` Tier-1 stack is benchmarked on purged NSE walk-forward splits (~300 MB total footprint).

---

## 6. Target Multi-Agent & Event-Loop Architecture

```mermaid
flowchart TD
    subgraph DATA_BUS["Loop A & B: Data + Understanding Spine"]
        DATA_HUB["Unified DataHub<br/>(Historical | Live REST/WS | Calendar | Hygiene)"]
        MKT_INTEL["Agent 1: Market Intelligence<br/>(HMM Regime Probs, Breadth, Sectors, Vol, Liquidity)"]
    end

    subgraph EVENT_BUS["In-Process AsyncEventBus + SQLite WAL Knowledge DB"]
        BUS["Typed Events: Opportunity / Research / Forecast / Proposal / RiskVeto / Fill / Thesis / Attribution"]
        MEM_DB["Unified SQLite WAL Memory & Registries<br/>(Decisions, Hypotheses, Pre-Outcome Predictions, Theses, Models, Strategies)"]
    end

    subgraph RESEARCH_PIPE["Loops C, D, E: Discovery -> Research -> Competition -> Prediction"]
        DISC["Agent 2: Opportunity Discovery<br/>(Multi-horizon scanner -> Candidates, NEVER orders)"]
        RES["Agent 3: Stock Research<br/>(Peer/Sector RS, Volume, Liquidity, Downside)"]
        STRAT["Agent 4: Strategy Intelligence<br/>(Unified CNC + Intraday Competition & EV Hurdle)"]
        PRED["Agent 5: Prediction & Model Ensemble<br/>(Tier-1 CPU: Ridge + LightGBM + HMM + Drift Monitor)"]
    end

    subgraph DECISION_EXEC["Loops F, G, H: Portfolio -> Risk Veto -> Execution -> Thesis"]
        PORT["Agent 6: Portfolio Intelligence<br/>(Sector, Corr, Vol-Target, Cash Opt, Opp Cost)"]
        RISK["Agent 7: Risk Intelligence + Hard RiskManager / KillSwitch<br/>(FINAL INDEPENDENT VETO)"]
        EXEC["Agent 8: Execution Intelligence + OrderManager<br/>(Limit/Market, Provenance, Broker Reconciliation)"]
        POS["Agent 9: Position Intelligence<br/>(Continuous Thesis Reassessment + Trailing Stops)"]
    end

    subgraph LEARNING["Loops I & J: Attribution -> Offline Validation -> Gated Promotion"]
        ATTR["Agent 10: Performance & Attribution<br/>(Pre-Outcome Forecast Check, Cost/Slippage, Skill vs Luck)"]
        ADAPT["Agent 11: Research & Adaptation<br/>(EvaluationAgent + RepairAgent + PromotionRegistry Sandbox Gate)"]
    end

    DATA_HUB --> BUS
    MKT_INTEL --> BUS
    BUS --> DISC --> RES --> STRAT
    PRED --> STRAT
    STRAT -->|"25-Field TradeDecisionRecord"| PORT --> RISK
    RISK -->|"APPROVED ONLY"| EXEC --> POS
    EXEC --> ATTR
    POS --> BUS
    ATTR --> ADAPT
    ADAPT -->|"Validated Only (No Direct Live Rewrite)"| MEM_DB
    BUS <--> MEM_DB
```

### Target 25-Field Trade Decision & Reassessment Sequence

```mermaid
sequenceDiagram
    participant LoopC as Agent 2: Discovery
    participant LoopD as Agents 3 & 4: Research + Strategy
    participant LoopE as Agent 5: ML Ensemble
    participant LoopF as Agent 6: Portfolio
    participant Risk as Agent 7: Risk + KillSwitch
    participant Exec as Agent 8: Execution
    participant Pos as Agent 9: Position Thesis

    LoopC->>LoopD: OpportunityDiscovered (symbol, horizon, catalyst, rationale)
    LoopD->>LoopE: Request calibrated E[r], P(win), vol, uncertainty
    LoopE-->>LoopD: Timestamped Forecast (logged pre-outcome to Memory DB)
    LoopD->>LoopD: Compete eligible strategies net of Upstox fees + slippage
    alt Expected Net Return <= 0 or Invalidation Failed
        LoopD-->>LoopF: Decision = REJECT / WAIT (recorded with rationale)
    else Edge > Cost Hurdle
        LoopD->>LoopF: Candidate Proposal (25-field TradeDecisionRecord)
        LoopF->>Risk: Size-adjusted Proposal (sector, corr, cash, opp-cost checked)
        alt Risk/Exposure/Staleness/KillSwitch Violation
            Risk-->>LoopF: VETO -> REJECT (cannot be bypassed)
        else Approved
            Risk->>Exec: Execute Approved Intent (market/limit, max qty)
            Exec->>Pos: Open PositionThesis (entry thesis + invalidation conditions)
            Pos->>LoopF: Loop H Continuous Reassessment (HOLD / REDUCE / SELL / REASSESS)
        end
    end
```
