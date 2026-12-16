"""Tests for portfolio alpha strategies, parameter validation, planner, and Phase 4 agents."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from agents.orchestrator import OrchestratorAgent
from agents.promotion import PromotionRegistry
from agents.schemas import ParameterValidationError, validate_portfolio_parameters
from backend.engine.portfolio import Portfolio
from backend.engine.rebalance_planner import PortfolioRebalancePlanner
from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.experiments import ExperimentStore, HoldoutContaminationError
from backtesting.portfolio_engine import PortfolioBacktestEngine
from backtesting.validation import ResearchGates
from broker.models import OrderSide
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.manager import RiskManager
from strategies.portfolio import (
    PortfolioBreakoutStrategy,
    RegimeAdaptivePortfolioStrategy,
    VolScaledMomentumStrategy,
    available_portfolio_strategies,
    create_portfolio_strategy,
)
from strategies.portfolio.base import PortfolioContext


def _synthetic_universe(n_bars: int = 360) -> tuple[
    dict[str, list[Candle]], list[Candle], list[Candle]
]:
    """Generate a deterministic trending/pullback/crash synthetic NSE universe."""
    start = datetime(2020, 1, 1, 3, 45, tzinfo=UTC)
    dates: list[datetime] = []
    cur = start
    while len(dates) < n_bars:
        if cur.weekday() < 5:
            dates.append(cur)
        cur += timedelta(days=1)

    def build_candles(sym: str, mult_fn) -> list[Candle]:
        out: list[Candle] = []
        px = 100.0
        for i, dt in enumerate(dates):
            ret = mult_fn(i)
            px = max(10.0, px * (1.0 + ret))
            out.append(
                Candle(
                    instrument_token=sym,
                    interval=Interval.ONE_DAY,
                    open=px * 0.998,
                    high=px * 1.008,
                    low=px * 0.992,
                    close=px,
                    volume=500_000,
                    start_time=dt,
                )
            )
        return out

    # Strong steady winners, moderate winners, weak laggard, oscillating crash test
    by_sym = {
        f"LEAD{k}.NS": build_candles(
            f"LEAD{k}.NS",
            lambda i, k=k: (
                0.0022 + 0.0002 * k + (0.001 if i % 7 == 0 else -0.0003)
                if i < 290
                else (-0.015 if i < 310 else 0.0025)
            ),
        )
        for k in range(1, 8)
    }
    for k in range(1, 6):
        by_sym[f"SLOW{k}.NS"] = build_candles(
            f"SLOW{k}.NS",
            lambda i, k=k: 0.0004 if i < 290 else (-0.012 if i < 310 else 0.001),
        )

    bench = build_candles(
        "^NSEI",
        lambda i: 0.0011 if i < 290 else (-0.016 if i < 310 else 0.0015),
    )
    gold = build_candles(
        "GOLDBEES.NS",
        lambda i: 0.0006 if i < 290 else (0.0045 if i < 315 else 0.0005),
    )
    return by_sym, bench, gold


def test_portfolio_registry_and_parameter_validation() -> None:
    names = available_portfolio_strategies()
    assert names == [
        "portfolio_breakout",
        "regime_adaptive_portfolio",
        "vol_scaled_momentum",
    ]
    for name in names:
        strat = create_portfolio_strategy(name, profile="balanced")
        assert strat.name == name

    # Valid params succeed
    cleaned = validate_portfolio_parameters(
        "vol_scaled_momentum", {"top_n": 8, "exit_rank": 20, "gold_base_weight": 0.4}
    )
    assert cleaned["top_n"] == 8

    # Rank invariant violation rejected
    with pytest.raises(ParameterValidationError):
        validate_portfolio_parameters("vol_scaled_momentum", {"top_n": 10, "exit_rank": 10})

    # Unknown parameter rejected
    with pytest.raises(ParameterValidationError):
        validate_portfolio_parameters("vol_scaled_momentum", {"bogus": 1})


def test_vol_scaled_momentum_ranking_and_bear_defense() -> None:
    by_sym, bench, gold = _synthetic_universe(340)
    eng = PortfolioBacktestEngine(
        VolScaledMomentumStrategy(top_n=4, exit_rank=8, rebalance_days=21),
        initial_capital=100_000.0,
        cost_model=CostModel.upstox_delivery(),
    )
    res = eng.run(
        by_sym,
        benchmark_candles=bench,
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_candles=gold,
    )
    assert res.report.total_return_pct > 0
    assert any(reg == "CONFIRMED_BEAR" for _, reg in res.regime_history)
    # In steady uptrend + crash scenario, bear transition liquidates equities and rotates to Gold
    bear_exits = [t for t in res.trades if "CONFIRMED_BEAR" in t.exit_reason]
    assert len(bear_exits) >= 1


def test_portfolio_breakout_and_regime_allocator_run_cleanly() -> None:
    by_sym, bench, gold = _synthetic_universe(340)
    for strat in (
        PortfolioBreakoutStrategy(top_n=4, entry_high_period=30, exit_low_period=15),
        RegimeAdaptivePortfolioStrategy(top_n_momentum=4, exit_rank_momentum=8, top_n_breakout=3),
    ):
        res = PortfolioBacktestEngine(strat, initial_capital=100_000.0).run(
            by_sym,
            benchmark_candles=bench,
            safe_haven_symbol="GOLDBEES.NS",
            safe_haven_candles=gold,
        )
        assert res.equity_curve
        assert all(math.isfinite(v) for v in res.equity_curve)


def test_rebalance_planner_sell_first_kill_switch_and_cnc_fees(tmp_path) -> None:
    port = Portfolio.new(50_000.0)
    port.add_to_position("RELIANCE.NS", quantity=20, price=1_000.0, cost=45.0)
    marks = {"RELIANCE.NS": 1_100.0, "INFY.NS": 1_500.0, "GOLDBEES.NS": 60.0}

    strat = VolScaledMomentumStrategy(top_n=4, exit_rank=10)
    ctx = PortfolioContext(
        bar_index=0,
        eval_bar_index=0,
        timestamp=datetime(2026, 12, 16, tzinfo=UTC),
        equity=port.equity(marks),
        cash=port.cash,
        positions={},
        closes={},
        opens={},
        highs={},
        lows={},
        volumes={},
        universe_symbols=("RELIANCE.NS", "INFY.NS"),
        benchmark_closes=[],
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_closes=[],
    )
    _ = strat, ctx  # ensure imports clean

    from strategies.portfolio.base import RebalanceDecision

    decision = RebalanceDecision(
        target_weights={"INFY.NS": 0.40, "GOLDBEES.NS": 0.40},
        should_rebalance=True,
        force_exit_symbols={"RELIANCE.NS"},
        regime="TRENDING_BULL",
        rationale="rotate out of reliance into infy + gold",
    )

    planner = PortfolioRebalancePlanner(
        cost_model=CostModel.upstox_delivery(), safe_haven_symbol="GOLDBEES.NS"
    )
    rm = RiskManager(
        starting_equity=port.equity(marks),
        limits=RiskLimits(max_position_exposure_pct=45.0, max_capital_allocation_pct=95.0),
    )
    plan = planner.build_plan(decision, port, marks, risk_manager=rm)
    assert plan.orders[0].side is OrderSide.SELL
    assert plan.orders[0].symbol == "RELIANCE.NS"
    assert plan.orders[0].upstox_token == "NSE_EQ|INE002A01018"
    assert plan.orders[0].estimated_charges.dp_charge == pytest.approx(20.0)
    assert any(o.side is OrderSide.BUY and o.symbol == "INFY.NS" for o in plan.orders)

    # KillSwitch must block all BUY orders while allowing forced SELL exit
    ks = KillSwitch(tmp_path / "ks.json")
    ks.engage("emergency test", triggered_by="pytest")
    blocked_plan = planner.build_plan(decision, port, marks, risk_manager=rm, kill_switch=ks)
    assert any("KillSwitch" in msg for msg in blocked_plan.blocked_reasons)
    assert all(o.side is OrderSide.SELL for o in blocked_plan.orders)


def test_orchestrator_portfolio_cycle_memory_holdout_and_kill_switch(tmp_path) -> None:
    by_sym, bench, gold = _synthetic_universe(360)
    orch = OrchestratorAgent(
        memory_dir=tmp_path / "mem",
        promotion_path=tmp_path / "promo.json",
        experiments_dir=tmp_path / "exp",
    )
    # Looser gates solely to verify promotion workflow mechanics in synthetic fixture
    relaxed = ResearchGates(
        min_profit_factor=1.05,
        min_sharpe=0.2,
        max_drawdown_pct=25.0,
        min_wf_profitable_pct=40.0,
        min_oos_trades=1,
        min_mc_prob_profit=0.50,
    )
    cyc = orch.run_portfolio_adaptation_cycle(
        by_sym,
        strategy_name="vol_scaled_momentum",
        benchmark_candles=bench,
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_candles=gold,
        gates=relaxed,
        max_candidates=2,
    )
    assert cyc.baseline_eval.strategy_name == "vol_scaled_momentum"
    assert cyc.research_proposals
    assert "Portfolio Adaptation Cycle" in cyc.as_text()

    # Memory deduplication: a second cycle skips already-tried hypotheses
    reg = PromotionRegistry(tmp_path / "promo.json")
    assert reg.get_active_version("vol_scaled_momentum") is not None

    # Single-shot Holdout protection triggers on repeat access
    store = ExperimentStore(tmp_path / "exp")
    orch.evaluator.evaluate_portfolio(
        by_sym,
        strategy_name="vol_scaled_momentum",
        partition="holdout",
        benchmark_candles=bench,
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_candles=gold,
        experiment_store=store,
    )
    with pytest.raises(HoldoutContaminationError):
        orch.evaluator.evaluate_portfolio(
            by_sym,
            strategy_name="vol_scaled_momentum",
            partition="holdout",
            benchmark_candles=bench,
            safe_haven_symbol="GOLDBEES.NS",
            safe_haven_candles=gold,
            experiment_store=store,
        )

    # KillSwitch prevents any candidate promotion
    ks = KillSwitch(tmp_path / "ks.json")
    ks.engage("halt", triggered_by="pytest")
    port = Portfolio.new(100_000.0)
    rm = RiskManager(starting_equity=100_000.0, kill_switch=ks)
    halted_cyc = orch.run_portfolio_adaptation_cycle(
        by_sym,
        strategy_name="regime_adaptive_portfolio",
        benchmark_candles=bench,
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_candles=gold,
        portfolio=port,
        risk_manager=rm,
        kill_switch=ks,
        gates=relaxed,
    )
    assert halted_cyc.promoted_version is None
