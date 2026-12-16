"""Tests for Phase 2.1 strategy diagnostic engine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from backtesting.diagnostics import diagnose_strategy
from strategies.sma_crossover import SmaCrossoverStrategy


def test_diagnose_strategy_produces_gross_net_and_excursion_stats() -> None:
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    candles = []
    for i in range(45):
        p = 100.0 + i * 0.8 if i < 30 else 124.0 - (i - 30) * 1.2
        candles.append(
            Candle(
                "T",
                Interval.FIVE_MINUTE,
                p,
                p + 0.5,
                p - 0.5,
                p + 0.2,
                2000,
                base + timedelta(minutes=5 * i),
            )
        )

    rep = diagnose_strategy(
        {"T": candles},
        lambda: SmaCrossoverStrategy(fast=3, slow=6),
        initial_capital=50_000.0,
        interval=Interval.FIVE_MINUTE,
        strategy_name="sma_crossover",
        profile="balanced",
    )
    assert rep.net_report.num_trades >= 1
    assert rep.gross_report.total_return_pct >= rep.net_report.total_return_pct
    assert rep.fee_bps_per_trade > 0
    assert rep.slippage_bps_per_trade > 0
    assert rep.excursion.avg_mfe_pct >= 0
    assert "STRATEGY DIAGNOSTIC" in rep.as_text()
