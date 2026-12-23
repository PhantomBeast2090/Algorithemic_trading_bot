"""Sample SMA crossover strategy (baseline for the backtester)."""

from __future__ import annotations

from collections import deque
from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy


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
        self._last_fast_ma: float | None = None
        self._last_slow_ma: float | None = None
        self._last_failed = ""

    def reset(self) -> None:
        super().reset()
        self._closes.clear()
        self._in_position = False
        self._await_cross_below = False
        self._last_fast_ma = None
        self._last_slow_ma = None
        self._last_failed = ""

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        self._in_position = True
        self._await_cross_below = False

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        self._in_position = bool(is_open)
        if not is_open:
            self._await_cross_below = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_cross_below = True

    def on_historical_candle(self, candle: Candle) -> None:
        self._process_candle(candle, mode=ProcessingMode.HISTORICAL)

    def on_candle(self, candle: Candle) -> Signal:
        return self._process_candle(candle, mode=ProcessingMode.LIVE)

    def _process_candle(self, candle: Candle, *, mode: ProcessingMode) -> Signal:
        self._closes.append(candle.close)

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if len(self._closes) < self._slow:
            return _hold("INDICATORS_NOT_READY")

        closes = list(self._closes)
        fast_ma = sum(closes[-self._fast :]) / self._fast
        slow_ma = sum(closes) / self._slow
        self._last_fast_ma = fast_ma
        self._last_slow_ma = slow_ma

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            self._await_cross_below = False
            return _hold("HISTORICAL_WARMUP")

        if fast_ma <= slow_ma:
            self._await_cross_below = False

        if not self._in_position and not self._await_cross_below and fast_ma > slow_ma:
            self._in_position = True
            self._last_failed = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"fast {fast_ma:.2f} > slow {slow_ma:.2f}",
            )
        if self._in_position and fast_ma < slow_ma:
            self._in_position = False
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"fast {fast_ma:.2f} < slow {slow_ma:.2f}",
            )
        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        if self._await_cross_below:
            return _hold("AWAITING_SMA_RESET")
        return _hold("ENTRY_CONDITIONS_NOT_MET")

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        return {
            "strategy": self.name,
            "strategy_state": (
                "IN_POSITION"
                if self._in_position
                else "AWAITING_RESET"
                if self._await_cross_below
                else "READY"
                if len(self._closes) >= self._slow
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "await_reset": self._await_cross_below,
            "fast_sma": (
                round(self._last_fast_ma, 4) if self._last_fast_ma is not None else None
            ),
            "slow_sma": (
                round(self._last_slow_ma, 4) if self._last_slow_ma is not None else None
            ),
            "failed_condition": self._last_failed,
        }
