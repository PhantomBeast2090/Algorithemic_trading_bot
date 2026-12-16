"""Opening Range Breakout (ORB) strategy.

Defines the opening range as the high/low of the first N candles of the
session. Goes long when price breaks above the range high; exits on a break
back below the range low (protective) or at session end (handled by the
engine). A classic, well-documented intraday momentum approach.

Session boundaries are detected by a change in calendar date between candles,
which also resets the opening range for the new day.
"""

from __future__ import annotations

from datetime import date

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy, session_date_ist


class OpeningRangeBreakoutStrategy(Strategy):
    name = "opening_range_breakout"

    def __init__(self, opening_candles: int = 3, breakout_buffer_pct: float = 0.0) -> None:
        if opening_candles < 1:
            raise ValueError("opening_candles must be >= 1")
        self._opening_candles = opening_candles
        self._breakout_buffer_pct = breakout_buffer_pct
        self.reset()

    def reset(self) -> None:
        self._session: date | None = None
        self._count = 0
        self._range_high: float | None = None
        self._range_low: float | None = None
        self._in_position = False
        self._traded_today = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if was_rejected:
            self._traded_today = False

    def _start_session(self, candle: Candle) -> None:
        self._session = session_date_ist(candle.start_time)
        self._count = 0
        self._range_high = None
        self._range_low = None
        self._in_position = False
        self._traded_today = False

    def on_candle(self, candle: Candle) -> Signal:
        candle_date = session_date_ist(candle.start_time)
        if self._session is None or candle_date != self._session:
            self._start_session(candle)

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)

        # Build the opening range from the first N candles.
        if self._count < self._opening_candles:
            self._range_high = (
                candle.high if self._range_high is None else max(self._range_high, candle.high)
            )
            self._range_low = (
                candle.low if self._range_low is None else min(self._range_low, candle.low)
            )
            self._count += 1
            return hold

        if self._range_high is None or self._range_low is None:
            return hold

        breakout_price = self._range_high * (1 + self._breakout_buffer_pct / 100.0)
        if not self._in_position and not self._traded_today and candle.close > breakout_price:
            self._in_position = True
            self._traded_today = True
            return Signal(
                SignalType.ENTER_LONG, candle.instrument_token, candle.close,
                reason=f"break above OR high {self._range_high:.2f}",
            )
        if self._in_position and candle.close < self._range_low:
            self._in_position = False
            return Signal(
                SignalType.EXIT_LONG, candle.instrument_token, candle.close,
                reason=f"break below OR low {self._range_low:.2f}",
            )
        return hold
