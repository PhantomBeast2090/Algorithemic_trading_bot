"""Tests for MemoryAgent and PromotionRegistry."""

from __future__ import annotations

from pathlib import Path

import pytest

from agents.memory import MemoryAgent
from agents.promotion import PromotionError, PromotionRegistry
from agents.schemas import AgentRole, make_decision
from strategies.registry import StrategyStatus


def test_memory_agent_persists_decisions_hypotheses_and_findings(tmp_path: Path) -> None:
    mem1 = MemoryAgent(tmp_path / "mem")
    dec = make_decision(
        AgentRole.EVALUATION,
        "evaluate_strategy",
        "Evaluated donchian v1.0.0 on validation",
        evidence={"sharpe": 0.9},
        outcome="INCONCLUSIVE",
    )
    mem1.record_decision(dec)

    hyp = mem1.record_hypothesis(
        strategy_name="donchian_breakout",
        base_version="1.0.0",
        candidate_version="1.1.0-exp",
        hypothesis="Widen breakout entry to 30 bars to reduce friction bleed",
        parameters={"entry_period": 30, "exit_period": 15, "adx_period": 14, "min_adx": 20.0},
        status="PROPOSED",
    )
    mem1.update_hypothesis_outcome(
        hyp.fingerprint,
        status="REJECTED",
        metrics={"total_return_pct": -0.4},
        reason="Negative OOS return",
    )
    mem1.store_finding(
        category="diagnostic",
        strategy_name="donchian_breakout",
        summary="20.6 bps friction exceeds 15m breakout amplitude",
    )

    # Re-open from disk to prove durability beyond conversational context.
    mem2 = MemoryAgent(tmp_path / "mem")
    assert len(mem2.recent_decisions(role=AgentRole.EVALUATION)) == 1
    tried = mem2.was_hypothesis_tried(
        "donchian_breakout",
        {"min_adx": 20.0, "exit_period": 15, "entry_period": 30, "adx_period": 14},
    )
    assert tried is not None
    assert tried.status == "REJECTED"
    assert len(mem2.get_failed_hypotheses("donchian_breakout")) == 1
    assert len(mem2.retrieve_findings(strategy_name="donchian_breakout")) == 1


def test_promotion_registry_lifecycle_gates_and_rollback(tmp_path: Path) -> None:
    reg_path = tmp_path / "mem" / "promotion_registry.json"
    reg = PromotionRegistry(reg_path)
    params = {"entry_period": 28, "exit_period": 14, "adx_period": 14, "min_adx": 22.0}

    exp = reg.register_experimental(
        strategy_name="donchian_breakout",
        version="1.99.0-test",
        parameters=params,
        base_version="1.0.0",
        hypothesis="Higher ADX + longer channel avoids ranging whipsaws",
    )
    assert exp.status is StrategyStatus.EXPERIMENTAL

    # Cannot overwrite an existing version.
    with pytest.raises(PromotionError, match="already exists"):
        reg.register_experimental(
            strategy_name="donchian_breakout",
            version="1.99.0-test",
            parameters=params,
            base_version="1.0.0",
            hypothesis="dup",
        )

    # Cannot jump directly from EXPERIMENTAL to APPROVED.
    with pytest.raises(PromotionError, match="Illegal transition"):
        reg.transition(
            "donchian_breakout",
            "1.99.0-test",
            StrategyStatus.APPROVED,
            actor="orchestrator",
            reason="skip",
        )

    reg.transition(
        "donchian_breakout",
        "1.99.0-test",
        StrategyStatus.BACKTESTING,
        actor="orchestrator",
        reason="train passed",
    )
    reg.transition(
        "donchian_breakout",
        "1.99.0-test",
        StrategyStatus.VALIDATION,
        actor="evaluation_agent",
        reason="validation queued",
    )

    # Cannot enter PAPER_TRADING without PASSED evidence.
    with pytest.raises(PromotionError, match="PASSED research gates"):
        reg.transition(
            "donchian_breakout",
            "1.99.0-test",
            StrategyStatus.PAPER_TRADING,
            actor="orchestrator",
            reason="missing gates",
            evidence={"gate_status": "REJECTED"},
        )

    reg.transition(
        "donchian_breakout",
        "1.99.0-test",
        StrategyStatus.PAPER_TRADING,
        actor="orchestrator",
        reason="OOS gates passed",
        evidence={"gate_status": "PASSED"},
        experiment_id="exp-1",
    )

    # Cannot approve without explicit human approval + paper trade evidence.
    with pytest.raises(PromotionError, match="human_approved"):
        reg.transition(
            "donchian_breakout",
            "1.99.0-test",
            StrategyStatus.APPROVED,
            actor="orchestrator",
            reason="auto",
            human_approved=False,
        )

    reg.transition(
        "donchian_breakout",
        "1.99.0-test",
        StrategyStatus.APPROVED,
        actor="human_reviewer",
        reason="Paper trading verified",
        evidence={"paper_trades": 12},
        human_approved=True,
    )

    # Register and approve a newer version, then rollback cleanly to 1.99.0-test.
    v2 = reg.register_experimental(
        strategy_name="donchian_breakout",
        version="1.99.1-test",
        parameters={"entry_period": 32, "exit_period": 16, "adx_period": 14, "min_adx": 24.0},
        base_version="1.99.0-test",
        hypothesis="Follow-up candidate",
    )
    assert v2.status is StrategyStatus.EXPERIMENTAL
    reg.transition(
        "donchian_breakout",
        "1.99.1-test",
        StrategyStatus.BACKTESTING,
        actor="orch",
        reason="bt",
    )
    reg.transition(
        "donchian_breakout",
        "1.99.1-test",
        StrategyStatus.VALIDATION,
        actor="eval",
        reason="val",
    )
    reg.transition(
        "donchian_breakout",
        "1.99.1-test",
        StrategyStatus.PAPER_TRADING,
        actor="orch",
        reason="passed",
        evidence={"gate_status": "PASSED"},
    )
    reg.transition(
        "donchian_breakout",
        "1.99.1-test",
        StrategyStatus.APPROVED,
        actor="human_reviewer",
        reason="promote v2",
        evidence={"paper_trades": 5},
        human_approved=True,
    )
    assert reg.get_version("donchian_breakout", "1.99.0-test") is not None
    assert reg.get_version("donchian_breakout", "1.99.0-test").status is StrategyStatus.DEPRECATED

    rolled = reg.rollback(
        "donchian_breakout",
        "1.99.0-test",
        actor="human_operator",
        reason="drawdown regression",
    )
    assert rolled.status is StrategyStatus.APPROVED
    v2_after = reg.get_version("donchian_breakout", "1.99.1-test")
    assert v2_after is not None and v2_after.status is StrategyStatus.DEPRECATED

    # Reload from JSON to verify persistence.
    reg2 = PromotionRegistry(reg_path)
    active = reg2.get_active_version("donchian_breakout")
    assert active is not None and active.version == "1.99.0-test"

    # Clean up test-registered versions from process-level registry so other tests stay isolated.
    from strategies.registry import _DEFAULT_VERSIONS, _VERSIONED_REGISTRY

    _VERSIONED_REGISTRY["donchian_breakout"].pop("1.99.0-test", None)
    _VERSIONED_REGISTRY["donchian_breakout"].pop("1.99.1-test", None)
    _DEFAULT_VERSIONS["donchian_breakout"] = "1.0.0"
