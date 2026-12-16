"""Tests for the Upstox live provider using a fake connector (no network)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from backend.marketdata.models import Tick
from backend.marketdata.upstox_live import UpstoxLiveProvider


@pytest.mark.asyncio
async def test_stream_decodes_ticks_from_connector() -> None:
    messages = [
        {"instrument_token": "TCS", "last_price": 100.0, "volume": 5},
        {"not_a_quote": True},
        {"instrument_token": "TCS", "last_price": 101.5, "volume": 3},
    ]

    async def fake_connector(tokens: list[str]) -> AsyncIterator[dict[str, object]]:
        for msg in messages:
            yield msg

    provider = UpstoxLiveProvider(connector=fake_connector)

    ticks: list[Tick] = []
    async for tick in provider.stream(["TCS"]):
        ticks.append(tick)
        if len(ticks) == 2:  # only two valid quotes; stop before reconnect loop
            break

    assert [t.last_price for t in ticks] == [100.0, 101.5]
    assert ticks[0].instrument_token == "TCS"
