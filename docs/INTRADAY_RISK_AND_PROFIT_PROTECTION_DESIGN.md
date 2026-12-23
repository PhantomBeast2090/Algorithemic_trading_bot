# UPSHOT — Intraday Risk & Profit-Protection Design

**Scope:** **INTRADAY ENGINE ONLY** (Zero changes to CNC swing risk settings or processes).  
**Safety Guarantee:** All existing risk limits are **preserved unchanged** in this design (`UPSTOX_SANDBOX=true`, no leverage increase, no loosened exposure or daily-loss limits). Any future limit modification requires separate evidence-based approval.

---

## 1. Audit of Current Intraday Risk Controls

| Control | Exact Location | Active Default | Status / Gap |
|---|---|---|---|
| Daily loss limit | [`risk/limits.py:165-174`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/limits.py#L165-L174) | `3.0%` | **GAP:** Evaluates `daily_realized_pnl` **only** — ignores open **unrealised** intraday loss! |
| Max drawdown hard halt | [`risk/limits.py:176-180`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/limits.py#L176-L180) | `10.0%` | Solid (hard halt across sessions) |
| Consecutive-loss cooldown | [`risk/limits.py:182-187`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/limits.py#L182-L187) | `4` losses -> `15m` | Solid (resets next IST day) |
| Single-position exposure | [`risk/manager.py:243-255`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L243-L255), [`config.py:60`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L60) | `25.0%` | Solid (clamping warning not logged in `live_engine.py`) |
| Sector concentration | [`risk/manager.py:272-285`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L272-L285), [`config.py:61`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L61) | `40.0%` | Solid |
| Aggregate allocation cap | [`risk/manager.py:258-269`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L258-L269), [`config.py:62`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L62) | `80.0%` | Solid |
| Max concurrent positions | [`risk/limits.py:45`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/limits.py#L45) | `3` | Solid |
| Stale quote check | [`risk/manager.py:187-192`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L187-L192), [`config.py:66`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L66) | `60.0s` | Solid |
| Liquidity / min volume | [`risk/manager.py:194-206`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L194-L206) | `0` (disabled) | Needs enabling once WSS v3 volume is live |
| Correlation cap | Missing | None | **GAP:** Can enter 3 highly correlated banks simultaneously |
| Order rate limiter | Missing | None | **GAP:** No orders/min or orders/session burst ceiling |
| KillSwitch & EOD square-off | [`risk/kill_switch.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/kill_switch.py), [`session.py:55`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/session.py#L55) | `15:15 IST` | Solid (keep `flatten_on_kill` tested) |
| Broker reconciliation | [`config.py:77`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/config.py#L77) | `False` | **GAP:** Must force `True` when `UPSTOX_SANDBOX=false` |

---

## 2. Target Independent Intraday Risk Authority
Retains deterministic, non-bypassable veto power over every BUY, SELL, and SHORT order:
1. **Realised + Unrealised Daily Loss Breaker:** Compute `total_daily_pnl = daily_realized_pnl + net_unrealized_pnl`; if `<= -max_daily_loss_pct` (still `3.0%`), halt all new entries and optionally trigger defensive risk-reduction.
2. **Correlation Concentration Cap:** Reject/scale new entry if pairwise 5m correlation with existing MIS positions pushes effective independent bets below minimum diversification threshold (or blocks `> max_corr_cluster_exposure_pct`).
3. **Order Rate Limiter:** Hard ceiling on orders/minute and orders/session preventing runaway strategy loops or brokerage burn.
4. **Anti-Averaging-Down Rule:** Hard block adding to a losing intraday position (`ltp < avg_entry` for longs, `>` for shorts).
5. **Defensive Exit Immunity:** Risk-reducing exits (`SELL` to close long, `BUY` to cover short) **always pass** during halts and `KillSwitch` activation so positions are never trapped.

---

## 3. Daily Profitability Intelligence Framework

Extends [`DailyPerformanceReport`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/monitoring.py#L140-L246) with all intraday monetary attribution fields:
- **Capital:** `opening_equity`, `starting_available_capital`, `avg_deployed_capital`, `max_deployed_capital`, `capital_utilisation_pct`.
- **P&L:** `gross_realized_pnl`, `total_transaction_costs` (exact `CostModel.upstox_intraday()` itemization), `net_realized_pnl`, `unrealized_pnl`, `intraday_max_drawdown`, `peak_to_trough_loss`.
- **Attribution:** by `strategy`, by `opportunity` (top winners/losers), by `execution` (estimated vs. realized slippage, fill rate, spread cost), and `missed_opportunity_attribution` (counterfactual net INR outcome of rejected `IntradayOpportunityCandidate` rows).

### Five-Class Daily Taxonomy
1. **`EXCEPTIONAL_PROFITABLE`** — Strong net realised INR gain (e.g., `>= +1.5%` equity or top decile of OOS daily distribution) driven by clean trend/winner capture.
2. **`PROFITABLE`** — Net realised INR `> 0` after full Upstox intraday fees & slippage.
3. **`FLAT_LOW_OPPORTUNITY`** — Net INR near zero (`±0.15%`), low RVOL / choppy tape, selective trading preserved capital.
4. **`LOSING`** — Net realised INR `< 0` (attributed to edge failure, execution drag, or stop cluster).
5. **`CORRECTLY_AVOIDED`** — Zero trades taken on `ABNORMAL` / hostile regime day (positive counterfactual vs. baseline).

---

## 4. Non-Distorting Daily Profit-Protection Mechanism
- **NO Mandatory Daily Profit Target:** Never force trades to "hit a daily goal" (leads directly to low-EV overtrading and give-backs).
- **Trailing Daily Profit-Protection Ratchet (OOS-Tested Before Activation):**
  - Instead of shutting off a monster trend day at `+1.0%`, track `peak_daily_net_pnl` (realised + net unrealised).
  - Once `peak_daily_net_pnl` exceeds activation threshold `T_act` (e.g., `+1.0%` / `+₹1,000` on `₹100k`), enforce a trailing floor:
    $$\text{DailyFloor} = \max\left(0, \; \alpha \cdot \text{peak\_daily\_net\_pnl}\right), \quad \alpha \in [0.60, 0.70]$$
  - **Behaviour:** If the day rockets from `+1%` to `+4%`, winners keep running uninterrupted; if profit pulls back sharply from `+4%` to `+2.6%`, new entries pause for the session — locking in an exceptional green day without clipping upside!
  - **Governance:** Must pass head-to-head OOS testing vs. no-ratchet baseline (confirming it improves expected shortfall / left tail without excessively sacrificing right-tail INR profit).
