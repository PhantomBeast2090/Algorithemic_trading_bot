"""Typed schemas, role permissions, parameter bounds, and agent decision records.

All agent outputs are validated deterministically against strict parameter schemas
and cross-parameter invariants. Agents have NO permission to bypass risk controls
or submit broker orders directly.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from backend.marketdata.models import Interval
from backtesting.diagnostics import StrategyDiagnosticReport
from backtesting.metrics import PerformanceReport, _json_safe_float
from backtesting.monte_carlo import MonteCarloResult
from backtesting.validation import ValidationDecision
from backtesting.walkforward import WalkForwardResult
from strategies.base import Strategy
from strategies.donchian_breakout import DonchianBreakoutStrategy
from strategies.ema_trend_following import EmaTrendFollowingStrategy
from strategies.momentum_scalper import MomentumScalperStrategy
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy
from strategies.portfolio import (
    PortfolioBreakoutStrategy,
    PortfolioStrategy,
    RegimeAdaptivePortfolioStrategy,
    VolScaledMomentumStrategy,
)
from strategies.regime import MarketRegime, MarketRegimeSnapshot
from strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from strategies.sma_crossover import SmaCrossoverStrategy
from strategies.volume_volatility_breakout import VolumeVolatilityBreakoutStrategy
from strategies.vwap_mean_reversion import VwapMeanReversionStrategy


class AgentRole(StrEnum):
    ORCHESTRATOR = "ORCHESTRATOR"
    RESEARCH = "RESEARCH"
    MARKET_INTELLIGENCE = "MARKET_INTELLIGENCE"
    RISK = "RISK"
    EVALUATION = "EVALUATION"
    REPAIR = "REPAIR"
    MEMORY = "MEMORY"


class AgentPermission(StrEnum):
    READ_MARKET_DATA = "READ_MARKET_DATA"
    PROPOSE_HYPOTHESIS = "PROPOSE_HYPOTHESIS"
    CLASSIFY_REGIME = "CLASSIFY_REGIME"
    AUDIT_RISK = "AUDIT_RISK"
    RUN_EVALUATION = "RUN_EVALUATION"
    PROPOSE_VERSION = "PROPOSE_VERSION"
    MANAGE_MEMORY = "MANAGE_MEMORY"
    PROMOTE_TO_PAPER = "PROMOTE_TO_PAPER"
    PROMOTE_TO_APPROVED = "PROMOTE_TO_APPROVED"
    ROLLBACK_VERSION = "ROLLBACK_VERSION"


ROLE_PERMISSIONS: dict[AgentRole, frozenset[AgentPermission]] = {
    AgentRole.ORCHESTRATOR: frozenset(
        {
            AgentPermission.READ_MARKET_DATA,
            AgentPermission.AUDIT_RISK,
            AgentPermission.RUN_EVALUATION,
            AgentPermission.MANAGE_MEMORY,
            AgentPermission.PROMOTE_TO_PAPER,
            AgentPermission.ROLLBACK_VERSION,
        }
    ),
    AgentRole.RESEARCH: frozenset(
        {
            AgentPermission.READ_MARKET_DATA,
            AgentPermission.PROPOSE_HYPOTHESIS,
        }
    ),
    AgentRole.MARKET_INTELLIGENCE: frozenset(
        {
            AgentPermission.READ_MARKET_DATA,
            AgentPermission.CLASSIFY_REGIME,
        }
    ),
    AgentRole.RISK: frozenset(
        {
            AgentPermission.READ_MARKET_DATA,
            AgentPermission.AUDIT_RISK,
        }
    ),
    AgentRole.EVALUATION: frozenset(
        {
            AgentPermission.READ_MARKET_DATA,
            AgentPermission.RUN_EVALUATION,
        }
    ),
    AgentRole.REPAIR: frozenset(
        {
            AgentPermission.PROPOSE_HYPOTHESIS,
            AgentPermission.PROPOSE_VERSION,
        }
    ),
    AgentRole.MEMORY: frozenset({AgentPermission.MANAGE_MEMORY}),
}


def require_permission(role: AgentRole, permission: AgentPermission) -> None:
    """Enforce role separation; raise PermissionError on unauthorized actions."""
    allowed = ROLE_PERMISSIONS.get(role, frozenset())
    if permission not in allowed:
        raise PermissionError(
            f"Agent role {role.value} is not permitted to perform {permission.value}"
        )


class ParameterValidationError(ValueError):
    """Raised when candidate strategy parameters fail schema or invariant checks."""


@dataclass(slots=True, frozen=True)
class ParamBound:
    name: str
    param_type: type[int] | type[float] | type[bool]
    min_val: float | None = None
    max_val: float | None = None


STRATEGY_PARAM_SCHEMAS: dict[str, tuple[ParamBound, ...]] = {
    "donchian_breakout": (
        ParamBound("entry_period", int, 5, 80),
        ParamBound("exit_period", int, 3, 50),
        ParamBound("adx_period", int, 5, 30),
        ParamBound("min_adx", float, 0.0, 45.0),
    ),
    "ema_trend_following": (
        ParamBound("fast", int, 3, 40),
        ParamBound("slow", int, 8, 120),
        ParamBound("adx_period", int, 5, 30),
        ParamBound("min_adx", float, 0.0, 45.0),
        ParamBound("require_slope", bool),
    ),
    "momentum_scalper": (
        ParamBound("fast", int, 2, 30),
        ParamBound("slow", int, 5, 90),
        ParamBound("min_atr_pct", float, 0.0, 2.5),
        ParamBound("atr_period", int, 3, 30),
    ),
    "opening_range_breakout": (
        ParamBound("opening_candles", int, 1, 12),
        ParamBound("breakout_buffer_pct", float, 0.0, 1.5),
    ),
    "rsi_mean_reversion": (
        ParamBound("rsi_period", int, 5, 30),
        ParamBound("oversold", float, 15.0, 48.0),
        ParamBound("exit_rsi", float, 45.0, 80.0),
        ParamBound("trend_ema_period", int, 0, 150),
        ParamBound("exit_sma_period", int, 3, 40),
        ParamBound("require_uptick", bool),
    ),
    "sma_crossover": (
        ParamBound("fast", int, 2, 40),
        ParamBound("slow", int, 6, 150),
    ),
    "volume_volatility_breakout": (
        ParamBound("lookback", int, 5, 60),
        ParamBound("volume_multiple", float, 1.0, 4.0),
        ParamBound("range_atr_multiple", float, 0.5, 3.0),
        ParamBound("atr_period", int, 5, 30),
        ParamBound("exit_ema_period", int, 4, 30),
    ),
    "vwap_mean_reversion": (
        ParamBound("deviation_pct", float, 0.1, 3.0),
        ParamBound("rsi_floor", float, 10.0, 50.0),
    ),
}

_STRATEGY_CLASSES: dict[str, type[Strategy]] = {
    "donchian_breakout": DonchianBreakoutStrategy,
    "ema_trend_following": EmaTrendFollowingStrategy,
    "momentum_scalper": MomentumScalperStrategy,
    "opening_range_breakout": OpeningRangeBreakoutStrategy,
    "rsi_mean_reversion": RsiMeanReversionStrategy,
    "sma_crossover": SmaCrossoverStrategy,
    "volume_volatility_breakout": VolumeVolatilityBreakoutStrategy,
    "vwap_mean_reversion": VwapMeanReversionStrategy,
}


def validate_candidate_parameters(
    strategy_name: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Validate parameter names, types, bounds, and cross-parameter invariants."""
    schema = STRATEGY_PARAM_SCHEMAS.get(strategy_name)
    if schema is None:
        raise ParameterValidationError(
            f"No parameter schema defined for strategy '{strategy_name}'"
        )
    by_name = {b.name: b for b in schema}
    cleaned: dict[str, Any] = {}

    for key, raw in params.items():
        bound = by_name.get(key)
        if bound is None:
            raise ParameterValidationError(
                f"Unknown parameter '{key}' for strategy '{strategy_name}'"
            )
        if bound.param_type is bool:
            if not isinstance(raw, bool):
                raise ParameterValidationError(
                    f"Parameter '{key}' expects bool, got {type(raw).__name__}"
                )
            cleaned[key] = raw
        elif bound.param_type is int:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ParameterValidationError(
                    f"Parameter '{key}' expects int, got {type(raw).__name__}"
                )
            if bound.min_val is not None and raw < bound.min_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={raw} below min {bound.min_val}"
                )
            if bound.max_val is not None and raw > bound.max_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={raw} above max {bound.max_val}"
                )
            cleaned[key] = int(raw)
        else:
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ParameterValidationError(
                    f"Parameter '{key}' expects float, got {type(raw).__name__}"
                )
            val = float(raw)
            if bound.min_val is not None and val < bound.min_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={val} below min {bound.min_val}"
                )
            if bound.max_val is not None and val > bound.max_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={val} above max {bound.max_val}"
                )
            cleaned[key] = val

    # Cross-parameter mathematical invariants.
    if "fast" in cleaned and "slow" in cleaned and cleaned["fast"] >= cleaned["slow"]:
        raise ParameterValidationError(
            f"Invariant violated: fast ({cleaned['fast']}) must be < slow ({cleaned['slow']})"
        )
    if (
        "exit_period" in cleaned
        and "entry_period" in cleaned
        and cleaned["exit_period"] >= cleaned["entry_period"]
    ):
        raise ParameterValidationError(
            f"Invariant violated: exit_period ({cleaned['exit_period']}) must be < "
            f"entry_period ({cleaned['entry_period']})"
        )
    if (
        "oversold" in cleaned
        and "exit_rsi" in cleaned
        and cleaned["oversold"] >= cleaned["exit_rsi"]
    ):
        raise ParameterValidationError(
            f"Invariant violated: oversold ({cleaned['oversold']}) must be < "
            f"exit_rsi ({cleaned['exit_rsi']})"
        )

    return cleaned


