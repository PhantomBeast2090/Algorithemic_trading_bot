# UPSHOT — Capital Allocation Validation Plan

**Plan Version:** `v1.0` (Validation Protocol Only — **No Experiments Executed Here**)  
**Holdout Protection:** Strictly respects `PHASE37_RESEARCH_CUTOFF_UTC = 2025-06-30T23:59:59+00:00`. The final holdout (`2025-07-01..2026-12-16`) remains **sealed and untouched** — never loaded for hyperparameter selection, allocator tuning, or threshold calibration.

---

## 1. Twelve Capital Efficiency Metrics

> **Anti-Gaming Rule:** Never evaluate or reward Upshot by capital utilisation alone. Deploying `95%` of equity for lower Sharpe or higher drawdown is **strictly worse** than deploying `50%` with stronger risk-adjusted net returns.

| # | Metric | Exact Formula | Healthy vs. Red Flag |
|---|---|---|---|
| 1 | **Capital utilisation** | $\overline{\text{DeployedNotional}_t / \text{Equity}_t}$ | Regime-appropriate (`50%–85%` in bull trends; `0%–40%` in bear/quiet markets). Red flag: low in healthy bull with valid signals *or* high in bear |
| 2 | **Cash utilisation (share)** | $\overline{\text{Cash}_t / \text{Equity}_t} = 1 - \text{CapUtil}$ | Partitioned into *intentional* vs. *inefficiency* buckets |
| 3 | **Return on deployed capital (RODC)** | $\frac{\text{NetPnL}}{\overline{\text{DeployedNotional}}}$ | Measures raw quality of chosen trades independent of cash drag |
| 4 | **Return on total equity (ROTE)** | $\frac{\text{NetPnL}}{\text{StartingEquity}}$ | Actual account-level net wealth growth (primary objective) |
| 5 | **Capital efficiency** | $\frac{\text{Annualized ROTE}}{\text{Avg Capital Utilisation}}$ vs. risk-free rate | Must exceed cash yield after costs; compares efficiency across deployment levels |
| 6 | **Expected marginal return** | $\frac{\partial E[\text{NetReturn}]}{\partial \Delta \text{Capital}}$ (at margin) | Must stay `> 0` after incremental fees & slippage before deploying next rupee |
| 7 | **Idle capital duration** | Mean/median consecutive sessions where `ImmediatelyDeployable > 10%` equity | Long durations during `TRENDING_BULL` with qualifying candidates signal allocation bottleneck |
| 8 | **Risk-adjusted allocation efficiency** | $\frac{\text{ROTE}}{\sigma_{\text{portfolio}}}$ (Sharpe), Sortino, Calmar | Higher than baseline at equal or lower drawdown |
| 9 | **Opportunity rejection cost** | $\sum_{r \in \text{rejected}} w_r^{\text{hyp}} \cdot R_{r,\text{net}}^{\text{fwd}}$ (counterfactual) | Positive = filter blocked winners (review if chronic); Negative = filter saved money! |
| 10 | **Position-size reduction rate** | $\frac{\text{Count}(\text{qty}_{\text{final}} < \text{qty}_{\text{initial}})}{\text{Count}(\text{proposals})}$ & mean `%` cut | `100%` clamping intraday (PAYTM/VEDL) flags upstream sizing-to-limit mismatch |
| 11 | **Allocation constraint attribution** | Share of reduced notional by binding constraint (`pos_cap`, `sector_cap`, `drift`, `int_floor`, `stale`, `cash`) | Surfaces exact bottleneck rupees (`BANKING` cap, `zero_integer_qty`, etc.) |
| 12 | **Incremental drawdown** | $\text{MaxDD}_{\text{candidate}} - \text{MaxDD}_{\text{baseline}}$ per `+10%` avg deployment | Deployment gain must not cause disproportionate tail drawdown |

---

## 2. Controlled 5-Baseline Experimental Protocol

