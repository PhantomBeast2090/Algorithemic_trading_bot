"""RSI Mean Reversion strategy (macro-trend filtered).

Hypothesis:
  Short-term oversold pullbacks within a prevailing uptrend (price above a
  longer-term EMA) tend to snap back toward the short-term mean, whereas buying
  oversold readings in a downtrend catches falling knives.

Mathematical Logic:
  - RSI(rsi_period): Wilder's Relative Strength Index over closes.
  - Trend filter: EMA(trend_ema_period) over closes.
  - Mean-reversion target: SMA(exit_sma_period) over closes.
  - Confirmation: optional uptick (close > prev_close or rsi > prev_rsi) avoids
    entering while downside momentum is still accelerating.

Entry Rules (Long-Only):
  1. Warmup complete (RSI, trend EMA, and exit SMA are available).
  2. Not currently in position and not awaiting post-stop reset.
  3. ``rsi <= oversold`` (oversold pullback).
  4. ``close >= trend_ema`` (prevailing trend is not bearish).
  5. If ``require_uptick``: ``close > prev_close`` or ``rsi > prev_rsi``.

Exit Rules:
  - Signal exit when ``rsi >= exit_rsi`` OR ``close >= exit_sma``.
  - Protective ATR stop-loss and intraday EOD square-off handled by engine.

Position Sizing & Risk Management:
  - Sized via ``RiskManager`` (fixed-fractional risk % of equity / ATR stop distance).
  - ``on_position_closed(was_rejected=False)`` arms ``_await_reset`` until
    ``rsi > oversold + 5.0`` so a stop-out does not immediately re-enter.
"""

from __future__ import annotations

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy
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
        self._rsi = RSI(self._rsi_period)
        self._trend_ema = EMA(self._trend_ema_period)
        self._exit_sma = SMA(self._exit_sma_period)
        self._bar_count = 0
        self._prev_close: float | None = None
        self._prev_rsi: float | None = None
        self._in_position = False
        self._await_reset = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_reset = True

    def on_candle(self, candle: Candle) -> Signal:
        self._bar_count += 1
        rsi = self._rsi.update(candle.close)
        trend_ema = self._trend_ema.update(candle.close)
        exit_sma = self._exit_sma.update(candle.close)

        prev_close = self._prev_close
        prev_rsi = self._prev_rsi
        self._prev_close = candle.close
        if rsi is not None:
            self._prev_rsi = rsi

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)
        if (
            rsi is None
            or exit_sma is None
            or self._bar_count < self._trend_ema_period
            or prev_close is None
            or prev_rsi is None
        ):
            return hold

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
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"RSI {rsi:.1f} <= {self._oversold:.1f} above EMA{self._trend_ema_period}",
            )

        if self._in_position and (rsi >= self._exit_rsi or candle.close >= exit_sma):
            self._in_position = False
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"reverted (RSI {rsi:.1f}, close {candle.close:.2f})",
            )
        return hold
