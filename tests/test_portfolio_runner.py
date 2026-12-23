"""Tests for Upstox NSE_EQ ISIN coverage and live CNC portfolio runner."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from backend.engine.portfolio import Portfolio
from backend.engine.portfolio_runner import execute_rebalance_plan
from backend.engine.rebalance_planner import PortfolioRebalancePlanner
from backend.engine.state_store import StateStore
from backtesting.costs import CostModel
from broker.errors import InvalidExecutionPriceError
from broker.models import (
    FillSource,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    ProductType,
)
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.manager import RiskManager
from strategies.portfolio import (
    DEFAULT_SAFE_HAVEN,
    NIFTY75_UNIVERSE,
    resolve_upstox_token,
)
from strategies.portfolio.base import RebalanceDecision


class _FakeSandboxBroker:
    """Minimal Broker stub simulating Upstox Sandbox PENDING zero-price responses."""

    def __init__(self, *, is_sandbox: bool = True, simulate_zero_price: bool = True) -> None:
        self.is_sandbox = is_sandbox
        self.simulate_zero_price = simulate_zero_price
        self.placed: list[OrderRequest] = []
        self._orders: dict[str, Order] = {}

    def place_order(self, request: OrderRequest) -> Order:
        self.placed.append(request)
        oid = f"SBX-{len(self.placed):04d}"
        if self.simulate_zero_price:
            order = Order(
                order_id=oid,
                instrument_token=request.instrument_token,
                side=request.side,
                quantity=request.quantity,
                filled_quantity=0,
                status=OrderStatus.PENDING,
                average_price=0.0,
                order_type=request.order_type,
                product=request.product,
                tag=request.tag,
                placed_at=datetime.now(UTC),
                client_order_id=request.client_order_id,
                fill_source=FillSource.SIMULATED,
                broker_status_raw="open pending",
            )
            self._orders[oid] = order
            return order
        order = Order(
            order_id=oid,
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            status=OrderStatus.COMPLETE,
            average_price=1_000.0,
            order_type=request.order_type,
            product=request.product,
            tag=request.tag,
            placed_at=datetime.now(UTC),
            client_order_id=request.client_order_id,
            fill_source=FillSource.ACTUAL_BROKER,
            broker_status_raw="complete",
        )
        self._orders[oid] = order
        return order

    def get_order(self, order_id: str) -> Order:
        return self._orders[order_id]

    def get_orders(self) -> list[Order]:
        return list(self._orders.values())

    def cancel_order(self, order_id: str) -> Order:
        raise KeyError(order_id)

    def get_positions(self) -> list[object]:
        return []

    def get_funds(self) -> object:
        raise NotImplementedError

    def get_quote(self, instrument_token: str) -> object:
        raise NotImplementedError

    def get_historical_candles(self, *args, **kwargs) -> list[object]:
        return []

    def get_intraday_candles(self, *args, **kwargs) -> list[object]:
        return []


def test_all_universe_and_safe_haven_symbols_have_upstox_tokens() -> None:
    missing = [
        sym for sym in [*NIFTY75_UNIVERSE, DEFAULT_SAFE_HAVEN] if resolve_upstox_token(sym) is None
    ]
    assert missing == []
    assert resolve_upstox_token("GOLDBEES.NS") == "NSE_EQ|INF204KB17I5"
    assert resolve_upstox_token("LT.NS") == "NSE_EQ|INE018A01030"


def test_execute_rebalance_plan_submits_delivery_orders_and_persists_state(tmp_path) -> None:
    port = Portfolio.new(100_000.0)
    port.add_to_position("RELIANCE.NS", quantity=10, price=1_000.0, cost=30.0)
    marks = {"RELIANCE.NS": 1_100.0, "LT.NS": 4_000.0, "GOLDBEES.NS": 100.0}

    decision = RebalanceDecision(
        target_weights={"LT.NS": 0.25, "GOLDBEES.NS": 0.35},
        should_rebalance=True,
        force_exit_symbols={"RELIANCE.NS"},
        regime="TRENDING_BULL",
        rationale="rotate to LT + GOLDBEES",
    )
    cm = CostModel.upstox_delivery()
    rm = RiskManager(
        starting_equity=port.equity(marks),
        limits=RiskLimits(max_position_exposure_pct=35.0, max_capital_allocation_pct=98.0),
    )
    plan = PortfolioRebalancePlanner(cost_model=cm, safe_haven_symbol="GOLDBEES.NS").build_plan(
        decision, port, marks, risk_manager=rm
    )
    broker = _FakeSandboxBroker(is_sandbox=True, simulate_zero_price=True)
    state_path = tmp_path / "portfolio_state.json"
    journal_path = tmp_path / "portfolio_order_journal.json"

    summary = execute_rebalance_plan(
        plan,
        broker=broker,  # type: ignore[arg-type]
        portfolio=port,
        marks=marks,
        state_path=state_path,
        journal_path=journal_path,
        cost_model=cm,
        slippage_pct=0.0005,
        allow_simulated_fills=True,
        risk_manager=rm,
    )

    assert summary.submitted == len(plan.orders)
    assert summary.filled == len(plan.orders)
    assert summary.failed == 0
    assert summary.total_estimated_charges > 0
    # Sell executed strictly before buys, and all orders used ProductType.DELIVERY ("D")
    assert broker.placed[0].side is OrderSide.SELL
    assert all(req.product is ProductType.DELIVERY for req in broker.placed)
    assert "RELIANCE.NS" not in port.positions
    assert "LT.NS" in port.positions
    assert "GOLDBEES.NS" in port.positions
    reloaded = StateStore(state_path).load()
    assert reloaded is not None
    assert reloaded.cash == pytest.approx(port.cash)


def test_execute_rebalance_plan_blocks_buys_under_kill_switch_and_rejects_live_zero_fill(
    tmp_path,
) -> None:
    port = Portfolio.new(50_000.0)
    marks = {"LT.NS": 4_000.0}
    decision = RebalanceDecision(
        target_weights={"LT.NS": 0.25},
        should_rebalance=True,
        regime="TRENDING_BULL",
    )
    plan = PortfolioRebalancePlanner(cost_model=CostModel.upstox_delivery()).build_plan(
        decision, port, marks
    )
    assert len(plan.orders) == 1

    # Strict validation rejects simulated 0-price fills when allow_simulated_fills=False
    broker = _FakeSandboxBroker(is_sandbox=False, simulate_zero_price=True)
    summary_strict = execute_rebalance_plan(
        plan,
        broker=broker,  # type: ignore[arg-type]
        portfolio=port,
        marks=marks,
        state_path=tmp_path / "strict_state.json",
        journal_path=tmp_path / "strict_journal.json",
        allow_simulated_fills=False,
    )
    assert summary_strict.filled == 0
    assert summary_strict.failed == 1
    assert "invalid_execution_price" in summary_strict.orders[0].error
    _ = InvalidExecutionPriceError  # imported for explicit symbol contract coverage

    # KillSwitch blocks BUY execution
    ks = KillSwitch(tmp_path / "ks.json")
    ks.engage("halt", triggered_by="pytest")
    summary_halted = execute_rebalance_plan(
        plan,
        broker=_FakeSandboxBroker(),  # type: ignore[arg-type]
        portfolio=Portfolio.new(50_000.0),
        marks=marks,
        state_path=tmp_path / "ks_state.json",
        journal_path=tmp_path / "ks_journal.json",
        allow_simulated_fills=True,
        kill_switch=ks,
    )
    assert summary_halted.submitted == 0
    assert summary_halted.failed == 1
    assert "KillSwitch" in summary_halted.orders[0].error
