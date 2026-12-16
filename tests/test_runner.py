"""Tests for the live session runner using fakes (no network)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.runner import run_live
from backend.engine.state_store import StateStore
from backend.marketdata.models import Interval, Tick
from broker.models import Order, OrderRequest, OrderSide, OrderStatus, OrderType, ProductType
from risk.manager import RiskManager, SizingConfig
from strategies.base import Signal, SignalType, Strategy


class _FakeBroker:
    def __init__(self) -> None:
        self.placed: list[OrderRequest] = []

    def place_order(self, request: OrderRequest) -> Order:
        self.placed.append(request)
        return Order(
            order_id=f"OID{len(self.placed)}",
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            status=OrderStatus.COMPLETE,
            average_price=100.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )

    def cancel_order(self, order_id: str) -> Order: ...  # pragma: no cover
    def modify_order(self, order_id: str, **kwargs: object) -> Order: ...  # pragma: no cover
    def get_order(self, order_id: str) -> Order: ...  # pragma: no cover
    def get_positions(self) -> list: ...  # pragma: no cover
    def get_funds(self): ...  # pragma: no cover
    def get_quote(self, instrument_token: str): ...  # pragma: no cover


class _ScriptedStrategy(Strategy):
    name = "scripted"

    def __init__(self) -> None:
        self._n = 0

    def reset(self) -> None:
        self._n = 0

    def on_candle(self, candle) -> Signal:
        self._n += 1
        if self._n == 2:
            return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close)
        if self._n == 4:
            return Signal(SignalType.EXIT_LONG, candle.instrument_token, candle.close)
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)


class _FiniteProvider:
    def __init__(self, prices: list[float]) -> None:
        self._prices = prices

    async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
        for i, price in enumerate(self._prices):
            yield Tick("T", price, 100, base + timedelta(minutes=i))


class _InfiniteProvider:
    async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
        i = 0
        while True:
            yield Tick("T", 100.0, 100, datetime(2026, 7, 11, 9, 15, tzinfo=UTC))
            i += 1
            await asyncio.sleep(0.001)


def _engine(tmp_path: Path) -> tuple[LiveTradingEngine, _FakeBroker]:
    broker = _FakeBroker()
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_ScriptedStrategy(),
        risk=RiskManager(
            starting_equity=100_000,
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000,
        # Isolated store: must not restore the repo's real .state file.
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
    )
    return engine, broker


@pytest.mark.asyncio
async def test_runner_drives_engine_to_completion(tmp_path: Path) -> None:
    engine, broker = _engine(tmp_path)
    provider = _FiniteProvider([100, 102, 104, 106, 108, 110])
    events: list[tuple[str, dict[str, object]]] = []

    summary = await run_live(
        engine=engine,
        provider=provider,
        instrument_tokens=["T"],
        status_every=2,
        event_handler=lambda event, data: events.append((event, data)),
    )

    assert summary.ticks_processed == 6
    assert any(event == "status" for event, _ in events)
    sides = [r.side for r in broker.placed]
    assert OrderSide.BUY in sides and OrderSide.SELL in sides


@pytest.mark.asyncio
async def test_runner_respects_duration_bound(tmp_path: Path) -> None:
    engine, _ = _engine(tmp_path)
    provider = _InfiniteProvider()

    summary = await run_live(
        engine=engine,
        provider=provider,
        instrument_tokens=["T"],
        status_every=0,
        duration=0.05,
    )

    # It stopped on the duration bound rather than running forever.
    assert summary.ticks_processed > 0
