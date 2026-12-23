# Transformation Roadmap: Phased Engineering Execution Plan (Phases 1–7)

**Audit Date:** 2026-12-17  
**Operating Envelope:** Python `3.11+`, Apple Silicon `8.0 GB` RAM local workstation, Upstox Sandbox (`UPSTOX_SANDBOX=true` enforced until explicit Phase-7/Phase-5 human sign-off).  
**Core Mandate:** Build incrementally, test every module offline and in replay, preserve existing working functionality (`.state/`, `backtesting/`, `OrderManager`, `RiskManager`), and never promote or claim profitability without OOS + cost evidence.

---

## Phase Overview & Resource Budget

| Phase | Core Objective | Memory Budget Overhead | Primary Critical Bugs Addressed |
|---|---|---:|---|
| **Phase 1** | Reliable Quantitative Foundation | `< 50 MB` | `CRIT-001`..`CRIT-010`, `CRIT-014` |
| **Phase 2** | Continuous Event-Driven Loops & Knowledge Spine | `< 100 MB` | `CRIT-007`, `CRIT-011`, `CRIT-012` |
| **Phase 3** | Opportunity Discovery, Research & Competing Strategies | `< 100 MB` | `CRIT-009`, `CRIT-011` |
| **Phase 4** | Lightweight CPU Predictive Model Ensemble (`ml/`) | `< 350 MB` (total runtime `< 1.2 GB`) | `CRIT-013` |
| **Phase 5** | Portfolio Optimization & Live Position Thesis Intelligence | `< 100 MB` | `CRIT-010` + Thesis Persistence |
| **Phase 6** | Autonomous Attribution, Pre-Outcome Learning & Adaptation | `< 100 MB` | Loop I -> Loop J closed feedback |
| **Phase 7** | Extended Upstox Sandbox Validation & Readiness Dossier | Full stack `< 1.5 GB` | Multi-week operational reliability |

---

## PHASE 1 — RELIABLE QUANTITATIVE FOUNDATION

**Objective:** Eliminate all `P0`/`P1` risk-bypass, schedule-restart, data-staleness, and reconciliation holes identified in `CRITICAL_BUG_REGISTER.md` before enabling autonomous loops, and lay down unified contracts (`DataHub`, `TradeDecisionRecord`, `StrategyRegistry`, `ModelRegistry`).

### Concrete Engineering Tasks
1. **Commit clean Phase 0 baseline (`CRIT-014`)** and align `configs/default.yaml` / `dashboard/README.md`.
2. **Harden CNC Portfolio Risk & Rebalance Integrity (`CRIT-001`, `CRIT-002`, `CRIT-003`, `CRIT-004`, `CRIT-008`, `CRIT-010`):**
   - Wire explicit sector map (`strategies/portfolio/sectors.py`) for all `NIFTY75` symbols + `GOLDBEES.NS` into `portfolio_live` and enforce `RiskManager.validate_order()` on every `PortfolioRebalancePlanner` BUY leg.
   - Persist last rebalance date/bar metadata alongside `.state/portfolio_state.json` so mid-month restarts resume cleanly without resetting `eval_bar_index=0`.
   - Upgrade idempotency key from daily `cnc-{date}-{sym}-{side}` to decision-scoped `cnc-{date}-{decision_id[:8]}-{sym}-{side}`.
   - Add live `KillSwitch`, drawdown/crash-regime guard, and `PositionReconciler.reconcile_with_order_ledger()` checks inside `monitor_portfolio_session()`.
   - Redistribute unspent integer-lot budget cleanly when high-priced stocks hit `zero_integer_qty` (within risk & exposure caps).
3. **Unified Data Abstraction & Provenance (`CRIT-005`, `CRIT-006`, `backend/marketdata/hub.py`):**
   - Switch `fetch_live_marks()` from 48 sequential `broker.get_quote()` calls to batched `UpstoxClient.get_quotes()` with chunking (`<=50` keys per request).
   - Enforce timestamp freshness (`max_data_age_seconds`) and non-zero volume validation on `yfinance` fallback before permitting simulated `reference_price` fills.
   - Separate explicit `DataTier` labels (`HISTORICAL_RESEARCH`, `BACKTEST_SNAPSHOT`, `LIVE_MARKET`, `BROKER_EXECUTION`, `DERIVED_ANALYTICS`) and add NSE exchange holiday calendar (`backtesting/session.py`).
