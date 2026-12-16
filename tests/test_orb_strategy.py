"""Tests for the Opening Range Breakout strategy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from strategies.base import SignalType
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy


def _candle(price: float, ts: datetime, high: float | None = None,
            low: float | None = None) -> Candle:
    return Candle(
        instrument_token="T",
        interval=Interval.FIVE_MINUTE,
        open=price,
        high=high if high is not None else price,
        low=low if low is not None else price,
        close=price,
        volume=100,
        start_time=ts,
    )


def test_breakout_triggers_long() -> None:
    strat = OpeningRangeBreakoutStrategy(opening_candles=3)
    base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
    signals = []
    # First 3 candles define the opening range around 100-102.
    for i, p in enumerate([100, 101, 102]):
        signals.append(strat.on_candle(_candle(p, base + timedelta(minutes=5 * i),
                                               high=p + 0.5, low=p - 0.5)))
    # A close above the OR high should trigger ENTER_LONG.
    breakout = strat.on_candle(_candle(105, base + timedelta(minutes=20),
                                       high=105, low=104))
    assert all(s.type is SignalType.HOLD for s in signals)
    assert breakout.type is SignalType.ENTER_LONG


def test_new_day_resets_range() -> None:
    strat = OpeningRangeBreakoutStrategy(opening_candles=2)
    d1 = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
    strat.on_candle(_candle(100, d1, high=100.5, low=99.5))
    strat.on_candle(_candle(101, d1 + timedelta(minutes=5), high=101.5, low=100.5))
    strat.on_candle(_candle(110, d1 + timedelta(minutes=10)))  # breakout day 1

    d2 = datetime(2026, 7, 12, 9, 15, tzinfo=UTC)
    s = strat.on_candle(_candle(50, d2, high=50.5, low=49.5))
    # New session: back to building the range, so HOLD.
    assert s.type is SignalType.HOLD
