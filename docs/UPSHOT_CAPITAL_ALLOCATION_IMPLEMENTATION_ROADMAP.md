# UPSHOT — Capital Allocation Implementation Roadmap

**Roadmap Version:** `v1.0` (Planning Only — **Zero Implementation Authorized Yet**)  
**Safety Mandate:** Keep `UPSTOX_SANDBOX=true`, preserve all existing risk limits, keep the sealed holdout (`2025-07-01..2026-12-16`) locked, and require explicit human sign-off before each behavioural stage.

---

## 1. Dependency Graph & Phased Stages

```mermaid
flowchart TD
    S0["Stage 0: Observability &<br/>Fee-Schedule Prerequisites"] --> S1["Stage 1: Unified AccountLedger,<br/>Reservations & get_funds() Recon"]
    S0 --> S2["Stage 2: 12-Metric Efficiency<br/>Telemetry & Dashboard Panel"]
    S1 --> S3["Stage 3: Offline Allocator +<br/>5-Baseline Walk-Forward Study"]
    S2 --> S3
    S3 -->|"Passes OOS Gates"| S4["Stage 4: Live Sandbox<br/>Shadow Mode (Counterfactual)"]
    S4 -->|"Clean Parity & Review"| S5["Stage 5: Approval-Gated<br/>Sandbox Cutover"]
```

| Stage | Scope & Key Deliverables | Depends On | Modifies Live Orders? | Requires Separate Approval? |
|---|---|---|---|---|
| **Stage 0 — Observability & Fee Accuracy** | Log `RiskManager.validate_order()` clamps/warnings in [`live_engine.py:470-510`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L470-L510); switch [`cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499) default to `CostModel.upstox_intraday()`; persist `cost_schedule_name` in journals; switch `/market-quote/ltp` to quote volume when ready; add explicit candle-gap warnings. | None | No (telemetry/cost accuracy only) | Yes (code edit) |
| **Stage 1 — Unified Capital Ledger & Recon** | Build `InstrumentRegistry` (`NSE_EQ\|ISIN` canonical key), SQLite WAL `AccountLedger` + `capital_reservations` + `(token, product_type)` positions; wire [`UpstoxClient.get_funds()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L413-L425) read-only `reconcile_funds()` (Sandbox info vs. live hard halt). Start in **dual-write shadow mode** alongside legacy JSON files. | Stage 0 | No (dual-write shadow) | Yes |
| **Stage 2 — Capital Efficiency Telemetry** | Compute all 12 capital-efficiency metrics & 6 cash buckets (`DEPLOYED`, `RESERVED_PENDING`, `RISK_LIQUIDITY_BUFFER`, `INTENTIONAL_STRATEGIC_CASH`, `INEFFICIENCY_IDLE_CASH`, `IMMEDIATELY_DEPLOYABLE`); expose read-only panel in `backend/dashboard/`. | Stage 0 | No (read-only) | Yes |
| **Stage 3 — Offline Allocator & Validation** | Implement `IntelligentCapitalAllocator` (`Σ_LW`, uncertainty-shrunk EV, switching-cost penalty, full-set discrete rounding repair); fix `rebalance_planner.py` `buy_order_indices` limitation in experimental branch; run 5-baseline PIT walk-forward study (`<= 2025-06-30`) at `₹1L / ₹2.5L / ₹5L / ₹10L`. | Stages 1, 2 | No (offline backtest) | Yes |
| **Stage 4 — Live Sandbox Shadow Mode** | Run allocator side-by-side in `shadow-run` on live market snapshots, persisting counterfactual `AllocationProposal` vs. actual orders to SQLite; verify `CashRetentionRationale`, `latency < 10 ms`, zero drift, and shadow outcome tracking (fixing the `99 UNKNOWN` shadow outcomes). | Stage 3 passing OOS gates | No (shadow only) | Yes |
| **Stage 5 — Approval-Gated Sandbox Cutover** | Enable `--allocator=intelligent` feature flag in Sandbox for CNC Swing first, then shared Intraday + Swing; require multi-week verified Sandbox logs before any future real-money proposal. | Stage 4 clean | **Yes (Sandbox only)** | **Explicit human sign-off** |

