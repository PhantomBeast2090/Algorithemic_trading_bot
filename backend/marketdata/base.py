"""Market data provider abstractions.

Strategy/backtest/engine code depends only on these Protocols, so historical
and live sources can be swapped freely (e.g. Yahoo Finance for backtests,
Upstox for live) without changing business logic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Protocol, runtime_checkable

from backend.marketdata.models import Candle, Interval, Tick


@runtime_checkable
class HistoricalDataProvider(Protocol):
    """Provides historical OHLCV candles."""

    def get_candles(
        self,
        symbol: str,
        interval: Interval,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        """Return candles for ``symbol`` in ``[start, end]`` at ``interval``."""
        ...


@runtime_checkable
class LiveDataProvider(Protocol):
    """Streams live ticks for a set of instruments."""

    def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        """Yield ticks as they arrive. Should reconnect on transient failures.

        Implemented as an async generator (``async def`` + ``yield``), whose type is
        ``() -> AsyncIterator[Tick]`` — hence a plain ``def`` here, not ``async def``.
        """
        ...


TickCallback = Callable[[Tick], None]
