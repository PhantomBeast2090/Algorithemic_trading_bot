# UPSHOT — Unified Autonomous Multi-Horizon Target Architecture

**Architecture Version:** v2.0 Blueprint  
**Core Mandate:** **ONE ACCOUNT, ONE CAPITAL LEDGER, ONE CONSOLIDATED POSITION VIEW, ONE RISK AUTHORITY** driving two specialized engines (**Engine A: Intraday**, **Engine B: Swing**) through an event-driven multi-agent intelligence network (**Loops A–J**) optimized for maximum absolute net returns after costs under strict deterministic risk constraints.

---

## 1. High-Level System Architecture

```mermaid
flowchart TD
    MKT["NSE Market and Broker APIs (Upstox REST + WSS v3)"] --> HUB["Unified LiveMarketDataHub (Loop A)"]
    HUB -->|Ticks In-Memory Stream| ENG_A["Engine A: Intraday (MIS / 1m-5m)"]
    HUB -->|Snapshot and Candle Events| BUS["AsyncEventBus (Prioritized + Coalesced)"]
    BUS --> L_B["Loop B: Market Intelligence (MarketState)"]
    BUS --> L_C["Loop C: Opportunity Intelligence (Intraday + Swing Scanners)"]
    L_B --> L_D["Loop D: Predictive Service (CPU ML + Calibrated Vol/Regime)"]
    L_C --> L_D
    L_D --> L_E["Loop E: Strategy Intelligence (Horizon-Scoped Competition)"]
    L_E --> DEC["Loop F: Central Decision Engine (TradeDecisionRecord v2)"]
    L_H["Loop H: Position Intelligence (Living Thesis Monitor)"] --> DEC
    ALLOC["Unified CapitalAllocator and AccountLedger (SQLite WAL)"] <--> DEC
    RISK["Independent RiskAuthority and KillSwitch (Non-Bypassable)"] <--> DEC
    DEC -->|Approved Intraday Intent| ENG_A
    DEC -->|Approved Swing Intent| ENG_B["Engine B: Swing (CNC / Multi-Day)"]
    ENG_A --> EXEC["Loop G: Unified ExecutionService and State Machine"]
    ENG_B --> EXEC
    EXEC --> MKT
    EXEC --> RECON["Broker and Ledger Reconciler"]
    RECON --> ALLOC
    RECON --> RISK
    EXEC --> L_I["Loop I: Performance Attribution"]
    L_I --> L_J["Loop J: Learning and Drift Governance (Approval-Gated)"]
    MEM["SQLite WAL Unified State and Knowledge Store"] <--> ALLOC
    MEM <--> DEC
    MEM <--> L_H
    MEM <--> L_I
```

---

## 2. Core Architectural Design Decisions

### 2.1 Single Canonical Instrument Identity
- **Canonical Key:** Every internal position, ledger lot, reservation, risk check, and order uses the canonical Upstox instrument key (`NSE_EQ|INE...`, plus `NSE_INDEX|Nifty 50` etc.), backed by a bidirectional `InstrumentRegistry` loaded from Upstox's NSE instrument master + verified mappings (`ISIN`, NSE trading symbol, `yfinance` symbol, lot size, tick size, SEBI sector).
- Eliminates the current mismatch where Intraday stores `NSE_EQ|INE090A01021` and Swing stores `ICICIBANK.NS`.

### 2.2 Unified Account Ledger & Capital Reservation (`SQLite WAL`)
Replaces both `.state/engine_state.json` and `.state/portfolio_state.json` with a single transactional SQLite WAL database (`.state/upshot_account.db`) managed by `UnifiedAccountStore` under explicit ACID transactions:

