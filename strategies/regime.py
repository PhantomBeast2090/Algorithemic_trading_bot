"""Market regime detection, multi-dimensional classifier, and regime-gated wrapper.

Provides:
1. ``RegimeDetector`` + ``RegimeFilteredStrategy``: lightweight Kaufman Efficiency
   Ratio (ER) gate preserving full backward compatibility.
2. ``MarketRegimeClassifier``: interpretable statistical regime classifier
   combining ADX (+DI/-DI), Kaufman Efficiency Ratio, EMA slope, ATR%, and
   short/long realized volatility ratios to classify:
   - ``TRENDING_UP`` / ``TRENDING_DOWN``
   - ``SIDEWAYS``
   - ``HIGH_VOLATILITY`` / ``LOW_VOLATILITY``
   - ``ABNORMAL`` (return shocks, extreme bar ranges, volatility spikes, or zero-volume droughts)

Strictly causal: every snapshot uses only candles observed up to and including ``t``.
Exits always pass through ``RegimeFilteredStrategy`` unfiltered so open positions
are never trapped.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from backend.marketdata.models import Candle
from strategies.base import Signal, SignalType, Strategy
from strategies.indicators import ADX, ATR, EMA, RealizedVolatility


class RegimeState(StrEnum):
    TRENDING_UP = "TRENDING_UP"
    TRENDING_DOWN = "TRENDING_DOWN"
    RANGING = "RANGING"


@dataclass(slots=True)
class Regime:
    state: RegimeState
    efficiency_ratio: float  # 0..1, higher = cleaner trend


class RegimeDetector:
    """Streaming regime classifier over closes (one instance per instrument)."""

    def __init__(self, lookback: int = 20, er_threshold: float = 0.35) -> None:
        if lookback < 2:
            raise ValueError("lookback must be >= 2")
        self._lookback = lookback
        self._er_threshold = er_threshold
        self._closes: deque[float] = deque(maxlen=lookback + 1)

    def update(self, close: float) -> Regime | None:
        """Fold in a close; returns None until the lookback window is full."""
        self._closes.append(close)
        if len(self._closes) <= self._lookback:
            return None
        closes = list(self._closes)
        net = closes[-1] - closes[0]
        churn = sum(abs(b - a) for a, b in zip(closes, closes[1:], strict=False))
        er = abs(net) / churn if churn > 0 else 0.0
        if er >= self._er_threshold:
            state = RegimeState.TRENDING_UP if net > 0 else RegimeState.TRENDING_DOWN
        else:
            state = RegimeState.RANGING
        return Regime(state=state, efficiency_ratio=er)


RegimeMode = Literal["trend", "range"]


class RegimeFilteredStrategy(Strategy):
    """Gate an inner strategy's entries by market regime; exits pass through."""

    def __init__(
        self,
        inner: Strategy,
        mode: RegimeMode,
        *,
        lookback: int = 20,
        er_threshold: float = 0.35,
    ) -> None:
        self.name = f"{inner.name}+regime"
        self._inner = inner
        self._mode: RegimeMode = mode
        self._lookback = lookback
        self._er_threshold = er_threshold
        self._detector = RegimeDetector(lookback, er_threshold)

    def reset(self) -> None:
        self._prepared_keys: set[tuple[str, datetime]] = set()
        self._inner.reset()
        self._detector = RegimeDetector(self._lookback, self._er_threshold)

    def on_historical_candle(self, candle: Candle) -> None:
        self._detector.update(candle.close)
        self._inner.on_historical_candle(candle)

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        self._inner.on_entry_confirmed(instrument_token)

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        self._inner.sync_position_state(
            instrument_token, is_open=is_open, traded_today=traded_today
        )

    def on_session_closed(self, instrument_token: str | None = None) -> None:
        self._inner.on_session_closed(instrument_token)

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._inner.on_position_closed(instrument_token, was_rejected=was_rejected)

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        snap = self._inner.state_snapshot(instrument_token)
        snap["regime_filter_mode"] = self._mode
        return snap

    def on_candle(self, candle: Candle) -> Signal:
        regime = self._detector.update(candle.close)
        signal = self._inner.on_candle(candle)
        if signal.type is not SignalType.ENTER_LONG:
            return signal
        if regime is None:
            self._inner.on_position_closed(candle.instrument_token, was_rejected=True)
            return self._blocked(candle, "regime warming up")
        if self._mode == "trend" and regime.state is not RegimeState.TRENDING_UP:
            self._inner.on_position_closed(candle.instrument_token, was_rejected=True)
            return self._blocked(candle, f"regime {regime.state.value}")
        if self._mode == "range" and regime.state is RegimeState.TRENDING_DOWN:
            self._inner.on_position_closed(candle.instrument_token, was_rejected=True)
            return self._blocked(candle, f"regime {regime.state.value}")
        return signal

    @staticmethod
    def _blocked(candle: Candle, reason: str) -> Signal:
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close, reason=reason)


