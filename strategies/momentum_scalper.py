"""Momentum scalper strategy.

A high-frequency intraday momentum approach tuned for volatile small/mid caps:
goes long when a fast EMA crosses above a slow EMA (short-term momentum turning
up) and exits on the cross back down. Because it re-arms after every exit it
trades many times per session — far more than ORB, which needs a fresh range
break.

An optional volatility floor (ATR as a percent of price) skips entries on
sleepy names/periods so the strategy concentrates on instruments that actually
move. Session state resets on calendar-date change.
"""

from __future__ import annotations

from datetime import date

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy, session_date_ist
from strategies.indicators import ATR, EMA


class MomentumScalperStrategy(Strategy):
    name = "momentum_scalper"

    def __init__(
        self,
        fast: int = 3,
        slow: int = 9,
        min_atr_pct: float = 0.0,
        atr_period: int = 14,
    ) -> None:
        if fast >= slow:
            raise ValueError("fast period must be < slow period")
        self._fast_period = fast
        self._slow_period = slow
        self._min_atr_pct = min_atr_pct
        self._atr_period = atr_period
        self.reset()

    def reset(self) -> None:
        self._session: date | None = None
        self._fast = EMA(self._fast_period)
        self._slow = EMA(self._slow_period)
        self._atr = ATR(self._atr_period)
        self._count = 0
        self._prev_fast_above: bool | None = None
        self._in_position = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False

    def _start_session(self, candle: Candle) -> None:
        self._session = session_date_ist(candle.start_time)
        self._fast = EMA(self._fast_period)
        self._slow = EMA(self._slow_period)
        self._atr = ATR(self._atr_period)
        self._count = 0
        self._prev_fast_above = None
        self._in_position = False

    def _volatile_enough(self, atr_value: float | None, close: float) -> bool:
        if self._min_atr_pct <= 0:
            return True
        if atr_value is None or close <= 0:
            return False
        return (atr_value / close) * 100.0 >= self._min_atr_pct

    def on_candle(self, candle: Candle) -> Signal:
        candle_date = session_date_ist(candle.start_time)
        if self._session is None or candle_date != self._session:
            self._start_session(candle)

        fast = self._fast.update(candle.close)
        slow = self._slow.update(candle.close)
        atr_value = self._atr.update(candle.high, candle.low, candle.close)
        self._count += 1

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)

        # Warm up until the slow EMA has seen enough candles to be meaningful.
        if self._count < self._slow_period:
            self._prev_fast_above = fast > slow
            return hold

        fast_above = fast > slow
        crossed_up = fast_above and self._prev_fast_above is False
        crossed_down = not fast_above and self._prev_fast_above is True
        self._prev_fast_above = fast_above

        if (
            not self._in_position
            and crossed_up
            and self._volatile_enough(atr_value, candle.close)
        ):
            self._in_position = True
            return Signal(
                SignalType.ENTER_LONG, candle.instrument_token, candle.close,
                reason=f"EMA{self._fast_period} crossed above EMA{self._slow_period}",
            )
        if self._in_position and crossed_down:
            self._in_position = False
            return Signal(
                SignalType.EXIT_LONG, candle.instrument_token, candle.close,
                reason=f"EMA{self._fast_period} crossed below EMA{self._slow_period}",
            )
        return hold
