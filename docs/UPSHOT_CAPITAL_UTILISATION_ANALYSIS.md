# UPSHOT — Capital Utilisation & Idle Cash Analysis

**Analysis Date:** `2026-12-23`  
**Mode:** Read-only empirical audit across persisted Sandbox sessions (`2026-12-16`, `2026-12-17`, `2026-12-18`) and `.memory/decisions.db`.  
**Sealed Holdout Protection:** Zero holdout returns (`2025-07-01..2026-12-16`) were loaded or inspected.  
**Provenance Tags:** `[CODE]`, `[PERSISTED/LOG]`, `[ESTIMATED]`, `[UNMEASURABLE]`.

---

## 1. Observed Capital Utilisation Across All Persisted Live Sandbox Sessions

| Session / Engine | Data Source | Samples / Window | Time-Weighted Avg Deployed | Avg Deployed When Active | Peak Deployed | Avg Idle Cash | Realised / Unrealised Net P&L |
|---|---|---|---:|---:|---:|---:|---:|
| **Dec 16 Intraday** | `logs/live_2026-12-16*.log` `[PERSISTED/LOG]` | 2,630 ticks (`08:29–09:55Z`) | **`8.98%`** | `30.74%` (`29.2%` active) | `49.36%` (2 pos) | **`91.02%`** | `−₹203.94` realised* |
| **Dec 18 Intraday** | `logs/intraday_live_2026-12-18.log` `[PERSISTED/LOG]` | 716 ticks (`05:45–09:56Z`) | **`10.19%`** | `25.00%` (`40.8%` active) | `25.05%` (1 pos) | **`89.81%`** | `−₹212.22` rec. (`−₹271.56` adj.) |
| **Dec 17 CNC Swing** | [`.reports/portfolio_live_2026-12-17.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/portfolio_live_2026-12-17.json) `[PERSISTED/LOG]` | EOD snapshot (6 pos) | **`53.44%`** (`₹53,288`) | `53.44%` | `53.44%` | **`46.56%`** (`₹46,435`) | `−₹277.68` unrealised |
| **Dec 18 CNC Swing** | [`.reports/portfolio_live_2026-12-18.json`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/portfolio_live_2026-12-18.json) `[PERSISTED/LOG]` | EOD snapshot (6 pos) | **`64.53%`** (`₹64,780`) | `64.53%` | `64.53%` | **`35.47%`** (`₹35,601`) | `+₹380.96` unrealised (`15:25 IST`) |

*\*Dec 16 archived orders had `average_price=0.0` at broker; reconciled P&L from `.state/archive/2026-12-16/engine_state.json`.*

**Key Observations:**
1. **Intraday equity sits ~90% idle** across both sessions (`89.8%–91.0%`), and when active, each position is pinned precisely at **`25.0%`** (due to the `max_position_exposure_pct` clamp on tight 5m stops). Low time-in-market (`29%–41%`) is expected for selective breakout trading — **high idle cash intraday is NOT automatically a failure** when only 1–2 setups fire.
2. **CNC Swing equity sits 35%–47% idle** even in a **`TRENDING_BULL`** regime where `GOLDBEES.NS` target was **`0%`** and equity target weights summed to **`~98%`**! This **IS** a genuine allocation inefficiency caused by the interaction of ₹100k account size, high share prices, `min_weight_drift=5%`, and a narrow `cash_realloc` loop.

---

## 2. Rupee-by-Rupee Attribution of Dec 18 CNC Idle Cash (`₹35,601` / `35.47%`)

Reconstructed directly from `.memory/decisions.db` (`2026-12-18T05:16:12`, plan `7eeabf83de`, `TRENDING_BULL: mom=75%(8) + brk=25%(6) + gold=0%`) and `logs/portfolio_live_2026-12-18.log` `[PERSISTED/LOG]`:

| Symbol | Sector | Pre-Rebal Weight | Target Weight | Delta (`%` / `~₹`) | Planner Outcome | Exact Blocking Mechanism |
|---|---|---:|---:|---:|---|---|
| `SBIN.NS` | `BANKING` | `9.7%` | `15.0%` | `+5.3%` (`+₹5.3k`) | **`BUY` 10 sh (`₹10,792`)** | Passed `5%` drift; absorbed `+₹5.4k` of `cash_realloc` up to `BANKING` 40% cap (`40.10%` actual!) |
| `KOTAKBANK.NS` | `BANKING` | `11.0%` | `15.5%` | `+4.5%` (`+₹4.5k`) | **`REJECT`** | `stale_data:72.9s>60.0s` (`invalid_or_missing_mark`) |
| `ICICIBANK.NS` | `BANKING` | `8.3%` | `13.2%` | `+4.9%` (`+₹4.9k`) | **`HOLD`** | Blocked by `min_weight_drift = 5.0%` deadband (missed by **0.1%!**) |
| `TITAN.NS` | `CONSUMER_DURABLES` | `9.4%` | `13.7%` | `+4.3%` (`+₹4.3k`) | **`HOLD`** | Blocked by `min_weight_drift = 5.0%` deadband |
| `TECHM.NS` | `IT` | `6.7%` | `10.8%` | `+4.1%` (`+₹4.1k`) | **`HOLD`** | Blocked by `min_weight_drift = 5.0%` deadband |
| `EICHERMOT.NS` | `AUTO` | `8.5%` | `14.4%` | `+5.9%` (`+₹5.9k`) | **`WAIT`** | `zero_integer_qty` (1 share ≈ `₹8,358` > `₹5.9k` delta) |
| `APOLLOHOSP.NS` | `HEALTHCARE` | `0.0%` | `8.5%` | `+8.5%` (`+₹8.5k`) | **`WAIT`** | `zero_integer_qty` (price > slot budget) |
| `DIVISLAB.NS` | `PHARMA` | `0.0%` | `7.0%` | `+7.0%` (`+₹7.0k`) | **`WAIT`** | `zero_integer_qty` (price > slot budget) |

### Actual Dec 18 Sector Concentration (`₹100,380.96` equity) `[PERSISTED/LOG]`
- **`BANKING`:** `₹40,249.65` (**`40.10%`** — *saturated right at the 40% cap!* Across `SBIN 20.95%`, `KOTAKBANK 10.95%`, `ICICIBANK 8.19%`)
- **`CONSUMER_DURABLES`:** `₹9,385.80` (`9.35%`)
- **`AUTO`:** `₹8,477.00` (`8.44%`)
- **`IT`:** `₹6,667.50` (`6.64%`)
- **Cash:** `₹35,601.01` (**`35.47%`**)

### The Exact `cash_realloc` Bottleneck Found in [`rebalance_planner.py:617-635`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/rebalance_planner.py#L617-L635) `[CODE]`
1. Pass 2 put **`₹21,400`** (`APOLLOHOSP` + `DIVISLAB` + `EICHERMOT` delta) into `unspent_budget`.
2. Pass 3 (`cash_realloc`) restricted reallocation strictly to `buy_order_indices` — **stocks that already generated a BUY in Pass 2**.
3. Only **`SBIN.NS`** was in `buy_order_indices`, so Pass 3 concentrated the entire reallocation into `SBIN.NS` (doubling `SBIN` from `9.7%` to **`20.95%`**, making `BANKING` **`40.10%`** of total equity!) instead of diversifying stranded cash into underweight non-banking holdings (`TITAN.NS` in `CONSUMER_DURABLES`, `TECHM.NS` in `IT`).
4. Once `SBIN.NS` hit the `40%` `BANKING` cap, Pass 3 had **nowhere left to deploy**, stranding **`₹35,601` (`35.47%`)** in cash — while **`62%` of deployed capital was in `BANKING`**!

> **Critical Insight:** On Dec 18, `portfolio-live` was **simultaneously under-deployed (`35.5%` idle cash) AND over-concentrated in one sector (`BANKING = 40.1%`, `62%` of invested equity)**! That is a textbook failure of greedy sequential reallocation without portfolio-level optimisation.

---

## 3. Shadow Intelligence Rejection Profile (`.memory/decisions.db`)

All **365 persisted `trade_decisions` rows** (`17` CNC live + `348` shadow evaluations) `[PERSISTED/LOG]`:

| Rejection / Outcome Code | Count | Share | Interpretation |
|---|---:|---:|---|
| `active_shadow_position_exists` (`HOLD`) | 219 | `60.0%` | Re-evaluation of already-held shadow positions (expected dedup) |
| `net_ev_below_hurdle` (`REJECT`) | 92 | `25.2%` | Cost-adjusted expected return < hurdle (protective filter) |
| `no_strategy_proposal_survived` (`REJECT`) | 30 | `8.2%` | All 5 competing strategies declined candidate |
| `BUY` proposals (shadow + CNC) | 9 | `2.5%` | 7 shadow BUYs (`₹8.6k–₹13.1k` typical notional), 2 CNC `SBIN` plans |
| `zero_integer_qty` (`WAIT`) | 6 | `1.6%` | Dec 18 CNC plans: `APOLLOHOSP`, `DIVISLAB`, `EICHERMOT` |
| `invalid_or_missing_mark` (`REJECT`) | 2 | `0.5%` | `KOTAKBANK.NS` stale quote on Dec 18 |

*Note on `shadow_outcomes`:* 99 rows exist, all currently marked `UNKNOWN` (waiting for forward holding-period completion) `[PERSISTED/LOG]`. Opportunity-rejection cost is therefore **`[UNMEASURABLE]`** today.

---

## 4. Ticket-Size Fee Drag Economics on a `₹100,000` Account

Computed directly using [`CostModel.upstox_intraday()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L58-L70) and [`CostModel.upstox_delivery()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L73-L87) (excluding slippage, which adds `~10 bps` round-trip at `5 bps`/side) `[CODE]` `[ESTIMATED]`:

| Position Notional (`%` of `₹100k`) | Upstox Intraday RT Fee (`₹` / `bps`) | Upstox CNC Delivery RT Fee (`₹` / `bps`) | Economic Implication |
|---:|---:|---:|---|
| **`₹3,500`** (`3.5%`, current `min_trade_notional`) | `₹9.50` (`27.1 bps`) | **`₹78.59` (`224.5 bps`)** | **CNC is severely uneconomic** (`2.25%` fee hurdle before slippage!) |
| **`₹8,000`** (`8.0%`) | `₹21.72` (`27.1 bps`) | `₹88.60` (`110.7 bps`) | Still `>1.1%` CNC fee drag due to flat `₹20` brok + `₹20` DP + GST |
| **`₹10,000`** (`10.0%`) | `₹27.15` (`27.1 bps`) | `₹93.05` (`93.0 bps`) | Typical current CNC slot size (`₹9k–₹11k`) |
| **`₹15,000`** (`15.0%`) | `₹40.72` (`27.1 bps`) | `₹104.17` (`69.4 bps`) | Fee drag falls below `0.70%` CNC |
| **`₹25,000`** (`25.0%`, current intraday cap) | **`₹56.07` (`22.4 bps`)** | **`₹126.42` (`50.6 bps`)** | Flat `₹20` intraday brok cap already kicked in at `₹20k` |
| **`₹50,000`** (`50.0%`) | `₹64.94` (`13.0 bps`) | `₹182.04` (`36.4 bps`) | Strongest fee efficiency — **only justified with high conviction & diversified risk** |

> **Why Small Positions Destroy Edge:** Raising CNC deployment from `53%` to `95%` via tiny `₹3,500` top-ups would **lower** net returns because each `₹3,500` CNC round-trip burns **`2.25%` (`~2.35%` with slippage)** in fees! Intelligent allocation must enforce **cost-aware minimum ticket sizing** (`~₹10k–₹15k` minimum for CNC on `₹100k`, or lower-fee ETF/liquid substitutes) rather than forcing deployment.

---

## 5. Intentional Cash Retention vs. Structural Inefficiency Matrix

| Idle Cash Driver | Est. Magnitude | Intentional? | Fix / Design Implication |
|---|---:|---|---|
| No intraday breakout signal on 11/13 symbols | `~60%–70%` intraday time | **Yes** | Keep disciplined — do not lower entry quality to boost utilisation |
| `max_position_exposure_pct = 25%` cap (PAYTM/VEDL) | `~75%` during single-pos intraday | **Yes** | Preserve hard cap; evaluate intraday margin/risk alignment separately |
| `stale_data > 60s` (`KOTAKBANK.NS`) | `~₹4.5k` (`4.5%` CNC) | **Yes** | Improve feed reliability (`upstox_quote_live`), never bypass staleness gate |
| `min_weight_drift = 5%` blocking `TITAN`/`TECHM`/`ICICIBANK` | **`~₹13.3k` (`13.3%` CNC)** | **Partial** | Replace rigid 5% deadband with **net-EV-vs-switching-cost** hurdle |
| `zero_integer_qty` on high-price stocks (`APOLLOHOSP`, `DIVISLAB`, `EICHERMOT`) | **`~₹21.4k` (`21.4%` CNC raw target)** | **No (Inefficiency)** | Substitute next-best eligible stocks in sector/factor or optimize across *all* affordable holdings |
| `cash_realloc` restricted to `buy_order_indices` (`SBIN` -> 21%, `BANKING` -> 40%) | **`~₹16k` stranded (`16%` CNC)** | **No (Bug/Design Flaw)** | Replace greedy Pass 3 with correlation- & sector-aware joint allocator over all eligible candidates |
