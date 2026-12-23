"""Phase I-0 regression tests: WSS v3 depth/volume, costs, sizing audit & loss guard."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.order_manager import OrderManager, OrderManagerConfig
from backend.marketdata.aggregator import CandleAggregator
from backend.marketdata.models import Candle, Interval, Tick
from backend.marketdata.upstox_live import (
    ResilientLiveDataProvider,
    UpstoxLiveProvider,
)
from backend.marketdata.upstox_v3_proto import (
    DecodedDepthLevel,
    DecodedFeedTick,
    decode_feed_response,
    encode_feed_response,
)
from backtesting.costs import CostModel
from broker.models import FillSource, Order, OrderRequest, OrderStatus
from risk.kill_switch import KillSwitch
from risk.limits import HaltReason, RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import Signal, SignalType, Strategy


class _OneShotLongStrategy(Strategy):
    name = "one_shot_long"

    def __init__(self) -> None:
        self.sent = False

    def on_historical_candle(self, candle: Candle) -> None:
        return None

    def on_candle(self, candle: Candle) -> Signal:
        if not self.sent:
            self.sent = True
            return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close, "go")
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)


class _FakeBroker:
    is_sandbox = True

    def __init__(self) -> None:
        self.orders: list[OrderRequest] = []

    def place_order(self, req: OrderRequest) -> Order:
        self.orders.append(req)
        ord_obj = Order(
            order_id=f"brk-{len(self.orders)}",
            instrument_token=req.instrument_token,
            side=req.side,
            quantity=req.quantity,
            filled_quantity=0,
            status=OrderStatus.PENDING,
            average_price=0.0,
            order_type=req.order_type,
            product=req.product,
            tag=req.tag,
            client_order_id=req.client_order_id,
            broker_status_raw="open pending",
            fill_source=FillSource.SIMULATED,
        )
        return ord_obj

    def get_order(self, order_id: str) -> Order:
        raise AssertionError(f"unexpected get_order({order_id})")


def test_protobuf_v3_depth_roundtrip_and_spread() -> None:
    ts = datetime(2026, 12, 23, 4, 0, 0, tzinfo=UTC)
    raw_tick = DecodedFeedTick(
        instrument_token="NSE_EQ|INE982J01020",
        last_price=1663.0,
        last_traded_qty=25,
        close_price=1650.0,
        volume_traded_today=125_000,
        atp=1661.5,
        timestamp=ts,
        depth=(DecodedDepthLevel(bid_qty=100, bid_price=1662.5, ask_qty=120, ask_price=1663.5),),
    )
    payload = encode_feed_response([raw_tick], current_ts=ts)
    decoded = decode_feed_response(payload)
    assert len(decoded.ticks) == 1
    got = decoded.ticks[0]
    assert got.best_bid_price == 1662.5
    assert got.best_ask_price == 1663.5
    assert got.volume_traded_today == 125_000

    tick = UpstoxLiveProvider._decode(got.to_raw_dict())
    assert tick is not None
    assert tick.spread_bps is not None
    assert abs(tick.spread_bps - (1.0 / 1663.0 * 10_000.0)) < 1e-6


def test_upstox_live_provider_validation_dedup_ooo_and_volume_delta() -> None:
    t0 = datetime(2026, 12, 23, 4, 0, 0, tzinfo=UTC)
    frames = [
        {
            "instrument_token": "A",
            "last_price": 100.0,
            "volume_traded_today": 5000,
            "timestamp": t0,
            "bid_price": 99.9,
            "ask_price": 100.1,
        },
        # Exact duplicate -> dropped
        {
            "instrument_token": "A",
            "last_price": 100.0,
            "volume_traded_today": 5000,
            "timestamp": t0,
            "bid_price": 99.9,
            "ask_price": 100.1,
        },
        # Crossed book (bid > ask) -> rejected
        {
            "instrument_token": "A",
            "last_price": 100.5,
            "volume_traded_today": 5100,
            "timestamp": t0 + timedelta(seconds=1),
            "bid_price": 101.0,
            "ask_price": 100.0,
        },
        # Out-of-order -> dropped
        {
            "instrument_token": "A",
            "last_price": 99.5,
            "volume_traded_today": 4900,
            "timestamp": t0 - timedelta(seconds=5),
        },
        # Valid next tick -> volume delta = 120 (not 5120!)
        {
            "instrument_token": "A",
            "last_price": 100.2,
            "volume_traded_today": 5120,
            "timestamp": t0 + timedelta(seconds=2),
            "bid_price": 100.1,
            "ask_price": 100.3,
        },
    ]

    async def _conn(_tokens: list[str]):
        for f in frames:
            yield f

    prov = UpstoxLiveProvider(connector=_conn)

    async def _collect() -> list[Tick]:
        out: list[Tick] = []
        async for tk in prov._connect_and_read(["A"]):
            v = prov._validate_and_track(tk)
            if v is not None:
                out.append(v)
        return out

    ticks = asyncio.run(_collect())
    assert len(ticks) == 2
    assert ticks[0].volume == 0  # baseline VTT never injected
    assert ticks[1].volume == 120
    h = prov.feed_health["A"]
    assert h.duplicate_ticks == 1
    assert h.invalid_ticks == 1
    assert h.out_of_order_ticks == 1
    assert h.has_volume and h.has_depth


def test_resilient_provider_falls_back_on_primary_failure() -> None:
    t0 = datetime(2026, 12, 23, 4, 0, 0, tzinfo=UTC)

    class _FailPrimary:
        async def stream(self, _tokens: list[str]):
            raise RuntimeError("ws_down")
            yield  # pragma: no cover

    class _PollFallback:
        async def stream(self, _tokens: list[str]):
            yield Tick("A", 101.0, 10, t0)

    rp = ResilientLiveDataProvider(_FailPrimary(), _PollFallback())

    async def _run() -> list[Tick]:
        return [tk async for tk in rp.stream(["A"])]

    got = asyncio.run(_run())
    assert rp.using_fallback is True
    assert len(got) == 1 and got[0].last_price == 101.0


def test_aggregator_detects_candle_gap_without_fabricating_bars() -> None:
    anomalies: list[tuple[str, dict]] = []
    emitted: list[Candle] = []
    agg = CandleAggregator(
        Interval.FIVE_MINUTE,
        emitted.append,
        on_anomaly=lambda ev, data: anomalies.append((ev, data)),
    )
    t0 = datetime(2026, 12, 23, 4, 0, 0, tzinfo=UTC)
    agg.add_tick(Tick("A", 100.0, 10, t0))
    # Skip 04:05 and 04:10 -> jump straight to 04:15 (2 missed bars)
    agg.add_tick(Tick("A", 105.0, 10, t0 + timedelta(minutes=15)))
    assert len(emitted) == 1
    assert anomalies and anomalies[0][0] == "candle_gap_detected"
    assert anomalies[0][1]["missed_bars"] == 2


def test_cost_model_upstox_intraday_round_trip_and_breakeven() -> None:
    cm = CostModel.upstox_intraday()
    # Dec 18 PAYTM scale (~Rs 25k): brokerage caps flat at Rs 20/leg.
    rt_long = cm.round_trip_cost(
        entry_price=1663.63, exit_price=1663.07, quantity=15, is_short=False
    )
    rt_short = cm.round_trip_cost(
        entry_price=1663.63, exit_price=1663.07, quantity=15, is_short=True
    )
    assert 55.0 < rt_long < 57.5
    assert 55.0 < rt_short < 57.5

    be_long = cm.breakeven_price(
        entry_price=1663.63, quantity=15, is_short=False, slippage_pct=0.0005
    )
    be_short = cm.breakeven_price(
        entry_price=1663.63, quantity=15, is_short=True, slippage_pct=0.0005
    )
    assert be_long > 1663.63 + 3.5
    assert be_short < 1663.63 - 3.5


def test_sizing_audit_explains_paytm_clamp_and_records_cost_schedule(tmp_path) -> None:
    broker = _FakeBroker()
    ks = KillSwitch(tmp_path / "ks.json")
    om = OrderManager(
        broker,
        config=OrderManagerConfig(
            journal_path=tmp_path / "journal.json", allow_simulated_fills=True
        ),
    )
    events: list[tuple[str, dict]] = []
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(
            max_daily_loss_pct=3.0,
            max_open_positions=3,
            max_position_exposure_pct=25.0,
            max_capital_allocation_pct=80.0,
        ),
        sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        kill_switch=ks,
    )
    eng = LiveTradingEngine(
        broker=broker,
        strategy=_OneShotLongStrategy(),
        risk=rm,
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000.0,
        order_manager=om,
        cost_model=CostModel.upstox_intraday(),
        slippage_pct=0.0005,
        kill_switch=ks,
        event_handler=lambda e, d: events.append((e, d)),
        wall_clock=lambda: datetime(2026, 12, 23, 6, 55, 0, tzinfo=UTC),
    )
    # Warm up 15 bars with ~4.5 ATR around 1662.80
    t0 = datetime(2026, 12, 23, 5, 30, 0, tzinfo=UTC)
    warm = [
        Candle(
            "NSE_EQ|INE982J01020",
            Interval.FIVE_MINUTE,
            1662.0,
            1664.25,
            1659.75,
            1662.8,
            1000,
            t0 + timedelta(minutes=5 * i),
        )
        for i in range(15)
    ]
    eng.warmup(warm)
    sig_t = t0 + timedelta(minutes=5 * 15)
    eng.on_tick("NSE_EQ|INE982J01020", 1662.80, 100, sig_t)
    eng.on_tick("NSE_EQ|INE982J01020", 1662.80, 100, sig_t + timedelta(minutes=5))

    assert len(eng.sizing_audits) == 1
    audit = eng.sizing_audits[0]
    assert audit.original_qty > 100  # tight 5m ATR asks for >100% equity
    assert audit.final_qty == 15
    assert "clamped:max_position_exposure" in audit.binding_constraints
    assert om.order_history()[0].cost_schedule_name == "upstox_nse_intraday_estimated"


def test_realized_plus_unrealized_daily_loss_halts_new_entries_but_allows_exits() -> None:
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(max_daily_loss_pct=3.0, max_open_positions=3),
    )
    now = datetime(2026, 12, 23, 6, 0, 0, tzinfo=UTC)
    # Realized loss 0, unrealized loss -3100 -> must halt DAILY_LOSS!
    assert rm.approve_entry(now=now, unrealized_pnl=-3100.0, estimated_exit_costs=50.0) is False
    assert rm.state.halt_reason is HaltReason.DAILY_LOSS

    # Defensive BUY to cover SHORT must still be approved while halted.
    cover = rm.validate_order(
        instrument_token="NSE_EQ|INE002A01018",
        side="BUY",
        quantity=10,
        price=1200.0,
        open_positions={
            "NSE_EQ|INE002A01018": {"quantity": 10, "entry_price": 1250.0, "side": "SHORT"}
        },
        is_risk_reducing=True,
        now=now,
    )
    assert cover.approved is True and cover.approved_quantity == 10
