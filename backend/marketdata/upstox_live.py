"""Live tick provider backed by the Upstox market data WebSocket feed.

Streams ticks and reconnects with exponential backoff on transient drops.
The exact binary/proto framing of the Upstox feed is decoded in a helper so it
can be adjusted without touching the streaming/reconnect logic. Requires a
valid access token (see broker.token_store).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from backend.logging_config import get_logger
from backend.marketdata.models import Tick
from broker.token_store import TokenStore

log = get_logger("marketdata.upstox_live")

_MAX_BACKOFF_SECONDS = 30.0

HealthEventFn = Callable[[str, dict[str, Any]], None]


class UpstoxLiveProvider:
    """Implements LiveDataProvider over the Upstox WebSocket feed.

    A ``connector`` callable is injected to open the socket, which keeps this
    class testable (tests provide a fake async connector).
    """

    def __init__(
        self,
        token_store: TokenStore | None = None,
        connector: object | None = None,
        *,
        on_health_event: HealthEventFn | None = None,
    ) -> None:
        self._store = token_store or TokenStore()
        self._connector = connector
        self._on_health_event = on_health_event

    async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        backoff = 1.0
        was_disconnected = False
        while True:
            try:
                async for tick in self._connect_and_read(instrument_tokens):
                    backoff = 1.0  # reset after a healthy read
                    if was_disconnected:
                        was_disconnected = False
                        if self._on_health_event is not None:
                            self._on_health_event("feed_reconnected", {})
                    yield tick
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - resilience: log and retry
                was_disconnected = True
                log.warning("live_feed_disconnected", error=str(exc), retry_in=backoff)
                if self._on_health_event is not None:
                    self._on_health_event("feed_disconnected", {"error": str(exc)})
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)

    async def _connect_and_read(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        if self._connector is None:
            raise RuntimeError(
                "No WebSocket connector configured. Inject one, or wire the "
                "Upstox feed connector before streaming."
            )
        # The connector yields raw messages; we decode each into a Tick.
        async for raw in self._connector(instrument_tokens):  # type: ignore[operator]
            tick = self._decode(raw)
            if tick is not None:
                yield tick

    @staticmethod
    def _decode(raw: dict[str, object]) -> Tick | None:
        """Decode a raw feed message into a Tick. Returns None if not a quote."""
        token = raw.get("instrument_token")
        ltp = raw.get("last_price")
        if token is None or ltp is None:
            return None
        return Tick(
            instrument_token=str(token),
            last_price=float(_as_number(ltp)),
            volume=int(_as_number(raw.get("volume", 0))),
            timestamp=datetime.now(UTC),
        )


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