### Separate Policy Recommendations Requiring Explicit Approval (NOT Applied)
Do **not** change any of the following silently — each requires an explicit decision backed by Stage 3 evidence:
1. **Intraday `max_position_exposure_pct` (`25%`) vs. `risk_per_trade_pct` (`1.0%`) mismatch:** Either lower intraday target risk-per-trade (`0.25%–0.35%`) so fixed-fractional sizing produces realistic un-leveraged quantities, *or* explicitly approve a separate intraday MIS margin/notional policy (never conflate with CNC).
2. **CNC `min_trade_notional` (`₹3,500`) on `₹100k` accounts:** Recommend testing `₹10,000–₹15,000` (reducing CNC round-trip fee drag from **`224.5 bps`** to **`69–93 bps`**).
3. **CNC `min_weight_drift` (`5.0%`):** Recommend replacing with switching-cost-based hysteresis (`2×` round-trip fee + slippage).
4. **Live `reconcile_with_broker=True` & `allow_simulated_fills=False` guard:** Enforce automatically if `UPSTOX_SANDBOX=false` is ever enabled.

---

## 2. Testing Requirements per Stage

- **Unit Tests:** Exact math for all 6 cash buckets, switching-cost hysteresis, uncertainty shrinkage collapse (`mu_adj -> 0` when `sigma_mu` large), full-set integer rounding repair, and zero-price/NaN rejection.
- **Property-Based Accounting Invariants:** Randomized sequences of BUY/SELL/partial-fill/reject/expire operations verifying `|total_equity - (starting_cash + realized + net_unrealized)| <= 1e-6`, `settled_cash >= 0`, and `sum(cash_buckets) == total_equity` at every step.
- **Concurrency & Double-Spend Tests:** Parallel asyncio Intraday + Swing requests competing for the last `₹25,000` of cash — verify strictly **one** reservation succeeds inside `BEGIN IMMEDIATE` SQLite WAL and the other scales down or rejects cleanly.
- **Crash-Recovery & Ambiguity Tests:** Simulate crash mid-`POST /order/place` and `OrderAmbiguousError` — verify reservation stays `LOCKED` on restart until broker reconciliation resolves status.
- **Deterministic Replay & Regression:** Identical snapshot inputs produce bit-identical `AllocationProposal` hashes; all existing tests (`pytest`, `ruff`, strict `mypy`) must continue passing with zero regressions.

---

## 3. Risk Register & Rollback Strategy

| Risk | Severity | Mitigation | Rollback Mechanism |
|---|---|---|---|
| **Noisy return forecasts causing over-trading** | High | Uncertainty shrinkage (`κ`), `2×` switching-cost hurdle, graceful fallback to **A2** Inv-Vol Risk-Budget | Flip allocator mode flag to `inv_vol` or `legacy` immediately |
| **Double-spending across Intraday + Swing** | Critical | Single SQLite WAL `BEGIN IMMEDIATE` reservation written **before** broker HTTP call; `RiskAuthority` checks consolidated `MIS + CNC` | Revert to `dual_sandbox_legacy` isolated JSON files + `KillSwitch` halt |
| **Over-concentration via greedy reallocation** | Medium | Convex soft sector crowding penalty + hard `RiskManager` 40% sector cap evaluated on consolidated holdings | Restore legacy `PortfolioRebalancePlanner` flag |
| **SQLite schema / migration corruption** | Medium | Archive legacy `.state/*.json` untouched before Stage 1; dual-write shadow mode verifies parity before cutover | Instant fallback to untouched JSON state archives |
| **Broker vs. internal cash drift (future real money)** | Critical | Mandatory `get_funds()` reconciliation pre-session & post-fill; engage `KillSwitch` on drift `> max(₹50, 0.5%)` | Hard-block BUYs; defensive SELLs remain permitted |

---

## 4. What Evidence Is Still Missing Before Stage 3+ Sign-Off?
1. **Completed shadow outcomes:** All `99` rows in `.memory/decisions.db:shadow_outcomes` are currently `UNKNOWN` (forward horizons not yet matured), so **opportunity rejection cost** is currently `[UNMEASURABLE]`.
2. **Real live-fill slippage & spread telemetry:** Upstox Sandbox fills are simulated at a fixed `5 bps` assumption; actual NSE execution slippage vs. bid-ask spread cannot be measured from Sandbox alone.
3. **True intraday candle volume:** `/market-quote/ltp` returns `volume=0` on every live 5m candle ([`broker/upstox/client.py:469`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L469)), blocking volume-capacity & ADV checks in live intraday execution.
4. **Calibrated swing/intraday return & uncertainty forecasts:** Live CNC currently uses a hardcoded `2.5%` gross return placeholder ([`rebalance_planner.py:114`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L114)), and live Intraday has no forecast model at all.
5. **Multi-regime Sandbox history:** Only 3 live Sandbox sessions (`Dec 16`, `Dec 17`, `Dec 18`) exist; longer walk-forward PIT evaluation (`<= 2025-06-30`) is required before claiming allocation improvement.
