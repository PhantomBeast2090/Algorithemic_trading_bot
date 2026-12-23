# Phase 3.6 Entry Timing Repair & Comparative Analysis

**Source Data:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json) (`entry_timing_comparison`, `C_entry_only`)  
**Implementation:** [`agents/stock_research.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/stock_research.py) (causal timing metrics) and `_check_entry_timing()` in [`agents/strategy_intelligence.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/strategy_intelligence.py)

---

## 1. Diagnosis: Why Baseline Entries Struggled Immediately After Signal

Phase 3.5 established two structural entry defects:
1. Confidence monotonicity inverted (`HIGH` confidence earned `-0.483%` net / `36.05%` WR vs `MID` `45.24%` WR) because `momentum_continuation` and `relative_strength` scored highest when `63d R^2`, `21d RS`, and short-term slope peaked simultaneously — triggering buys right near 20-day highs or into unconfirmed resistance.
2. In TRAIN (`<= 2024-06-30`, `N = 136`):
   - **Controlled pullback (`pb_20h` in `[-6%, -1.5%]`):** `n = 61`, `+1.009%` net, `52.5%` WR.
   - **At 20d high (`pb_20h > -1.5%`):** `n = 69`, only `+0.243%` net, `44.9%` WR.
   - **Resistance headroom `<= 1.2%` without volume confirmation:** `n = 30`, `-0.073%` net (`43.3%` WR) vs headroom `> 1.2%`: `+0.963%` (`54.4%` WR, `n = 68`).
   - **ATR-normalized extension (`dist_SMA20 / ATR14`) `< 0.5 ATR`:** broken trend `-2.200%` (`n = 14`), whereas `0.5..1.5 ATR` earned `+1.015%` (`58.3%` WR).

---

## 2. Four Causal Entry Modes Tested Under Identical Costs

All 4 alternative entry timing rules ran identically against Baseline A (`cost = CostModel.upstox_delivery()`, `₹15,000` ref slot, `5 bps` slip, `UPSTOX_SANDBOX=True`):

1. **`controlled_retracement` (Phase 3.6 Default `C_entry_only`):** Requires `ext_atr_sma20 in [0.25, 2.40]`, `ext_atr_sma50 <= 4.50`, `pb_20h in [-6.5%, -1.2%]` (unless breaking out `<= 1.2%` with `vol >= 1.15x` & volume confirmation), and volume confirmation near resistance (`<= 1.2%`). Extended or premature highs emit **`ProposalStance.WAIT`**.
2. **`consolidation_tight`:** Requires 5-day High-Low range compression `<= 3.0x ATR(14)` with `> 1.0%` resistance clearance.
3. **`breakout_retest`:** Requires a causal breakout above prior 21–50d high followed by a low-side retest holding `>= 0.985x` breakout level (or volume-confirmed pullback `-6.5%..-1.2%`).
4. **`atr_extension_band`:** Caps ATR extension from SMA20 strictly to `[0.25, 2.25]` ATR and SMA50 `<= 4.50` ATR without requiring 20d-high pullback depth.

---

## 3. Empirical Head-to-Head Comparison (FULL, VALIDATION, HOLDOUT)

| Entry Timing Mode | Wait Count | Accepted FP Rate | Full `N` / Mean % / PF / MaxDD / Net P&L | Validation `N` / Mean % / WR | Untouched Holdout `N` / Mean % / WR |
|---|---:|---:|---:|---:|---:|
| **`A_baseline` (Unfiltered)** | `1` | `53.11%` | `255` / `-0.401%` / `0.844` / `24.45%` / `-₹11,871` | `64` / `-1.568%` / `31.2%` | `54` / `-1.441%` / `27.8%` |
| **`controlled_retracement` (`C`)** | `106` | `51.22%` | `124` / `-0.073%` / `0.973` / **`10.75%`** / `-₹907` | `33` / `-0.775%` / `39.4%` | `28` / `-1.969%` / `21.4%` |
| **`consolidation_tight`** | `71` | **`46.91%`** | `163` / **`+0.009%`** / `1.004` / `15.35%` / `+₹183` | `41` / **`-0.524%`** / **`43.9%`** | `41` / `-2.328%` / `19.5%` |
| **`breakout_retest`** | `83` | `52.38%` | `175` / **`+0.010%`** / **`1.011`** / `15.32%` / **`+₹528`** | `44` / `-1.175%` / `34.1%` | `37` / **`-1.208%`** / **`29.7%`** |
| **`atr_extension_band`** | `68` | `51.43%` | `143` / `-0.146%` / `0.917` / `13.84%` / `-₹3,329` | `37` / `-1.016%` / `37.8%` | `38` / `-1.894%` / `23.7%` |

### Counterfactual Evidence & Rolling Stability
- In `C_entry_only`, **`106` deferred `WAIT` signals** (94 non-overlapping evaluated at 20d) averaged **`-0.734%`** 20d forward net return (`47.87%` positive), confirming deferred chases underperformed on average.
- On `TRAIN`, `C_entry_only` delivered **`+1.139%`** net (`57.1%` WR, PF **`1.659`**, MaxDD **`2.37%`**, `+₹9,408.82`), and on `VALIDATION` it cut Baseline's `-₹12,471.85` loss (`-1.568%`) down to `-₹3,612.52` (`-0.775%`, `+0.793%` delta) while slicing Full Max DD in half (`24.45% -> 10.75%`).
- **Why Holdout Still Failed (`p = 0.5749`):** On the 2025–2026 Holdout (`Nifty +0.49%`), ALL four entry-timing gates still lost **`-1.208%` to `-2.328%`** (`20%–30%` WR). Delaying entry from an extended peak to a 2%–6% pullback reduces initial drawdown and improves Validation/Full metrics, **but cannot overcome weak underlying trend persistence when breakouts fail in sideways/choppy index tapes.**
