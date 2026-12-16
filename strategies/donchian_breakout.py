"""Donchian Channel Breakout strategy (Turtle-style asymmetric channels).

Hypothesis:
  Sustained directional moves begin when price breaks above the highest high of
  the prior ``entry_period`` bars. Exiting on a shorter ``exit_period`` channel
  low lets winning trends run while cutting reversals earlier.

Mathematical Logic:
  - Entry channel: ``max(high[t - entry_period : t])`` (strictly prior bars).
  - Exit channel: ``min(low[t - exit_period : t])`` (strictly prior bars).
  - Optional ADX filter: requires ``ADX(adx_period) >= min_adx`` to avoid weak
    range-bound false breakouts.

Entry Rules (Long-Only):
  1. Both channels (and ADX if ``min_adx > 0``) have warmed up.
  2. ``candle.close > prior_entry_high``.
  3. ``min_adx <= 0`` or ``adx >= min_adx``.

Exit Rules:
  - Signal exit when ``candle.close < prior_exit_low``.
  - Protective ATR stop-loss managed by the engine.

Position Sizing & Risk Management:
  - Sized via ``RiskManager`` (risk % / ATR stop distance).
  - ``on_position_closed(was_rejected=False)`` prevents immediate re-entry until
    price pulls back at or below ``prior_entry_high``.
"""

from __future__ import annotations

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy
from strategies.indicators import ADX, DonchianChannel


class DonchianBreakoutStrategy(Strategy):
    name = "donchian_breakout"

    def __init__(
        self,
        entry_period: int = 20,
        exit_period: int = 10,
        adx_period: int = 14,
        min_adx: float = 0.0,
    ) -> None:
        if entry_period < 2 or exit_period < 1:
            raise ValueError("entry_period must be >= 2 and exit_period >= 1")
        if exit_period > entry_period:
            raise ValueError("exit_period must be <= entry_period")
        self._entry_period = entry_period
        self._exit_period = exit_period
        self._adx_period = adx_period
        self._min_adx = min_adx
        self.reset()

    def reset(self) -> None:
        self._entry_ch = DonchianChannel(self._entry_period)
        self._exit_ch = DonchianChannel(self._exit_period)
        self._adx = ADX(self._adx_period)
        self._in_position = False
        self._await_reset = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_reset = True

    def on_candle(self, candle: Candle) -> Signal:
        prior_entry = self._entry_ch.update(candle.high, candle.low)
        prior_exit = self._exit_ch.update(candle.high, candle.low)
        adx_val = self._adx.update(candle.high, candle.low, candle.close)

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)
        if prior_entry is None or prior_exit is None:
            return hold

        if candle.close <= prior_entry.upper:
            self._await_reset = False

        adx_ok = self._min_adx <= 0 or (adx_val is not None and adx_val.adx >= self._min_adx)
        if (
            not self._in_position
            and not self._await_reset
            and candle.close > prior_entry.upper
            and adx_ok
        ):
            self._in_position = True
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=(
                    f"close {candle.close:.2f} > Donchian({self._entry_period}) "
                    f"high {prior_entry.upper:.2f}"
                ),
            )

        if self._in_position and candle.close < prior_exit.lower:
            self._in_position = False
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=(
                    f"close {candle.close:.2f} < Donchian({self._exit_period}) "
                    f"low {prior_exit.lower:.2f}"
                ),
            )
        return hold
