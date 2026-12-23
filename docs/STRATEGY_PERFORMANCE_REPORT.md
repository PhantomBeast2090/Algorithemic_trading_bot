# Phase 3.5 Strategy Performance, Competition & Counterfactual Report

**Study Span:** `2022-10-10` to `2026-12-17` (4.19 OOS years, 200-day warmup from `2021-12-20`, 206 weekly scan steps across 30 Nifty 50 stocks + `^NSEI` + `GOLDBEES.NS` + 9 NSE Sector Indices; deterministic SHA-256: `3001d03d468a6e56`; source: [`.reports/phase3_5_validation.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_5_validation.json))

---

## 1. Collective & Standalone Multi-Year Strategy Performance

| Strategy | Signals | Executed | Wins / Losses (`Exp`) | Win Rate | Mean Gross | Mean Net | Profit Factor | Sharpe | Max DD | Total Net P&L | MC P(Profit) | Profitable 6m Windows |
|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Collective Network** | 671 | **254** | 102 / 152 (82 exp) | `40.16%` | `+0.514%` | **`-0.386%`** | `0.851` | `-0.606` | `24.40%` | **-₹11,206.20** | `13.3%` | `42.9%` (3/7) |
| `momentum_continuation` | 258 | **254** | 101 / 153 (78 exp) | `39.76%` | `+0.329%` | **`-0.572%`** | `0.811` | `-0.931` | `25.63%` | -₹14,692.52 | `6.8%` | `28.6%` (2/7) |
| `relative_strength` | 115 | **111** | 48 / 63 (34 exp) | `43.24%` | `+0.583%` | **`-0.343%`** | `0.946` | `-0.308` | `10.32%` | -₹1,944.67 | `38.8%` | `33.3%` (2/6) |
| `mean_reversion` | 16 | **16** | 8 / 8 (12 exp) | `50.00%` | `+0.636%` | **`-0.217%`** | `0.777` | `-0.161` | `1.40%` | -₹567.59 | `36.1%` | `40.0%` (2/5) |
| `vol_adjusted_trend` | 5 | **5** | 3 / 2 (1 exp) | `60.00%` | `+1.548%` | `+0.683%` | `1.229` | *n<15* | `0.64%` | +₹283.19 | `58.8%` | `66.7%` (2/3) |
| `breakout` | 0 | **0** | 0 / 0 | — | — | — | `0.0` | *n<15* | `0.00%` | ₹0.00 | — | — |

*(Every strategy had zero overlapping positions per symbol. `breakout` produced zero cost-gated entries because its ATR-scaled target EV after `~1%` small-lot Upstox fees rarely exceeded `+0.75%`. `vol_adjusted_trend` shows positive nominal metrics only on `N=5` trades — statistically inconclusive with `95% CI [-3.286%, +4.449%]`.)*

---

## 2. Rolling Walk-Forward, Regime & Sector Attribution (Collective Network)

### Rolling ~6-Month OOS Windows
| Window | Trades | Wins | Net P&L (INR) | Mean Net % |
|---|---:|---:|---:|---:|
| `2022-10-10 .. 2023-06-16` | 36 | 16 | `+₹856.09` | `+0.241%` |
| `2023-06-16 .. 2024-02-23` | 78 | 44 | **`+₹14,805.72`** | `+1.515%` |
| `2024-02-23 .. 2024-11-04` | 64 | 22 | **`-₹12,239.47`** | `-1.557%` |
| `2024-11-04 .. 2025-07-11` | 24 | 5 | **`-₹6,604.41`** | `-2.159%` |
| `2025-07-11 .. 2026-03-19` | 46 | 12 | **`-₹8,210.94`** | `-1.594%` |
| `2026-03-19 .. 2026-11-30` | 5 | 3 | `+₹866.95` | `+0.931%` |
| `2026-11-30 .. 2026-12-14` | 1 | 0 | `-₹680.14` | `-4.761%` |

- Performance concentrated heavily in the broad 2023–early-2024 bull rally (`+₹14.8k`), followed by sustained drawdown (`-₹27.0k` cumulative) across the 2024–early-2026 choppy/rotational Nifty tape where **244 of 254 trades (`96.1%`) still fired under `MarketState = TRENDING_BULL`**, exposing overly sticky `TRENDING_BULL` scoring even during choppy multi-month consolidations (`2024-11..2025-07` had only `20.8%` win rate!).

### Sector Attribution Summary (`N = 254`)
- **Net Profitable Sectors:** `PHARMA` (`N=10`, `70.0%` win, `+2.494%`, `+₹3,356.97`), `ENERGY` (`N=48`, `54.2%` win, `+0.982%`, `+₹6,936.79`), `INFRA_CAPITAL_GOODS` (`N=20`, `50.0%` win, `+0.189%`, `+₹636.16`).
- **Worst Sectors:** `METALS` (`N=15`, `-2.405%`, `-₹4,558.41`), `CEMENT_MATERIALS` (`N=14`, `-1.777%`, `-₹3,148.75`), `BANKING` (`N=33`, `-0.828%`, `-₹3,829.90`), `FINANCIAL_SERVICES` (`N=15`, `-1.513%`, `-₹2,562.20`), `IT` (`N=35`, `-0.432%`, `-₹2,743.19`), `TELECOM` (`N=17`, `-1.337%`, `-₹2,710.19`).

---

## 3. Holding-Period & Transaction Cost Sensitivity

### Holding-Period Sensitivity (Same Accepted Entries, Net of Costs)
| Horizon After Next-Open | `N` | Mean Net Return % | Win Rate |
|---|---:|---:|---:|
| `5d` | 245 | `-0.957%` | `33.06%` |
| `10d` | 243 | `-0.883%` | `42.80%` |
| `20d` | 240 | `-0.162%` | `47.08%` |
| **`30d`** | 239 | **`+0.336%`** | **`48.12%`** |

### Transaction Cost & Slippage Multiplier Sensitivity (`N = 254`)
| Multiplier | Total Costs INR | Mean Net Return % | Total Net P&L INR | Win Rate | Profit Factor |
|---:|---:|---:|---:|---:|---:|
| `0.5x` | `₹14,444.61` | **`+0.064%`** | **`+₹3,238.47`** | `40.94%` | `1.049` |
| **`1.0x` (Realistic Baseline)** | `₹28,889.35` | **`-0.386%`** | **`-₹11,206.27`** | `40.16%` | `0.851` |
| `1.5x` | `₹43,334.22` | `-0.836%` | `-₹25,651.14` | `38.58%` | `0.694` |
| `2.0x` | `₹57,779.22` | `-1.285%` | `-₹40,096.14` | `36.61%` | `0.568` |

At realistic `1.0x` Upstox delivery fees + slippage on `₹15k` reference lots (`~₹113.74` avg round-trip fee per trade), cost drag wipes out the thin `+0.514%` gross signal return completely; only at half friction (`0.5x` — equivalent to larger `₹40k+` position tickets diluting flat DP/brokerage fees) does net expectancy cross break-even (`+0.064%`, PF `1.049`), and even then remains statistically indistinguishable from random `20d` entries (`+0.378%`).

---

## 4. Strategy Competition Independence & Challenge Audit

### Pairwise Proposal Overlap (Jaccard Index) & Daily Return Correlation
- **Substantial Redundancy:** `momentum_continuation` & `relative_strength` show **`0.716`** proposal Jaccard overlap (and `0.560` with `vol_adjusted_trend`); return correlations range `+0.381` to `+0.477`.
- **Genuine Orthogonality:** `mean_reversion` has near-zero overlap (`0.006–0.011`) and **`-0.899`** daily return correlation with `relative_strength` — confirming `mean_reversion` offers true diversification if signal frequency & cost efficiency improve.

### Cross-Strategy Challenge Effectiveness (High-Value Empirical Proof)
- **Unchallenged Collective BUYs (`N = 74`):** **`+0.425%`** mean net return per trade!
- **Challenged Collective BUYs (`N = 180`):** **`-0.719%`** mean net return per trade!
- **Interpretation:** Loop D's cross-strategy challenge mechanism already possesses **genuine diagnostic power (`+1.14%` spread between unchallenged and challenged outcomes)**, yet because challenges only subtracted `severity * 0.25` from ranking score without vetoing or escalating the hurdle rate, 180 challenged trades executed anyway and dragged down the entire collective portfolio.

---

## 5. Non-Overlapping Rejection & `WAIT` Counterfactual Audit

| Decision Bucket | Non-Overlapping `N` | Mean 20d Fwd Net % | Median 20d Net % | % Positive | % `>= +2%` Movers | Filter Verdict |
|---|---:|---:|---:|---:|---:|---|
| **`accepted_BUY`** | 240 | `-0.162%` | `-0.293%` | `47.08%` | `33.33%` | Too weak (`52.9%` FP rate) |
| `research_reject:large_1d_swing_10d` | 9 | **`-4.527%`** | `-3.936%` | `22.22%` | `22.22%` | **Valuable protective filter** |
| `research_reject:volatility_shock` | 4 | `-0.935%` | `-4.072%` | `25.00%` | `25.00%` | Protective (small `N`) |
| `loopc_reject:low_composite_score` | 178 | **`-0.856%`** | `-0.885%` | `42.70%` | `32.02%` | **Valuable filter** |
| `research_reject:research_fail` | 122 | **`-0.715%`** | `-1.768%` | `38.52%` | `28.69%` | **Valuable filter** |
| `loopd_reject_ev_or_rr` | 323 | **`-0.682%`** | `-0.498%` | `45.20%` | `29.72%` | **Valuable EV/RR gate** |
| `research_reject:abnormal_opening_gap` | 17 | `-0.634%` | `-1.137%` | `29.41%` | `23.53%` | **Valuable filter** |
| `loopc_reject:noisy_price_path_low_trend_r2` | 478 | `-0.112%` | `-0.138%` | `49.16%` | `37.24%` | Weakly protective |
| `loopc_reject:ranked_below_top_8` | 366 | `+0.006%` | `-0.478%` | `46.72%` | `33.61%` | Neutral |
| `loopc_reject:no_validated_setup` | 1,850 | `+0.303%` | `+0.227%` | `51.57%` | `38.05%` | Baseline drift missed |
| `loopd_reject_no_strat` | 84 | `+0.403%` | `+0.233%` | `52.38%` | `40.48%` | Slight over-filtering |
| **`loopc_reject:market_vol_shock`** | 150 | **`+4.669%`** | **`+4.741%`** | **`77.33%`** | **`66.00%`** | **Blanket shock ban missed post-panic rebounds** |
| `loopc_reject:overextended_chase` | 4 | `+7.540%` | `+5.662%` | `100.00%` | `100.00%` | Tiny `N=4` (inconclusive) |

- **Accepted False-Positive Rate (`<= 0%` at 20d):** **`52.92%`**.
- **Strong-Mover (`>= +2%`) Opportunity Capture Rate:** **`5.50%`**.
- **`loopd_WAIT`:** `N = 1` (`+1.34%`) — `WAIT` state rarely triggered because almost no breakout signals passed into competition.