def build_strategy_from_parameters(
    strategy_name: str, params: dict[str, Any]
) -> Strategy:
    """Validate ``params`` and instantiate the strategy deterministically."""
    cleaned = validate_candidate_parameters(strategy_name, params)
    cls = _STRATEGY_CLASSES.get(strategy_name)
    if cls is None:
        raise ParameterValidationError(f"Unsupported strategy '{strategy_name}'")
    return cls(**cleaned)


PORTFOLIO_PARAM_SCHEMAS: dict[str, tuple[ParamBound, ...]] = {
    "vol_scaled_momentum": (
        ParamBound("top_n", int, 3, 20),
        ParamBound("exit_rank", int, 6, 40),
        ParamBound("rebalance_days", int, 10, 42),
        ParamBound("lookback_short", int, 60, 180),
        ParamBound("lookback_long", int, 126, 260),
        ParamBound("skip_days", int, 0, 15),
        ParamBound("trend_sma_period", int, 50, 220),
        ParamBound("min_6m_return", float, -0.10, 0.25),
        ParamBound("gold_base_weight", float, 0.0, 0.60),
        ParamBound("use_dynamic_gold", bool),
        ParamBound("gold_sma_period", int, 40, 200),
        ParamBound("crash_vol_threshold", float, 0.20, 0.45),
        ParamBound("bear_sma_buffer", float, 0.90, 1.02),
        ParamBound("bear_6m_threshold", float, -0.15, 0.05),
        ParamBound("max_equity_alloc", float, 0.50, 0.98),
    ),
    "portfolio_breakout": (
        ParamBound("top_n", int, 3, 18),
        ParamBound("entry_high_period", int, 20, 100),
        ParamBound("exit_low_period", int, 10, 60),
        ParamBound("trend_sma_period", int, 50, 250),
        ParamBound("rebalance_days", int, 10, 42),
        ParamBound("gold_base_weight", float, 0.0, 0.60),
        ParamBound("use_dynamic_gold", bool),
        ParamBound("gold_sma_period", int, 40, 200),
        ParamBound("crash_vol_threshold", float, 0.20, 0.45),
        ParamBound("bear_sma_buffer", float, 0.90, 1.02),
        ParamBound("bear_6m_threshold", float, -0.15, 0.05),
        ParamBound("max_equity_alloc", float, 0.50, 0.98),
    ),
    "regime_adaptive_portfolio": (
        ParamBound("momentum_sleeve_weight", float, 0.25, 0.95),
        ParamBound("top_n_momentum", int, 3, 20),
        ParamBound("exit_rank_momentum", int, 6, 40),
        ParamBound("top_n_breakout", int, 2, 15),
        ParamBound("rebalance_days", int, 10, 42),
        ParamBound("gold_base_weight", float, 0.0, 0.60),
        ParamBound("use_dynamic_gold", bool),
        ParamBound("crash_vol_threshold", float, 0.20, 0.45),
        ParamBound("bear_sma_buffer", float, 0.90, 1.02),
        ParamBound("bear_6m_threshold", float, -0.15, 0.05),
    ),
}

