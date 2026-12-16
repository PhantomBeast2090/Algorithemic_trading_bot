"""Tests for risk-manager-based sizing in the backtest engine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.engine import BacktestEngine
from risk.manager import RiskManager, SizingConfig
from strategies.sma_crossover import SmaCrossoverStrategy

_ZERO_COST = CostModel(
    brokerage_flat=0, brokerage_pct=0, stt_pct_sell=0,
    exchange_txn_pct=0, sebi_pct=0, stamp_duty_pct_buy=0, gst_pct=0,
)


def _candles(prices: list[float]) -> list[Candle]:
    # 2026-07-13 09:15 IST (Monday regular NSE session) = 03:45 UTC.
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    out: list[Candle] = []
    for i, p in enumerate(prices):
        out.append(
            Candle(
                instrument_token="T",
                interval=Interval.FIVE_MINUTE,
                open=p, high=p + 1, low=p - 1, close=p,
                volume=100, start_time=base + timedelta(minutes=5 * i),
            )
        )
    return out


def test_risk_sized_engine_runs_and_sizes_multiple_units() -> None:
    prices = [float(x) for x in range(100, 160)]
    rm = RiskManager(
        starting_equity=100_000,
        sizing=SizingConfig(risk_per_trade_pct=1.0, atr_multiple=2.0),
    )
    engine = BacktestEngine(
        SmaCrossoverStrategy(fast=3, slow=5),
        initial_capital=100_000,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
        risk_manager=rm,
        atr_period=3,  # short warmup so ATR is ready when the entry fires
    )
    result = engine.run(_candles(prices))
    assert result.report.num_trades >= 1
    # With risk sizing, at least one trade should be more than 1 share.
    assert any(t.quantity > 1 for t in result.trades)


def test_fallback_fixed_quantity_without_risk_manager() -> None:
    prices = [float(x) for x in range(100, 160)]
    engine = BacktestEngine(
        SmaCrossoverStrategy(fast=3, slow=5),
        initial_capital=100_000,
        quantity=1,
        slippage_pct=0.0,
        cost_model=_ZERO_COST,
    )
    result = engine.run(_candles(prices))
    assert all(t.quantity == 1 for t in result.trades)
