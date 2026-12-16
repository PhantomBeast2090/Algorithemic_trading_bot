"""Tests for the idempotent lifecycle OrderManager."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend.engine.order_manager import OrderManager, OrderManagerConfig
from broker.errors import OrderAmbiguousError, OrderError, RateLimitError
from broker.models import (
    Funds,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    ProductType,
    Quote,
)


class _LifecycleBroker:
    def __init__(self) -> None:
        self.requests: list[OrderRequest] = []
        self.orders_by_id: dict[str, Order] = {}
        self.poll_scripts: dict[str, list[Order]] = {}
        self.place_failures: list[Exception] = []
        self.cancelled_ids: list[str] = []

    def place_order(self, request: OrderRequest) -> Order:
        self.requests.append(request)
        if self.place_failures:
            exc = self.place_failures.pop(0)
            raise exc
        oid = f"BRK-{len(self.requests)}"
        initial = Order(
            order_id=oid,
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=0,
            status=OrderStatus.PENDING,
            average_price=0.0,
            order_type=request.order_type,
            product=request.product,
            tag=request.client_order_id or request.tag,
            client_order_id=request.client_order_id,
        )
        self.orders_by_id[oid] = initial
        return initial

    def get_order(self, order_id: str) -> Order:
        script = self.poll_scripts.get(order_id)
        if script:
            nxt = script.pop(0)
            self.orders_by_id[order_id] = nxt
            return nxt
        return self.orders_by_id[order_id]

    def get_orders(self) -> list[Order]:
        return list(self.orders_by_id.values())

    def cancel_order(self, order_id: str) -> Order:
        self.cancelled_ids.append(order_id)
        cur = self.orders_by_id[order_id]
        cancelled = Order(
            order_id=cur.order_id,
            instrument_token=cur.instrument_token,
            side=cur.side,
            quantity=cur.quantity,
            filled_quantity=cur.filled_quantity,
            status=OrderStatus.CANCELLED,
            average_price=cur.average_price,
            order_type=cur.order_type,
            product=cur.product,
            tag=cur.tag,
            client_order_id=cur.client_order_id,
        )
        self.orders_by_id[order_id] = cancelled
        return cancelled

    def modify_order(self, order_id: str, **kwargs: object) -> Order:  # pragma: no cover
        return self.orders_by_id[order_id]

    def get_positions(self) -> list[Position]:  # pragma: no cover
        return []

    def get_funds(self) -> Funds:  # pragma: no cover
        return Funds(100_000.0, 0.0)

    def get_quote(self, instrument_token: str) -> Quote:  # pragma: no cover
        return Quote(instrument_token, 100.0, 1, datetime.now(UTC))

    def get_quotes(self, instrument_tokens: list[str]) -> list[Quote]:  # pragma: no cover
        return []


def test_idempotency_and_journal_restart_recovery(tmp_path: Path) -> None:
    journal = tmp_path / "journal.json"
    broker = _LifecycleBroker()
    broker.poll_scripts["BRK-1"] = [
        Order(
            order_id="BRK-1",
            instrument_token="T1",
            side=OrderSide.BUY,
            quantity=10,
            filled_quantity=10,
            status=OrderStatus.COMPLETE,
            average_price=105.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )
    ]

    om1 = OrderManager(broker, config=OrderManagerConfig(journal_path=journal))
    m1 = om1.submit_order("T1", 10, OrderSide.BUY, idempotency_key="buy:T1:09:15")
    assert m1.status is OrderStatus.COMPLETE
    assert m1.filled_quantity == 10
    assert m1.client_order_id.startswith("ups-")
    assert len(broker.requests) == 1

    # Replay same idempotency_key -> zero additional broker calls.
    m_replay = om1.submit_order("T1", 10, OrderSide.BUY, idempotency_key="buy:T1:09:15")
    assert m_replay.client_order_id == m1.client_order_id
    assert len(broker.requests) == 1

    # New OrderManager after crash/restart loads journal and still deduplicates.
    om2 = OrderManager(broker, config=OrderManagerConfig(journal_path=journal))
    m_restored = om2.submit_order("T1", 10, OrderSide.BUY, idempotency_key="buy:T1:09:15")
    assert m_restored.client_order_id == m1.client_order_id
    assert len(broker.requests) == 1
    assert om2.net_filled_positions() == {"T1": 10}


def test_partial_fill_lifecycle_and_timeout_cancel() -> None:
    broker = _LifecycleBroker()
    broker.poll_scripts["BRK-1"] = [
        Order(
            order_id="BRK-1",
            instrument_token="T1",
            side=OrderSide.BUY,
            quantity=10,
            filled_quantity=0,
            status=OrderStatus.OPEN,
            average_price=0.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        ),
        Order(
            order_id="BRK-1",
            instrument_token="T1",
            side=OrderSide.BUY,
            quantity=10,
            filled_quantity=4,
            status=OrderStatus.OPEN,
            average_price=100.5,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        ),
    ]
    events: list[str] = []
    om = OrderManager(
        broker,
        config=OrderManagerConfig(poll_attempts=2, cancel_unfilled_after_polls=True),
        event_handler=lambda e, _d: events.append(e),
    )
    managed = om.submit_order("T1", 10, OrderSide.BUY)
    assert managed.status is OrderStatus.CANCELLED
    assert managed.filled_quantity == 4
    assert managed.remaining_quantity == 6
    assert broker.cancelled_ids == ["BRK-1"]
    assert "order_partial_fill" in events
    assert "order_cancelled" in events


def test_rejected_order_and_rate_limit_retry() -> None:
    broker = _LifecycleBroker()
    broker.place_failures = [OrderError("RMS insufficient margin")]
    om = OrderManager(broker, config=OrderManagerConfig(max_submit_retries=2))
    rej = om.submit_order("T1", 5, OrderSide.BUY)
    assert rej.status is OrderStatus.REJECTED
    assert rej.filled_quantity == 0
    assert "RMS" in rej.status_message

    # Rate limit on first attempt succeeds on retry.
    broker2 = _LifecycleBroker()
    broker2.place_failures = [RateLimitError("429")]
    broker2.poll_scripts["BRK-2"] = [
        Order(
            order_id="BRK-2",
            instrument_token="T1",
            side=OrderSide.BUY,
            quantity=5,
            filled_quantity=5,
            status=OrderStatus.COMPLETE,
            average_price=101.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )
    ]
    om2 = OrderManager(broker2, config=OrderManagerConfig(max_submit_retries=2))
    ok = om2.submit_order("T1", 5, OrderSide.BUY)
    assert ok.status is OrderStatus.COMPLETE
    assert ok.attempts == 2
    assert len(broker2.requests) == 2


def test_ambiguous_error_never_blind_retries_and_recovers_if_present() -> None:
    broker = _LifecycleBroker()
    broker.place_failures = [OrderAmbiguousError("read timeout")]
    om = OrderManager(broker, config=OrderManagerConfig(max_submit_retries=3))
    with pytest.raises(OrderAmbiguousError):
        om.submit_order("T1", 5, OrderSide.BUY)
    # Never retries ambiguous POST /order/place!
    assert len(broker.requests) == 1
    assert om.order_history()[0].status is OrderStatus.UNKNOWN

    # If the broker order actually landed and is visible via get_orders(), recover it.
    class _RecoverableBroker(_LifecycleBroker):
        def place_order(self, request: OrderRequest) -> Order:
            self.requests.append(request)
            self.orders_by_id["BRK-RECOVERED"] = Order(
                order_id="BRK-RECOVERED",
                instrument_token=request.instrument_token,
                side=request.side,
                quantity=request.quantity,
                filled_quantity=request.quantity,
                status=OrderStatus.COMPLETE,
                average_price=110.0,
                order_type=request.order_type,
                product=request.product,
                tag=request.client_order_id,
                client_order_id=request.client_order_id,
            )
            raise OrderAmbiguousError("response socket dropped after exchange ack")

    rec_broker = _RecoverableBroker()
    om_rec = OrderManager(rec_broker, config=OrderManagerConfig(max_submit_retries=3))
    recovered = om_rec.submit_order("T1", 5, OrderSide.BUY)
    assert recovered.status is OrderStatus.COMPLETE
    assert recovered.broker_order_id == "BRK-RECOVERED"
    assert len(rec_broker.requests) == 1


def test_order_book_reconciliation_detects_drift() -> None:
    broker = _LifecycleBroker()
    broker.poll_scripts["BRK-1"] = [
        Order(
            order_id="BRK-1",
            instrument_token="T1",
            side=OrderSide.BUY,
            quantity=5,
            filled_quantity=5,
            status=OrderStatus.COMPLETE,
            average_price=100.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )
    ]
    om = OrderManager(broker)
    om.submit_order("T1", 5, OrderSide.BUY)
    assert om.reconcile_with_broker_orders() == []

    # Mutate broker side + inject untracked broker order.
    broker.orders_by_id["BRK-1"].filled_quantity = 3
    broker.orders_by_id["BRK-ROGUE"] = Order(
        order_id="BRK-ROGUE",
        instrument_token="T2",
        side=OrderSide.BUY,
        quantity=10,
        filled_quantity=10,
        status=OrderStatus.COMPLETE,
        average_price=50.0,
        order_type=OrderType.MARKET,
        product=ProductType.INTRADAY,
    )
    discrepancies = om.reconcile_with_broker_orders()
    kinds = {d.kind for d in discrepancies}
    assert kinds == {"order_state_mismatch", "untracked_broker_order"}