_PORTFOLIO_CLASSES: dict[str, type[PortfolioStrategy]] = {
    "vol_scaled_momentum": VolScaledMomentumStrategy,
    "portfolio_breakout": PortfolioBreakoutStrategy,
    "regime_adaptive_portfolio": RegimeAdaptivePortfolioStrategy,
}


def _validate_against_schema(
    strategy_name: str, params: dict[str, Any], schema: tuple[ParamBound, ...]
) -> dict[str, Any]:
    by_name = {b.name: b for b in schema}
    cleaned: dict[str, Any] = {}
    for key, raw in params.items():
        bound = by_name.get(key)
        if bound is None:
            raise ParameterValidationError(
                f"Unknown parameter '{key}' for strategy '{strategy_name}'"
            )
        if bound.param_type is bool:
            if not isinstance(raw, bool):
                raise ParameterValidationError(
                    f"Parameter '{key}' expects bool, got {type(raw).__name__}"
                )
            cleaned[key] = raw
        elif bound.param_type is int:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ParameterValidationError(
                    f"Parameter '{key}' expects int, got {type(raw).__name__}"
                )
            if bound.min_val is not None and raw < bound.min_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={raw} below min {bound.min_val}"
                )
            if bound.max_val is not None and raw > bound.max_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={raw} above max {bound.max_val}"
                )
            cleaned[key] = int(raw)
        else:
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ParameterValidationError(
                    f"Parameter '{key}' expects float, got {type(raw).__name__}"
                )
            val = float(raw)
            if bound.min_val is not None and val < bound.min_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={val} below min {bound.min_val}"
                )
            if bound.max_val is not None and val > bound.max_val:
                raise ParameterValidationError(
                    f"Parameter '{key}'={val} above max {bound.max_val}"
                )
            cleaned[key] = val
    return cleaned


