# Phase 4 — Autonomous AI Intelligence Architecture

**Date:** 2026-12-16  
**Scope:** Lightweight 7-agent quantitative research & controlled adaptation platform (`agents/`) with persistent SQLite memory, schema-validated parameter mutations, strict promotion governance, rollback, and offline LLM fallback.

---

## 1. Seven-Agent Architecture & Role Permissions (`agents/`)

```mermaid
flowchart TD
    ORCH["Agent 1: Central Orchestrator<br/>(agents/orchestrator.py)"] --> MI["Agent 3: Market Intelligence<br/>(agents/market_intelligence.py)"]
    ORCH --> EVAL["Agent 5: Evaluation Agent<br/>(agents/evaluation_agent.py)"]
    ORCH --> RISK["Agent 4: Risk Agent<br/>(agents/risk_agent.py)"]
    ORCH --> RES["Agent 2: Research Agent<br/>(agents/research_agent.py)"]
    ORCH --> REP["Agent 6: Repair Agent<br/>(agents/repair_agent.py)"]
    ORCH --> MEM["Agent 7: Memory Agent<br/>(agents/memory.py)"]
    ORCH --> PROM["Promotion Registry & Rollback<br/>(agents/promotion.py)"]

    RISK -. "Aligned with (cannot override)" .-> DET_RISK["Deterministic RiskManager + KillSwitch<br/>(risk/)"]
    EVAL --> BT["Backtest / WalkForward / Diagnostics / ExperimentStore<br/>(backtesting/)"]
    REP --> SCHEMA["Strict Schema Bounds & Invariants<br/>(agents/schemas.py)"]
```

### Permission Matrix (`agents/schemas.py`)
Every agent enforces least-privilege permissions (`ROLE_PERMISSIONS`):
- **Orchestrator:** coordinates workflows, runs risk/evaluation audits, updates memory, promotes `PASSED` OOS candidates to `PAPER_TRADING`, executes rollbacks. Cannot auto-approve real capital or disable `KillSwitch`.
- **Market Intelligence:** reads market data and classifies regimes (`MarketRegimeClassifier`), volatility spikes, and abnormal markets.
- **Research Agent:** analyzes empirical market structure (bar range bps vs ~20.6 bps NSE friction, efficiency ratio, lag-1 autocorrelation) and proposes ranked hypotheses.
- **Risk Agent:** audits portfolio drawdown/daily loss/exposure alongside `RiskManager` & `KillSwitch`; blocks unsafe entries/promotions while keeping risk-reducing `SELL` exits permitted.
- **Evaluation Agent:** runs chronological `train`/`validation` diagnostics, `BacktestEngine`, `walk_forward`, `monte_carlo`, and `evaluate_research_gates`, persisting reproducible `ExperimentRecord` entries.
- **Repair Agent:** maps structured vulnerabilities (`ZERO_SIGNALS`, `FRICTION_BLEED`, `NEGATIVE_GROSS_EDGE`, `TIGHT_STOP_OUTS`, `REGIME_WHIPSAW`, `LOW_WALKFORWARD_STABILITY`) to schema-validated `EXPERIMENTAL` versions; checks `MemoryAgent` so failed parameter fingerprints are never repeated; never modifies deployed versions.
- **Memory Agent:** persists decisions, hypothesis fingerprints/outcomes, and findings in SQLite (`.memory/memory.db`).

No agent has broker order-submission credentials or risk-override permissions.

---

## 2. Eleven-Step Adaptive Feedback Loop (Section 4.2)

```mermaid
flowchart LR
    S1["1. Market Observation"] --> S2["2. Baseline Monitoring"]
    S2 --> S3["3. Vulnerability Detection"]
    S3 --> S4["4. Risk & Diagnosis Audit"]
    S4 --> S5["5. Improvement Hypothesis"]
    S5 --> S6["6. EXPERIMENTAL Version Created"]
    S6 --> S7["7. Train Backtest"]
    S7 --> S8["8. OOS Validation vs Baseline"]
    S8 --> S9["9. Paper-Trading Gate"]
    S9 --> S10["10. Explicit Approval / Rejection"]
    S10 --> S11["11. SQLite Memory Update"]
```

---

## 3. Strategy Promotion Governance & Rollback (`agents/promotion.py`)

```mermaid
stateDiagram-v2
    [*] --> EXPERIMENTAL
    EXPERIMENTAL --> BACKTESTING : "Repair created"
    EXPERIMENTAL --> REJECTED : "Train sanity failed"
    BACKTESTING --> VALIDATION : "Train completed"
    BACKTESTING --> REJECTED : "Train failed"
    VALIDATION --> PAPER_TRADING : "PASSED gates + beats baseline + Risk clean"
    VALIDATION --> REJECTED : "REJECTED / inferior to baseline"
    PAPER_TRADING --> APPROVED : "human_approved=True AND paper_trades >= 1"
    PAPER_TRADING --> REJECTED : "Paper validation failed"
    APPROVED --> DEPRECATED : "Superseded or rolled back"
```

- Candidate versions cannot skip stages or overwrite existing deployed versions.
- `APPROVED` transitions demote any previously approved version to `DEPRECATED` (preserving rollback target) and require explicit `human_approved=True` plus paper-trading evidence.
- `PromotionRegistry.rollback()` restores a prior validated/approved version cleanly and updates its atomic JSON ledger (`.memory/promotion_registry.json`).

---

## 4. Fault-Tolerant Optional LLM Integration (`agents/llm.py`)

- Deterministic Python handles all financial calculations, statistics, regime checks, backtesting, parameter validation, and risk enforcement.
- `OpenAICompatibleLLMProvider` (using `httpx`) optionally generates research/diagnosis prose commentary, while `NullLLMProvider` and `safe_llm_suggest()` ensure the entire 7-agent workflow operates with zero errors when offline, unconfigured, or on an 8 GB RAM local setup without any LLM API or GPU.

---

## 5. CLI Usage (`upshot agents`)

```bash
upshot agents run-cycle --strategy donchian_breakout --interval 15m --days 30 --profile balanced
upshot agents registry
upshot agents memory --limit 20
upshot agents rollback --strategy donchian_breakout --version 1.0.0 --reason "restore baseline"
```
