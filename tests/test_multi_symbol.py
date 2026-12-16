"""Tests for the multi-symbol backtest runner using a fake provider."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from backtesting.multi_symbol import run_multi_symbol
from strategies.sma_crossover import SmaCrossoverStrategy


class _FakeProvider:
    def __init__(self, series: dict[str, list[float]]) -> None:
        self._series = series

    def get_candles(
        self, symbol: str, interval: Interval, start: datetime, end: datetime
    ) -> list[Candle]:
        prices = self._series.get(symbol, [])
        # 2026-07-13 09:15 IST (Monday NSE session) = 03:45 UTC.
        base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
        return [
            Candle(
                instrument_token=symbol,
                interval=interval,
                open=p, high=p + 1, low=p - 1, close=p,
                volume=100, start_time=base + timedelta(minutes=5 * i),
            )
            for i, p in enumerate(prices)
        ]


def test_combined_report_aggregates_trades() -> None:
    provider = _FakeProvider({
        "AAA": [float(x) for x in range(100, 140)],
        "BBB": [float(x) for x in range(200, 240)],
    })
    result = run_multi_symbol(
        provider=provider,
        symbols=["AAA", "BBB"],
        interval=Interval.FIVE_MINUTE,
        start=datetime(2026, 7, 1, tzinfo=UTC),
        end=datetime(2026, 7, 11, tzinfo=UTC),
        strategy_factory=lambda: SmaCrossoverStrategy(fast=3, slow=5),
        capital_per_symbol=5_000,
    )
    assert set(result.per_symbol) == {"AAA", "BBB"}
    assert result.total_trades >= 1


def test_skips_symbols_with_no_data() -> None:
    provider = _FakeProvider({"AAA": [float(x) for x in range(100, 140)], "EMPTY": []})
    result = run_multi_symbol(
        provider=provider,
        symbols=["AAA", "EMPTY"],
        interval=Interval.FIVE_MINUTE,
        start=datetime(2026, 7, 1, tzinfo=UTC),
        end=datetime(2026, 7, 11, tzinfo=UTC),
        strategy_factory=lambda: SmaCrossoverStrategy(fast=3, slow=5),
        capital_per_symbol=5_000,
    )
    assert "EMPTY" not in result.per_symbol
    assert "AAA" in result.per_symbol
