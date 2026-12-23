"""Donchian Channel Breakout strategy (Turtle-style asymmetric channels)."""

from __future__ import annotations

from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy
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
        super().reset()
        self._entry_ch = DonchianChannel(self._entry_period)
        self._exit_ch = DonchianChannel(self._exit_period)
        self._adx = ADX(self._adx_period)
        self._in_position = False
        self._await_reset = False
        self._last_entry_upper: float | None = None
        self._last_exit_lower: float | None = None
        self._last_adx: float | None = None
        self._last_failed = ""

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        self._in_position = True
        self._await_reset = False

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        self._in_position = bool(is_open)
        if not is_open:
            self._await_reset = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_reset = True

    def on_historical_candle(self, candle: Candle) -> None:
        self._process_candle(candle, mode=ProcessingMode.HISTORICAL)

    def on_candle(self, candle: Candle) -> Signal:
        return self._process_candle(candle, mode=ProcessingMode.LIVE)

    def _process_candle(self, candle: Candle, *, mode: ProcessingMode) -> Signal:
        prior_entry = self._entry_ch.update(candle.high, candle.low)
        prior_exit = self._exit_ch.update(candle.high, candle.low)
        adx_val = self._adx.update(candle.high, candle.low, candle.close)

        self._last_entry_upper = prior_entry.upper if prior_entry is not None else None
        self._last_exit_lower = prior_exit.lower if prior_exit is not None else None
        self._last_adx = adx_val.adx if adx_val is not None else None

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if prior_entry is None or prior_exit is None:
            return _hold("INDICATORS_NOT_READY")

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            self._await_reset = False
            return _hold("HISTORICAL_WARMUP")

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
            self._last_failed = ""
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
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=(
                    f"close {candle.close:.2f} < Donchian({self._exit_period}) "
                    f"low {prior_exit.lower:.2f}"
                ),
            )

        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        if self._await_reset:
            return _hold("AWAITING_PULLBACK_RESET")
        if not adx_ok:
            return _hold("ADX_BELOW_THRESHOLD")
        return _hold("PRICE_BELOW_BREAKOUT_LEVEL")

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        return {
            "strategy": self.name,
            "strategy_state": (
                "IN_POSITION"
                if self._in_position
                else "AWAITING_RESET"
                if self._await_reset
                else "READY"
                if self._last_entry_upper is not None
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "await_reset": self._await_reset,
            "entry_high": (
                round(self._last_entry_upper, 4) if self._last_entry_upper is not None else None
            ),
            "exit_low": (
                round(self._last_exit_lower, 4) if self._last_exit_lower is not None else None
            ),
            "adx": round(self._last_adx, 2) if self._last_adx is not None else None,
            "failed_condition": self._last_failed,
        }
