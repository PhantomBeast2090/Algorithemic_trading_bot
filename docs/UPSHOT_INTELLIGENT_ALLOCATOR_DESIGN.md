# UPSHOT — Intelligent Capital Allocation Engine Design

**Design Version:** `v1.0` (Architecture & Contracts Only — **Not Implemented**)  
**Status:** Proposal awaiting explicit approval; `UPSTOX_SANDBOX=true` unchanged; zero risk-limit relaxations embedded.  
**Core Mandate:** *Maximise risk-adjusted net absolute portfolio returns across eligible opportunities while keeping an independent, non-bypassable deterministic Risk Authority.*

---

## 1. Architectural Placement & Non-Bypassable Risk Separation

```mermaid
flowchart LR
    OI["Opportunity Intelligence<br/>(Intraday + Swing Candidates)"] --> BATCH["Proposed Trade Batch<br/>(AllocationCandidate[])"]
    MS["MarketState & Vol/Corr<br/>(Loop B)"] --> ALLOC
    LEDGER["Unified AccountLedger<br/>(Cash & Reservations)"] <--> ALLOC
    BATCH --> ALLOC["Intelligent Capital<br/>Allocation Engine<br/>(Portfolio Intelligence)"]
    ALLOC -->|"Proposed Orders +<br/>CashRetentionRationale"| RISK["Independent Risk Authority<br/>(RiskManager + KillSwitch)"]
    RISK -->|"APPROVED / CLAMPED /<br/>REJECTED"| EXEC["Execution Intelligence<br/>(OrderManager + Reservations)"]
    EXEC --> BRK["Upstox Broker<br/>(Sandbox / Live)"]
```