class MarketRegime(StrEnum):
    TRENDING_UP = "TRENDING_UP"
    TRENDING_DOWN = "TRENDING_DOWN"
    SIDEWAYS = "SIDEWAYS"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    LOW_VOLATILITY = "LOW_VOLATILITY"
    ABNORMAL = "ABNORMAL"


TrendRegime = Literal["TRENDING_UP", "TRENDING_DOWN", "SIDEWAYS"]
VolatilityRegime = Literal[
    "LOW_VOLATILITY", "NORMAL_VOLATILITY", "HIGH_VOLATILITY", "ABNORMAL"
]


@dataclass(slots=True, frozen=True)
class MarketRegimeSnapshot:
    primary_regime: MarketRegime
    trend_regime: TrendRegime
    volatility_regime: VolatilityRegime
    adx: float
    plus_di: float
    minus_di: float
    efficiency_ratio: float
    ma_slope_pct: float
    atr_pct: float
    realized_vol_ann: float
    vol_ratio: float
    is_favorable: bool
    confidence: float


class MarketRegimeClassifier:
    """Interpretable statistical classifier over OHLCV candles."""

    def __init__(
        self,
        *,
        adx_period: int = 14,
        er_lookback: int = 20,
        ema_period: int = 20,
        atr_period: int = 14,
        vol_short: int = 10,
        vol_long: int = 30,
        adx_trend_threshold: float = 22.0,
        er_threshold: float = 0.30,
        high_vol_ratio: float = 1.6,
        low_vol_ratio: float = 0.65,
        abnormal_vol_ratio: float = 2.5,
        shock_zscore: float = 4.0,
        extreme_bar_range_pct: float = 8.0,
        periods_per_year: float = 252.0,
    ) -> None:
        self._adx_period = adx_period
        self._er_lookback = er_lookback
        self._ema_period = ema_period
        self._atr_period = atr_period
        self._vol_short = vol_short
        self._vol_long = vol_long
        self._adx_trend_threshold = adx_trend_threshold
        self._er_threshold = er_threshold
        self._high_vol_ratio = high_vol_ratio
        self._low_vol_ratio = low_vol_ratio
        self._abnormal_vol_ratio = abnormal_vol_ratio
        self._shock_zscore = shock_zscore
        self._extreme_bar_range_pct = extreme_bar_range_pct
        self._periods_per_year = periods_per_year
        self.reset()

    def reset(self) -> None:
        self._adx = ADX(self._adx_period)
        self._er = RegimeDetector(lookback=self._er_lookback, er_threshold=self._er_threshold)
        self._ema = EMA(self._ema_period)
        self._atr = ATR(self._atr_period)
        self._rvol = RealizedVolatility(
            short_period=self._vol_short,
            long_period=self._vol_long,
            periods_per_year=self._periods_per_year,
        )
        self._prev_ema: float | None = None
        self._volumes: deque[int] = deque(maxlen=self._vol_long)
        self._last_snapshot: MarketRegimeSnapshot | None = None

    @property
    def last_snapshot(self) -> MarketRegimeSnapshot | None:
        return self._last_snapshot

    def update(self, candle: Candle) -> MarketRegimeSnapshot | None:
        adx_val = self._adx.update(candle.high, candle.low, candle.close)
        er_val = self._er.update(candle.close)
        ema_now = self._ema.update(candle.close)
        atr_val = self._atr.update(candle.high, candle.low, candle.close)
        rvol_val = self._rvol.update(candle.close)

        ma_slope_pct = 0.0
        if self._prev_ema is not None and self._prev_ema > 0:
            ma_slope_pct = (ema_now - self._prev_ema) / self._prev_ema * 100.0
        self._prev_ema = ema_now

        prior_avg_vol = (
            sum(self._volumes) / len(self._volumes) if self._volumes else 0.0
        )
        self._volumes.append(candle.volume)

        if (
            adx_val is None
            or er_val is None
            or atr_val is None
            or rvol_val is None
            or candle.close <= 0
        ):
            return None

        atr_pct = (atr_val / candle.close) * 100.0
        bar_range_pct = ((candle.high - candle.low) / candle.close) * 100.0

        # 1. Abnormal condition detection.
        is_shock_z = abs(rvol_val.last_return_zscore) >= self._shock_zscore
        is_vol_spike = rvol_val.vol_ratio >= self._abnormal_vol_ratio
        is_extreme_bar = bar_range_pct >= self._extreme_bar_range_pct
        is_liquidity_drought = prior_avg_vol > 0 and candle.volume == 0
        is_abnormal = is_shock_z or is_vol_spike or is_extreme_bar or is_liquidity_drought

        # 2. Trend regime classification.
        trending_strength = adx_val.adx >= self._adx_trend_threshold and (
            er_val.efficiency_ratio >= self._er_threshold or abs(ma_slope_pct) > 0.02
        )
        if trending_strength and adx_val.plus_di > adx_val.minus_di and ma_slope_pct >= 0:
            trend_regime: TrendRegime = "TRENDING_UP"
        elif trending_strength and adx_val.minus_di > adx_val.plus_di and ma_slope_pct <= 0:
            trend_regime = "TRENDING_DOWN"
        else:
            trend_regime = "SIDEWAYS"

        # 3. Volatility regime classification.
        if is_abnormal:
            vol_regime: VolatilityRegime = "ABNORMAL"
        elif rvol_val.vol_ratio >= self._high_vol_ratio:
            vol_regime = "HIGH_VOLATILITY"
        elif rvol_val.vol_ratio <= self._low_vol_ratio:
            vol_regime = "LOW_VOLATILITY"
        else:
            vol_regime = "NORMAL_VOLATILITY"

        # 4. Primary regime resolution.
        if is_abnormal:
            primary = MarketRegime.ABNORMAL
        elif vol_regime == "HIGH_VOLATILITY" and trend_regime == "SIDEWAYS":
            primary = MarketRegime.HIGH_VOLATILITY
        elif trend_regime == "TRENDING_UP":
            primary = MarketRegime.TRENDING_UP
        elif trend_regime == "TRENDING_DOWN":
            primary = MarketRegime.TRENDING_DOWN
        elif vol_regime == "LOW_VOLATILITY":
            primary = MarketRegime.LOW_VOLATILITY
        else:
            primary = MarketRegime.SIDEWAYS

        # 5. Interpretable confidence in [0.0, 1.0].
        if is_abnormal:
            confidence = min(1.0, max(0.5, abs(rvol_val.last_return_zscore) / 6.0))
        elif primary in {MarketRegime.TRENDING_UP, MarketRegime.TRENDING_DOWN}:
            adx_score = min(1.0, adx_val.adx / 40.0)
            confidence = min(1.0, 0.5 * adx_score + 0.5 * er_val.efficiency_ratio)
        elif primary is MarketRegime.HIGH_VOLATILITY:
            confidence = min(1.0, rvol_val.vol_ratio / (self._high_vol_ratio * 1.5))
        elif primary is MarketRegime.LOW_VOLATILITY:
            confidence = min(1.0, max(0.2, 1.0 - rvol_val.vol_ratio))
        else:
            confidence = min(1.0, max(0.2, 1.0 - er_val.efficiency_ratio))

        snap = MarketRegimeSnapshot(
            primary_regime=primary,
            trend_regime=trend_regime,
            volatility_regime=vol_regime,
            adx=adx_val.adx,
            plus_di=adx_val.plus_di,
            minus_di=adx_val.minus_di,
            efficiency_ratio=er_val.efficiency_ratio,
            ma_slope_pct=ma_slope_pct,
            atr_pct=atr_pct,
            realized_vol_ann=rvol_val.short_vol,
            vol_ratio=rvol_val.vol_ratio,
            is_favorable=not is_abnormal,
            confidence=confidence,
        )
        self._last_snapshot = snap
        return snap
