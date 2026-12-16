"""Typed domain models shared across broker implementations.

These are broker-agnostic value objects so strategy/risk/engine code never
depends on a specific broker's raw JSON shape.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class OrderSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP_LOSS = "SL"
    STOP_LOSS_MARKET = "SL-M"


class ProductType(StrEnum):
    """Upstox product types. Intraday = MIS-equivalent (I)."""

    INTRADAY = "I"
    DELIVERY = "D"


class OrderStatus(StrEnum):
    PENDING = "PENDING"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    COMPLETE = "COMPLETE"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"


class FillSource(StrEnum):
    """Origin of an order's reported execution price."""

    ACTUAL_BROKER = "actual_broker"
    SIMULATED = "simulated"
    UNAVAILABLE = "unavailable"


@dataclass(slots=True)
class OrderRequest:
    """A broker-agnostic request to place an order."""

    instrument_token: str
    side: OrderSide
    quantity: int
    order_type: OrderType = OrderType.MARKET
    product: ProductType = ProductType.INTRADAY
    price: float = 0.0
    trigger_price: float = 0.0
    tag: str | None = None
    client_order_id: str | None = None


@dataclass(slots=True)
class Order:
    """The state of an order as reported by the broker."""

    order_id: str
    instrument_token: str
    side: OrderSide
    quantity: int
    filled_quantity: int
    status: OrderStatus
    average_price: float
    order_type: OrderType
    product: ProductType
    tag: str | None = None
    placed_at: datetime | None = None
    client_order_id: str | None = None
    status_message: str = ""
    updated_at: datetime | None = None
    fill_source: FillSource = FillSource.ACTUAL_BROKER
    broker_status_raw: str = ""


@dataclass(slots=True)
class Position:
    instrument_token: str
    quantity: int
    average_price: float
    last_price: float
    pnl: float
    product: ProductType


@dataclass(slots=True)
class Quote:
    instrument_token: str
    last_price: float
    volume: int
    timestamp: datetime


@dataclass(slots=True)
class Funds:
    available_margin: float
    used_margin: float
