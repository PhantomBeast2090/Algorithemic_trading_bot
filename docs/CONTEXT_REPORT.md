# UPSHOT TRADE — Full Context Report (One-Shot Agent Handoff)

Generated: 2026-07-15. Purpose: give any AI agent complete context on this project — what it is, how it works, what was recently changed/fixed, and current state — with zero prior knowledge required.

---

## 1. WHAT THIS PROJECT IS

**Upshot Trade** is an AI-assisted **intraday paper-trading bot** for the Indian stock market (NSE), built on the **Upstox Sandbox API**. It streams live quotes, aggregates them into candles, runs rule-based strategies, sizes positions via a risk engine, and places orders against the Upstox *sandbox* (paper trading — no real money).

- Language: Python 3.11, virtualenv at `.venv/`
- Key libs: typer (CLI), pydantic-settings (config), httpx (HTTP), tenacity (retries), structlog (JSON logging), yfinance (backtest data), pytest
- Location: `/Users/rakshanadithyaa/Documents/upshot_trade-main` (NOT a git repository)
- Phase 1 (rule-based bot) is what exists. Phase 2 (ML, `ml/` dir) and Phase 3 (dashboard, `dashboard/` dir) are empty placeholders.
- Postgres/Redis appear in config/docker-compose but are NOT used by the runtime; state persistence is a JSON file.

## 2. ARCHITECTURE / DATA FLOW (LIVE MODE)

```
QuotePollingProvider (polls Upstox LTP quotes every ~3s per symbol)
  → runner.run_live() async-consumes ticks
    → LiveTradingEngine.on_tick()
        ├── _check_stop(): tick-level stop-loss enforcement (exits BEFORE aggregation)
        └── CandleAggregator.add_tick() → on interval boundary → _on_candle()
              ├── per-instrument ATR update
              ├── Strategy.on_candle() → Signal (ENTER_LONG / EXIT_LONG / HOLD)
              ├── RiskManager.approve_entry() + size_position() (ATR stop, risk % of equity)
              ├── OrderManager.buy()/sell() → UpstoxClient.place_order() (REST)
              └── Portfolio + StateStore (persists to .state/engine_state.json after every fill)
```

Long-only. Market orders, intraday product. Same Strategy/indicator code is reused by the backtester (`backtesting/engine.py`) for live/backtest parity.

### Directory map
| Path | Contents |
|---|---|
| `backend/cli.py` | Typer CLI: version, check, auth-url, auth-token, auth-status, strategies, **watchlists**, backtest, backtest-multi, **live** |
| `backend/config.py` | pydantic-settings; loads `.env`; nested UpstoxSettings (env prefix `UPSTOX_`), Postgres, Redis |
| `backend/engine/live_engine.py` | LiveTradingEngine (core orchestration) |
| `backend/engine/order_manager.py` | duplicate-order suppression, submits via Broker protocol |
| `backend/engine/portfolio.py`, `state_store.py` | cash/positions/PnL; JSON persistence + restore-on-start |
| `backend/engine/runner.py` | `run_live()` async tick-consume loop, session duration, summary |
| `backend/marketdata/` | `aggregator.py` (tick→candle), `models.py` (Tick/Candle/Interval), `quote_poller.py` (REST polling provider used by live), `upstox_live.py` (websocket provider, exists but polling is what CLI uses), `yahoo.py` (backtest data) |
| `broker/upstox/client.py` | UpstoxClient REST (Broker protocol impl), retry on 429 |
| `broker/upstox/auth.py`, `broker/token_store.py` | OAuth2 flow; token JSON persistence |
| `strategies/` | base.py (Strategy/Signal), registry.py (name+profile → factory), indicators.py (EMA, RSI, ATR, SessionVWAP — streaming O(1)), opening_range_breakout.py, vwap_mean_reversion.py, sma_crossover.py, **momentum_scalper.py (NEW)** |
| `risk/` | manager.py (approve/size/record), limits.py (circuit breakers), sizing.py (fixed-fractional + ATR stop) |
| `backtesting/` | engine.py, costs.py (Indian intraday cost model: brokerage/STT/GST/stamp), metrics.py (Sharpe/Sortino/PF/expectancy), multi_symbol.py |
| `tests/` | 81 tests, all passing. Fake broker + mocked httpx transports; no network in tests |

