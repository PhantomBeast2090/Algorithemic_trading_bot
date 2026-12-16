"""Tests for PositionReconciler against order ledger and broker API."""

from __future__ import annotations

from datetime import UTC, datetime

from backend.engine.order_manager import OrderManager
from backend.engine.portfolio import OpenPosition, Portfolio
from backend.engine.reconciler import PositionReconciler
from broker.models import (
    Funds,
    Order,
    OrderRequest,
    OrderStatus,
    Position,
    ProductType,
    Quote,
)
from risk.kill_switch import KillSwitch


class _FakeReconcileBroker:
    def __init__(self) -> None:
        self.orders: list[Order] = []
        self.positions: list[Position] = []

    def place_order(self, request: OrderRequest) -> Order:
        o = Order(
            order_id=f"O-{len(self.orders) + 1}",
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            status=OrderStatus.COMPLETE,
            average_price=100.0,
            order_type=request.order_type,
            product=request.product,
            tag=request.client_order_id,
            client_order_id=request.client_order_id,
        )
        self.orders.append(o)
        return o

    def get_order(self, order_id: str) -> Order:
        return next(o for o in self.orders if o.order_id == order_id)

    def get_orders(self) -> list[Order]:
        return list(self.orders)

    def get_positions(self) -> list[Position]:
        return list(self.positions)

    def cancel_order(self, order_id: str) -> Order:  # pragma: no cover
        return self.get_order(order_id)

    def modify_order(self, order_id: str, **kwargs: object) -> Order:  # pragma: no cover
        return self.get_order(order_id)

    def get_funds(self) -> Funds:  # pragma: no cover
        return Funds(100_000.0, 0.0)

    def get_quote(self, instrument_token: str) -> Quote:  # pragma: no cover
        return Quote(instrument_token, 100.0, 1, datetime.now(UTC))

    def get_quotes(self, instrument_tokens: list[str]) -> list[Quote]:  # pragma: no cover
        return []


def test_reconcile_with_order_ledger_clean_and_drift() -> None:
    broker = _FakeReconcileBroker()
    om = OrderManager(broker)
    pf = Portfolio.new(100_000.0)

    om.buy("T1", 10)
    pf.open(OpenPosition("T1", quantity=10, entry_price=100.0, stop_price=95.0), cost=2.0)

    reconciler = PositionReconciler()
    clean = reconciler.reconcile_with_order_ledger(pf, om, {"T1": 102.0})
    assert clean.is_clean is True
    assert "CLEAN" in clean.as_text()

    # Corrupt portfolio quantity without updating ledger.
    pf.positions["T1"].quantity = 7
    drift = reconciler.reconcile_with_order_ledger(pf, om, {"T1": 102.0})
    assert drift.is_clean is False
    kinds = {d.kind for d in drift.discrepancies}
    assert "qty_mismatch" in kinds
    assert drift.accounting_report.is_reconciled is False


def test_reconcile_with_broker_mismatches_and_auto_kill_switch() -> None:
    broker = _FakeReconcileBroker()
    om = OrderManager(broker)
    ks = KillSwitch()
    reconciler = PositionReconciler(
        price_tol_pct=1.0, halt_on_drift=True, kill_switch=ks
    )

    pf = Portfolio.new(100_000.0)
    om.buy("T1", 10)
    pf.open(OpenPosition("T1", quantity=10, entry_price=100.0, stop_price=95.0))
    broker.positions = [
        Position("T1", 10, 100.0, 101.0, 10.0, ProductType.INTRADAY),
    ]
    clean = reconciler.reconcile_with_broker(pf, broker, order_manager=om)
    assert clean.is_clean is True
    assert not ks.is_engaged()

    # Introduce price mismatch > 1%, untracked broker position, and missing internal pos.
    pf.open(OpenPosition("T2", quantity=5, entry_price=50.0, stop_price=48.0))
    broker.positions = [
        Position("T1", 10, 105.0, 105.0, 50.0, ProductType.INTRADAY),
        Position("T3", 3, 200.0, 200.0, 0.0, ProductType.INTRADAY),
    ]
    drift = reconciler.reconcile_with_broker(pf, broker, order_manager=om)
    assert drift.is_clean is False
    assert {d.kind for d in drift.discrepancies} == {
        "avg_price_mismatch",
        "missing_at_broker",
        "untracked_at_broker",
    }
    assert ks.is_engaged() is True
    assert ks.status().reason == "reconciliation_drift"
    assert drift.to_dict()["is_clean"] is False
