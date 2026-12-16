"""Broker-related exceptions."""

from __future__ import annotations


class BrokerError(Exception):
    """Base class for all broker errors."""


class AuthenticationError(BrokerError):
    """Raised when authentication or token exchange fails."""


class TokenExpiredError(AuthenticationError):
    """Raised when the stored access token is missing or expired."""


class OrderError(BrokerError):
    """Raised when an order operation is rejected by the broker."""


class InvalidExecutionPriceError(OrderError):
    """Raised when a completed/filled order has a missing, zero, or invalid execution price."""


class OrderAmbiguousError(OrderError):
    """Raised when an order submission fails with unknown broker outcome (timeout/network).

    Callers must reconcile via order status lookup rather than blindly retrying.
    """


class RateLimitError(BrokerError):
    """Raised when the broker signals a rate-limit (HTTP 429)."""


class BrokerNetworkError(BrokerError):
    """Raised on transient network or transport failures on idempotent requests."""
