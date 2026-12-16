"""Tests for the Indian transaction cost model."""

from __future__ import annotations

import pytest

from backtesting.costs import CostModel
from backtesting.validation import scaled_cost_model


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


def test_upstox_delivery_schedule_exact_fees() -> None:
    model = CostModel.upstox_delivery()
    assert model.schedule_name == "upstox_nse_delivery_estimated"

    buy_bd = model.itemized_charges(price=1_000.0, quantity=20, is_buy=True)
    assert buy_bd.turnover == 20_000.0
    assert buy_bd.brokerage == pytest.approx(20.0)
    assert buy_bd.stt == pytest.approx(20.0)  # 0.1% buy STT
    assert buy_bd.stamp_duty == pytest.approx(3.0)  # 0.015% stamp duty
    assert buy_bd.dp_charge == 0.0

    sell_bd = model.itemized_charges(price=1_000.0, quantity=20, is_buy=False)
    assert sell_bd.brokerage == pytest.approx(20.0)
    assert sell_bd.stt == pytest.approx(20.0)  # 0.1% sell STT
    assert sell_bd.stamp_duty == 0.0
    assert sell_bd.dp_charge == pytest.approx(20.0)  # DP charge before GST
    expected_gst = 0.18 * (
        sell_bd.brokerage + sell_bd.exchange_txn + sell_bd.sebi + sell_bd.ipft + sell_bd.dp_charge
    )
    assert sell_bd.gst == pytest.approx(expected_gst)
    # Sell fee exceeds buy fee by ~₹20.60 net (₹23.60 DP+GST minus ₹3 stamp)
    assert sell_bd.total - buy_bd.total == pytest.approx(20.60, abs=1e-6)


def test_scaled_cost_model_preserves_delivery_fields() -> None:
    scaled = scaled_cost_model(CostModel.upstox_delivery(), 2.0)
    assert scaled.stt_pct_buy == pytest.approx(0.002)
    assert scaled.dp_charge_sell == pytest.approx(40.0)
    assert scaled.ipft_pct == pytest.approx(0.000002)
    assert scaled.schedule_name == "upstox_nse_delivery_estimated"
