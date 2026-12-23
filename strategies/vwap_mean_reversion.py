"""VWAP mean-reversion strategy."""

from __future__ import annotations

from datetime import date
from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy, session_date_ist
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
        super().reset()
        self._session: date | None = None
        self._in_position = False
        self._await_reset = False
        self._vwap.reset()
        self._rsi = RSI(14)
        self._last_vwap: float | None = None
        self._last_rsi: float | None = None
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
        candle_date = session_date_ist(candle.start_time)
        if self._session is None or candle_date != self._session:
            self._session = candle_date
            self._vwap.reset()
            self._in_position = False
            self._await_reset = False

        vwap = self._vwap.update(candle.high, candle.low, candle.close, candle.volume)
        rsi = self._rsi.update(candle.close)
        self._last_vwap = vwap
        self._last_rsi = rsi

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if vwap is None or rsi is None:
            return _hold("INDICATORS_NOT_READY")

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            self._await_reset = False
            return _hold("HISTORICAL_WARMUP")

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
            self._last_failed = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"{deviation:.2f}% below VWAP, RSI {rsi:.0f}",
            )
        if self._in_position and candle.close >= vwap:
            self._in_position = False
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason="reverted to VWAP",
            )
        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        if self._await_reset:
            return _hold("AWAITING_VWAP_RESET")
        return _hold("ENTRY_CONDITIONS_NOT_MET")

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        return {
            "strategy": self.name,
            "strategy_state": (
                "IN_POSITION"
                if self._in_position
                else "AWAITING_RESET"
                if self._await_reset
                else "READY"
                if (self._last_vwap is not None and self._last_rsi is not None)
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "await_reset": self._await_reset,
            "vwap": round(self._last_vwap, 4) if self._last_vwap is not None else None,
            "rsi": round(self._last_rsi, 2) if self._last_rsi is not None else None,
            "failed_condition": self._last_failed,
        }