4. **Structured Decision & Registry Contracts (`agents/contracts.py`, `ml/registry.py`):**
   - Define the 25-field `TradeDecisionRecord` schema (`BUY / SELL / HOLD / WAIT / REDUCE / REJECT / REASSESS` + gross return, cost breakdown, expected net return, uncertainty, invalidation conditions, risk veto reason).
   - Define `ModelRegistry` alongside a unified `StrategyRegistry` catalog covering both CNC portfolio and intraday strategies.

### Exit Gates (Verification)
- Automated regression tests proving banking concentration >40% is blocked (`CRIT-001`), mid-month restart skips spurious rebalance (`CRIT-003`), intraday kill-switch halts CNC loop (`CRIT-002`), stale fallback prices trigger `STALE_DATA` rejection (`CRIT-006`), and batched `get_quotes()` works (`CRIT-005`).
- Zero regressions across existing 205 tests + `ruff` + `mypy --strict`.

---

## PHASE 2 — CONTINUOUS INTELLIGENCE INFRASTRUCTURE

**Objective:** Replace one-shot/CLI silos with an in-process `asyncio` event-driven network (`Loops A–J` runtime skeleton) and unified SQLite WAL knowledge spine (`.memory/knowledge.db`), runnable comfortably in `<250 MB` RAM on 8 GB macOS.

### Concrete Engineering Tasks
1. **Typed Event Schema & `AsyncEventBus` (`backend/runtime/bus.py`, `events.py`):**
   - Every event carries `(event_id, timestamp, source_agent, priority, dedup_key, expires_at, instrument, market_context, evidence, confidence, hypothesis, proposed_action, risk_assessment, dependencies, invalidation)`.
   - Priority queue, deduplication window, dead-letter capture, graceful shutdown, and replay persistence via SQLite WAL (optional Redis Streams adapter disabled by default to avoid mandatory Docker/Redis daemon overhead).
2. **Unified Persistent Knowledge & Memory Store (`database/store.py` reusing `agents/memory.py`):**
   - Unify decisions, hypotheses, research findings, 25-field `TradeDecisionRecord` logs, pre-outcome predictions, and open `PositionThesis` state into `.memory/knowledge.db` (SQLite WAL mode).
3. **Continuous Loop A & Loop B Implementation (`Loops A–J` Runtime Coordinator `backend/runtime/coordinator.py`):**
   - **Loop A (Data Acquisition):** Async poller + optional Upstox WebSocket Market Data v3 adapter (`backend/marketdata/upstox_live.py`, fixing `CRIT-007`), publishing validated tick/candle/snapshot events and triggering `STALE_DATA` alerts.
   - **Loop B (Market Understanding):** Probabilistic market intelligence computing Nifty/India cross-asset state, market breadth (`% > SMA50/SMA200`, adv/dec), NSE sector index strength (`^CNXBANK`, `^CNXIT`, `^CNXAUTO`, `^CNXPHARMA`, etc.), rolling cross-asset correlation, and CUSUM/rolling change-point detection — unifying `CRIT-011`.
4. **Live Dashboard Extension:** Surface real-time Event Bus health, Market Intelligence probabilities, and latest `TradeDecisionRecord` stream (including `WAIT` / `REJECT` explanations) on `http://127.0.0.1:8050`.

### Exit Gates
- Multi-loop asyncio runtime runs continuously over simulated replay + live market ticks without deadlock, drops stale events cleanly, deduplicates bursts, persists & restores knowledge state across restart, and passes stress/concurrency tests.

---

## PHASE 3 — OPPORTUNITY DISCOVERY, STOCK RESEARCH & COMPETING STRATEGIES

**Objective:** Separate discovery from research, strategy selection, and trading so passing a single SMA/momentum rule never blindly fires an order.

### Concrete Engineering Tasks
1. **Agent 2: Opportunity Discovery Agent (`agents/discovery.py`, Loop C):**
   - Scans expanded liquid NSE universe (`NIFTY75` + sector ETFs) across multiple horizons (`intraday_5m_15m`, `swing_3d_21d`, `trend_21d_63d`):
     - Relative-strength acceleration vs Nifty & sector index
     - Volume-price breakout & contraction (NR7 / BB squeeze)
     - Controlled pullback within primary uptrend
     - Unusual volume/liquidity anomalies & extreme cross-sectional reversals
   - Emits prioritized `OpportunityCandidate` events with explicit **investigation rationale** — **never orders**.
2. **Agent 3: Stock & Asset Research Agent (`agents/stock_research.py`):**
   - Investigates each candidate thoroughly: peer/sector relative strength, trend multi-timeframe alignment, volume confirmation, average daily turnover/impact liquidity check, downside tail behavior (`CVaR 95%`, max historical 5d drop), corporate/dividend/earnings proximity flags (when available), explicitly tagging `VERIFIED_FACT` vs `MODEL_ESTIMATE` vs `HYPOTHESIS`.
