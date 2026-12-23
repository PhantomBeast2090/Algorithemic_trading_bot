"""Aggregate raw ticks into fixed-interval OHLCV candles.

Used by the live engine to turn an Upstox tick stream into 1m/5m candles that
strategies consume, mirroring the historical candles used in backtests so the
same strategy code runs in both.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from backend.logging_config import get_logger
from backend.marketdata.models import Candle, Interval, Tick

log = get_logger("marketdata.aggregator")

CandleCallback = Callable[[Candle], None]
AnomalyCallback = Callable[[str, dict[str, Any]], None]


@dataclass(slots=True)
class AggregatorStats:
    ticks_accepted: int = 0
    late_ticks_dropped: int = 0
    invalid_ticks_dropped: int = 0
    candles_emitted: int = 0


def _floor_to_interval(ts: datetime, interval: Interval) -> datetime:
    """Return the start time of the interval bucket containing ``ts``."""
    epoch = int(ts.timestamp())
    bucket = epoch - (epoch % interval.seconds)
    return datetime.fromtimestamp(bucket, tz=ts.tzinfo)


class CandleAggregator:
    """Builds candles per instrument for a single interval.

    On each completed candle (when a tick crosses into a new bucket) the
    ``on_candle`` callback is invoked with the finished candle. Invalid or
    out-of-order late ticks are dropped cleanly instead of corrupting bars.
    """

    def __init__(
        self,
        interval: Interval,
        on_candle: CandleCallback,
        *,
        on_anomaly: AnomalyCallback | None = None,
    ) -> None:
        self._interval = interval
        self._on_candle = on_candle
        self._on_anomaly = on_anomaly
        self._current: dict[str, Candle] = {}
        self._stats = AggregatorStats()

    @property
    def stats(self) -> AggregatorStats:
        return self._stats

    def add_tick(self, tick: Tick) -> None:
        if not math.isfinite(tick.last_price) or tick.last_price <= 0 or tick.volume < 0:
            self._stats.invalid_ticks_dropped += 1
            log.warning(
                "invalid_tick_dropped",
                token=tick.instrument_token,
                price=tick.last_price,
                volume=tick.volume,
            )
            if self._on_anomaly is not None:
                self._on_anomaly(
                    "invalid_tick",
                    {
                        "token": tick.instrument_token,
                        "price": tick.last_price,
                        "volume": tick.volume,
                    },
                )
            return

        start = _floor_to_interval(tick.timestamp, self._interval)
        current = self._current.get(tick.instrument_token)

        if current is None:
            self._stats.ticks_accepted += 1
            self._current[tick.instrument_token] = self._new_candle(tick, start)
            return

        if start < current.start_time:
            self._stats.late_ticks_dropped += 1
            log.warning(
                "late_tick_dropped",
                token=tick.instrument_token,
                tick_bucket=start.isoformat(),
                current_bucket=current.start_time.isoformat(),
            )
            if self._on_anomaly is not None:
                self._on_anomaly(
                    "late_tick",
                    {
                        "token": tick.instrument_token,
                        "tick_bucket": start.isoformat(),
                        "current_bucket": current.start_time.isoformat(),
                    },
                )
            return

        self._stats.ticks_accepted += 1
        if start > current.start_time:
            # Detect skipped interval buckets without fabricating missing bars.
            gap_seconds = (start - current.start_time).total_seconds()
            expected = float(self._interval.seconds)
            if gap_seconds > expected * 1.5 and self._on_anomaly is not None:
                missed = max(1, int(gap_seconds // expected) - 1)
                self._on_anomaly(
                    "candle_gap_detected",
                    {
                        "token": tick.instrument_token,
                        "prev_bucket": current.start_time.isoformat(),
                        "next_bucket": start.isoformat(),
                        "missed_bars": missed,
                    },
                )
            # A new bucket started: finalize the previous candle first.
            self._emit_candle(current)
            self._current[tick.instrument_token] = self._new_candle(tick, start)
        else:
            current.update(tick.last_price, tick.volume)

    def flush(self) -> None:
        """Emit all in-progress candles (e.g. at session end)."""
        for candle in self._current.values():
            self._emit_candle(candle)
        self._current.clear()

    def _emit_candle(self, candle: Candle) -> None:
        self._stats.candles_emitted += 1
        self._on_candle(candle)

    def _new_candle(self, tick: Tick, start: datetime) -> Candle:
        return Candle(
            instrument_token=tick.instrument_token,
            interval=self._interval,
            open=tick.last_price,
            high=tick.last_price,
            low=tick.last_price,
            close=tick.last_price,
            volume=tick.volume,
            start_time=start,
        )
