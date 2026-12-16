"""Tests for Phase 2 single-symbol strategy candidates."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.marketdata.models import Candle, Interval
from strategies.base import SignalType
from strategies.donchian_breakout import DonchianBreakoutStrategy
from strategies.ema_trend_following import EmaTrendFollowingStrategy
from strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from strategies.volume_volatility_breakout import VolumeVolatilityBreakoutStrategy


def _make_candles(
    rows: list[tuple[float, float, float, float, int]],
) -> list[Candle]:
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    return [
        Candle(
            instrument_token="TEST",
            interval=Interval.FIVE_MINUTE,
            open=o,
            high=h,
            low=lo,
            close=c,
            volume=v,
            start_time=base + timedelta(minutes=5 * i),
        )
        for i, (o, h, lo, c, v) in enumerate(rows)
    ]


def test_rsi_mean_reversion_enters_on_pullback_in_uptrend_and_exits() -> None:
    strat = RsiMeanReversionStrategy(
        rsi_period=5, oversold=40.0, exit_rsi=55.0, trend_ema_period=20, exit_sma_period=6
    )
    # 30 bars upward establishes EMA(20) ~180; a pullback to 192 dips RSI(5)=32.5 <= 40
    # while staying above EMA(20), followed by an uptick bounce to 195 (< exit_sma) and exit.
    up = [100.0 + i * 4.0 for i in range(30)]
    pullback_bounce = [210.0, 202.0, 196.0, 192.0, 195.0, 206.0, 215.0, 224.0]
    prices = up + pullback_bounce
    candles = _make_candles([(p, p + 0.5, p - 0.5, p, 1000) for p in prices])
    sigs = [strat.on_candle(c).type for c in candles]
    assert SignalType.ENTER_LONG in sigs
    idx = sigs.index(SignalType.ENTER_LONG)
    assert SignalType.EXIT_LONG in sigs[idx:]

    # Stop-out resync keeps _await_reset until RSI recovers above oversold + 5.
    strat.on_position_closed(was_rejected=False)
    assert strat._in_position is False


def test_donchian_breakout_enters_and_exits() -> None:
    strat = DonchianBreakoutStrategy(entry_period=5, exit_period=3)
    # 6 range bars between 99..101, then breakout to 105, then breakdown to 95.
    rows = [(100, 101, 99, 100, 1000) for _ in range(6)]
    rows.append((100, 106, 100, 105, 2000))  # breakout above 101
    rows.append((105, 106, 103, 104, 1500))
    rows.append((104, 104, 94, 95, 2000))    # breakdown below 3-bar low (99)
    sigs = [strat.on_candle(c).type for c in _make_candles(rows)]
    assert SignalType.ENTER_LONG in sigs
    idx = sigs.index(SignalType.ENTER_LONG)
    assert SignalType.EXIT_LONG in sigs[idx:]


def test_ema_trend_following_gates_by_adx_and_exits_on_flip() -> None:
    strat = EmaTrendFollowingStrategy(fast=3, slow=8, adx_period=4, min_adx=15.0)
    prices = (
        [100.0] * 6
        + [100 + i * 1.5 for i in range(1, 20)]
        + [128 - i * 2.0 for i in range(1, 15)]
    )
    candles = _make_candles([(p, p + 0.6, p - 0.6, p, 1000) for p in prices])
    sigs = [strat.on_candle(c).type for c in candles]
    assert SignalType.ENTER_LONG in sigs
    idx = sigs.index(SignalType.ENTER_LONG)
    assert SignalType.EXIT_LONG in sigs[idx:]


def test_volume_volatility_breakout_requires_volume_and_range_surge() -> None:
    strat = VolumeVolatilityBreakoutStrategy(
        lookback=5, volume_multiple=1.5, range_atr_multiple=1.2, atr_period=4, exit_ema_period=3
    )
    # 6 quiet bars with range=1.0 and vol=1000.
    rows = [(100.0, 100.5, 99.5, 100.0, 1000) for _ in range(6)]
    # Low-volume breakout must NOT enter.
    rows.append((100.0, 102.0, 99.8, 101.5, 800))
    # Pull back inside range, then high-volume wide-range bullish breakout.
    rows.append((100.5, 101.0, 99.5, 100.0, 1000))
    rows.append((100.0, 105.0, 99.8, 104.5, 3000))
    # Collapse below exit EMA.
    rows.append((103.0, 103.5, 97.0, 97.5, 2000))
    sigs = [strat.on_candle(c).type for c in _make_candles(rows)]
    assert SignalType.ENTER_LONG in sigs
    idx = sigs.index(SignalType.ENTER_LONG)
    assert idx == 8  # strictly the high-volume surge bar
    assert SignalType.EXIT_LONG in sigs[idx:]


def test_strategy_validation_errors() -> None:
    with pytest.raises(ValueError):
        RsiMeanReversionStrategy(oversold=60.0, exit_rsi=50.0)
    with pytest.raises(ValueError):
        DonchianBreakoutStrategy(entry_period=10, exit_period=20)
    with pytest.raises(ValueError):
        EmaTrendFollowingStrategy(fast=10, slow=5)
    with pytest.raises(ValueError):
        VolumeVolatilityBreakoutStrategy(lookback=1)
