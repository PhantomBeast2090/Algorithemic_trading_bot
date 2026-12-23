# Loop B: Continuous Market Intelligence Agent Specification

**Modules:** [`agents/continuous_market_intel.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/continuous_market_intel.py), [`backend/dashboard/server.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py)

---

## 1. Agent Role & Subscriptions

`ContinuousMarketIntelligenceAgent` (`name = "loop_b_market_intelligence"`) subscribes to Loop A events on `AsyncEventBus`:
- `EventType.MARKET_SNAPSHOT_READY`: Extracts `MarketObservationBundle` and executes `await process_bundle(bundle)`.
- `EventType.DATA_SOURCE_DEGRADED`: Applies immediate confidence penalty (`max(0.15, 1.0 - fresh_ratio)` capped at `0.85`), appends a `DATA_QUALITY` observation note, and persists updated `MarketState` without waiting for the next full snapshot.

It produces structured observations, regime probabilities, hypotheses, and delta events; it never generates orders or modifies portfolio positions.

---

## 2. Deterministic Quantitative Analytics

### A. Benchmark Trend State (`_analyze_benchmark`)
- Combines historical benchmark daily closes with live valid benchmark mark (`_series_with_live`).
- Classifies `trend_state`:
  - `STRONG_UP`: `dist_sma200_pct > 2.0` and `dist_sma50_pct > 0.5` and `ret_21d_pct > 1.0`
  - `UP`: `dist_sma200_pct >= 0.0` and `ret_21d_pct >= -0.5`
  - `DOWN`: `dist_sma200_pct < -3.0` and `ret_21d_pct < -2.0`
  - `WEAK`: `dist_sma50_pct < -1.0` or `ret_21d_pct < -1.0`
  - `NEUTRAL`: otherwise

### B. Realized Volatility & CUSUM Change-Point Detector (`_analyze_volatility`)
- Computes annualized daily close-to-close realized volatility (`ddof=1`, `sqrt(252)`) over `10d`, `20d`, and `63d` windows plus short-to-long ratio `vol_ratio_10_63 = vol_10d / vol_63d`.
- Evaluates two-sided CUSUM z-score comparing trailing 10-day mean squared return energy against the 63-day baseline (`se_sq = max(1e-8, std(sq_ref) / sqrt(10))`), setting `change_point_detected = abs(cusum_z) >= 2.2`.
- Regime thresholds:
  - `SHOCK`: `vol_20d >= 0.28` or `vol_ratio_10_63 >= 1.75`
  - `EXPANDING`: `vol_ratio_10_63 >= 1.30` or (`cusum_z >= 2.2` and `vol_ratio_10_63 > 1.12`)
  - `CONTRACTING`: `vol_ratio_10_63 <= 0.72` or (`cusum_z <= -2.0` and `vol_ratio_10_63 < 0.85`)
  - `NORMAL`: otherwise

### C. Market Breadth (`_analyze_breadth`)
- Tracks daily advancers, decliners, unchanged counts, AD ratio, `% above SMA50`, `% above SMA200`, `% positive 21d`, and `breadth_delta_pct` vs prior state.
- Classifications:
  - `WASHED_OUT`: `advancers / (advancers + decliners) <= 15%`
  - `DETERIORATING`: `pct_above_sma50 < 35%` or (`breadth_delta_pct <= -8.0` and `pct_above_sma50 < 55%`)
  - `THRUST`: `pct_above_sma50 >= 75%` and `adv_frac >= 65%`
  - `HEALTHY`: `pct_above_sma50 >= 55%`
  - `NARROWING`: otherwise

### D. Sector Strength & Rotation (`_analyze_sectors`)
- Prefers official `NSE_SECTOR_INDICES` closes (`len >= 22`), falling back cleanly to mean constituent returns grouped via `NSE_SYMBOL_TO_SECTOR`.
- Ranks sectors descending by `rs_vs_benchmark_21d_pct`.
- Flags `rotation_detected = True` when the `#1` sector changes (`prev_top != leaders[0]`) or any sector moves `abs(rank_change) >= 3` ranks.

### E. Cross-Asset Correlation (`_analyze_correlation`)
- Evaluates mean off-diagonal Pearson correlation across up to 20 universe equities over `20d` and `63d` windows (`corr_delta = c20 - c63`), plus `20d` benchmark-vs-Gold ETF correlation (`equity_gold_corr_20d`).
- Regimes:
  - `BREAKDOWN_SPIKE`: `c20 >= 0.65` or `corr_delta >= 0.20` or `abs(corr_delta) >= 0.25`
  - `ELEVATED`: `c20 >= 0.45`
  - `DISPERSED`: `c20 <= 0.18`
  - `NORMAL`: otherwise

### F. Liquidity Conditions (`_analyze_liquidity`)
- Compares trailing 5-day average volume & rupee turnover against 20-day baseline across universe symbols, recording `low_liquidity_fraction` (symbols below `0.60x` 20d avg volume).
- Regimes: `DETERIORATING` (`ratio <= 0.55` or `low_liq_frac >= 0.50`), `THINNING` (`ratio <= 0.78` or `low_liq_frac >= 0.30`), `EXPANDING` (`ratio >= 1.25`), else `NORMAL`.

### G. Softmax Posterior Blending, Uncertainty & Hypotheses
- Accumulates deterministic log-evidence scores across all 7 `PROBABILITY_REGIMES`, converts via numerically stable `_softmax()`, and blends smoothly with prior state when present:
  `P_new(r) = 0.65 * P_instant(r) + 0.35 * P_prev(r)` (re-normalized).
- Computes normalized Shannon entropy `regime_uncertainty = H(P) / ln(7)` and `regime_confidence = max(0.05, min(0.99, max(P) * (1.0 - confidence_penalty)))`.
- Maintains stateful `MarketHypothesis` entries (`OPEN`), preserving `hypothesis_id` and `created_at` while conditions persist and dropping resolved hypotheses once invalidated.
- Emits delta events onto `AsyncEventBus` only on genuine state transitions (plus `MARKET_OBSERVATION_UPDATED` every cycle and `MARKET_ANOMALY_DETECTED` when `abs(ret_1d_pct) >= 3.0%`, `WASHED_OUT` breadth, or `SHOCK` volatility occurs).

---

## 3. Read-Only Dashboard Integration

`DashboardDataService.get_intelligence()` ([`backend/dashboard/server.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py)) serves `GET /api/intelligence`, returning:
- `market_state` (primary regime, confidence, uncertainty, all 7 probabilities, benchmark, vol/CUSUM, breadth, sectors, correlation, liquidity, observations, hypotheses, data quality)
- `recent_events` (last 35 persisted events from `event_log`)
- `data_source_health` (from `data_source_health`)
- `agent_health` (from `agent_health`)

[`backend/dashboard/static/index.html`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/static/index.html) renders this live inside the **"Continuous Market Intelligence (Loops A & B)"** section purely read-only.
