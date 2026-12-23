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
    """A single trade/price update (optional depth/volume metadata when supplied by feed)."""

    instrument_token: str
    last_price: float
    volume: int
    timestamp: datetime
    bid_price: float = 0.0
    ask_price: float = 0.0
    bid_qty: int = 0
    ask_qty: int = 0
    exchange_timestamp: datetime | None = None
    volume_traded_today: int = 0
    atp: float = 0.0
    close_price: float = 0.0

    @property
    def spread_bps(self) -> float | None:
        """Top-of-book bid/ask spread in basis points, or None if unavailable."""
        if self.bid_price > 0 and self.ask_price >= self.bid_price:
            mid = 0.5 * (self.bid_price + self.ask_price)
            if mid > 0:
                return (self.ask_price - self.bid_price) / mid * 10_000.0
        return None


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
