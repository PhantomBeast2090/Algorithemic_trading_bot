"""Phase I-4, I-5 & I-6 tests: exits, collars, allocator, telemetry & shadow orchestrator."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.engine.intraday_allocator import (
    AllocatorConfig,
    IntradayCapitalAllocator,
    IntradayCapitalState,
)
from backend.engine.intraday_competition import IntradayTradeProposal
from backend.engine.intraday_exits import (
    ExitActionKind,
    ExitConfig,
    IntradayExitManager,
    ProtectionState,
)
from backend.engine.intraday_scanner import IntradayInstrument, UniverseTier
from backend.engine.intraday_telemetry import (
    ControlledAdaptationAdvisor,
    DayClassification,
    IntradayShadowOrchestrator,
    TradeLifecycleRecord,
    build_daily_profitability_report,
)
from backend.engine.order_manager import OrderManager
from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from broker.models import OrderSide
from risk.limits import RiskLimits
from risk.manager import RiskManager


def test_fee_aware_breakeven_partial_and_time_stop() -> None:
    t0 = datetime(2026, 12, 23, 5, 0, 0, tzinfo=UTC)
    mgr = IntradayExitManager(
        config=ExitConfig(
            breakeven_trigger_r=1.0,
            partial_profit_r=1.8,
            min_notional_for_partial_inr=40_000.0,
            max_stagnant_bars=3,
        ),
        cost_model=CostModel.upstox_intraday(),
    )
    mgr.register(
        instrument_token="A",
        side="LONG",
        entry_price=1000.0,
        quantity=50,
        stop_price=990.0,  # R = 10
        entry_time=t0,
    )
    # +1.1R -> locks fee-aware breakeven ABOVE 1000.0
    d1 = mgr.evaluate_tick("A", 1011.0, t0 + timedelta(minutes=5))
    assert d1.action is ExitActionKind.UPDATE_STOP
    assert d1.new_stop_price is not None and d1.new_stop_price > 1001.5

    # +2.0R on Rs 50k notional -> partial profit exit
    d2 = mgr.evaluate_tick("A", 1020.0, t0 + timedelta(minutes=10))
    assert d2.action is ExitActionKind.PARTIAL_EXIT and d2.exit_quantity == 25

    # Stagnant time-stop when superior opportunity waits
    mgr.register(
        instrument_token="B",
        side="LONG",
        entry_price=100.0,
        quantity=10,
        stop_price=98.0,
        entry_time=t0,
    )
    for i in range(2):
        res_b = mgr.evaluate_bar(
            "B", high=100.5, low=99.5, close=100.1, atr=0.5, ts=t0 + timedelta(minutes=5 * i)
        )
        assert res_b.action in {ExitActionKind.HOLD, ExitActionKind.UPDATE_STOP}
    d3 = mgr.evaluate_bar(
        "B",
        high=100.5,
        low=99.5,
        close=100.1,
        atr=0.5,
        ts=t0 + timedelta(minutes=15),
        superior_opportunity_waiting=True,
    )
    assert d3.action is ExitActionKind.FULL_EXIT and "time_stop" in d3.reason


def test_marketable_limit_collar_and_sandbox_stop_honesty() -> None:
    buy_lim = OrderManager.marketable_limit_price(
        side=OrderSide.BUY,
        reference_price=1000.0,
        bid_price=999.8,
        ask_price=1000.2,
        collar_bps=15.0,
    )
    sell_lim = OrderManager.marketable_limit_price(
        side=OrderSide.SELL,
        reference_price=1000.0,
        bid_price=999.8,
        ask_price=1000.2,
        collar_bps=15.0,
    )
    assert buy_lim >= 1001.7
    assert sell_lim <= 998.3

    class _SB:
        is_sandbox = True

    om = OrderManager(_SB())
    ord_obj, pstate = om.place_protective_stop(
        instrument_token="A",
        quantity=10,
        position_side="LONG",
        trigger_price=990.0,
        idempotency_key="sl-test",
    )
    assert ord_obj is None and pstate == ProtectionState.CLIENT_MONITOR_ACTIVE.value


def test_intraday_allocator_ranks_batch_enforces_risk_and_gates_kelly() -> None:
    ts = datetime(2026, 12, 23, 5, 0, 0, tzinfo=UTC)
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(
            max_daily_loss_pct=3.0,
            max_open_positions=2,
            max_position_exposure_pct=25.0,
            max_sector_exposure_pct=40.0,
            max_capital_allocation_pct=80.0,
        ),
    )
    props = [
        IntradayTradeProposal(
            "p1",
            ts,
            "T1",
            "LOWEV",
            "IT",
            "LONG",
            "orb",
            500.0,
            495.0,
            515.0,
            60,
            "ok",
            (),
            (),
            56.0,
            22.0,
            40.0,
            18.0,
            45.0,
            0.5,
            2.0,
            25_000.0,
            accepted=True,
        ),
        IntradayTradeProposal(
            "p2",
            ts,
            "T2",
            "HIGHEV",
            "BANKING",
            "LONG",
            "orb",
            1000.0,
            990.0,
            1030.0,
            60,
            "strong",
            (),
            (),
            56.0,
            22.0,
            120.0,
            98.0,
            245.0,
            0.8,
            2.0,
            25_000.0,
            accepted=True,
        ),
        IntradayTradeProposal(
            "p3",
            ts,
            "T3",
            "THIRD",
            "METALS",
            "SHORT",
            "orb",
            200.0,
            202.0,
            194.0,
            60,
            "short",
            (),
            (),
            56.0,
            22.0,
            90.0,
            68.0,
            170.0,
            0.7,
            2.0,
            25_000.0,
            accepted=True,
        ),
    ]
    cap = IntradayCapitalState(
        starting_capital=100_000.0,
        cash=100_000.0,
        open_long_notional=0.0,
        open_short_notional=0.0,
        pending_buy_notional=0.0,
        pending_short_notional=0.0,
        realized_pnl=0.0,
        unrealized_pnl=0.0,
    )
    alloc = IntradayCapitalAllocator(config=AllocatorConfig(enable_kelly=True))
    res = alloc.allocate_batch(
        proposals=props,
        capital_state=cap,
        risk_manager=rm,
        oos_calibration_trades=12,  # below 100 gate
        oos_brier_score=0.30,
        now=ts,
    )
    assert len(res.orders) == 2
    assert res.orders[0].proposal.symbol == "HIGHEV"  # ranked highest net INR
    assert res.orders[1].proposal.symbol == "THIRD"
    assert res.rejected["T1"] == "no_open_slots"
    assert any("Kelly disabled" in r for r in res.rationale)
    assert all(o.notional_inr <= 25_000.0 + 1e-6 for o in res.orders)


def test_daily_profitability_report_advisor_and_shadow_orchestrator(tmp_path) -> None:
    ts = datetime(2026, 12, 23, 9, 0, 0, tzinfo=UTC)
    t_win = TradeLifecycleRecord(
        "t1",
        ts,
        "A",
        "SYM1",
        "LONG",
        "orb",
        (),
        True,
        "ok",
        100.0,
        "COMPLETE",
        "simulated",
        100.0,
        100,
        98.0,
        106.0,
        exit_time=ts + timedelta(minutes=30),
        exit_reason="target",
        exit_price=106.0,
        exit_fill_source="simulated",
        gross_pnl=600.0,
        costs_inr=56.0,
        net_pnl=544.0,
        mfe_inr=650.0,
        mae_inr=-40.0,
        holding_minutes=30.0,
        regime="TRENDING_UP",
        time_bucket="OPEN",
        outcome="CLOSED",
    )
    t_loss = TradeLifecycleRecord(
        "t2",
        ts,
        "B",
        "SYM2",
        "SHORT",
        "orb",
        (),
        True,
        "ok",
        200.0,
        "COMPLETE",
        "simulated",
        200.0,
        50,
        204.0,
        192.0,
        exit_time=ts + timedelta(minutes=15),
        exit_reason="stop",
        exit_price=202.0,
        exit_fill_source="simulated",
        gross_pnl=-100.0,
        costs_inr=56.0,
        net_pnl=-156.0,
        mfe_inr=120.0,
        mae_inr=-100.0,
        holding_minutes=15.0,
        regime="TRENDING_UP",
        time_bucket="MID",
        outcome="CLOSED",
    )
    rep = build_daily_profitability_report(
        session_date="2026-12-23",
        starting_capital=100_000.0,
        trades=[t_win, t_loss],
        opportunities_discovered=10,
        opportunities_rejected=8,
        avg_deployed_capital=20_000.0,
        max_deployed_capital=25_000.0,
        now=ts,
    )
    assert rep.day_class is DayClassification.PROFITABLE
    assert rep.realized_net_pnl == 388.0
    assert rep.long_net_pnl == 544.0 and rep.short_net_pnl == -156.0
    assert ControlledAdaptationAdvisor.diagnose([t_win, t_loss])

    # End-to-end shadow orchestrator submits ZERO orders.
    uni = (IntradayInstrument("BULLCO", "NSE_EQ|BULL", "IT", UniverseTier.TIER_1),)
    t0 = datetime(2026, 12, 23, 3, 45, 0, tzinfo=UTC)
    bars = [
        Candle(
            "NSE_EQ|BULL",
            Interval.FIVE_MINUTE,
            100 + i * 0.2,
            101 + i * 0.2,
            99.5 + i * 0.2,
            100.5 + i * 0.2,
            10000,
            t0 + timedelta(minutes=5 * i),
        )
        for i in range(6)
    ]
    bars.append(
        Candle(
            "NSE_EQ|BULL",
            Interval.FIVE_MINUTE,
            101.8,
            106.5,
            101.7,
            106.0,
            35000,
            t0 + timedelta(minutes=30),
        )
    )
    orch = IntradayShadowOrchestrator(universe=uni, starting_capital=100_000.0)
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(
            max_position_exposure_pct=25.0,
            max_sector_exposure_pct=40.0,
            max_capital_allocation_pct=80.0,
        ),
    )
    out = orch.run_cycle(
        candles_by_token={"NSE_EQ|BULL": bars},
        risk_manager=rm,
        now=t0 + timedelta(minutes=35),
        report_path=tmp_path / "shadow.json",
    )
    assert out["shadow_only"] is True
    assert out["orders_submitted"] == 0
    assert (tmp_path / "shadow.json").exists()
