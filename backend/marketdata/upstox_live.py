"""Live tick provider backed by the Upstox Market Data Feed v3 WebSocket.

Supports:
- REST v3 WebSocket URI authorization (single-use redirect URI refreshed per reconnect)
- Subscription JSON handshake (``ltpc``, ``ohlc``, or ``full``)
- Binary protobuf ``FeedResponse`` decoding via ``upstox_v3_proto``
- Exponential-backoff reconnects and health telemetry events
- Custom injected ``connector`` callable for fast offline tests
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import httpx
import websockets

from backend.logging_config import get_logger
from backend.marketdata.base import LiveDataProvider
from backend.marketdata.models import Tick
from backend.marketdata.upstox_v3_proto import ProtobufDecodeError, decode_feed_response
from backtesting.session import session_date
from broker.errors import TokenExpiredError
from broker.token_store import TokenStore

log = get_logger("marketdata.upstox_live")

_MAX_BACKOFF_SECONDS = 30.0
UPSTOX_FEED_V3_AUTHORIZE_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"

HealthEventFn = Callable[[str, dict[str, Any]], None]
AuthFetcher = Callable[[str], Awaitable[str]]
WsConnectFn = Callable[[str], Any]


@dataclass(slots=True)
class InstrumentFeedHealth:
    """Per-instrument feed quality & freshness telemetry."""

    last_tick_at: datetime | None = None
    last_exchange_ts: datetime | None = None
    ticks_accepted: int = 0
    invalid_ticks: int = 0
    duplicate_ticks: int = 0
    out_of_order_ticks: int = 0
    has_volume: bool = False
    has_depth: bool = False
    last_spread_bps: float | None = None

    def is_stale(self, now: datetime, max_age_seconds: float = 30.0) -> bool:
        if self.last_tick_at is None:
            return True
        return (now - self.last_tick_at).total_seconds() > max_age_seconds


class UpstoxV3WebSocketConnector:
    """Async callable connector for Upstox Market Data Feed v3 WebSockets."""

    def __init__(
        self,
        *,
        token_store: TokenStore | None = None,
        access_token: str | None = None,
        mode: str = "full",
        auth_fetcher: AuthFetcher | None = None,
        ws_connect: WsConnectFn | None = None,
        on_health_event: HealthEventFn | None = None,
    ) -> None:
        self._store = token_store or TokenStore()
        self._explicit_token = access_token
        self._mode = mode
        self._auth_fetcher = auth_fetcher or self._default_authorize
        self._ws_connect = ws_connect or websockets.connect
        self._on_health_event = on_health_event
        self.connect_count: int = 0
        self.binary_sub_sent: bool = False
        self.subscription_acknowledged: bool = False
        self.first_ack_at: datetime | None = None
        self.decoded_frames: int = 0
        self.decoded_ticks: int = 0
        self.last_feed_type: int | None = None
        self.last_message_at: datetime | None = None

    def _resolve_token(self) -> str:
        if self._explicit_token and self._explicit_token.strip():
            return self._explicit_token.strip()
        tok = self._store.load()
        if tok is None or not tok.is_valid():
            raise TokenExpiredError(
                "No valid Upstox OAuth token for Market Data Feed v3 WebSocket."
            )
        return tok.access_token

    @staticmethod
    async def _default_authorize(access_token: str) -> str:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(UPSTOX_FEED_V3_AUTHORIZE_URL, headers=headers)
            resp.raise_for_status()
            body: dict[str, Any] = resp.json()
        uri = str(body.get("data", {}).get("authorized_redirect_uri", "") or "")
        if not uri:
            raise RuntimeError("Missing authorized_redirect_uri in Upstox v3 auth response")
        return uri

    async def __call__(self, instrument_tokens: list[str]) -> AsyncIterator[dict[str, Any]]:
        if not instrument_tokens:
            return
        token = self._resolve_token()
        ws_uri = await self._auth_fetcher(token)

        async with self._ws_connect(ws_uri) as ws:
            self.connect_count += 1
            sub_msg = {
                "guid": uuid4().hex,
                "method": "sub",
                "data": {
                    "mode": self._mode,
                    "instrumentKeys": list(instrument_tokens),
                },
            }
            # Upstox Market Data Feed v3 requires binary frames for JSON control messages.
            await ws.send(json.dumps(sub_msg).encode("utf-8"))
            self.binary_sub_sent = True
            if self._on_health_event is not None:
                self._on_health_event(
                    "ws_subscribed",
                    {"tokens": len(instrument_tokens), "mode": self._mode, "binary_frame": True},
                )

            async for msg in ws:
                if isinstance(msg, bytes):
                    try:
                        decoded = decode_feed_response(msg)
                    except ProtobufDecodeError as exc:
                        log.warning("upstox_ws_protobuf_decode_error", error=str(exc))
                        if self._on_health_event is not None:
                            self._on_health_event("feed_decode_error", {"error": str(exc)})
                        continue
                    self.decoded_frames += 1
                    self.last_feed_type = decoded.feed_type
                    self.last_message_at = datetime.now(UTC)
                    if decoded.feed_type in {0, 1, 2} and not self.subscription_acknowledged:
                        self.subscription_acknowledged = True
                        self.first_ack_at = self.last_message_at
                        if self._on_health_event is not None:
                            self._on_health_event(
                                "ws_ack",
                                {
                                    "feed_type": decoded.feed_type,
                                    "tokens": len(instrument_tokens),
                                    "mode": self._mode,
                                },
                            )
                    for tick in decoded.ticks:
                        self.decoded_ticks += 1
                        yield tick.to_raw_dict()
                elif isinstance(msg, str):
                    try:
                        raw_json = json.loads(msg)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(raw_json, dict) and "instrument_token" in raw_json:
                        yield raw_json


class UpstoxLiveProvider:
    """Implements ``LiveDataProvider`` over Upstox v3 WebSocket or injected connector.

    Validates prices/depth, deduplicates exact repeats, drops out-of-order updates,
    derives incremental volume deltas from ``volume_traded_today`` (never injecting
    full-day volume on first tick), and maintains per-instrument feed health.
    """

    def __init__(
        self,
        token_store: TokenStore | None = None,
        connector: object | None = None,
        *,
        on_health_event: HealthEventFn | None = None,
        initial_backoff_seconds: float = 1.0,
        cumulative_volume: bool = True,
        max_retries: int | None = None,
    ) -> None:
        self._store = token_store or TokenStore()
        self._connector = connector
        self._on_health_event = on_health_event
        self._initial_backoff = max(0.01, float(initial_backoff_seconds))
        self._cumulative_volume = cumulative_volume
        self._max_retries = max_retries
        self._last_vtt: dict[str, tuple[date, int]] = {}
        self._last_dedup_key: dict[str, tuple[datetime, float, int]] = {}
        self._last_ts: dict[str, datetime] = {}
        self._feed_health: dict[str, InstrumentFeedHealth] = {}
        self._active_connector: object | None = None
        self.subscribed_tokens: tuple[str, ...] = ()
        self.reconnect_count: int = 0
        self.unexpected_token_drops: int = 0
        self.data_source: str = "upstox_wss_v3_full"
        self.disconnected: bool = False
        self.consecutive_failures: int = 0

    @property
    def feed_health(self) -> dict[str, InstrumentFeedHealth]:
        return dict(self._feed_health)

    def feed_diagnostics(
        self, now: datetime | None = None, *, stale_after_seconds: float = 30.0
    ) -> dict[str, Any]:
        """Return honest WSS v3 subscription, decoding, freshness, and drop metrics."""
        ts = now if now is not None else datetime.now(UTC)
        sub_list = list(self.subscribed_tokens)
        active = [
            tok
            for tok in sub_list
            if self._feed_health.get(tok) and self._feed_health[tok].ticks_accepted > 0
        ]
        missing = [tok for tok in sub_list if tok not in active]
        stale: list[str] = []
        max_age: float | None = None
        per_symbol: dict[str, dict[str, Any]] = {}
        for tok in sub_list:
            h = self._feed_health.get(tok)
            if h is None or h.last_tick_at is None:
                stale.append(tok)
                per_symbol[tok] = {
                    "ticks_accepted": 0,
                    "age_seconds": None,
                    "has_depth": False,
                    "has_volume": False,
                    "last_spread_bps": None,
                }
                continue
            age = max(0.0, (ts - h.last_tick_at).total_seconds())
            if age > stale_after_seconds:
                stale.append(tok)
            max_age = age if max_age is None else max(max_age, age)
            per_symbol[tok] = {
                "ticks_accepted": h.ticks_accepted,
                "age_seconds": round(age, 2),
                "has_depth": h.has_depth,
                "has_volume": h.has_volume,
                "last_spread_bps": round(h.last_spread_bps, 2)
                if h.last_spread_bps is not None
                else None,
            }

        conn = self._active_connector or self._connector
        first_ack: datetime | None = getattr(conn, "first_ack_at", None)
        return {
            "data_source": self.data_source,
            "connected": bool(not self.disconnected and self.subscribed_tokens),
            "connect_count": int(getattr(conn, "connect_count", 0)),
            "reconnects": self.reconnect_count,
            "binary_subscription_sent": bool(getattr(conn, "binary_sub_sent", False)),
            "subscription_acknowledged": bool(getattr(conn, "subscription_acknowledged", False)),
            "first_ack_at": first_ack.isoformat() if first_ack is not None else None,
            "decoded_frames": int(getattr(conn, "decoded_frames", 0)),
            "decoded_ticks": int(getattr(conn, "decoded_ticks", 0)),
            "market_ticks_accepted": sum(h.ticks_accepted for h in self._feed_health.values()),
            "subscribed_count": len(sub_list),
            "active_symbols_count": len(active),
            "missing_symbols": missing,
            "invalid_ticks": sum(h.invalid_ticks for h in self._feed_health.values()),
            "duplicate_ticks": sum(h.duplicate_ticks for h in self._feed_health.values()),
            "out_of_order_ticks": sum(h.out_of_order_ticks for h in self._feed_health.values()),
            "unexpected_token_drops": self.unexpected_token_drops,
            "max_feed_age_seconds": round(max_age, 2) if max_age is not None else None,
            "stale_symbols": stale,
            "per_symbol": per_symbol,
        }

    def _health(self, token: str) -> InstrumentFeedHealth:
        return self._feed_health.setdefault(token, InstrumentFeedHealth())

    def _compute_volume_delta(self, token: str, vtt: int, fallback_vol: int, day: date) -> int:
        if not self._cumulative_volume or vtt <= 0:
            return max(0, fallback_vol)
        prev = self._last_vtt.get(token)
        if prev is None:
            # First tick establishes baseline without injecting full-day volume.
            self._last_vtt[token] = (day, vtt)
            return 0
        prev_day, prev_vtt = prev
        if day != prev_day:
            self._last_vtt[token] = (day, vtt)
            return max(0, vtt)
        if vtt >= prev_vtt:
            self._last_vtt[token] = (day, vtt)
            return vtt - prev_vtt
        # Unexpected intraday drop in cumulative volume: emit 0 and re-baseline.
        self._last_vtt[token] = (day, vtt)
        return 0

    def _validate_and_track(self, tick: Tick) -> Tick | None:
        health = self._health(tick.instrument_token)
        if (
            not math.isfinite(tick.last_price)
            or tick.last_price <= 0
            or (tick.bid_price > 0 and tick.ask_price > 0 and tick.bid_price > tick.ask_price)
            or tick.bid_price < 0
            or tick.ask_price < 0
        ):
            health.invalid_ticks += 1
            if self._on_health_event is not None:
                self._on_health_event(
                    "invalid_tick",
                    {"token": tick.instrument_token, "price": tick.last_price},
                )
            return None

        dedup_key = (tick.timestamp, tick.last_price, tick.volume_traded_today or tick.volume)
        if self._last_dedup_key.get(tick.instrument_token) == dedup_key:
            health.duplicate_ticks += 1
            return None

        prev_ts = self._last_ts.get(tick.instrument_token)
        if prev_ts is not None and tick.timestamp < prev_ts:
            health.out_of_order_ticks += 1
            return None

        day = session_date(tick.timestamp)
        vol_delta = self._compute_volume_delta(
            tick.instrument_token,
            tick.volume_traded_today,
            tick.volume,
            day,
        )
        out = Tick(
            instrument_token=tick.instrument_token,
            last_price=tick.last_price,
            volume=vol_delta,
            timestamp=tick.timestamp,
            bid_price=tick.bid_price,
            ask_price=tick.ask_price,
            bid_qty=tick.bid_qty,
            ask_qty=tick.ask_qty,
            exchange_timestamp=tick.exchange_timestamp,
            volume_traded_today=tick.volume_traded_today,
            atp=tick.atp,
            close_price=tick.close_price,
        )
        self._last_dedup_key[tick.instrument_token] = dedup_key
        self._last_ts[tick.instrument_token] = tick.timestamp
        health.last_tick_at = datetime.now(UTC)
        health.last_exchange_ts = tick.exchange_timestamp or tick.timestamp
        health.ticks_accepted += 1
        if vol_delta > 0 or tick.volume_traded_today > 0:
            health.has_volume = True
        if tick.bid_price > 0 and tick.ask_price > 0:
            health.has_depth = True
            health.last_spread_bps = out.spread_bps
        return out

    async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        self.subscribed_tokens = tuple(instrument_tokens)
        subscribed_set = set(instrument_tokens)
        backoff = self._initial_backoff
        was_disconnected = False
        retries = 0
        while True:
            try:
                async for tick in self._connect_and_read(instrument_tokens):
                    backoff = self._initial_backoff
                    retries = 0
                    self.consecutive_failures = 0
                    self.disconnected = False
                    if was_disconnected:
                        was_disconnected = False
                        self.reconnect_count += 1
                        if self._on_health_event is not None:
                            self._on_health_event(
                                "feed_reconnected", {"reconnects": self.reconnect_count}
                            )
                    if tick.instrument_token not in subscribed_set:
                        self.unexpected_token_drops += 1
                        if self._on_health_event is not None:
                            self._on_health_event(
                                "unexpected_token",
                                {"token": tick.instrument_token},
                            )
                        continue
                    validated = self._validate_and_track(tick)
                    if validated is not None:
                        yield validated
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - resilience: log and retry
                was_disconnected = True
                self.disconnected = True
                self.consecutive_failures += 1
                retries += 1
                log.warning("live_feed_disconnected", error=str(exc), retry_in=backoff)
                if self._on_health_event is not None:
                    self._on_health_event("feed_disconnected", {"error": str(exc)})
                if self._max_retries is not None and retries >= self._max_retries:
                    raise
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)

    async def _connect_and_read(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        connector = self._connector
        if connector is None:
            connector = UpstoxV3WebSocketConnector(
                token_store=self._store,
                on_health_event=self._on_health_event,
            )
        self._active_connector = connector
        async for raw in connector(instrument_tokens):  # type: ignore[operator]
            tick = self._decode(raw)
            if tick is not None:
                yield tick

    @staticmethod
    def _decode(raw: dict[str, object]) -> Tick | None:
        """Decode a raw feed message into a validated ``Tick``; rejects non-positive prices."""
        token = raw.get("instrument_token")
        ltp = raw.get("last_price")
        if token is None or ltp is None:
            return None
        px = _as_number(ltp)
        if not math.isfinite(px) or px <= 0:
            return None

        raw_ts = raw.get("timestamp")
        if isinstance(raw_ts, datetime):
            ts = raw_ts if raw_ts.tzinfo is not None else raw_ts.replace(tzinfo=UTC)
        elif isinstance(raw_ts, str):
            try:
                parsed = datetime.fromisoformat(raw_ts)
                ts = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
            except ValueError:
                ts = datetime.now(UTC)
        else:
            ts = datetime.now(UTC)

        raw_ex_ts = raw.get("exchange_timestamp")
        ex_ts: datetime | None = None
        if isinstance(raw_ex_ts, datetime):
            ex_ts = raw_ex_ts if raw_ex_ts.tzinfo is not None else raw_ex_ts.replace(tzinfo=UTC)

        return Tick(
            instrument_token=str(token),
            last_price=px,
            volume=max(0, int(_as_number(raw.get("volume", 0)))),
            timestamp=ts,
            bid_price=max(0.0, _as_number(raw.get("bid_price", 0.0))),
            ask_price=max(0.0, _as_number(raw.get("ask_price", 0.0))),
            bid_qty=max(0, int(_as_number(raw.get("bid_qty", 0)))),
            ask_qty=max(0, int(_as_number(raw.get("ask_qty", 0)))),
            exchange_timestamp=ex_ts,
            volume_traded_today=max(0, int(_as_number(raw.get("volume_traded_today", 0)))),
            atp=max(0.0, _as_number(raw.get("atp", 0.0))),
            close_price=max(0.0, _as_number(raw.get("close_price", 0.0))),
        )


class ResilientLiveDataProvider:
    """Streams from primary WSS v3 provider with automatic quote-poller fallback."""

    def __init__(
        self,
        primary: LiveDataProvider,
        fallback: LiveDataProvider,
        *,
        on_health_event: HealthEventFn | None = None,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._on_health_event = on_health_event
        self.using_fallback: bool = False
        self.active_source: str = "upstox_wss_v3_full"
        self.fallback_activations: int = 0
        self._last_primary_ts: dict[str, datetime] = {}

    def feed_diagnostics(
        self, now: datetime | None = None, *, stale_after_seconds: float = 30.0
    ) -> dict[str, Any]:
        diag_fn = getattr(self._primary, "feed_diagnostics", None)
        base: dict[str, Any] = (
            diag_fn(now, stale_after_seconds=stale_after_seconds)
            if callable(diag_fn)
            else {"data_source": self.active_source}
        )
        base["data_source"] = self.active_source
        base["using_fallback"] = self.using_fallback
        base["fallback_activations"] = self.fallback_activations
        return base

    async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        try:
            self.using_fallback = False
            self.active_source = "upstox_wss_v3_full"
            async for tick in self._primary.stream(instrument_tokens):
                self._last_primary_ts[tick.instrument_token] = tick.timestamp
                yield tick
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - intentional fallback
            self.using_fallback = True
            self.active_source = "upstox_quote_poller_fallback"
            self.fallback_activations += 1
            log.warning("primary_ws_failed_using_poll_fallback", error=str(exc))
            if self._on_health_event is not None:
                self._on_health_event("feed_fallback_active", {"error": str(exc)})
            async for tick in self._fallback.stream(instrument_tokens):
                last_p = self._last_primary_ts.get(tick.instrument_token)
                if last_p is not None and tick.timestamp < last_p:
                    continue
                yield tick


def _as_number(value: object) -> float:
    """Coerce a raw feed value into a float, defaulting to 0.0."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0
