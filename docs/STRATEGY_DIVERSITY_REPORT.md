# Phase 3.6 Strategy Diversity & Exact Trade-Count Reconciliation Report

**Source Data:** [`.reports/phase3_6_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_6_validation.json) (`reconciliation`, `diversity_audit`, `standalone_full`)

---

## 1. Exact Algebraic Reconciliation: Proposals vs. Executed Trades (Zero Double Counting)

| Run Variant | Candidates Scanned | Dossiers Passed | Loop D Comp | `PROPOSE_BUY` Pool (All 5 Strats) | Multi-Strat Consensus (`>=2`) | Blocked Duplicate `HOLD` | Deferred `WAIT` | Rejected `REJECT` | Unique Collective `BUY` | Active at End | **Unique Executed Trades** *(Sum by Winner)* |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **`A_baseline`** | `6,180` | `1,214` | `1,030` | `2,367` | `524` | `261` | `1` | `509` | **`259`** | `4` | **`255`** (`momo:176 + rs:63 + mr:16`) |
| **`B_challenge_only`** | `6,180` | `1,214` | `1,030` | `2,367` | `577` | `201` | `124` | `516` | **`189`** | `3` | **`186`** (`momo:136 + rs:49 + mr:1`) |
| **`C_entry_only`** | `6,180` | `1,214` | `1,030` | `1,469` | `379` | `100` | `106` | `700` | **`124`** | `0` | **`124`** (`momo:95 + rs:11 + mr:16 + vat:2`) |
| **`D_regime_only`** | `6,180` | `1,124` | `952` | `1,459` | `267` | `137` | `1` | `680` | **`134`** | `4` | **`130`** (`momo:88 + rs:40 + mr:2`) |
| **`E_economics_only`** | `6,180` | `1,214` | `1,030` | `2,367` | `505` | `286` | `1` | `570` | **`173`** | `3` | **`170`** (`momo:119 + rs:44 + mr:7`) |
| **`F0_combined_uncal`** | `6,180` | `1,124` | `952` | `894` | `180` | `36` | `178` | `706` | **`32`** | `0` | **`32`** (`momo:12 + rs:11 + vat:5 + mr:4`) |
| **`F_combined`** | `6,180` | `1,124` | `952` | `894` | `180` | `14` | `179` | `749` | **`10`** | `0` | **`10`** (`momo:7 + vat:2 + rs:1`) |

- **Accounting Invariant Verified:** Across every single variant, `unique_executed_trades + active_at_end == unique_collective_buys`, `unique_executed_trades == sum(unique_executed_by_winner.values())`, and `BUY + HOLD + WAIT + REJECT == competitions_run`. Multiple competing `PROPOSE_BUY` labels (`2,367` total proposals in `A`) never inflated collective executed counts (`255`).

---

## 2. Audit of Momentum vs. Relative Strength Overlap (`0.716 -> 0.281`)

In `A_baseline`, `momentum_continuation` and `relative_strength` shared **`0.716`** proposal Jaccard overlap (and `vol_adjusted_trend` overlapped `0.560` / `0.511`), confirming they largely responded to the same strong-trailing-return Nifty stocks.

### Role Differentiation Under `D_regime_only`
Tightening `momentum_continuation` (`min R^2 0.30 -> 0.40`), requiring `sector_rank <= 4` (or `RS >= 5%`) on `relative_strength`, and boosting `relative_strength` inside rotational markets/sector leaders cut `momentum_continuation <-> relative_strength` Jaccard overlap sharply from **`0.716` to `0.281`** (`mean_reversion` stayed orthogonal at `0.000–0.003`).

### Solo vs. Dual-Signal Execution Attribution
| Group | `A_baseline` (`N` / Mean Net / WR) | `D_regime_only` (`N` / Mean Net / WR) | `E_economics_only` (`N` / Mean Net / WR) |
|---|---:|---:|---:|
| **Solo `momentum_continuation`** | `32` / `+0.997%` / `56.25%` | `41` / `+0.441%` / `48.78%` | `23` / **`+3.295%`** / `65.22%` |
| **Solo `relative_strength`** | `26` / `+1.539%` / `50.00%` | `18` / `-1.235%` / `33.33%` | `17` / `-0.193%` / `41.18%` |
| **Consensus (`Momo + RS` Together)** | **`181` / `-0.943%` / `34.81%`** | **`69` / `-1.153%` / `31.88%`** | **`123` / `-0.243%` / `41.46%`** |

- **Empirical Takeaway:** Consensus agreement between `momentum_continuation` and `relative_strength` (`N = 181` in `A`, `-0.943%`) did **NOT** provide independent ensemble confirmation — it actually identified crowded high-beta stocks that reversed worse than solo signals (`+0.997%` / `+1.539%`), confirming high factor collinearity!

---

## 3. Standalone Per-Strategy Performance (`A_baseline` vs. `E_economics_only`)

| Standalone Strategy | `A_baseline` FULL (`N` / WR / Mean / PF / Net P&L) | `E_economics_only` FULL (`N` / WR / Mean / PF / Net P&L) | `E` HOLDOUT (`N` / Mean / WR) |
|---|---:|---:|---:|
| `momentum_continuation` | `257` / `38.9%` / `-0.653%` / `0.778` / `-₹17,684` | `174` / `43.7%` / `+0.221%` / `1.100` / `+₹10,102` | `32` / `-1.431%` / `31.2%` |
| `relative_strength` | `112` / `42.9%` / `-0.367%` / `0.933` / `-₹2,448` | `107` / `49.5%` / `+0.554%` / `1.267` / `+₹14,722` | `22` / `-1.469%` / `40.9%` |
| `mean_reversion` | `16` / `50.0%` / `-0.217%` / `0.777` / `-₹568` | `7` / `57.1%` / `+0.550%` / `1.772` / `+₹1,057` | `1` / `-2.364%` / `0.0%` |
| `vol_adjusted_trend` | `5` / `60.0%` / `+0.683%` / `1.229` / `+₹283` | `18` / `55.6%` / `+0.563%` / `1.272` / `+₹2,239` | `1` / `+1.925%` / `100%` |
| `breakout` | `0` (`cost-gated`) | `0` (`cost-gated`) | `0` |

`mean_reversion` and `vol_adjusted_trend` remain preserved as genuinely distinct orthogonal sleeves (`0.006–0.063` MR overlap, `PF 1.772` and `1.272` in `E`), though both require dedicated setup tuning/frequency research (`N = 7..18` full, `N = 1` Holdout — far too small to promote).
