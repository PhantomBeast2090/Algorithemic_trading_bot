"""Market data domain models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class Interval(StrEnum):
    """Supported candle intervals."""

    ONE_MINUTE = "1m"
    FIVE_MINUTE = "5m"
    FIFTEEN_MINUTE = "15m"
    ONE_DAY = "1d"

    @property
    def seconds(self) -> int:
        return {
            Interval.ONE_MINUTE: 60,
            Interval.FIVE_MINUTE: 300,
            Interval.FIFTEEN_MINUTE: 900,
            Interval.ONE_DAY: 86_400,
        }[self]


@dataclass(slots=True, frozen=True)
class Tick:
    """A single trade/price update."""

    instrument_token: str
    last_price: float
    volume: int
    timestamp: datetime


@dataclass(slots=True)
class Candle:
    """An OHLCV candle for a fixed interval."""

    instrument_token: str
    interval: Interval
    open: float
    high: float
    low: float
    close: float
    volume: int
    start_time: datetime

    def update(self, price: float, volume: int) -> None:
        """Fold a new price/volume observation into this candle."""
        self.high = max(self.high, price)
        self.low = min(self.low, price)
        self.close = price
        self.volume += volume
