"""Momentum scalper strategy."""

from __future__ import annotations

from datetime import date
from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy, session_date_ist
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
        super().reset()
        self._session: date | None = None
        self._fast = EMA(self._fast_period)
        self._slow = EMA(self._slow_period)
        self._atr = ATR(self._atr_period)
        self._count = 0
        self._prev_fast_above: bool | None = None
        self._last_fast: float | None = None
        self._last_slow: float | None = None
        self._last_atr: float | None = None
        self._in_position = False
        self._last_failed = ""

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        self._in_position = True

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        self._in_position = bool(is_open)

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

    def on_historical_candle(self, candle: Candle) -> None:
        self._process_candle(candle, mode=ProcessingMode.HISTORICAL)

    def on_candle(self, candle: Candle) -> Signal:
        return self._process_candle(candle, mode=ProcessingMode.LIVE)

    def _process_candle(self, candle: Candle, *, mode: ProcessingMode) -> Signal:
        candle_date = session_date_ist(candle.start_time)
        if self._session is None or candle_date != self._session:
            self._start_session(candle)

        fast = self._fast.update(candle.close)
        slow = self._slow.update(candle.close)
        atr_value = self._atr.update(candle.high, candle.low, candle.close)
        self._count += 1
        self._last_fast = fast
        self._last_slow = slow
        self._last_atr = atr_value

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if self._count < self._slow_period:
            self._prev_fast_above = fast > slow
            return _hold("INDICATORS_NOT_READY")

        fast_above = fast > slow
        crossed_up = fast_above and self._prev_fast_above is False
        crossed_down = not fast_above and self._prev_fast_above is True
        self._prev_fast_above = fast_above

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            return _hold("HISTORICAL_WARMUP")

        if (
            not self._in_position
            and crossed_up
            and self._volatile_enough(atr_value, candle.close)
        ):
            self._in_position = True
            self._last_failed = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"EMA{self._fast_period} crossed above EMA{self._slow_period}",
            )
        if self._in_position and crossed_down:
            self._in_position = False
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"EMA{self._fast_period} crossed below EMA{self._slow_period}",
            )
        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        return _hold("ENTRY_CONDITIONS_NOT_MET")

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        return {
            "strategy": self.name,
            "strategy_state": (
                "IN_POSITION"
                if self._in_position
                else "READY"
                if self._count >= self._slow_period
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "fast_ema": round(self._last_fast, 4) if self._last_fast is not None else None,
            "slow_ema": round(self._last_slow, 4) if self._last_slow is not None else None,
            "atr": round(self._last_atr, 4) if self._last_atr is not None else None,
            "failed_condition": self._last_failed,
        }