def validate_portfolio_parameters(
    strategy_name: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Validate portfolio strategy parameter names, types, bounds, and invariants."""
    schema = PORTFOLIO_PARAM_SCHEMAS.get(strategy_name)
    if schema is None:
        raise ParameterValidationError(
            f"No parameter schema defined for portfolio strategy '{strategy_name}'"
        )
    cleaned = _validate_against_schema(strategy_name, params, schema)
    if (
        "top_n" in cleaned
        and "exit_rank" in cleaned
        and cleaned["exit_rank"] <= cleaned["top_n"]
    ):
        raise ParameterValidationError(
            f"Invariant violated: exit_rank ({cleaned['exit_rank']}) must be > "
            f"top_n ({cleaned['top_n']})"
        )
    if (
        "top_n_momentum" in cleaned
        and "exit_rank_momentum" in cleaned
        and cleaned["exit_rank_momentum"] <= cleaned["top_n_momentum"]
    ):
        raise ParameterValidationError(
            f"Invariant violated: exit_rank_momentum ({cleaned['exit_rank_momentum']}) must be > "
            f"top_n_momentum ({cleaned['top_n_momentum']})"
        )
    if (
        "exit_low_period" in cleaned
        and "entry_high_period" in cleaned
        and cleaned["exit_low_period"] >= cleaned["entry_high_period"]
    ):
        raise ParameterValidationError(
            f"Invariant violated: exit_low_period ({cleaned['exit_low_period']}) must be < "
            f"entry_high_period ({cleaned['entry_high_period']})"
        )
    if (
        "lookback_short" in cleaned
        and "lookback_long" in cleaned
        and cleaned["lookback_short"] >= cleaned["lookback_long"]
    ):
        raise ParameterValidationError(
            "Invariant violated: lookback_short must be < lookback_long"
        )
    return cleaned


def build_portfolio_strategy(
    strategy_name: str, params: dict[str, Any]
) -> PortfolioStrategy:
    """Validate ``params`` and instantiate a ``PortfolioStrategy`` deterministically."""
    cleaned = validate_portfolio_parameters(strategy_name, params)
    cls = _PORTFOLIO_CLASSES.get(strategy_name)
    if cls is None:
        raise ParameterValidationError(f"Unsupported portfolio strategy '{strategy_name}'")
    return cls(**cleaned)


def hypothesis_fingerprint(strategy_name: str, params: dict[str, Any]) -> str:
    """Deterministic SHA-256 fingerprint for deduplicating tried hypotheses."""
    canonical = json.dumps(
        {"strategy": strategy_name, "params": params},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True, frozen=True)
class AgentDecision:
    decision_id: str
    timestamp: datetime
    agent_role: AgentRole
    action: str
    summary: str
    evidence: dict[str, Any] = field(default_factory=dict)
    outcome: str = "RECORDED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "timestamp": self.timestamp.isoformat(),
            "agent_role": self.agent_role.value,
            "action": self.action,
            "summary": self.summary,
            "evidence": self.evidence,
            "outcome": self.outcome,
        }


def make_decision(
    role: AgentRole,
    action: str,
    summary: str,
    *,
    evidence: dict[str, Any] | None = None,
    outcome: str = "RECORDED",
    now: datetime | None = None,
) -> AgentDecision:
    ts = now or datetime.now(UTC)
    digest = hashlib.sha256(
        f"{ts.isoformat()}|{role.value}|{action}|{summary}".encode()
    ).hexdigest()[:12]
    return AgentDecision(
        decision_id=f"dec-{digest}",
        timestamp=ts,
        agent_role=role,
        action=action,
        summary=summary,
        evidence=evidence or {},
        outcome=outcome,
    )


@dataclass(slots=True)
class MarketIntelligenceBrief:
    timestamp: datetime
    interval: Interval
    dominant_regime: MarketRegime
    regime_counts: dict[str, int]
    per_symbol: dict[str, MarketRegimeSnapshot]
    regime_shifts: dict[str, str]
    volatility_spikes: list[str]
    abnormal_symbols: list[str]
    tradable_fraction: float
    recommended_families: list[str]
    commentary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "interval": self.interval.value,
            "dominant_regime": self.dominant_regime.value,
            "regime_counts": dict(self.regime_counts),
            "regime_shifts": dict(self.regime_shifts),
            "volatility_spikes": list(self.volatility_spikes),
            "abnormal_symbols": list(self.abnormal_symbols),
            "tradable_fraction": round(self.tradable_fraction, 4),
            "recommended_families": list(self.recommended_families),
            "commentary": self.commentary,
        }


@dataclass(slots=True, frozen=True)
class ResearchProposal:
    strategy_name: str
    family: str
    hypothesis: str
    rationale: str
    suggested_profile: str
    priority_score: float
    supporting_stats: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "family": self.family,
            "hypothesis": self.hypothesis,
            "rationale": self.rationale,
            "suggested_profile": self.suggested_profile,
            "priority_score": round(self.priority_score, 4),
            "supporting_stats": dict(self.supporting_stats),
        }


@dataclass(slots=True)
class RiskAuditReport:
    timestamp: datetime
    approved: bool
    warnings: list[str]
    blocking_reasons: list[str]
    portfolio_drawdown_pct: float
    daily_loss_pct: float
    gross_exposure_pct: float
    max_symbol_exposure_pct: float
    kill_switch_engaged: bool
    abnormal_market: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "approved": self.approved,
            "warnings": list(self.warnings),
            "blocking_reasons": list(self.blocking_reasons),
            "portfolio_drawdown_pct": round(self.portfolio_drawdown_pct, 2),
            "daily_loss_pct": round(self.daily_loss_pct, 2),
            "gross_exposure_pct": round(self.gross_exposure_pct, 2),
            "max_symbol_exposure_pct": round(self.max_symbol_exposure_pct, 2),
            "kill_switch_engaged": self.kill_switch_engaged,
            "abnormal_market": self.abnormal_market,
        }


@dataclass(slots=True, frozen=True)
class Vulnerability:
    code: str
    severity: str
    description: str
    metric_value: float
    threshold: float


@dataclass(slots=True)
class EvaluationReport:
    strategy_name: str
    strategy_version: str
    profile: str
    parameters: dict[str, Any]
    interval: Interval
    partition: str
    dataset_id: str
    experiment_id: str | None
    performance: PerformanceReport
    walk_forward: WalkForwardResult
    monte_carlo: MonteCarloResult
    gate_decision: ValidationDecision
    diagnostics: StrategyDiagnosticReport
    vulnerabilities: list[Vulnerability]
    beats_baseline: bool | None = None
    comparison_notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "profile": self.profile,
            "parameters": dict(self.parameters),
            "interval": self.interval.value,
            "partition": self.partition,
            "dataset_id": self.dataset_id,
            "experiment_id": self.experiment_id,
            "gate_status": self.gate_decision.status,
            "total_return_pct": round(self.performance.total_return_pct, 4),
            "sharpe": self.performance.sharpe,
            "profit_factor": self.performance.profit_factor,
            "num_trades": self.performance.num_trades,
            "max_drawdown_pct": round(self.performance.max_drawdown_pct, 4),
            "vulnerabilities": [
                {
                    "code": v.code,
                    "severity": v.severity,
                    "description": v.description,
                }
                for v in self.vulnerabilities
            ],
            "beats_baseline": self.beats_baseline,
            "comparison_notes": self.comparison_notes,
        }


@dataclass(slots=True, frozen=True)
class RepairCandidate:
    strategy_name: str
    base_version: str
    candidate_version: str
    hypothesis: str
    rationale: str
    target_vulnerabilities: tuple[str, ...]
    parameters: dict[str, Any]
    fingerprint: str


@dataclass(slots=True)
class CandidateOutcome:
    candidate: RepairCandidate
    train_return_pct: float
    validation_eval: EvaluationReport | None
    final_status: str
    decision_reason: str


@dataclass(slots=True)
class AdaptationCycleReport:
    cycle_id: str
    started_at: datetime
    completed_at: datetime
    strategy_name: str
    base_version: str
    interval: Interval
    market_brief: MarketIntelligenceBrief
    risk_audit: RiskAuditReport | None
    baseline_eval: EvaluationReport
    research_proposals: list[ResearchProposal]
    candidate_outcomes: list[CandidateOutcome]
    promoted_version: str | None = None
    summary: str = ""

    def as_text(self) -> str:
        lines = [
            f"# Adaptation Cycle {self.cycle_id} ({self.strategy_name} v{self.base_version})",
            f"Interval         : {self.interval.value}",
            f"Market Regime    : {self.market_brief.dominant_regime.value} "
            f"(tradable={self.market_brief.tradable_fraction * 100:.0f}%)",
            f"Baseline Status  : {self.baseline_eval.gate_decision.status} "
            f"(ret={self.baseline_eval.performance.total_return_pct:+.2f}%, "
            f"trades={self.baseline_eval.performance.num_trades}, "
            f"PF={self.baseline_eval.performance.profit_factor:.2f})",
            f"Vulnerabilities  : "
            f"{', '.join(v.code for v in self.baseline_eval.vulnerabilities) or 'none'}",
            f"Candidates Tried : {len(self.candidate_outcomes)}",
        ]
        for co in self.candidate_outcomes:
            val_ret = (
                f"{co.validation_eval.performance.total_return_pct:+.2f}%"
                if co.validation_eval is not None
                else "n/a"
            )
            lines.append(
                f"  - v{co.candidate.candidate_version} -> {co.final_status} "
                f"(val_ret={val_ret}): {co.decision_reason}"
            )
        lines.append(
            f"Promoted Version : {self.promoted_version or 'none (kept baseline)'}"
        )
        if self.summary:
            lines.append(f"Summary          : {self.summary}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
            "strategy_name": self.strategy_name,
            "base_version": self.base_version,
            "interval": self.interval.value,
            "market_brief": self.market_brief.to_dict(),
            "risk_audit": self.risk_audit.to_dict() if self.risk_audit else None,
            "baseline_eval": self.baseline_eval.to_dict(),
            "research_proposals": [p.to_dict() for p in self.research_proposals],
            "candidate_outcomes": [
                {
                    "candidate_version": co.candidate.candidate_version,
                    "fingerprint": co.candidate.fingerprint,
                    "parameters": dict(co.candidate.parameters),
                    "hypothesis": co.candidate.hypothesis,
                    "train_return_pct": round(co.train_return_pct, 4),
                    "final_status": co.final_status,
                    "decision_reason": co.decision_reason,
                }
                for co in self.candidate_outcomes
            ],
            "promoted_version": self.promoted_version,
            "summary": self.summary,
        }


@dataclass(slots=True)
class PortfolioEvaluationReport:
    strategy_name: str
    strategy_version: str
    profile: str
    parameters: dict[str, Any]
    partition: str
    dataset_id: str
    experiment_id: str | None
    performance: PerformanceReport
    benchmark_performance: PerformanceReport | None
    alpha_cagr_pct: float
    excess_sharpe: float
    max_dd_reduction_pct: float
    walk_forward: WalkForwardResult
    monte_carlo: MonteCarloResult
    gate_decision: ValidationDecision
    vulnerabilities: list[Vulnerability]
    regime_summary: dict[str, int] = field(default_factory=dict)
    beats_baseline: bool | None = None
    comparison_notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "profile": self.profile,
            "parameters": dict(self.parameters),
            "partition": self.partition,
            "dataset_id": self.dataset_id,
            "experiment_id": self.experiment_id,
            "gate_status": self.gate_decision.status,
            "total_return_pct": round(self.performance.total_return_pct, 4),
            "cagr_pct": round(self.performance.cagr_pct, 4),
            "sharpe": _json_safe_float(self.performance.sharpe),
            "profit_factor": _json_safe_float(self.performance.profit_factor),
            "num_trades": self.performance.num_trades,
            "max_drawdown_pct": round(self.performance.max_drawdown_pct, 4),
            "alpha_cagr_pct": round(self.alpha_cagr_pct, 4),
            "excess_sharpe": round(self.excess_sharpe, 4),
            "benchmark_return_pct": (
                round(self.benchmark_performance.total_return_pct, 4)
                if self.benchmark_performance is not None
                else None
            ),
            "regime_summary": dict(self.regime_summary),
            "vulnerabilities": [
                {
                    "code": v.code,
                    "severity": v.severity,
                    "description": v.description,
                }
                for v in self.vulnerabilities
            ],
            "beats_baseline": self.beats_baseline,
            "comparison_notes": self.comparison_notes,
        }


@dataclass(slots=True)
class PortfolioCandidateOutcome:
    candidate: RepairCandidate
    train_return_pct: float
    validation_eval: PortfolioEvaluationReport | None
    final_status: str
    decision_reason: str


@dataclass(slots=True)
class PortfolioAdaptationCycleReport:
    cycle_id: str
    started_at: datetime
    completed_at: datetime
    strategy_name: str
    base_version: str
    market_brief: MarketIntelligenceBrief
    risk_audit: RiskAuditReport | None
    baseline_eval: PortfolioEvaluationReport
    research_proposals: list[ResearchProposal]
    candidate_outcomes: list[PortfolioCandidateOutcome]
    promoted_version: str | None = None
    summary: str = ""

    def as_text(self) -> str:
        bench_ret = (
            f"{self.baseline_eval.benchmark_performance.total_return_pct:+.2f}%"
            if self.baseline_eval.benchmark_performance is not None
            else "n/a"
        )
        lines = [
            f"# Portfolio Adaptation Cycle {self.cycle_id} "
            f"({self.strategy_name} v{self.base_version})",
            f"Market Regime    : {self.market_brief.dominant_regime.value} "
            f"(tradable={self.market_brief.tradable_fraction * 100:.0f}%)",
            f"Baseline Status  : {self.baseline_eval.gate_decision.status} "
            f"(ret={self.baseline_eval.performance.total_return_pct:+.2f}%, "
            f"CAGR={self.baseline_eval.performance.cagr_pct:+.2f}%, "
            f"Sharpe={self.baseline_eval.performance.sharpe:.2f}, "
            f"DD={self.baseline_eval.performance.max_drawdown_pct:.2f}%, "
            f"bench={bench_ret}, trades={self.baseline_eval.performance.num_trades})",
            f"Vulnerabilities  : "
            f"{', '.join(v.code for v in self.baseline_eval.vulnerabilities) or 'none'}",
            f"Candidates Tried : {len(self.candidate_outcomes)}",
        ]
        for co in self.candidate_outcomes:
            if co.validation_eval is not None:
                p = co.validation_eval.performance
                val_str = (
                    f"{p.total_return_pct:+.2f}%, Sh={p.sharpe:.2f}, "
                    f"DD={p.max_drawdown_pct:.2f}%"
                )
            else:
                val_str = "n/a"
            lines.append(
                f"  - v{co.candidate.candidate_version} -> {co.final_status} "
                f"({val_str}): {co.decision_reason}"
            )
        lines.append(
            f"Promoted Version : {self.promoted_version or 'none (retained baseline)'}"
        )
        if self.summary:
            lines.append(f"Summary          : {self.summary}")
        return "\n".join(lines)
