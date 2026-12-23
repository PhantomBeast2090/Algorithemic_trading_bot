"""Concurrent asyncio agent supervisor with heartbeat & fault-isolated restart."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from backend.logging_config import get_logger
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore

log = get_logger("runtime.coordinator")

LoopFactory = Callable[[], Coroutine[Any, Any, None]]


@dataclass(slots=True)
class _SupervisedTask:
    name: str
    coro_factory: LoopFactory
    max_restarts: int = 5
    backoff_seconds: float = 0.5
    state: str = "REGISTERED"
    restarts: int = 0
    errors: int = 0
    events_processed: int = 0
    last_error: str = ""
    last_heartbeat: datetime = field(default_factory=lambda: datetime.now(UTC))
    task: asyncio.Task[None] | None = None


class IntelligenceRuntime:
    """Runs multiple autonomous loops concurrently with recovery & health telemetry."""

    def __init__(
        self,
        *,
        bus: AsyncEventBus,
        store: SQLiteKnowledgeStore | None = None,
        heartbeat_interval_seconds: float = 15.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store or bus.store
        self._hb_interval = max(0.2, float(heartbeat_interval_seconds))
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._workers: dict[str, _SupervisedTask] = {}
        self._running = False
        self._hb_task: asyncio.Task[None] | None = None

    @property
    def bus(self) -> AsyncEventBus:
        return self._bus

    def register_loop(
        self,
        name: str,
        coro_factory: LoopFactory,
        *,
        max_restarts: int = 5,
        backoff_seconds: float = 0.5,
    ) -> None:
        """Register an async worker loop (e.g. Loop A DataHub poller)."""
        self._workers[name] = _SupervisedTask(
            name=name,
            coro_factory=coro_factory,
            max_restarts=max_restarts,
            backoff_seconds=max(0.05, float(backoff_seconds)),
            last_heartbeat=self._now_fn(),
        )

    def record_agent_heartbeat(
        self,
        agent_name: str,
        *,
        state: str = "RUNNING",
        events_processed: int = 0,
        errors: int = 0,
        last_error: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        now = self._now_fn()
        if self._store is not None:
            self._store.upsert_agent_health(
                agent_name=agent_name,
                state=state,
                last_heartbeat=now,
                events_processed=events_processed,
                errors=errors,
                restarts=self._workers[agent_name].restarts if agent_name in self._workers else 0,
                last_error=last_error,
                details=details,
            )

    async def _supervise(self, worker: _SupervisedTask) -> None:
        while self._running:
            worker.state = "RUNNING"
            worker.last_heartbeat = self._now_fn()
            self.record_agent_heartbeat(
                worker.name,
                state="RUNNING",
                events_processed=worker.events_processed,
                errors=worker.errors,
                last_error=worker.last_error,
            )
            try:
                await worker.coro_factory()
                worker.state = "COMPLETED"
                self.record_agent_heartbeat(
                    worker.name,
                    state="COMPLETED",
                    events_processed=worker.events_processed,
                    errors=worker.errors,
                    last_error=worker.last_error,
                )
                return
            except asyncio.CancelledError:
                worker.state = "STOPPED"
                self.record_agent_heartbeat(
                    worker.name,
                    state="STOPPED",
                    events_processed=worker.events_processed,
                    errors=worker.errors,
                    last_error=worker.last_error,
                )
                raise
            except Exception as exc:  # noqa: BLE001 - isolate worker failures
                worker.errors += 1
                worker.last_error = str(exc)
                worker.state = "FAILED"
                log.warning(
                    "supervised_loop_crashed",
                    loop=worker.name,
                    errors=worker.errors,
                    restarts=worker.restarts,
                    error=str(exc),
                )
                self.record_agent_heartbeat(
                    worker.name,
                    state="FAILED",
                    events_processed=worker.events_processed,
                    errors=worker.errors,
                    last_error=worker.last_error,
                )
                await self._bus.publish(
                    build_event(
                        EventType.AGENT_ERROR,
                        source_agent=worker.name,
                        priority=EventPriority.HIGH,
                        ttl_seconds=300.0,
                        payload={"error": str(exc), "restarts": worker.restarts},
                        now=self._now_fn(),
                    )
                )
                if worker.restarts >= worker.max_restarts or not self._running:
                    return
                delay = min(15.0, worker.backoff_seconds * (2**worker.restarts))
                worker.restarts += 1
                await asyncio.sleep(delay)

    async def _heartbeat_loop(self) -> None:
        while self._running:
            now = self._now_fn()
            for w in self._workers.values():
                if w.state == "RUNNING":
                    w.last_heartbeat = now
                    self.record_agent_heartbeat(
                        w.name,
                        state=w.state,
                        events_processed=w.events_processed,
                        errors=w.errors,
                        last_error=w.last_error,
                    )
            await asyncio.sleep(self._hb_interval)

    async def start(self, *, recover_events: bool = True) -> None:
        if self._running:
            return
        self._running = True
        await self._bus.start(recover=recover_events)
        await self._bus.publish(
            build_event(
                EventType.RUNTIME_STARTED,
                source_agent="intelligence_runtime",
                priority=EventPriority.LOW,
                payload={"loops": sorted(self._workers)},
                now=self._now_fn(),
            )
        )
        for worker in self._workers.values():
            worker.task = asyncio.create_task(
                self._supervise(worker), name=f"loop_{worker.name}"
            )
        self._hb_task = asyncio.create_task(self._heartbeat_loop(), name="runtime_heartbeat")

    async def stop(self, *, drain_timeout: float = 3.0) -> None:
        if not self._running:
            return
        self._running = False
        if self._hb_task is not None:
            self._hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._hb_task
            self._hb_task = None

        for worker in self._workers.values():
            if worker.task is not None and not worker.task.done():
                worker.task.cancel()
        for worker in self._workers.values():
            if worker.task is not None:
                with contextlib.suppress(asyncio.CancelledError):
                    await worker.task
                worker.task = None

        await self._bus.publish(
            build_event(
                EventType.RUNTIME_STOPPED,
                source_agent="intelligence_runtime",
                priority=EventPriority.LOW,
                now=self._now_fn(),
            )
        )
        await self._bus.stop(drain_timeout=drain_timeout)

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "bus_stats": self._bus.stats().to_dict(),
            "queue_size": self._bus.queue_size(),
            "loops": {
                name: {
                    "state": w.state,
                    "restarts": w.restarts,
                    "errors": w.errors,
                    "last_error": w.last_error,
                    "last_heartbeat": w.last_heartbeat.isoformat(),
                }
                for name, w in sorted(self._workers.items())
            },
        }
