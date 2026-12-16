"""Tests for the portfolio manager, partial exits, cost reconciliation, and serialization."""

from __future__ import annotations

import pytest

from backend.engine.portfolio import OpenPosition, Portfolio


def test_open_and_close_updates_cash_and_pnl() -> None:
    pf = Portfolio.new(10_000)
    pf.open(OpenPosition("T", quantity=10, entry_price=100, stop_price=95), cost=5.0)
    assert pf.cash == 10_000 - 1_000 - 5.0
    assert pf.has_position("T")
    assert pf.reconcile({"T": 105.0}).is_reconciled

    pnl = pf.close("T", exit_price=110, cost=7.0)
    # Gross = (110 - 100) * 10 = 100; net = 100 - 5 - 7 = 88.
    assert pnl == pytest.approx(88.0)
    assert pf.realized_pnl == pytest.approx(88.0)
    assert not pf.has_position("T")
    assert pf.cash == pytest.approx(10_088.0)
    assert pf.reconcile().is_reconciled


def test_duplicate_open_raises() -> None:
    pf = Portfolio.new(10_000)
    pf.open(OpenPosition("T", quantity=5, entry_price=100, stop_price=95), cost=0.0)
    with pytest.raises(ValueError, match="already open"):
        pf.open(OpenPosition("T", quantity=5, entry_price=105, stop_price=95), cost=0.0)


def test_scale_in_and_partial_close_reconcile() -> None:
    pf = Portfolio.new(10_000)
    pf.add_to_position("T", 10, 100.0, cost=2.0, stop_price=95.0)
    pf.add_to_position("T", 10, 120.0, cost=2.0, stop_price=105.0)
    pos = pf.positions["T"]
    assert pos.quantity == 20
    assert pos.entry_price == pytest.approx(110.0)
    assert pos.entry_cost == pytest.approx(4.0)
    assert pos.stop_price == pytest.approx(105.0)

    pnl1 = pf.close_partial("T", 10, 130.0, cost=3.0)
    # Gross = (130 - 110) * 10 = 200; allocated entry cost = 2.0; exit cost = 3.0 -> 195.0
    assert pnl1 == pytest.approx(195.0)
    assert pf.positions["T"].quantity == 10
    assert pf.positions["T"].entry_cost == pytest.approx(2.0)
    assert pf.reconcile({"T": 125.0}).is_reconciled

    pnl2 = pf.close("T", 115.0, cost=3.0)
    assert pnl2 == pytest.approx(45.0)
    assert pf.reconcile().is_reconciled


def test_roundtrip_serialization_and_legacy_compat() -> None:
    pf = Portfolio.new(10_000)
    pf.open(OpenPosition("T", quantity=5, entry_price=200, stop_price=190), cost=4.0)
    restored = Portfolio.from_dict(pf.to_dict())
    assert restored.cash == pf.cash
    assert restored.positions["T"].quantity == 5
    assert restored.positions["T"].stop_price == 190
    assert restored.positions["T"].entry_cost == 4.0

    # Legacy dict without entry_cost still loads cleanly.
    legacy = {
        "starting_cash": 10_000.0,
        "cash": 9_000.0,
        "realized_pnl": 0.0,
        "positions": {
            "T": {
                "instrument_token": "T",
                "quantity": 10,
                "entry_price": 100.0,
                "stop_price": 95.0,
            }
        },
    }
    legacy_pf = Portfolio.from_dict(legacy)
    assert legacy_pf.positions["T"].entry_cost == 0.0
