"""Forensic regression tests for zero-price fills, fill provenance, and fees."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from backend.config import UpstoxSettings
from backend.engine.live_engine import LiveTradingEngine
from backend.engine.order_manager import ManagedOrder, OrderManager, OrderManagerConfig
from backend.engine.portfolio import Portfolio
from backend.engine.reconciler import PositionReconciler
from backend.engine.state_store import StateStore
from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from broker.errors import InvalidExecutionPriceError
from broker.models import (
    FillSource,
    Funds,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    Position,
    Quote,
)
from broker.token_store import StoredToken, TokenStore
from broker.upstox.client import UpstoxClient, _map_status
from risk.limits import HaltReason, RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import Signal, SignalType, Strategy


class _ZeroPriceActualBroker:
    """Simulates a broker bug/anomaly returning COMPLETE with invalid execution price."""

    is_sandbox = False

    def __init__(
        self,
        bad_price: float = 0.0,
        *,
        fill_source: FillSource = FillSource.ACTUAL_BROKER,
    ) -> None:
        self.bad_price = bad_price
        self.fill_source = fill_source
        self.orders: dict[str, Order] = {}

    def place_order(self, request: OrderRequest) -> Order:
        o = Order(
            order_id="BAD-1",
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=(
                request.quantity if self.fill_source is not FillSource.SIMULATED else 0
            ),
            status=(
                OrderStatus.COMPLETE
                if self.fill_source is not FillSource.SIMULATED
                else OrderStatus.PENDING
            ),
            average_price=self.bad_price,
            order_type=request.order_type,
            product=request.product,
            tag=request.client_order_id or request.tag,
            client_order_id=request.client_order_id,
            fill_source=self.fill_source,
            broker_status_raw=(
                "open pending" if self.fill_source is FillSource.SIMULATED else "complete"
            ),
        )
        self.orders[o.order_id] = o
        return o

    def get_order(self, order_id: str) -> Order:
        return self.orders[order_id]

    def get_orders(self) -> list[Order]:
        return list(self.orders.values())

    def get_positions(self) -> list[Position]:
        return []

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


class _BuyBarTwoStrategy(Strategy):
    name = "buy_bar_two"

    def __init__(self) -> None:
        self.bars = 0

    def reset(self) -> None:
        self.bars = 0

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        pass

    def on_candle(self, candle: Candle) -> Signal:
        self.bars += 1
        if self.bars == 2:
            return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close)
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)


@pytest.mark.parametrize("bad_price", [0.0, -5.0, float("nan")])
def test_order_manager_rejects_completed_order_with_invalid_execution_price(
    tmp_path: Path, bad_price: float
) -> None:
    broker = _ZeroPriceActualBroker(bad_price=bad_price)
    events: list[tuple[str, dict[str, object]]] = []
    om = OrderManager(
        broker,
        config=OrderManagerConfig(
            allow_simulated_fills=False,
            journal_path=tmp_path / "journal.json",
        ),
        event_handler=lambda ev, data: events.append((ev, data)),
    )

    with pytest.raises(InvalidExecutionPriceError, match="invalid_execution_price"):
        om.submit_order("NSE_EQ|TEST", 10, OrderSide.BUY, reference_price=100.0)

    assert any(ev == "execution_price_validation_failed" for ev, _ in events)
    saved = om.order_history()[0]
    assert saved.status is OrderStatus.UNKNOWN
    assert saved.fill_source is FillSource.UNAVAILABLE


def test_simulated_sandbox_fill_blocked_unless_explicitly_enabled(tmp_path: Path) -> None:
    broker = _ZeroPriceActualBroker(bad_price=0.0, fill_source=FillSource.SIMULATED)
    om_strict = OrderManager(
        broker,
        config=OrderManagerConfig(allow_simulated_fills=False, journal_path=tmp_path / "j1.json"),
    )
    with pytest.raises(InvalidExecutionPriceError, match="allow_simulated_fills=False"):
        om_strict.submit_order("NSE_EQ|TEST", 10, OrderSide.BUY, reference_price=500.0)

    om_sim = OrderManager(
        broker,
        config=OrderManagerConfig(allow_simulated_fills=True, journal_path=tmp_path / "j2.json"),
    )
    managed = om_sim.submit_order(
        "NSE_EQ|TEST",
        10,
        OrderSide.BUY,
        reference_price=500.0,
        simulated_slippage_pct=0.0005,
        estimated_charges_fn=lambda px, qty, is_buy: CostModel().charges(
            price=px, quantity=qty, is_buy=is_buy
        ),
    )
    assert managed.status is OrderStatus.COMPLETE
    assert managed.fill_source is FillSource.SIMULATED
    assert managed.is_simulated_fill is True
    assert managed.broker_average_price == 0.0
    assert managed.average_price == pytest.approx(500.25)
    assert managed.estimated_slippage_amount == pytest.approx(2.50)
    assert managed.estimated_charges > 0.0


def test_live_engine_halts_and_never_substitutes_market_price_on_zero_fill(tmp_path: Path) -> None:
    broker = _ZeroPriceActualBroker(bad_price=0.0, fill_source=FillSource.ACTUAL_BROKER)
    events: list[tuple[str, dict[str, object]]] = []
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_BuyBarTwoStrategy(),
        risk=RiskManager(
            starting_equity=100_000.0,
            limits=RiskLimits(),
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.ONE_MINUTE,
        starting_cash=100_000.0,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=1,
        cost_model=CostModel(),
        slippage_pct=0.0005,
        event_handler=lambda ev, data: events.append((ev, data)),
    )

    t0 = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    engine.on_tick("T", 100.0, 1000, t0)
    engine.on_tick("T", 102.0, 1000, t0 + timedelta(minutes=1))
    engine.on_tick("T", 104.0, 1000, t0 + timedelta(minutes=2))

    # Must refuse to silently substitute candle close and must halt the engine.
    assert not engine.portfolio.has_position("T")
    assert engine.portfolio.cash == pytest.approx(100_000.0)
    assert engine._risk.halted is True
    assert engine._risk.halt_reason is HaltReason.RECONCILIATION_DRIFT
    assert any(ev == "execution_price_validation_failed" for ev, _ in events)


def test_reconciler_flags_legacy_zero_price_completed_order(tmp_path: Path) -> None:
    # Legacy Dec 16 order journal record format without Phase 5 provenance keys.
    legacy_payload = {
        "client_order_id": "ups-8cd9d67c1992",
        "idempotency_key": "buy:NSE_EQ|INE040A01034:2026-12-16T09:20:00+00:00",
        "instrument_token": "NSE_EQ|INE040A01034",
        "side": "BUY",
        "requested_quantity": 28,
        "filled_quantity": 28,
        "average_price": 0.0,
        "status": "COMPLETE",
        "broker_order_id": "261216145501143",
        "created_at": "2026-12-16T09:25:00.751770+00:00",
        "updated_at": "2026-12-16T09:25:01.162750+00:00",
        "events": [],
    }
    loaded = ManagedOrder.from_dict(legacy_payload)
    assert loaded.fill_source is FillSource.UNAVAILABLE

    om = OrderManager(_ZeroPriceActualBroker())
    om._orders[loaded.client_order_id] = loaded
    p = Portfolio.new(100_000.0)
    p.cash = 75_422.80
    # Simulate open net qty matching ledger so only execution price anomaly stands out.
    p.positions["NSE_EQ|INE040A01034"] = Portfolio.from_dict(
        {
            "starting_cash": 100_000.0,
            "cash": 75_422.80,
            "realized_pnl": 0.0,
            "positions": {
                "NSE_EQ|INE040A01034": {
                    "instrument_token": "NSE_EQ|INE040A01034",
                    "quantity": 28,
                    "entry_price": 877.388475,
                    "stop_price": 874.13,
                    "entry_cost": 10.32364,
                }
            },
        }
    ).positions["NSE_EQ|INE040A01034"]

    rep = PositionReconciler().reconcile_with_order_ledger(p, om, {"NSE_EQ|INE040A01034": 877.0})
    assert rep.is_clean is False
    assert len(rep.order_discrepancies) == 1
    assert rep.order_discrepancies[0].kind == "invalid_execution_price"


def test_upstox_status_mapping_and_sandbox_details_parsing(tmp_path: Path) -> None:
    assert _map_status("open pending") is OrderStatus.PENDING
    assert _map_status("validation pending") is OrderStatus.PENDING
    assert _map_status("put order req received") is OrderStatus.PENDING

    store = TokenStore(tmp_path / "tok.json")
    store.save(StoredToken("tok", (datetime.now(UTC) + timedelta(hours=1)).isoformat()))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/order/details"):
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "order_id": "261216145501143",
                        "instrument_token": "NSE_EQ|INE040A01034",
                        "transaction_type": "BUY",
                        "quantity": 28,
                        "filled_quantity": 0,
                        "status": "open pending",
                        "average_price": 0.0,
                        "order_type": "MARKET",
                        "product": "I",
                    },
                },
            )
        return httpx.Response(404)

    client = UpstoxClient(
        UpstoxSettings(sandbox=True, sandbox_access_token="sbx"),
        token_store=store,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    parsed = client.get_order("261216145501143")
    assert parsed.status is OrderStatus.PENDING
    assert parsed.filled_quantity == 0
    assert parsed.average_price == 0.0
    assert parsed.fill_source is FillSource.UNAVAILABLE
    assert parsed.broker_status_raw == "open pending"


def test_cost_model_itemized_upstox_schedule_and_dec16_pnl_reconstruction() -> None:
    model = CostModel()
    with pytest.raises(ValueError):
        model.itemized_charges(price=-10.0, quantity=5, is_buy=True)
    with pytest.raises(ValueError):
        model.itemized_charges(price=math.nan, quantity=5, is_buy=True)
    with pytest.raises(ValueError):
        model.itemized_charges(price=100.0, quantity=-1, is_buy=True)

    zero_leg = model.itemized_charges(price=0.0, quantity=10, is_buy=True)
    assert zero_leg.total == 0.0 and zero_leg.is_estimated is True

    # Upstox preset includes 0.1% capped at Rs 20 and NSE IPFT inside GST base.
    upx = CostModel.upstox_intraday()
    u_sell = upx.itemized_charges(price=1000.0, quantity=10, is_buy=False)
    assert u_sell.brokerage == pytest.approx(10.0)
    assert u_sell.ipft == pytest.approx(0.01)
    assert u_sell.gst == pytest.approx(
        0.18 * (u_sell.brokerage + u_sell.exchange_txn + u_sell.sebi + u_sell.ipft)
    )
    assert u_sell.total == pytest.approx(
        u_sell.brokerage
        + u_sell.exchange_txn
        + u_sell.sebi
        + u_sell.ipft
        + u_sell.gst
        + u_sell.stt
        + u_sell.stamp_duty
    )

    # Exact Dec 16 reconstruction & verification of zero duplicate charges in Portfolio.
    p = Portfolio.new(100_000.0)
    p.cash -= 88.81999999999975
    p.realized_pnl = -88.81999999999975

    hdfc_buy = 876.95 * 1.0005
    hdfc_sell = 877.25 * 0.9995
    hdfc_c_buy = model.charges(price=hdfc_buy, quantity=28, is_buy=True)
    hdfc_c_sell = model.charges(price=hdfc_sell, quantity=28, is_buy=False)
    p.add_to_position("HDFCBANK", 28, hdfc_buy, cost=hdfc_c_buy, stop_price=874.13)
    pnl_hdfc = p.close("HDFCBANK", hdfc_sell, cost=hdfc_c_sell)
    assert pnl_hdfc == pytest.approx(-42.20044888, rel=0, abs=1e-6)

    infy_buy = 1124.00 * 1.0005
    infy_sell = 1123.00 * 0.9995
    infy_c_buy = model.charges(price=infy_buy, quantity=22, is_buy=True)
    infy_c_sell = model.charges(price=infy_sell, quantity=22, is_buy=False)
    p.add_to_position("INFY", 22, infy_buy, cost=infy_c_buy, stop_price=1120.71)
    pnl_infy = p.close("INFY", infy_sell, cost=infy_c_sell)
    assert pnl_infy == pytest.approx(-72.92305905, rel=0, abs=1e-6)

    assert p.realized_pnl == pytest.approx(-203.94350792913406, rel=0, abs=1e-10)
    assert p.cash == pytest.approx(99_796.05649207087, rel=0, abs=1e-10)
    assert p.reconcile().is_reconciled is True
