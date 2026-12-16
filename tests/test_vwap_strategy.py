"""Tests for the VWAP mean-reversion strategy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from strategies.base import SignalType
from strategies.vwap_mean_reversion import VwapMeanReversionStrategy


def _candle(price: float, ts: datetime, volume: int = 100) -> Candle:
    return Candle(
        instrument_token="T",
        interval=Interval.FIVE_MINUTE,
        open=price,
        high=price + 0.2,
        low=price - 0.2,
        close=price,
        volume=volume,
        start_time=ts,
    )


def test_enters_long_below_vwap() -> None:
    strat = VwapMeanReversionStrategy(deviation_pct=0.5, rsi_floor=0.0)
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)  # 09:15 IST (Monday)
    # Build VWAP around 100 with several candles, then drop well below it.
    for i in range(20):
        strat.on_candle(_candle(100.0, base + timedelta(minutes=5 * i)))
    drop = strat.on_candle(_candle(98.0, base + timedelta(minutes=5 * 21)))
    assert drop.type is SignalType.ENTER_LONG


def test_no_entry_when_at_vwap() -> None:
    strat = VwapMeanReversionStrategy(deviation_pct=0.5)
    base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
    last = SignalType.HOLD
    for i in range(10):
        last = strat.on_candle(_candle(100.0, base + timedelta(minutes=5 * i))).type
    assert last is SignalType.HOLD
