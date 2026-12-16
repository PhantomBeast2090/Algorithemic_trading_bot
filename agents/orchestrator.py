"""Agent 1: Central Orchestrator — coordinates the 11-step adaptive feedback loop.

Workflow (Section 4.2):
  MARKET OBSERVATION -> BASELINE MONITORING -> VULNERABILITY DETECTION ->
  RISK AUDIT -> IMPROVEMENT HYPOTHESIS -> EXPERIMENTAL VERSION CREATION ->
  BACKTESTING (Train) -> OOS VALIDATION -> PAPER-TRADING PROMOTION GATE ->
  EXPLICIT APPROVAL / REJECTION -> MEMORY UPDATE

The Orchestrator never overrides deterministic RiskManager limits or KillSwitch,
and never promotes candidates directly to APPROVED without paper-trading evidence
and explicit human approval.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

from agents.evaluation_agent import EvaluationAgent
from agents.llm import LLMProvider
from agents.market_intelligence import MarketIntelligenceAgent
from agents.memory import DEFAULT_MEMORY_DIR, MemoryAgent
from agents.promotion import DEFAULT_PROMOTION_PATH, PromotionRegistry
from agents.repair_agent import RepairAgent
from agents.research_agent import ResearchAgent
from agents.risk_agent import RiskAgent
from agents.schemas import (
    AdaptationCycleReport,
    AgentPermission,
    AgentRole,
    CandidateOutcome,
    PortfolioAdaptationCycleReport,
    PortfolioCandidateOutcome,
    PortfolioEvaluationReport,
    RiskAuditReport,
    make_decision,
    require_permission,
)
from backend.engine.portfolio import Portfolio
from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.experiments import DEFAULT_EXPERIMENTS_DIR, ExperimentStore
from backtesting.validation import DEFAULT_RESEARCH_GATES, ResearchGates
from risk.kill_switch import KillSwitch
from risk.manager import RiskManager
from strategies.registry import StrategyStatus


class OrchestratorAgent:
    """Coordinates all 6 specialist agents behind strict permissions and risk gates."""

    role = AgentRole.ORCHESTRATOR

    def __init__(
        self,
        *,
        memory: MemoryAgent | None = None,
        promotion_registry: PromotionRegistry | None = None,
        experiment_store: ExperimentStore | None = None,
        llm: LLMProvider | None = None,
        memory_dir: Path = DEFAULT_MEMORY_DIR,
        promotion_path: Path = DEFAULT_PROMOTION_PATH,
        experiments_dir: Path = DEFAULT_EXPERIMENTS_DIR,
    ) -> None:
        self.memory = memory or MemoryAgent(memory_dir)
        self.registry = promotion_registry or PromotionRegistry(promotion_path)
        self.experiments = experiment_store or ExperimentStore(experiments_dir)
        self.market_intel = MarketIntelligenceAgent(llm=llm)
        self.research = ResearchAgent(llm=llm)
        self.risk_agent = RiskAgent()
        self.evaluator = EvaluationAgent()
        self.repair = RepairAgent(llm=llm)

    def run_adaptation_cycle(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        *,
        strategy_name: str,
        profile: str = "balanced",
        interval: Interval = Interval.FIFTEEN_MINUTE,
        initial_capital: float = 100_000.0,
        portfolio: Portfolio | None = None,
        risk_manager: RiskManager | None = None,
        kill_switch: KillSwitch | None = None,
        marks: dict[str, float] | None = None,
        max_candidates: int = 2,
        gates: ResearchGates = DEFAULT_RESEARCH_GATES,
        atr_period: int = 14,
        slippage_pct: float = 0.0005,
        cost_model: CostModel | None = None,
        now: datetime | None = None,
    ) -> AdaptationCycleReport:
        require_permission(self.role, AgentPermission.RUN_EVALUATION)
        require_permission(self.role, AgentPermission.MANAGE_MEMORY)
        started_at = now or datetime.now(UTC)
        cycle_id = f"cyc-{uuid.uuid4().hex[:10]}"

        # 1. Market observation & regime classification.
        brief = self.market_intel.analyze(
            candles_by_symbol,
            interval,
            memory=self.memory,
            now=started_at,
        )

        # 2 & 3. Baseline evaluation & vulnerability detection on OOS validation slice.
        active = self.registry.get_active_version(strategy_name)
        base_version = active.version if active is not None else "1.0.0"
        base_params = dict(active.parameters) if active is not None else None

        baseline_eval = self.evaluator.evaluate(
            candles_by_symbol,
            strategy_name=strategy_name,
            strategy_version=base_version,
            profile=profile,
            parameters=base_params,
            interval=interval,
            initial_capital=initial_capital,
            partition="validation",
            gates=gates,
            experiment_store=self.experiments,
            memory=self.memory,
            atr_period=atr_period,
            slippage_pct=slippage_pct,
            cost_model=cost_model,
            now=started_at,
        )

        # 4. Deterministic risk & safety audit.
        risk_audit: RiskAuditReport | None = None
        if portfolio is not None and risk_manager is not None:
            risk_audit = self.risk_agent.audit_portfolio(
                portfolio,
                risk_manager,
                marks or {},
                kill_switch=kill_switch,
                market_brief=brief,
                memory=self.memory,
                now=started_at,
            )
        ks_engaged = bool(
            (kill_switch is not None and kill_switch.is_engaged())
            or (risk_audit is not None and not risk_audit.approved)
            or (risk_manager is not None and risk_manager.halted)
        )

        # 5 & 6. Research & Repair hypotheses -> create deduplicated EXPERIMENTAL versions.
        proposals = self.research.propose(
            candles_by_symbol,
            interval,
            brief,
            memory=self.memory,
            max_proposals=3,
            now=started_at,
        )
        repair_candidates = self.repair.propose_repairs(
            baseline_eval,
            memory=self.memory,
            promotion_registry=self.registry,
            max_candidates=max_candidates,
            now=started_at,
        )

        outcomes: list[CandidateOutcome] = []
        promoted_version: str | None = None

        for cand in repair_candidates:
            # 7. Train backtest check before validation.
            train_eval = self.evaluator.evaluate(
                candles_by_symbol,
                strategy_name=cand.strategy_name,
                strategy_version=cand.candidate_version,
                profile=profile,
                parameters=cand.parameters,
                interval=interval,
                initial_capital=initial_capital,
                partition="train",
                gates=gates,
                experiment_store=self.experiments,
                memory=self.memory,
                atr_period=atr_period,
                slippage_pct=slippage_pct,
                cost_model=cost_model,
                now=started_at,
            )
            train_ret = train_eval.performance.total_return_pct

            if train_eval.performance.num_trades == 0 or train_ret < -25.0:
                reason = (
                    "Train sanity failed: zero trades"
                    if train_eval.performance.num_trades == 0
                    else f"Train catastrophic return {train_ret:.2f}%"
                )
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.REJECTED,
                    actor=self.role.value,
                    reason=reason,
                    evidence={"train_return_pct": train_ret},
                    experiment_id=train_eval.experiment_id,
                )
                self.memory.update_hypothesis_outcome(
                    cand.fingerprint,
                    status="REJECTED",
                    metrics={"train_return_pct": train_ret},
                    reason=reason,
                )
                outcomes.append(
                    CandidateOutcome(
                        candidate=cand,
                        train_return_pct=train_ret,
                        validation_eval=None,
                        final_status=StrategyStatus.REJECTED.value,
                        decision_reason=reason,
                    )
                )
                continue

            self.registry.transition(
                cand.strategy_name,
                cand.candidate_version,
                StrategyStatus.BACKTESTING,
                actor=self.role.value,
                reason="Train backtest completed",
                evidence={"train_return_pct": train_ret},
                experiment_id=train_eval.experiment_id,
            )

            # 8. Independent Out-of-Sample Validation & baseline comparison.
            self.registry.transition(
                cand.strategy_name,
                cand.candidate_version,
                StrategyStatus.VALIDATION,
                actor=AgentRole.EVALUATION.value,
                reason="Queued for OOS validation",
            )
            val_eval = self.evaluator.evaluate(
                candles_by_symbol,
                strategy_name=cand.strategy_name,
                strategy_version=cand.candidate_version,
                profile=profile,
                parameters=cand.parameters,
                interval=interval,
                initial_capital=initial_capital,
                partition="validation",
                baseline_report=baseline_eval,
                gates=gates,
                experiment_store=self.experiments,
                memory=self.memory,
                atr_period=atr_period,
                slippage_pct=slippage_pct,
                cost_model=cost_model,
                now=started_at,
            )

            beats = bool(val_eval.beats_baseline)
            gate_status = val_eval.gate_decision.status
            metrics_snap = {
                "train_return_pct": train_ret,
                "val_return_pct": val_eval.performance.total_return_pct,
                "val_sharpe": val_eval.performance.sharpe,
                "val_pf": val_eval.performance.profit_factor,
                "val_trades": val_eval.performance.num_trades,
                "val_dd_pct": val_eval.performance.max_drawdown_pct,
                "gate_status": gate_status,
            }

            # 9 & 10. Paper-Trading Promotion Gate (NEVER bypasses risk / never skips to APPROVED).
            if ks_engaged:
                final_status = StrategyStatus.REJECTED
                reason = "Blocked by active risk halt / KillSwitch engagement."
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.REJECTED,
                    actor=self.role.value,
                    reason=reason,
                    evidence=metrics_snap,
                    experiment_id=val_eval.experiment_id,
                )
                hyp_status = "REJECTED"
            elif gate_status == "PASSED" and beats and promoted_version is None:
                require_permission(self.role, AgentPermission.PROMOTE_TO_PAPER)
                reason = f"Passed all OOS gates and beat baseline: {val_eval.comparison_notes}"
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.PAPER_TRADING,
                    actor=self.role.value,
                    reason=reason,
                    evidence=metrics_snap,
                    experiment_id=val_eval.experiment_id,
                )
                final_status = StrategyStatus.PAPER_TRADING
                promoted_version = cand.candidate_version
                hyp_status = "VALIDATED"
            elif gate_status == "INCONCLUSIVE" and beats:
                final_status = StrategyStatus.VALIDATION
                reason = (
                    f"Retained in VALIDATION (INCONCLUSIVE OOS sample): "
                    f"{val_eval.comparison_notes}"
                )
                hyp_status = "INCONCLUSIVE"
            else:
                reason = (
                    f"Failed OOS promotion ({gate_status}): "
                    f"{val_eval.comparison_notes or val_eval.gate_decision.summary}"
                )
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.REJECTED,
                    actor=self.role.value,
                    reason=reason,
                    evidence=metrics_snap,
                    experiment_id=val_eval.experiment_id,
                )
                final_status = StrategyStatus.REJECTED
                hyp_status = "REJECTED"

            # 11. Memory update for candidate outcome.
            self.memory.update_hypothesis_outcome(
                cand.fingerprint,
                status=hyp_status,
                metrics=metrics_snap,
                reason=reason,
            )
            outcomes.append(
                CandidateOutcome(
                    candidate=cand,
                    train_return_pct=train_ret,
                    validation_eval=val_eval,
                    final_status=final_status.value,
                    decision_reason=reason,
                )
            )

        completed_at = now or datetime.now(UTC)
        summary = (
            f"Promoted v{promoted_version} to PAPER_TRADING."
            if promoted_version is not None
            else "No candidate earned PAPER_TRADING promotion; retained baseline."
        )

        self.memory.store_finding(
            category="adaptation_cycle",
            strategy_name=strategy_name,
            summary=summary,
            evidence={
                "cycle_id": cycle_id,
                "base_version": base_version,
                "promoted_version": promoted_version,
                "candidates_tried": len(outcomes),
            },
        )
        self.memory.record_decision(
            make_decision(
                self.role,
                "run_adaptation_cycle",
                summary,
                evidence={"cycle_id": cycle_id, "promoted": promoted_version},
                outcome="PROMOTED_PAPER" if promoted_version else "KEPT_BASELINE",
                now=completed_at,
            )
        )

        return AdaptationCycleReport(
            cycle_id=cycle_id,
            started_at=started_at,
            completed_at=completed_at,
            strategy_name=strategy_name,
            base_version=base_version,
            interval=interval,
            market_brief=brief,
            risk_audit=risk_audit,
            baseline_eval=baseline_eval,
            research_proposals=proposals,
            candidate_outcomes=outcomes,
            promoted_version=promoted_version,
            summary=summary,
        )

    def approve_paper_candidate(
        self,
        *,
        strategy_name: str,
        version: str,
        paper_trades: int,
        paper_pnl: float,
        reviewer: str,
        reason: str,
        human_approved: bool,
    ) -> StrategyStatus:
        """Promote a PAPER_TRADING candidate to APPROVED only with explicit human sign-off."""
        rec = self.registry.transition(
            strategy_name,
            version,
            StrategyStatus.APPROVED,
            actor=reviewer,
            reason=reason,
            evidence={"paper_trades": paper_trades, "paper_pnl": paper_pnl},
            human_approved=human_approved,
        )
        self.memory.record_decision(
            make_decision(
                self.role,
                "human_approved_promotion",
                f"Approved {strategy_name} v{version} after {paper_trades} paper trades",
                evidence={"reviewer": reviewer, "paper_pnl": paper_pnl},
                outcome="APPROVED",
            )
        )
        return rec.status

    def run_portfolio_adaptation_cycle(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        *,
        strategy_name: str,
        profile: str = "balanced",
        initial_capital: float = 100_000.0,
        benchmark_candles: list[Candle] | None = None,
        safe_haven_symbol: str | None = None,
        safe_haven_candles: list[Candle] | None = None,
        portfolio: Portfolio | None = None,
        risk_manager: RiskManager | None = None,
        kill_switch: KillSwitch | None = None,
        marks: dict[str, float] | None = None,
        max_candidates: int = 2,
        gates: ResearchGates = DEFAULT_RESEARCH_GATES,
        slippage_pct: float = 0.0005,
        cost_model: CostModel | None = None,
        now: datetime | None = None,
    ) -> PortfolioAdaptationCycleReport:
        """Coordinate the 11-step adaptation cycle on a multi-asset ``PortfolioStrategy``."""
        require_permission(self.role, AgentPermission.RUN_EVALUATION)
        require_permission(self.role, AgentPermission.MANAGE_MEMORY)
        started_at = now or datetime.now(UTC)
        cycle_id = f"pcyc-{uuid.uuid4().hex[:10]}"
        eff_costs = cost_model if cost_model is not None else CostModel.upstox_delivery()

        # 1. Macro & universe observation.
        brief = self.market_intel.analyze(
            candles_by_symbol,
            Interval.ONE_DAY,
            memory=self.memory,
            now=started_at,
        )

        # 2 & 3. Baseline OOS validation evaluation & vulnerability extraction.
        active = self.registry.get_active_version(strategy_name)
        base_version = active.version if active is not None else "1.0.0"
        base_params = dict(active.parameters) if active is not None else None

        baseline_eval = self.evaluator.evaluate_portfolio(
            candles_by_symbol,
            strategy_name=strategy_name,
            strategy_version=base_version,
            profile=profile,
            parameters=base_params,
            initial_capital=initial_capital,
            partition="validation",
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            gates=gates,
            experiment_store=self.experiments,
            memory=self.memory,
            slippage_pct=slippage_pct,
            cost_model=eff_costs,
            now=started_at,
        )

        # 4. Independent risk & kill-switch audit.
        risk_audit: RiskAuditReport | None = None
        if portfolio is not None and risk_manager is not None:
            risk_audit = self.risk_agent.audit_portfolio(
                portfolio,
                risk_manager,
                marks or {},
                kill_switch=kill_switch,
                market_brief=brief,
                memory=self.memory,
                now=started_at,
            )
        ks_engaged = bool(
            (kill_switch is not None and kill_switch.is_engaged())
            or (risk_audit is not None and not risk_audit.approved)
            or (risk_manager is not None and risk_manager.halted)
        )

        # 5 & 6. Research & Repair proposals -> deduplicated EXPERIMENTAL versions.
        proposals = self.research.propose_portfolio(
            candles_by_symbol,
            brief,
            memory=self.memory,
            max_proposals=3,
            now=started_at,
        )
        repair_candidates = self.repair.propose_repairs(
            baseline_eval,
            memory=self.memory,
            promotion_registry=self.registry,
            max_candidates=max_candidates,
            now=started_at,
        )

        outcomes: list[PortfolioCandidateOutcome] = []
        promoted_version: str | None = None

        for cand in repair_candidates:
            # 7. Chronological Train sanity check.
            train_eval = self.evaluator.evaluate_portfolio(
                candles_by_symbol,
                strategy_name=cand.strategy_name,
                strategy_version=cand.candidate_version,
                profile=profile,
                parameters=cand.parameters,
                initial_capital=initial_capital,
                partition="train",
                benchmark_candles=benchmark_candles,
                safe_haven_symbol=safe_haven_symbol,
                safe_haven_candles=safe_haven_candles,
                gates=gates,
                experiment_store=self.experiments,
                memory=self.memory,
                slippage_pct=slippage_pct,
                cost_model=eff_costs,
                now=started_at,
            )
            train_ret = train_eval.performance.total_return_pct
            if train_eval.performance.num_trades == 0 or train_ret < -25.0:
                reason = (
                    "Train sanity failed: zero closed trades"
                    if train_eval.performance.num_trades == 0
                    else f"Train catastrophic return {train_ret:.2f}%"
                )
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.REJECTED,
                    actor=self.role.value,
                    reason=reason,
                    evidence={"train_return_pct": train_ret},
                    experiment_id=train_eval.experiment_id,
                )
                self.memory.update_hypothesis_outcome(
                    cand.fingerprint,
                    status="REJECTED",
                    metrics={"train_return_pct": train_ret},
                    reason=reason,
                )
                outcomes.append(
                    PortfolioCandidateOutcome(
                        candidate=cand,
                        train_return_pct=train_ret,
                        validation_eval=None,
                        final_status=StrategyStatus.REJECTED.value,
                        decision_reason=reason,
                    )
                )
                continue

            self.registry.transition(
                cand.strategy_name,
                cand.candidate_version,
                StrategyStatus.BACKTESTING,
                actor=self.role.value,
                reason="Train portfolio backtest completed",
                evidence={"train_return_pct": train_ret},
                experiment_id=train_eval.experiment_id,
            )

            # 8. Independent OOS Validation & baseline comparison.
            self.registry.transition(
                cand.strategy_name,
                cand.candidate_version,
                StrategyStatus.VALIDATION,
                actor=AgentRole.EVALUATION.value,
                reason="Queued for OOS portfolio validation",
            )
            val_eval: PortfolioEvaluationReport = self.evaluator.evaluate_portfolio(
                candles_by_symbol,
                strategy_name=cand.strategy_name,
                strategy_version=cand.candidate_version,
                profile=profile,
                parameters=cand.parameters,
                initial_capital=initial_capital,
                partition="validation",
                benchmark_candles=benchmark_candles,
                safe_haven_symbol=safe_haven_symbol,
                safe_haven_candles=safe_haven_candles,
                baseline_report=baseline_eval,
                gates=gates,
                experiment_store=self.experiments,
                memory=self.memory,
                slippage_pct=slippage_pct,
                cost_model=eff_costs,
                now=started_at,
            )

            beats = bool(val_eval.beats_baseline)
            gate_status = val_eval.gate_decision.status
            metrics_snap = {
                "train_return_pct": train_ret,
                "val_return_pct": val_eval.performance.total_return_pct,
                "val_sharpe": val_eval.performance.sharpe,
                "val_pf": val_eval.performance.profit_factor,
                "val_trades": val_eval.performance.num_trades,
                "val_dd_pct": val_eval.performance.max_drawdown_pct,
                "gate_status": gate_status,
            }

            if ks_engaged:
                final_status = StrategyStatus.REJECTED
                reason = "Blocked by active risk halt / KillSwitch engagement."
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.REJECTED,
                    actor=self.role.value,
                    reason=reason,
                    evidence=metrics_snap,
                    experiment_id=val_eval.experiment_id,
                )
                hyp_status = "REJECTED"
            elif gate_status == "PASSED" and beats and promoted_version is None:
                require_permission(self.role, AgentPermission.PROMOTE_TO_PAPER)
                reason = f"Passed all OOS gates and beat baseline: {val_eval.comparison_notes}"
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.PAPER_TRADING,
                    actor=self.role.value,
                    reason=reason,
                    evidence=metrics_snap,
                    experiment_id=val_eval.experiment_id,
                )
                final_status = StrategyStatus.PAPER_TRADING
                promoted_version = cand.candidate_version
                hyp_status = "VALIDATED"
            elif gate_status == "INCONCLUSIVE" and beats:
                final_status = StrategyStatus.VALIDATION
                reason = (
                    f"Retained in VALIDATION (INCONCLUSIVE sample): {val_eval.comparison_notes}"
                )
                hyp_status = "INCONCLUSIVE"
            else:
                reason = (
                    f"Failed OOS promotion ({gate_status}): "
                    f"{val_eval.comparison_notes or val_eval.gate_decision.summary}"
                )
                self.registry.transition(
                    cand.strategy_name,
                    cand.candidate_version,
                    StrategyStatus.REJECTED,
                    actor=self.role.value,
                    reason=reason,
                    evidence=metrics_snap,
                    experiment_id=val_eval.experiment_id,
                )
                final_status = StrategyStatus.REJECTED
                hyp_status = "REJECTED"

            self.memory.update_hypothesis_outcome(
                cand.fingerprint,
                status=hyp_status,
                metrics=metrics_snap,
                reason=reason,
            )
            outcomes.append(
                PortfolioCandidateOutcome(
                    candidate=cand,
                    train_return_pct=train_ret,
                    validation_eval=val_eval,
                    final_status=final_status.value,
                    decision_reason=reason,
                )
            )

        completed_at = now or datetime.now(UTC)
        summary = (
            f"Promoted v{promoted_version} to PAPER_TRADING."
            if promoted_version is not None
            else "No candidate earned PAPER_TRADING promotion; retained baseline."
        )
        self.memory.store_finding(
            category="portfolio_adaptation_cycle",
            strategy_name=strategy_name,
            summary=summary,
            evidence={
                "cycle_id": cycle_id,
                "base_version": base_version,
                "promoted_version": promoted_version,
                "candidates_tried": len(outcomes),
            },
        )
        self.memory.record_decision(
            make_decision(
                self.role,
                "run_portfolio_adaptation_cycle",
                summary,
                evidence={"cycle_id": cycle_id, "promoted": promoted_version},
                outcome="PROMOTED_PAPER" if promoted_version else "KEPT_BASELINE",
                now=completed_at,
            )
        )
        return PortfolioAdaptationCycleReport(
            cycle_id=cycle_id,
            started_at=started_at,
            completed_at=completed_at,
            strategy_name=strategy_name,
            base_version=base_version,
            market_brief=brief,
            risk_audit=risk_audit,
            baseline_eval=baseline_eval,
            research_proposals=proposals,
            candidate_outcomes=outcomes,
            promoted_version=promoted_version,
            summary=summary,
        )