### Key mechanics
- **Auth model (two tokens):** market data always uses the **live OAuth token** (stored via `broker/token_store.py`, obtained through `auth-url`/`auth-token` CLI flow; expires daily). Order placement in sandbox mode uses the separate **`UPSTOX_SANDBOX_ACCESS_TOKEN`** from `.env` (30-day validity, generated in Upstox Developer Apps → sandbox section).
- **Risk profiles** (CLI `--profile`, defaults in `backend/cli.py:_RISK_PROFILE_DEFAULTS`): conservative (0.75% risk/trade, ATR×2.5, 2 max open), balanced (1%, ×2.0, 3), aggressive (2%, ×1.25, 5 open, ATR period 3). All overridable via CLI flags (`--risk-per-trade-pct`, `--atr-multiple`, `--atr-period`, `--max-daily-loss-pct`, `--max-open-positions`, `--max-consecutive-losses`).
- **RiskManager halts** new entries on: daily loss limit, max open positions, consecutive-loss streak.
- **Sizing:** qty = (equity × risk%) / (ATR × multiple); stop = entry − ATR×multiple. If qty rounds to 0, entry is skipped (plan approved=False or qty=0).
- **Sandbox fills:** `place_order` in sandbox returns a synthetic COMPLETE order with `average_price = request.price` (which is 0 for market orders) → engine falls back to candle close as entry price (`live_engine.py` `entry_price = order.average_price or candle.close`). So paper fills have zero slippage; PnL is optimistic.
- **State:** `.state/engine_state.json` `{starting_cash, cash, realized_pnl, positions}` persists across sessions and is restored on start. `--reset` clears it.
- **Strategies are per-instrument** via `PerInstrumentStrategy` wrapper in registry (independent instance per token).

## 3. SESSION HISTORY — WHAT WAS DONE (2026-07-15)

### 3.1 FIXED: 401 "Invalid token" on every order (trades never executed)
**Symptom:** live bot crashed on first BUY: `OrderError: POST /order/place failed [401]: UDAPI100050 Invalid token used to access API`.
**Root cause:** `broker/upstox/client.py` sent ALL orders to `https://api-hft.upstox.com/v2` (the live HFT host). The live host rejects sandbox tokens. Sandbox orders must go to the dedicated sandbox host.
**Fix:** added `SANDBOX_ORDER_BASE_URL = "https://api-sandbox.upstox.com/v2"`; constructor now picks `SANDBOX_ORDER_BASE_URL if settings.sandbox else ORDER_BASE_URL`. Market-data continues to use `https://api.upstox.com/v2` with the live token in both modes (correct/unchanged).
**Verified:** placed a real sandbox order via the fixed client → `ORDER OK: 260715115159646 COMPLETE`. Updated `tests/test_upstox_client.py` host assertion to `api-sandbox.upstox.com`.

### 3.2 FIXED: shared-ATR bug corrupting multi-symbol sizing (trades silently skipped)
**Symptom:** with a multi-symbol watchlist, log showed absurd ATRs, e.g. `ATR=180.50` on a ₹70 stock (SJVN) and `ATR=255.75` on Reliance; no entries were approved.
**Root cause:** `LiveTradingEngine` had ONE shared `ATR` instance across all instruments. Interleaved candles from stocks at different price levels (₹1,304 Reliance → ₹70 SJVN) made true range measure the ~₹1,230 cross-instrument gap. Inflated ATR → huge stop distance → sizing quantity rounded to ~0 → all entries rejected. Never triggered before because the bot was previously single-symbol.
**Fix:** per-instrument ATR: `self._atrs: dict[str, ATR]` with `setdefault(token, ATR(self._atr_period))` in `_on_candle`. Regression test added (`test_atr_is_tracked_per_instrument` in `tests/test_live_engine.py`) interleaving a ₹1,300 and ₹70 instrument, asserting each ATR < 5.0.

