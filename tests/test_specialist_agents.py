"""Tests for MarketIntelligence, Risk, Research, Evaluation, and Repair agents."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from agents.evaluation_agent import EvaluationAgent
from agents.market_intelligence import MarketIntelligenceAgent
from agents.memory import MemoryAgent
from agents.promotion import PromotionRegistry
from agents.repair_agent import RepairAgent
from agents.research_agent import ResearchAgent
from agents.risk_agent import RiskAgent
from backend.engine.portfolio import OpenPosition, Portfolio
from backend.marketdata.models import Candle, Interval
from backtesting.experiments import ExperimentStore
from risk.kill_switch import KillSwitch
from risk.limits import HaltReason, RiskLimits
from risk.manager import RiskManager
from strategies.regime import MarketRegime
from strategies.registry import StrategyStatus


def _make_candles(
    token: str,
    *,
    days: int = 8,
    bars_per_day: int = 12,
    drift: float = 0.6,
    oscillation: float = 0.2,
    abnormal_last: bool = False,
) -> list[Candle]:
    # 03:45 UTC = 09:15 IST on Mon 2026-07-13; consecutive trading weekdays.
    out: list[Candle] = []
    px = 200.0
    base_day = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    idx = 0
    for d in range(days):
        day_start = base_day + timedelta(days=d)
        # Skip Sat/Sun if d crosses weekend
        if day_start.weekday() >= 5:
            continue
        for b in range(bars_per_day):
            ts = day_start + timedelta(minutes=b * 15)
            wave = oscillation if idx % 2 == 0 else -oscillation * 0.5
            nxt = max(10.0, px + drift + wave)
            is_spike = abnormal_last and d == days - 1 and b == bars_per_day - 1
            spread = 0.6 if not abnormal_last else (12.0 if is_spike else 0.4)
            high = max(px, nxt) + spread
            low = min(px, nxt) - spread * 0.4
            out.append(
                Candle(
                    instrument_token=token,
                    interval=Interval.FIFTEEN_MINUTE,
                    open=round(px, 2),
                    high=round(high, 2),
                    low=round(low, 2),
                    close=round(nxt, 2),
                    volume=5000 + idx * 50,
                    start_time=ts,
                )
            )
            px = nxt
            idx += 1
    return out


def test_market_intelligence_and_research_agent(tmp_path: Path) -> None:
    mem = MemoryAgent(tmp_path / "mem")
    data = {
        "T1": _make_candles("T1", days=6, drift=0.9, oscillation=0.1),
        "T2": _make_candles("T2", days=6, drift=0.7, oscillation=0.15),
    }
    mi = MarketIntelligenceAgent()
    brief = mi.analyze(data, Interval.FIFTEEN_MINUTE, memory=mem)
    assert brief.dominant_regime in set(MarketRegime)
    assert 0.0 <= brief.tradable_fraction <= 1.0
    assert brief.recommended_families

    ra = ResearchAgent()
    proposals = ra.propose(data, Interval.FIFTEEN_MINUTE, brief, memory=mem, max_proposals=3)
    assert len(proposals) == 3
    assert proposals[0].priority_score >= proposals[-1].priority_score


def test_risk_agent_respects_hard_limits_and_blocks_abnormal(tmp_path: Path) -> None:
    mem = MemoryAgent(tmp_path / "mem")
    ks = KillSwitch(tmp_path / "ks.json")
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(max_position_exposure_pct=25.0),
        kill_switch=ks,
    )
    pf = Portfolio.new(100_000.0)
    pf.open(OpenPosition("T1", 100, 200.0, 195.0))
    marks = {"T1": 200.0}

    data = {"T1": _make_candles("T1", days=6, drift=0.1, oscillation=0.1, abnormal_last=True)}
    brief = MarketIntelligenceAgent().analyze(data, Interval.FIFTEEN_MINUTE)
    # Force T1 in abnormal_symbols to verify RiskAgent extra symbol guard
    brief.abnormal_symbols.append("T1")

    agent = RiskAgent()
    res_buy = agent.evaluate_order_proposal(
        rm,
        instrument_token="T1",
        side="BUY",
        quantity=10,
        price=200.0,
        portfolio=pf,
        marks=marks,
        market_brief=brief,
    )
    assert res_buy.approved is False
    assert res_buy.reason == "AGENT_ABNORMAL_SYMBOL_BLOCK"

    # Risk-reducing SELL stays allowed even when KillSwitch is engaged.
    ks.engage("emergency", triggered_by="operator")
    audit = agent.audit_portfolio(pf, rm, marks, kill_switch=ks, memory=mem)
    assert audit.approved is False
    assert "kill_switch_engaged" in audit.blocking_reasons
    assert rm.halt_reason is HaltReason.KILL_SWITCH

    res_sell = agent.evaluate_order_proposal(
        rm,
        instrument_token="T1",
        side="SELL",
        quantity=50,
        price=200.0,
        portfolio=pf,
        marks=marks,
    )
    assert res_sell.approved is True


def test_evaluation_and_repair_agents_deduplicate_candidates(tmp_path: Path) -> None:
    mem = MemoryAgent(tmp_path / "mem")
    exp_store = ExperimentStore(tmp_path / "exp")
    reg = PromotionRegistry(tmp_path / "mem" / "promotion_registry.json")
    data = {
        "T1": _make_candles("T1", days=10, drift=0.05, oscillation=1.5),
        "T2": _make_candles("T2", days=10, drift=-0.02, oscillation=1.4),
    }

    ev = EvaluationAgent()
    # RSI balanced rarely fires on synthetic data -> ZERO_SIGNALS or INSUFFICIENT_SAMPLE.
    base_rep = ev.evaluate(
        data,
        strategy_name="rsi_mean_reversion",
        strategy_version="1.0.0",
        profile="balanced",
        interval=Interval.FIFTEEN_MINUTE,
        partition="validation",
        experiment_store=exp_store,
        memory=mem,
    )
    assert base_rep.experiment_id is not None
    assert base_rep.vulnerabilities

    repair = RepairAgent()
    candidates = repair.propose_repairs(
        base_rep,
        memory=mem,
        promotion_registry=reg,
        max_candidates=2,
    )
    assert len(candidates) >= 1
    for c in candidates:
        rec = reg.get_version("rsi_mean_reversion", c.candidate_version)
        assert rec is not None
        assert rec.status is StrategyStatus.EXPERIMENTAL

    # Calling RepairAgent again on the same baseline must NOT repeat tried fingerprints.
    second_pass = repair.propose_repairs(
        base_rep,
        memory=mem,
        promotion_registry=reg,
        max_candidates=2,
    )
    assert second_pass == []

    # Clean up temporary versions from strategies.registry module dict.
    from strategies.registry import _VERSIONED_REGISTRY

    for ver in list(_VERSIONED_REGISTRY["rsi_mean_reversion"]):
        if ver != "1.0.0":
            _VERSIONED_REGISTRY["rsi_mean_reversion"].pop(ver, None)
