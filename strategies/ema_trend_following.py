"""EMA Trend-Following strategy (ADX + slope + directional index gated).

Hypothesis:
  Raw moving-average crossovers bleed heavily in sideways markets. Requiring
  trend-strength confirmation (``ADX >= min_adx``), directional dominance
  (``+DI > -DI``), and positive slow-EMA slope suppresses choppy whipsaws while
  capturing sustained multi-bar trends.

Mathematical Logic:
  - Fast & slow EMAs: ``EMA(fast)``, ``EMA(slow)``.
  - Trend strength & direction: Wilder's ``ADX(adx_period)`` -> ``adx``,
    ``plus_di``, ``minus_di``.
  - Slow EMA slope: ``slow_ema[t] > slow_ema[t-1]``.

Entry Rules (Long-Only):
  1. Warmup complete (``bar_count >= slow`` and ADX is ready).
  2. ``fast_ema > slow_ema`` and ``plus_di > minus_di`` and ``adx >= min_adx``.
  3. If ``require_slope``: ``slow_ema > prev_slow_ema``.

Exit Rules:
  - Signal exit when ``fast_ema < slow_ema`` OR (``minus_di > plus_di`` and ``adx >= min_adx``).
  - ATR stop-loss & EOD rules managed by the engine.

Position Sizing & Risk Management:
  - Sized via ``RiskManager``.
  - ``on_position_closed(was_rejected=False)`` requires ``fast_ema <= slow_ema``
    before re-entering, preventing bar-after-stop spam.
"""

from __future__ import annotations

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy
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
        self._fast = EMA(self._fast_period)
        self._slow = EMA(self._slow_period)
        self._adx = ADX(self._adx_period)
        self._count = 0
        self._prev_slow: float | None = None
        self._in_position = False
        self._await_reset = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if not was_rejected:
            self._await_reset = True

    def on_candle(self, candle: Candle) -> Signal:
        self._count += 1
        fast = self._fast.update(candle.close)
        slow = self._slow.update(candle.close)
        adx_val = self._adx.update(candle.high, candle.low, candle.close)

        prev_slow = self._prev_slow
        self._prev_slow = slow

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)
        if self._count < self._slow_period or adx_val is None or prev_slow is None:
            return hold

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
            return Signal(
                SignalType.EXIT_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"trend weakened (EMA{self._fast_period}<{self._slow_period} or -DI>+DI)",
            )
        return hold
