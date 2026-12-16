"""Broker abstraction.

Strategy, risk, and engine layers depend only on this Protocol, never on a
concrete broker. This keeps the system testable (fakes/mocks) and lets us swap
or add brokers later without touching business logic (Dependency Inversion).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from broker.models import Funds, Order, OrderRequest, Position, Quote


@runtime_checkable
class Broker(Protocol):
    """Interface every broker implementation must satisfy."""

    def place_order(self, request: OrderRequest) -> Order:
        """Place an order and return its initial state."""
        ...

    def cancel_order(self, order_id: str) -> Order:
        """Cancel an existing order."""
        ...

    def modify_order(self, order_id: str, *, price: float | None = None,
                     quantity: int | None = None, trigger_price: float | None = None) -> Order:
        """Modify price/quantity/trigger of a working order."""
        ...

    def get_order(self, order_id: str) -> Order:
        """Fetch the latest state of a single order."""
        ...

    def get_positions(self) -> list[Position]:
        """Return current open positions."""
        ...

    def get_funds(self) -> Funds:
        """Return available/used margin."""
        ...

    def get_quote(self, instrument_token: str) -> Quote:
        """Return the latest quote for an instrument."""
        ...

    def get_quotes(self, instrument_tokens: list[str]) -> list[Quote]:
        """Return latest quotes for many instruments in one call."""
        ...


@runtime_checkable
class OrderBookBroker(Protocol):
    """Optional extension for brokers that can return the full session order book."""

    def get_orders(self) -> list[Order]:
        """Return all orders known to the broker for the current session."""
        ...
