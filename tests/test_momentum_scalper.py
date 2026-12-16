"""Tests for the momentum scalper strategy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from strategies.base import SignalType
from strategies.momentum_scalper import MomentumScalperStrategy


def _candle(price: float, ts: datetime, high: float | None = None,
            low: float | None = None) -> Candle:
    return Candle(
        instrument_token="T",
        interval=Interval.ONE_MINUTE,
        open=price,
        high=high if high is not None else price + 0.5,
        low=low if low is not None else price - 0.5,
        close=price,
        volume=100,
        start_time=ts,
    )


def _run(strat: MomentumScalperStrategy, prices: list[float],
         base: datetime) -> list[SignalType]:
    return [
        strat.on_candle(_candle(p, base + timedelta(minutes=i))).type
        for i, p in enumerate(prices)
    ]


def test_cross_up_enters_and_cross_down_exits() -> None:
    strat = MomentumScalperStrategy(fast=2, slow=4)
    base = datetime(2026, 7, 15, 9, 15, tzinfo=UTC)
    # Downtrend to push fast below slow, then a sharp reversal up, then back down.
    prices = [100, 99, 98, 97, 96, 95, 99, 101, 103, 99, 96, 94]
    signals = _run(strat, prices, base)
    assert SignalType.ENTER_LONG in signals
    entry_idx = signals.index(SignalType.ENTER_LONG)
    assert SignalType.EXIT_LONG in signals[entry_idx:]


def test_rearms_for_multiple_trades_per_session() -> None:
    strat = MomentumScalperStrategy(fast=2, slow=4)
    base = datetime(2026, 7, 15, 9, 15, tzinfo=UTC)
    # Two full oscillations -> should produce at least two entries.
    prices = [100, 98, 96, 94, 92, 96, 100, 104, 100, 95, 91, 95, 100, 105, 100, 94]
    signals = _run(strat, prices, base)
    assert signals.count(SignalType.ENTER_LONG) >= 2


def test_volatility_floor_blocks_quiet_entries() -> None:
    strat = MomentumScalperStrategy(fast=2, slow=4, min_atr_pct=5.0, atr_period=3)
    base = datetime(2026, 7, 15, 9, 15, tzinfo=UTC)
    # Tiny moves: ATR% stays far below the 5% floor, so no entries.
    prices = [100.0, 99.9, 99.8, 99.7, 99.6, 99.8, 100.0, 100.2, 100.1]
    signals = [
        strat.on_candle(
            _candle(p, base + timedelta(minutes=i), high=p + 0.05, low=p - 0.05)
        ).type
        for i, p in enumerate(prices)
    ]
    assert SignalType.ENTER_LONG not in signals


def test_new_day_resets_state() -> None:
    strat = MomentumScalperStrategy(fast=2, slow=4)
    d1 = datetime(2026, 7, 15, 9, 15, tzinfo=UTC)
    _run(strat, [100, 98, 96, 94, 98, 102, 106], d1)  # likely entered on day 1

    d2 = datetime(2026, 7, 16, 9, 15, tzinfo=UTC)
    s = strat.on_candle(_candle(50, d2))
    # New session: warming up again, so HOLD.
    assert s.type is SignalType.HOLD


def test_fast_must_be_less_than_slow() -> None:
    import pytest

    with pytest.raises(ValueError):
        MomentumScalperStrategy(fast=5, slow=5)