All five allocators must be tested inside [`backtesting/portfolio_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/portfolio_engine.py) (and intraday replay for Engine A) using **100% identical** inputs:
- **Universe & Data:** Point-in-Time Nifty 50 dataset (`agents/alpha_research/pit_store.py`, strictly `<= 2025-06-30`) — eliminating survivorship bias.
- **Signals:** Exact same entry/exit signal series (no cherry-picking strategies per allocator).
- **Execution:** `next_open` causal fill (zero look-ahead), integer quantities, identical `min_trade_notional` sensitivity tests.
- **Costs & Slippage:** `CostModel.upstox_delivery()` (incl. `₹20` + GST sell DP fee) for CNC, `CostModel.upstox_intraday()` (corrected `0.1%` capped at `₹20` + IPFT) for Intraday, plus `5 bps`/side slippage (and `10 bps` / `1.5×` fee stress tests).
- **Risk Limits:** Identical `RiskLimits` (`max_position_exposure_pct=25%`, `max_sector_exposure_pct=40%`, `max_capital_allocation_pct=80%`, `max_drawdown_pct=10%`).

| Allocator ID | Allocation Rule | Purpose |
|---|---|---|
| **A0 — Baseline (Existing)** | Current greedy `VolScaledMomentum` + `PortfolioBreakout` + `PortfolioRebalancePlanner` (`5%` drift, `buy_order_indices` realloc) / FIFO intraday `25%` clamp | Reference benchmark to beat |
| **A1 — Equal-Weight** | `1/N` across qualifying opportunities (capped by identical `RiskLimits`) | Simple naive diversification benchmark |
| **A2 — Risk-Budget (Inv-Vol / ERC)** | Equal risk contribution using 63d inverse volatility (no return forecast) | Isolates value of risk budgeting alone |
| **A3 — Dynamic Opportunity-Weighted** | Weights proportional to uncertainty-shrunk net EV (no correlation term) | Isolates value of calibrated edge & cost awareness |
| **A4 — Correlation-Aware Marginal-Utility** | Full proposed convex optimizer (`Σ_LW`, uncertainty-shrunk `μ_adj`, switching-cost penalty, soft sector crowding penalty, full-set discrete rounding repair) | Proposed Intelligent Allocator |

### Required Capital-Size Sensitivity Matrix
Because integer rounding and fixed DP/brokerage fees behave drastically differently by account size, run all 5 allocators at:
- **`₹1,00,000`** (current Sandbox capital — tests `zero_integer_qty` & `₹23.60` DP drag)
- **`₹2,50,000`** (intermediate retail scale)
- **`₹5,00,000`** & **`₹10,00,000`** (where fixed fees & integer-share granularity largely vanish)

---

## 3. Walk-Forward, Regime & Statistical Protocol

1. **Chronological Walk-Forward Splits:** Anchored or rolling train (`252d`) / OOS test (`63d` or `126d`) windows strictly within pre-cutoff history (`<= 2025-06-30`).
2. **Hyperparameter Discipline:** Optimizer parameters (`lambda`, `tau`, `kappa`, `gamma`) are selected strictly on training windows (minimal 2–3 point coarse grid — **no fine-tuning**), then frozen for OOS evaluation.
3. **Regime-Stratified Attribution:** Report every metric across:
   - `TRENDING_BULL`
   - `HIGH_VOL_BULL`
   - `CAUTIOUS_SIDEWAYS`
   - `CONFIRMED_BEAR`
4. **Statistical Significance:** Stationary block bootstrap (`N = 1,000` resamples, block length `20d`) for `95%` confidence intervals on `ΔCAGR`, `ΔSharpe`, `ΔMaxDD`, and `ΔROTE - ΔFees` vs. **A0 Baseline** and **A2 Inv-Vol**.
5. **Dual-Engine Simulation (Stage 3b):** Once the unified `AccountLedger` is built in Stage 1, simulate shared-capital Intraday + Swing coordination (`55%` CNC / `20%` MIS / `20%` shared pool / `5%` buffer) vs. isolated `50%/50%` static silos.

---

## 4. Acceptance & Rejection Criteria (Promotion Gate)

To be eligible for Sandbox shadow promotion (Stage 4) and later live Sandbox cutover (Stage 5), **A4** must satisfy **all** mandatory gates on OOS walk-forward results (never a single lucky window):

1. **Net Account Return Improvement:** Median OOS `ΔROTE` `>= 0` **and** beats **A0** net of full Upstox fees + `5 bps` slippage across `≥ 60%` of rolling OOS windows.
2. **Risk-Adjusted Edge:** OOS Sharpe and Sortino strictly `≥ A0` and `≥ A2` (if `A4 ≈ A2`, prefer simpler `A2` Risk-Budget until forecasts are better calibrated!).
3. **Drawdown Discipline:** OOS `MaxDD` not worse than `A0` by more than `+1.0%` absolute (and incremental drawdown per `+10%` deployment stays bounded).
4. **Concentration & Cost Discipline:** Lower peak single-sector concentration than Dec 18's `40.1% BANKING` overshoot when uncorrelated alternatives exist, **and** round-trip fee drag `%` of gross profit does not worsen.
5. **Explainability & Accounting Integrity:** `100%` of equity accounted across the 6 cash buckets (`|sum - equity| ≤ 1e-6`), zero negative cash, zero `RiskManager` bypasses, and deterministic reproducible output hashes.
6. **Rejection Trigger:** If **A4** increases utilisation & turnover while **decreasing** net ROTE or Sharpe under `1.5×` cost stress, **REJECT A4** and retain the simpler risk-budgeting baseline (**A2**) or **A0**.
