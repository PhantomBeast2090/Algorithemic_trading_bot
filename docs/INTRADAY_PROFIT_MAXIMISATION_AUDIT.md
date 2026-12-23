# UPSHOT — Aggressive Intraday Profit Maximisation Audit

**Audit Date:** `2026-12-23`  
**Scope:** **INTRADAY ENGINE ONLY** (`backend/engine/live_engine.py`, `backend/engine/order_manager.py`, `backend/engine/monitoring.py`, `strategies/*`, `backend/marketdata/*`, `risk/*`, `backtesting/costs.py`, `backtesting/session.py`, `backend/cli.py:2468-2525`).  
**Untouched Scope:** CNC swing portfolio engine, strategies, positions, ledger, daemons, and risk settings remain completely untouched.  
**Environment:** `UPSTOX_SANDBOX=true` | Audit & Design Only (zero `.py` edits, zero risk-limit changes, zero broker orders, sealed holdout `2025-07-01..2026-12-16` untouched).

---

## 1. Executive Summary

The existing intraday engine is operationally reliable (clean warmup separation, strict cash accounting, idempotent order journaling, zero duplicate orders) **but structurally incapable of maximising absolute net realised intraday INR profits today** across seven compounding bottlenecks:

1. **Zero Real-Time Volume & No WebSocket Feed Live:** `upshot live` uses [`QuotePollingProvider`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/quote_poller.py) calling `/market-quote/ltp`, which omits volume (`volume=0` on every live 5m candle) — even though [`UpstoxLiveProvider`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_live.py) (WSS v3 protobuf `mode="full"`) is already implemented in the repository.
2. **Wrong Fee Model Understates True Friction by ~53%:** [`backend/cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499) wires default `CostModel()` (`0.03%` brokerage) instead of [`CostModel.upstox_intraday()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/costs.py#L58-L70) (`0.1%` capped at `₹20` + IPFT + GST). Dec 18's two trades recorded `₹52.67` fees vs. `₹112.01` true Upstox intraday fees (`−₹59.34` understatement).
3. **Long-Only Execution in Two-Way Intraday Markets:** Only `ENTER_LONG` / `EXIT_LONG` execute in [`live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py); `ENTER_SHORT` exists in [`strategies/base.py:48`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/base.py#L48) but is unused across single-stock intraday strategies — forfeiting half of intraday directional profit opportunities (sell-offs, breakdown days).
4. **No Live Opportunity Discovery or Dynamic Strategy Competition:** `upshot live` runs **one** hardcoded strategy (`opening_range_breakout`, recommended `15m` in [`registry.py:124`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/registry.py#L124) but run on `5m`) on a static 13-symbol CLI watchlist. [`AdaptiveSelectorStrategy`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/selector.py) is **not wired** into `backend/cli.py`.
5. **Flat 25%-Notional Clamping Disguised as Risk Sizing:** Tight 5m ATR stops (`0.4%–0.5%`) cause `1.0%` fixed-fractional sizing to request `185%–245%` of equity (`PAYTM: 111 sh`, `VEDL: 1,065 sh`), which [`RiskManager.validate_order()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py#L243-L255) silently clamps to `25%` (`15 sh`, `108 sh`). Result: actual dollar stop risk collapses to `0.15%` while fixed fees eat `~22–38%` of stop risk.
6. **Naive Exit Mechanics & Polling-Only Stops:** Client-side 5s polled stops and raw `candle.high - 2*ATR` trails turned PAYTM's `+₹118.04` intraday peak into a `−₹34.91` recorded (`−₹64.50` true Upstox fee) loss.
7. **Daily Loss Limit Ignores Open Unrealised Loss:** [`RiskLimitChecker._evaluate()`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/limits.py#L165-L185) checks `daily_realized_pnl` only — open intraday positions could breach `3.0%` unrealized before being stopped.

---

## 2. Empirical Baseline (Historical + Live Sandbox)

### A. Historical Phase 0 Intraday Out-of-Sample Reference
*(₹100,000 capital, 5m candles, 30 days, 8 NSE symbols; from historical project record — none proven robustly profitable)*

| Strategy | Return | Win Rate | Profit Factor | Sharpe | Max DD | Registry Status ([`registry.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/registry.py)) |
|---|---:|---:|---:|---:|---:|---|
| VWAP Mean Reversion | `+0.34%` | `54.84%` | `1.03` | `0.29` | `5.30%` | `REJECTED` |
| Opening Range Breakout | `−1.03%` | `35.29%` | `0.76` | `−0.33` | `7.65%` | `VALIDATION` |
| Momentum Scalper | `−4.05%` | `3.33%` | `0.08` | `−10.50` | `4.05%` | `REJECTED` |
| SMA Crossover | `−4.85%` | `13.51%` | `0.19` | `−9.24` | `5.21%` | `REJECTED` |
| Momentum Scalper Aggressive | `−6.25%` | `7.41%` | `0.23` | `−7.79` | `6.25%` | `REJECTED` |

### B. Live Upstox Sandbox Intraday Sessions (Simulated Fills)

| Session | Avg Deployed | Peak Deployed | Trades | Gross P&L | Recorded Fees | Recorded Net | True Upstox Fees | True Net | Key Defect Observed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **Dec 16, 2026** | `8.98%` | `49.36%` | 2 (HDFC, INFY) | N/A (`avg=0` at broker) | Est. | `−₹203.94` | Higher | Lower | `average_price=0.0` at broker; reconciled later |
| **Dec 18, 2026** | `10.19%` | `25.05%` | 2 (PAYTM, VEDL) | `−₹159.55` | `₹52.67` | **`−₹212.22`** | **`₹112.01`** | **`−₹271.56`** | `vol=0`, `CostModel()` mismatch, 5 skipped bars, silent `25%` clamp, long-only |

---

## 3. Root-Cause Audit Across All 7 Domains

| Domain | Confirmed Defect | Exact Code Location | Impact on Net INR Profit |
|---|---|---|---|
| **Data** | `/market-quote/ltp` returns no `volume`; every live 5m bar has `volume=0` | [`broker/upstox/client.py:451-474`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/broker/upstox/client.py#L451-L474) | Blinds VWAP, RVOL, breakout confirmation, liquidity gates |
| **Data** | `UpstoxLiveProvider` (WSS v3) built but **unused** by `upshot live` | [`backend/cli.py:2507`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2507), [`upstox_live.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_live.py) | Loses real-time ticks, volume, L1 bid-ask spread; vulnerable to poll gaps |
| **Data** | Host sleep caused 5 skipped 5m bars (`06:15–06:40Z` Dec 18) | `logs/intraday_live_2026-12-18.log` | Delayed breakout entry; spiked `ATR(14)` True Range (`12.40`) |
| **Cost** | `CostModel()` (`0.03%`) wired instead of `CostModel.upstox_intraday()` (`0.1%` cap ₹20) | [`backend/cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499) | Understates RT fees by `₹29.60`/trade on ₹25k tickets (`−52.7%`) |
| **Strategy** | Long-only execution (`ENTER_SHORT` unused in all single-stock strategies) | [`live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py), [`strategies/*.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/base.py#L48) | Misses 100% of intraday bearish / breakdown days |
| **Strategy** | Hardcoded single strategy on `5m` (`ORB` recommended `15m`); `AdaptiveSelectorStrategy` unwired | [`cli.py:2470`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2470), [`registry.py:124`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/registry.py#L124) | Trades wrong strategy in sideways/choppy regimes |
| **Opportunity** | Static CLI watchlist (13 stocks on Dec 18); zero pre-market or live RVOL scanner | [`backend/cli.py:85-155`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L85-L155) | Misses the day's strongest intraday movers across liquid NSE |
| **Capital** | No cross-opportunity batch allocator; FIFO order acceptance; `1/3` slot cash split | [`live_engine.py:506-509`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L506-L509) | Cannot concentrate capital in best setups; no correlation awareness |
| **Capital** | Silent `111->15` & `1065->108` clamping (`validate_order` warnings never logged) | [`live_engine.py:455-510`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L455-L510) | Hides sizing bottleneck; actual stop risk collapses to `0.15%` |
| **Exit/Pos** | Client-side 5s polled stops (no broker `SL`/`SL-M`); no fee-aware breakeven or partial exits | [`live_engine.py:293-332`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L293-L332) | PAYTM peak `+₹118` exited `−₹64.50` net; gap-down risk if daemon hangs |
| **Execution** | `MARKET`-only orders; unverified fixed `5 bps` slippage; no spread capture | [`order_manager.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/order_manager.py) | Unbounded slippage on thin 5m spikes; Sandbox masks true fill cost |
| **Risk** | Daily loss breaker checks `daily_realized_pnl` only; no corr cap or rate limit | [`risk/limits.py:165-185`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/limits.py#L165-L185) | Unrealised intraday loss could exceed `3.0%` before halting |

---

## 4. Retain vs. Redesign Inventory

### Retain (Proven Foundations)
- [`strategies/base.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/base.py) (`ProcessingMode.HISTORICAL` / `LIVE`, `prepare_history()`, `on_entry_confirmed()`, `sync_position_state()`).
- [`strategies/opening_range_breakout.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/strategies/opening_range_breakout.py) (8-state lifecycle & late-entry gate).
- [`backend/engine/order_manager.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/order_manager.py) (`FillSource.SIMULATED` vs `ACTUAL_BROKER` isolation, idempotency keys, zero-price rejection).
- [`backend/engine/portfolio.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/portfolio.py) (double-entry cash/cost accounting & `reconcile()`).
- [`backend/engine/reconciler.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/reconciler.py), [`risk/manager.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/manager.py), [`risk/kill_switch.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/risk/kill_switch.py), [`backtesting/session.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backtesting/session.py) (NSE calendar & `15:15 IST` square-off).
- [`backend/marketdata/upstox_live.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_live.py) & [`aggregator.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/aggregator.py) (ready to wire as primary tick stream).

### Redesign / Build Next (Intraday-Only)
1. **Data Transport:** Activate WSS v3 `mode="full"` (real volume + L1 bid/ask) with quote-poller fallback.
2. **Opportunity Intelligence:** Pre-market + live WSS scanner over expanded liquid NSE universe (long + short).
3. **Strategy Intelligence:** Wire `AdaptiveSelectorStrategy` + train-calibrated `RegimePerformanceTable`, add short-side MIS capability, quarantine proven losers (`sma_crossover`, raw `momentum_scalper`).
4. **Intraday Capital Allocation Engine:** Joint batch evaluator ranking by expected net INR profit, uncertainty-shrunk & correlation-aware.
5. **Position & Exit Intelligence:** Fee-aware breakeven, volatility-adaptive trail, partial profit-taking vs. runner (OOS-tested), time-stops, broker-side `SL`/`SL-M`.
6. **Execution Intelligence:** Fix `CostModel.upstox_intraday()`, marketable `LIMIT` order collars, spread-vs-edge gate, real bid-ask slippage tracking.
7. **Daily Profitability & Risk Intelligence:** Include unrealised loss in daily loss limit, correlation cap, rate limiter, 5-class daily report, and OOS-tested trailing daily profit-protection ratchet.
