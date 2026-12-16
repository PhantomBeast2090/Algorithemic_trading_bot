# Backtesting Framework

Event-driven backtester that replays historical candles through a strategy and
produces a realistic performance report (net of Indian intraday costs).

## Run a sample backtest

```bash
upshot backtest --symbol RELIANCE.NS --interval 5m --days 30 --fast 5 --slow 20
```

This downloads Yahoo data, runs the baseline SMA-crossover strategy, and prints:
total return, trade count, win rate, profit factor, avg win/loss, expectancy,
max drawdown, Sharpe, and Sortino.

## How it works

1. **Data & Sanitization:** candles from any `HistoricalDataProvider` (Yahoo by default); `BacktestEngine` drops invalid OHLC/NaN/duplicate/out-of-order bars and enforces the NSE session calendar (`09:15–15:30 IST`, `backtesting/session.py`).
2. **Strategy:** implements `strategies.base.Strategy`, emits `Signal`s; receives `on_position_closed` hooks on stops/EOD/rejections.
3. **Engine:** defaults to `fill_mode="next_open"` (signal on bar `t` close fills on bar `t+1` open) to prevent look-ahead bias, enforces intraday EOD square-off at `15:15 IST`, handles gap-down stops at `min(candle.open, stop_price)`, enforces a cash affordability cap, and applies `CostModel` + slippage.
4. **Metrics & Validation:** `backtesting.metrics.build_report` computes PF (`inf` when `gross_loss == 0`), Sharpe, Sortino (full-N downside deviation with configurable `risk_free_rate`), turnover, exposure, streaks, and holding bars; `walkforward`, `monte_carlo`, `multi_symbol.align_equity_curves`, `validation`, and `experiments.ExperimentStore` complete the research harness.

## Cost model (NSE intraday equity)

`backtesting/costs.py` models brokerage (flat/pct min), STT (sell side),
exchange transaction charge, SEBI fee, GST, and stamp duty (buy side). Rates are
configurable; verify against your broker's current schedule.

## Assumptions (interpret results accordingly)

- Default fills at the **next bar's open** (`fill_mode="next_open"`), adjusted for slippage (`0.05%`).
- Risk-based sizing via `RiskManager` when provided, capped by available cash (no hidden margin leverage).
- Open intraday positions (`1m`, `5m`, `15m`) are squared off at `15:15 IST` (or on the final bar before a session boundary).
- Yahoo intraday history is limited (`1m` ~7d, `5m` ~60d); deeper history can come from Upstox once authenticated.

## Metrics glossary

- **Profit factor:** `gross profit / gross loss` (`inf` when `gross_loss == 0` and `gross_profit > 0`).
- **Expectancy:** average net PnL per trade.
- **Sharpe / Sortino:** annualized excess-return ratios (`periods_per_year` scaled by interval, default `risk_free_rate=0.0` for flat-overnight intraday); Sortino uses full-N target semi-deviation.
- **Max drawdown:** largest peak-to-trough equity decline.
- **Turnover & Exposure:** total traded notional / initial capital, and % of session bars in a position.
