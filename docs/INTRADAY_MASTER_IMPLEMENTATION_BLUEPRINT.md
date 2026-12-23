# UPSHOT — Intraday Master Implementation Blueprint

**Blueprint Version:** `v1.0` | **Scope:** **INTRADAY ENGINE ONLY** (CNC swing untouched)  
**Environment:** `UPSTOX_SANDBOX=true` | **Primary Objective:** **Maximise Absolute Net Realised Intraday P&L (INR)** after all realistic Upstox intraday fees and slippage, inside an independent, non-bypassable Risk Authority.

---

## 1. End-to-End Target Intraday Architecture

```mermaid
flowchart TD
    WS["Upstox WSS v3 (mode='full')<br/>Ticks + Real Volume + L1 Bid/Ask<br/>(QuotePoller fallback)"] --> AGG["CandleAggregator (1m / 5m / 15m)<br/>+ Gap & Staleness Guard"]
    PRE["Pre-Market Screener (09:00-09:15)<br/>Tier 1 + Tier 2 Liquid NSE<br/>ADV >= 25Cr, Spread <= 10bps"] --> SCAN
    AGG --> SCAN["Intraday Opportunity Intelligence<br/>(RVOL, ATR Exp, VWAP Z, RS, Breadth,<br/>Long + Short MIS Ranking by E[Net INR])"]
    SCAN --> REG["MarketRegimeClassifier<br/>(TREND_UP/DOWN, SIDEWAYS,<br/>HIGH_VOL, ABNORMAL -> NO_TRADE)"]
    REG --> STR["Intraday Strategy Intelligence<br/>(ORB v2, Vol-Exp Breakout, RS Pullback,<br/>Regime-Gated Mean Rev + Short Side)"]
    STR --> ALLOC["Intraday Capital Allocation Engine<br/>(Uncertainty-Shrunk Utility + Corr Σ<br/>+ 5 Explicit Cash Buckets)"]
    ALLOC --> RISK["Independent Risk Authority<br/>(Pos/Sec/Alloc/Corr/Rate Caps,<br/>Realized+Unrealized Daily Loss, KillSwitch)"]
    RISK --> EXEC["Execution Intelligence<br/>(Marketable LIMIT Collars, Spread Gate,<br/>Broker SL/SL-M, Idempotent OrderManager)"]
    EXEC --> POS["Position & Exit Intelligence<br/>(Fee-Aware BE, Adaptive Trail,<br/>Time-Stop, 15:15 IST Ramp Square-Off)"]
    POS --> DREP["Daily Profitability Intelligence<br/>(CostModel.upstox_intraday, 5-Class Day,<br/>Missed-Opp & Slippage Attribution)"]
```

---

## 2. Companion Documentation Index (All 10 Deliverables)
1. [INTRADAY_PROFIT_MAXIMISATION_AUDIT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_PROFIT_MAXIMISATION_AUDIT.md) — Repository audit & empirical Dec 16/18 + Phase 0 baseline.
2. [INTRADAY_OPPORTUNITY_INTELLIGENCE_DESIGN.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_OPPORTUNITY_INTELLIGENCE_DESIGN.md) — Tiered liquid NSE universe & 3-stage scanner (long + short).
3. [INTRADAY_STRATEGY_INTELLIGENCE_DESIGN.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_STRATEGY_INTELLIGENCE_DESIGN.md) — Strategy audit, quarantine list, two-way roster & calibrated selector.
4. [INTRADAY_CAPITAL_ALLOCATION_DESIGN.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_CAPITAL_ALLOCATION_DESIGN.md) — Batch intraday allocator, 5 paradigms, gated Kelly & cash buckets.
5. [INTRADAY_POSITION_AND_EXIT_INTELLIGENCE.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_POSITION_AND_EXIT_INTELLIGENCE.md) — Broker SL/SL-M, fee-aware BE & OOS-tested exit suite E0–E4.
6. [INTRADAY_EXECUTION_PROFITABILITY_AUDIT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_EXECUTION_PROFITABILITY_AUDIT.md) — `CostModel()` vs `upstox_intraday()` audit, ticket curve & LIMIT collars.
7. [INTRADAY_RISK_AND_PROFIT_PROTECTION_DESIGN.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_RISK_AND_PROFIT_PROTECTION_DESIGN.md) — Daily realised+unrealised loss, corr/rate caps, 5-class daily report & trailing ratchet.
8. [INTRADAY_VALIDATION_FRAMEWORK.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_VALIDATION_FRAMEWORK.md) — Purged/embargoed walk-forward, stress tests & `>= 100` OOS trade gates.
9. [INTRADAY_TRANSFORMATION_ROADMAP.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/INTRADAY_TRANSFORMATION_ROADMAP.md) — Phases I-0..I-6, tests, risks & rollbacks.
10. **This Blueprint** — Master integration architecture, contracts & ranked issue matrix.

---

## 3. Intraday Module Map (Zero CNC Swing Files Touched)

