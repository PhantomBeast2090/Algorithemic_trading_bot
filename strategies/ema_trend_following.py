"""EMA Trend-Following strategy (ADX + slope + directional index gated)."""

from __future__ import annotations

from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy
from strategies.indicators import ADX, EMA


class EmaTrendFollowingStrategy(Strategy):
    name = "ema_trend_following"

    def __init__(
        self,
        fast: int = 12,
        slow: int = 36,
        adx_period: int = 14,
        min_adx: float = 20.0,
        require_slope: bool = True,
    ) -> None:
        if fast < 1 or fast >= slow:
            raise ValueError("require 1 <= fast < slow")
        self._fast_period = fast
        self._slow_period = slow
        self._adx_period = adx_period
        self._min_adx = min_adx
        self._require_slope = require_slope
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._fast = EMA(self._fast_period)
        self._slow = EMA(self._slow_period)
        self._adx = ADX(self._adx_period)
        self._count = 0
        self._prev_slow: float | None = None
        self._last_fast: float | None = None
        self._last_adx: float | None = None
        self._in_position = False
        self._await_reset = False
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
        self._count += 1
        fast = self._fast.update(candle.close)
        slow = self._slow.update(candle.close)
        adx_val = self._adx.update(candle.high, candle.low, candle.close)

        prev_slow = self._prev_slow
        self._prev_slow = slow
        self._last_fast = fast
        self._last_adx = adx_val.adx if adx_val is not None else None

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if self._count < self._slow_period or adx_val is None or prev_slow is None:
            return _hold("INDICATORS_NOT_READY")

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            self._await_reset = False
            return _hold("HISTORICAL_WARMUP")

        if fast <= slow:
            self._await_reset = False

        slope_ok = (not self._require_slope) or (slow > prev_slow)
        bullish_trend = (
            fast > slow
            and adx_val.adx >= self._min_adx
            and adx_val.plus_di > adx_val.minus_di
            and slope_ok
        )

        if not self._in_position and not self._await_reset and bullish_trend:
            self._in_position = True
            self._last_failed = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"EMA{self._fast_period}>{self._slow_period}, ADX={adx_val.adx:.1f}",
            )

        bearish_flip = (fast < slow) or (
            adx_val.adx >= self._min_adx and adx_val.minus_di > adx_val.plus_di
        )
        if self._in_position and bearish_flip:
            self._in_position = False
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"trend weakened (EMA{self._fast_period}<{self._slow_period} or -DI>+DI)",
            )

        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        if self._await_reset:
            return _hold("AWAITING_TREND_RESET")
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
                if (self._count >= self._slow_period and self._last_adx is not None)
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "await_reset": self._await_reset,
            "fast_ema": round(self._last_fast, 4) if self._last_fast is not None else None,
            "slow_ema": round(self._prev_slow, 4) if self._prev_slow is not None else None,
            "adx": round(self._last_adx, 2) if self._last_adx is not None else None,
            "failed_condition": self._last_failed,
        }
