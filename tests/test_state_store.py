"""Tests for engine state persistence / recovery."""

from __future__ import annotations

from pathlib import Path

from backend.engine.portfolio import OpenPosition, Portfolio
from backend.engine.state_store import StateStore


def test_save_and_restore(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    assert store.load() is None

    pf = Portfolio.new(10_000)
    pf.open(OpenPosition("T", quantity=3, entry_price=150, stop_price=145), cost=0.0)
    store.save(pf)

    restored = store.load()
    assert restored is not None
    assert restored.positions["T"].quantity == 3
    assert restored.cash == pf.cash

    store.clear()
    assert store.load() is None