| Table | Responsibility | Ownership & Concurrency Rule |
|---|---|---|
| `account_ledger` | Single source of truth for `starting_cash`, `settled_cash`, `realized_pnl`, `peak_equity`, `daily_start_equity` | Mutated only inside ACID commit when orders reserve/release cash or fill |
| `capital_reservations` | Locks cash for `PENDING`/`OPEN` BUY orders (`reservation_id`, `decision_id`, `engine`, `canonical_token`, `reserved_inr`, `status`: `LOCKED`/`CONSUMED`/`RELEASED`) | Prevents concurrent Intraday and Swing signals from double-spending the same rupee |
| `positions` | Consolidated holdings keyed by `(canonical_token, product_type)` (`MIS` vs `CNC`) with `quantity`, `avg_entry_price`, `entry_cost`, `stop_price`, `engine`, `thesis_id` | Distinct `MIS` and `CNC` rows allow attribution while `RiskAuthority` sums net & gross exposure per `canonical_token` and sector across both |
| `orders` | Persistent lifecycle state (`client_order_id`, `idempotency_key`, `decision_id`, `reservation_id`, `canonical_token`, `product`, `fill_source`, `broker_avg_price`, `sim_fill_price`, `status`, `attempts`) | Single long-lived `ExecutionService` process; survives crash/restart idempotently |
| `position_theses` | Living trade thesis per open position (`thesis_id`, `decision_id`, `origin_strategy`, `entry_hypothesis`, `expected_net_return_pct`, `invalidation_rules_json`, `max_hold_until`, `last_reassessed_at`, `action_recommended`) | Updated continuously by Loop H (`PositionIntelligenceAgent`) |
| `trade_decisions` | Upgraded `TradeDecisionRecord` v2 covering proposal -> governance -> execution -> attribution | Immutable audit trail linking every order & outcome back to its intelligence evidence |

**Available Buying Power Formula (Non-Bypassable):**
`available_cash = settled_cash - sum(capital_reservations.reserved_inr WHERE status = 'LOCKED')`  
Optional soft engine sleeve budgets (e.g., max 30% intraday, 70% swing, or dynamic reallocation toward higher risk-adjusted expected net return) are configurable inside `CapitalAllocator`, while hard account cash is never exceeded.

---

## 3. Two Specialized Trading Engines + Shared Intelligence Core

### Engine A — Intraday (`MIS` / `ProductType.INTRADAY`)
- **Mandate:** Capture 1m/5m/15m intraday directional momentum, breakout retests, opening-range expansion, and VWAP mean-reversion opportunities; mandatory square-off at `15:15 IST` (no accidental overnight carry).
- **Evolution from Existing Code:** Reuses `LiveTradingEngine`, `CandleAggregator`, `AdaptiveSelectorStrategy` (`strategies/selector.py`), `CostModel.upstox_intraday()`, and existing intraday strategies (`opening_range_breakout`, `vwap_mean_reversion`, `rsi_mean_reversion`, `donchian_breakout`, `ema_trend_following`, `volume_volatility_breakout`, `pairs_trading`).
- **Required Upgrades:**
  - Receives live ticks from `UpstoxLiveProvider` (WSS v3) with `QuotePollingProvider` strictly as automatic degraded fallback.
  - Consumes intraday regime + relative-volume/gap scanner (`IntradayOpportunityScanner`) and intraday ML signal-quality filter instead of running one static CLI strategy on one fixed watchlist.
  - Submits trade intents asynchronously via `CentralDecisionEngine` rather than blocking inside `on_tick()`.

### Engine B — Swing (`CNC` / `ProductType.DELIVERY`)
- **Mandate:** Capture multi-day (3 to 30 trading days) cross-sectional residual/rotational, pullback-continuation, volatility-contraction breakout, and post-earnings/mean-reversion opportunities net of CNC statutory + DP costs (`~0.24% + ₹23.60 DP`).
- **Evolution from Existing Code:** Reuses `CostModel.upstox_delivery()`, `PortfolioRebalancePlanner`, `PortfolioMetadataStore` (migrated to SQLite), and defensive guardrails (`monitor_portfolio_session` trailing stops, drawdown guard, crash exit).
- **Required Upgrades:**
  - Replaces static 21-day calendar lock (`eval_bar_index % 21 == 0`) with **event-driven + scheduled evaluation**: exits/rotations happen whenever `PositionIntelligence` detects thesis invalidation or superior risk-adjusted opportunity, subject to minimum net-benefit hurdle above CNC turnover costs.
  - Replaces survivorship-biased 47-stock list with PIT-verified liquid NSE universe + NSE corporate-event/earnings blackout guards.
  - Replaces hardcoded `expected_swing_gross_return_pct = 2.5` with calibrated `PredictiveService` forecasts + cost-aware `StrategyIntelligence`.

