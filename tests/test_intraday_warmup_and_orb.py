"""Regression tests for historical warmup separation and 8-state ORB lifecycle."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.portfolio import OpenPosition, Portfolio
from backend.engine.state_store import StateStore
from backend.marketdata.models import Candle, Interval
from broker.models import Order, OrderRequest, OrderSide, OrderStatus
from risk.limits import RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import SignalType
from strategies.donchian_breakout import DonchianBreakoutStrategy
from strategies.ema_trend_following import EmaTrendFollowingStrategy
from strategies.indicators import ATR, EMA, RSI, DonchianChannel, SessionVWAP
from strategies.momentum_scalper import MomentumScalperStrategy
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy, OrbState
from strategies.regime import RegimeFilteredStrategy
from strategies.registry import create_per_instrument_strategy
from strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from strategies.selector import AdaptiveSelectorStrategy
from strategies.sma_crossover import SmaCrossoverStrategy
from strategies.volume_volatility_breakout import VolumeVolatilityBreakoutStrategy
from strategies.vwap_mean_reversion import VwapMeanReversionStrategy

_IST = ZoneInfo("Asia/Kolkata")


def _c(
    token: str,
    ts: datetime,
    close: float,
    *,
    high: float | None = None,
    low: float | None = None,
    open_: float | None = None,
    volume: int = 5000,
) -> Candle:
    return Candle(
        instrument_token=token,
        interval=Interval.FIVE_MINUTE,
        open=open_ if open_ is not None else close,
        high=high if high is not None else close + 0.5,
        low=low if low is not None else close - 0.5,
        close=close,
        volume=volume,
        start_time=ts,
    )


class _RecordingBroker:
    is_sandbox = True

    def __init__(self, *, reject_buys: bool = False) -> None:
        self.placed: list[OrderRequest] = []
        self.reject_buys = reject_buys

    def place_order(self, request: OrderRequest) -> Order:
        self.placed.append(request)
        if self.reject_buys and request.side is OrderSide.BUY:
            return Order(
                order_id="",
                instrument_token=request.instrument_token,
                side=request.side,
                quantity=request.quantity,
                filled_quantity=0,
                status=OrderStatus.REJECTED,
                average_price=0.0,
                order_type=request.order_type,
                product=request.product,
                status_message="simulated_broker_reject",
            )
        return Order(
            order_id=f"SBX-{len(self.placed)}",
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=request.quantity,
            status=OrderStatus.COMPLETE,
            average_price=100.0,
            order_type=request.order_type,
            product=request.product,
        )

    def cancel_order(self, order_id: str) -> Order:  # pragma: no cover
        raise NotImplementedError

    def modify_order(self, order_id: str, **kwargs: object) -> Order:  # pragma: no cover
        raise NotImplementedError

    def get_order(self, order_id: str) -> Order:  # pragma: no cover
        raise NotImplementedError

    def get_positions(self) -> list[object]:  # pragma: no cover
        return []

    def get_funds(self) -> object:  # pragma: no cover
        return None

    def get_quote(self, instrument_token: str) -> object:  # pragma: no cover
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 1. Warmup tests (100 historical candles, indicators, idempotency)
# ---------------------------------------------------------------------------
def test_warmup_100_candles_creates_zero_positions_orders_or_trade_consumption(
    tmp_path: Path,
) -> None:
    broker = _RecordingBroker()
    strat = create_per_instrument_strategy("opening_range_breakout", profile="balanced")
    engine = LiveTradingEngine(
        broker=broker,
        strategy=strat,
        risk=RiskManager(
            starting_equity=100_000,
            limits=RiskLimits(max_open_positions=3),
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(tmp_path / "state.json"),
    )

    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    # 100 rising candles including clear morning ORB breakouts.
    candles = [
        _c("T1", t0 + timedelta(minutes=5 * i), 100.0 + 0.5 * i)
        for i in range(100)
    ]
    engine.warmup(candles)

    assert len(broker.placed) == 0
    assert len(engine.portfolio.positions) == 0
    assert engine.order_manager.order_history() == []
    snap = strat.state_snapshot("T1")
    assert snap["in_position"] is False
    assert snap["traded_today"] is False
    assert snap["strategy_state"] == OrbState.READY.value

    # Indicator parity check for ATR(14).
    expected_atr = ATR(14)
    for bar in candles:
        expected_val = expected_atr.update(bar.high, bar.low, bar.close)
    assert expected_val is not None
    assert engine._atrs["T1"].value == pytest.approx(expected_val)


def test_repeated_warmup_is_idempotent_for_indicators_and_strategy(tmp_path: Path) -> None:
    broker = _RecordingBroker()
    strat = OpeningRangeBreakoutStrategy(opening_candles=3)
    engine = LiveTradingEngine(
        broker=broker,
        strategy=strat,
        risk=RiskManager(starting_equity=100_000),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(tmp_path / "state.json"),
    )
    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    bars = [
        _c("T1", t0 + timedelta(minutes=5 * i), 100.0 + i, high=102.0 + i, low=99.0 + i)
        for i in range(16)
    ]
    engine.warmup(bars)
    atr_after_first = engine._atrs["T1"].value
    hi_after_first = strat.range_high
    lo_after_first = strat.range_low

    # Repeat overlapping warmup — values must remain identical.
    engine.warmup(bars)
    assert engine._atrs["T1"].value == pytest.approx(atr_after_first)
    assert strat.range_high == hi_after_first
    assert strat.range_low == lo_after_first
    assert strat.state is OrbState.READY


def test_indicators_match_expected_after_historical_prepare_for_other_strategies() -> None:
    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    bars = [
        _c("T", t0 + timedelta(minutes=5 * i), 100.0 + (i % 7) - 3.0, volume=1000 + 50 * i)
        for i in range(40)
    ]

    vwap_strat = VwapMeanReversionStrategy()
    vwap_strat.prepare_history(bars)
    exp_vwap = SessionVWAP()
    exp_rsi = RSI(14)
    for b in bars:
        ev = exp_vwap.update(b.high, b.low, b.close, b.volume)
        er = exp_rsi.update(b.close)
    snap_v = vwap_strat.state_snapshot()
    assert snap_v["vwap"] == pytest.approx(round(ev or 0.0, 4))
    assert snap_v["rsi"] == pytest.approx(round(er or 0.0, 2))
    assert snap_v["in_position"] is False

    donchian = DonchianBreakoutStrategy(entry_period=20, exit_period=10)
    donchian.prepare_history(bars)
    exp_dc = DonchianChannel(20)
    for b in bars:
        dc_val = exp_dc.update(b.high, b.low)
    snap_d = donchian.state_snapshot()
    assert snap_d["entry_high"] == pytest.approx(round(dc_val.upper if dc_val else 0.0, 4))
    assert snap_d["in_position"] is False

    ema_strat = EmaTrendFollowingStrategy(fast=5, slow=15)
    ema_strat.prepare_history(bars)
    e_fast = EMA(5)
    for b in bars:
        ef = e_fast.update(b.close)
    assert ema_strat.state_snapshot()["fast_ema"] == pytest.approx(round(ef, 4))


# ---------------------------------------------------------------------------
# 2. ORB lifecycle tests
# ---------------------------------------------------------------------------
def test_orb_8_state_lifecycle_breakout_fill_exit_and_daily_limit() -> None:
    strat = OpeningRangeBreakoutStrategy(opening_candles=3)
    assert strat.state is OrbState.INITIALISING

    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    s1 = strat.on_candle(_c("T", t0, 100.0, high=101.0, low=99.0))
    assert s1.type is SignalType.HOLD
    assert s1.reason == "OPENING_RANGE_NOT_READY"
    assert strat.state is OrbState.OPENING_RANGE_BUILDING

    s2 = strat.on_candle(_c("T", t0 + timedelta(minutes=5), 101.0, high=102.0, low=99.5))
    assert s2.type is SignalType.HOLD
    assert strat.state is OrbState.OPENING_RANGE_BUILDING

    s3 = strat.on_candle(_c("T", t0 + timedelta(minutes=10), 100.5, high=103.0, low=98.5))
    assert s3.type is SignalType.HOLD
    assert s3.reason == "OPENING_RANGE_READY"
    assert strat.state is OrbState.READY
    assert strat.range_high == 103.0
    assert strat.range_low == 98.5

    # Still below OR high -> HOLD with explicit reason.
    s4 = strat.on_candle(_c("T", t0 + timedelta(minutes=15), 102.5, high=102.9, low=101.0))
    assert s4.type is SignalType.HOLD
    assert s4.reason == "PRICE_BELOW_BREAKOUT_LEVEL"
    assert strat.state is OrbState.READY

    # Live breakout -> ENTRY_PENDING until confirmed fill.
    s5 = strat.on_candle(_c("T", t0 + timedelta(minutes=20), 104.0, high=104.5, low=102.5))
    assert s5.type is SignalType.ENTER_LONG
    assert "VALID_ENTRY_SIGNAL" in s5.reason
    assert strat.state is OrbState.ENTRY_PENDING
    assert strat.in_position is False

    # Confirmed fill -> IN_POSITION.
    strat.on_entry_confirmed("T")
    assert strat.state is OrbState.IN_POSITION
    assert strat.in_position is True
    assert strat.traded_today is True

    # Exit on break below OR low -> TRADED_TODAY.
    s6 = strat.on_candle(_c("T", t0 + timedelta(minutes=25), 97.5, high=99.0, low=97.0))
    assert s6.type is SignalType.EXIT_LONG
    assert strat.state is OrbState.TRADED_TODAY
    assert strat.in_position is False
    assert strat.traded_today is True

    # Second breakout same day must be blocked.
    s7 = strat.on_candle(_c("T", t0 + timedelta(minutes=30), 110.0, high=111.0, low=108.0))
    assert s7.type is SignalType.HOLD
    assert s7.reason == "DAILY_TRADE_LIMIT_REACHED"
    assert strat.state is OrbState.TRADED_TODAY


def test_orb_historical_breakout_blocks_late_entry_without_phantom_trade() -> None:
    strat = OpeningRangeBreakoutStrategy(opening_candles=3)
    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    warmup_bars = [
        _c("T", t0, 100.0, high=101.0, low=99.0),
        _c("T", t0 + timedelta(minutes=5), 100.5, high=102.0, low=99.5),
        _c("T", t0 + timedelta(minutes=10), 101.0, high=102.5, low=99.0),
        # Historical breakout before startup:
        _c("T", t0 + timedelta(minutes=15), 104.0, high=104.5, low=101.0),
    ]
    strat.prepare_history(warmup_bars)

    assert strat.state is OrbState.READY
    assert strat.historical_breakout_seen is True
    assert strat.in_position is False
    assert strat.traded_today is False  # opportunity consumed historically, NOT traded

    # Live bar after mid-session startup must NOT chase stale morning breakout.
    live_bar = _c("T", t0 + timedelta(minutes=90), 106.0, high=106.5, low=105.0)
    sig = strat.on_candle(live_bar)
    assert sig.type is SignalType.HOLD
    assert sig.reason == "BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP"


def test_orb_rejected_order_returns_to_ready_without_consuming_daily_limit() -> None:
    strat = OpeningRangeBreakoutStrategy(opening_candles=2)
    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    strat.on_candle(_c("T", t0, 100.0, high=101.0, low=99.0))
    strat.on_candle(_c("T", t0 + timedelta(minutes=5), 100.5, high=102.0, low=99.5))

    sig = strat.on_candle(_c("T", t0 + timedelta(minutes=10), 103.0, high=103.5, low=102.0))
    assert sig.type is SignalType.ENTER_LONG
    assert strat.state is OrbState.ENTRY_PENDING

    # Risk rejection reverts ENTRY_PENDING -> READY and preserves daily trade allowance.
    strat.on_position_closed("T", was_rejected=True)
    assert strat.state is OrbState.READY
    assert strat.in_position is False
    assert strat.traded_today is False

    # Subsequent valid live breakout can enter cleanly.
    sig2 = strat.on_candle(_c("T", t0 + timedelta(minutes=15), 104.0, high=104.5, low=103.0))
    assert sig2.type is SignalType.ENTER_LONG
    strat.on_entry_confirmed("T")
    assert strat.state is OrbState.IN_POSITION

    # Real exit consumes daily limit permanently for that session.
    strat.on_position_closed("T", was_rejected=False)
    assert strat.state is OrbState.TRADED_TODAY
    assert strat.traded_today is True
    sig3 = strat.on_candle(_c("T", t0 + timedelta(minutes=20), 108.0, high=109.0, low=107.0))
    assert sig3.type is SignalType.HOLD
    assert sig3.reason == "DAILY_TRADE_LIMIT_REACHED"


# ---------------------------------------------------------------------------
# 3. Audit all stateful strategies & wrappers during historical warmup
# ---------------------------------------------------------------------------
def test_all_stateful_strategies_and_wrappers_stay_flat_on_historical_signals() -> None:
    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    # Construct 60 bars: first flat/down, then sharp rally (triggers trend/breakout)
    # and sharp dip (triggers RSI/VWAP reversion).
    prices = (
        [100.0] * 15
        + [99.0 - 0.8 * i for i in range(10)]  # dip to 91.8 (RSI/VWAP oversold)
        + [93.0 + 1.2 * i for i in range(25)]  # strong rally to 121.8 (breakout/EMA cross)
        + [120.0 + 0.5 * i for i in range(10)]
    )
    bars = [
        _c(
            "T",
            t0 + timedelta(minutes=5 * i),
            p,
            open_=p - 0.4,
            high=p + 1.5,
            low=p - 1.5,
            volume=10_000 if i < 40 else 40_000,
        )
        for i, p in enumerate(prices)
    ]

    strategies = [
        DonchianBreakoutStrategy(entry_period=10, exit_period=5),
        EmaTrendFollowingStrategy(fast=5, slow=15, min_adx=10.0),
        RsiMeanReversionStrategy(rsi_period=5, trend_ema_period=10, exit_sma_period=5),
        VwapMeanReversionStrategy(deviation_pct=0.2, rsi_floor=10.0),
        MomentumScalperStrategy(fast=3, slow=9),
        SmaCrossoverStrategy(fast=5, slow=15),
        VolumeVolatilityBreakoutStrategy(lookback=10, volume_multiple=1.2, range_atr_multiple=0.8),
        RegimeFilteredStrategy(DonchianBreakoutStrategy(entry_period=10, exit_period=5), "trend"),
        AdaptiveSelectorStrategy(),
    ]

    for strat in strategies:
        strat.prepare_history(bars)
        snap = strat.state_snapshot("T")
        assert snap.get("in_position", False) is False, f"{strat.name} opened phantom position!"
        assert snap.get("await_reset", False) is False, f"{strat.name} set await_reset in warmup!"
        assert snap.get("active_strategy") is None, f"{strat.name} kept active_strategy!"


# ---------------------------------------------------------------------------
# 4. Runtime & synthetic simulation tests
# ---------------------------------------------------------------------------
def test_mid_session_startup_simulation_reproducing_dec18_orb_scenario(
    tmp_path: Path,
) -> None:
    """SYM_EARLY broke out in morning warmup -> blocked as stale.
    SYM_LATE stayed inside OR during warmup -> breaks out live and executes 1 Sandbox buy.
    """
    broker = _RecordingBroker()
    events: list[tuple[str, dict[str, object]]] = []
    strat = create_per_instrument_strategy("opening_range_breakout", profile="balanced")
    engine = LiveTradingEngine(
        broker=broker,
        strategy=strat,
        risk=RiskManager(
            starting_equity=100_000,
            limits=RiskLimits(max_open_positions=3),
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=5,
        enforce_eod_square_off=True,
        event_handler=lambda ev, data: events.append((ev, data)),
    )

    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    warmup_bars: list[Candle] = []
    for i in range(19):  # 09:15 .. 10:45 IST
        ts = t0 + timedelta(minutes=5 * i)
        # Opening range = [99, 102] for both symbols during bars 0..2
        if i < 3:
            warmup_bars.append(_c("SYM_EARLY", ts, 100.5, high=102.0, low=99.0))
            warmup_bars.append(_c("SYM_LATE", ts, 100.5, high=102.0, low=99.0))
        else:
            # SYM_EARLY broke out at bar 5 (105.0 > 102.0) before startup
            warmup_bars.append(_c("SYM_EARLY", ts, 105.0, high=105.5, low=104.0))
            # SYM_LATE stayed cleanly inside [99, 102]
            warmup_bars.append(_c("SYM_LATE", ts, 101.2, high=101.8, low=100.2))

    engine.warmup(warmup_bars)
    assert broker.placed == []
    assert strat.state_snapshot("SYM_EARLY")["historical_breakout_seen"] is True
    assert strat.state_snapshot("SYM_LATE")["historical_breakout_seen"] is False

    # Live ticks from 10:50 through 11:00 IST (interval=5m closes bars on next 5m bucket).
    t_live = t0 + timedelta(minutes=95)  # 10:50 IST
    engine.on_tick("SYM_EARLY", 106.0, 100, t_live)
    engine.on_tick("SYM_LATE", 101.5, 100, t_live)
    # Close 10:50 bar at 10:55 IST:
    engine.on_tick("SYM_EARLY", 106.5, 100, t_live + timedelta(minutes=5))
    engine.on_tick("SYM_LATE", 103.5, 100, t_live + timedelta(minutes=5))
    # Close 10:55 bar (with breakout close 103.5 > 102.0) at 11:00 IST:
    engine.on_tick("SYM_LATE", 104.0, 100, t_live + timedelta(minutes=10))
    engine.on_tick("SYM_LATE", 104.2, 100, t_live + timedelta(minutes=15))

    # Only SYM_LATE traded, and only once.
    assert [req.instrument_token for req in broker.placed] == ["SYM_LATE"]
    assert engine.portfolio.has_position("SYM_LATE")
    assert not engine.portfolio.has_position("SYM_EARLY")
    assert any(
        ev == "candle"
        and data.get("token") == "SYM_EARLY"
        and data.get("failed_condition") == "BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP"
        for ev, data in events
    )


def test_restart_with_existing_position_syncs_strategy_and_blocks_duplicates(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "state.json"
    store = StateStore(state_path)
    pf = Portfolio.new(100_000)
    pf.open(OpenPosition("SYM", quantity=10, entry_price=100.0, stop_price=95.0), cost=0.0)
    store.save(pf)

    broker = _RecordingBroker()
    strat = create_per_instrument_strategy("opening_range_breakout", profile="balanced")
    engine = LiveTradingEngine(
        broker=broker,
        strategy=strat,
        risk=RiskManager(starting_equity=100_000),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(state_path),
        atr_period=3,
    )
    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    engine.warmup([_c("SYM", t0 + timedelta(minutes=5 * i), 101.0 + i) for i in range(6)])

    snap = strat.state_snapshot("SYM")
    assert snap["strategy_state"] == OrbState.IN_POSITION.value
    assert snap["in_position"] is True
    assert broker.placed == []

    # Live continuation bars must NOT place a duplicate BUY order.
    engine.on_tick("SYM", 110.0, 100, t0 + timedelta(minutes=30))
    engine.on_tick("SYM", 111.0, 100, t0 + timedelta(minutes=35))
    assert broker.placed == []


def test_synthetic_full_session_orb_simulation_0915_to_1530(tmp_path: Path) -> None:
    broker = _RecordingBroker()
    strat = create_per_instrument_strategy("opening_range_breakout", profile="balanced")
    engine = LiveTradingEngine(
        broker=broker,
        strategy=strat,
        risk=RiskManager(
            starting_equity=100_000,
            limits=RiskLimits(max_open_positions=3),
            sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
        ),
        interval=Interval.FIVE_MINUTE,
        starting_cash=100_000,
        state_store=StateStore(tmp_path / "state.json"),
        atr_period=3,
        enforce_eod_square_off=True,
    )

    t0 = datetime(2026, 12, 18, 9, 15, tzinfo=_IST)
    # 75 5-minute ticks from 09:15 to 15:25 IST (one tick at each bar open, closing previous).
    for i in range(75):
        ts = t0 + timedelta(minutes=5 * i)
        if i <= 3:
            px = 100.0 + 0.3 * i  # OR high ~100.9 (bars 0..2 closed by tick 3)
        elif i < 40:
            px = 102.5 + 0.1 * (i - 4)  # breaks out at bar 4 and holds above OR
        else:
            px = 106.0
        engine.on_tick("RELIANCE", px, 1000, ts)

    # Entered once, flattened cleanly at 15:15 IST EOD square-off, never re-entered.
    buys = [r for r in broker.placed if r.side is OrderSide.BUY]
    sells = [r for r in broker.placed if r.side is OrderSide.SELL]
    assert len(buys) == 1
    assert len(sells) == 1
    assert len(engine.portfolio.positions) == 0
    assert strat.state_snapshot("RELIANCE")["strategy_state"] == OrbState.SESSION_CLOSED.value
    assert engine.reconcile().is_clean is True
