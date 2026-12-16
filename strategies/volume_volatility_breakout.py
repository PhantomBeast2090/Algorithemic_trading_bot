"""Volume and Volatility Breakout strategy.

Hypothesis:
  Genuine institutional breakouts exhibit simultaneous price expansion beyond
  prior resistance, above-average volume participation, and range expansion
  relative to recent ATR. Low-volume drift breakouts frequently fail and whip.

Mathematical Logic:
  - Prior resistance: ``max(high[t - lookback : t])`` via causal ``DonchianChannel``.
  - Volume baseline: ``mean(volume[t - lookback : t])`` strictly prior bars.
  - Volatility expansion: ``(high - low) >= range_atr_multiple * ATR(atr_period)``.
  - Trailing exit filter: ``EMA(exit_ema_period)``.

Entry Rules (Long-Only):
  1. Warmup complete (prior high, prior avg volume, ATR, and exit EMA available).
  2. Bullish bar: ``candle.close > candle.open`` and ``candle.close > prior_high``.
  3. Volume surge: ``candle.volume >= volume_multiple * prior_avg_volume``.
  4. Range expansion: ``(candle.high - candle.low) >= range_atr_multiple * atr``.

Exit Rules:
  - Signal exit when ``candle.close < exit_ema``.
  - Protective ATR stop-loss & EOD rules managed by the engine.

Position Sizing & Risk Management:
  - Sized via ``RiskManager``; ``on_position_closed(was_rejected=False)`` arms
    ``_await_reset`` until ``candle.close <= prior_high``.
"""

from __future__ import annotations

from collections import deque

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy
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
        self._channel = DonchianChannel(self._lookback)
        self._atr = ATR(self._atr_period)
        self._exit_ema = EMA(self._exit_ema_period)
        self._volumes: deque[int] = deque(maxlen=self._lookback)
        self._in_position = False
        self._await_reset = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_reset = True

    def on_candle(self, candle: Candle) -> Signal:
        prior_ch = self._channel.update(candle.high, candle.low)
        atr_val = self._atr.update(candle.high, candle.low, candle.close)
        exit_ema = self._exit_ema.update(candle.close)

        prior_avg_vol = (
            sum(self._volumes) / len(self._volumes)
            if len(self._volumes) == self._lookback
            else None
        )
        self._volumes.append(candle.volume)

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)
        if prior_ch is None or atr_val is None or prior_avg_vol is None or prior_avg_vol <= 0:
            return hold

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
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"close {candle.close:.2f} < EMA{self._exit_ema_period} {exit_ema:.2f}",
            )
        return hold
