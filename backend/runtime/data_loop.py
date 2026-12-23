"""Loop A: Continuous Market Data Acquisition Loop.

Continuously pulls validated multi-asset observations through ``LiveMarketDataHub``,
optionally aggregates live Upstox WebSocket v3 ticks into candles, persists
``DataSourceHealth`` to ``SQLiteKnowledgeStore``, and emits typed events onto
``AsyncEventBus`` without ever making autonomous trading decisions.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from backend.logging_config import get_logger
from backend.marketdata.aggregator import CandleAggregator
from backend.marketdata.base import LiveDataProvider
from backend.marketdata.hub import LiveMarketDataHub, MarketObservationBundle
from backend.marketdata.models import Candle, Interval
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore
from strategies.portfolio.base import DEFAULT_BENCHMARK, DEFAULT_SAFE_HAVEN

log = get_logger("runtime.data_loop")


class DataAcquisitionLoop:
    """Loop A: Acquires, validates, and publishes market observations & feed health."""

    name = "loop_a_data_acquisition"

    def __init__(
        self,
        *,
        hub: LiveMarketDataHub,
        bus: AsyncEventBus,
        universe_symbols: list[str],
        store: SQLiteKnowledgeStore | None = None,
        benchmark_symbol: str = DEFAULT_BENCHMARK,
        safe_haven_symbol: str | None = DEFAULT_SAFE_HAVEN,
        poll_interval_seconds: float = 30.0,
        max_quote_age_seconds: float = 120.0,
        enforce_freshness: bool = True,
        lookback_days: int = 300,
        live_provider: LiveDataProvider | None = None,
        ws_tokens: list[str] | None = None,
        ws_interval: Interval = Interval.ONE_MINUTE,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._hub = hub
        self._bus = bus
        self._store = store or bus.store
        self._universe = list(universe_symbols)
        self._benchmark = benchmark_symbol
        self._safe_haven = safe_haven_symbol
        self._poll_seconds = max(0.05, float(poll_interval_seconds))
        self._max_quote_age = float(max_quote_age_seconds)
        self._enforce_freshness = bool(enforce_freshness)
        self._lookback_days = int(lookback_days)
        self._live_provider = live_provider
        self._ws_tokens = list(ws_tokens or [])
        self._ws_interval = ws_interval
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

        self._prev_health_status: str = "HEALTHY"
        self._latest_bundle: MarketObservationBundle | None = None
        self._ticks_processed = 0
        self._polls_completed = 0

    @property
    def latest_bundle(self) -> MarketObservationBundle | None:
        return self._latest_bundle

    async def poll_once(self) -> MarketObservationBundle:
        """Execute one synchronous DataHub observation cycle cleanly in a worker thread."""
        bundle = await asyncio.to_thread(
            self._hub.fetch_market_observation,
            self._universe,
            benchmark_symbol=self._benchmark,
            safe_haven_symbol=self._safe_haven,
            lookback_days=self._lookback_days,
            max_quote_age_seconds=self._max_quote_age,
            enforce_freshness=self._enforce_freshness,
        )
        self._latest_bundle = bundle
        self._polls_completed += 1
        now = bundle.timestamp

        if self._store is not None:
            self._store.upsert_data_source_health(
                provider=bundle.health.provider,
                status=bundle.health.status,
                fresh_ratio=bundle.health.fresh_ratio,
                stale_count=bundle.health.stale_count,
                missing_count=bundle.health.missing_count,
                last_checked=bundle.health.last_checked,
                last_error=bundle.health.last_error,
                details=bundle.health.details,
            )

        # Health transition events (HEALTHY <-> DEGRADED / OUTAGE)
        if bundle.health.status != "HEALTHY" and self._prev_health_status == "HEALTHY":
            await self._bus.publish(
                build_event(
                    EventType.DATA_SOURCE_DEGRADED,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key=f"data_degraded:{bundle.health.status}",
                    ttl_seconds=300.0,
                    payload={
                        "provider": bundle.health.provider,
                        "status": bundle.health.status,
                        "fresh_ratio": bundle.health.fresh_ratio,
                        "stale_count": bundle.health.stale_count,
                        "missing_count": bundle.health.missing_count,
                        "error": bundle.health.last_error,
                    },
                    now=now,
                )
            )
        elif bundle.health.status == "HEALTHY" and self._prev_health_status != "HEALTHY":
            await self._bus.publish(
                build_event(
                    EventType.DATA_SOURCE_RECOVERED,
                    source_agent=self.name,
                    priority=EventPriority.HIGH,
                    dedup_key="data_recovered",
                    ttl_seconds=300.0,
                    payload={
                        "provider": bundle.health.provider,
                        "fresh_ratio": bundle.health.fresh_ratio,
                    },
                    now=now,
                )
            )
        self._prev_health_status = bundle.health.status

        # Always emit observation-ready event carrying bundle reference so Loop B evolves state.
        await self._bus.publish(
            build_event(
                EventType.MARKET_SNAPSHOT_READY,
                source_agent=self.name,
                priority=EventPriority.NORMAL,
                ttl_seconds=max(30.0, self._poll_seconds * 3.0),
                payload={
                    "bundle": bundle,
                    "benchmark": bundle.benchmark_symbol,
                    "fresh_ratio": bundle.health.fresh_ratio,
                    "health_status": bundle.health.status,
                    "polls": self._polls_completed,
                },
                now=now,
            )
        )
        return bundle

    async def _run_ws_stream(self) -> None:
        if self._live_provider is None or not self._ws_tokens:
            return
        loop = asyncio.get_running_loop()

        def _on_candle(candle: Candle) -> None:
            evt = build_event(
                EventType.MARKET_CANDLE_CLOSED,
                source_agent=self.name,
                instrument=candle.instrument_token,
                priority=EventPriority.HIGH,
                dedup_key=f"candle:{candle.instrument_token}:{candle.start_time.isoformat()}",
                ttl_seconds=300.0,
                payload={
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume,
                    "interval": candle.interval.value,
                    "start_time": candle.start_time.isoformat(),
                },
                now=self._now_fn(),
            )
            loop.create_task(self._bus.publish(evt))

        aggregator = CandleAggregator(self._ws_interval, _on_candle)
        async for tick in self._live_provider.stream(self._ws_tokens):
            self._ticks_processed += 1
            aggregator.add_tick(tick)
            await self._bus.publish(
                build_event(
                    EventType.MARKET_TICK_RECEIVED,
                    source_agent=self.name,
                    instrument=tick.instrument_token,
                    priority=EventPriority.NORMAL,
                    ttl_seconds=30.0,
                    payload={
                        "last_price": tick.last_price,
                        "volume": tick.volume,
                        "tick_timestamp": tick.timestamp.isoformat(),
                    },
                    now=self._now_fn(),
                )
            )

    async def run(self, *, max_cycles: int | None = None) -> None:
        """Continuously poll DataHub (and optional WebSocket stream) until cancelled."""
        ws_task: asyncio.Task[None] | None = None
        if self._live_provider is not None and self._ws_tokens:
            ws_task = asyncio.create_task(self._run_ws_stream(), name="loop_a_ws_stream")
        try:
            cycles = 0
            while max_cycles is None or cycles < max_cycles:
                await self.poll_once()
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                await asyncio.sleep(self._poll_seconds)
        finally:
            if ws_task is not None:
                ws_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ws_task

    def telemetry(self) -> dict[str, Any]:
        return {
            "polls_completed": self._polls_completed,
            "ticks_processed": self._ticks_processed,
            "health_status": self._prev_health_status,
        }