### Clean Separation vs. Shared Services
| Dimension | Engine A (Intraday) | Engine B (Swing) | Shared Account-Wide Layer |
|---|---|---|---|
| **Product / Settlement** | `ProductType.INTRADAY` (`I`), T+0 square-off `15:15 IST` | `ProductType.DELIVERY` (`D`), multi-day CNC holding | `UpstoxBrokerAdapter` + `ExecutionService` |
| **Strategy Registry** | Intraday registry (`1m`/`5m`/`15m`/`1h`) | Swing registry (`1d`/`1h`, multi-day alpha) | `StrategyIntelligence` competition interface |
| **Cost Schedule** | `CostModel.upstox_intraday()` | `CostModel.upstox_delivery()` (incl. ₹20+GST DP) | `CostModel` interface |
| **Monitoring Cadence** | Sub-second tick stops + bar closes | Tick protective stops + 5m/1h/daily thesis re-eval | `PositionIntelligenceAgent` (Loop H) |
| **Capital & Risk** | Requests cash reservation from shared pool | Requests cash reservation from shared pool | **Single `AccountLedger`, `CapitalAllocator`, `RiskAuthority`, `KillSwitch`** |

---

## 4. Loops A–J Event-Driven Network & Anti-Storm Safeguards

```mermaid
flowchart LR
    A["Loop A: DataHub and WSS v3"] -->|In-Memory RingBuffer| H["Loop H: Position Stop and Thesis Check"]
    A -->|Coalesced Snapshots Priority 2-5| B["Loop B: Market Understanding"]
    B -->|Regime/Breadth/Anomaly Events| C["Loop C: Opportunity Discovery"]
    C -->|Top Ranked Candidates| D["Loop D: Predictive ML Ensemble"]
    D -->|Calibrated Forecasts| E["Loop E: Strategy Selection"]
    E -->|Trade Proposals| F["Loop F: Central Decision Engine"]
    H -->|HOLD/REDUCE/EXIT/ROTATE| F
    F -->|Risk-Approved Reserved Orders| G["Loop G: Async Execution Engine"]
    G -->|Fills and Reconciled Outcomes| I["Loop I: Performance Attribution"]
    I -->|Calibration and Drift Metrics| J["Loop J: Learning and Adaptation Gate"]
```

### Loop Ownership, Event Priorities & Storm Controls
| Loop | Component | Cadence / Trigger | Emitted / Consumed Events | Anti-Storm / Isolation Control |
|---|---|---|---|---|
| **A** | `DataAcquisitionLoop` + `LiveMarketDataHub` | WSS v3 real-time ticks (in-memory only!) + 1m/5m candle close + 30s snapshot | Emits `MARKET_CANDLE_CLOSED`, `MARKET_SNAPSHOT_READY` (compact ID ref, NOT raw Python object!), `DATA_SOURCE_DEGRADED` | **Never writes raw ticks to SQLite WAL.** Updates in-memory `RingBuffer` / L1 mark cache directly; WAL stores only snapshots, candles, and alerts |
| **B** | `ContinuousMarketIntelligenceAgent` | On candle close / snapshot / data-health change | Maintains `MarketState` (`intraday_state` + `swing_state`); emits `MARKET_REGIME_CHANGED`, `VOLATILITY_EXPANSION_DETECTED`, `CORRELATION_BREAKDOWN`, `MARKET_ANOMALY_DETECTED` | Dedup window + minimum delta threshold before publishing regime change |
| **C** | `OpportunityDiscoveryAgent` (Dual Horizon) | Intraday: every 5m bar + volume surge; Swing: EOD + midday | Emits `OPPORTUNITY_CANDIDATE_DISCOVERED`, `OPPORTUNITY_INVALIDATED` | Top-K throttling (`max_candidates`), liquidity/spread pre-filter |
| **D** | `PredictiveIntelligenceService` | On `OPPORTUNITY_CANDIDATE_DISCOVERED` / open-position reassessment | Emits `PREDICTION_GENERATED`, `MODEL_DRIFT_WARNING` | Batch vector inference (<20 ms); never calls `OrderManager` |
| **E** | `StrategyIntelligenceAgent` | On candidate predictions or regime shift | Competes horizon-valid strategies + cross-challenges; emits `STRATEGY_PROPOSAL_GENERATED` / `WITHDRAWN` | Cooldown per `(symbol, horizon)` prevents repeated proposals for same unchanged bar |
| **F** | `CentralDecisionEngine` | On proposal or `THESIS_ACTION_REQUIRED` | Arbitrates competing intents, computes portfolio impact & opportunity cost, requests `CapitalAllocator` + `RiskAuthority`, creates `TradeDecisionRecord` v2 | **Single-threaded sequential arbiter lock per `canonical_token`** prevents conflicting BUY/SELL races |
| **G** | `ExecutionService` | On `DECISION_APPROVED` | Transitions `CapitalReservation`, places order via `UpstoxClient`, awaits WS/async status, updates `AccountLedger`, triggers reconciliation | Idempotency keys (`dec-{decision_id}-{leg}`), max retries on `RateLimitError`, zero auto-retry on `OrderAmbiguousError` |
| **H** | `PositionIntelligenceAgent` | Fast path: ticks vs stops; Slow path: 5m (MIS) / 15m-1d (CNC) thesis re-eval | Evaluates thesis validity, expected-return decay, regime shift, opportunity cost; emits `THESIS_REASSESSMENT` (`HOLD`, `REDUCE`, `EXIT`, `ROTATE`) | Strict anti-flip-flop hysteresis (cannot exit within N bars unless stop/invalidation hit; rotation requires net EV spread > 2x round-trip cost) |
| **I** | `PerformanceAttributionService` | On every `ORDER_FILLED` / `POSITION_CLOSED` / hourly MTM | Computes net P&L, cost drag, slippage error, forecast calibration (`Brier`/`MAE`), breakdown by engine/strategy/regime/model | Read-only analytical accumulator |
| **J** | `LearningGovernanceAgent` | End-of-day / weekly schedule | Diagnoses failure mode (`prediction` vs `timing` vs `strategy` vs `sizing` vs `execution` vs `data`), logs proposals | **Human/OOS Promotion Gate:** never mutates production strategy weights or risk limits without walk-forward validation + approval |

