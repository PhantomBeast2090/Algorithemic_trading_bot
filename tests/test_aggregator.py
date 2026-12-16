"""Tests for tick->candle aggregation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.aggregator import CandleAggregator
from backend.marketdata.models import Candle, Interval, Tick


def _tick(price: float, volume: int, ts: datetime) -> Tick:
    return Tick(instrument_token="TCS", last_price=price, volume=volume, timestamp=ts)


def test_single_bucket_builds_ohlcv() -> None:
    completed: list[Candle] = []
    agg = CandleAggregator(Interval.ONE_MINUTE, completed.append)
    base = datetime(2026, 7, 11, 9, 15, 0, tzinfo=UTC)

    agg.add_tick(_tick(100, 10, base))
    agg.add_tick(_tick(105, 5, base + timedelta(seconds=20)))
    agg.add_tick(_tick(98, 7, base + timedelta(seconds=40)))
    assert completed == []  # still within the same 1m bucket

    agg.flush()
    assert len(completed) == 1
    candle = completed[0]
    assert (candle.open, candle.high, candle.low, candle.close) == (100, 105, 98, 98)
    assert candle.volume == 22


def test_new_bucket_finalizes_previous_candle() -> None:
    completed: list[Candle] = []
    agg = CandleAggregator(Interval.ONE_MINUTE, completed.append)
    base = datetime(2026, 7, 11, 9, 15, 0, tzinfo=UTC)

    agg.add_tick(_tick(100, 10, base))
    agg.add_tick(_tick(110, 4, base + timedelta(minutes=1, seconds=5)))

    assert len(completed) == 1
    assert completed[0].close == 100
    assert completed[0].volume == 10


def test_late_out_of_order_and_invalid_ticks_are_dropped() -> None:
    completed: list[Candle] = []
    anomalies: list[tuple[str, dict[str, object]]] = []
    agg = CandleAggregator(
        Interval.ONE_MINUTE,
        completed.append,
        on_anomaly=lambda kind, data: anomalies.append((kind, data)),
    )
    t0 = datetime(2026, 7, 13, 9, 15, 0, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=1)

    agg.add_tick(_tick(100.0, 10, t0))
    agg.add_tick(_tick(105.0, 20, t1))  # closes t0 bar, opens t1 bar
    # Late tick belonging to t0 bucket arrives after t1 already started.
    agg.add_tick(_tick(999.0, 500, t0 + timedelta(seconds=30)))
    # Invalid ticks: NaN, non-positive price, negative volume.
    agg.add_tick(_tick(float("nan"), 10, t1 + timedelta(seconds=5)))
    agg.add_tick(_tick(0.0, 10, t1 + timedelta(seconds=10)))
    agg.add_tick(_tick(106.0, -5, t1 + timedelta(seconds=15)))
    agg.flush()

    assert len(completed) == 2
    assert completed[1].open == 105.0
    assert completed[1].high == 105.0
    assert completed[1].volume == 20
    assert agg.stats.late_ticks_dropped == 1
    assert agg.stats.invalid_ticks_dropped == 3
    assert agg.stats.ticks_accepted == 2
    assert agg.stats.candles_emitted == 2
    assert [k for k, _ in anomalies] == [
        "late_tick",
        "invalid_tick",
        "invalid_tick",
        "invalid_tick",
    ]