3. **Agent 4: Unified Strategy Intelligence Agent (`agents/strategy_intel.py`, Loop D):**
   - Bridges both daily multi-asset sleeves (`vol_scaled_momentum`, `portfolio_breakout`, `pullback_in_trend`, `sector_rotation`) and intraday/pair strategies (`opening_range_breakout`, `donchian_breakout`, `vwap_mean_reversion`, `rsi_mean_reversion`, `pairs_trading`).
   - Evaluates competing strategies per candidate against current probabilistic market regime, historical strategy edge in similar conditions, downside invalidation level, and **Upstox MIS vs CNC expected net value**:
     $$\text{Expected Net Return} = E[R_{\text{gross}}] - (\text{Brokerage} + \text{Statutory} + \text{Slippage})$$
   - Explicitly picks `best_strategy`, `WAIT` (e.g., wait for pullback / higher volume), or `REJECT` (edge < cost hurdle), logging full 25-field `TradeDecisionRecord`.

### Exit Gates
- Replay verification demonstrating candidates being promoted to `StrategySelection`, explicitly put on `WAIT`, or explicitly `REJECT`ed with clear net-EV-after-cost explanations matching Section 14 of the Master Directive.

---

## PHASE 4 — PREDICTIVE MODEL ENSEMBLE (`ml/`)

**Objective:** Research, implement, walk-forward benchmark, and calibrate lightweight CPU models in `ml/` that demonstrably add OOS predictive value beyond naive baselines on NSE data within 8 GB RAM.

### Concrete Engineering Tasks
1. **Install & Pin Tier-1 CPU Scientific Stack:**
   - Add `scikit-learn`, `lightgbm`, `scipy`, `statsmodels`, `hmmlearn`, `ruptures` to `pyproject.toml` (~300 MB total RAM overhead; zero heavy deep-learning frameworks by default).
   - Benchmark optional `chronos-forecasting` (`amazon/chronos-bolt-tiny`) in an isolated optional extra (`[ml-tsfm]`) only if it beats Tier-1 tabular baselines OOS within `<700 MB` RAM.
2. **Leak-Free Feature & Target Engineering (`ml/features.py`):**
   - Cross-sectional & macro-conditioned features strictly shifted/causal at bar `t`: multi-horizon returns (`5d..252d`), volatility ratios (`20d/63d/126d`), volume Z-scores, distance from 52w high, beta & residual momentum vs Nifty/Sector, regime probabilities.
   - Targets aligned cleanly to forward `5d`/`21d` excess return & hit direction (`t+1 open -> t+1+H close`).
3. **Agent 5: Model Ensemble, Calibration & Drift Monitoring (`ml/models/`, `ml/ensemble.py`, `ml/drift.py`, Loop E):**
   - **Baseline:** Regularized Ridge / Logistic Regression (`scikit-learn`).
   - **Directional & Quantile GBDT:** `LightGBM` (`LGBMClassifier` + quantile `P10/P50/P90` regressors).
   - **Regime & Anomaly:** 3-state Gaussian HMM (`hmmlearn`) + `IsolationForest` microstructure/volume-price anomaly detector.
   - **Calibration:** Out-of-fold Isotonic / Platt probability calibration; log Brier score & Expected Calibration Error (ECE).
   - **Regime-Dependent Weighting & Drift:** Combine models only via empirical OOS validation weights; monitor Population Stability Index (PSI) and rolling 60-day Information Coefficient (IC); **automatically down-weight/mute any model whose rolling OOS IC collapses.**
4. **Pre-Outcome Prediction Logging:** Every prediction `(model_id, version, symbol, horizon, p_up, expected_ret, p10, p90, uncertainty, timestamp)` is written to `.memory/knowledge.db` **before** the outcome bar closes.

### Exit Gates (`docs/MODEL_EVALUATION.md`)
- Strict purged/embargoed walk-forward evaluation over 10y NSE data proving whether Ensemble beats Ridge/Rule baselines on Information Coefficient (IC), Brier score, and net portfolio Sharpe after Upstox costs. **Any model failing to beat the baseline is automatically excluded (`ModelStatus.REJECTED`).**

---

## PHASE 5 — PORTFOLIO, POSITION THESIS & EXECUTION INTELLIGENCE

**Objective:** Replace mechanical slot sizing and passive MTM holding with continuous portfolio risk budgeting, active thesis reassessment, and smart order execution.