### Non-Negotiable Safety Invariant
1. **Proposal vs. Approval Separation:** `IntelligentCapitalAllocator` may **propose** target weights, integer share quantities, and cash reservations. It **cannot** approve its own risk, loosen `RiskLimits`, override `KillSwitch`, or call `OrderManager` directly.
2. **Deterministic Final Veto:** Every BUY **and** SELL emitted from the allocator must still pass [`RiskManager.validate_order()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L151-L295) using consolidated account equity, sector exposure, liquidity, and freshness checks.
3. **Zero Forced Deployment:** When net expected value after costs is non-positive, uncertainty is excessive, or correlations saturate portfolio risk, the allocator explicitly allocates capital to `INTENTIONAL_STRATEGIC_CASH` (or trending safe-haven `GOLDBEES.NS` when eligible) rather than forcing fills.

---

## 2. Five Core Responsibilities

### A. Opportunity Evaluation (`AllocationCandidate`)
Every candidate (new entry or open-position reassessment) must carry verified, cost-aware inputs — **raw technical scores or uncalibrated model confidences may NEVER be treated as probabilities**:

| Field | Type | Source / Rule |
|---|---|---|
| `canonical_token` | `str` | Canonical `NSE_EQ\|INE...` key via `InstrumentRegistry` |
| `horizon` | `INTRADAY \| SWING` | Governs cost model, holding period, and liquidity envelope |
| `expected_gross_return_pct` | `float` | Forecast return over `holding_days` (replaces hardcoded `2.5%` in [`rebalance_planner.py:114`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L114)) |
| `estimated_round_trip_cost_pct` | `float` | Exact `CostModel.upstox_intraday()` or `CostModel.upstox_delivery()` + slippage |
| `expected_net_return_pct` | `float` | `expected_gross_return_pct - estimated_round_trip_cost_pct` |
| `calibrated_prob_positive` | `float \| None` | Only from empirically validated calibrator (`Brier` better than base rate); `None` triggers conservative risk-budget fallback |
| `forecast_uncertainty_pct` | `float` | `sigma_mu` (dispersion across models/folds or empirical residual std) |
| `expected_downside_pct` / `stop_price` | `float` | Structural stop / ATR stop distance |
| `vol_20d`, `vol_63d` | `float` | Annualised realized volatility (causal) |
| `model_agreement` | `float` `[0, 1]` | Agreement across competing strategies / predictors |
| `strategy_reliability` | `float` `[0, 1]` | Rolling OOS reliability weight (penalizes deteriorating strategies) |
| `regime_suitability` | `float` | Multiplier from Loop B `MarketState` |
| `adv_turnover_inr` | `float` | Trailing 20d median daily INR turnover (capacity constraint) |
| `sector` | `str` | Verified NSE sector label |
| `correlation_profile` | `dict[str, float]` | Shrunk 63d return correlations vs. held positions & other candidates |

### B. Dynamic Position Sizing (Never Scale Simply Because Cash Exists)
Position size responds to **risk, edge quality, uncertainty, and cost efficiency** — never idle cash alone:
1. **Risk-Unit Baseline:** `risk_qty = (equity * base_risk_pct * quality_mult) / stop_distance` (with `quality_mult` shrunk toward `0` when `calibrated_prob_positive` is `None` or `forecast_uncertainty_pct` is high).
2. **Uncertainty Shrinkage:** Adjust expected edge by James-Stein / precision weighting:
   $$\hat{\mu}_{\text{adj}, i} = \frac{\mu_{\text{net}, i}}{1 + \kappa \cdot (\sigma_{\mu, i} / \sigma_i)^2}$$
   Noisily estimated returns automatically collapse toward zero tilt, preventing over-betting on fragile signals.
3. **Economic Ticket Floor:** Reject or consolidate tickets below the fee-efficiency floor (e.g., for `₹100k` CNC where `₹3,500` incurs `224.5 bps` RT fee vs. `₹15,000` at `69.4 bps`), substituting the next-best **affordable** candidate in the same sector/factor rather than stranding cash via `zero_integer_qty`.
4. **Hard Caps Check (Preview Only):** Preview `RiskLimits` (`max_position_exposure_pct`, `max_sector_exposure_pct`, `max_capital_allocation_pct`) **inside** optimization so cash is redirected cleanly to non-saturated sectors (fixing the Dec 18 `SBIN`/`BANKING` concentration flaw in [`rebalance_planner.py:627`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L627)).

### C. Portfolio-Level Optimisation Methodology

| Method | Pros | Cons for Upshot Today | Verdict |
|---|---|---|---|
| **Unconstrained Mean-Variance (Markowitz)** | Textbook Sharpe-optimal | Hyper-sensitive to noisy `mu` forecasts; causes corner solutions & extreme turnover | **Reject** as primary |
| **Pure Risk Parity / ERC** | No return forecast needed; balanced risk | Ignores differences in expected net return, costs, and regime suitability | Use as **fallback floor** when edge confidence is low |
| **Black-Litterman / Full Robust SOCP** | Theoretically clean prior + views | Heavy calibration complexity; overkill while calibrated forecasts are maturing | Defer until Phase 4+ ML calibrated |
| **Constrained Marginal Risk-Budgeted Expected-Utility (Recommended)** | Uses Ledoit-Wolf shrunk 63d covariance `Σ` + uncertainty-shrunk net EV tilt + explicit switching-cost turnover penalty; fast (`<10 ms` CPU via NumPy/SciPy); **transparent & explainable**; degrades smoothly to inverse-vol risk parity when `mu_adj -> 0` | Slightly suboptimal if extreme tail skew dominates (mitigated by ATR stops & hard caps) | **RECOMMENDED v1.0** |

**Recommended Objective (Convex, Deterministic, CPU-Only):**
$$\max_{w \ge 0} \; \underbrace{\hat{\mu}_{\text{adj}}^{\top} w}_{\text{net EV}} - \underbrace{\frac{\lambda}{2} w^{\top} \Sigma_{\text{LW}} w}_{\text{variance / correlation}} - \underbrace{\tau \sum_{i} c_i |w_i - w_i^{\text{cur}}|}_{\text{exact Upstox switching cost}} - \underbrace{\gamma \sum_{s} \max(0, \sum_{i \in s} w_i - \bar{w}_s)^2}_{\text{soft sector crowding penalty}}$$
Subject to:
- $\sum_i w_i \le W_{\text{max\_alloc}}$ (deployable capital after strategic cash & risk buffer)
- $w_i \le w_{i,\max}$ (single-position cap, liquidity capacity cap, intraday vs. swing envelope)
- $\sum_{i \in s} w_i \le w_{s,\max}$ (sector concentration cap)
- **Discrete Integer Rounding Step:** Greedy marginal-utility repair over **all** eligible affordable candidates (both new and `HOLD` positions — NOT restricted to `buy_order_indices`), evaluating `Δutility / Δcash` after exact `CostModel` fees.

### D. Intelligent Cash Management (6 Explicit Buckets)
Every allocation cycle classifies **100% of account equity** into six non-overlapping buckets summing strictly to `total_equity`:

| Bucket | Definition | Example |
|---|---|---|
| `DEPLOYED` | Marked market value of open `MIS` + `CNC` positions | `₹64,780` (Dec 18 CNC) |
| `RESERVED_PENDING` | Cash locked by `LOCKED` `capital_reservations` for open/pending BUY orders | `₹0` (no persistent lock today) |
| `RISK_LIQUIDITY_BUFFER` | Mandatory cash cushion for slippage, fees, and intraday margin calls | `2%–5%` of equity (configurable) |
| `INTENTIONAL_STRATEGIC_CASH` | Capital deliberately uninvested because no eligible candidate clears net-EV / regime / uncertainty hurdles | `CONFIRMED_BEAR` (`100%` minus Gold) or quiet intraday market |
| `INEFFICIENCY_IDLE_CASH` | Equity that *wanted* to be deployed by positive-utility targets but could not due to integer rounding, stale quotes, sector caps, or ticket floors | Dec 18 `~₹16k` stranded by `buy_order_indices` + `zero_integer_qty` |
| `IMMEDIATELY_DEPLOYABLE` | Free unallocated cash available for new intraday/swing proposals | `settled_cash - reserved - buffer` |

Every cycle emits a structured `CashRetentionRationale` explaining **why every undeployed rupee is in cash** (e.g., *"Deployed ₹62,400 across 5 uncorrelated leaders; ₹2,000 fee/slippage buffer; ₹35,600 intentionally held — 0 remaining candidates cleared +0.70% net EV after CNC costs"*).

### E. Continuous Reallocation with Turnover Hysteresis
Re-evaluation triggers (event-driven via [`AsyncEventBus`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/bus.py)):
1. `OPPORTUNITY_BATCH_READY` (new ranked intraday bar or swing scan)
2. `POSITION_CLOSED` (cash freed immediately — no waiting 21 days!)
3. `STOP_UPDATED` (risk budget freed when trailing stop locks above entry)
4. `MARKET_REGIME_CHANGED` / `VOLATILITY_EXPANSION_DETECTED` / `CORRELATION_BREAKDOWN`
5. `FORECAST_DRIFT` (deteriorating strategy or model reliability)

**Switching-Cost Hysteresis Rule:** Replacing existing holding `A` with candidate `B` requires:
$$E[\Delta \text{Net Utility}(B - A)] > 2.0 \times \left(\text{ExitCost}(A) + \text{EntryCost}(B) + \text{Slippage}(A,B)\right)$$
This prevents whipsaw turnover and replaces the rigid `min_weight_drift = 5%` deadband ([`rebalance_planner.py:424`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L424)) with an economically grounded hurdle.

---

## 3. Proposed Interfaces & Integration Points

```python
@dataclass(slots=True, frozen=True)
class AllocationRequest:
    request_id: str
    timestamp: datetime
    account_snapshot: AccountCapitalSnapshot   # consolidated equity, settled cash, locks, MIS+CNC
    candidates: tuple[AllocationCandidate, ...]
    current_positions: tuple[ConsolidatedPositionView, ...]
    market_regime: str
    covariance_63d: dict[tuple[str, str], float]
    policy: AllocatorPolicy                    # lambda, tau, buffer_pct, horizon envelopes

@dataclass(slots=True, frozen=True)
class AllocationProposal:
    proposal_id: str
    request_id: str
    orders: tuple[ProposedAllocationOrder, ...]
    cash_buckets: CashBucketBreakdown          # sums to total_equity (+/- 1e-6)
    cash_rationale: tuple[str, ...]            # human-readable rupee attribution
    binding_constraints: dict[str, list[str]]  # per-symbol reduction reasons
    rejected_candidates: dict[str, str]        # exact reason (cost, corr, int_floor, cap)
    expected_portfolio_net_ev_pct: float
    expected_portfolio_vol_ann_pct: float
    marginal_sharpe_estimate: float | None
```

### Existing Module Integration Map
| Module | Integration Role | Changes Required (Later Phase — Not Now) |
|---|---|---|
| [`agents/contracts.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/contracts.py) | Populate `TradeDecisionRecord` with `cash_bucket`, `binding_constraints`, `marginal_risk_contrib`, `allocation_proposal_id` | Additive optional fields |
| [`backend/engine/rebalance_planner.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py) | Accept `AllocationProposal` instead of greedy Pass 2/Pass 3; keep mandatory `RiskManager.validate_order()` | Feature-flagged adapter |
| [`backend/engine/live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py) | Batch simultaneous bar-close signals per interval before requesting allocation; log `validate_order()` clamps | Feature-flagged adapter |
| [`risk/manager.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py) | **Unchanged authority.** Receives consolidated `MIS + CNC` exposure and `canonical_token` sector map | Read-only exposure view |
| [`database/store.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/database/store.py) | Persist `capital_allocation_snapshots` + `cash_rationale` for dashboard & audit | Additive table |
