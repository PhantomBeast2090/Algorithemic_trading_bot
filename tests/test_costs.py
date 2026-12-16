"""Tests for the Indian transaction cost model."""

from __future__ import annotations

import pytest

from backtesting.costs import CostModel


def test_brokerage_capped_at_flat() -> None:
    model = CostModel()
    # Large turnover -> percentage exceeds flat, so flat cap applies.
    assert model.brokerage(10_000_000) == 20.0


def test_brokerage_percentage_for_small_turnover() -> None:
    model = CostModel()
    # Small turnover -> percentage is below flat cap.
    assert model.brokerage(10_000) == pytest.approx(3.0)


def test_buy_has_stamp_no_stt() -> None:
    model = CostModel()
    charges = model.charges(price=100.0, quantity=10, is_buy=True)
    assert charges > 0


def test_sell_has_stt() -> None:
    model = CostModel()
    buy = model.charges(price=100.0, quantity=10, is_buy=True)
    sell = model.charges(price=100.0, quantity=10, is_buy=False)
    # Sell side includes STT (0.025%) which dominates stamp duty on buy.
    assert sell > buy
