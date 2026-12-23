# Strategy Competition (Loop D) & Shadow Evaluation Specification

**Modules:** [`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py), [`agents/shadow_evaluator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/shadow_evaluator.py)

---

## 1. Five Competing Strategy Classes

| Strategy (`strategy_name`) | Primary Horizon | Bull Suitability | Sideways Suitability | Bear Suitability | Core Signal Logic |
|---|---|---|---|---|---|
| `MomentumContinuationStrategy` (`momentum_continuation`) | 20d | `1.00` | `0.45` | `0.05` | Above SMA50/200, `trend_r2_63d >= 0.30`, `rs_vs_nifty >= 0.5%`, `WAIT` if `dist_sma20 >= 8%` |
| `BreakoutConfirmationStrategy` (`breakout`) | 15d | `0.92` | `0.55` | `0.05` | `dist_50d_high >= -2.0%`; emits `REQUEST_EVIDENCE` if `vol_ratio < 0.85x` pre-refresh |
| `MeanReversionPullbackStrategy` (`mean_reversion`) | 7d | `0.65` | `1.00` | `0.35` | `RSI <= 40` or `Z20 <= -1.15`, `dist_SMA200 > -4%`, blocked in `ABNORMAL`/`SHOCK` |
| `RelativeStrengthRotationStrategy` (`relative_strength`) | 21d | `0.95` | `0.72` | `0.10` | `rs_vs_nifty >= 2.0%`, `rs_vs_sector >= 0.0%`, top-sector bonus (`rank <= 3`) |
| `VolAdjustedTrendStrategy` (`vol_adjusted_trend`) | 25d | `0.98` | `0.42` | `0.05` | `vol_20d <= 34%`, `trend_r2_63d >= 0.42`, `efficiency_ratio >= 0.25`, above SMA200 |

---

## 2. Competition, Cross-Challenges, Evidence Requests & Withdrawals

1. **Proposal Emission:** All 5 strategies evaluate `StockResearchDossier` independently (`STRATEGY_PROPOSAL_GENERATED`) returning `PROPOSE_BUY`, `WAIT`, `REJECT`, or `REQUEST_EVIDENCE`.
2. **Cross-Strategy Challenge Pass (`STRATEGY_CHALLENGE_RAISED`):**
   - `mean_reversion` challenges stretched momentum/breakout (`dist_sma20 >= 6.5%` or `dist_sma50 >= 12%`, `severity=0.45`).
   - `vol_adjusted_trend` challenges falling-knife mean reversion (`dist_sma200 < -2%` or expanding/shock vol, `severity=0.50`).
   - `breakout` challenges unconfirmed overhead-resistance entries (`dist_to_resistance <= 1.2%` without `volume_confirmed`, `severity=0.40`).
   - `relative_strength` challenges weak-sector longs (`sector_rank >= 6` or `rs_vs_sector < 0`, `severity=0.30`).
   - `momentum_continuation` challenges negative-20d breakouts (`ret_20d <= 0`, `severity=0.35`).
   - Each challenge reduces `adjusted_score` & `confidence` by `severity * 0.25`.
3. **Hypothesis Withdrawal (`STRATEGY_HYPOTHESIS_WITHDRAWN`):** If challenges push `adjusted_score < 0.22`, the proposal transitions to `WITHDRAW`.
4. **Evidence Refresh Loop (`EVIDENCE_REQUESTED`):** If `REQUEST_EVIDENCE` leads unrefreshed proposals, emits `DecisionAction.WAIT` (`risk_rejection_reason="awaiting_additional_evidence"`) and triggers one targeted re-verification by `StockResearchAgent`.

---

## 3. Upstox Cost-Adjusted Expected Value & Deterministic Shadow Risk Gate

Every candidate emits a full 25-field `TradeDecisionRecord` (`execution_method="SHADOW_CNC_PROPOSAL"`):
- Computes integer share size `prop_qty` bounded by 15% of `capital_inr` and inverse-volatility scaling (`min(1.0, 0.22 / max(0.12, vol_20d))`).
- Calculates exact Upstox CNC round-trip fee + dynamic slippage (`cost_inr`, `cost_pct`) via `estimate_delivery_round_trip_cost()`.
- Enforces:
  - `expected_net_return_pct = expected_gross_return_pct - cost_pct >= 0.75%`
  - `risk_reward_ratio = net_ret_pct / max(expected_risk_pct, 0.25) >= 1.20`
  - `uncertainty_pct <= 65.0%`
  - Non-`OUTAGE` feed + optional `RiskManager.validate_order()` shadow check.
- Failed checks explicitly persist `DecisionAction.REJECT` + `ShadowOutcomeStatus.NO_TRADE` (never forced through).

---

## 4. Event-Triggered Reassessment & Shadow Outcome Tracking

- **Live Reassessment (`REASSESSMENT_TRIGGERED`):** Incoming `MARKET_REGIME_CHANGED`, `VOLATILITY_EXPANSION_DETECTED`, `CORRELATION_BREAKDOWN`, `LIQUIDITY_DETERIORATION`, `MARKET_ANOMALY_DETECTED`, or price drop below `stop_loss_price` withdraws active proposals (`STRATEGY_HYPOTHESIS_WITHDRAWN`), records an updated `REJECT` `TradeDecisionRecord`, and marks `ShadowOutcomeStatus.INVALIDATED`.
- **`ShadowOutcomeEvaluator` (`shadow_outcome_evaluator`):** Marks `OPEN` shadow `BUY` proposals to market on new `MARKET_SNAPSHOT_READY` ticks, computing realized net P&L after `CostModel.upstox_delivery()` + slippage and closing at `stop_loss_price`, `target_price`, or `horizon_days`.
- **Causal Replay (`run_phase3_historical_replay`):** Walks multi-symbol history bar-by-bar strictly slicing `[:t+1]` after an explicit `warmup_bars` boundary and verifying determinism via `determinism_sha256`.
