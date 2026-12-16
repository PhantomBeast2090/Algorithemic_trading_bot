"""Tests for the backtest engine: execution realism, EOD square-off, and accounting."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.engine import BacktestEngine
from risk.limits import RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import Signal, SignalType, Strategy
from strategies.momentum_scalper import MomentumScalperStrategy
from strategies.sma_crossover import SmaCrossoverStrategy

_ZERO_COST = CostModel(
    brokerage_flat=0,
    brokerage_pct=0,
    stt_pct_sell=0,
    exchange_txn_pct=0,
    sebi_pct=0,
    stamp_duty_pct_buy=0,
    gst_pct=0,
)


def _candles(
    prices: list[float],
    *,
    start_ist_hour: int = 9,
    start_ist_min: int = 15,
    day: int = 13,
    volume: int = 1000,
) -> list[Candle]:
    # Convert IST start to UTC (IST = UTC + 5:30).
    base_ist = datetime(2026, 7, day, start_ist_hour, start_ist_min, tzinfo=UTC)
    base_utc = base_ist - timedelta(hours=5, minutes=30)
    return [
        Candle(
            instrument_token="TEST",
            interval=Interval.FIVE_MINUTE,
            open=p,
            high=p,
            low=p,
            close=p,
            volume=volume,
            start_time=base_utc + timedelta(minutes=5 * i),
        )
        for i, p in enumerate(prices)
    ]


class _OneShotEntry(Strategy):
    name = "one_shot"

    def __init__(self, entry_bar: int, exit_bar: int | None = None) -> None:
        self._entry_bar = entry_bar
        self._exit_bar = exit_bar
        self._idx = 0

    def reset(self) -> None:
        self._idx = 0

    def on_candle(self, candle: Candle) -> Signal:
        self._idx += 1
        if self._idx == self._entry_bar:
            return Signal(SignalType.ENTER_LONG, candle.instrument_token, candle.close)
        if self._exit_bar is not None and self._idx == self._exit_bar:
            return Signal(SignalType.EXIT_LONG, candle.instrument_token, candle.close)
        return Signal(SignalType.HOLD, candle.instrument_token, candle.close)


def test_profitable_uptrend_produces_positive_pnl() -> None:
    prices = [float(x) for x in range(100, 140)]
    engine = BacktestEngine(
        SmaCrossoverStrategy(fast=3, slow=5),
        initial_capital=10_000,
        quantity=1,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
    )
    result = engine.run(_candles(prices))
    assert result.report.num_trades >= 1
    assert result.report.total_return_pct > 0
    assert len(result.equity_curve) == len(prices) + 1


def test_no_signals_no_trades() -> None:
    engine = BacktestEngine(SmaCrossoverStrategy(fast=3, slow=20), initial_capital=10_000)
    result = engine.run(_candles([100.0, 101.0, 102.0]))
    assert result.report.num_trades == 0
    assert result.report.final_equity == 10_000


def test_next_open_fill_prevents_lookahead() -> None:
    # Signal fires on bar 1 close (100.0); bar 2 opens at 110.0 and closes at 120.0.
    # Under next_open, entry must occur at bar 2 open (110.0), not bar 1 close (100.0).
    base_utc = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)  # 09:15 IST
    candles = [
        Candle("T", Interval.FIVE_MINUTE, 100.0, 101.0, 99.0, 100.0, 1000, base_utc),
        Candle(
            "T",
            Interval.FIVE_MINUTE,
            110.0,
            121.0,
            109.0,
            120.0,
            1000,
            base_utc + timedelta(minutes=5),
        ),
        Candle(
            "T",
            Interval.FIVE_MINUTE,
            125.0,
            126.0,
            124.0,
            125.0,
            1000,
            base_utc + timedelta(minutes=10),
        ),
    ]
    engine = BacktestEngine(
        _OneShotEntry(entry_bar=1, exit_bar=2),
        initial_capital=10_000,
        quantity=1,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        fill_mode="next_open",
    )
    result = engine.run(candles)
    assert len(result.trades) == 1
    assert result.trades[0].entry_price == 110.0
    assert result.trades[0].exit_price == 125.0
    assert result.trades[0].holding_bars == 1


def test_intraday_eod_square_off_at_1515_ist() -> None:
    # Build bars from 15:00 IST to 15:25 IST on Monday, then 09:15 IST Tuesday.
    day1 = _candles(
        [100.0, 101.0, 102.0, 103.0, 104.0, 105.0],
        start_ist_hour=15,
        start_ist_min=0,
        day=13,
    )
    day2 = _candles([120.0, 121.0], start_ist_hour=9, start_ist_min=15, day=14)
    engine = BacktestEngine(
        _OneShotEntry(entry_bar=1, exit_bar=None),
        initial_capital=10_000,
        quantity=1,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        fill_mode="next_open",
    )
    result = engine.run(day1 + day2)
    assert len(result.trades) == 1
    assert result.trades[0].exit_reason == "eod_square_off"
    assert result.data_quality.eod_square_offs == 1
    # Must close on Day 1 (15:15 IST = index 3 -> open 103.0), never carry to Day 2 (120.0).
    assert result.trades[0].exit_price == 103.0
    assert result.trades[0].holding_bars == 2


def test_gap_down_stop_fills_at_candle_open() -> None:
    base_utc = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    candles = [
        Candle("T", Interval.FIVE_MINUTE, 100.0, 102.0, 98.0, 100.0, 1000, base_utc),
        Candle(
            "T", Interval.FIVE_MINUTE, 100.0, 102.0, 98.0, 100.0, 1000,
            base_utc + timedelta(minutes=5),
        ),
        Candle(
            "T", Interval.FIVE_MINUTE, 100.0, 102.0, 98.0, 100.0, 1000,
            base_utc + timedelta(minutes=10),
        ),
        # Signal fires bar 4 (index 3) -> enters bar 5 open=100, stop around 92.
        Candle(
            "T", Interval.FIVE_MINUTE, 100.0, 102.0, 98.0, 100.0, 1000,
            base_utc + timedelta(minutes=15),
        ),
        Candle(
            "T", Interval.FIVE_MINUTE, 100.0, 101.0, 99.0, 100.0, 1000,
            base_utc + timedelta(minutes=20),
        ),
        # Bar 6 gaps down to open=80.0 (far below stop=92.0). Must fill at 80.0!
        Candle(
            "T", Interval.FIVE_MINUTE, 80.0, 85.0, 79.0, 82.0, 1000,
            base_utc + timedelta(minutes=25),
        ),
    ]
    rm = RiskManager(
        starting_equity=100_000,
        sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
    )
    engine = BacktestEngine(
        _OneShotEntry(entry_bar=4),
        initial_capital=100_000,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        risk_manager=rm,
        atr_period=2,
        fill_mode="next_open",
    )
    result = engine.run(candles)
    assert len(result.trades) == 1
    assert result.trades[0].exit_reason == "stop_loss"
    assert result.trades[0].exit_price == 80.0


def test_cash_cap_prevents_hidden_leverage() -> None:
    # Tiny bar range (0.02) vs price (1000): risk-based qty would be ~250 shares
    # (~Rs 250,000 notional) on Rs 10,000 capital. Cash cap must bound qty <= 10.
    base_utc = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    candles = [
        Candle(
            "T",
            Interval.FIVE_MINUTE,
            1000.0,
            1000.01,
            999.99,
            1000.0,
            10_000,
            base_utc + timedelta(minutes=5 * i),
        )
        for i in range(10)
    ]
    rm = RiskManager(
        starting_equity=10_000,
        sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=1.0),
    )
    engine = BacktestEngine(
        _OneShotEntry(entry_bar=4, exit_bar=8),
        initial_capital=10_000,
        slippage_pct=0.0,
        cost_model=CostModel(),
        risk_manager=rm,
        atr_period=2,
        enforce_cash_cap=True,
    )
    result = engine.run(candles)
    assert len(result.trades) == 1
    assert result.trades[0].quantity <= 10
    assert result.data_quality.partial_fills >= 1
    assert all(eq >= 0 for eq in result.equity_curve)


def test_strategy_resyncs_after_stop_loss() -> None:
    # MomentumScalper enters on cross up, gets stopped out, then crosses down & up again.
    # It must be able to take the second entry rather than getting stuck in _in_position=True.
    base_utc = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    closes = [
        100, 99, 98, 97, 96,       # downtrend
        99, 102, 103,              # cross up -> entry
        95, 94, 93,                # sharp drop -> stop-loss & cross down
        97, 101, 105, 107,         # second cross up -> second entry
    ]
    candles = [
        Candle(
            "T",
            Interval.FIVE_MINUTE,
            float(p),
            float(p) + 0.5,
            float(p) - 0.5,
            float(p),
            1000,
            base_utc + timedelta(minutes=5 * i),
        )
        for i, p in enumerate(closes)
    ]
    rm = RiskManager(
        starting_equity=100_000,
        limits=RiskLimits(max_consecutive_losses=10, max_daily_loss_pct=50.0),
        sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=1.0),
    )
    engine = BacktestEngine(
        MomentumScalperStrategy(fast=2, slow=4),
        initial_capital=100_000,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        risk_manager=rm,
        atr_period=2,
    )
    result = engine.run(candles)
    assert result.report.num_trades >= 2
    assert any(t.exit_reason == "stop_loss" for t in result.trades)


def test_candle_sanitization_and_liquidity_cap() -> None:
    base_utc = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    candles = [
        Candle("T", Interval.FIVE_MINUTE, math.nan, 101, 99, 100, 100, base_utc),  # invalid
        Candle("T", Interval.FIVE_MINUTE, 100, 101, 99, 100, 100, base_utc),       # valid
        Candle("T", Interval.FIVE_MINUTE, 100, 101, 99, 100, 100, base_utc),       # duplicate
        Candle("T", Interval.FIVE_MINUTE, 101, 102, 100, 101, 100, base_utc + timedelta(minutes=5)),
        Candle("T", Interval.FIVE_MINUTE, 102, 103, 101, 102, 10, base_utc + timedelta(minutes=10)),
    ]
    engine = BacktestEngine(
        _OneShotEntry(entry_bar=1, exit_bar=2),
        initial_capital=100_000,
        quantity=50,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        max_volume_participation=0.10,  # caps bar 2 (vol=100) to 10 shares
    )
    result = engine.run(candles)
    assert result.data_quality.dropped_invalid == 1
    assert result.data_quality.dropped_duplicates == 1
    assert result.data_quality.partial_fills == 1
    assert result.trades[0].quantity == 10


def test_daily_interval_executes_next_open_across_dates() -> None:
    base = datetime(2026, 7, 13, 0, 0, tzinfo=UTC)  # Monday..Thursday
    candles = [
        Candle("T", Interval.ONE_DAY, 100, 101, 99, 100, 1000, base + timedelta(days=i))
        for i in range(4)
    ]
    engine = BacktestEngine(
        _OneShotEntry(entry_bar=1, exit_bar=3),
        initial_capital=10_000,
        quantity=1,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        fill_mode="next_open",
    )
    result = engine.run(candles)
    assert result.report.num_trades == 1
    assert result.data_quality.rejected_orders == 0
