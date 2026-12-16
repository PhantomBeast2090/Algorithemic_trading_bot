"""Sample SMA crossover strategy (baseline for the backtester).

Goes long when the fast SMA crosses above the slow SMA, exits when it crosses
back below. Deliberately simple: it exists to exercise the backtest engine and
serve as a baseline. Real strategies (ORB, VWAP) arrive in #6.
"""

from __future__ import annotations

from collections import deque

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy


class SmaCrossoverStrategy(Strategy):
    name = "sma_crossover"

    def __init__(self, fast: int = 5, slow: int = 20) -> None:
        if fast >= slow:
            raise ValueError("fast period must be < slow period")
        self._fast = fast
        self._slow = slow
        self._closes: deque[float] = deque(maxlen=slow)
        self._in_position = False
        self._await_cross_below = False

    def reset(self) -> None:
        self._closes.clear()
        self._in_position = False
        self._await_cross_below = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_cross_below = True

    def on_candle(self, candle: Candle) -> Signal:
        self._closes.append(candle.close)
        if len(self._closes) < self._slow:
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close)

        closes = list(self._closes)
        fast_ma = sum(closes[-self._fast:]) / self._fast
        slow_ma = sum(closes) / self._slow

        if fast_ma <= slow_ma:
            self._await_cross_below = False

        if not self._in_position and not self._await_cross_below and fast_ma > slow_ma:
            self._in_position = True
            return Signal(
                SignalType.ENTER_LONG, candle.instrument_token, candle.close,
                reason=f"fast {fast_ma:.2f} > slow {slow_ma:.2f}",
            )
        if self._in_position and fast_ma < slow_ma:
            self._in_position = False
            return Signal(
                SignalType.EXIT_LONG, candle.instrument_token, candle.close,
                reason=f"fast {fast_ma:.2f} < slow {slow_ma:.2f}",
            )
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)
