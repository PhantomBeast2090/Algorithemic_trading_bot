"""Live tick provider backed by polling the broker's REST quote endpoint.

A pragmatic alternative to the WebSocket feed (``UpstoxLiveProvider``): it repeatedly
calls ``broker.get_quote`` for each instrument and yields the result as a ``Tick``.
This makes the live engine runnable end-to-end against the Upstox sandbox today
without decoding the binary/proto market-data socket.

Trade-off: latency and granularity are bounded by ``poll_interval`` (a few seconds),
which is fine for candle-based intraday strategies but not for tick-level scalping.
The ``Broker``, ``sleep`` and ``now`` collaborators are injected so the provider is
fully unit-testable with fakes and no network.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any

from backend.logging_config import get_logger
from backend.marketdata.models import Tick
from backtesting.session import session_date
from broker.base import Broker

log = get_logger("marketdata.quote_poller")

_MAX_BACKOFF_SECONDS = 30.0

SleepFn = Callable[[float], Awaitable[None]]
NowFn = Callable[[], datetime]
HealthEventFn = Callable[[str, dict[str, Any]], None]


def _default_now() -> datetime:
    return datetime.now(UTC)


class QuotePollingProvider:
    """Implements ``LiveDataProvider`` by polling ``broker.get_quotes``."""

    def __init__(
        self,
        broker: Broker,
        poll_interval: float = 3.0,
        *,
        sleep: SleepFn | None = None,
        now: NowFn | None = None,
        cumulative_volume: bool = True,
        disconnect_threshold: int = 3,
        on_health_event: HealthEventFn | None = None,
    ) -> None:
        self._broker = broker
        self._poll_interval = poll_interval
        self._sleep = sleep or asyncio.sleep
        self._now = now or _default_now
        self._cumulative_volume = cumulative_volume
        self._disconnect_threshold = max(1, disconnect_threshold)
        self._on_health_event = on_health_event
        self._last_cum_volume: dict[str, tuple[date, int]] = {}
        self.consecutive_failures: int = 0
        self.disconnected: bool = False
        self.last_success_at: datetime | None = None

    def _emit_health(self, event: str, data: dict[str, Any]) -> None:
        if self._on_health_event is not None:
            self._on_health_event(event, data)

    def _compute_volume_delta(self, token: str, raw_volume: int, day: date) -> int:
        if not self._cumulative_volume:
            return raw_volume
        prev = self._last_cum_volume.get(token)
        if prev is None:
            # First poll establishes baseline without injecting full-day cumulative volume.
            self._last_cum_volume[token] = (day, raw_volume)
            return 0
        prev_day, prev_vol = prev
        if day != prev_day:
            self._last_cum_volume[token] = (day, raw_volume)
            return max(0, raw_volume)
        if raw_volume >= prev_vol:
            delta = raw_volume - prev_vol
            self._last_cum_volume[token] = (day, raw_volume)
            return delta
        # Unexpected intraday drop in cumulative volume: emit 0 and re-baseline.
        self._last_cum_volume[token] = (day, raw_volume)
        log.warning(
            "quote_cumulative_volume_drop",
            token=token,
            previous=prev_vol,
            current=raw_volume,
        )
        self._emit_health(
            "data_quality_volume_drop",
            {"token": token, "previous": prev_vol, "current": raw_volume},
        )
        return 0

    async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        """Yield a tick per instrument each poll cycle, forever.

        All instruments are fetched in a single batched ``get_quotes`` call per
        cycle, so API usage is one request per poll regardless of watchlist
        size (a per-symbol loop exhausts Upstox's 30-minute quota mid-session).
        Transient quote failures are logged and retried with capped backoff so a
        single bad response never kills the session; cancellation propagates.
        """
        backoff = self._poll_interval
        while True:
            try:
                quotes = self._broker.get_quotes(instrument_tokens)
                now_ts = self._now()
                if self.consecutive_failures > 0 or self.disconnected:
                    was_disconnected = self.disconnected
                    self.consecutive_failures = 0
                    self.disconnected = False
                    if was_disconnected:
                        log.info("quote_feed_reconnected")
                        self._emit_health("feed_reconnected", {"timestamp": now_ts.isoformat()})
                self.last_success_at = now_ts
                day = session_date(now_ts)

                for quote in quotes:
                    if (
                        not math.isfinite(quote.last_price)
                        or quote.last_price <= 0
                        or quote.volume < 0
                    ):
                        log.warning(
                            "invalid_quote_skipped",
                            token=quote.instrument_token,
                            price=quote.last_price,
                            volume=quote.volume,
                        )
                        self._emit_health(
                            "invalid_quote",
                            {
                                "token": quote.instrument_token,
                                "price": quote.last_price,
                                "volume": quote.volume,
                            },
                        )
                        continue
                    vol_delta = self._compute_volume_delta(
                        quote.instrument_token, quote.volume, day
                    )
                    yield Tick(
                        instrument_token=quote.instrument_token,
                        last_price=quote.last_price,
                        volume=vol_delta,
                        timestamp=now_ts,
                    )
                backoff = self._poll_interval  # healthy cycle: reset backoff
                await self._sleep(self._poll_interval)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - resilience: log and retry
                self.consecutive_failures += 1
                self._emit_health(
                    "feed_poll_error",
                    {
                        "error": str(exc),
                        "consecutive_failures": self.consecutive_failures,
                    },
                )
                if (
                    not self.disconnected
                    and self.consecutive_failures >= self._disconnect_threshold
                ):
                    self.disconnected = True
                    log.error(
                        "quote_feed_disconnected",
                        consecutive_failures=self.consecutive_failures,
                        error=str(exc),
                    )
                    self._emit_health(
                        "feed_disconnected",
                        {
                            "consecutive_failures": self.consecutive_failures,
                            "error": str(exc),
                        },
                    )
                else:
                    log.warning("quote_poll_failed", error=str(exc), retry_in=backoff)
                await self._sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_SECONDS)