| Layer | Existing Retained | Upgraded | New Module (Proposed) |
|---|---|---|---|
| Market Data | `aggregator.py`, `upstox_live.py`, `quote_poller.py` | `backend/cli.py` (wire WSS v3 default + fallback), `aggregator.py` (gap alert) | `backend/marketdata/intraday_scanner.py` |
| Opportunity | — | — | `agents/intraday_opportunity.py` |
| Strategies | `strategies/base.py`, `opening_range_breakout.py`, `regime.py` | `selector.py` (wire calibrated net EV + real vol), `donchian`/`ema`/`vol_exp`/`vwap`/`rsi` (short side) | `strategies/intraday_competition.py` |
| Capital Alloc | `risk/sizing.py` | `live_engine.py` (batch close hook + clamp logs) | `backend/engine/intraday_allocator.py` |
| Risk Authority | `risk/manager.py`, `risk/kill_switch.py` | `risk/limits.py` (realised+unrealised daily loss, corr cap, rate cap) | `risk/profit_protection.py` (OOS-gated) |
| Execution & Exit | `order_manager.py`, `portfolio.py`, `reconciler.py`, `backtesting/costs.py` | `cli.py:2499` (`CostModel.upstox_intraday()`), `order_manager.py` (collars, broker SL, short-cover) | `backend/engine/intraday_exit_manager.py` |
| Reporting | `monitoring.py` | `monitoring.py` (5-class daily report, MAE/MFE, missed-opp attribution) | — |

---

## 4. Ranked Issue Matrix (Impact on Net INR Profit × Complexity × Risk)

| Rank | Issue | Category | Expected Net INR Impact | Complexity | Risk | Target Phase |
|---:|---|---|---|---|---|---|
| **1** | Unproven / negative-OOS intraday strategies (`ORB -1.03%`, `Mom -4.05%`, `SMA -4.85%`) | Strategy | **CRITICAL** (root cause of losses) | High | High | I-1, I-3 |
| **2** | `volume=0` from `/market-quote/ltp` & unused WSS v3 `mode="full"` | Data | **CRITICAL** (blinds RVOL, VWAP, liquidity, spread) | Low–Med | Low | I-0 |
| **3** | Static 13-stock CLI watchlist; no pre-market / live mover scanner | Opportunity | **HIGH** (misses biggest daily movers) | Medium | Low–Med | I-2 |
| **4** | Long-only execution (`ENTER_SHORT` missing in live intraday path) | Strategy / Opportunity | **HIGH** (forfeits ~50% of directional days) | Medium | Medium | I-3 |
| **5** | Wrong fee model (`CostModel()` vs `CostModel.upstox_intraday()`, `−53%` understatement) | Cost | **HIGH** (corrupts edge evaluation & breakeven) | **Very Low** | **None** | I-0 |
| **6** | Naive ATR trail / client-side 5s stops (no broker SL, no fee-aware BE, no adaptive runner) | Position / Exit | **HIGH** (PAYTM peak `+₹118` -> `−₹64.50` net) | Medium | Medium | I-4 |
| **7** | Flat 25%-notional clamping (`111->15`, `1065->108`), no batch allocator or corr control | Capital Allocation | **HIGH** (no conviction sizing; silent clamp) | Medium | Medium | I-0, I-5 |
| **8** | `MARKET`-only orders & unverified `5 bps` slippage (no spread gate or LIMIT collars) | Execution | **MEDIUM–HIGH** (invisible real-money bleed) | Medium | Low–Med | I-4 |
| **9** | Daily loss breaker ignores open unrealised loss; no corr cap / order rate limiter | Risk | **MEDIUM–HIGH** (tail-loss protection) | Low | Low | I-0 |
| **10** | Host sleep / polling bar gaps (`06:15–06:40Z` Dec 18) | Data / Ops | **MEDIUM** (delayed signals, ATR spikes) | Low | Low | I-0 |
| **11** | No missed-opportunity / 5-class daily P&L attribution | Telemetry | **MEDIUM** (enables disciplined iteration) | Low | None | I-1 |

---

## 5. Evidence Gates Required Before Deploying Each Phase
- **I-0:** Unit tests pass, WSS v3 decodes non-zero live volume & L1 spread, journal prints `upstox_nse_intraday_estimated`, clamp warnings appear in audit logs.
- **I-1:** Reproducible purged walk-forward report with deterministic hash strictly on pre-cutoff (`<= 2025-06-30`) data.
- **I-2:** Scanner logs `QUALIFIED` + `REJECTED` candidates across Tier 1/2 liquid universe within CPU/memory budget and zero `volume=0` false passes.
- **I-3:** `>= 100` independent OOS trades per promoted strategy across `>= 3` regimes showing positive net INR expectancy after `CostModel.upstox_intraday()` + `5 bps`/side slippage; short-cover tests pass.
- **I-4:** Selected exit mode (`E0–E4`) strictly beats baseline `E1` on OOS net INR and drawdown; broker SL cancel/replace race tests pass.
- **I-5:** Allocator strictly beats equal/inv-vol baseline on OOS net INR & Sharpe under identical `RiskLimits`; fractional Kelly remains **OFF** unless calibration gate (`Brier` < base rate) passes.
- **I-6:** Multi-week Sandbox shadow parity passes cleanly with **explicit human sign-off** before Sandbox cutover.
