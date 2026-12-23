"""Lightweight persistent asyncio EventBus backed by SQLite WAL."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from agents.contracts import EventEnvelope, EventHandler
from backend.logging_config import get_logger
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore

log = get_logger("runtime.event_bus")


def _as_utc(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


@dataclass(slots=True)
class BusStats:
    published: int = 0
    dispatched: int = 0
    dedup_dropped: int = 0
    expired_dropped: int = 0
    handler_errors: int = 0
    recovered: int = 0
    dead_lettered: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


class AsyncEventBus:
    """Priority-ordered, deduplicating, WAL-persisted asynchronous event bus."""

    def __init__(
        self,
        *,
        store: SQLiteKnowledgeStore | None = None,
        dedup_window_seconds: float = 30.0,
        handler_timeout_seconds: float = 10.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._dedup_window = max(0.0, float(dedup_window_seconds))
        self._handler_timeout = max(0.1, float(handler_timeout_seconds))
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

        self._queue: asyncio.PriorityQueue[tuple[int, int, EventEnvelope]] = (
            asyncio.PriorityQueue()
        )
        self._subscribers: dict[str, list[EventHandler]] = defaultdict(list)
        self._dedup_seen: dict[str, datetime] = {}
        self._seq = 0
        self._running = False
        self._worker_task: asyncio.Task[None] | None = None
        self._stats = BusStats()

    @property
    def store(self) -> SQLiteKnowledgeStore | None:
        return self._store

    def stats(self) -> BusStats:
        return self._stats

    def queue_size(self) -> int:
        return self._queue.qsize()

    def subscribe(self, event_type: str | EventType, handler: EventHandler) -> None:
        key = event_type.value if isinstance(event_type, EventType) else str(event_type)
        if handler not in self._subscribers[key]:
            self._subscribers[key].append(handler)

    def _prune_dedup_cache(self, now: datetime) -> None:
        if self._dedup_window <= 0:
            self._dedup_seen.clear()
            return
        cutoff_ts = now.timestamp() - self._dedup_window
        stale = [k for k, ts in self._dedup_seen.items() if ts.timestamp() < cutoff_ts]
        for k in stale:
            self._dedup_seen.pop(k, None)

    def _is_expired(self, event: EventEnvelope, now: datetime) -> bool:
        if event.expires_at is None:
            return False
        return _as_utc(event.expires_at) <= _as_utc(now)

    async def publish(self, event: EventEnvelope) -> bool:
        """Persist and enqueue ``event``; drops duplicates and expired events safely."""
        now = _as_utc(self._now_fn())
        if self._is_expired(event, now):
            self._stats.expired_dropped += 1
            if self._store is not None:
                self._store._upsert_event(
                    event,
                    status="EXPIRED",
                    attempts=0,
                    last_error="expired_before_publish",
                )
            return False

        if event.dedup_key and self._dedup_window > 0:
            self._prune_dedup_cache(now)
            in_mem = event.dedup_key in self._dedup_seen
            in_db = (
                self._store.has_recent_dedup_key(
                    event.dedup_key, window_seconds=self._dedup_window, now=now
                )
                if (not in_mem and self._store is not None)
                else False
            )
            if in_mem or in_db:
                self._stats.dedup_dropped += 1
                return False
            self._dedup_seen[event.dedup_key] = _as_utc(event.timestamp)

        if self._store is not None:
            self._store.enqueue_event(event)

        self._seq += 1
        await self._queue.put((int(event.priority), self._seq, event))
        self._stats.published += 1
        return True

    async def recover_pending(self) -> int:
        """Reload un-dispatched ``PENDING`` events from SQLite WAL after restart."""
        if self._store is None:
            return 0
        now = _as_utc(self._now_fn())
        pending = self._store.load_pending_events()
        recovered = 0
        for ev in pending:
            if self._is_expired(ev, now):
                self._stats.expired_dropped += 1
                self._store.mark_event_status(
                    ev.event_id, "EXPIRED", attempts=0, last_error="expired_on_recovery"
                )
                continue
            self._seq += 1
            await self._queue.put((int(ev.priority), self._seq, ev))
            if ev.dedup_key:
                self._dedup_seen[ev.dedup_key] = _as_utc(ev.timestamp)
            recovered += 1
        self._stats.recovered += recovered
        return recovered

    async def start(self, *, recover: bool = True) -> int:
        """Recover pending WAL events (optional) and start background dispatch loop."""
        recovered = await self.recover_pending() if recover else 0
        if not self._running:
            self._running = True
            self._worker_task = asyncio.create_task(self._dispatch_loop(), name="event_bus_loop")
        return recovered

    async def stop(self, *, drain_timeout: float = 2.0) -> None:
        """Drain remaining queued events up to ``drain_timeout`` and stop loop cleanly."""
        if not self._running:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._queue.join(), timeout=drain_timeout)
        self._running = False
        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None

    async def drain(self, *, timeout: float = 5.0) -> None:
        """Wait until all currently queued events finish handler execution."""
        await asyncio.wait_for(self._queue.join(), timeout=timeout)

    async def _invoke_handler(
        self, handler: EventHandler, event: EventEnvelope
    ) -> Exception | None:
        try:
            res = handler(event)
            if inspect.isawaitable(res):
                await asyncio.wait_for(res, timeout=self._handler_timeout)
            return None
        except Exception as exc:  # noqa: BLE001 - isolate subscriber exceptions
            return exc

    async def _dispatch_one(self, event: EventEnvelope) -> None:
        now = _as_utc(self._now_fn())
        if self._is_expired(event, now):
            self._stats.expired_dropped += 1
            if self._store is not None:
                self._store.mark_event_status(
                    event.event_id, "EXPIRED", attempts=0, last_error="expired_in_queue"
                )
            return

        handlers = list(self._subscribers.get(event.event_type, [])) + list(
            self._subscribers.get("*", [])
        )
        errors: list[str] = []
        if handlers:
            results = await asyncio.gather(
                *(self._invoke_handler(h, event) for h in handlers),
                return_exceptions=True,
            )
            for idx, outcome in enumerate(results):
                if isinstance(outcome, BaseException):
                    self._stats.handler_errors += 1
                    err_msg = f"{getattr(handlers[idx], '__qualname__', 'handler')}: {outcome}"
                    errors.append(err_msg)
                    log.warning(
                        "event_handler_failed",
                        event_id=event.event_id,
                        event_type=event.event_type,
                        error=err_msg,
                    )

        self._stats.dispatched += 1
        if errors:
            all_failed = len(errors) == len(handlers)
            status = "DEAD_LETTER" if all_failed else "PARTIAL_ERROR"
            if all_failed:
                self._stats.dead_lettered += 1
            if self._store is not None:
                self._store.mark_event_status(
                    event.event_id,
                    status,
                    attempts=1,
                    last_error="; ".join(errors)[:500],
                )
            if event.event_type != EventType.AGENT_ERROR.value:
                await self.publish(
                    build_event(
                        EventType.AGENT_ERROR,
                        source_agent="event_bus",
                        instrument=event.instrument,
                        priority=EventPriority.HIGH,
                        ttl_seconds=300.0,
                        payload={
                            "failed_event_id": event.event_id,
                            "failed_event_type": event.event_type,
                            "errors": errors,
                        },
                        now=now,
                    )
                )
        elif self._store is not None:
            self._store.mark_event_status(
                event.event_id, "DISPATCHED", attempts=1, last_error=""
            )

    async def _dispatch_loop(self) -> None:
        while self._running:
            _, _, event = await self._queue.get()
            try:
                await self._dispatch_one(event)
            finally:
                self._queue.task_done()
