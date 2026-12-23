"""Regression tests for Live Data Session Readiness fixes (Dec 23, 2026)."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from backend.cli import _WATCHLISTS
from backend.config import UpstoxSettings
from backend.engine.intraday_scanner import DEFAULT_INTRADAY_UNIVERSE
from backend.engine.live_engine import LiveTradingEngine
from backend.engine.runner import run_live
from backend.engine.state_store import StateStore
from backend.marketdata.models import Candle, Interval
from backend.marketdata.upstox_live import UpstoxLiveProvider, UpstoxV3WebSocketConnector
from backend.marketdata.upstox_v3_proto import DecodedFeedTick, encode_feed_response
from broker.models import (
    FillSource,
    Funds,
    Order,
    OrderRequest,
    OrderStatus,
    Position,
)
from broker.upstox.client import UpstoxClient
from broker.upstox.instruments import (
    InstrumentMasterEntry,
    validate_instruments,
)
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import Signal, SignalType, Strategy
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy


class _DummyBroker:
    is_sandbox = True

    def __init__(self) -> None:
        self.orders_submitted: list[OrderRequest] = []

    def get_funds(self) -> Funds:
        return Funds(available_margin=100_000.0, used_margin=0.0)

    def get_positions(self) -> list[Position]:
        return []

    def get_orders(self) -> list[Order]:
        return []

    def get_order(self, order_id: str) -> Order:
        raise KeyError(order_id)

    def place_order(self, request: OrderRequest) -> Order:
        self.orders_submitted.append(request)
        return Order(
            order_id="oid-1",
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            status=OrderStatus.COMPLETE,
            average_price=request.price or 100.0,
            order_type=request.order_type,
            product=request.product,
            fill_source=FillSource.SIMULATED,
        )

    def cancel_order(self, order_id: str) -> Order:
        raise NotImplementedError

    def get_quote(self, instrument_token: str) -> Any:
        raise NotImplementedError


class _OneShotLongStrategy(Strategy):
    name = "one_shot_long"

    def __init__(self) -> None:
        self._fired = False

    def on_candle(self, candle: Candle) -> Signal:
        if not self._fired:
            self._fired = True
            return Signal(
                SignalType.ENTER_LONG, candle.instrument_token, candle.close, reason="test"
            )
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)

    def on_historical_candle(self, candle: Candle) -> None:
        return None


def _bar(tok: str, ts: datetime, o: float, h: float, low: float, c: float, v: int = 1000) -> Candle:
    return Candle(tok, Interval.FIVE_MINUTE, o, h, low, c, v, ts)


def test_upstox_get_warmup_candles_merges_filters_incomplete_and_invalid() -> None:
    tok = "NSE_EQ|INE002A01018"
    now = datetime(2026, 12, 23, 4, 42, 0, tzinfo=UTC)  # 10:12 IST -> 10:10 bar incomplete

    hist_rows = [
        ["2026-12-22T15:25:00+05:30", 1200.0, 1205.0, 1198.0, 1202.0, 1000],
        ["2026-12-22T15:20:00+05:30", 1195.0, 1201.0, 1194.0, 1200.0, 1000],
        ["2026-12-22T15:15:00+05:30", 0.0, 0.0, 0.0, 0.0, 0],  # invalid OHLC
    ]
    intra_rows = [
        ["2026-12-23T10:10:00+05:30", 1210.0, 1212.0, 1209.0, 1211.0, 200],  # incomplete
        ["2026-12-23T10:05:00+05:30", 1206.0, 1210.0, 1205.0, 1209.0, 500],  # complete
        ["2026-12-22T15:25:00+05:30", 1200.0, 1205.0, 1198.0, 1202.0, 1000],  # duplicate
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "/historical-candle/intraday/" in request.url.path:
            return httpx.Response(200, json={"status": "success", "data": {"candles": intra_rows}})
        return httpx.Response(200, json={"status": "success", "data": {"candles": hist_rows}})

    settings = UpstoxSettings(access_token="tok", sandbox=True)

    class _MemTokenStore:
        def load(self) -> Any:
            return type("T", (), {"access_token": "tok", "is_valid": lambda self: True})()

    client = UpstoxClient(
        settings,
        token_store=_MemTokenStore(),  # type: ignore[arg-type]
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    try:
        bars = client.get_warmup_candles(
            tok, Interval.FIVE_MINUTE, lookback_days=3, now=now, completed_only=True
        )
    finally:
        client.close()

    assert len(bars) == 3  # 2 valid hist + 1 completed intra (dup, zero, incomplete excluded)
    assert bars[0].start_time < bars[1].start_time < bars[2].start_time
    assert bars[-1].start_time.isoformat() == "2026-12-23T10:05:00+05:30"


def test_engine_warmup_primes_atr14_and_preserves_today_orb(tmp_path: Any) -> None:
    tok = "NSE_EQ|INE002A01018"
    broker = _DummyBroker()
    orb = OpeningRangeBreakoutStrategy(opening_candles=3, allow_short=True)
    engine = LiveTradingEngine(
        broker=broker,
        strategy=orb,
        risk=RiskManager(starting_equity=100_000.0, limits=RiskLimits()),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000.0,
        atr_period=14,
        state_store=StateStore(tmp_path / "state.json"),
    )

    # Fewer than 14 bars -> ATR stays None (never fabricated).
    prev_t0 = datetime(2026, 12, 22, 8, 30, 0, tzinfo=UTC)
    short_bars = [
        _bar(tok, prev_t0 + timedelta(minutes=5 * i), 100.0, 102.0, 99.0, 101.0) for i in range(10)
    ]
    engine.warmup(short_bars)
    assert engine.atr_readiness()[tok]["ready"] is False
    assert engine.atr_readiness()[tok]["atr"] is None

    # Add 4 more prior-day bars + 3 today bars (10:00..10:10 IST) + 1 incomplete bar.
    extra_prev = [
        _bar(tok, prev_t0 + timedelta(minutes=5 * i), 100.0, 103.0, 99.0, 101.0)
        for i in range(10, 14)
    ]
    today_t0 = datetime(2026, 12, 23, 3, 45, 0, tzinfo=UTC)  # 09:15 IST
    today_bars = [
        _bar(tok, today_t0 + timedelta(minutes=0), 200.0, 205.0, 198.0, 202.0),
        _bar(tok, today_t0 + timedelta(minutes=5), 202.0, 208.0, 201.0, 206.0),
        _bar(tok, today_t0 + timedelta(minutes=10), 206.0, 207.0, 203.0, 204.0),
        # Incomplete bar whose close exceeds cutoff -> must be excluded from warmup.
        _bar(tok, today_t0 + timedelta(minutes=15), 204.0, 250.0, 204.0, 249.0),
    ]
    cutoff = today_t0 + timedelta(minutes=17)  # 09:32 IST
    engine.warmup(extra_prev + today_bars, completed_only_before=cutoff)

    readiness = engine.atr_readiness()[tok]
    assert readiness["ready"] is True
    assert readiness["atr"] is not None and readiness["atr"] > 0
    assert orb.range_high == 208.0
    assert orb.range_low == 198.0
    assert orb.historical_breakout_seen is False
    assert broker.orders_submitted == []


@pytest.mark.parametrize("bad_atr", [None, 0.0, -2.5, math.nan, math.inf])
def test_hard_entry_block_on_missing_or_invalid_atr(tmp_path: Any, bad_atr: float | None) -> None:
    tok = "NSE_EQ|INE002A01018"
    broker = _DummyBroker()
    events: list[tuple[str, dict[str, Any]]] = []
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_OneShotLongStrategy(),
        risk=RiskManager(starting_equity=100_000.0, limits=RiskLimits()),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000.0,
        atr_period=14,
        event_handler=lambda ev, data: events.append((ev, data)),
        state_store=StateStore(tmp_path / "state.json"),
    )
    bar = _bar(tok, datetime(2026, 12, 23, 4, 0, 0, tzinfo=UTC), 100.0, 102.0, 99.0, 101.0)
    engine._enter_position(bar, bad_atr, is_short=False)
    assert broker.orders_submitted == []
    assert any(
        ev == "entry_blocked" and d["diagnostic_code"] == "ATR_UNAVAILABLE" for ev, d in events
    )


def test_hard_entry_block_on_invalid_price_stop_and_kill_switch(tmp_path: Any) -> None:
    tok = "NSE_EQ|INE002A01018"
    broker = _DummyBroker()
    events: list[tuple[str, dict[str, Any]]] = []
    ks = KillSwitch(tmp_path / "ks.json")
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_OneShotLongStrategy(),
        risk=RiskManager(
            starting_equity=100_000.0,
            limits=RiskLimits(),
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
            kill_switch=ks,
        ),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000.0,
        atr_period=14,
        kill_switch=ks,
        event_handler=lambda ev, data: events.append((ev, data)),
        state_store=StateStore(tmp_path / "state.json"),
    )
    ts = datetime(2026, 12, 23, 4, 0, 0, tzinfo=UTC)

    # Invalid price <= 0
    bad_bar = _bar(tok, ts, 0.0, 0.0, 0.0, 0.0)
    engine._enter_position(bad_bar, 2.0, is_short=False)
    assert any(
        ev == "entry_blocked" and d["diagnostic_code"] == "INVALID_PRICE" for ev, d in events
    )

    # Stop above entry on LONG -> INVALID_STOP
    good_bar = _bar(tok, ts, 100.0, 102.0, 99.0, 101.0)
    engine._enter_position(good_bar, 100.0, is_short=False)  # stop 101 - 200 <= 0 -> invalid stop
    assert any(
        ev == "entry_blocked" and d["diagnostic_code"] in {"INVALID_STOP", "RISK_VALIDATION_FAILED"}
        for ev, d in events
    )

    # KillSwitch engaged -> blocked before any order
    ks.engage(reason="test_halt")
    engine._enter_position(good_bar, 2.0, is_short=False)
    assert broker.orders_submitted == []


def test_instrument_master_validation_catches_old_kotak_and_repo_uses_new() -> None:
    new_kotak = InstrumentMasterEntry(
        instrument_key="NSE_EQ|INE237A01036",
        trading_symbol="KOTAKBANK",
        name="KOTAK MAHINDRA BANK LTD",
        isin="INE237A01036",
        segment="NSE_EQ",
        instrument_type="EQ",
    )
    rel = InstrumentMasterEntry(
        instrument_key="NSE_EQ|INE002A01018",
        trading_symbol="RELIANCE",
        name="RELIANCE INDUSTRIES LTD",
        isin="INE002A01018",
        segment="NSE_EQ",
        instrument_type="EQ",
    )
    by_key = {new_kotak.instrument_key: new_kotak, rel.instrument_key: rel}
    by_sym = {"KOTAKBANK": new_kotak, "RELIANCE": rel}

    rep = validate_instruments(
        ["NSE_EQ|INE002A01018", "NSE_EQ|INE237A01028"],
        symbol_hints={
            "NSE_EQ|INE002A01018": "RELIANCE",
            "NSE_EQ|INE237A01028": "KOTAKBANK",
        },
        by_key=by_key,
        by_symbol=by_sym,
    )
    assert rep.valid_tokens == ["NSE_EQ|INE002A01018"]
    assert rep.invalid_tokens == ["NSE_EQ|INE237A01028"]
    assert rep.suggested_replacements["NSE_EQ|INE237A01028"] == "NSE_EQ|INE237A01036"
    assert "NSE_EQ|INE237A01028" in rep.quarantined

    # Repository configs updated to current Upstox ISIN.
    uni_map = {i.symbol: i.instrument_token for i in DEFAULT_INTRADAY_UNIVERSE}
    assert uni_map["KOTAKBANK"] == "NSE_EQ|INE237A01036"
    assert _WATCHLISTS["banks"]["KOTAKBANK"] == "NSE_EQ|INE237A01036"
    assert _WATCHLISTS["all"]["KOTAKBANK"] == "NSE_EQ|INE237A01036"


class _BinaryOnlyWs:
    def __init__(self, frames: list[bytes]) -> None:
        self._frames = frames
        self.sent: list[object] = []

    async def __aenter__(self) -> _BinaryOnlyWs:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def send(self, data: object) -> None:
        self.sent.append(data)

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._gen()

    async def _gen(self) -> AsyncIterator[bytes]:
        for f in self._frames:
            yield f
        await asyncio.sleep(1.0)


@pytest.mark.asyncio
async def test_ws_v3_binary_sub_ack_drops_unexpected_and_honest_counts(tmp_path: Any) -> None:
    ts = datetime(2026, 12, 23, 4, 30, 0, tzinfo=UTC)
    frame = encode_feed_response(
        [
            DecodedFeedTick(
                instrument_token="NSE_EQ|INE002A01018",
                last_price=1230.0,
                last_traded_qty=10,
                close_price=1225.0,
                volume_traded_today=100_000,
                atp=1228.0,
                timestamp=ts,
            ),
            DecodedFeedTick(
                instrument_token="NSE_EQ|UNSUBSCRIBED",
                last_price=500.0,
                last_traded_qty=5,
                close_price=499.0,
                volume_traded_today=5000,
                atp=500.0,
                timestamp=ts,
            ),
        ],
        current_ts=ts,
    )
    ws = _BinaryOnlyWs([frame])
    events: list[tuple[str, dict[str, Any]]] = []

    async def _fake_auth(_tok: str) -> str:
        return "wss://fake.upstox/v3"

    conn = UpstoxV3WebSocketConnector(
        access_token="tok",
        auth_fetcher=_fake_auth,
        ws_connect=lambda _u: ws,
        on_health_event=lambda e, d: events.append((e, d)),
    )
    provider = UpstoxLiveProvider(
        connector=conn,
        on_health_event=lambda e, d: events.append((e, d)),
        max_retries=1,
    )
    broker = _DummyBroker()
    engine = LiveTradingEngine(
        broker=broker,
        strategy=_OneShotLongStrategy(),
        risk=RiskManager(starting_equity=100_000.0, limits=RiskLimits()),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000.0,
        state_store=StateStore(tmp_path / "state.json"),
    )
    summary = await run_live(
        engine=engine,
        provider=provider,
        instrument_tokens=["NSE_EQ|INE002A01018"],
        status_every=1,
        duration=0.2,
    )

    assert ws.sent and isinstance(ws.sent[0], bytes)
    diag = provider.feed_diagnostics()
    assert diag["binary_subscription_sent"] is True
    assert diag["subscription_acknowledged"] is True
    assert diag["decoded_frames"] == 1
    assert diag["market_ticks_accepted"] == 1
    assert diag["unexpected_token_drops"] == 1
    assert diag["active_symbols_count"] == 1
    assert diag["missing_symbols"] == []
    assert summary.market_ticks == 1
    assert summary.status_emissions == 1
    assert summary.active_symbols == 1
    assert summary.feed_source == "upstox_wss_v3_full"
    assert any(ev == "ws_ack" for ev, _ in events)


def _setup_short_ledger(tmp_path: Any, filled_qty: int = 112) -> tuple[Any, Any, Any, Any]:
    from backend.engine.order_manager import OrderManager, OrderManagerConfig
    from backend.engine.portfolio import OpenPosition, Portfolio
    from backend.engine.reconciler import PositionReconciler
    from broker.models import OrderSide

    tok = "NSE_EQ|INE205A01025"
    broker = _DummyBroker()
    om = OrderManager(
        broker,
        config=OrderManagerConfig(
            journal_path=tmp_path / "journal.json",
            allow_simulated_fills=True,
        ),
    )
    om.submit_order(
        tok,
        filled_qty,
        OrderSide.SELL,
        idempotency_key=f"short:{tok}:1",
        reference_price=222.5,
    )
    pf = Portfolio.new(100_000.0)
    pf.open(
        OpenPosition(
            instrument_token=tok,
            quantity=112,
            entry_price=222.5,
            stop_price=224.0,
            side="SHORT",
        )
    )
    ks = KillSwitch(tmp_path / "ks.json")
    rec = PositionReconciler(halt_on_drift=True, kill_switch=ks)
    return pf, om, rec, ks


def test_reconciler_ledger_accepts_matching_short_position(tmp_path: Any) -> None:
    pf, om, rec, ks = _setup_short_ledger(tmp_path, filled_qty=112)
    rep = rec.reconcile_with_order_ledger(pf, om, {"NSE_EQ|INE205A01025": 222.5})
    assert rep.is_clean is True
    assert rep.discrepancies == []
    assert ks.is_engaged() is False


def test_reconciler_ledger_catches_real_short_qty_mismatch(tmp_path: Any) -> None:
    pf, om, rec, ks = _setup_short_ledger(tmp_path, filled_qty=100)
    rep = rec.reconcile_with_order_ledger(pf, om, {"NSE_EQ|INE205A01025": 222.5})
    assert rep.is_clean is False
    assert len(rep.discrepancies) == 1
    assert rep.discrepancies[0].internal_qty == -112
    assert rep.discrepancies[0].external_qty == -100
    assert ks.is_engaged() is True


def test_reconciler_broker_accepts_matching_short_position(tmp_path: Any) -> None:
    from backend.engine.portfolio import OpenPosition, Portfolio
    from backend.engine.reconciler import PositionReconciler
    from broker.models import ProductType

    tok = "NSE_EQ|INE205A01025"

    class _ShortBroker(_DummyBroker):
        def get_positions(self) -> list[Position]:
            return [
                Position(
                    instrument_token=tok,
                    quantity=-112,
                    average_price=222.5,
                    last_price=222.0,
                    pnl=56.0,
                    product=ProductType.INTRADAY,
                )
            ]

    pf = Portfolio.new(100_000.0)
    pf.open(
        OpenPosition(
            instrument_token=tok,
            quantity=112,
            entry_price=222.5,
            stop_price=224.0,
            side="SHORT",
        )
    )
    ks = KillSwitch(tmp_path / "ks.json")
    rec = PositionReconciler(halt_on_drift=True, kill_switch=ks)
    rep = rec.reconcile_with_broker(pf, _ShortBroker(), {tok: 222.0})
    assert rep.is_clean is True
    assert rep.discrepancies == []
    assert ks.is_engaged() is False


def test_restore_open_short_preserves_orb_exit_short_side(tmp_path: Any) -> None:
    from backend.engine.portfolio import OpenPosition, Portfolio

    tok = "NSE_EQ|INE205A01025"
    state_path = tmp_path / "engine_state.json"
    store = StateStore(state_path)
    pf = Portfolio.new(100_000.0)
    pf.open(
        OpenPosition(
            instrument_token=tok,
            quantity=112,
            entry_price=222.5,
            stop_price=224.0,
            side="SHORT",
        )
    )
    store.save(pf)

    orb = OpeningRangeBreakoutStrategy(opening_candles=3, allow_short=True)
    broker = _DummyBroker()
    engine = LiveTradingEngine(
        broker=broker,
        strategy=orb,
        risk=RiskManager(starting_equity=100_000.0, limits=RiskLimits()),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000.0,
        state_store=store,
    )
    t0 = datetime(2026, 12, 23, 3, 45, 0, tzinfo=UTC)
    or_bars = [
        _bar(tok, t0 + timedelta(minutes=5 * i), 224.0, 226.0, 222.5, 223.0) for i in range(3)
    ]
    engine.warmup(or_bars)
    assert orb._position_side == "SHORT"
    sig = orb.on_candle(_bar(tok, t0 + timedelta(minutes=20), 225.0, 227.5, 225.0, 227.0))
    assert sig.type is SignalType.EXIT_SHORT

