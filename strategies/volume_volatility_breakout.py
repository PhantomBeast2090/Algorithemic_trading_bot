"""Volume and Volatility Breakout strategy."""

from __future__ import annotations

from collections import deque
from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy
from strategies.indicators import ATR, EMA, DonchianChannel


class VolumeVolatilityBreakoutStrategy(Strategy):
    name = "volume_volatility_breakout"

    def __init__(
        self,
        lookback: int = 20,
        volume_multiple: float = 1.5,
        range_atr_multiple: float = 1.2,
        atr_period: int = 14,
        exit_ema_period: int = 10,
    ) -> None:
        if lookback < 2:
            raise ValueError("lookback must be >= 2")
        if volume_multiple <= 0 or range_atr_multiple <= 0:
            raise ValueError("multiples must be > 0")
        self._lookback = lookback
        self._volume_multiple = volume_multiple
        self._range_atr_multiple = range_atr_multiple
        self._atr_period = atr_period
        self._exit_ema_period = exit_ema_period
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._channel = DonchianChannel(self._lookback)
        self._atr = ATR(self._atr_period)
        self._exit_ema = EMA(self._exit_ema_period)
        self._volumes: deque[int] = deque(maxlen=self._lookback)
        self._last_upper: float | None = None
        self._last_atr: float | None = None
        self._last_exit_ema: float | None = None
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
        prior_ch = self._channel.update(candle.high, candle.low)
        atr_val = self._atr.update(candle.high, candle.low, candle.close)
        exit_ema = self._exit_ema.update(candle.close)

        prior_avg_vol = (
            sum(self._volumes) / len(self._volumes)
            if len(self._volumes) == self._lookback
            else None
        )
        self._volumes.append(candle.volume)

        self._last_upper = prior_ch.upper if prior_ch is not None else None
        self._last_atr = atr_val
        self._last_exit_ema = exit_ema

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if prior_ch is None or atr_val is None or prior_avg_vol is None or prior_avg_vol <= 0:
            return _hold("INDICATORS_NOT_READY")

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            self._await_reset = False
            return _hold("HISTORICAL_WARMUP")

        if candle.close <= prior_ch.upper:
            self._await_reset = False

        bar_range = candle.high - candle.low
        vol_ok = candle.volume >= self._volume_multiple * prior_avg_vol
        range_ok = bar_range >= self._range_atr_multiple * atr_val
        bullish_breakout = candle.close > candle.open and candle.close > prior_ch.upper

        if (
            not self._in_position
            and not self._await_reset
            and bullish_breakout
            and vol_ok
            and range_ok
        ):
            self._in_position = True
            self._last_failed = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=(
                    f"vol {candle.volume/prior_avg_vol:.1f}x + range "
                    f"{bar_range/atr_val:.1f}xATR > {prior_ch.upper:.2f}"
                ),
            )

        if self._in_position and candle.close < exit_ema:
            self._in_position = False
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"close {candle.close:.2f} < EMA{self._exit_ema_period} {exit_ema:.2f}",
            )

        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        if self._await_reset:
            return _hold("AWAITING_PULLBACK_RESET")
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
                if (self._last_upper is not None and self._last_atr is not None)
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "await_reset": self._await_reset,
            "resistance_upper": (
                round(self._last_upper, 4) if self._last_upper is not None else None
            ),
            "atr": round(self._last_atr, 4) if self._last_atr is not None else None,
            "exit_ema": (
                round(self._last_exit_ema, 4) if self._last_exit_ema is not None else None
            ),
            "failed_condition": self._last_failed,
        }
