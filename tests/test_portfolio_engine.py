"""Tests for PortfolioBacktestEngine, Yahoo split sanitizer, and portfolio validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.marketdata.models import Candle, Interval
from backend.marketdata.yahoo import sanitize_split_anomalies
from backtesting.costs import CostModel
from backtesting.portfolio_engine import (
    PortfolioBacktestEngine,
    portfolio_cost_sensitivity,
    portfolio_walk_forward,
)
from strategies.portfolio.base import (
    PortfolioContext,
    PortfolioStrategy,
    RebalanceDecision,
)


def _make_daily_series(
    symbol: str,
    closes: list[float],
    *,
    start: datetime | None = None,
    open_offset: float = 0.0,
) -> list[Candle]:
    base_ts = start or datetime(2020, 1, 1, 3, 45, tzinfo=UTC)
    candles: list[Candle] = []
    cur_dt = base_ts
    for px in closes:
        while cur_dt.weekday() >= 5:
            cur_dt += timedelta(days=1)
        op = max(0.01, px + open_offset)
        hi = max(op, px) * 1.005
        lo = min(op, px) * 0.995
        candles.append(
            Candle(
                instrument_token=symbol,
                interval=Interval.ONE_DAY,
                open=op,
                high=hi,
                low=lo,
                close=px,
                volume=100_000,
                start_time=cur_dt,
            )
        )
        cur_dt += timedelta(days=1)
    return candles


class _TogglePortfolioStrategy(PortfolioStrategy):
    """Deterministic toy portfolio strategy for accounting & causality tests."""

    name = "toy_toggle"
    warmup_bars = 5

    def __init__(self, buy_sym: str, sell_bar: int = 12, haven_sym: str | None = None) -> None:
        self.buy_sym = buy_sym
        self.sell_bar = sell_bar
        self.haven_sym = haven_sym

    def decide(self, ctx: PortfolioContext) -> RebalanceDecision:
        if ctx.eval_bar_index == 0:
            weights = {self.buy_sym: 0.60}
            if self.haven_sym:
                weights[self.haven_sym] = 0.35
            return RebalanceDecision(
                target_weights=weights,
                should_rebalance=True,
                regime="TRENDING_BULL",
                rationale="initial allocation",
            )
        if ctx.eval_bar_index == 6 and self.haven_sym:
            return RebalanceDecision(
                target_weights={self.buy_sym: 0.60, self.haven_sym: 0.15},
                should_rebalance=True,
                regime="TRENDING_BULL",
                rationale="partial gold trim",
            )
        if ctx.eval_bar_index == self.sell_bar:
            return RebalanceDecision(
                target_weights={},
                should_rebalance=True,
                force_exit_symbols=set(ctx.positions),
                regime="CONFIRMED_BEAR",
                rationale="full liquidation",
            )
        return RebalanceDecision(target_weights={}, should_rebalance=False, regime="HOLD")


def test_sanitize_split_anomalies_repairs_100x_yahoo_glitch_causally() -> None:
    prices = [33.5, 33.6, 0.3355, 0.3365, 33.7, 35.0, 31.0]
    raw = _make_daily_series("GOLDBEES.NS", prices)
    cleaned, n_fix = sanitize_split_anomalies(raw)
    assert n_fix == 2
    assert cleaned[2].close == pytest.approx(33.6)
    assert cleaned[3].close == pytest.approx(33.6)
    # Normal +12% / -11% moves untouched
    assert cleaned[4].close == pytest.approx(33.7)
    assert cleaned[6].close == pytest.approx(31.0)


def test_portfolio_engine_conservation_next_open_and_partial_trim() -> None:
    n = 30
    a_closes = [100.0 + i * 2.0 for i in range(n)]
    b_closes = [100.0 + i * 0.5 for i in range(n)]
    g_closes = [50.0 + i * 0.2 for i in range(n)]

    by_sym = {
        "AAA.NS": _make_daily_series("AAA.NS", a_closes, open_offset=1.0),
        "BBB.NS": _make_daily_series("BBB.NS", b_closes),
    }
    gold = _make_daily_series("GOLDBEES.NS", g_closes)
    bench = _make_daily_series("^NSEI", [1000.0 + i * 5.0 for i in range(n)])

    engine = PortfolioBacktestEngine(
        _TogglePortfolioStrategy("AAA.NS", sell_bar=15, haven_sym="GOLDBEES.NS"),
        initial_capital=100_000.0,
        cost_model=CostModel.upstox_delivery(),
        slippage_pct=0.0005,
        max_equity_position_weight=0.75,
    )
    res = engine.run(
        by_sym,
        benchmark_candles=bench,
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_candles=gold,
    )

    assert res.report.total_costs > 0
    assert len(res.trades) >= 3  # Gold partial trim + Gold full exit + AAA full exit
    assert min(res.equity_curve) > 0
    # Final equity must match initial_capital + sum(closed trade net PnLs) after full liquidation
    assert res.equity_curve[-1] == pytest.approx(
        100_000.0 + sum(t.pnl for t in res.trades), abs=1e-4
    )
    # Next-open execution check on first AAA trade
    aaa_trade = next(t for t in res.trades if t.instrument_token == "AAA.NS")
    expected_fill = by_sym["AAA.NS"][engine.strategy.warmup_bars + 1].open * 1.0005
    assert aaa_trade.entry_price == pytest.approx(expected_fill, rel=1e-6)


def test_portfolio_engine_zero_lookahead_bias() -> None:
    n = 40
    a1 = [100.0 + i * 1.5 for i in range(n)]
    a2 = list(a1)
    # Mutate ONLY bars strictly after bar 20 (index >= 21)
    for k in range(21, n):
        a2[k] = 500.0 - k * 2.0

    by_sym_1 = {"AAA.NS": _make_daily_series("AAA.NS", a1)}
    by_sym_2 = {"AAA.NS": _make_daily_series("AAA.NS", a2)}

    cutoff = _make_daily_series("AAA.NS", a1)[18].start_time.date()
    eng1 = PortfolioBacktestEngine(
        _TogglePortfolioStrategy("AAA.NS", sell_bar=10), initial_capital=100_000.0
    )
    eng2 = PortfolioBacktestEngine(
        _TogglePortfolioStrategy("AAA.NS", sell_bar=10), initial_capital=100_000.0
    )
    r1 = eng1.run(by_sym_1, eval_end_date=cutoff)
    r2 = eng2.run(by_sym_2, eval_end_date=cutoff)

    assert r1.equity_curve == r2.equity_curve
    assert [t.pnl for t in r1.trades] == [t.pnl for t in r2.trades]


def test_portfolio_walk_forward_and_cost_sensitivity() -> None:
    n = 60
    by_sym = {
        "AAA.NS": _make_daily_series("AAA.NS", [100.0 + i * 1.0 for i in range(n)]),
        "BBB.NS": _make_daily_series("BBB.NS", [200.0 + i * 0.5 for i in range(n)]),
    }
    wf = portfolio_walk_forward(
        by_sym,
        lambda: _TogglePortfolioStrategy("AAA.NS", sell_bar=8),
        n_windows=3,
        initial_capital=100_000.0,
    )
    assert len(wf.windows) == 3

    sens = portfolio_cost_sensitivity(
        by_sym,
        lambda: _TogglePortfolioStrategy("AAA.NS", sell_bar=15),
        multipliers=(0.5, 1.0, 2.0),
    )
    assert len(sens) == 3
    assert sens[2].total_costs > sens[0].total_costs
    assert sens[2].total_return_pct <= sens[0].total_return_pct
