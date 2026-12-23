"""Upstox REST client implementing the Broker protocol.

Market-data reads use the standard OAuth token. In sandbox mode, order calls use
the separate sandbox access token generated from the Upstox sandbox app; Upstox
does not accept the live OAuth token for sandbox order execution.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
    wait_none,
)

from backend.config import UpstoxSettings
from backend.logging_config import get_logger
from backend.marketdata.models import Candle, Interval
from backtesting.session import session_date
from broker.errors import (
    BrokerError,
    BrokerNetworkError,
    OrderAmbiguousError,
    OrderError,
    RateLimitError,
    TokenExpiredError,
)
from broker.models import (
    FillSource,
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
from broker.token_store import TokenStore

LIVE_BASE_URL = "https://api.upstox.com/v2"
LIVE_V3_BASE_URL = "https://api.upstox.com/v3"
ORDER_BASE_URL = "https://api-hft.upstox.com/v2"
SANDBOX_ORDER_BASE_URL = "https://api-sandbox.upstox.com/v2"

ApiCallCallback = Callable[[str, str, int | None, float, str | None], None]

# Upstox v3 intraday candle API uses unit + interval path segments.
_INTRADAY_UNIT_INTERVAL: dict[Interval, tuple[str, str]] = {
    Interval.ONE_MINUTE: ("minutes", "1"),
    Interval.FIVE_MINUTE: ("minutes", "5"),
    Interval.FIFTEEN_MINUTE: ("minutes", "15"),
}


_HISTORICAL_UNIT_INTERVAL: dict[Interval, tuple[str, str]] = {
    Interval.ONE_MINUTE: ("minutes", "1"),
    Interval.FIVE_MINUTE: ("minutes", "5"),
    Interval.FIFTEEN_MINUTE: ("minutes", "15"),
    Interval.ONE_DAY: ("days", "1"),
}

_client_log = get_logger("broker.upstox.client")


class UpstoxClient:
    """Concrete Upstox broker. Satisfies ``Broker`` and ``OrderBookBroker``."""

    def __init__(
        self,
        settings: UpstoxSettings,
        token_store: TokenStore | None = None,
        http_client: httpx.Client | None = None,
        *,
        verify_sandbox_order: bool = False,
        on_api_call: ApiCallCallback | None = None,
        retry_backoff_seconds: float = 0.5,
    ) -> None:
        self._settings = settings
        self._store = token_store or TokenStore()
        # Sandbox orders must go to the dedicated sandbox host; the live HFT
        # host rejects sandbox tokens with 401 UDAPI100050.
        self._order_base_url = SANDBOX_ORDER_BASE_URL if settings.sandbox else ORDER_BASE_URL
        self._data_base_url = LIVE_BASE_URL
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=15.0)
        self._verify_sandbox_order = verify_sandbox_order
        self._on_api_call = on_api_call
        self._retry_backoff_seconds = max(0.0, retry_backoff_seconds)

    @property
    def is_sandbox(self) -> bool:
        return self._settings.sandbox

    def close(self) -> None:
        """Close the underlying HTTP client when owned by this instance."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> UpstoxClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # -- auth helpers ---------------------------------------------------
    def _live_access_token(self) -> str:
        token = self._store.load()
        if token is None or not token.is_valid():
            raise TokenExpiredError(
                "No valid Upstox access token. Run `upshot auth-url` then "
                "`upshot auth-token <code>` to authenticate."
            )
        return token.access_token

    def _order_access_token(self) -> str:
        if self._settings.sandbox:
            token = self._settings.sandbox_access_token.strip()
            if not token:
                raise TokenExpiredError(
                    "UPSTOX_SANDBOX_ACCESS_TOKEN is not set. Generate a sandbox "
                    "access token in the Upstox Developer Apps sandbox section, "
                    "add it to .env, then restart the bot."
                )
            return token
        return self._live_access_token()

    def _headers(self, *, token_scope: str) -> dict[str, str]:
        token = (
            self._live_access_token()
            if token_scope == "data"
            else self._order_access_token()
        )
        return {
            "accept": "application/json",
            "Authorization": f"Bearer {token}",
        }

    # -- low-level request with safe retry/backoff & telemetry -----------
    def _emit_api_call(
        self,
        method: str,
        path: str,
        status_code: int | None,
        latency_ms: float,
        error: str | None,
    ) -> None:
        if self._on_api_call is not None:
            self._on_api_call(method, path, status_code, latency_ms, error)

    def _retry_wait(self) -> Any:
        if self._retry_backoff_seconds <= 0:
            return wait_none()
        return wait_exponential(
            multiplier=self._retry_backoff_seconds,
            min=self._retry_backoff_seconds,
            max=max(8.0, self._retry_backoff_seconds * 16),
        )

    def _request_once(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        token_scope: str = "order",
        is_order_submit: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        url = f"{base_url or self._order_base_url}{path}"
        start = time.perf_counter()
        try:
            response = self._client.request(
                method,
                url,
                headers=self._headers(token_scope=token_scope),
                **kwargs,
            )
        except httpx.HTTPError as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            self._emit_api_call(method, path, None, latency_ms, str(exc))
            if is_order_submit:
                raise OrderAmbiguousError(
                    f"{method} {path} transport failure (outcome unknown): {exc}"
                ) from exc
            raise BrokerNetworkError(f"{method} {path} network error: {exc}") from exc

        latency_ms = (time.perf_counter() - start) * 1000.0
        code = response.status_code
        if code == 401:
            self._emit_api_call(method, path, code, latency_ms, "unauthorized")
            raise TokenExpiredError(
                f"{method} {path} unauthorized [401]; refresh Upstox token."
            )
        if code == 429:
            self._emit_api_call(method, path, code, latency_ms, "rate_limit")
            raise RateLimitError("Upstox rate limit hit (HTTP 429)")
        if code >= 400:
            msg = f"{method} {path} failed [{code}]: {response.text}"
            self._emit_api_call(method, path, code, latency_ms, msg)
            if token_scope == "order":
                raise OrderError(msg)
            raise BrokerError(msg)

        self._emit_api_call(method, path, code, latency_ms, None)
        payload: dict[str, Any] = response.json()
        return payload

    def _request_idempotent(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        token_scope: str = "order",
        **kwargs: Any,
    ) -> dict[str, Any]:
        for attempt in Retrying(
            retry=retry_if_exception_type((RateLimitError, BrokerNetworkError)),
            wait=self._retry_wait(),
            stop=stop_after_attempt(4),
            reraise=True,
        ):
            with attempt:
                return self._request_once(
                    method,
                    path,
                    base_url=base_url,
                    token_scope=token_scope,
                    is_order_submit=False,
                    **kwargs,
                )
        raise BrokerError(f"Exhausted retries for {method} {path}")  # pragma: no cover

    def _request_order_submit(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # Only retry explicit pre-execution HTTP 429 rate-limits; NEVER retry
        # ambiguous transport errors on non-idempotent POST /order/place.
        for attempt in Retrying(
            retry=retry_if_exception_type(RateLimitError),
            wait=self._retry_wait(),
            stop=stop_after_attempt(4),
            reraise=True,
        ):
            with attempt:
                return self._request_once(
                    method,
                    path,
                    base_url=base_url,
                    token_scope="order",
                    is_order_submit=True,
                    **kwargs,
                )
        raise OrderError(f"Exhausted retries for {method} {path}")  # pragma: no cover

    def _request(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        token_scope: str = "order",
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self._request_idempotent(
            method,
            path,
            base_url=base_url,
            token_scope=token_scope,
            **kwargs,
        )

    # -- Broker protocol ------------------------------------------------
    def place_order(self, request: OrderRequest) -> Order:
        tag = (request.client_order_id or request.tag or "upshot")[:20]
        body = {
            "instrument_token": request.instrument_token,
            "transaction_type": request.side.value,
            "quantity": request.quantity,
            "order_type": request.order_type.value,
            "product": request.product.value,
            "validity": "DAY",
            "price": request.price,
            "trigger_price": request.trigger_price,
            "disclosed_quantity": 0,
            "is_amo": False,
            "market_protection": -1,
            "tag": tag,
        }
        data = self._request_order_submit("POST", "/order/place", json=body)
        raw_status = str(data.get("status", "")).lower()
        order_data = data.get("data", {})
        if not isinstance(order_data, dict):
            order_data = {}
        order_id = str(order_data.get("order_id", "") or "")
        broker_order_status = str(order_data.get("status", "") or "").lower()
        now = datetime.now(UTC)

        if raw_status == "error" or broker_order_status == "rejected":
            msg = str(
                order_data.get("status_message")
                or data.get("message")
                or data.get("errors")
                or "order rejected by broker"
            )
            return Order(
                order_id=order_id,
                instrument_token=request.instrument_token,
                side=request.side,
                quantity=request.quantity,
                filled_quantity=0,
                status=OrderStatus.REJECTED,
                average_price=0.0,
                order_type=request.order_type,
                product=request.product,
                tag=tag,
                placed_at=now,
                client_order_id=request.client_order_id,
                status_message=msg,
                updated_at=now,
                fill_source=FillSource.UNAVAILABLE,
                broker_status_raw=broker_order_status,
            )

        if not order_id:
            raise OrderError(f"No order_id returned: {data}")

        if self._settings.sandbox:
            if self._verify_sandbox_order:
                try:
                    fetched = self.get_order(order_id)
                    fetched.client_order_id = request.client_order_id
                    return fetched
                except OrderError as exc:
                    if "[404]" not in str(exc) and "[405]" not in str(exc):
                        raise
            # Upstox Sandbox accepts orders into "open pending" without matching an
            # exchange fill or reporting an execution price. Never fabricate COMPLETE
            # with average_price=0.0; mark provenance as SIMULATED for explicit paper modeling.
            return Order(
                order_id=order_id,
                instrument_token=request.instrument_token,
                side=request.side,
                quantity=request.quantity,
                filled_quantity=0,
                status=OrderStatus.PENDING,
                average_price=0.0,
                order_type=request.order_type,
                product=request.product,
                tag=tag,
                placed_at=now,
                client_order_id=request.client_order_id,
                status_message="sandbox_accepted_no_exchange_match",
                updated_at=now,
                fill_source=FillSource.SIMULATED,
                broker_status_raw="open pending",
            )

        fetched = self.get_order(order_id)
        fetched.client_order_id = request.client_order_id
        return fetched

    def cancel_order(self, order_id: str) -> Order:
        self._request("DELETE", "/order/cancel", params={"order_id": order_id})
        return self.get_order(order_id)

    def modify_order(
        self,
        order_id: str,
        *,
        price: float | None = None,
        quantity: int | None = None,
        trigger_price: float | None = None,
    ) -> Order:
        body: dict[str, Any] = {"order_id": order_id}
        if price is not None:
            body["price"] = price
        if quantity is not None:
            body["quantity"] = quantity
        if trigger_price is not None:
            body["trigger_price"] = trigger_price
        self._request("PUT", "/order/modify", json=body)
        return self.get_order(order_id)

    def get_order(self, order_id: str) -> Order:
        data = self._request("GET", "/order/details", params={"order_id": order_id})
        return self._parse_order(data.get("data", {}))

    def get_order_history(self, order_id: str) -> list[dict[str, Any]]:
        """Fetch raw state-transition history events for an order ID."""
        data = self._request("GET", "/order/history", params={"order_id": order_id})
        rows = data.get("data", []) or []
        return [item for item in rows if isinstance(item, dict)]

    def get_orders(self) -> list[Order]:
        """Return all orders for the current session (full broker order book)."""
        data = self._request("GET", "/order/retrieve-all")
        rows = data.get("data", []) or []
        return [self._parse_order(item) for item in rows if isinstance(item, dict)]

    def get_positions(self) -> list[Position]:
        data = self._request(
            "GET",
            "/portfolio/short-term-positions",
            base_url=self._data_base_url,
            token_scope="data",
        )
        return [self._parse_position(p) for p in data.get("data", [])]

    def get_funds(self) -> Funds:
        data = self._request(
            "GET",
            "/user/get-funds-and-margin",
            base_url=self._data_base_url,
            token_scope="data",
        )
        equity = data.get("data", {}).get("equity", {})
        return Funds(
            available_margin=float(equity.get("available_margin", 0.0)),
            used_margin=float(equity.get("used_margin", 0.0)),
        )

    def get_quote(self, instrument_token: str) -> Quote:
        data = self._request(
            "GET",
            "/market-quote/ltp",
            params={"instrument_key": instrument_token},
            base_url=self._data_base_url,
            token_scope="data",
        )
        entry: dict[str, Any] = next(iter(data.get("data", {}).values()), {})
        return Quote(
            instrument_token=instrument_token,
            last_price=float(entry.get("last_price", 0.0)),
            volume=int(entry.get("volume", 0)),
            timestamp=datetime.now(UTC),
        )

    def get_quotes(self, instrument_tokens: list[str]) -> list[Quote]:
        """Fetch LTP quotes for many instruments in a single API call.

        One request regardless of watchlist size, so quota usage no longer
        scales with the number of symbols (the per-symbol loop was what
        exhausted the 30-minute rate-limit window mid-session).
        """
        if not instrument_tokens:
            return []
        data = self._request(
            "GET",
            "/market-quote/ltp",
            params={"instrument_key": ",".join(instrument_tokens)},
            base_url=self._data_base_url,
            token_scope="data",
        )
        # Response keys are exchange:symbol, not instrument keys; match each
        # entry back to the requested token via its instrument_token field.
        by_token: dict[str, dict[str, Any]] = {
            str(entry.get("instrument_token", "")): entry
            for entry in data.get("data", {}).values()
        }
        now = datetime.now(UTC)
        return [
            Quote(
                instrument_token=token,
                last_price=float(entry.get("last_price", 0.0)),
                volume=int(entry.get("volume", 0)),
                timestamp=now,
            )
            for token in instrument_tokens
            if (entry := by_token.get(token)) is not None
        ]

    def get_intraday_candles(self, instrument_token: str, interval: Interval) -> list[Candle]:
        """Fetch today's intraday candles (oldest first) for indicator warmup."""
        unit_interval = _INTRADAY_UNIT_INTERVAL.get(interval)
        if unit_interval is None:
            raise ValueError(f"No intraday candle mapping for interval {interval}")
        unit, size = unit_interval
        data = self._request(
            "GET",
            f"/historical-candle/intraday/{instrument_token}/{unit}/{size}",
            base_url=LIVE_V3_BASE_URL,
            token_scope="data",
        )
        rows = data.get("data", {}).get("candles", [])
        candles = [
            Candle(
                instrument_token=instrument_token,
                interval=interval,
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=int(row[5]),
                start_time=datetime.fromisoformat(str(row[0])),
            )
            for row in rows
        ]
        # Upstox returns newest-first; strategies consume oldest-first.
        candles.sort(key=lambda c: c.start_time)
        return candles

    def get_historical_candles(
        self,
        instrument_token: str,
        interval: Interval,
        from_date: date,
        to_date: date,
    ) -> list[Candle]:
        """Fetch historical candles for ``[from_date, to_date]`` (oldest first)."""
        unit_interval = _HISTORICAL_UNIT_INTERVAL.get(interval)
        if unit_interval is None:
            raise ValueError(f"No historical candle mapping for interval {interval}")
        unit, size = unit_interval
        data = self._request(
            "GET",
            f"/historical-candle/{instrument_token}/{unit}/{size}/"
            f"{to_date.isoformat()}/{from_date.isoformat()}",
            base_url=LIVE_V3_BASE_URL,
            token_scope="data",
        )
        rows = data.get("data", {}).get("candles", [])
        candles = [
            Candle(
                instrument_token=instrument_token,
                interval=interval,
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=int(row[5]),
                start_time=datetime.fromisoformat(str(row[0])),
            )
            for row in rows
        ]
        candles.sort(key=lambda c: c.start_time)
        return candles

    def get_warmup_candles(
        self,
        instrument_token: str,
        interval: Interval,
        *,
        lookback_days: int = 5,
        now: datetime | None = None,
        completed_only: bool = True,
    ) -> list[Candle]:
        """Fetch merged multi-session + intraday candles for ATR(14) warmup.

        Excludes invalid OHLC bars and (when ``completed_only=True``) any
        in-progress candle whose bar close time exceeds ``now``.
        """
        now_utc = now if now is not None else datetime.now(UTC)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=UTC)
        today = session_date(now_utc)
        from_d = today - timedelta(days=max(1, lookback_days))

        merged: dict[datetime, Candle] = {}
        try:
            hist = self.get_historical_candles(instrument_token, interval, from_d, today)
            for c in hist:
                merged[c.start_time.astimezone(UTC) if c.start_time.tzinfo else c.start_time] = c
        except Exception as exc:  # noqa: BLE001 - best-effort prior-session backfill
            _client_log.warning(
                "historical_warmup_fetch_failed",
                token=instrument_token,
                interval=interval.value,
                error=str(exc),
            )

        intra = self.get_intraday_candles(instrument_token, interval)
        for c in intra:
            merged[c.start_time.astimezone(UTC) if c.start_time.tzinfo else c.start_time] = c

        bar_delta = timedelta(seconds=interval.seconds)
        out: list[Candle] = []
        for ts_key in sorted(merged):
            c = merged[ts_key]
            ohlc = (c.open, c.high, c.low, c.close)
            if not all(math.isfinite(v) and v > 0 for v in ohlc) or c.high < c.low:
                continue
            if completed_only:
                c_start = (
                    c.start_time.astimezone(UTC)
                    if c.start_time.tzinfo is not None
                    else c.start_time.replace(tzinfo=UTC)
                )
                if c_start + bar_delta > now_utc:
                    continue
            out.append(c)
        return out

    # -- parsing --------------------------------------------------------
    @staticmethod
    def _parse_order(raw: dict[str, Any]) -> Order:
        quantity = int(raw.get("quantity") or 0)
        filled_quantity = int(raw.get("filled_quantity") or 0)
        status = _map_status(str(raw.get("status", "")))
        if 0 < filled_quantity < quantity and status in {
            OrderStatus.OPEN,
            OrderStatus.PENDING,
        }:
            status = OrderStatus.PARTIALLY_FILLED

        placed_at: datetime | None = None
        raw_ts = raw.get("order_timestamp") or raw.get("exchange_timestamp")
        if isinstance(raw_ts, str) and raw_ts.strip():
            try:
                placed_at = datetime.fromisoformat(raw_ts.strip())
            except ValueError:
                placed_at = None

        tag = raw.get("tag")
        raw_status = str(raw.get("status") or "")
        avg_px = float(raw.get("average_price") or 0.0)
        fill_source = (
            FillSource.ACTUAL_BROKER
            if (filled_quantity > 0 and avg_px > 0)
            else FillSource.UNAVAILABLE
        )
        return Order(
            order_id=str(raw.get("order_id", "")),
            instrument_token=str(raw.get("instrument_token", "")),
            side=OrderSide(raw.get("transaction_type", "BUY")),
            quantity=quantity,
            filled_quantity=filled_quantity,
            status=status,
            average_price=avg_px,
            order_type=OrderType(raw.get("order_type", "MARKET"))
            if raw.get("order_type") in {t.value for t in OrderType}
            else OrderType.MARKET,
            product=ProductType(raw.get("product", "I"))
            if raw.get("product") in {p.value for p in ProductType}
            else ProductType.INTRADAY,
            tag=str(tag) if tag is not None else None,
            placed_at=placed_at,
            status_message=str(raw.get("status_message") or ""),
            fill_source=fill_source,
            broker_status_raw=raw_status,
        )

    @staticmethod
    def _parse_position(raw: dict[str, Any]) -> Position:
        return Position(
            instrument_token=str(raw.get("instrument_token", "")),
            quantity=int(raw.get("quantity") or 0),
            average_price=float(raw.get("average_price") or 0.0),
            last_price=float(raw.get("last_price") or 0.0),
            pnl=float(raw.get("pnl") or 0.0),
            product=ProductType(raw.get("product", "I"))
            if raw.get("product") in {p.value for p in ProductType}
            else ProductType.INTRADAY,
        )


def _map_status(raw: str) -> OrderStatus:
    mapping = {
        "open": OrderStatus.OPEN,
        "complete": OrderStatus.COMPLETE,
        "rejected": OrderStatus.REJECTED,
        "cancelled": OrderStatus.CANCELLED,
        "pending": OrderStatus.PENDING,
        "open pending": OrderStatus.PENDING,
        "validation pending": OrderStatus.PENDING,
        "put order req received": OrderStatus.PENDING,
        "put order req": OrderStatus.PENDING,
        "after market order req received": OrderStatus.PENDING,
        "modify pending": OrderStatus.PENDING,
        "cancel pending": OrderStatus.PENDING,
        "trigger pending": OrderStatus.OPEN,
        "partially filled": OrderStatus.PARTIALLY_FILLED,
        "partial": OrderStatus.PARTIALLY_FILLED,
    }
    return mapping.get(raw.lower().strip(), OrderStatus.UNKNOWN)