---

## 5. Central Decision Engine & `TradeDecisionRecord` v2 Lifecycle

Upgrades `agents/contracts.py:TradeDecisionRecord` into an authoritative lifecycle contract tracking all Section 7 attributes:
- **Opportunity & Evidence:** `decision_id`, `instrument_token`, `trading_symbol`, `horizon` (`INTRADAY`/`SWING`), `product_type` (`I`/`D`), `proposed_action` (`BUY`/`SELL`/`HOLD`/`WAIT`/`REDUCE`/`EXIT`/`REJECT`/`REASSESS`), `strategy_selected`, `opportunity_rank`, `market_state_version`, `sector_context`, `evidence_supporting`, `evidence_contradicting`.
- **Predictions & Uncertainty:** `expected_gross_return_pct`, `expected_net_return_pct`, `probability_positive`, `expected_adverse_move_pct`, `expected_volatility_pct`, `forecast_uncertainty_pct`, `model_agreement_score`, `model_predictions`.
- **Trade Plan:** `proposed_entry_price`, `entry_conditions`, `position_size_qty`, `position_notional_inr`, `stop_loss_price`, `invalidation_conditions`, `profit_taking_conditions`, `max_holding_until`, `estimated_charges_inr`, `estimated_slippage_inr`.
- **Portfolio Context & Governance:** `existing_symbol_exposure_pct`, `projected_sector_exposure_pct`, `portfolio_correlation_63d`, `capital_opportunity_cost_pct`, `alternative_decision_ids`, `risk_approved`, `risk_rejection_reason`, `reservation_id`, `execution_status`, `linked_order_ids`, `realized_net_pnl_inr`, `attribution_failure_tag`.

```mermaid
stateDiagram-v2
    [*] --> PROPOSED : Loop E emits candidate
    PROPOSED --> REJECTED : Net EV below hurdle or Challenge Veto
    PROPOSED --> WAIT : Entry timing unconfirmed
    WAIT --> PROPOSED : Pullback or breakout trigger met
    PROPOSED --> VALIDATING : Loop F Arbitrator + Portfolio check
    VALIDATING --> REJECTED : RiskAuthority denies or Correlation limit hit
    VALIDATING --> RESERVED : CapitalAllocator locks cash
    RESERVED --> EXECUTING : ExecutionService submits broker order
    EXECUTING --> CANCELLED : Order rejected or expired unfilled -> Release cash
    EXECUTING --> ACTIVE : Partial or full fill -> Create PositionThesis
    ACTIVE --> REASSESSING : Loop H trigger (Regime/Stop/OpportunityCost)
    REASSESSING --> ACTIVE : Thesis valid -> HOLD or tighten stop
    REASSESSING --> REDUCING : Partial EXIT or REDUCE
    REDUCING --> ACTIVE : Residual position continues
    ACTIVE --> CLOSED : Target/Stop/EOD/Thesis EXIT filled
    REDUCING --> CLOSED : Final shares exited
    CLOSED --> ATTRIBUTED : Loop I computes cost, slippage, model error
```

---