### 3.3 NEW STRATEGY: `momentum_scalper` (more trades, volatile small caps)
User wanted a strategy that trades more often and targets volatile small caps. Added `strategies/momentum_scalper.py`:
- Fast/slow **EMA crossover**: enter long on fast crossing above slow, exit on cross down. **Re-arms after every exit** → many trades/session (ORB fires ≤1/day/symbol).
- Optional `min_atr_pct` volatility floor (ATR as % of price) to skip non-moving names.
- Session state resets on calendar-date change (same convention as other strategies).
- Registry profiles: conservative EMA 5/15 + 0.15% ATR floor; balanced 3/9 no floor; aggressive 2/6 no floor.
- Tests: `tests/test_momentum_scalper.py` (cross up/down, re-arming multiple trades, volatility floor blocking, day reset, fast<slow validation).

**⚠️ Backtest honesty note:** on recent 1m/5m data (PTC, RVNL, Suzlon), the scalper generated many signals (~114 trades on PTC 1m/5d unsized) but had a LOW win rate and lost money in every tested window with risk sizing (the `max_consecutive_losses` halt kicks in fast). Raw EMA-cross scalping on 1m is whipsaw-prone. Recommendation given to user: balanced profile on 5m candles, compare vs ORB, tune `--max-consecutive-losses` / `--risk-per-trade-pct`. More trades ≠ more profit.

### 3.4 NEW: named watchlists in CLI
Instrument tokens (`NSE_EQ|<ISIN>`) resolved from Upstox's official NSE instrument master (`https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz`). Defined in `backend/cli.py:_WATCHLISTS`:
- **`smallcap-volatile`**: PTC (INE877F01012), MSTCLTD (INE255X01014), JAGRAN (INE199G01027), BLIL — Balmer Lawrie Investments (INE525F01025), BALMLAWRIE (INE164A01016), SUZLON (INE040H01021), RVNL (INE415G01027), HUDCO (INE031A01017), NBCC (INE095N01031), IEX (INE022Q01020), TRIDENT (INE064C01022), SJVN (INE002L01015)
- **`largecap`**: RELIANCE (INE002A01018), TMCV — Tata Motors CV (INE1TAE01010), TMPV — Tata Motors PV (INE155A01022), TATASTEEL (INE081A01020), TATAPOWER (INE245A01021)
- **`all`**: union of both.
CLI changes: `live` gained `--watchlist/-w` (combines with repeatable `--symbol/-s`; errors if neither given; `--symbol` changed from required to optional). New `watchlists` command prints presets. Tests added in `tests/test_cli.py`.

### 3.5 Test suite status
81 tests, all pass. **Known quirk:** `tests/test_config.py::test_defaults` and `tests/test_upstox_client.py::test_sandbox_order_requires_sandbox_token` FAIL when pytest runs from the project root because the real `.env` (which now contains actual tokens) leaks into `Settings()` defaults. They pass from a clean cwd (e.g. `cd /tmp && pytest <abs path to tests>`). Test-isolation issue, not a product bug — could be fixed by monkeypatching env/env_file in those tests.

## 4. HOW TO RUN

```bash
cd /Users/rakshanadithyaa/Documents/upshot_trade-main

# Auth (live OAuth token expires daily ~3:30 AM IST)
.venv/bin/python -m backend.cli auth-status
.venv/bin/python -m backend.cli auth-url          # open URL, login, copy ?code=
.venv/bin/python -m backend.cli auth-token <code>

# Run the bot (market hours 09:15–15:30 IST only — needs live ticks)
.venv/bin/python -m backend.cli live -w all --strategy momentum_scalper --profile balanced --interval 1m --status-every 50

# Other useful invocations
.venv/bin/python -m backend.cli watchlists
.venv/bin/python -m backend.cli strategies        # sma_crossover, opening_range_breakout, vwap_mean_reversion, momentum_scalper
.venv/bin/python -m backend.cli live -s "NSE_EQ|INE877F01012" --strategy opening_range_breakout --profile aggressive
.venv/bin/python -m backend.cli live -w all --reset            # wipe saved state first
.venv/bin/python -m backend.cli backtest --symbol PTC.NS --interval 5m --days 10 --strategy momentum_scalper --profile balanced --use-risk

# Tests (run from a non-project cwd to avoid .env leakage)
cd /tmp && /Users/rakshanadithyaa/Documents/upshot_trade-main/.venv/bin/python -m pytest /Users/rakshanadithyaa/Documents/upshot_trade-main/tests -q --no-cov
```

