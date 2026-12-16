"""Tests for position sizing algorithms."""

from __future__ import annotations

import pytest

from risk.sizing import (
    atr_stop_price,
    fixed_fractional_quantity,
    fractional_kelly_fraction,
)


def test_fixed_fractional_basic() -> None:
    # 1% of 10,000 = 100 risk budget; per-share risk = 5 -> 20 shares.
    qty = fixed_fractional_quantity(
        equity=10_000, risk_per_trade_pct=1.0, entry_price=100, stop_price=95
    )
    assert qty == 20


def test_fixed_fractional_zero_when_no_stop_distance() -> None:
    qty = fixed_fractional_quantity(
        equity=10_000, risk_per_trade_pct=1.0, entry_price=100, stop_price=100
    )
    assert qty == 0


def test_atr_stop_long_and_short() -> None:
    assert atr_stop_price(entry_price=100, atr=2, atr_multiple=2, is_long=True) == 96
    assert atr_stop_price(entry_price=100, atr=2, atr_multiple=2, is_long=False) == 104


def test_kelly_positive_edge() -> None:
    # W=0.6, R=2 -> full kelly = 0.6 - 0.4/2 = 0.4; half kelly = 0.2.
    f = fractional_kelly_fraction(win_rate=0.6, win_loss_ratio=2.0, kelly_fraction=0.5)
    assert f == pytest.approx(0.2)


def test_kelly_no_edge_returns_zero() -> None:
    f = fractional_kelly_fraction(win_rate=0.3, win_loss_ratio=1.0)
    assert f == 0.0
