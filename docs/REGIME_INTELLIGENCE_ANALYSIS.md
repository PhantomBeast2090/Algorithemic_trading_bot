# Phase 3.6 Market Regime Intelligence Analysis

**Source Data:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json) (`A_baseline` vs. `D_regime_only`)  
**Implementation:** `_classify_market_substate()` & `_compute_regime_probabilities()` in [`agents/continuous_market_intel.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/continuous_market_intel.py) and [`agents/market_state.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/market_state.py)

---

## 1. Why 96.1% of Baseline Trades Fired Under `TRENDING_BULL`

In `A_baseline`, **`244` of `255` (`95.7%`; `244/254` in Phase 3.5)** executed trades occurred under `TRENDING_BULL` (losing `-₹12,283.71`, `39.75%` WR across `2024–2026`), despite Nifty 50 returning only `+5.70%` in Validation (`MaxDD 15.77%`) and `+0.49%` in Holdout (`MaxDD 15.56%`). Auditing Loop B uncovered **three structural defects**:
1. **Low `TRENDING_BULL` Bar:** Baseline awarded `+2.2` log-score whenever `dist_SMA200 > +1%` and `ret_21d > +0.5%`, plus `+1.4` if `pct_above_sma50 >= 55%`. It never checked benchmark **trend efficiency**, **SMA50 break**, or **narrow participation**!
2. **Excessive EMA Inertia (`prior_w = 0.35`):** Blending `0.35 * prev_state` delayed regime shifts across multiple weekly scans even when breadth collapsed or volatility spiked.
3. **Blanket `SHOCK` MR Ban:** Loop C rejected `N = 150` `market_vol_shock` setups in Phase 3.5 (`+4.669%` 20d net) indiscriminately, blocking oversold `mean_reversion` washouts during panic reversals.

---

## 2. Structural Upgrade: 7-Substate Market Diagnostic (`D_regime_only`)

Phase 3.6 computes benchmark `trend_persistence` (`0.55 * R^2_63d + 0.45 * Eff_20d`) and cross-sector `sector_dispersion_pct` to map observable macro states cleanly into `MarketState.regime_substate` (keeping the 7 canonical `PROBABILITY_REGIMES` intact for downstream contracts while cutting EMA inertia `0.35 -> 0.15`, `0.0` on stress):

- **`HEALTHY_DIRECTIONAL_BULL`**: `dist_SMA200 > 1%`, `dist_SMA50 > 0.5%`, `ret_21d > 0.5%`, `breadth > SMA50 >= 60%`, non-shock vol -> drives `TRENDING_BULL`.
- **`WEAKENING_BULL`**: above SMA200 (`>= 0%`) yet `dist_SMA50 <= 0%` OR `ret_21d < -0.5%` OR breadth `< 48%` / `delta <= -6%` -> shifts mass to `WEAKENING_TRANSITION` (`mom * 0.45`).
- **`NARROW_PARTICIPATION_RALLY`**: positive index above SMA200 while `breadth > SMA50 < 55%` or `pct_21d+ < 48%` -> shifts mass to `WEAKENING_TRANSITION` / `SIDEWAYS_RANGE` (`mom * 0.50`).
- **`CHOPPY_BULL`**: above SMA200 yet `|ret_21d| <= 2.5%` and `trend_persistence < 0.35` -> shifts mass to `SIDEWAYS_RANGE` (`mom * 0.55`, `MR * 1.10`).
- **`ROTATIONAL_MARKET`**: `sector_dispersion >= 3.8%`, `corr_20d < 0.35`, `breadth 45%–68%` -> favors `relative_strength` (`1.05x`) over generic momentum (`0.65x`).
- **`VOLATILITY_DRIVEN_RECOVERY`**: elevated/expanding vol with `ret_21d > 1.5%` and breadth thrust `>= +3%` -> lifts `RECOVERY_TRANSITION` and permits `mean_reversion` bounces.
- **`CONFIRMED_BEAR`**: below SMA200 (`< -1.5%`) with weak `126d` return or `< 35%` breadth, or negative shock.

---

## 3. Scan Shift & Trade Distribution (`A_baseline` vs. `D_regime_only`)

| Split (`206` Total Scans) | `A_baseline` `TRENDING_BULL` Scans (`Trades`) | `D_regime_only` Substate Scan Distribution | `D` `HEALTHY_BULL` Trades |
|---|---:|---|---:|
| **TRAIN (`85` scans)** | `64 / 85` (`133` trades) | `HEALTHY: 27`, `WEAKENING: 38`, `CONFIRMED_BEAR: 6`, `CHOPPY: 5`, `ROTATIONAL: 5`, `NARROW: 2`, `VOL_REC: 2` | `67` (`+0.499%`) |
| **VALIDATION (`50` scans)** | `28 / 50` (`61` trades) | `HEALTHY: 11`, `WEAKENING: 16`, `CONFIRMED_BEAR: 16`, `CHOPPY: 2`, `ROTATIONAL: 2`, `VOL_REC: 2`, `NARROW: 1` | `33` (`-2.236%`) |
| **HOLDOUT (`71` scans)** | `32 / 71` (`50` trades) | `CONFIRMED_BEAR: 32`, `WEAKENING: 24`, `HEALTHY: 7`, `CHOPPY: 4`, `ROTATIONAL: 3`, `VOL_REC: 1` | `14` (`-1.646%`) |

### Performance Impact
- **Throttling Hostile Exposure:** `D_regime_only` reduced total executed trades by **`49%`** (`255 -> 130`), cutting Validation trades (`64 -> 36`), Holdout trades (`54 -> 20`), and Full Max Drawdown (`24.45% -> 15.13%`).
- **Remaining Limitation:** Even *inside* strictly filtered `HEALTHY_DIRECTIONAL_BULL` windows, trades lost **`-2.236%`** (`21.2%` WR, `N = 33`) on Validation and **`-1.646%`** (`28.6%` WR, `N = 14`) on Holdout (`ROTATIONAL_MARKET` trades lost `-5.380%` on Holdout `n=3`), resulting in Full `-0.646%` (`PF 0.768`, `-₹9,533.96`). Regime filtering accurately identified weak markets and halved exposure, **but it could not rescue trend-continuation entries that still failed even during ostensibly healthy index windows.**
