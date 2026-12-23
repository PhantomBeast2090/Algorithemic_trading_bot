# Phase 3 Architecture: Opportunity Discovery, Stock Research & Strategy Intelligence

**Phase:** Phase 3 — Loops C & D, Structured Research & Cost-Adjusted Strategy Competition  
**Operational Mode:** Strictly **Shadow Mode (`UPSTOX_SANDBOX=True`, Zero Orders Submitted)**  
**ML Status:** Deterministic statistical baseline + prepared `PredictorProtocol` hook for Phase 4 CPU ensembles (no ML libraries installed in Phase 3)  

---

## 1. End-to-End Event-Driven Flow (Loops A -> B -> C -> Research -> D -> Shadow)

```mermaid
flowchart LR
    LOOPA["Loop A: DataAcquisitionLoop (DataHub)"] -->|"MARKET_SNAPSHOT_READY"| BUS["AsyncEventBus + SQLite WAL"]
    BUS -->|"MarketObservationBundle"| LOOPB["Loop B: ContinuousMarketIntelligenceAgent"]
    LOOPB -->|"MarketState (7 regimes)"| DB["SQLiteKnowledgeStore (.memory/decisions.db)"]
    LOOPB -->|"MARKET_OBSERVATION_UPDATED / REGIME_CHANGED / VOL / CORR / ANOMALY"| BUS

    BUS --> LOOPC["Loop C: OpportunityDiscoveryAgent"]
    LOOPC -->|"OPPORTUNITY_CANDIDATE_DISCOVERED / REJECTED / INVALIDATED"| BUS
    LOOPC -->|"save_opportunity_candidate"| DB

    BUS -->|"OPPORTUNITY_CANDIDATE_DISCOVERED / EVIDENCE_REQUESTED"| RES["StockResearchAgent"]
    RES -->|"STOCK_RESEARCH_COMPLETED / FAILED"| BUS
    RES -->|"save_research_dossier"| DB

    BUS -->|"STOCK_RESEARCH_COMPLETED / Regime & Risk Shifts"| LOOPD["Loop D: StrategyIntelligenceAgent"]
    P4["Optional Phase 4 PredictorProtocol"] -.->|"PredictiveForecast"| LOOPD
    LOOPD -->|"STRATEGY_PROPOSAL_GENERATED / CHALLENGE_RAISED / WITHDRAWN"| BUS
    LOOPD -->|"EVIDENCE_REQUESTED"| BUS
    LOOPD -->|"TRADE_DECISION_PROPOSED / REASSESSMENT_TRIGGERED"| BUS
    LOOPD -->|"25-field TradeDecisionRecord + Competition"| DB

    BUS -->|"MARKET_SNAPSHOT_READY / WITHDRAWN"| SH["ShadowOutcomeEvaluator"]
    SH -->|"SHADOW_OUTCOME_UPDATED"| BUS
    SH -->|"upsert_shadow_outcome"| DB

    DB -->|"Read-only GET /api/intelligence & /api/opportunities"| DASH["Dashboard UI (Read-Only)"]
```

---

## 2. Phase 3 Modules Delivered

| Component | Module | Responsibility |
|---|---|---|
| **Shared Quant Helpers** | [`agents/_quant_helpers.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/_quant_helpers.py) | Wilder RSI, 63d log-price $R^2$, 20d Kaufman efficiency ratio, ATR(14), Wilder ADX proxy, 63d Pearson correlation & beta, Upstox CNC round-trip cost calculator |
| **Contracts & ML Hook** | [`agents/opportunity_contracts.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/opportunity_contracts.py) | `OpportunityCandidate`, `StockResearchDossier`, `StrategyHypothesisProposal`, `StrategyChallenge`, `StrategyCompetitionResult`, `ShadowOutcomeRecord`, `PredictiveForecast`, `PredictorProtocol` |
| **Loop C Discovery** | [`agents/opportunity_discovery.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/opportunity_discovery.py) | `OpportunityDiscoveryAgent`: 11-factor scan, explicit false-positive & concentration rejections, shift-triggered invalidation |
| **Stock Research** | [`agents/stock_research.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/stock_research.py) | `StockResearchAgent`: deep multi-TF structure, S/R levels, volume confirmation, Upstox delivery cost + dynamic slippage, anomaly check, refresh on `EVIDENCE_REQUESTED` |
| **Loop D Competition** | [`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py) | `StrategyIntelligenceAgent` + 5 `CompetingStrategy` classes, cross-strategy challenges, cost-adjusted EV gate, 25-field `TradeDecisionRecord`, event reassessment |
| **Shadow Evaluator & OOS Replay** | [`agents/shadow_evaluator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/shadow_evaluator.py) | `ShadowOutcomeEvaluator`, `summarize_shadow_outcomes()`, strictly causal bar-by-bar `run_phase3_historical_replay()` |
| **Persistence** | [`database/store.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/database/store.py) | `opportunity_candidates`, `stock_research_dossiers`, `strategy_competitions`, `shadow_outcomes` WAL tables + indexes |
| **Events & Runtime** | [`backend/runtime/events.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/events.py) | 12 new Loop C, Stock Research, Loop D, and Shadow `EventType` entries |
| **Dashboard & CLI** | [`backend/dashboard/server.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py), [`backend/cli.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py) | Read-only `/api/opportunities` + extended `/api/intelligence`, Loops C & D UI section, `upshot shadow-run` CLI command |

---

## 3. Non-Trading Shadow Safeguards & Phase 4 Interface

1. **Zero Broker Orders:** No agent in Phase 3 touches `OrderManager` or `UpstoxClient.place_order()`. Every `TradeDecisionRecord` carries `execution_method="SHADOW_CNC_PROPOSAL"` and `evidence["shadow_only"] = True`.
2. **Prepared Phase 4 ML Integration:** `StrategyIntelligenceAgent` accepts an optional `predictor: PredictorProtocol | None`. When absent, decisions cleanly record `model_predictions={"phase4_ml_hook": "statistical_baseline_only"}`; when injected in Phase 4, `predictor.predict(dossier, market_regime)` populates `PredictiveForecast`.
3. **CLI Launch (Shadow Mode):**
```bash
.venv/bin/upshot shadow-run --universe nifty50 --poll-seconds 60 --duration 60 --capital 100000
```
