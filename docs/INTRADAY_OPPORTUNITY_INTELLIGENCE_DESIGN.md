# UPSHOT — Intraday Opportunity Intelligence Design

**Scope:** **INTRADAY ENGINE ONLY** (Zero changes to CNC swing universe, positions, or daemons).  
**Status:** Design Blueprint Only (`UPSTOX_SANDBOX=true`, no code edits).

---

## 1. Current Gap: Static Watchlists & Blind Intraday Scanning
Currently, `upshot live` trades only symbols passed manually via `--watchlist` / `--symbol` (e.g., 13 hardcoded tickers from [`backend/cli.py:85-155`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L85-L155) on Dec 18). There is:
- Zero pre-market gap/news/liquidity screening.
- Zero live relative-volume (RVOL) or volatility-expansion discovery.
- Zero sector-breadth / Nifty advance-decline context inside `LiveTradingEngine`.
- Zero short-side (`ENTER_SHORT` MIS) opportunity discovery.

On Dec 18, 11 of 13 watched symbols never broke their opening range, leaving ~90% of intraday capital idle while stronger liquid NSE movers outside that static list were never seen.

---

## 2. Tiered Eligible Intraday Universe (Strict Capacity & Cost Gating)

Never scan illiquid tickers blindly — every symbol must pass **daily eligibility checks** before entering the intraday universe:

| Tier | Constituents | Approx. Size | Eligibility Gates |
|---|---|---:|---|
| **Tier 1 — Core Large-Cap** | Nifty 50 constituents (`NIFTY50`) | ~50 | Always eligible unless halted, ASM/GSM, or feed unhealthy |
| **Tier 2 — High-Liquidity F&O / Next-50** | Nifty Next 50 + top liquid NSE F&O / Midcap 100 | ~75–100 | 20d median daily turnover `≥ ₹25 Cr`, estimated L1 spread `≤ 10 bps`, intraday `ATR(14)%` in `[0.8%, 6.0%]`, no circuit-lock (`±2%` band excluded), no ASM/GSM surveillance flag |
| **Benchmarks & Sector Indices** | `NSE_INDEX\|Nifty 50`, `Nifty Bank`, `Nifty IT`, `Nifty Auto`, `Nifty Pharma`, `Nifty Metal`, `Nifty Energy`, `Nifty FMCG` | 8 | Read-only context feeds for breadth, regime & relative strength |

**Intraday Short Eligibility Gate:** Every symbol carries `mis_short_eligible: bool` verified from Upstox instrument/margin metadata (never attempt intraday shorting on T2T / trade-to-trade or restricted securities).

---

## 3. Three-Stage Intraday Discovery Funnel

```mermaid
flowchart LR
    U["Eligible NSE Universe<br/>(~125-150 liquid stocks)"] --> S1["Stage 1: Pre-Market<br/>(09:00-09:15 IST)<br/>Gaps, Events, ADV, ATR%"]
    S1 -->|"Active Watchlist<br/>(~30-50 names)"| S2["Stage 2: Live WSS v3 Full<br/>(09:15-15:00 IST)<br/>RVOL, VWAP Z, ORB, RS, Breadth"]
    S2 -->|"Top Ranked Batch<br/>(Long + Short MIS)"| S3["Stage 3: Cost-Aware<br/>Expected Net INR Filter<br/>(CostModel.upstox_intraday)"]
    S3 --> SI["Strategy Intelligence<br/>(Loop D Intraday)"]
```

### Stage 1 — Pre-Market Selector (`09:00–09:15 IST`)
Filters the eligible universe to an **Active Intraday Watchlist** (e.g., 30–50 stocks — comfortably inside Upstox WSS v3 subscription limits and 8 GB Apple Silicon memory):
- Overnight gap `%` (absolute `0.5%–5.0%` — avoiding extreme limit-lock gaps).
- Prior-day volatility compression (inside day / NR7 / narrow range relative to 20d ATR).
- Prior-day institutional volume surge & relative strength vs. Nifty 50 / sector index.
- Scheduled corporate/event awareness (earnings, index rebalance, dividends, ex-dates where reliable feed available — flagged `event_risk=True` rather than blindly traded).

