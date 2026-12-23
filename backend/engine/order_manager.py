"""Idempotent lifecycle order manager.

Translates strategy/engine intents into broker orders via the ``Broker``
protocol with:
- Deterministic client order IDs (``ups-<12 hex>``) and persistent idempotency
  keys so retries or restarts never double-submit an intent.
- Full lifecycle tracking (``PENDING`` -> ``OPEN`` -> ``PARTIALLY_FILLED`` ->
  ``COMPLETE`` / ``REJECTED`` / ``CANCELLED`` / ``UNKNOWN``).
- Safe retry semantics: retries pre-execution rate limits (``RateLimitError``),
  never blind-retries ``OrderAmbiguousError`` (queries ``OrderBookBroker`` if
  available to recover broker state instead).
- Order journal persistence (atomic JSON write) for crash recovery & audit.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.logging_config import get_logger
from broker.base import Broker, OrderBookBroker
from broker.errors import (
    BrokerError,
    InvalidExecutionPriceError,
    OrderAmbiguousError,
    OrderError,
    RateLimitError,
)
from broker.models import (
    FillSource,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    ProductType,
)

log = get_logger("engine.order_manager")

DEFAULT_ORDER_JOURNAL_PATH = Path(".state/order_journal.json")

_TERMINAL_STATUSES = frozenset(
    {OrderStatus.COMPLETE, OrderStatus.REJECTED, OrderStatus.CANCELLED}
)
_ACTIVE_STATUSES = frozenset(
    {OrderStatus.PENDING, OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED}
)


@dataclass(slots=True, frozen=True)
class OrderEvent:
    timestamp: datetime
    status: OrderStatus
    filled_quantity: int
    average_price: float
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "status": self.status.value,
            "filled_quantity": self.filled_quantity,
            "average_price": self.average_price,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OrderEvent:
        return cls(
            timestamp=datetime.fromisoformat(str(raw["timestamp"])),
            status=OrderStatus(str(raw["status"])),
            filled_quantity=int(raw.get("filled_quantity", 0)),
            average_price=float(raw.get("average_price", 0.0)),
            message=str(raw.get("message", "")),
        )


@dataclass(slots=True)
class ManagedOrder:
    client_order_id: str
    idempotency_key: str
    instrument_token: str
    side: OrderSide
    requested_quantity: int
    filled_quantity: int
    average_price: float
    status: OrderStatus
    created_at: datetime
    updated_at: datetime
    broker_order_id: str | None = None
    order_type: OrderType = OrderType.MARKET
    product: ProductType = ProductType.INTRADAY
    reason: str = ""
    status_message: str = ""
    attempts: int = 0
    events: list[OrderEvent] = field(default_factory=list)
    fill_source: FillSource = FillSource.UNAVAILABLE
    broker_average_price: float = 0.0
    broker_status_raw: str = ""
    reference_price: float = 0.0
    estimated_slippage_pct: float = 0.0
    estimated_slippage_amount: float = 0.0
    estimated_charges: float = 0.0
    cost_schedule_name: str = ""

    @property
    def is_simulated_fill(self) -> bool:
        return self.fill_source is FillSource.SIMULATED

    @property
    def remaining_quantity(self) -> int:
        return max(0, self.requested_quantity - self.filled_quantity)

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL_STATUSES

    @property
    def is_active(self) -> bool:
        return self.status in _ACTIVE_STATUSES

    def to_order(self) -> Order:
        return Order(
            order_id=self.broker_order_id or self.client_order_id,
            instrument_token=self.instrument_token,
            side=self.side,
            quantity=self.requested_quantity,
            filled_quantity=self.filled_quantity,
            status=self.status,
            average_price=self.average_price,
            order_type=self.order_type,
            product=self.product,
            tag=self.client_order_id,
            placed_at=self.created_at,
            client_order_id=self.client_order_id,
            status_message=self.status_message,
            updated_at=self.updated_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_order_id": self.client_order_id,
            "idempotency_key": self.idempotency_key,
            "instrument_token": self.instrument_token,
            "side": self.side.value,
            "requested_quantity": self.requested_quantity,
            "filled_quantity": self.filled_quantity,
            "average_price": self.average_price,
            "status": self.status.value,
            "broker_order_id": self.broker_order_id,
            "order_type": self.order_type.value,
            "product": self.product.value,
            "reason": self.reason,
            "status_message": self.status_message,
            "attempts": self.attempts,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "fill_source": self.fill_source.value,
            "broker_average_price": self.broker_average_price,
            "broker_status_raw": self.broker_status_raw,
            "reference_price": self.reference_price,
            "estimated_slippage_pct": self.estimated_slippage_pct,
            "estimated_slippage_amount": self.estimated_slippage_amount,
            "estimated_charges": self.estimated_charges,
            "cost_schedule_name": self.cost_schedule_name,
            "is_simulated_fill": self.is_simulated_fill,
            "events": [e.to_dict() for e in self.events],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ManagedOrder:
        events_raw = raw.get("events", [])
        events = [
            OrderEvent.from_dict(e) for e in events_raw if isinstance(e, dict)
        ]
        raw_source = str(raw.get("fill_source", FillSource.UNAVAILABLE.value))
        try:
            fill_source = FillSource(raw_source)
        except ValueError:
            fill_source = FillSource.UNAVAILABLE
        return cls(
            client_order_id=str(raw["client_order_id"]),
            idempotency_key=str(raw["idempotency_key"]),
            instrument_token=str(raw["instrument_token"]),
            side=OrderSide(str(raw["side"])),
            requested_quantity=int(raw["requested_quantity"]),
            filled_quantity=int(raw.get("filled_quantity", 0)),
            average_price=float(raw.get("average_price", 0.0)),
            status=OrderStatus(str(raw["status"])),
            broker_order_id=(
                str(raw["broker_order_id"]) if raw.get("broker_order_id") else None
            ),
            order_type=OrderType(str(raw.get("order_type", OrderType.MARKET.value))),
            product=ProductType(str(raw.get("product", ProductType.INTRADAY.value))),
            reason=str(raw.get("reason", "")),
            status_message=str(raw.get("status_message", "")),
            attempts=int(raw.get("attempts", 0)),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
            updated_at=datetime.fromisoformat(str(raw["updated_at"])),
            events=events,
            fill_source=fill_source,
            broker_average_price=float(raw.get("broker_average_price", 0.0)),
            broker_status_raw=str(raw.get("broker_status_raw", "")),
            reference_price=float(raw.get("reference_price", 0.0)),
            estimated_slippage_pct=float(raw.get("estimated_slippage_pct", 0.0)),
            estimated_slippage_amount=float(raw.get("estimated_slippage_amount", 0.0)),
            estimated_charges=float(raw.get("estimated_charges", 0.0)),
            cost_schedule_name=str(raw.get("cost_schedule_name", "")),
        )


@dataclass(slots=True, frozen=True)
class OrderDiscrepancy:
    client_order_id: str
    broker_order_id: str | None
    instrument_token: str
    kind: str
    message: str


@dataclass(slots=True)
class OrderManagerConfig:
    tag: str = "upshot"
    poll_attempts: int = 3
    poll_interval_seconds: float = 0.0
    cancel_unfilled_after_polls: bool = False
    max_submit_retries: int = 2
    retry_backoff_seconds: float = 0.0
    journal_path: Path | None = None
    allow_simulated_fills: bool = False


def _default_now() -> datetime:
    return datetime.now(UTC)


class OrderManager:
    def __init__(
        self,
        broker: Broker,
        tag: str = "upshot",
        *,
        config: OrderManagerConfig | None = None,
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], datetime] | None = None,
        event_handler: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._broker = broker
        self._config = config or OrderManagerConfig(tag=tag)
        if config is not None and tag != "upshot":
            self._config.tag = tag
        self._tag = self._config.tag
        self._sleep = sleep or time.sleep
        self._now = now or _default_now
        self._event_handler = event_handler
        self._in_flight: set[str] = set()
        self._orders: dict[str, ManagedOrder] = {}
        self._by_idempotency_key: dict[str, str] = {}
        self._load_journal()

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        if self._event_handler is not None:
            self._event_handler(event, data)

    def _load_journal(self) -> None:
        path = self._config.journal_path
        if path is None or not path.exists():
            return
        try:
            payload = json.loads(path.read_text())
            raw_orders = payload.get("orders", [])
            for item in raw_orders:
                if not isinstance(item, dict):
                    continue
                mo = ManagedOrder.from_dict(item)
                self._orders[mo.client_order_id] = mo
                self._by_idempotency_key[mo.idempotency_key] = mo.client_order_id
        except Exception as exc:  # noqa: BLE001 - preserve startup with logged warning
            log.warning("order_journal_load_failed", path=str(path), error=str(exc))

    def _save_journal(self) -> None:
        path = self._config.journal_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"orders": [o.to_dict() for o in self._orders.values()]}
        tmp_path = path.with_name(f".{path.name}.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2))
        os.replace(tmp_path, path)

    def buy(
        self,
        instrument_token: str,
        quantity: int,
        *,
        idempotency_key: str | None = None,
        reason: str = "",
    ) -> Order:
        return self.submit_order(
            instrument_token,
            quantity,
            OrderSide.BUY,
            idempotency_key=idempotency_key,
            reason=reason,
        ).to_order()

    def sell(
        self,
        instrument_token: str,
        quantity: int,
        *,
        idempotency_key: str | None = None,
        reason: str = "",
    ) -> Order:
        return self.submit_order(
            instrument_token,
            quantity,
            OrderSide.SELL,
            idempotency_key=idempotency_key,
            reason=reason,
        ).to_order()

    def submit_order(
        self,
        instrument_token: str,
        quantity: int,
        side: OrderSide,
        *,
        idempotency_key: str | None = None,
        order_type: OrderType = OrderType.MARKET,
        product: ProductType = ProductType.INTRADAY,
        price: float = 0.0,
        trigger_price: float = 0.0,
        reason: str = "",
        reference_price: float = 0.0,
        simulated_slippage_pct: float = 0.0,
        estimated_charges_fn: Callable[[float, int, bool], float] | None = None,
        cost_schedule_name: str = "",
    ) -> ManagedOrder:
        if quantity <= 0:
            raise ValueError(f"Order quantity must be > 0, got {quantity}")

        if idempotency_key is not None and idempotency_key in self._by_idempotency_key:
            existing_id = self._by_idempotency_key[idempotency_key]
            existing = self._orders[existing_id]
            if existing.is_active and existing.broker_order_id:
                with contextlib.suppress(BrokerError):
                    existing = self.sync_order(existing.client_order_id)
            log.info(
                "order_idempotent_replay",
                token=instrument_token,
                side=side.value,
                client_order_id=existing.client_order_id,
                idempotency_key=idempotency_key,
            )
            self._emit(
                "order_idempotent_replay",
                {
                    "token": instrument_token,
                    "side": side.value,
                    "client_order_id": existing.client_order_id,
                    "status": existing.status.value,
                },
            )
            return existing

        inflight_key = f"{instrument_token}:{side.value}"
        if inflight_key in self._in_flight or any(
            o.instrument_token == instrument_token and o.side is side and o.is_active
            for o in self._orders.values()
        ):
            log.warning(
                "duplicate_order_suppressed",
                token=instrument_token,
                side=side.value,
            )
            raise RuntimeError(f"duplicate order suppressed for {inflight_key}")

        client_order_id = f"ups-{uuid4().hex[:12]}"
        idem_key = idempotency_key or client_order_id
        now_ts = self._now()
        managed = ManagedOrder(
            client_order_id=client_order_id,
            idempotency_key=idem_key,
            instrument_token=instrument_token,
            side=side,
            requested_quantity=quantity,
            filled_quantity=0,
            average_price=0.0,
            status=OrderStatus.PENDING,
            created_at=now_ts,
            updated_at=now_ts,
            order_type=order_type,
            product=product,
            reason=reason,
            cost_schedule_name=cost_schedule_name,
            events=[OrderEvent(now_ts, OrderStatus.PENDING, 0, 0.0, "created")],
        )
        self._orders[client_order_id] = managed
        self._by_idempotency_key[idem_key] = client_order_id
        self._save_journal()

        request = OrderRequest(
            instrument_token=instrument_token,
            side=side,
            quantity=quantity,
            order_type=order_type,
            product=product,
            price=price,
            trigger_price=trigger_price,
            tag=client_order_id,
            client_order_id=client_order_id,
        )

        self._in_flight.add(inflight_key)
        try:
            broker_order: Order | None = None
            max_tries = 1 + max(0, self._config.max_submit_retries)
            for attempt_idx in range(max_tries):
                managed.attempts = attempt_idx + 1
                try:
                    broker_order = self._broker.place_order(request)
                    break
                except RateLimitError as exc:
                    if attempt_idx + 1 >= max_tries:
                        self._mark_rejected(managed, f"rate limit exhausted: {exc}")
                        return managed
                    if self._config.retry_backoff_seconds > 0:
                        self._sleep(self._config.retry_backoff_seconds * (2**attempt_idx))
                except OrderAmbiguousError as exc:
                    recovered = self._try_recover_ambiguous(managed)
                    if recovered is not None:
                        broker_order = recovered
                        break
                    ts = self._now()
                    managed.status = OrderStatus.UNKNOWN
                    managed.status_message = str(exc)
                    managed.updated_at = ts
                    managed.events.append(
                        OrderEvent(ts, OrderStatus.UNKNOWN, managed.filled_quantity, 0.0, str(exc))
                    )
                    self._save_journal()
                    log.error(
                        "order_outcome_ambiguous",
                        client_order_id=client_order_id,
                        token=instrument_token,
                        error=str(exc),
                    )
                    self._emit(
                        "order_ambiguous",
                        {
                            "token": instrument_token,
                            "client_order_id": client_order_id,
                            "side": side.value,
                            "quantity": quantity,
                            "error": str(exc),
                        },
                    )
                    raise
                except OrderError as exc:
                    self._mark_rejected(managed, str(exc))
                    return managed

            if broker_order is None:  # pragma: no cover - defensive fallback
                self._mark_rejected(managed, "order submission failed")
                return managed

            if broker_order.fill_source is FillSource.SIMULATED:
                self._apply_simulated_sandbox_fill(
                    managed,
                    broker_order,
                    reference_price=reference_price,
                    simulated_slippage_pct=simulated_slippage_pct,
                    estimated_charges_fn=estimated_charges_fn,
                )
            else:
                self._apply_broker_order(managed, broker_order, emit_events=True)
            self._save_journal()

            polls = 0
            while managed.is_active and polls < self._config.poll_attempts:
                if self._config.poll_interval_seconds > 0:
                    self._sleep(self._config.poll_interval_seconds)
                polls += 1
                try:
                    self.sync_order(client_order_id)
                except BrokerError as exc:
                    log.warning(
                        "order_poll_failed",
                        client_order_id=client_order_id,
                        error=str(exc),
                    )
                    break

            if managed.is_active and self._config.cancel_unfilled_after_polls:
                try:
                    self.cancel_order(client_order_id)
                except BrokerError as exc:
                    log.warning(
                        "order_timeout_cancel_failed",
                        client_order_id=client_order_id,
                        error=str(exc),
                    )

            log.info(
                "order_lifecycle_settled",
                client_order_id=client_order_id,
                broker_order_id=managed.broker_order_id,
                token=instrument_token,
                side=side.value,
                requested=quantity,
                filled=managed.filled_quantity,
                status=managed.status.value,
            )
            return managed
        finally:
            self._in_flight.discard(inflight_key)

    def _try_recover_ambiguous(self, managed: ManagedOrder) -> Order | None:
        if not isinstance(self._broker, OrderBookBroker):
            return None
        try:
            orders = self._broker.get_orders()
        except BrokerError:
            return None
        for order in orders:
            if (
                order.client_order_id == managed.client_order_id
                or order.tag == managed.client_order_id
            ):
                log.info(
                    "ambiguous_order_recovered",
                    client_order_id=managed.client_order_id,
                    broker_order_id=order.order_id,
                    status=order.status.value,
                )
                return order
        return None

    def _mark_rejected(self, managed: ManagedOrder, message: str) -> None:
        ts = self._now()
        managed.status = OrderStatus.REJECTED
        managed.filled_quantity = 0
        managed.status_message = message
        managed.updated_at = ts
        managed.events.append(OrderEvent(ts, OrderStatus.REJECTED, 0, 0.0, message))
        self._save_journal()
        log.warning(
            "order_rejected",
            client_order_id=managed.client_order_id,
            token=managed.instrument_token,
            side=managed.side.value,
            reason=message,
        )
        self._emit(
            "order_rejected",
            {
                "token": managed.instrument_token,
                "client_order_id": managed.client_order_id,
                "order_id": managed.broker_order_id or managed.client_order_id,
                "side": managed.side.value,
                "quantity": managed.requested_quantity,
                "reason": message,
            },
        )

    def _apply_simulated_sandbox_fill(
        self,
        managed: ManagedOrder,
        broker_order: Order,
        *,
        reference_price: float,
        simulated_slippage_pct: float,
        estimated_charges_fn: Callable[[float, int, bool], float] | None,
    ) -> None:
        ts = broker_order.updated_at or self._now()
        if broker_order.order_id:
            managed.broker_order_id = broker_order.order_id
        managed.broker_status_raw = broker_order.broker_status_raw or "open pending"
        managed.broker_average_price = 0.0

        if not self._config.allow_simulated_fills:
            msg = (
                "invalid_execution_price: broker returned simulated sandbox order without "
                "actual fill price and allow_simulated_fills=False"
            )
            managed.status = OrderStatus.UNKNOWN
            managed.fill_source = FillSource.UNAVAILABLE
            managed.status_message = msg
            managed.updated_at = ts
            managed.events.append(OrderEvent(ts, OrderStatus.UNKNOWN, 0, 0.0, msg))
            self._save_journal()
            self._emit(
                "execution_price_validation_failed",
                {
                    "token": managed.instrument_token,
                    "client_order_id": managed.client_order_id,
                    "broker_order_id": managed.broker_order_id,
                    "reason": msg,
                },
            )
            raise InvalidExecutionPriceError(msg)

        if not math.isfinite(reference_price) or reference_price <= 0:
            msg = (
                "invalid_execution_price: simulated sandbox fill requires finite "
                f"reference_price > 0, got {reference_price}"
            )
            managed.status = OrderStatus.UNKNOWN
            managed.fill_source = FillSource.UNAVAILABLE
            managed.status_message = msg
            managed.updated_at = ts
            managed.events.append(OrderEvent(ts, OrderStatus.UNKNOWN, 0, 0.0, msg))
            self._save_journal()
            self._emit(
                "execution_price_validation_failed",
                {
                    "token": managed.instrument_token,
                    "client_order_id": managed.client_order_id,
                    "broker_order_id": managed.broker_order_id,
                    "reason": msg,
                },
            )
            raise InvalidExecutionPriceError(msg)

        slip = max(0.0, simulated_slippage_pct)
        sim_px = (
            reference_price * (1.0 + slip)
            if managed.side is OrderSide.BUY
            else reference_price * (1.0 - slip)
        )
        if not math.isfinite(sim_px) or sim_px <= 0:
            msg = f"invalid_execution_price: computed simulated fill price {sim_px} <= 0"
            managed.status = OrderStatus.UNKNOWN
            managed.fill_source = FillSource.UNAVAILABLE
            managed.status_message = msg
            managed.updated_at = ts
            managed.events.append(OrderEvent(ts, OrderStatus.UNKNOWN, 0, 0.0, msg))
            self._save_journal()
            raise InvalidExecutionPriceError(msg)

        est_slip_amt = abs(sim_px - reference_price) * managed.requested_quantity
        is_buy = managed.side is OrderSide.BUY
        est_chg = (
            float(estimated_charges_fn(sim_px, managed.requested_quantity, is_buy))
            if estimated_charges_fn is not None
            else 0.0
        )
        managed.fill_source = FillSource.SIMULATED
        managed.reference_price = reference_price
        managed.estimated_slippage_pct = slip
        managed.estimated_slippage_amount = est_slip_amt
        managed.estimated_charges = est_chg
        managed.average_price = sim_px
        managed.filled_quantity = managed.requested_quantity
        managed.status = OrderStatus.COMPLETE
        managed.status_message = "simulated_sandbox_fill"
        managed.updated_at = ts
        managed.events.append(
            OrderEvent(
                ts,
                OrderStatus.COMPLETE,
                managed.filled_quantity,
                sim_px,
                "simulated_sandbox_fill",
            )
        )
        self._emit(
            "order_filled",
            {
                "token": managed.instrument_token,
                "client_order_id": managed.client_order_id,
                "order_id": managed.broker_order_id or managed.client_order_id,
                "side": managed.side.value,
                "requested_quantity": managed.requested_quantity,
                "filled_quantity": managed.filled_quantity,
                "average_price": sim_px,
                "broker_average_price": 0.0,
                "broker_status_raw": managed.broker_status_raw,
                "fill_source": FillSource.SIMULATED.value,
                "is_estimated": True,
                "estimated_slippage_pct": slip,
                "estimated_slippage_amount": est_slip_amt,
                "estimated_charges": est_chg,
                "status": OrderStatus.COMPLETE.value,
                "reason": managed.reason,
            },
        )

    def _apply_broker_order(
        self, managed: ManagedOrder, broker_order: Order, *, emit_events: bool
    ) -> bool:
        prev_status = managed.status
        prev_filled = managed.filled_quantity

        if broker_order.order_id:
            managed.broker_order_id = broker_order.order_id
        if broker_order.broker_status_raw:
            managed.broker_status_raw = broker_order.broker_status_raw
        filled = max(0, min(broker_order.filled_quantity, managed.requested_quantity))
        status = broker_order.status
        if 0 < filled < managed.requested_quantity and status in {
            OrderStatus.OPEN,
            OrderStatus.PENDING,
        }:
            status = OrderStatus.PARTIALLY_FILLED

        ts = broker_order.updated_at or self._now()

        if broker_order.average_price > 0 and math.isfinite(broker_order.average_price):
            managed.broker_average_price = broker_order.average_price
            managed.average_price = broker_order.average_price

        if (status is OrderStatus.COMPLETE or filled > 0) and (
            not math.isfinite(managed.average_price) or managed.average_price <= 0
        ):
            msg = (
                "invalid_execution_price: broker reported "
                f"status={status.value} filled={filled} with invalid "
                f"average_price={broker_order.average_price}"
            )
            managed.filled_quantity = filled
            managed.broker_average_price = broker_order.average_price
            managed.fill_source = FillSource.UNAVAILABLE
            managed.status = OrderStatus.UNKNOWN
            managed.status_message = msg
            managed.updated_at = ts
            managed.events.append(
                OrderEvent(ts, OrderStatus.UNKNOWN, filled, 0.0, msg)
            )
            self._save_journal()
            log.error(
                "order_invalid_execution_price",
                client_order_id=managed.client_order_id,
                broker_order_id=managed.broker_order_id,
                token=managed.instrument_token,
                filled=filled,
                average_price=broker_order.average_price,
            )
            if emit_events:
                self._emit(
                    "execution_price_validation_failed",
                    {
                        "token": managed.instrument_token,
                        "client_order_id": managed.client_order_id,
                        "broker_order_id": managed.broker_order_id,
                        "filled_quantity": filled,
                        "average_price": broker_order.average_price,
                        "reason": msg,
                    },
                )
            raise InvalidExecutionPriceError(msg)

        changed = (
            status is not prev_status
            or filled != prev_filled
            or broker_order.status_message != managed.status_message
        )
        managed.filled_quantity = filled
        if filled > 0 and managed.average_price > 0:
            managed.fill_source = (
                FillSource.SIMULATED
                if broker_order.fill_source is FillSource.SIMULATED
                else FillSource.ACTUAL_BROKER
            )
        managed.status = status
        if broker_order.status_message:
            managed.status_message = broker_order.status_message
        managed.updated_at = ts

        if changed:
            managed.events.append(
                OrderEvent(
                    ts,
                    status,
                    filled,
                    managed.average_price,
                    broker_order.status_message,
                )
            )
            if emit_events:
                payload = {
                    "token": managed.instrument_token,
                    "client_order_id": managed.client_order_id,
                    "order_id": managed.broker_order_id or managed.client_order_id,
                    "side": managed.side.value,
                    "requested_quantity": managed.requested_quantity,
                    "filled_quantity": managed.filled_quantity,
                    "average_price": managed.average_price,
                    "broker_average_price": managed.broker_average_price,
                    "fill_source": managed.fill_source.value,
                    "is_estimated": managed.is_simulated_fill,
                    "status": managed.status.value,
                    "reason": managed.status_message or managed.reason,
                }
                if status is OrderStatus.COMPLETE:
                    self._emit("order_filled", payload)
                elif status is OrderStatus.PARTIALLY_FILLED:
                    self._emit("order_partial_fill", payload)
                elif status is OrderStatus.REJECTED:
                    self._emit("order_rejected", payload)
                elif status is OrderStatus.CANCELLED:
                    self._emit("order_cancelled", payload)
                else:
                    self._emit("order_updated", payload)
        return changed

    def sync_order(self, client_order_id: str) -> ManagedOrder:
        managed = self._orders[client_order_id]
        if not managed.broker_order_id:
            return managed
        broker_order = self._broker.get_order(managed.broker_order_id)
        if self._apply_broker_order(managed, broker_order, emit_events=True):
            self._save_journal()
        return managed

    def sync_open_orders(self) -> list[ManagedOrder]:
        updated: list[ManagedOrder] = []
        for client_id, managed in list(self._orders.items()):
            if not managed.is_active or not managed.broker_order_id:
                continue
            try:
                updated.append(self.sync_order(client_id))
            except InvalidExecutionPriceError:
                raise
            except BrokerError as exc:
                log.warning(
                    "sync_open_order_failed",
                    client_order_id=client_id,
                    error=str(exc),
                )
        return updated

    def cancel_order(self, client_order_id: str) -> ManagedOrder:
        managed = self._orders[client_order_id]
        if managed.is_terminal:
            return managed
        if not managed.broker_order_id:
            ts = self._now()
            managed.status = OrderStatus.CANCELLED
            managed.updated_at = ts
            managed.events.append(
                OrderEvent(
                    ts,
                    OrderStatus.CANCELLED,
                    managed.filled_quantity,
                    0.0,
                    "cancelled_before_ack",
                )
            )
            self._save_journal()
            return managed

        broker_order = self._broker.cancel_order(managed.broker_order_id)
        self._apply_broker_order(managed, broker_order, emit_events=True)
        if managed.status not in _TERMINAL_STATUSES:
            ts = self._now()
            managed.status = (
                OrderStatus.COMPLETE
                if managed.filled_quantity >= managed.requested_quantity
                else OrderStatus.CANCELLED
            )
            managed.updated_at = ts
            managed.events.append(
                OrderEvent(
                    ts,
                    managed.status,
                    managed.filled_quantity,
                    managed.average_price,
                    "cancelled",
                )
            )
            self._emit(
                "order_cancelled",
                {
                    "token": managed.instrument_token,
                    "client_order_id": managed.client_order_id,
                    "order_id": managed.broker_order_id,
                    "side": managed.side.value,
                    "filled_quantity": managed.filled_quantity,
                    "status": managed.status.value,
                },
            )
        self._save_journal()
        return managed

    def reconcile_with_broker_orders(self) -> list[OrderDiscrepancy]:
        """Compare internal tracked orders against the broker order book."""
        if not isinstance(self._broker, OrderBookBroker):
            return []
        broker_orders = self._broker.get_orders()
        by_broker_id = {o.order_id: o for o in broker_orders if o.order_id}
        by_client_id = {
            (o.client_order_id or o.tag): o
            for o in broker_orders
            if (o.client_order_id or o.tag)
        }
        discrepancies: list[OrderDiscrepancy] = []
        seen_broker_ids: set[str] = set()

        for managed in self._orders.values():
            bo = (
                by_broker_id.get(managed.broker_order_id)
                if managed.broker_order_id
                else None
            ) or by_client_id.get(managed.client_order_id)
            if bo is None:
                if managed.status is not OrderStatus.REJECTED:
                    discrepancies.append(
                        OrderDiscrepancy(
                            client_order_id=managed.client_order_id,
                            broker_order_id=managed.broker_order_id,
                            instrument_token=managed.instrument_token,
                            kind="missing_at_broker",
                            message=(
                                f"Tracked order {managed.client_order_id} missing from broker book"
                            ),
                        )
                    )
                continue
            if bo.order_id:
                seen_broker_ids.add(bo.order_id)
            if bo.filled_quantity != managed.filled_quantity or bo.status is not managed.status:
                discrepancies.append(
                    OrderDiscrepancy(
                        client_order_id=managed.client_order_id,
                        broker_order_id=bo.order_id,
                        instrument_token=managed.instrument_token,
                        kind="order_state_mismatch",
                        message=(
                            f"Order {managed.client_order_id} internal="
                            f"{managed.status.value}:{managed.filled_quantity} vs broker="
                            f"{bo.status.value}:{bo.filled_quantity}"
                        ),
                    )
                )

        for bo in broker_orders:
            if bo.order_id and bo.order_id not in seen_broker_ids:
                discrepancies.append(
                    OrderDiscrepancy(
                        client_order_id=bo.client_order_id or bo.tag or "",
                        broker_order_id=bo.order_id,
                        instrument_token=bo.instrument_token,
                        kind="untracked_broker_order",
                        message=(
                            f"Broker order {bo.order_id} ({bo.instrument_token}) "
                            "is not in local order journal"
                        ),
                    )
                )
        return discrepancies

    def net_filled_positions(self) -> dict[str, int]:
        """Compute net open share quantities (BUY - SELL) from filled order history."""
        nets: dict[str, int] = {}
        for managed in self._orders.values():
            if managed.filled_quantity <= 0:
                continue
            delta = (
                managed.filled_quantity
                if managed.side is OrderSide.BUY
                else -managed.filled_quantity
            )
            nets[managed.instrument_token] = nets.get(managed.instrument_token, 0) + delta
        return {tok: qty for tok, qty in nets.items() if qty != 0}

    def order_history(self) -> list[ManagedOrder]:
        return list(self._orders.values())

    def active_orders(self) -> list[ManagedOrder]:
        return [o for o in self._orders.values() if o.is_active]

    def get_managed_order(self, client_order_id: str) -> ManagedOrder | None:
        return self._orders.get(client_order_id)

    def get_by_idempotency_key(self, idempotency_key: str) -> ManagedOrder | None:
        """Return any existing managed order already journaled for ``idempotency_key``."""
        cid = self._by_idempotency_key.get(idempotency_key)
        return self._orders.get(cid) if cid is not None else None

    @staticmethod
    def marketable_limit_price(
        *,
        side: OrderSide,
        reference_price: float,
        bid_price: float = 0.0,
        ask_price: float = 0.0,
        collar_bps: float = 15.0,
        tick_size: float = 0.05,
    ) -> float:
        """Compute a spread-aware marketable LIMIT price bounded by a protective collar."""
        if side is OrderSide.BUY:
            anchor = ask_price if ask_price > 0 else reference_price
            raw = anchor * (1.0 + max(0.0, collar_bps) / 10_000.0)
            steps = math.ceil(raw / tick_size) if tick_size > 0 else raw
            return round(steps * tick_size, 2) if tick_size > 0 else round(raw, 2)
        anchor = bid_price if bid_price > 0 else reference_price
        raw = anchor * (1.0 - max(0.0, collar_bps) / 10_000.0)
        steps = math.floor(raw / tick_size) if tick_size > 0 else raw
        return max(tick_size, round(steps * tick_size, 2) if tick_size > 0 else round(raw, 2))

    def place_protective_stop(
        self,
        *,
        instrument_token: str,
        quantity: int,
        position_side: str,
        trigger_price: float,
        idempotency_key: str,
        limit_collar_bps: float = 20.0,
        product: ProductType = ProductType.INTRADAY,
    ) -> tuple[ManagedOrder | None, str]:
        """Attempt broker-side SL protection; returns ``(managed_order, protection_state)``.

        In Sandbox mode where exchange matching does not activate real SL-M orders,
        returns ``(None, "CLIENT_MONITOR_ACTIVE")`` instead of pretending protection exists.
        """
        if bool(getattr(self._broker, "is_sandbox", False)):
            return None, "CLIENT_MONITOR_ACTIVE"
        if quantity <= 0 or not math.isfinite(trigger_price) or trigger_price <= 0:
            return None, "UNPROTECTED"
        is_short = position_side.upper() == "SHORT"
        exit_side = OrderSide.BUY if is_short else OrderSide.SELL
        limit_px = self.marketable_limit_price(
            side=exit_side,
            reference_price=trigger_price,
            collar_bps=limit_collar_bps,
        )
        try:
            managed = self.submit_order(
                instrument_token,
                quantity,
                exit_side,
                idempotency_key=idempotency_key,
                order_type=OrderType.STOP_LOSS,
                product=product,
                price=limit_px,
                trigger_price=round(trigger_price, 2),
                reason="protective_stop",
            )
            if managed.status in {OrderStatus.OPEN, OrderStatus.PENDING}:
                return managed, "BROKER_SL_ACTIVE"
            return managed, "CLIENT_MONITOR_ACTIVE"
        except (BrokerError, RuntimeError) as exc:
            log.warning(
                "broker_protective_stop_failed",
                token=instrument_token,
                error=str(exc),
            )
            return None, "CLIENT_MONITOR_ACTIVE"
