"""End-to-end integration tests for Phase 3 execution reliability."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.monitoring import ExecutionMonitor
from backend.engine.order_manager import OrderManager, OrderManagerConfig
from backend.engine.reconciler import PositionReconciler
from backend.engine.runner import run_live
from backend.engine.state_store import StateStore
from backend.marketdata.models import Candle, Interval, Tick
from backtesting.costs import CostModel
from broker.models import (
    FillSource,
    Funds,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    ProductType,
    Quote,
)
from risk.kill_switch import KillSwitch
from risk.limits import HaltReason, RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import Signal, SignalType, Strategy


class _FlexibleBroker:
    is_sandbox = True

    def __init__(self) -> None:
        self.placed: list[OrderRequest] = []
        self.orders: dict[str, Order] = {}
        self.next_order_behavior: list[Order] = []
        self.poll_updates: dict[str, list[Order]] = {}
        self.broker_positions: list[Position] = []

    def place_order(self, request: OrderRequest) -> Order:
        self.placed.append(request)
        if self.next_order_behavior:
            tmpl = self.next_order_behavior.pop(0)
            o = Order(
                order_id=tmpl.order_id or f"BRK-{len(self.placed)}",
                instrument_token=request.instrument_token,
                side=request.side,
                quantity=request.quantity,
                filled_quantity=tmpl.filled_quantity,
                status=tmpl.status,
                average_price=tmpl.average_price,
                order_type=request.order_type,
                product=request.product,
                tag=request.client_order_id or request.tag,
                client_order_id=request.client_order_id,
                status_message=tmpl.status_message,
            )
            self.orders[o.order_id] = o
            return o
        oid = f"BRK-{len(self.placed)}"
        o = Order(
            order_id=oid,
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=0,
            status=OrderStatus.PENDING,
            average_price=0.0,
            order_type=request.order_type,
            product=request.product,
            tag=request.client_order_id or request.tag,
            client_order_id=request.client_order_id,
            fill_source=FillSource.SIMULATED,
            broker_status_raw="open pending",
        )
        self.orders[oid] = o
        return o

    def get_order(self, order_id: str) -> Order:
        updates = self.poll_updates.get(order_id)
        if updates:
            nxt = updates.pop(0)
            self.orders[order_id] = nxt
            return nxt
        return self.orders[order_id]

    def get_orders(self) -> list[Order]:
        return list(self.orders.values())

    def get_positions(self) -> list[Position]:
        return list(self.broker_positions)

    def cancel_order(self, order_id: str) -> Order:
        return self.orders[order_id]

    def modify_order(self, order_id: str, **kwargs: object) -> Order:
        return self.orders[order_id]

    def get_funds(self) -> Funds:
        return Funds(100_000.0, 0.0)

    def get_quote(self, instrument_token: str) -> Quote:
        return Quote(instrument_token, 100.0, 1, datetime.now(UTC))

    def get_quotes(self, instrument_tokens: list[str]) -> list[Quote]:
        return []


class _EntryOnceStrategy(Strategy):
    name = "entry_once"

    def __init__(self, enter_on_bar: int = 2) -> None:
        self.bar = 0
        self.enter_on_bar = enter_on_bar
        self.in_pos = False
        self.rejected_callbacks = 0
        self.closed_callbacks = 0

    def reset(self) -> None:
        self.bar = 0
        self.in_pos = False

    def on_position_closed(self, instrument_token: str, *, was_rejected: bool = False) -> None:
        self.in_pos = False
        if was_rejected:
            self.rejected_callbacks += 1
        else:
            self.closed_callbacks += 1

    def on_candle(self, candle: Candle) -> Signal:
        self.bar += 1
        if self.bar == self.enter_on_bar and not self.in_pos:
            self.in_pos = True
            return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close)
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)


def test_trailing_stop_and_eod_square_off_with_costs_and_slippage(tmp_path: Path) -> None:
    broker = _FlexibleBroker()
    monitor = ExecutionMonitor()
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_EntryOnceStrategy(enter_on_bar=2),
        risk=RiskManager(
            starting_equity=100_000.0,
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000.0,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
        trailing_stop=True,
        cost_model=CostModel(),
        slippage_pct=0.001,  # 10 bps
        enforce_eod_square_off=True,
        monitor=monitor,
    )

    # Bar 1-3 around 09:30 UTC (= 15:00 IST, before 15:15 IST square-off).
    t0 = datetime(2026, 7, 13, 9, 30, tzinfo=UTC)
    engine.on_tick("T", 100.0, 1000, t0)
    engine.on_tick("T", 101.0, 1000, t0 + timedelta(minutes=1))  # completes bar 1
    engine.on_tick("T", 102.0, 1000, t0 + timedelta(minutes=2))  # enters @ 101 * 1.001
    assert engine.portfolio.has_position("T")
    entry_pos = engine.portfolio.positions["T"]
    assert entry_pos.entry_price == pytest.approx(101.0 * 1.001)
    assert entry_pos.entry_cost > 0
    initial_stop = entry_pos.stop_price

    # Price rallies strongly -> trailing stop ratchets upward on bar 3 completion.
    engine.on_tick("T", 115.0, 1000, t0 + timedelta(minutes=3))  # closes bar 2? wait bar 3 starts
    engine.on_tick("T", 120.0, 1000, t0 + timedelta(minutes=4))
    assert engine.portfolio.has_position("T")
    assert engine.portfolio.positions["T"].stop_price > initial_stop

    # Cross 15:15 IST (09:45 UTC): EOD square-off closes position cleanly with slippage & costs.
    eod_ts = datetime(2026, 7, 13, 9, 45, tzinfo=UTC)
    engine.on_tick("T", 119.0, 1000, eod_ts)
    assert not engine.portfolio.has_position("T")
    assert engine.portfolio.reconcile().is_reconciled

    rep = monitor.build_daily_report(engine.portfolio, {})
    assert rep.closed_trades == 1
    assert rep.total_costs > 0
    assert rep.execution.avg_slippage_bps == pytest.approx(10.0)


def test_rejected_entry_and_partial_buy_sell_lifecycle(tmp_path: Path) -> None:
    broker = _FlexibleBroker()
    # First entry attempt is rejected; second entry partially fills 40% then remainder.
    broker.next_order_behavior = [
        Order(
            order_id="O-REJ",
            instrument_token="T",
            side=OrderSide.BUY,
            quantity=10,
            filled_quantity=0,
            status=OrderStatus.REJECTED,
            average_price=0.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
            status_message="insufficient margin",
        ),
        Order(
            order_id="O-PBUY",
            instrument_token="T",
            side=OrderSide.BUY,
            quantity=10,
            filled_quantity=4,
            status=OrderStatus.OPEN,
            average_price=100.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        ),
        Order(
            order_id="O-PSELL",
            instrument_token="T",
            side=OrderSide.SELL,
            quantity=10,
            filled_quantity=5,
            status=OrderStatus.OPEN,
            average_price=110.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        ),
    ]
    broker.poll_updates["O-PBUY"] = [
        Order(
            order_id="O-PBUY",
            instrument_token="T",
            side=OrderSide.BUY,
            quantity=10,
            filled_quantity=10,
            status=OrderStatus.COMPLETE,
            average_price=102.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )
    ]
    broker.poll_updates["O-PSELL"] = [
        Order(
            order_id="O-PSELL",
            instrument_token="T",
            side=OrderSide.SELL,
            quantity=10,
            filled_quantity=10,
            status=OrderStatus.COMPLETE,
            average_price=112.0,
            order_type=OrderType.MARKET,
            product=ProductType.INTRADAY,
        )
    ]

    class _TwoTryStrategy(Strategy):
        name = "two_try"

        def __init__(self) -> None:
            self.n = 0
            self.in_pos = False
            self.rejected = 0

        def reset(self) -> None:
            self.n = 0

        def on_position_closed(self, instrument_token: str, *, was_rejected: bool = False) -> None:
            self.in_pos = False
            if was_rejected:
                self.rejected += 1

        def on_candle(self, candle: Candle) -> Signal:
            self.n += 1
            if self.n in {2, 3} and not self.in_pos:
                self.in_pos = True
                return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close)
            if self.n == 5 and self.in_pos:
                return Signal(SignalType.EXIT_LONG, candle.instrument_token, candle.close)
            return Signal(SignalType.HOLD, candle.instrument_token, candle.close)

    strat = _TwoTryStrategy()
    # Set up fixed qty=10 by giving equity=100k, risk=1%, atr=2, atr_mult=2 -> qty=250? wait:
    # Let's cap max_order_quantity=10 so requested qty is cleanly 10!
    om = OrderManager(broker, config=OrderManagerConfig(poll_attempts=0))
    engine = LiveTradingEngine(
        broker=broker,
        strategy=strat,
        risk=RiskManager(
            starting_equity=100_000.0,
            limits=RiskLimits(max_order_quantity=10),
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000.0,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
        order_manager=om,
    )

    t0 = datetime(2026, 7, 13, 4, 30, tzinfo=UTC)
    for i in range(4):
        engine.on_tick("T", 100.0 + i, 500, t0 + timedelta(minutes=i))

    # Bar 2 rejected -> strategy reset (rejected == 1); Bar 3 partially filled 4 shares!
    assert strat.rejected == 1
    assert engine.portfolio.positions["T"].quantity == 4
    assert engine.portfolio.positions["T"].entry_price == pytest.approx(100.0)

    # sync_open_orders polls remaining 6 BUY shares into weighted avg entry.
    engine.sync_open_orders(now=t0 + timedelta(minutes=4))
    assert engine.portfolio.positions["T"].quantity == 10
    assert engine.portfolio.positions["T"].entry_price == pytest.approx(
        (4 * 100.0 + 6 * 102.0) / 10
    )
    assert engine.portfolio.reconcile({"T": 105.0}).is_reconciled

    # Trigger bar 5 EXIT_LONG -> partial 5 sold first, leaving open_positions=1.
    engine.on_tick("T", 110.0, 500, t0 + timedelta(minutes=5))
    engine.on_tick("T", 112.0, 500, t0 + timedelta(minutes=6))
    assert engine.portfolio.positions["T"].quantity == 5
    assert engine._risk.state.open_positions == 1

    # Next sync completes remaining 5 SELL shares -> position fully closed!
    engine.sync_open_orders(now=t0 + timedelta(minutes=7))
    assert not engine.portfolio.has_position("T")
    assert engine._risk.state.open_positions == 0
    assert engine.reconcile().is_clean is True


@pytest.mark.asyncio
async def test_kill_switch_flatten_and_runner_reconciliation_report(tmp_path: Path) -> None:
    broker = _FlexibleBroker()
    ks = KillSwitch(tmp_path / "kill_switch.json")
    mon = ExecutionMonitor(audit_log_path=tmp_path / "audit.jsonl")
    t0 = datetime(2026, 7, 13, 4, 30, tzinfo=UTC)

    class _StreamProvider:
        async def stream(self, instrument_tokens: list[str]) -> AsyncIterator[Tick]:
            prices = [100.0, 102.0, 104.0, 106.0]
            for i, p in enumerate(prices):
                if i == 3:
                    ks.engage(
                        "operator_stop",
                        flatten_positions=True,
                        now=t0 + timedelta(minutes=i),
                    )
                yield Tick("T", p, 500, t0 + timedelta(minutes=i))

    engine = LiveTradingEngine(
        broker=broker,
        strategy=_EntryOnceStrategy(enter_on_bar=2),
        risk=RiskManager(starting_equity=100_000.0),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000.0,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
        kill_switch=ks,
        monitor=mon,
        wall_clock=lambda: t0 + timedelta(minutes=5),
    )

    summary = await run_live(
        engine=engine,
        provider=_StreamProvider(),
        instrument_tokens=["T"],
        status_every=2,
        reconcile_every=2,
        monitor=mon,
    )
    assert summary.open_positions == 0  # flattened when kill_switch engaged on tick 4
    assert summary.reconciliations_clean is True
    assert summary.daily_report is not None
    assert summary.daily_report.kill_switch_engaged is True
    assert summary.daily_report.reconciliations_run >= 2
    assert (tmp_path / "audit.jsonl").exists()


def test_reconciler_drift_halts_live_engine(tmp_path: Path) -> None:
    broker = _FlexibleBroker()
    ks = KillSwitch(tmp_path / "ks.json")
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_EntryOnceStrategy(enter_on_bar=2),
        risk=RiskManager(starting_equity=100_000.0),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000.0,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=2,
        kill_switch=ks,
        reconciler=PositionReconciler(halt_on_drift=True, kill_switch=ks),
        reconcile_with_broker=True,
    )
    t0 = datetime(2026, 7, 13, 4, 30, tzinfo=UTC)
    for i in range(3):
        engine.on_tick("T", 100.0 + i, 500, t0 + timedelta(minutes=i))
    assert engine.portfolio.has_position("T")

    # Broker reports no position while internal portfolio holds one -> drift halt!
    rep = engine.reconcile()
    assert rep.is_clean is False
    assert engine._risk.halt_reason is HaltReason.KILL_SWITCH
    assert ks.is_engaged() is True