### Stage 2 — Live Streaming Feature Engine (`WSS v3 mode="full"`)
Evaluated on every 1m and 5m candle close using **real tick volume** and **L1 bid-ask spread** (eliminating `/market-quote/ltp`'s `volume=0` defect):

| Signal Feature | Definition (Strictly Causal) | Captures |
|---|---|---|
| **Time-of-Day RVOL** | `cum_vol_to_t / median_cum_vol_to_t(20d)` | True institutional participation (removes morning U-shape bias!) |
| **Volatility Expansion** | `range_5m / ATR_5m(14)` & `vol_10 / vol_30` | Active breakout impulse vs. dead chop |
| **Price Acceleration** | Rate of change of 5m returns + bar close location `(C-L)/(H-L)` | Directional conviction |
| **VWAP Deviation Z-Score** | `(LTP - VWAP) / intraday_vwap_std` | Extreme stretch (mean-reversion) or sustained trend anchor |
| **Opening-Range Proximity** | Distance to `09:15–09:30` high/low in ATR units (both sides!) | Long breakouts AND short breakdowns |
| **Sector Relative Strength** | `stock_ret_from_open - sector_ret_from_open` | Genuine idiosyncratic leaders/laggards vs. beta noise |
| **Market Breadth** | Advancing / Declining fraction across Tier 1 & Tier 2 + Nifty trend | Filters counter-breadth traps |
| **Live Spread & Depth** | `(ask_1 - bid_1) / mid_price` in bps | Direct execution-cost input & thin-book veto |
| **Cross-Stock Correlation** | Rolling intraday 5m return corr vs. active MIS positions | Prevents buying 3 clones of the same bank beta move |

### Stage 3 — Expected Net Monetary Contribution Ranking
Candidates are **not** ranked by raw indicator scores or `%` moves alone. They are ranked by **Expected Net Monetary Profit (INR)** for the available capacity:
$$E[\text{NetINR}_i] = \text{CapacityNotional}_i \times \left(E[\text{GrossReturn}_i] - \text{CostPct}_{\text{upstox\_intraday}}(\text{Notional}_i) - \text{EstSpreadSlippage}_i\right)$$
- Disqualifies candidates whose **live spread + round-trip Upstox fee** exceeds a defined fraction of expected reward (e.g., `cost_drag > 30%` of expected gross move).
- Disqualifies candidates without live volume confirmation when `strategy_requires_volume=True`.

---

## 4. `IntradayOpportunityCandidate` Contract & Missed-Opportunity Logging
Every evaluated symbol emits a structured record (including **rejected** candidates!) to SQLite for attribution:
- `candidate_id`, `timestamp_utc`, `canonical_token`, `sector`, `direction` (`LONG` | `SHORT`)
- `setup_type` (`ORB_LONG`, `ORB_SHORT`, `VOL_BREAKOUT_LONG`, `VOL_BREAKOUT_SHORT`, `TREND_PULLBACK`, `VWAP_REVERSION`, `RS_LEADER`, `RS_LAGGARD`)
- `rvol_tod`, `atr_pct`, `spread_bps`, `vwap_z`, `sector_rs_bps`, `market_breadth`, `event_risk_flag`
- `est_round_trip_cost_bps` (`CostModel.upstox_intraday()` + live spread), `expected_gross_bps`, `expected_net_inr`
- `status` (`QUALIFIED` | `REJECTED`), `rejection_reason` (`low_rvol`, `wide_spread`, `counter_breadth`, `cost_drag`, `short_ineligible`, `stale_feed`)

Logging rejected candidates lets **Daily Profitability Intelligence** measure **missed-opportunity cost** accurately after session close (distinguishing smart rejections from overly tight filters).
