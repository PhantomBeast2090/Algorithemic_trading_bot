"""Tests for the live trading engine using a fake broker (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.state_store import StateStore
from backend.marketdata.models import Interval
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

    # Unused protocol methods for this test.
    def cancel_order(self, order_id: str) -> Order: ...  # pragma: no cover
    def modify_order(self, order_id: str, **kwargs: object) -> Order: ...  # pragma: no cover
    def get_order(self, order_id: str) -> Order: ...  # pragma: no cover
    def get_positions(self) -> list: ...  # pragma: no cover
    def get_funds(self): ...  # pragma: no cover
    def get_quote(self, instrument_token: str): ...  # pragma: no cover


class _ScriptedStrategy(Strategy):
    """Emits ENTER on the 2nd candle, EXIT on the 4th."""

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


def _feed(engine: LiveTradingEngine, prices: list[float]) -> None:
    base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
    # One tick per minute; 1-minute interval means each tick closes a candle.
    for i, p in enumerate(prices):
        engine.on_tick("T", p, 100, base + timedelta(minutes=i))


def test_engine_enters_and_exits(tmp_path: Path) -> None:
    broker = _FakeBroker()
    events: list[tuple[str, dict[str, object]]] = []
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_ScriptedStrategy(),
        risk=RiskManager(
            starting_equity=100_000,
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
        event_handler=lambda event, data: events.append((event, data)),
    )
    # Rising prices so ATR>0 by the time ENTER fires; extra candles to flush.
    _feed(engine, [100, 102, 104, 106, 108, 110])

    sides = [r.side for r in broker.placed]
    assert OrderSide.BUY in sides
    assert OrderSide.SELL in sides
    assert any(event == "position_opened" for event, _ in events)
    assert any(event == "position_closed" for event, _ in events)


def test_engine_restores_state(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    store = StateStore(state_path)
    from backend.engine.portfolio import OpenPosition, Portfolio

    pf = Portfolio.new(100_000)
    pf.open(OpenPosition("T", quantity=7, entry_price=100, stop_price=95), cost=0.0)
    store.save(pf)

    engine = LiveTradingEngine(
        broker=_FakeBroker(),
        strategy=_ScriptedStrategy(),
        risk=RiskManager(starting_equity=100_000),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(state_path),
    )
    assert engine.portfolio.has_position("T")
    assert engine.portfolio.positions["T"].quantity == 7


def test_atr_is_tracked_per_instrument(tmp_path: Path) -> None:
    # Interleaved candles from two instruments at very different price levels
    # must not contaminate each other's ATR (a shared ATR would produce a true
    # range spanning both price levels, e.g. ~1230 here).
    engine = LiveTradingEngine(
        broker=_FakeBroker(),
        strategy=_ScriptedStrategy(),
        risk=RiskManager(starting_equity=100_000),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
    )
    atrs: dict[str, float] = {}

    def _capture(event: str, data: dict[str, object]) -> None:
        if event == "candle" and data.get("atr") is not None:
            atrs[str(data["token"])] = float(data["atr"])  # last seen per token

    engine._event_handler = _capture

    base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
    prices = {"BIG": [1300.0, 1301.0, 1302.0, 1303.0], "SMALL": [70.0, 70.5, 70.3, 70.6]}
    for i in range(4):
        for token, series in prices.items():
            engine.on_tick(token, series[i], 100, base + timedelta(minutes=i))

    # Each ATR should be on the order of its own instrument's bar range (<~5),
    # nowhere near the ~1230 cross-instrument gap.
    assert atrs and all(value < 5.0 for value in atrs.values()), atrs
