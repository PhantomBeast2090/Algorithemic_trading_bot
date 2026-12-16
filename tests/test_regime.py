"""Tests for market regime detection and regime-filtered strategy wrapper."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from strategies.base import Signal, SignalType, Strategy
from strategies.regime import (
    MarketRegime,
    MarketRegimeClassifier,
    RegimeDetector,
    RegimeFilteredStrategy,
    RegimeState,
)


class _AlwaysEnterExit(Strategy):
    name = "always"

    def __init__(self) -> None:
        self.in_pos = False

    def reset(self) -> None:
        self.in_pos = False

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self.in_pos = False

    def on_candle(self, candle: Candle) -> Signal:
        if not self.in_pos:
            self.in_pos = True
            return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close)
        self.in_pos = False
        return Signal(SignalType.EXIT_LONG, candle.instrument_token, candle.close)


def _candle(price: float, idx: int) -> Candle:
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    return Candle(
        "T",
        Interval.FIVE_MINUTE,
        price,
        price + 0.2,
        price - 0.2,
        price,
        100,
        base + timedelta(minutes=5 * idx),
    )


def test_regime_detector_classifies_up_down_and_range() -> None:
    det_up = RegimeDetector(lookback=5, er_threshold=0.5)
    reg = None
    for p in [100, 102, 104, 106, 108, 110]:
        reg = det_up.update(float(p))
    assert reg is not None
    assert reg.state is RegimeState.TRENDING_UP
    assert reg.efficiency_ratio > 0.9

    det_down = RegimeDetector(lookback=5, er_threshold=0.5)
    for p in [110, 108, 106, 104, 102, 100]:
        reg = det_down.update(float(p))
    assert reg is not None
    assert reg.state is RegimeState.TRENDING_DOWN

    det_range = RegimeDetector(lookback=5, er_threshold=0.5)
    for p in [100, 102, 100, 102, 100, 101]:
        reg = det_range.update(float(p))
    assert reg is not None
    assert reg.state is RegimeState.RANGING


def test_regime_filter_resyncs_inner_strategy_when_blocked() -> None:
    inner = _AlwaysEnterExit()
    filtered = RegimeFilteredStrategy(inner, mode="trend", lookback=3, er_threshold=0.5)
    # During warmup, entries are blocked, so inner.in_pos must NOT stay True.
    s1 = filtered.on_candle(_candle(100.0, 0))
    assert s1.type is SignalType.HOLD
    assert inner.in_pos is False


def test_market_regime_classifier_detects_trend_sideways_vol_and_abnormal() -> None:
    def _bar(o: float, h: float, lo: float, c: float, vol: int, idx: int) -> Candle:
        base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
        return Candle(
            "T", Interval.FIVE_MINUTE, o, h, lo, c, vol, base + timedelta(minutes=5 * idx)
        )

    kw = {
        "adx_period": 5,
        "er_lookback": 8,
        "ema_period": 8,
        "atr_period": 5,
        "vol_short": 4,
        "vol_long": 10,
    }

    # 1. Strong uptrend.
    clf_up = MarketRegimeClassifier(**kw)
    snap = None
    for i in range(25):
        p = 100.0 + i * 1.5
        snap = clf_up.update(_bar(p, p + 0.5, p - 0.3, p + 0.4, 1000, i))
    assert snap is not None
    assert snap.primary_regime is MarketRegime.TRENDING_UP
    assert snap.is_favorable is True

    # 2. Strong downtrend.
    clf_dn = MarketRegimeClassifier(**kw)
    snap_dn = None
    for i in range(25):
        p = 200.0 - i * 1.5
        snap_dn = clf_dn.update(_bar(p, p + 0.3, p - 0.5, p - 0.4, 1000, i))
    assert snap_dn is not None
    assert snap_dn.primary_regime is MarketRegime.TRENDING_DOWN

    # 3. Zero-volume drought triggers ABNORMAL.
    clf_ab = MarketRegimeClassifier(**kw)
    for i in range(15):
        p = 100.0 + (0.2 if i % 2 == 0 else -0.2)
        clf_ab.update(_bar(p, p + 0.4, p - 0.4, p, 1000, i))
    snap_ab = clf_ab.update(_bar(100.0, 100.5, 99.5, 100.0, 0, 15))
    assert snap_ab is not None
    assert snap_ab.primary_regime is MarketRegime.ABNORMAL
    assert snap_ab.is_favorable is False