### Concrete Engineering Tasks
1. **Agent 6: Portfolio Intelligence Agent (`agents/portfolio_intel.py`, Loop F):**
   - Compares current inverse-volatility allocation against constrained Minimum-Correlation / Volatility-Targeting / Risk-Parity optimizers on historical walk-forward (keeping whichever maximizes OOS Calmar/Sortino net of turnover).
   - Evaluates sector exposure caps (`<=30–35%` per sector), rolling pairwise correlation clusters, available cash deployment (re-allocating `zero_integer_qty` remnants cleanly), and opportunity cost of rotating weak holdings into stronger candidates.
2. **Agent 7: Independent Risk Veto Boundary:** Hard enforcement of `RiskManager`, VaR/Expected Shortfall limits, correlation concentration, gap/earnings event risk, model uncertainty caps, and `KillSwitch`.
3. **Agent 8: Execution Intelligence Agent (`agents/execution_intel.py`, Loop G):**
   - Inspects spread/volume/time-of-day microstructure (`09:15–09:30` opening noise vs liquid mid-session) to choose `MARKET` vs `LIMIT` (with timeout fallback/cancel), staged slicing when volume is thin, and continuous `PositionReconciler` synchronization.
4. **Agent 9: Position Intelligence Agent (`agents/position_intel.py`, Loop H):**
   - Creates a persistent `PositionThesis` on every open trade (entry rationale, expected return/horizon, invalidation price & regime triggers, hard protective stop).
   - Continuously re-evaluates whether the thesis holds, expected net remaining reward justifies holding cost vs cash/candidates, and triggers `HOLD / REDUCE / EXIT / REASSESS` alongside hard stops.

### Exit Gates
- Multi-year simulation + replay tests showing reduced sector concentration, elimination of `>40%` unintended idle cash traps during bull regimes, automatic exit on thesis invalidation, and clean `Limit`/`Market` lifecycle handling.

---

## PHASE 6 — ATTRIBUTION, LEARNING & CONTROLLED ADAPTATION

**Objective:** Close the learning loop (Loops I & J) so every forecast, decision, cost estimate, and trade teaches the system safely without uncontrolled live self-modification.

### Concrete Engineering Tasks
1. **Agent 10: Performance & Attribution Agent (`agents/attribution.py`, Loop I):**
   - Matches logged pre-outcome predictions (`Loop E`) against realized forward returns & actual/simulated fills (`Loop G`).
   - Decomposes P&L into: **Market Beta vs Sector Alpha vs Selection Skill vs Strategy Timing vs Execution Slippage & Statutory Fees**.
   - Flags statistical regime-specific degradation (e.g., "Momentum underperforming in choppy high-vol reversals") directly into `MemoryAgent`.
2. **Agent 11: Research & Adaptation Agent (Upgrade `agents/orchestrator.py`, `evaluation_agent.py`, `repair_agent.py`, Loop J):**
   - Triggered automatically by Loop I degradation or drift alerts (rather than manual CLI only).
   - Generates hypotheses excluding already-failed fingerprints in `MemoryAgent`, runs Train -> Purged Walk-Forward -> OOS Validation backtests, compares against incumbent baseline with multiple-testing (Deflated Sharpe / Bonferroni) adjustment, and promotes winners **only up to `PAPER_TRADING` (`PromotionRegistry`)** — never modifying live capital execution without human sign-off.

### Exit Gates
- End-to-end automated integration test simulating strategy degradation -> Loop I diagnosis -> Loop J repair hypothesis -> OOS validation -> Memory update + rejected/promoted gate audit trail.

---

## PHASE 7 — EXTENDED SANDBOX VALIDATION & REAL-CAPITAL READINESS

**Objective:** Validate the complete autonomous multi-loop system in Upstox Sandbox over an extended multi-week live market campaign before considering any Phase-5 live pilot.

### Verification Campaign Metrics & Deliverables
1. Minimum **2–4 weeks** continuous Upstox Sandbox live market execution during NSE `09:15–15:30 IST` sessions with real-time dashboard monitoring (`http://127.0.0.1:8050`).
2. Audit decision logs across all 7 outcomes (`BUY`, `SELL`, `HOLD`, `WAIT`, `REDUCE`, `REJECT`, `REASSESS`), verifying zero data-leakage, zero risk-veto bypasses, `< 1.5 GB` peak RAM stability on 8 GB macOS, graceful recovery from network/OAuth/Yahoo outages, and `100%` order-ledger reconciliation (`discrepancy = 0.0`).
3. Verify predicted vs realized calibration (Brier/IC), strategy attribution, and execution cost accuracy before preparing a human review checklist under `risk/readiness.py` (`LiveApprovalManager`). **No automatic transition to real capital.**