## 6. Unified Capital Allocation, Risk Gate & Execution Sequence

```mermaid
sequenceDiagram
    participant Strategy as Loop E StrategyIntel
    participant Decision as Loop F CentralDecision
    participant Alloc as CapitalAllocator
    participant Risk as RiskAuthority
    participant Ledger as SQLite AccountLedger
    participant Exec as Loop G ExecutionService
    participant Broker as UpstoxClient

    Strategy->>Decision: StrategyProposal (token, horizon, net_ev, stop)
    Decision->>Risk: validate_order(token, side, qty, px, mark_ts, exchange_ltt)
    Note over Risk: Checks realized + unrealized MTM DD, KillSwitch, ltt age, sector cap, notional cap, collar
    alt Risk Denied
        Risk-->>Decision: Rejected (reason)
        Decision->>Ledger: Persist TradeDecisionRecord (REJECTED)
    else Risk Approved
        Risk-->>Decision: Approved (clamped_qty)
        Decision->>Alloc: evaluate_and_reserve(decision_id, qty, notional, net_ev, corr)
        alt Insufficient Cash or Inferior Opportunity Cost
            Alloc-->>Decision: Defer/Wait
        else Capital Reserved
            Alloc->>Ledger: BEGIN IMMEDIATE -> INSERT capital_reservations (LOCKED)
            Decision->>Exec: Dispatch ApprovedIntent (decision_id, reservation_id)
            Exec->>Broker: POST /order/place (client_order_id, tag)
            Broker-->>Exec: order_id + status
            Exec->>Broker: GET /order/details & /order/trades (or Sandbox Simulated provenance)
            Exec->>Ledger: ACID commit fill -> update positions, settle cash, CONSUME/RELEASE reservation
            Exec-->>Decision: OrderSettled -> Activate PositionThesis (Loop H)
        end
    end
```

---

## 7. Independent Risk Authority (`RiskAuthority`) Non-Bypassable Rules
1. **Total Account MTM Enforcement:** `daily_pnl = realized_today + unrealized_pnl(fresh_marks)`; `current_equity = starting_equity + total_realized + unrealized_pnl(fresh_marks)`. Both Intraday and Swing halts fire immediately on live MTM breaches, not just after closing a loser.
2. **Unified Exposure Aggregation:** Combines `MIS + CNC + LOCKED reservations` per `canonical_token` (`ISIN`) and per SEBI sector (`NSE_SYMBOL_TO_SECTOR`), preventing double-exposure across engines.
3. **True Freshness Validation:** Enforces age against exchange `ltt` (parsed from Upstox `/market-quote/quotes` / WSS v3 protobuf), never local `datetime.now(UTC)`.
4. **Hard Pre-Trade Guardrails:** Max order notional INR cap, fat-finger price deviation collar (% from reference LTP), minimum average daily turnover & spread cap, single `RiskLimits` configuration (eliminates silent planner/runner permissive defaults and disables `--zero-costs` for trading engines).
5. **Protective Exit Guarantee:** `SELL`/`EXIT` orders triggered by `KillSwitch`, drawdown halt, 15:15 EOD square-off, or protective stops are **always permitted** (only sanity-checked for positive qty/price & max slice size), guaranteeing open positions are never trapped during halts.

---

## 8. Crash Recovery, Failure Handling & Graceful Degradation
- **Process Crash Mid-Order:** On startup, `AccountReconciler` reads `orders WHERE status IN ('PENDING','OPEN','PARTIALLY_FILLED','UNKNOWN')`, matches against `UpstoxClient.get_orders()` + `get_trades_for_order()`, reconciles `get_positions()` (MIS) **and** `get_holdings()` (CNC), settles missing fills, releases orphaned `capital_reservations`, and engages `KillSwitch` if unresolvable drift > tolerance.
- **WebSocket Disconnect:** `UpstoxLiveProvider` switches automatically to exponential backoff reconnect while `QuotePollingProvider` takes over as degraded feed (`DATA_SOURCE_DEGRADED` event raises confidence threshold / blocks new high-frequency entries while keeping protective exits active).
- **Broker `average_price == 0.0` (Sandbox):** Preserves strict `FillSource.SIMULATED` vs `FillSource.ACTUAL_BROKER` separation; zero broker fill price on real-capital mode (`UPSTOX_SANDBOX=False`) triggers immediate `InvalidExecutionPriceError` + `RiskAuthority.halt(RECONCILIATION_DRIFT)`.
