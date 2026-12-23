# Phase 3.5 Quantitative Validation & Edge Verification Report

**Study Period:** `2021-12-20` to `2026-12-17` (`1,234` daily bars; `200`-bar warmup; **`2022-10-10` to `2026-12-17` (`4.19` years, `206` weekly causal scans) strictly out-of-sample**)  
**Universe:** 30 Liquid Nifty 50 Stocks across 12 NSE Sectors + `^NSEI` + `GOLDBEES.NS` + 9 NSE Sector Indices  
**Determinism Proof:** Repeated independent runs yielded identical SHA-256 fingerprints (`5a374b9dbcc881fa == 5a374b9dbcc881fa` on 2y slice; full 5y hash `3001d03d468a6e56`)  
**Machine-Readable Evidence:** [`.reports/phase3_5_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_5_validation.json)

---

## 1. Executive Funnel & Performance Summary

Across **6,180 causal candidate evaluations**, **1,214 Stock Research dossiers**, and **1,030 Loop D competitions**, the non-overlapping next-open simulator executed **254 shadow `BUY` trades** (while rejecting 413 Loop D proposals and screening out 4,966 Loop C/Research candidates):

| Metric | Collective Network (`N = 254`) | Benchmark: Nifty 50 (`^NSEI`) | Benchmark: Equal-Wt Universe | Unconditional 20d Random (`N = 102`) |
|---|---:|---:|---:|---:|
| Total Return (on ₹100k Cap / Index) | **`-11.21%`** (`-₹11,206.20`) | `+48.77%` | `+72.08%` | — |
| Mean Gross Return / Trade | `+0.514%` | — | — | — |
| Mean Net Return / Trade | **`-0.386%`** (`95% CI [-1.015%, +0.223%]`) | — | — | **`+0.378%`** |
| Win Rate | `40.16%` (`102W / 152L`) | — | — | `51.96%` |
| Profit Factor | `0.851` | — | — | — |
| Annualized Sharpe / Sortino | `-0.606` / `-0.883` | `0.825` Sharpe | — | — |
| Max Drawdown | `24.40%` | `15.77%` | — | — |
| Avg Holding Period | `12.20` trading days | Buy & Hold | Buy & Hold | `20.0` trading days |
| Total Delivery Costs & Slippage | **`₹28,889.42`** (`~₹113.74/trade`, `~0.90%`) | `₹0` | `₹0` | Included (`0.8%–0.9%`) |
| Monte Carlo `P(Profit > 0)` (2,000 sims) | **`13.3%`** (`p50: -10.84%`, `p95 DD: 30.33%`) | — | — | — |
| Profitable 6m Rolling Windows | `42.9%` (3 / 7) | — | — | — |

---

## 2. Key Structural & Quantitative Findings

1. **Audit Fixed Genuine Execution & Accounting Defects ([DATA_LEAKAGE_AUDIT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/DATA_LEAKAGE_AUDIT.md)):** Fixed probability-weighted EV computation (cutting calibration bias from `-7.482%` to `-2.817%`), causal next-bar open entry + gap-stop + stop-first tiebreak, multi-day intermediate bar stepping, non-overlapping active trade enforcement, same-IST-day live close handling, per-trade slippage propagation, and full `PROPOSED -> ACTIVE -> CLOSED / INVALIDATED / EXPIRED` lifecycle audit records.
2. **Real-Cost Friction & Premature Stops Destroy Positive Gross Drift ([STRATEGY_PERFORMANCE_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/STRATEGY_PERFORMANCE_REPORT.md)):** Accepted candidates produced `+0.514%` gross return per trade, but Upstox CNC delivery fees (`₹23.60` DP + `0.2%` STT + fees + slippage on `₹15k` lots) imposed `~0.90%` cost drag (`₹28,889.42` total), flipping net expectancy to `-0.386%` (`-11.21%`). Furthermore, holding-period sensitivity showed fixed 30d holds returned `+0.336%` net vs. `-0.957%` at 5d and `-0.386%` with tight ATR stops (`12.2d` avg hold).
3. **Cross-Strategy Challenges Clearly Add Signal; High Confidence Does Not:**
   - Unchallenged collective BUYs (`N=74`) averaged **`+0.425%`** net vs. **`-0.719%`** net on challenged BUYs (`N=180`), proving cross-strategy objections carry strong negative selection value when enforced.
   - Conversely, heuristic confidence terciles failed monotonicity (`HIGH` confidence earned `-0.483%` net / `36.05%` win vs. `-0.123%` / `45.24%` in `MID`), and `MarketState` labeled `96.1%` (`244/254`) of executed trades as `TRENDING_BULL`, failing to throttle exposure during choppy 2024–2025 consolidations.
4. **Filter & Strategy Landscape:** `research_fail` (`-0.715%`), `low_composite_score` (`-0.856%`), and `ev_or_rr` (`-0.682%`) rejection gates reliably excluded losers, whereas `market_vol_shock` (`+4.669%`, `N=150`) over-conservatively banned post-volatility rebound setups. `momentum_continuation` and `relative_strength` overlapped (`0.716` Jaccard) and lost money after costs; `breakout` produced `0` trades; `vol_adjusted_trend` (`+0.683%`, `N=5`) is far too small to judge.

---

## 3. Final Phase 3.5 Assessment

> **Final Assessment: `B. No reliable evidence of an edge yet.`**

**Quantitative Justification & Statistical Limitations:**
- Over `N = 254` non-overlapping out-of-sample trades spanning 4.19 years (2022–2026) across 30 liquid NSE large caps, the collective network produced **`-0.386%`** mean net return (`95% bootstrap CI [-1.015%, +0.223%]`), **`0.851`** profit factor, **`-0.606`** annualized Sharpe, **`13.3%`** Monte Carlo probability of profit, and underperformed Nifty 50 buy-and-hold (`+48.77%`), equal-weight universe (`+72.08%`), and unconditional random 20-day entries (`+0.378%` net).
- Neither `momentum_continuation` (`N=254`, PF `0.811`), `relative_strength` (`N=111`, PF `0.946`), `mean_reversion` (`N=16`, PF `0.777`), nor `breakout` (`N=0`) demonstrated an independent post-cost edge. `vol_adjusted_trend` (`PF 1.229`) has only `N = 5` trades (`95% CI [-3.286%, +4.449%]`), far short of statistical significance.
- Note on statistical boundaries: residual survivorship bias from 2026 constituent membership likely makes historical NSE benchmark and individual drift estimates *more favorable* than point-in-time reality, reinforcing conclusion **B** — **live or Phase 4 ML scaling must NOT be built on top of negative-expectancy heuristic rules before addressing the root structural causes documented in [PHASE_3_5_RECOMMENDATIONS.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/PHASE_3_5_RECOMMENDATIONS.md).**
