"""Tests for cointegration estimation, PairsTradingStrategy, and PairBacktestEngine."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.pairs import PairBacktestEngine
from strategies.pairs_trading import (
    PairSignalType,
    PairsTradingStrategy,
    estimate_cointegration,
)


def _pair_candles(
    prices_a: list[float], prices_b: list[float]
) -> tuple[list[Candle], list[Candle]]:
    base = datetime(2026, 1, 5, 9, 15, tzinfo=UTC)
    ca: list[Candle] = []
    cb: list[Candle] = []
    day_offset = 0
    for pa, pb in zip(prices_a, prices_b, strict=False):
        while (base + timedelta(days=day_offset)).weekday() >= 5:
            day_offset += 1
        ts = base + timedelta(days=day_offset)
        day_offset += 1
        ca.append(Candle("AAA", Interval.ONE_DAY, pa, pa * 1.01, pa * 0.99, pa, 10_000, ts))
        cb.append(Candle("BBB", Interval.ONE_DAY, pb, pb * 1.01, pb * 0.99, pb, 10_000, ts))
    return ca, cb


def test_estimate_cointegration_detects_mean_reverting_spread() -> None:
    rng = np.random.default_rng(7)
    n = 120
    log_b = np.log(100.0) + np.cumsum(rng.normal(0.0, 0.01, size=n))
    spread = np.zeros(n)
    for t in range(1, n):
        spread[t] = 0.65 * spread[t - 1] + rng.normal(0.0, 0.008)
    log_a = 0.2 + 1.0 * log_b + spread

    stats = estimate_cointegration(log_a, log_b)
    assert stats.beta > 0.5
    assert stats.adf_tstat < -2.0
    assert 0.5 < stats.half_life < 10.0


def test_pairs_strategy_and_engine_trade_spread_reversion() -> None:
    # Build cointegrated B and oscillating spread for A around B.
    prices_b = [100.0 + 0.1 * i for i in range(80)]
    prices_a = []
    for i, pb in enumerate(prices_b):
        # Fast-reverting spread oscillation with a sharp excursion around bar 55-58.
        osc = 0.015 * math.sin(i * 1.1)
        if 55 <= i <= 57:
            osc = -0.06  # A cheap vs B -> ENTER_LONG_SPREAD
        prices_a.append(pb * math.exp(osc))

    ca, cb = _pair_candles(prices_a, prices_b)
    strat = PairsTradingStrategy(
        lookback=40,
        entry_z=1.8,
        exit_z=0.3,
        stop_z=4.0,
        min_correlation=0.0,
        max_adf_tstat=-1.0,
        min_half_life=0.2,
        max_half_life=30.0,
    )
    eng = PairBacktestEngine(
        strat,
        initial_capital=100_000.0,
        cost_model=CostModel(),
        slippage_pct=0.0005,
        fill_mode="next_open",
    )
    res = eng.run(ca, cb)
    assert res.report.num_trades >= 1
    assert res.report.total_costs > 0
    assert len(res.equity_curve) == res.total_bars + 1

    # Verify long_only mode generates no short spreads.
    strat_lo = PairsTradingStrategy(
        lookback=40,
        entry_z=1.8,
        exit_z=0.3,
        min_correlation=0.0,
        max_adf_tstat=-1.5,
        min_half_life=0.5,
        max_half_life=30.0,
        long_only=True,
    )
    for a, b in zip(ca, cb, strict=False):
        sig = strat_lo.on_pair_candles(a, b)
        assert sig.type is not PairSignalType.ENTER_SHORT_SPREAD
