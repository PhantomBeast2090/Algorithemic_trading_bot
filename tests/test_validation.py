"""Tests for Phase 1 validation harness: walk-forward, splits, multi-symbol, gates, sensitivity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.marketdata.models import Candle, Interval
from backtesting.metrics import build_report
from backtesting.monte_carlo import monte_carlo
from backtesting.multi_symbol import align_equity_curves
from backtesting.validation import (
    ResearchGates,
    cost_sensitivity_analysis,
    evaluate_research_gates,
    parameter_stability_analysis,
    regime_performance_breakdown,
)
from backtesting.walkforward import WalkForwardResult, chronological_split, walk_forward
from strategies.sma_crossover import SmaCrossoverStrategy


def _multi_day_candles(days: int = 5, bars_per_day: int = 20) -> list[Candle]:
    out: list[Candle] = []
    price = 100.0
    for d in range(days):
        # Mon..Fri 2026-07-13..17 starting at 09:15 IST (= 03:45 UTC).
        base = datetime(2026, 7, 13 + d, 3, 45, tzinfo=UTC)
        for b in range(bars_per_day):
            out.append(
                Candle(
                    instrument_token="TEST",
                    interval=Interval.FIVE_MINUTE,
                    open=price,
                    high=price + 0.5,
                    low=price - 0.5,
                    close=price + 0.4,
                    volume=1000,
                    start_time=base + timedelta(minutes=5 * b),
                )
            )
            price += 0.5
    return out


def test_walk_forward_splits_into_windows() -> None:
    candles = _multi_day_candles(days=4, bars_per_day=25)
    result = walk_forward(
        candles,
        lambda: SmaCrossoverStrategy(fast=3, slow=5),
        n_windows=4,
        initial_capital=100_000,
        interval=Interval.FIVE_MINUTE,
    )
    assert len(result.windows) == 4
    assert result.profitable_window_pct >= 50.0
    assert result.best_window_pct >= result.worst_window_pct


def test_walk_forward_handles_short_series() -> None:
    candles = _multi_day_candles(days=1, bars_per_day=2)
    result = walk_forward(
        candles,
        lambda: SmaCrossoverStrategy(fast=3, slow=5),
        n_windows=5,
        interval=Interval.FIVE_MINUTE,
    )
    assert len(result.windows) <= 1


def test_chronological_split_with_embargo() -> None:
    candles = _multi_day_candles(days=5, bars_per_day=10)
    split = chronological_split(candles, embargo_bars=2)
    assert split.train and split.validation and split.holdout
    assert split.train[-1].start_time < split.validation[0].start_time
    assert split.validation[-1].start_time < split.holdout[0].start_time


def test_align_equity_curves_handles_staggered_timestamps() -> None:
    t0 = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=5)
    t2 = t0 + timedelta(minutes=10)
    ts_a, eq_a = [t0, t2], [5000.0, 5100.0, 5200.0]
    ts_b, eq_b = [t1, t2], [5000.0, 4900.0, 5050.0]

    aligned_ts, combined = align_equity_curves([(ts_a, eq_a), (ts_b, eq_b)], [5000.0, 5000.0])
    assert aligned_ts == [t0, t1, t2]
    # Initial: 10000; t0: 5100+5000=10100; t1: 5100+4900=10000; t2: 5200+5050=10250
    assert combined == [10_000.0, 10_100.0, 10_000.0, 10_250.0]


def test_monte_carlo_percentiles_and_ci() -> None:
    pnls = [100.0, -50.0, 200.0, -30.0, 150.0, -80.0, 60.0, -20.0]
    result = monte_carlo(pnls, initial_capital=10_000, n_sims=500, seed=1)
    assert result.n_sims == 500
    assert result.mean_return_ci_low <= result.return_p5 <= result.return_p50 <= result.return_p95
    assert result.return_p95 <= result.mean_return_ci_high
    assert result.max_dd_p50 <= result.max_dd_p95
    assert 0.0 <= result.prob_profit <= 1.0
    assert 0.0 <= result.prob_dd_exceeds <= 1.0


def test_monte_carlo_deterministic_and_invalid_method() -> None:
    pnls = [10.0, -5.0, 7.0, -3.0]
    a = monte_carlo(pnls, 10_000, n_sims=200, seed=42)
    b = monte_carlo(pnls, 10_000, n_sims=200, seed=42)
    assert a.return_p50 == b.return_p50
    with pytest.raises(ValueError, match="Unsupported Monte Carlo method"):
        monte_carlo(pnls, 10_000, method="invalid")


def test_monte_carlo_empty_is_safe() -> None:
    result = monte_carlo([], 10_000, n_sims=100)
    assert result.n_sims == 0
    assert result.prob_profit == 0.0


def test_all_positive_trades_never_lose() -> None:
    result = monte_carlo([50.0, 40.0, 60.0], 10_000, n_sims=300, seed=3)
    assert result.prob_profit == 1.0
    assert result.max_dd_p95 == 0.0


def test_research_gates_passed_rejected_and_inconclusive() -> None:
    good_eq = [10_000.0 + 50.0 * i for i in range(120)]
    good_pnls = [50.0 if i % 4 != 0 else -15.0 for i in range(110)]
    rep_good = build_report(10_000.0, good_eq, good_pnls, interval=Interval.FIVE_MINUTE)
    wf_good = WalkForwardResult([], 80.0, 2.0, 0.5, 1.0, 3.0, 4.0)
    mc_good = monte_carlo(good_pnls, 10_000.0, n_sims=200, seed=1)
    assert evaluate_research_gates(rep_good, wf_good, mc_good).status == "PASSED"

    # Small sample but positive -> INCONCLUSIVE.
    rep_small = build_report(10_000.0, good_eq[:20], good_pnls[:15], interval=Interval.FIVE_MINUTE)
    mc_small = monte_carlo(good_pnls[:15], 10_000.0, n_sims=200, seed=1)
    assert evaluate_research_gates(rep_small, wf_good, mc_small).status == "INCONCLUSIVE"

    # Losing strategy -> REJECTED.
    bad_eq = [10_000.0 - 50.0 * i for i in range(30)]
    bad_pnls = [-50.0 for _ in range(25)]
    rep_bad = build_report(10_000.0, bad_eq, bad_pnls, interval=Interval.FIVE_MINUTE)
    wf_bad = WalkForwardResult([], 0.0, -2.0, 1.0, -3.0, -1.0, -2.0)
    mc_bad = monte_carlo(bad_pnls, 10_000.0, n_sims=200, seed=1)
    dec_bad = evaluate_research_gates(
        rep_bad, wf_bad, mc_bad, gates=ResearchGates(), n_variants_tested=3
    )
    assert dec_bad.status == "REJECTED"
    assert any("Multiple-testing" in w for w in dec_bad.warnings)


def test_cost_sensitivity_parameter_stability_and_regime_breakdown() -> None:
    candles = _multi_day_candles(days=3, bars_per_day=25)
    sens = cost_sensitivity_analysis(
        {"TEST": candles},
        lambda: SmaCrossoverStrategy(fast=3, slow=5),
        capital_per_symbol=10_000.0,
        multipliers=(0.5, 2.0),
    )
    assert len(sens) == 2
    assert sens[0].total_costs <= sens[1].total_costs
    assert sens[0].total_return_pct >= sens[1].total_return_pct

    stab = parameter_stability_analysis(
        candles,
        {
            "3/5": lambda: SmaCrossoverStrategy(fast=3, slow=5),
            "5/10": lambda: SmaCrossoverStrategy(fast=5, slow=10),
        },
        initial_capital=10_000.0,
    )
    assert len(stab.variants) == 2
    assert stab.min_return_pct <= stab.mean_return_pct <= stab.max_return_pct

    from backtesting.engine import BacktestEngine

    res = BacktestEngine(
        SmaCrossoverStrategy(fast=3, slow=5), initial_capital=10_000.0
    ).run(candles)
    reg = regime_performance_breakdown({"TEST": candles}, res.trades)
    assert sum(b.trades for b in reg.values()) == len(res.trades)