Live output line vocabulary: `CANDLE ... signal=HOLD|ENTER_LONG|EXIT_LONG` → `SIGNAL BUY/SELL` → `PLAN approved=True qty=N stop=X` → `BUY/SELL ... order=<id>` (actual trade) → `STOP` (tick-level stop hit) → `STATUS ticks/equity/realized/open`. `ENTRY_BLOCKED reason=...` = risk circuit breaker. Duplicate JSON+plain lines: JSON is structlog; set `LOG_LEVEL=WARNING` in `.env` to quiet the JSON.

## 5. CONFIG / SECRETS (in `.env`, not committed)

- `UPSTOX_CLIENT_ID`, `UPSTOX_REDIRECT_URI` — OAuth app (live)
- `UPSTOX_SANDBOX=true` — paper mode (current)
- `UPSTOX_SANDBOX_ACCESS_TOKEN` — set, used ONLY for orders in sandbox
- `INITIAL_CAPITAL` — was 10000; user's live session showed 100000 (user changed it)
- `LOG_LEVEL`, Postgres/Redis vars (unused at runtime), Telegram vars (empty, notifications not implemented)
- Live OAuth token JSON stored by TokenStore (default path — check `broker/token_store.py`; expires daily)

## 6. CURRENT STATE & OPEN ITEMS

**State right now:** bot runs, orders execute in sandbox. `.state/engine_state.json` last showed cash 103,000 / realized +3,000 on 100,000 starting capital (some of that from pre-fix test orders; `--reset` for a clean slate). User was advised to restart the bot to pick up the per-instrument ATR fix.

**Known limitations / candidate next steps (NOT done):**
1. Momentum scalper is unprofitable in recent backtests (low win rate on 1m EMA cross). Needs tuning: trend filter (e.g. only trade above session VWAP), confirmation candle, take-profit target, or wider EMAs.
2. Sandbox fills are frictionless (price=candle close, no slippage/costs in live paper PnL — costs model exists only in backtester).
3. Live engine is long-only; ENTER_SHORT/EXIT_SHORT signal types exist but are unhandled.
4. Websocket provider (`upstox_live.py`) exists but CLI uses REST polling (`quote_poller.py`, default 3s).
5. No square-off at session end in live mode (configs/default.yaml mentions 15:15 square-off; backtester force-closes, live engine does NOT — open positions persist in state file overnight).
6. Test isolation: two tests fail when run from project root due to real `.env` leakage.
7. `configs/default.yaml` is largely decorative — CLI flags/profiles are the real config path.
8. Not a git repo — no version control on any of these changes.

## 7. FILES TOUCHED THIS SESSION (complete list)

| File | Change |
|---|---|
| `broker/upstox/client.py` | + `SANDBOX_ORDER_BASE_URL`; constructor selects order host by `settings.sandbox` |
| `backend/engine/live_engine.py` | shared `self._atr` → per-instrument `self._atrs: dict[str, ATR]` |
| `strategies/momentum_scalper.py` | NEW — EMA cross scalper with volatility floor |
| `strategies/registry.py` | registered `momentum_scalper` with 3 profiles |
| `backend/cli.py` | + `_WATCHLISTS` dict, `watchlists` command, `--watchlist/-w` on `live`, `--symbol` now optional with validation |
| `tests/test_upstox_client.py` | host assertion → `api-sandbox.upstox.com` |
| `tests/test_momentum_scalper.py` | NEW — 5 tests |
| `tests/test_cli.py` | + 4 tests (watchlist help/validation/listing) |
| `tests/test_live_engine.py` | + `test_atr_is_tracked_per_instrument` regression test |
