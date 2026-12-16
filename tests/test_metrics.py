"""Tests for performance metrics."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta

import pytest

from backend.marketdata.models import Interval
from backtesting.engine import Trade
from backtesting.metrics import build_report, periods_per_year_for


def test_basic_report_math() -> None:
    equity = [10_000, 10_100, 10_050, 10_300]
    pnls = [100.0, -50.0, 250.0]
    report = build_report(10_000, equity, pnls)

    assert report.num_trades == 3
    assert round(report.win_rate, 2) == round(2 / 3 * 100, 2)
    assert report.profit_factor == (350.0 / 50.0)
    assert round(report.total_return_pct, 2) == 3.0
    assert report.max_drawdown_pct > 0
    assert report.gross_profit == 350.0
    assert report.gross_loss == 50.0
    assert report.max_consecutive_wins == 1
    assert report.max_consecutive_losses == 1


def test_empty_is_safe() -> None:
    report = build_report(10_000, [10_000], [])
    assert report.num_trades == 0
    assert report.profit_factor == 0.0
    assert report.win_rate == 0.0


def test_profit_factor_is_infinite_when_gross_loss_zero() -> None:
    report = build_report(10_000, [10_000, 10_200, 10_500], [200.0, 300.0])
    assert math.isinf(report.profit_factor)
    assert math.isinf(report.payoff_ratio)
    assert "inf" in report.as_text()
    # to_dict must produce strict JSON (no bare Infinity).
    dumped = json.dumps(report.to_dict(), allow_nan=False)
    assert '"inf"' in dumped


def test_sortino_uses_full_n_denominator_and_risk_free_rate() -> None:
    # Returns: +0.02, -0.01, +0.03, +0.02 (N=4, rf=0)
    # Downside squared sum over all N=4: (0 + (-0.01)^2 + 0 + 0) / 4 = 0.0001 / 4 = 2.5e-5
    # dstd = sqrt(2.5e-5) = 0.005; mean = 0.015; daily Sortino = 0.015 / 0.005 = 3.0
    # Annualized (252) = 3.0 * sqrt(252).
    equity = [100.0, 102.0, 100.98, 104.0094, 106.089588]
    r0 = build_report(100.0, equity, [6.09], periods_per_year=252.0, risk_free_rate=0.0)
    expected_sortino = (0.015 / 0.005) * math.sqrt(252.0)
    assert r0.sortino == pytest.approx(expected_sortino, rel=1e-4)

    r_rf = build_report(100.0, equity, [6.09], periods_per_year=252.0, risk_free_rate=0.065)
    assert r_rf.sharpe < r0.sharpe
    assert r_rf.sortino < r0.sortino


def test_holding_bars_turnover_exposure_and_streaks() -> None:
    t0 = datetime(2026, 7, 13, 9, 15, tzinfo=UTC)
    trades = [
        Trade(
            "T", 100.0, 102.0, 10, 18.0,
            t0, t0 + timedelta(minutes=10), 1.0, 1.0, holding_bars=2,
        ),
        Trade(
            "T", 100.0, 99.0, 10, -12.0,
            t0, t0 + timedelta(minutes=15), 1.0, 1.0, holding_bars=3,
        ),
        Trade(
            "T", 100.0, 98.0, 10, -22.0,
            t0, t0 + timedelta(minutes=5), 1.0, 1.0, holding_bars=1,
        ),
    ]
    report = build_report(
        10_000.0,
        [10_000.0, 10_018.0, 10_006.0, 9_984.0],
        [t.pnl for t in trades],
        trades=trades,
        interval=Interval.FIVE_MINUTE,
        total_bars=12,
        bars_in_market=6,
    )
    assert report.avg_holding_bars == pytest.approx(2.0)
    assert report.avg_holding_minutes == pytest.approx(10.0)
    assert report.total_costs == pytest.approx(6.0)
    assert report.exposure_pct == pytest.approx(50.0)
    assert report.max_consecutive_wins == 1
    assert report.max_consecutive_losses == 2
    assert report.turnover > 0


def test_extended_metrics_present_and_sane() -> None:
    equity = [10_000, 10_200, 10_100, 10_400, 10_800]
    pnls = [200.0, -100.0, 300.0, 400.0]
    report = build_report(10_000, equity, pnls, interval=Interval.FIVE_MINUTE)

    assert report.cagr_pct > 0
    assert report.calmar > 0
    assert report.recovery_factor > 0
    assert report.max_dd_duration >= 1


def test_annualization_factor_scales_with_interval() -> None:
    assert periods_per_year_for(Interval.ONE_MINUTE) > periods_per_year_for(
        Interval.FIVE_MINUTE
    )
    assert periods_per_year_for(Interval.ONE_DAY) == 252.0
