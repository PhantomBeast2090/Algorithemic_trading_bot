# Phase 5 — Controlled Real-Capital Readiness

> **Current Status: SANDBOX / PAPER TRADING ONLY (`NOT READY FOR LIVE CAPITAL`)**
>
> Live real-capital trading (`UPSTOX_SANDBOX=false`) is **hard-blocked in code** unless all 8 verification gates pass in `ReadinessEvaluator` **and** an explicit, bounded, time-limited human approval record is created by an operator via `LiveApprovalManager` (`upshot readiness approve`). AI agents cannot call `LiveApprovalManager.grant_approval()` to self-authorize live trading, and no strategy automatically transitions from Sandbox to live funds.

---

## 1. Six-Stage Progression Pipeline

Every strategy must advance sequentially through all gates before real capital is considered:

```mermaid
flowchart LR
    S1["1. Historical Backtesting"] --> S2["2. Independent OOS Validation"]
    S2 --> S3["3. Upstox Sandbox Testing"]
    S3 --> S4["4. Extended Paper Trading"]
    S4 --> S5["5. Human-Approved Limited Pilot"]
    S5 --> S6["6. Controlled Scaling"]
```

---

## 2. Eight-Point Readiness Matrix (`risk/readiness.py`)

`ReadinessEvaluator.evaluate(...)` evaluates every Section 5 requirement deterministically:

| # | Gate (`ReadinessCheckItem.name`) | What Is Verified | Default Threshold |
|---|---|---|---|
| 1 | `consistent_strategy_performance` | `PromotionRegistry` status + `ExperimentStore` validation/holdout `PASSED` record | `status == approved`, OOS trades ≥ 100, PF > 1.20, Sharpe > 1.0, MaxDD < 10% |
| 2 | `realistic_transaction_cost_assumptions` | Execution slippage floor + OOS experiment cost assumptions | `slippage_pct >= 0.0001` |
| 3 | `reliable_order_reconciliation` | Periodic reconciliation enabled + zero unresolved drifts across `.reports/daily_*.json` | `reconcile_every_ticks > 0`, reconciliations ≥ 1, drifts == 0 |
| 4 | `robust_risk_management` | Position, sector, capital allocation caps, stale-data guard, EOD square-off, kill switch disengaged | Pos ≤ 35%, Sector ≤ 50%, Alloc ≤ 85%, Stale ≤ 120s, EOD square-off ON |
| 5 | `operational_recovery` | Order polling retries, kill-switch persistence path, and writable `.reports/` audit storage | `order_poll_attempts >= 1`, `.state/kill_switch.json` accessible |
| 6 | `regulatory_and_broker_compliance` | Strategy `APPROVED`, valid Upstox token, client ID present when `sandbox=False` | Compliant registry status + valid auth |
| 7 | `appropriate_capital_allocation` | Proposed / configured capital strictly within bounded limited-pilot ceiling | `0 < capital <= Rs 100,000` |
| 8 | `independent_monitoring` | Completed paper-trading daily reports with bounded broker API error rate | Reports ≥ 3, API error rate ≤ 5.0% |

---

## 3. Hard Runtime Guard & Human Approval Runbook

- **Runtime Guard (`backend/cli.py` inside `upshot live`):**
  Whenever `settings.upstox.sandbox` is `False`, `upshot live` calls `LiveApprovalManager.verify_live_deployment(strategy_name=strategy, capital_inr=settings.initial_capital)`. Missing, expired, revoked, or over-cap approvals immediately exit with code `1` (`LIVE CAPITAL BLOCKED`).
- **Operator CLI Commands:**
  - `upshot readiness evaluate --strategy donchian_breakout --save-report .reports/readiness.md` — runs all 8 checks and reports current deployment stage (`NOT READY (SANDBOX ONLY)` or `READY FOR HUMAN APPROVAL`).
  - `upshot readiness status` — inspects current broker mode (`SANDBOX` vs `LIVE`) and stored approval records.
  - `upshot readiness approve --strategy <name> --approved-by <operator> --max-capital 25000 --valid-days 14` — records an explicit bounded human sign-off in `.state/live_approval.json` **only if `readiness_report.ready == True`**.
  - `upshot readiness revoke [--id <approval_id>]` — immediately invalidates live pilot authorization and forces Sandbox-only fallback.

---

## 4. Honest Current System Classification

- **Deployment Stage:** `upstox_sandbox_testing` / early paper validation.
- **Why Live Capital Remains Blocked Today:**
  - Extended multi-session paper-trading evidence (≥ 3 completed daily sessions with live-sandbox reconciliation telemetry) has not yet accumulated.
  - Statistical sample-size targets (≥ 100 validated out-of-sample trades with PF > 1.20, Sharpe > 1.0 across independent holdout data) have not yet been certified under full Phase 1–4 validation gates for live capital.
  - No human operator approval has been (or should be) granted yet.
