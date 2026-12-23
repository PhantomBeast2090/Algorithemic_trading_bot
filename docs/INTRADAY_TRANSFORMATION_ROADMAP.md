# UPSHOT — Intraday Transformation Roadmap (Intraday Only)

**Scope Guarantee:** Every phase below targets **only** the intraday engine (`upshot live`, `strategies/*`, `backend/marketdata/*`, `risk/*` intraday checks). **Zero changes to CNC swing engine, positions, ledgers, configs, or daemons.**  
**Approval Policy:** Code implementation begins **only** after explicit approval per phase (`UPSTOX_SANDBOX=true` throughout).

---

## 1. Phased Execution Plan (I-0 through I-6)

| Phase | Core Deliverables | Dependencies | Primary Impact | Rollback Strategy |
|---|---|---|---|---|
| **I-0 — Data, Cost & Risk Observability Foundation** | Switch `upshot live` to [`UpstoxLiveProvider`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_live.py) (WSS v3 `mode="full"`, real volume + L1 bid/ask) with quote-poller fallback; fix [`cli.py:2499`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py#L2499) to `CostModel.upstox_intraday()`; persist `cost_schedule_name`; log `validate_order()` clamps in [`live_engine.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/engine/live_engine.py#L470-L510); add candle-gap warnings; include net **unrealised** loss in `RiskLimitChecker._evaluate()` daily loss check. | None | Eliminates blind volume=0, 53% fee understatement & daily-loss gap | Feature flag `--feed=poll` & revert single CLI arg |
| **I-1 — Intraday Validation Harness & Daily Attribution** | Build purged/embargoed 5m/15m walk-forward harness using `CostModel.upstox_intraday()` + spread/slippage stress + Monte Carlo; upgrade `DailyPerformanceReport` to 5-class daily taxonomy & missed-opportunity logging. | I-0 | Makes profitability claims trustworthy before redesigning strategies | Offline analytics only; zero runtime risk |
| **I-2 — Expanded Liquid Universe & Opportunity Scanner** | Pre-market (`09:00–09:15 IST`) + live WSS v3 scanner over vetted Tier-1/Tier-2 liquid NSE equities (`ADV ≥ ₹25 Cr`, spread `≤ 10 bps`, `mis_short_eligible`), emitting `IntradayOpportunityCandidate` (long + short) ranked by `E[Net INR]`. | I-0, I-1 | Solves static 13-stock blindness & missed movers | Revert to `--watchlist` flag |
| **I-3 — Two-Way MIS Execution & Dynamic Strategy Intelligence** | Implement `ENTER_SHORT` / `EXIT_SHORT` MIS order lifecycle & short-cover immunity; build/test upgraded strategy roster (`orb_retest_v2`, `vol_exp_breakout_v2`, `rs_pullback_trend`, regime-gated `vwap_rsi_reversion_v2`); quarantine `sma_crossover` & raw `momentum_scalper`; wire `AdaptiveSelectorStrategy` backed by train-calibrated `RegimePerformanceTable` + strategy degradation breaker. | I-1, I-2 | Unlocks short/breakdown days & stops running wrong strategy in chop | Feature flag `--long-only` / single-strategy fallback |
| **I-4 — Position/Exit Intelligence & Execution Upgrades** | OOS-benchmark exits **E0–E4** (fee-aware BE, adaptive Chandelier, partial+runner, time-stop); add broker-side `SL`/`SL-M` stops (live mode) with cancel/replace race guards; add marketable `LIMIT` order collars & pre-trade spread-vs-edge gate; log real slippage bps. | I-1, I-3 | Stops premature winner choke & bounds live slippage | Feature flag `--exit-mode=e1` / `--order-type=MARKET` |
| **I-5 — Intraday Capital Allocation Engine & Profit Protection** | Implement batch intraday allocator (uncertainty-shrunk marginal expectancy utility + shrunk correlation + cash buckets + `CashRetentionRationale`); gate fractional Kelly behind strict OOS `Brier` calibration; OOS-test trailing daily profit-protection ratchet (`60%–70%` peak lock). | I-2, I-3, I-4 | Concentrates intraday capital in highest-EV setups safely | Feature flag `--allocator=legacy` |
| **I-6 — Sandbox Shadow Parity & Approval-Gated Cutover** | Run full stack in Sandbox shadow alongside baseline for multi-week parity check; verify `>= 0` counterfactual delta, zero accounting drift, zero duplicate orders, clean `15:15 IST` square-off; present evidence for explicit human approval before Sandbox cutover. *(Any future risk-limit adjustment requires a separate explicit proposal & sign-off.)* | I-0..I-5 | Validates full end-to-end reliability before promotion | Instant `KillSwitch` + revert CLI flag |

---

## 2. Testing Requirements (Mandatory at Every Phase)
- **Unit & Invariant Tests:** Exact `CostModel.upstox_intraday()` math, L1 spread/RVOL computation, `ENTER_SHORT`/`EXIT_SHORT` P&L & short-cover immunity, fee-aware breakeven, order rate limiter, daily realised+unrealised loss halt, cash-bucket sum invariant.
- **Race & Failure Tests:** WSS v3 disconnect/reconnect fallback to polling; broker `SL` cancel/replace race; `OrderAmbiguousError` lock retention; `15:15 IST` forced square-off with both long and short positions.
- **Static & Regression Checks:** `ruff check`, strict `mypy`, full `pytest` suite passing with zero CNC swing regressions.

## 3. Key Risks & Mitigations
- **Overfitting intraday strategies:** Mitigated by strict `>= 100` OOS trade gate, purged walk-forward, `1.5×` slippage stress, and keeping sealed holdout untouched.
- **Broker-side short-cover / stop race:** Mitigated by atomic `(token, side)` state machine, single-token lock, and Sandbox shadow verification before any cutover.
- **Fee churn on small tickets:** Mitigated by `CostModel.upstox_intraday()` enforcement, spread-vs-edge gate, and avoiding unnecessary partial exits below `₹40k` total notional.
