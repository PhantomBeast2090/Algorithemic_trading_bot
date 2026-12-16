"""Multi-symbol backtest runner with timestamp-aligned portfolio curves.

Runs the same strategy independently across several symbols and aggregates the
per-symbol equity curves on a sorted union of timestamps (forward-filling any
missing bars per symbol) so combined Sharpe, Sortino, CAGR, drawdown, and
exposure are properly time-aligned rather than concatenated or zipped by index.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from backend.marketdata.base import HistoricalDataProvider
from backend.marketdata.models import Interval
from backtesting.costs import CostModel
from backtesting.engine import BacktestEngine, FillMode, Trade
from backtesting.metrics import PerformanceReport, build_report
from backtesting.session import NSE_SESSION, SessionConfig
from risk.manager import RiskManager
from strategies.base import Strategy


@dataclass(slots=True)
class MultiSymbolResult:
    per_symbol: dict[str, PerformanceReport]
    combined: PerformanceReport
    total_trades: int


def align_equity_curves(
    curves: list[tuple[list[datetime], list[float]]],
    initial_capitals: list[float],
) -> tuple[list[datetime], list[float]]:
    """Align per-symbol equity curves on the sorted union of timestamps.

    Each input tuple is ``(timestamps, equity_curve)`` where ``equity_curve``
    has length ``len(timestamps) + 1`` (index 0 is initial capital before the
    first bar) or ``len(timestamps)``. Returns ``(aligned_timestamps,
    combined_equity_curve)`` with ``combined_equity_curve[0] = sum(initial_capitals)``.
    """
    total_initial = sum(initial_capitals)
    if not curves:
        return [], [total_initial]

    all_ts_set: set[datetime] = set()
    maps: list[dict[datetime, float]] = []
    for timestamps, eq in curves:
        # BacktestEngine returns equity_curve = [initial] + per_bar_values.
        values = eq[1:] if len(eq) == len(timestamps) + 1 else eq
        mapping: dict[datetime, float] = {}
        for ts, val in zip(timestamps, values, strict=False):
            mapping[ts] = val
            all_ts_set.add(ts)
        maps.append(mapping)

    if not all_ts_set:
        return [], [total_initial]

    sorted_ts = sorted(all_ts_set)
    current = list(initial_capitals)
    combined_curve: list[float] = [total_initial]
    for ts in sorted_ts:
        for idx, mapping in enumerate(maps):
            if ts in mapping:
                current[idx] = mapping[ts]
        combined_curve.append(sum(current))
    return sorted_ts, combined_curve


def run_multi_symbol(
    *,
    provider: HistoricalDataProvider,
    symbols: list[str],
    interval: Interval,
    start: datetime,
    end: datetime,
    strategy_factory: Callable[[], Strategy],
    capital_per_symbol: float,
    risk_manager_factory: Callable[[], RiskManager] | None = None,
    atr_period: int = 14,
    cost_model: CostModel | None = None,
    slippage_pct: float = 0.0005,
    fill_mode: FillMode = "next_open",
    session_config: SessionConfig | None = NSE_SESSION,
    intraday_square_off: bool | None = None,
    risk_free_rate: float = 0.0,
) -> MultiSymbolResult:
    per_symbol: dict[str, PerformanceReport] = {}
    all_trades: list[Trade] = []
    all_pnls: list[float] = []
    curves: list[tuple[list[datetime], list[float]]] = []
    capitals: list[float] = []
    total_bars_in_market = 0

    for symbol in symbols:
        candles = provider.get_candles(symbol, interval, start, end)
        if not candles:
            continue
        engine = BacktestEngine(
            strategy_factory(),
            initial_capital=capital_per_symbol,
            slippage_pct=slippage_pct,
            cost_model=cost_model,
            risk_manager=risk_manager_factory() if risk_manager_factory else None,
            atr_period=atr_period,
            fill_mode=fill_mode,
            intraday_square_off=intraday_square_off,
            session_config=session_config,
            risk_free_rate=risk_free_rate,
        )
        result = engine.run(candles)
        per_symbol[symbol] = result.report
        all_trades.extend(result.trades)
        all_pnls.extend(trade.pnl for trade in result.trades)
        curves.append((result.equity_timestamps, result.equity_curve))
        capitals.append(capital_per_symbol)
        total_bars_in_market += result.bars_in_market

    aligned_ts, combined_curve = align_equity_curves(curves, capitals)
    total_initial = sum(capitals) if capitals else capital_per_symbol * len(symbols)
    avg_bars_in_market = (
        round(total_bars_in_market / len(per_symbol)) if per_symbol else 0
    )
    combined = build_report(
        total_initial,
        combined_curve,
        all_pnls,
        trades=all_trades,
        interval=interval,
        risk_free_rate=risk_free_rate,
        total_bars=len(aligned_ts),
        bars_in_market=avg_bars_in_market,
    )
    return MultiSymbolResult(
        per_symbol=per_symbol,
        combined=combined,
        total_trades=len(all_pnls),
    )
