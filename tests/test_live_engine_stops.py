"""Tests for tick-level stop-loss enforcement in the live engine."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.portfolio import OpenPosition, Portfolio
from backend.engine.state_store import StateStore
from backend.marketdata.models import Interval
from broker.models import Order, OrderRequest, OrderSide, OrderStatus, OrderType, ProductType
from risk.manager import RiskManager
from strategies.base import Signal, SignalType, Strategy


class _FakeBroker:
    def __init__(self) -> None:
        self.placed: list[OrderRequest] = []

    def place_order(self, request: OrderRequest) -> Order:
        self.placed.append(request)
        return Order(
            order_id=f"OID{len(self.placed)}",
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            status=OrderStatus.COMPLETE,
            average_price=100.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )

    def cancel_order(self, order_id: str) -> Order: ...  # pragma: no cover
    def modify_order(self, order_id: str, **kwargs: object) -> Order: ...  # pragma: no cover
    def get_order(self, order_id: str) -> Order: ...  # pragma: no cover
    def get_positions(self) -> list: ...  # pragma: no cover
    def get_funds(self): ...  # pragma: no cover
    def get_quote(self, instrument_token: str): ...  # pragma: no cover


class _HoldStrategy(Strategy):
    name = "hold"

    def reset(self) -> None: ...

    def on_candle(self, candle) -> Signal:
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)


def _engine_with_position(tmp_path: Path, *, stop: float) -> tuple[LiveTradingEngine, _FakeBroker]:
    state_path = tmp_path / "state.json"
    pf = Portfolio.new(100_000)
    pf.open(OpenPosition("T", quantity=10, entry_price=100.0, stop_price=stop), cost=0.0)
    StateStore(state_path).save(pf)

    broker = _FakeBroker()
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_HoldStrategy(),
        risk=RiskManager(starting_equity=100_000),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(state_path),
    )
    return engine, broker


def test_tick_below_stop_exits(tmp_path: Path) -> None:
    engine, broker = _engine_with_position(tmp_path, stop=95.0)
    assert engine.portfolio.has_position("T")

    engine.on_tick("T", 94.5, 100, datetime(2026, 7, 11, 9, 20, tzinfo=UTC))

    assert not engine.portfolio.has_position("T")
    assert [r.side for r in broker.placed] == [OrderSide.SELL]


def test_tick_above_stop_holds(tmp_path: Path) -> None:
    engine, broker = _engine_with_position(tmp_path, stop=95.0)

    engine.on_tick("T", 96.0, 100, datetime(2026, 7, 11, 9, 20, tzinfo=UTC))

    assert engine.portfolio.has_position("T")
    assert broker.placed == []


def test_tick_at_stop_exits(tmp_path: Path) -> None:
    engine, broker = _engine_with_position(tmp_path, stop=95.0)

    engine.on_tick("T", 95.0, 100, datetime(2026, 7, 11, 9, 20, tzinfo=UTC))

    assert not engine.portfolio.has_position("T")
    assert len(broker.placed) == 1


def test_stopout_frees_token_for_reentry(tmp_path: Path) -> None:
    # After a stop-out the position is gone, so the entry guard no longer blocks
    # a future strategy ENTER on the same token.
    engine, _ = _engine_with_position(tmp_path, stop=95.0)
    engine.on_tick("T", 94.0, 100, datetime(2026, 7, 11, 9, 20, tzinfo=UTC))
    assert not engine.portfolio.has_position("T")
