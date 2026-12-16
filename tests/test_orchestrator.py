"""End-to-end tests for the 7-agent Central Orchestrator & 11-step adaptation loop."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from agents.orchestrator import OrchestratorAgent
from backend.engine.portfolio import Portfolio
from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.validation import ResearchGates
from risk.kill_switch import KillSwitch
from risk.manager import RiskManager
from strategies.registry import StrategyStatus


def _trending_candles(token: str, days: int = 12, bars_per_day: int = 10) -> list[Candle]:
    """Generate clean alternating swing legs so Donchian / RSI fire across slices."""
    candles: list[Candle] = []
    px = 200.0
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    idx = 0
    for d in range(days):
        day_start = base + timedelta(days=d)
        if day_start.weekday() >= 5:
            continue
        for b in range(bars_per_day):
            ts = day_start + timedelta(minutes=b * 15)
            # Repeating 22-bar rally / 10-bar pullback wave.
            phase = idx % 32
            delta = 1.4 if phase < 22 else -1.1
            nxt = max(20.0, px + delta)
            candles.append(
                Candle(
                    instrument_token=token,
                    interval=Interval.FIFTEEN_MINUTE,
                    open=round(px, 2),
                    high=round(max(px, nxt) + 0.5, 2),
                    low=round(min(px, nxt) - 0.5, 2),
                    close=round(nxt, 2),
                    volume=10_000,
                    start_time=ts,
                )
            )
            px = nxt
            idx += 1
    return candles


def _cleanup_registry(strategy_name: str) -> None:
    from strategies.registry import _DEFAULT_VERSIONS, _VERSIONED_REGISTRY

    for ver in list(_VERSIONED_REGISTRY[strategy_name]):
        if ver != "1.0.0":
            _VERSIONED_REGISTRY[strategy_name].pop(ver, None)
    _DEFAULT_VERSIONS[strategy_name] = "1.0.0"


def test_orchestrator_runs_full_adaptation_loop_and_dedups_second_cycle(
    tmp_path: Path,
) -> None:
    try:
        orch = OrchestratorAgent(
            memory_dir=tmp_path / "mem",
            promotion_path=tmp_path / "mem" / "promotion_registry.json",
            experiments_dir=tmp_path / "exp",
        )
        data = {
            "T1": _trending_candles("T1", days=14),
            "T2": _trending_candles("T2", days=14),
        }
        report = orch.run_adaptation_cycle(
            data,
            strategy_name="rsi_mean_reversion",
            profile="balanced",
            interval=Interval.FIFTEEN_MINUTE,
            max_candidates=2,
            # Permissive test gates still require >= 1 trade & positive return.
            gates=ResearchGates(
                min_profit_factor=0.5,
                min_sharpe=-1.0,
                max_drawdown_pct=20.0,
                min_wf_profitable_pct=0.0,
                min_oos_trades=1,
                min_mc_prob_profit=0.0,
            ),
            cost_model=CostModel(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            slippage_pct=0.0,
        )
        text = report.as_text()
        assert "Adaptation Cycle" in text
        assert report.to_dict()["strategy_name"] == "rsi_mean_reversion"
        assert len(report.candidate_outcomes) >= 1
        assert len(orch.memory.recent_decisions()) >= 4

        # Base 1.0.0 was NEVER modified directly.
        base = orch.registry.get_version("rsi_mean_reversion", "1.0.0")
        assert base is not None and base.version == "1.0.0"

        # Running a second cycle immediately does not repeat already-tried candidates.
        second = orch.run_adaptation_cycle(
            data,
            strategy_name="rsi_mean_reversion",
            profile="balanced",
            interval=Interval.FIFTEEN_MINUTE,
            max_candidates=2,
        )
        assert second.candidate_outcomes == []
    finally:
        _cleanup_registry("rsi_mean_reversion")


def test_orchestrator_kill_switch_blocks_promotion_and_approval_flow(tmp_path: Path) -> None:
    try:
        ks = KillSwitch(tmp_path / "ks.json")
        ks.engage("risk_halt", triggered_by="operator")
        orch = OrchestratorAgent(
            memory_dir=tmp_path / "mem",
            promotion_path=tmp_path / "mem" / "promotion_registry.json",
            experiments_dir=tmp_path / "exp",
        )
        data = {"T1": _trending_candles("T1", days=14)}

        # With kill switch engaged, no candidate can promote to PAPER_TRADING.
        rep = orch.run_adaptation_cycle(
            data,
            strategy_name="rsi_mean_reversion",
            profile="balanced",
            interval=Interval.FIFTEEN_MINUTE,
            portfolio=Portfolio.new(100_000.0),
            risk_manager=RiskManager(starting_equity=100_000.0, kill_switch=ks),
            kill_switch=ks,
            gates=ResearchGates(
                min_profit_factor=0.1,
                min_sharpe=-5.0,
                max_drawdown_pct=50.0,
                min_wf_profitable_pct=0.0,
                min_oos_trades=1,
                min_mc_prob_profit=0.0,
            ),
            cost_model=CostModel(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            slippage_pct=0.0,
        )
        assert rep.risk_audit is not None
        assert rep.risk_audit.approved is False
        assert rep.promoted_version is None
        for co in rep.candidate_outcomes:
            assert co.final_status == StrategyStatus.REJECTED.value
    finally:
        _cleanup_registry("rsi_mean_reversion")
