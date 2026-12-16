"""VWAP mean-reversion strategy.

Intraday price tends to revert toward the session VWAP. Enter long when price
trades a threshold below VWAP while not oversold-trending (RSI filter), and
exit when price reverts back to (or above) VWAP. VWAP and the session reset on
calendar-date change.
"""

from __future__ import annotations

from datetime import date

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy, session_date_ist
from strategies.indicators import RSI, SessionVWAP


class VwapMeanReversionStrategy(Strategy):
    name = "vwap_mean_reversion"

    def __init__(self, deviation_pct: float = 0.5, rsi_floor: float = 30.0) -> None:
        self._deviation_pct = deviation_pct
        self._rsi_floor = rsi_floor
        self._vwap = SessionVWAP()
        self._rsi = RSI(14)
        self.reset()

    def reset(self) -> None:
        self._session: date | None = None
        self._in_position = False
        self._await_reset = False
        self._vwap.reset()
        self._rsi = RSI(14)

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_reset = True

    def on_candle(self, candle: Candle) -> Signal:
        candle_date = session_date_ist(candle.start_time)
        if self._session is None or candle_date != self._session:
            self._session = candle_date
            self._vwap.reset()
            self._in_position = False
            self._await_reset = False

        vwap = self._vwap.update(candle.high, candle.low, candle.close, candle.volume)
        rsi = self._rsi.update(candle.close)
        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)
        if vwap is None or rsi is None:
            return hold

        deviation = (candle.close - vwap) / vwap * 100.0
        if deviation > -self._deviation_pct:
            self._await_reset = False

        if (
            not self._in_position
            and not self._await_reset
            and deviation <= -self._deviation_pct
            and rsi >= self._rsi_floor
        ):
            self._in_position = True
            return Signal(
                SignalType.ENTER_LONG, candle.instrument_token, candle.close,
                reason=f"{deviation:.2f}% below VWAP, RSI {rsi:.0f}",
            )
        if self._in_position and candle.close >= vwap:
            self._in_position = False
            return Signal(
                SignalType.EXIT_LONG, candle.instrument_token, candle.close,
                reason="reverted to VWAP",
            )
        return hold
