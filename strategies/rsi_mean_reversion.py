"""RSI Mean Reversion strategy (macro-trend filtered)."""

from __future__ import annotations

from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy
from strategies.indicators import EMA, RSI, SMA


class RsiMeanReversionStrategy(Strategy):
    name = "rsi_mean_reversion"

    def __init__(
        self,
        rsi_period: int = 14,
        oversold: float = 32.0,
        exit_rsi: float = 55.0,
        trend_ema_period: int = 50,
        exit_sma_period: int = 10,
        require_uptick: bool = True,
    ) -> None:
        if rsi_period < 2 or trend_ema_period < 2 or exit_sma_period < 2:
            raise ValueError("periods must be >= 2")
        if not 0.0 < oversold < exit_rsi < 100.0:
            raise ValueError("require 0 < oversold < exit_rsi < 100")
        self._rsi_period = rsi_period
        self._oversold = oversold
        self._exit_rsi = exit_rsi
        self._trend_ema_period = trend_ema_period
        self._exit_sma_period = exit_sma_period
        self._require_uptick = require_uptick
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._rsi = RSI(self._rsi_period)
        self._trend_ema = EMA(self._trend_ema_period)
        self._exit_sma = SMA(self._exit_sma_period)
        self._bar_count = 0
        self._prev_close: float | None = None
        self._prev_rsi: float | None = None
        self._last_trend_ema: float | None = None
        self._last_exit_sma: float | None = None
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
        self._bar_count += 1
        rsi = self._rsi.update(candle.close)
        trend_ema = self._trend_ema.update(candle.close)
        exit_sma = self._exit_sma.update(candle.close)

        prev_close = self._prev_close
        prev_rsi = self._prev_rsi
        self._prev_close = candle.close
        if rsi is not None:
            self._prev_rsi = rsi
        self._last_trend_ema = trend_ema
        self._last_exit_sma = exit_sma

        def _hold(reason: str) -> Signal:
            self._last_failed = reason
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)

        if (
            rsi is None
            or exit_sma is None
            or self._bar_count < self._trend_ema_period
            or prev_close is None
            or prev_rsi is None
        ):
            return _hold("INDICATORS_NOT_READY")

        if mode is ProcessingMode.HISTORICAL:
            self._in_position = False
            self._await_reset = False
            return _hold("HISTORICAL_WARMUP")

        if rsi > self._oversold + 5.0:
            self._await_reset = False

        uptick = (candle.close > prev_close) or (rsi > prev_rsi)
        if self._require_uptick:
            oversold_trigger = (
                (prev_rsi <= self._oversold or rsi <= self._oversold)
                and uptick
                and rsi < self._exit_rsi
                and candle.close < exit_sma
            )
        else:
            oversold_trigger = rsi <= self._oversold

        if (
            not self._in_position
            and not self._await_reset
            and oversold_trigger
            and candle.close >= trend_ema
        ):
            self._in_position = True
            self._last_failed = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"RSI {rsi:.1f} <= {self._oversold:.1f} above EMA{self._trend_ema_period}",
            )

        if self._in_position and (rsi >= self._exit_rsi or candle.close >= exit_sma):
            self._in_position = False
            self._last_failed = ""
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"reverted (RSI {rsi:.1f}, close {candle.close:.2f})",
            )

        if self._in_position:
            return _hold("IN_POSITION_HOLDING")
        if self._await_reset:
            return _hold("AWAITING_RSI_RESET")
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
                if (self._bar_count >= self._trend_ema_period and self._prev_rsi is not None)
                else "INITIALISING"
            ),
            "in_position": self._in_position,
            "await_reset": self._await_reset,
            "rsi": round(self._prev_rsi, 2) if self._prev_rsi is not None else None,
            "trend_ema": (
                round(self._last_trend_ema, 4) if self._last_trend_ema is not None else None
            ),
            "exit_sma": (
                round(self._last_exit_sma, 4) if self._last_exit_sma is not None else None
            ),
            "failed_condition": self._last_failed,
        }
