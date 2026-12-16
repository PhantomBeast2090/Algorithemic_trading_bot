"""Tests for UpstoxClient using a mocked httpx transport (no real network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from backend.config import UpstoxSettings
from broker.errors import (
    BrokerError,
    OrderAmbiguousError,
    OrderError,
    TokenExpiredError,
)
from broker.models import FillSource, OrderRequest, OrderSide, OrderStatus
from broker.token_store import StoredToken, TokenStore
from broker.upstox.client import UpstoxClient


def _store_with_valid_token(tmp_path: Path) -> TokenStore:
    store = TokenStore(tmp_path / "token.json")
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    store.save(StoredToken("valid-token", future))
    return store


def test_requires_valid_token(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "missing.json")
    client = UpstoxClient(UpstoxSettings(sandbox=True), token_store=store)
    with pytest.raises(TokenExpiredError):
        client.get_funds()


def test_place_order_uses_sandbox_and_parses(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        # Sandbox orders must hit the dedicated sandbox host with the sandbox token.
        assert request.url.host == "api-sandbox.upstox.com"
        assert request.headers["authorization"] == "Bearer sandbox-token"
        if request.url.path.endswith("/order/place"):
            return httpx.Response(200, json={"data": {"order_id": "OID1"}})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    client = UpstoxClient(
        UpstoxSettings(sandbox=True, sandbox_access_token="sandbox-token"),
        token_store=store,
        http_client=http_client,
    )

    order = client.place_order(
        OrderRequest(instrument_token="NSE_EQ|INE002A01018", side=OrderSide.BUY, quantity=1)
    )
    assert order.order_id == "OID1"
    # Truthful sandbox acceptance: no exchange fill price or filled qty is fabricated.
    assert order.status is OrderStatus.PENDING
    assert order.filled_quantity == 0
    assert order.average_price == 0.0
    assert order.fill_source is FillSource.SIMULATED
    assert order.broker_status_raw == "open pending"


def test_sandbox_order_requires_sandbox_token(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)
    http_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: pytest.fail(f"Unexpected network call: {request.url}")
        )
    )
    client = UpstoxClient(
        UpstoxSettings(sandbox=True), token_store=store, http_client=http_client
    )

    with pytest.raises(TokenExpiredError, match="UPSTOX_SANDBOX_ACCESS_TOKEN"):
        client.place_order(
            OrderRequest(
                instrument_token="NSE_EQ|INE002A01018",
                side=OrderSide.BUY,
                quantity=1,
            )
        )


def test_quote_uses_live_host_even_in_sandbox(tmp_path: Path) -> None:
    # Market data must come from the production host even in paper mode, while
    # sandbox orders use the separate sandbox token.
    store = _store_with_valid_token(tmp_path)
    seen_hosts: list[str] = []
    seen_authorization: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        seen_authorization.append(request.headers["authorization"])
        return httpx.Response(
            200,
            json={"data": {"NSE_EQ|INE002A01018": {"last_price": 2500.0, "volume": 12}}},
        )

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    client = UpstoxClient(UpstoxSettings(sandbox=True), token_store=store, http_client=http_client)

    quote = client.get_quote("NSE_EQ|INE002A01018")

    assert quote.last_price == 2500.0
    assert seen_hosts == ["api.upstox.com"]
    assert seen_authorization == ["Bearer valid-token"]


def test_401_raises_token_expired_and_data_500_raises_broker_error(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)
    calls: list[int] = []

    def handler_401(_request: httpx.Request) -> httpx.Response:
        calls.append(401)
        return httpx.Response(401, text="expired")

    c401 = UpstoxClient(
        UpstoxSettings(sandbox=True, sandbox_access_token="sandbox-token"),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler_401)),
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(TokenExpiredError):
        c401.get_funds()

    def handler_500(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream down")

    c500 = UpstoxClient(
        UpstoxSettings(sandbox=True),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler_500)),
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(BrokerError) as exc_info:
        c500.get_quote("NSE_EQ|INE002A01018")
    assert not isinstance(exc_info.value, OrderError)


def test_post_order_timeout_is_ambiguous_and_not_retried(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    client = UpstoxClient(
        UpstoxSettings(sandbox=True, sandbox_access_token="sandbox-token"),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff_seconds=0.0,
    )
    with pytest.raises(OrderAmbiguousError):
        client.place_order(
            OrderRequest(
                instrument_token="NSE_EQ|INE002A01018",
                side=OrderSide.BUY,
                quantity=5,
                client_order_id="ups-1234",
            )
        )
    assert attempts == 1


def test_idempotent_get_retries_429_and_network_error(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)
    attempts = 0
    telemetry: list[tuple[str, str, int | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, text="rate limit")
        if attempts == 2:
            raise httpx.ConnectError("reset", request=request)
        return httpx.Response(200, json={"data": {"equity": {"available_margin": 5000.0}}})

    client = UpstoxClient(
        UpstoxSettings(sandbox=True),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        on_api_call=lambda m, p, c, _lat, err: telemetry.append((m, p, c, err)),
        retry_backoff_seconds=0.0,
    )
    funds = client.get_funds()
    assert funds.available_margin == 5000.0
    assert attempts == 3
    assert [code for _, _, code, _ in telemetry] == [429, None, 200]


def test_get_orders_partial_fill_and_context_manager(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/order/retrieve-all"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "order_id": "O1",
                            "instrument_token": "T1",
                            "transaction_type": "BUY",
                            "quantity": 10,
                            "filled_quantity": 4,
                            "status": "open",
                            "average_price": 101.5,
                            "tag": "ups-abc",
                            "order_timestamp": "2026-07-17T09:20:00+05:30",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    with UpstoxClient(
        UpstoxSettings(sandbox=True, sandbox_access_token="sandbox-token"),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_backoff_seconds=0.0,
    ) as client:
        orders = client.get_orders()
    assert len(orders) == 1
    assert orders[0].status is OrderStatus.PARTIALLY_FILLED
    assert orders[0].filled_quantity == 4
    assert orders[0].tag == "ups-abc"
    assert orders[0].placed_at is not None


def test_sandbox_rejected_response_returns_rejected_order(tmp_path: Path) -> None:
    store = _store_with_valid_token(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "error",
                "data": {"order_id": "O-REJ", "status": "rejected", "status_message": "RMS limit"},
            },
        )

    client = UpstoxClient(
        UpstoxSettings(sandbox=True, sandbox_access_token="sandbox-token"),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    order = client.place_order(
        OrderRequest(instrument_token="T1", side=OrderSide.BUY, quantity=5)
    )
    assert order.status is OrderStatus.REJECTED
    assert order.filled_quantity == 0
    assert "RMS" in order.status_message
