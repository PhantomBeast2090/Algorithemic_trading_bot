# UPSHOT — Intraday Capital Allocation Engine Design

**Scope:** **INTRADAY ENGINE ONLY** (Operates exclusively on the intraday engine's own capital pool — zero transfer or merging with CNC swing capital).  
**Status:** Design Blueprint Only (`UPSTOX_SANDBOX=true`, zero risk-limit changes, zero code edits).

---

## 1. The Core Intraday Sizing Problem Observed Today
In [`backend/engine/live_engine.py:452-509`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L452-L509):
- Fixed-fractional sizing (`1.0%` equity / `2×ATR`) divides by tight 5m stops (`0.4%–0.5%`), requesting `185%–245%` of equity (`PAYTM: 111 sh`, `VEDL: 1,065 sh`).
- [`RiskManager.validate_order()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L243-L255) silently clamps **every** intraday trade to `max_position_exposure_pct = 25.0%` (`15 sh`, `108 sh`).
- **Consequences:**
  1. Strong setups and weak setups receive the **exact same flat `25%` notional** — zero conviction differentiation.
  2. There is **zero batch evaluation** — whichever symbol's 5m candle finishes first grabs `1/3` of cash (`live_engine.py:507`).
  3. Zero correlation control across simultaneous intraday entries (e.g., entering 2 banks at once).
  4. Actual dollar stop risk collapses to `~0.10%–0.15%` per trade, so Upstox RT fees (`₹56.07` on `₹25k`) consume `~25%–38%` of initial stop risk!

---

## 2. Target Architecture: Upstream of Independent Risk Authority

```mermaid
flowchart LR
    STR["Intraday Strategy Proposals<br/>(Batch per Bar Close)"] --> ALLOC["Intraday Capital<br/>Allocation Engine"]
    PORT["Intraday State + Pending Locks<br/>+ Live Correlation & Vol"] --> ALLOC
    ALLOC -->|"Proposed Qtys +<br/>CashRetentionRationale"| RISK["Independent Risk Authority<br/>(RiskManager + KillSwitch)"]
    RISK -->|"APPROVED / CLAMPED /<br/>REJECTED"| EXEC["Execution Intelligence<br/>(OrderManager)"]
```

**Non-Negotiable Rule:** The allocator proposes; deterministic `RiskAuthority` retains final veto and cannot be overridden, bypassed, or loosened by any optimizer or model.

---

## 3. Evaluation Inputs per `IntradayStrategyProposal`
Every competing intraday proposal supplies:
- `expected_gross_return_pct` & `expected_net_return_pct` (net of `CostModel.upstox_intraday()` + live L1 spread)
- `calibrated_prob_positive` (`None` if uncalibrated — **never** substitute a heuristic score!)
- `expected_adverse_excursion_pct` / `stop_distance_pct`
- `expected_holding_minutes` (opportunity-cost turnover factor)
- `intraday_vol_ann` (from 5m/15m realized returns)
- `adv_turnover_inr` & `live_spread_bps` (capacity limit: never exceed `0.5%` of 5m bar liquidity)
- `forecast_uncertainty_sigma` & `strategy_reliability` (rolling OOS bucket)
- `corr_vector` (intraday 5m return correlation vs. open MIS positions & batch peers)
- `marginal_portfolio_expectancy_inr` (expected net INR contribution of adding `Δnotional`)

---

## 4. Comparison of Five Intraday Allocation Methodologies

| Method | Strengths | Failure Mode | Verdict |
|---|---|---|---|
| **1. Risk-Budget (Inv-Vol / ATR)** | Simple, robust, no return forecast needed | Treats high-edge and marginal setups equally | **Use as baseline / fallback** |
| **2. Expected-Return Weighted** | Concentrates on highest `E[Net INR]` | Over-bets noisy forecasts; ignores correlation | Reject standalone |
| **3. Volatility-Adjusted** | Stabilizes risk across high/low beta names | Blind to edge & transaction costs | Incomplete alone |
| **4. Constrained Portfolio-Level Utility (Recommended)** | Jointly balances uncertainty-shrunk `E[Net INR]`, Ledoit-Wolf shrunk intraday covariance, exact `CostModel.upstox_intraday()` cost drag, and liquidity caps | Requires shrunk covariance + modest compute (`<5 ms` CPU) | **RECOMMENDED PRIMARY** |
| **5. Constrained Fractional Kelly** | Asymptotically maximizes log wealth when `p` and payoff are exact | **Catastrophic blow-up** if `p` is miscalibrated (`Brier >= 0.25`) | **GATED:** Disabled until `p_win` & payoff pass strict OOS calibration (`<= 0.25×` Kelly ceiling!) |

### Primary Formula (Uncertainty-Shrunk Marginal Expectancy Utility)
$$\hat{\mu}_{\text{net},i}^{\text{adj}} = \frac{\mu_{\text{net},i}}{1 + \kappa (\sigma_{\mu,i} / \sigma_i)^2}$$
$$\max_{w \ge 0} \; \sum_i \hat{\mu}_{\text{net},i}^{\text{adj}} \cdot w_i \cdot E - \frac{\lambda}{2} w^\top \Sigma_{\text{intraday}} w \cdot E - \tau \sum_i c_i^{\text{MIS}}(w_i E)$$
- Subject to all existing `RiskLimits` (`max_position_exposure_pct`, `max_sector_exposure_pct`, `max_capital_allocation_pct`, `max_open_positions`, liquidity/spread ceiling).
- **Intraday Note on Risk-Limit Alignment:** Because existing `max_position_exposure_pct=25%` is preserved unchanged here, if future OOS evidence shows that higher intraday concentration or MIS-specific sizing materially raises net INR profit within hard `3.0%` daily-loss limits, any limit change must be submitted as a **separate evidence-backed approval proposal** — never changed silently.

---

## 5. Explicit Intraday Cash Buckets & `CashRetentionRationale`
100% of intraday capital is categorized on every allocation cycle:
1. `DEPLOYED_MIS` — Marked notional of active intraday positions.
2. `RESERVED_PENDING_MIS` — Cash locked for in-flight BUY/short-margin orders (closing the `_pending_fills` reservation gap).
3. `RISK_BUFFER_MIS` — Reserved cushion for slippage, fees, and intraday margin variation.
4. `INTENTIONAL_IDLE_CASH` — Deliberately held because no remaining opportunity clears net-EV / spread / regime hurdles (e.g., quiet midday chop or `ABNORMAL` shock).
5. `INEFFICIENCY_IDLE_CASH` — Stranded capital blocked by slot/cap/rounding constraints despite positive expected utility (tracked for continuous diagnosis).
