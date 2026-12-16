"""Tests for the REST quote-polling live provider (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.marketdata.models import Tick
from backend.marketdata.quote_poller import QuotePollingProvider
from broker.models import Quote


class _FakeBroker:
    """Serves scripted quotes; can raise once to exercise backoff/retry.

    ``calls`` counts poll cycles (one batched ``get_quotes`` call each).
    """

    def __init__(
        self,
        prices: list[float],
        fail_on: set[int] | None = None,
        volumes: list[int] | None = None,
    ) -> None:
        self._prices = prices
        self._fail_on = fail_on or set()
        self._volumes = volumes
        self.calls = 0

    def get_quote(self, instrument_token: str) -> Quote:
        return self.get_quotes([instrument_token])[0]

    def get_quotes(self, instrument_tokens: list[str]) -> list[Quote]:
        idx = self.calls
        self.calls += 1
        if idx in self._fail_on:
            raise RuntimeError("transient quote error")
        price = self._prices[min(idx, len(self._prices) - 1)]
        vol = (
            self._volumes[min(idx, len(self._volumes) - 1)]
            if self._volumes is not None
            else 10
        )
        return [
            Quote(
                instrument_token=token,
                last_price=price,
                volume=vol,
                timestamp=datetime.now(UTC),
            )
            for token in instrument_tokens
        ]

    # Unused protocol methods.
    def place_order(self, request): ...  # pragma: no cover
    def cancel_order(self, order_id): ...  # pragma: no cover
    def modify_order(self, order_id, **kwargs): ...  # pragma: no cover
    def get_order(self, order_id): ...  # pragma: no cover
    def get_positions(self): ...  # pragma: no cover
    def get_funds(self): ...  # pragma: no cover


async def _noop_sleep(_seconds: float) -> None:
    return None


async def _take(provider: QuotePollingProvider, tokens: list[str], n: int) -> list[Tick]:
    out: list[Tick] = []
    async for tick in provider.stream(tokens):
        out.append(tick)
        if len(out) == n:
            break
    return out


@pytest.mark.asyncio
async def test_polls_quotes_into_ticks() -> None:
    broker = _FakeBroker(prices=[100.0, 101.0, 102.0])
    provider = QuotePollingProvider(broker, poll_interval=0.0, sleep=_noop_sleep)

    ticks = await _take(provider, ["TCS"], 3)

    assert [t.last_price for t in ticks] == [100.0, 101.0, 102.0]
    assert all(t.instrument_token == "TCS" for t in ticks)


@pytest.mark.asyncio
async def test_transient_error_is_retried_not_fatal() -> None:
    # First call raises; provider should log, back off, then keep streaming.
    broker = _FakeBroker(prices=[100.0, 105.0], fail_on={0})
    provider = QuotePollingProvider(broker, poll_interval=0.0, sleep=_noop_sleep)

    ticks = await _take(provider, ["TCS"], 1)

    assert ticks[0].last_price == 105.0
    assert broker.calls >= 2  # failed once, then succeeded


@pytest.mark.asyncio
async def test_multiple_symbols_yield_per_cycle() -> None:
    broker = _FakeBroker(prices=[50.0])
    provider = QuotePollingProvider(broker, poll_interval=0.0, sleep=_noop_sleep)

    ticks = await _take(provider, ["A", "B"], 2)

    assert [t.instrument_token for t in ticks] == ["A", "B"]


@pytest.mark.asyncio
async def test_cumulative_volume_converted_to_deltas_and_drops_handled() -> None:
    broker = _FakeBroker(
        prices=[100.0, 100.5, 101.0, 101.2, 101.5],
        volumes=[1000, 1250, 1400, 200, 260],
    )
    events: list[tuple[str, dict[str, object]]] = []
    times = [
        datetime(2026, 7, 13, 4, 0, tzinfo=UTC) + timedelta(seconds=i * 3)
        for i in range(5)
    ]
    idx = 0

    def _clock() -> datetime:
        nonlocal idx
        val = times[min(idx, len(times) - 1)]
        idx += 1
        return val

    provider = QuotePollingProvider(
        broker,
        poll_interval=0.0,
        sleep=_noop_sleep,
        now=_clock,
        cumulative_volume=True,
        on_health_event=lambda e, d: events.append((e, d)),
    )
    ticks = await _take(provider, ["TCS"], 5)

    assert [t.volume for t in ticks] == [0, 250, 150, 0, 60]
    assert any(e == "data_quality_volume_drop" for e, _ in events)


@pytest.mark.asyncio
async def test_disconnect_reconnect_and_invalid_quote_health_events() -> None:
    broker = _FakeBroker(prices=[0.0, 0.0, 0.0, 0.0, 102.0], fail_on={0, 1, 2})
    events: list[tuple[str, dict[str, object]]] = []
    provider = QuotePollingProvider(
        broker,
        poll_interval=0.0,
        sleep=_noop_sleep,
        disconnect_threshold=3,
        on_health_event=lambda e, d: events.append((e, d)),
    )
    ticks = await _take(provider, ["TCS"], 1)

    assert len(ticks) == 1
    assert ticks[0].last_price == 102.0
    names = [e for e, _ in events]
    assert "feed_disconnected" in names
    assert "feed_reconnected" in names
    assert "invalid_quote" in names
