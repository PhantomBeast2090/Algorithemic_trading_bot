"""Tests for the RiskManager facade and pre-trade order validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from risk.kill_switch import KillSwitch
from risk.limits import HaltReason, RiskLimits
from risk.manager import RiskManager, SizingConfig


def test_size_position_produces_plan() -> None:
    rm = RiskManager(
        starting_equity=10_000,
        sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
    )
    plan = rm.size_position(entry_price=100, atr=2.0, is_long=True)
    assert plan.approved
    # stop = 100 - 2*2 = 96; per-share risk = 4; budget 100 -> 25 shares.
    assert plan.stop_price == 96
    assert plan.quantity == 25


def test_manager_halts_after_daily_loss() -> None:
    rm = RiskManager(
        starting_equity=10_000,
        limits=RiskLimits(max_daily_loss_pct=3.0, max_consecutive_losses=99),
    )
    rm.open_registered()
    rm.record_trade(-400)  # 4% loss
    assert rm.halted
    plan = rm.size_position(entry_price=100, atr=2.0)
    assert plan.approved is False


def test_kill_switch_blocks_entry_and_sizing_but_allows_sell() -> None:
    ks = KillSwitch()
    rm = RiskManager(starting_equity=100_000, kill_switch=ks)
    ks.engage("emergency", triggered_by="operator")

    assert rm.halted is True
    assert rm.halt_reason is HaltReason.KILL_SWITCH
    assert rm.approve_entry() is False
    assert rm.size_position(entry_price=100.0, atr=2.0).approved is False

    buy_res = rm.validate_order(
        instrument_token="NSE_EQ|RELIANCE", side="BUY", quantity=10, price=100.0
    )
    assert buy_res.approved is False
    assert buy_res.reason == "KILL_SWITCH"

    sell_res = rm.validate_order(
        instrument_token="NSE_EQ|RELIANCE", side="SELL", quantity=10, price=100.0
    )
    assert sell_res.approved is True
    assert sell_res.approved_quantity == 10


def test_validate_order_stale_data_and_liquidity_filters() -> None:
    now = datetime(2026, 7, 17, 6, 0, tzinfo=UTC)
    rm = RiskManager(
        starting_equity=100_000,
        limits=RiskLimits(
            max_data_age_seconds=30.0,
            min_candle_volume=500,
            min_avg_turnover=100_000.0,
        ),
    )
    stale = rm.validate_order(
        instrument_token="T1",
        side="BUY",
        quantity=10,
        price=100.0,
        data_timestamp=now - timedelta(seconds=45),
        wall_clock_now=now,
        candle_volume=2000,
    )
    assert stale.approved is False
    assert stale.reason == "STALE_DATA"

    low_vol = rm.validate_order(
        instrument_token="T1",
        side="BUY",
        quantity=10,
        price=300.0,
        data_timestamp=now - timedelta(seconds=5),
        wall_clock_now=now,
        candle_volume=400,
    )
    assert low_vol.approved is False
    assert low_vol.reason == "low_liquidity_volume"

    low_turn = rm.validate_order(
        instrument_token="T1",
        side="BUY",
        quantity=10,
        price=100.0,
        data_timestamp=now - timedelta(seconds=5),
        wall_clock_now=now,
        candle_volume=600,  # 60,000 < 100,000 min turnover
    )
    assert low_turn.approved is False
    assert low_turn.reason == "low_liquidity_turnover"


def test_validate_order_exposure_sector_allocation_and_qty_caps() -> None:
    rm = RiskManager(
        starting_equity=100_000,
        limits=RiskLimits(
            max_position_exposure_pct=25.0,  # 25,000
            max_sector_exposure_pct=35.0,  # 35,000 across banks
            max_capital_allocation_pct=50.0,  # 50,000 total
            max_order_quantity=30,
            max_risk_per_trade_amount=800.0,
        ),
        sector_map={"HDFC": "banks", "ICICI": "banks", "TCS": "it"},
    )
    open_positions = {
        "HDFC": {"quantity": 200, "entry_price": 100.0},  # 20,000 in banks
    }
    marks = {"HDFC": 100.0}

    # ICICI wants 50 shares @ 1,000 (stop=950 -> 50 risk/sh -> rupee risk cap=16 shares).
    # Sector remaining = 35,000 - 20,000 = 15,000 -> 15 shares!
    res = rm.validate_order(
        instrument_token="ICICI",
        side="BUY",
        quantity=50,
        price=1_000.0,
        stop_price=950.0,
        open_positions=open_positions,
        marks=marks,
    )
    assert res.approved is True
    assert res.approved_quantity == 15
    assert "clamped:max_sector_exposure" in res.warnings

    # Partial exit decrements cash/equity without shrinking open_positions count.
    rm.open_registered()
    rm.record_trade(150.0, position_closed=False)
    assert rm.state.open_positions == 1
    rm.record_trade(50.0, position_closed=True)
    assert rm.state.open_positions == 0
