"""Tests for streaming indicators."""

from __future__ import annotations

import pytest

from strategies.indicators import (
    ADX,
    ATR,
    EMA,
    RSI,
    SMA,
    DonchianChannel,
    RealizedVolatility,
    RollingStats,
    SessionVWAP,
)


def test_ema_converges_toward_constant_series() -> None:
    ema = EMA(period=5)
    for _ in range(50):
        ema.update(100.0)
    assert ema.value == pytest.approx(100.0, abs=1e-6)


def test_sma_rolling_window() -> None:
    sma = SMA(period=3)
    assert sma.update(10.0) is None
    assert sma.update(20.0) is None
    assert sma.update(30.0) == pytest.approx(20.0)
    assert sma.update(40.0) == pytest.approx(30.0)


def test_rsi_all_gains_approaches_100() -> None:
    rsi = RSI(period=14)
    value = None
    for p in range(1, 40):
        value = rsi.update(float(p))
    assert value is not None
    assert value > 95.0


def test_rsi_flat_prices_is_neutral_50() -> None:
    rsi = RSI(period=5)
    value = None
    for _ in range(10):
        value = rsi.update(100.0)
    assert value == pytest.approx(50.0)


def test_atr_positive_for_ranging_series() -> None:
    atr = ATR(period=3)
    value = None
    for i in range(10):
        value = atr.update(high=10 + i, low=8 + i, close=9 + i)
    assert value is not None
    assert value > 0


def test_session_vwap_between_low_and_high() -> None:
    vwap = SessionVWAP()
    vwap.update(high=101, low=99, close=100, volume=10)
    vwap.update(high=103, low=101, close=102, volume=20)
    assert vwap.value is not None
    assert 99 <= vwap.value <= 103


def test_adx_direction_in_uptrend_vs_downtrend() -> None:
    adx_up = ADX(period=5)
    val_up = None
    for i in range(25):
        p = 100.0 + i * 1.5
        val_up = adx_up.update(p + 0.5, p - 0.5, p + 0.2)
    assert val_up is not None
    assert val_up.plus_di > val_up.minus_di
    assert val_up.adx > 25.0

    adx_dn = ADX(period=5)
    val_dn = None
    for i in range(25):
        p = 200.0 - i * 1.5
        val_dn = adx_dn.update(p + 0.5, p - 0.5, p - 0.2)
    assert val_dn is not None
    assert val_dn.minus_di > val_dn.plus_di
    assert val_dn.adx > 25.0


def test_donchian_channel_is_strictly_causal() -> None:
    dc = DonchianChannel(period=3)
    assert dc.update(102.0, 98.0) is None
    assert dc.update(104.0, 99.0) is None
    assert dc.update(103.0, 100.0) is None
    # On bar 4 (high=115), prior 3-bar channel must NOT include 115!
    prior = dc.update(115.0, 101.0)
    assert prior is not None
    assert prior.upper == pytest.approx(104.0)
    assert prior.lower == pytest.approx(98.0)


def test_rolling_stats_and_realized_vol() -> None:
    rs = RollingStats(period=4)
    for v in [10.0, 10.0, 10.0]:
        assert rs.update(v) is None
    res = rs.update(14.0)
    assert res is not None
    mean, std, z = res
    assert mean == pytest.approx(11.0)
    assert std > 0
    assert z > 1.0

    rv = RealizedVolatility(short_period=3, long_period=6, periods_per_year=252.0)
    snap = None
    for p in [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0]:
        snap = rv.update(p)
    assert snap is not None
    assert snap.short_vol >= 0.0
    assert snap.long_vol >= 0.0
