"""Typed structured contracts for Phase 3 Discovery, Research & Strategy Competition.

Also defines lightweight ``PredictiveForecast`` and ``PredictorProtocol`` interfaces
preparing clean integration points for Phase 4 CPU-compatible ML ensembles without
importing or training ML libraries in Phase 3.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from agents.contracts import DecisionAction


def _finite(value: float, default: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else default


def _finite_opt(value: float | None) -> float | None:
    if value is None:
        return None
    return float(value) if math.isfinite(value) else None


class CandidateStatus(StrEnum):
    """Lifecycle status of an opportunity candidate across Loops C -> Research -> D."""

    DISCOVERED = "DISCOVERED"
    RESEARCHED = "RESEARCHED"
    DECIDED = "DECIDED"
    WAIT = "WAIT"
    REJECTED = "REJECTED"
    INVALIDATED = "INVALIDATED"
    REASSESSING = "REASSESSING"


class OpportunitySetupType(StrEnum):
    """Quantitative setup hypotheses evaluated during Loop C & Loop D."""

    MOMENTUM_CONTINUATION = "MOMENTUM_CONTINUATION"
    BREAKOUT = "BREAKOUT"
    MEAN_REVERSION = "MEAN_REVERSION"
    RELATIVE_STRENGTH = "RELATIVE_STRENGTH"
    VOL_ADJUSTED_TREND = "VOL_ADJUSTED_TREND"
    UNUSUAL_ACTIVITY = "UNUSUAL_ACTIVITY"


class ProposalStance(StrEnum):
    """Stance adopted by an individual competing strategy on a research dossier."""

    PROPOSE_BUY = "PROPOSE_BUY"
    WAIT = "WAIT"
    REJECT = "REJECT"
    REQUEST_EVIDENCE = "REQUEST_EVIDENCE"
    WITHDRAW = "WITHDRAW"


class ShadowOutcomeStatus(StrEnum):
    """Mark-to-market evaluation status for shadow-mode decisions."""

    OPEN = "OPEN"
    WIN = "WIN"
    LOSS = "LOSS"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"
    NO_TRADE = "NO_TRADE"


class ShadowLifecycleStage(StrEnum):
    """Explicit lifecycle transition tracking per shadow recommendation."""

    PROPOSED = "PROPOSED"
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"
    INVALIDATED = "INVALIDATED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


@dataclass(slots=True)
class OpportunityCandidate:
    """Structured candidate (or explicit rejection) produced by Loop C Discovery."""

    instrument: str
    sector: str
    last_price: float
    status: CandidateStatus
    setup_types: list[OpportunitySetupType] = field(default_factory=list)
    horizon: str = "cnc_swing_20d"
    composite_score: float = 0.0
    confidence: float = 0.0
    uncertainty: float = 1.0
    market_regime: str = "SIDEWAYS_RANGE"
    metrics: dict[str, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    rejection_reasons: list[str] = field(default_factory=list)
    invalidation_conditions: list[str] = field(default_factory=list)
    existing_symbol_weight: float = 0.0
    existing_sector_weight: float = 0.0
    discovered_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    candidate_id: str = field(default_factory=lambda: f"cand-{uuid4().hex[:10]}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "discovered_at": self.discovered_at.isoformat(),
            "instrument": self.instrument,
            "sector": self.sector,
            "last_price": round(_finite(self.last_price), 4),
            "status": self.status.value,
            "setup_types": [s.value for s in self.setup_types],
            "horizon": self.horizon,
            "composite_score": round(_finite(self.composite_score), 4),
            "confidence": round(_finite(self.confidence), 4),
            "uncertainty": round(_finite(self.uncertainty, 1.0), 4),
            "market_regime": self.market_regime,
            "metrics": {str(k): round(_finite(v), 6) for k, v in self.metrics.items()},
            "evidence": list(self.evidence),
            "rejection_reasons": list(self.rejection_reasons),
            "invalidation_conditions": list(self.invalidation_conditions),
            "existing_symbol_weight": round(_finite(self.existing_symbol_weight), 4),
            "existing_sector_weight": round(_finite(self.existing_sector_weight), 4),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OpportunityCandidate:
        return cls(
            candidate_id=str(raw["candidate_id"]),
            discovered_at=datetime.fromisoformat(str(raw["discovered_at"])),
            instrument=str(raw["instrument"]),
            sector=str(raw.get("sector", "UNKNOWN")),
            last_price=float(raw.get("last_price", 0.0) or 0.0),
            status=CandidateStatus(str(raw.get("status", "DISCOVERED"))),
            setup_types=[OpportunitySetupType(str(s)) for s in raw.get("setup_types", [])],
            horizon=str(raw.get("horizon", "cnc_swing_20d")),
            composite_score=float(raw.get("composite_score", 0.0) or 0.0),
            confidence=float(raw.get("confidence", 0.0) or 0.0),
            uncertainty=float(raw.get("uncertainty", 1.0) or 1.0),
            market_regime=str(raw.get("market_regime", "SIDEWAYS_RANGE")),
            metrics={str(k): float(v) for k, v in dict(raw.get("metrics", {})).items()},
            evidence=[str(x) for x in raw.get("evidence", [])],
            rejection_reasons=[str(x) for x in raw.get("rejection_reasons", [])],
            invalidation_conditions=[str(x) for x in raw.get("invalidation_conditions", [])],
            existing_symbol_weight=float(raw.get("existing_symbol_weight", 0.0) or 0.0),
            existing_sector_weight=float(raw.get("existing_sector_weight", 0.0) or 0.0),
        )


@dataclass(slots=True)
class StockResearchDossier:
    """Data-backed deep investigation dossier emitted by the Stock Research Agent."""

    candidate_id: str
    instrument: str
    sector: str
    last_price: float
    market_regime: str

    # Multi-timeframe structure & trend quality
    ret_5d_pct: float
    ret_20d_pct: float
    ret_63d_pct: float
    ret_126d_pct: float
    dist_sma20_pct: float
    dist_sma50_pct: float
    dist_sma200_pct: float
    timeframe_alignment_score: float
    trend_r2_63d: float
    efficiency_ratio_20d: float
    adx_proxy_14: float

    # Support / resistance & ATR structure
    support_level: float
    resistance_level: float
    dist_to_support_pct: float
    dist_to_resistance_pct: float
    atr_14: float
    atr_14_pct: float

    # Volume confirmation
    volume_ratio_5_20: float
    up_down_volume_ratio_20d: float
    volume_confirmed: bool

    # Volatility & relative strength
    vol_20d: float
    vol_63d: float
    vol_ratio_20_63: float
    volatility_profile: str  # CALM | NORMAL | ELEVATED | EXPANDING | SHOCK
    rs_vs_nifty_21d_pct: float
    rs_vs_sector_21d_pct: float
    sector_rank: int | None

    # Correlation & liquidity/cost realism
    corr_to_nifty_63d: float
    beta_to_nifty_63d: float
    avg_corr_to_portfolio_63d: float
    avg_daily_turnover_inr: float
    estimated_slippage_bps: float
    estimated_round_trip_cost_pct: float
    estimated_round_trip_cost_inr: float

    # Anomalous behavior & verification
    max_1d_abs_return_10d_pct: float
    gap_zscore: float
    anomalous_activity_flags: list[str] = field(default_factory=list)
    passed_research: bool = False
    research_score: float = 0.0
    confidence: float = 0.0
    uncertainty: float = 1.0
    invalidation_conditions: list[str] = field(default_factory=list)
    key_findings: list[str] = field(default_factory=list)
    risk_flags: list[str] = field(default_factory=list)
    evidence_refreshed: bool = False
    researched_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    dossier_id: str = field(default_factory=lambda: f"res-{uuid4().hex[:10]}")
    pullback_from_20d_high_pct: float = 0.0
    extension_atr_sma20: float = 0.0
    extension_atr_sma50: float = 0.0
    consolidation_range_5d_atr: float = 0.0
    breakout_retest_detected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "dossier_id": self.dossier_id,
            "candidate_id": self.candidate_id,
            "researched_at": self.researched_at.isoformat(),
            "instrument": self.instrument,
            "sector": self.sector,
            "last_price": round(_finite(self.last_price), 4),
            "market_regime": self.market_regime,
            "ret_5d_pct": round(_finite(self.ret_5d_pct), 4),
            "ret_20d_pct": round(_finite(self.ret_20d_pct), 4),
            "ret_63d_pct": round(_finite(self.ret_63d_pct), 4),
            "ret_126d_pct": round(_finite(self.ret_126d_pct), 4),
            "dist_sma20_pct": round(_finite(self.dist_sma20_pct), 4),
            "dist_sma50_pct": round(_finite(self.dist_sma50_pct), 4),
            "dist_sma200_pct": round(_finite(self.dist_sma200_pct), 4),
            "timeframe_alignment_score": round(_finite(self.timeframe_alignment_score), 4),
            "trend_r2_63d": round(_finite(self.trend_r2_63d), 4),
            "efficiency_ratio_20d": round(_finite(self.efficiency_ratio_20d), 4),
            "adx_proxy_14": round(_finite(self.adx_proxy_14), 2),
            "support_level": round(_finite(self.support_level), 4),
            "resistance_level": round(_finite(self.resistance_level), 4),
            "dist_to_support_pct": round(_finite(self.dist_to_support_pct), 4),
            "dist_to_resistance_pct": round(_finite(self.dist_to_resistance_pct), 4),
            "atr_14": round(_finite(self.atr_14), 4),
            "atr_14_pct": round(_finite(self.atr_14_pct), 4),
            "volume_ratio_5_20": round(_finite(self.volume_ratio_5_20), 4),
            "up_down_volume_ratio_20d": round(_finite(self.up_down_volume_ratio_20d), 4),
            "volume_confirmed": self.volume_confirmed,
            "vol_20d": round(_finite(self.vol_20d), 6),
            "vol_63d": round(_finite(self.vol_63d), 6),
            "vol_ratio_20_63": round(_finite(self.vol_ratio_20_63), 4),
            "volatility_profile": self.volatility_profile,
            "rs_vs_nifty_21d_pct": round(_finite(self.rs_vs_nifty_21d_pct), 4),
            "rs_vs_sector_21d_pct": round(_finite(self.rs_vs_sector_21d_pct), 4),
            "sector_rank": self.sector_rank,
            "corr_to_nifty_63d": round(_finite(self.corr_to_nifty_63d), 4),
            "beta_to_nifty_63d": round(_finite(self.beta_to_nifty_63d), 4),
            "avg_corr_to_portfolio_63d": round(_finite(self.avg_corr_to_portfolio_63d), 4),
            "avg_daily_turnover_inr": round(_finite(self.avg_daily_turnover_inr), 2),
            "estimated_slippage_bps": round(_finite(self.estimated_slippage_bps), 2),
            "estimated_round_trip_cost_pct": round(_finite(self.estimated_round_trip_cost_pct), 4),
            "estimated_round_trip_cost_inr": round(_finite(self.estimated_round_trip_cost_inr), 2),
            "max_1d_abs_return_10d_pct": round(_finite(self.max_1d_abs_return_10d_pct), 4),
            "gap_zscore": round(_finite(self.gap_zscore), 4),
            "anomalous_activity_flags": list(self.anomalous_activity_flags),
            "passed_research": self.passed_research,
            "research_score": round(_finite(self.research_score), 4),
            "confidence": round(_finite(self.confidence), 4),
            "uncertainty": round(_finite(self.uncertainty, 1.0), 4),
            "invalidation_conditions": list(self.invalidation_conditions),
            "key_findings": list(self.key_findings),
            "risk_flags": list(self.risk_flags),
            "evidence_refreshed": self.evidence_refreshed,
            "pullback_from_20d_high_pct": round(_finite(self.pullback_from_20d_high_pct), 4),
            "extension_atr_sma20": round(_finite(self.extension_atr_sma20), 4),
            "extension_atr_sma50": round(_finite(self.extension_atr_sma50), 4),
            "consolidation_range_5d_atr": round(_finite(self.consolidation_range_5d_atr), 4),
            "breakout_retest_detected": bool(self.breakout_retest_detected),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StockResearchDossier:
        sr = raw.get("sector_rank")
        return cls(
            dossier_id=str(raw["dossier_id"]),
            candidate_id=str(raw["candidate_id"]),
            researched_at=datetime.fromisoformat(str(raw["researched_at"])),
            instrument=str(raw["instrument"]),
            sector=str(raw.get("sector", "UNKNOWN")),
            last_price=float(raw.get("last_price", 0.0) or 0.0),
            market_regime=str(raw.get("market_regime", "SIDEWAYS_RANGE")),
            ret_5d_pct=float(raw.get("ret_5d_pct", 0.0) or 0.0),
            ret_20d_pct=float(raw.get("ret_20d_pct", 0.0) or 0.0),
            ret_63d_pct=float(raw.get("ret_63d_pct", 0.0) or 0.0),
            ret_126d_pct=float(raw.get("ret_126d_pct", 0.0) or 0.0),
            dist_sma20_pct=float(raw.get("dist_sma20_pct", 0.0) or 0.0),
            dist_sma50_pct=float(raw.get("dist_sma50_pct", 0.0) or 0.0),
            dist_sma200_pct=float(raw.get("dist_sma200_pct", 0.0) or 0.0),
            timeframe_alignment_score=float(raw.get("timeframe_alignment_score", 0.0) or 0.0),
            trend_r2_63d=float(raw.get("trend_r2_63d", 0.0) or 0.0),
            efficiency_ratio_20d=float(raw.get("efficiency_ratio_20d", 0.0) or 0.0),
            adx_proxy_14=float(raw.get("adx_proxy_14", 0.0) or 0.0),
            support_level=float(raw.get("support_level", 0.0) or 0.0),
            resistance_level=float(raw.get("resistance_level", 0.0) or 0.0),
            dist_to_support_pct=float(raw.get("dist_to_support_pct", 0.0) or 0.0),
            dist_to_resistance_pct=float(raw.get("dist_to_resistance_pct", 0.0) or 0.0),
            atr_14=float(raw.get("atr_14", 0.0) or 0.0),
            atr_14_pct=float(raw.get("atr_14_pct", 0.0) or 0.0),
            volume_ratio_5_20=float(raw.get("volume_ratio_5_20", 1.0) or 1.0),
            up_down_volume_ratio_20d=float(raw.get("up_down_volume_ratio_20d", 1.0) or 1.0),
            volume_confirmed=bool(raw.get("volume_confirmed", False)),
            vol_20d=float(raw.get("vol_20d", 0.0) or 0.0),
            vol_63d=float(raw.get("vol_63d", 0.0) or 0.0),
            vol_ratio_20_63=float(raw.get("vol_ratio_20_63", 1.0) or 1.0),
            volatility_profile=str(raw.get("volatility_profile", "NORMAL")),
            rs_vs_nifty_21d_pct=float(raw.get("rs_vs_nifty_21d_pct", 0.0) or 0.0),
            rs_vs_sector_21d_pct=float(raw.get("rs_vs_sector_21d_pct", 0.0) or 0.0),
            sector_rank=int(sr) if sr is not None else None,
            corr_to_nifty_63d=float(raw.get("corr_to_nifty_63d", 0.0) or 0.0),
            beta_to_nifty_63d=float(raw.get("beta_to_nifty_63d", 1.0) or 1.0),
            avg_corr_to_portfolio_63d=float(raw.get("avg_corr_to_portfolio_63d", 0.0) or 0.0),
            avg_daily_turnover_inr=float(raw.get("avg_daily_turnover_inr", 0.0) or 0.0),
            estimated_slippage_bps=float(raw.get("estimated_slippage_bps", 0.0) or 0.0),
            estimated_round_trip_cost_pct=float(
                raw.get("estimated_round_trip_cost_pct", 0.0) or 0.0
            ),
            estimated_round_trip_cost_inr=float(
                raw.get("estimated_round_trip_cost_inr", 0.0) or 0.0
            ),
            max_1d_abs_return_10d_pct=float(raw.get("max_1d_abs_return_10d_pct", 0.0) or 0.0),
            gap_zscore=float(raw.get("gap_zscore", 0.0) or 0.0),
            anomalous_activity_flags=[str(x) for x in raw.get("anomalous_activity_flags", [])],
            passed_research=bool(raw.get("passed_research", False)),
            research_score=float(raw.get("research_score", 0.0) or 0.0),
            confidence=float(raw.get("confidence", 0.0) or 0.0),
            uncertainty=float(raw.get("uncertainty", 1.0) or 1.0),
            invalidation_conditions=[str(x) for x in raw.get("invalidation_conditions", [])],
            key_findings=[str(x) for x in raw.get("key_findings", [])],
            risk_flags=[str(x) for x in raw.get("risk_flags", [])],
            evidence_refreshed=bool(raw.get("evidence_refreshed", False)),
            pullback_from_20d_high_pct=float(raw.get("pullback_from_20d_high_pct", 0.0) or 0.0),
            extension_atr_sma20=float(raw.get("extension_atr_sma20", 0.0) or 0.0),
            extension_atr_sma50=float(raw.get("extension_atr_sma50", 0.0) or 0.0),
            consolidation_range_5d_atr=float(raw.get("consolidation_range_5d_atr", 0.0) or 0.0),
            breakout_retest_detected=bool(raw.get("breakout_retest_detected", False)),
        )


@dataclass(slots=True)
class ChallengePolicyDecision:
    """Explicit enforcement action taken for a cross-strategy challenge in Loop D."""

    challenger_strategy: str
    target_strategy: str
    action: str
    reason: str
    severity: float
    ev_hurdle_bump_pct: float = 0.0
    confidence_scale: float = 1.0
    size_scale: float = 1.0
    targeted_winner: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "challenger_strategy": self.challenger_strategy,
            "target_strategy": self.target_strategy,
            "action": self.action,
            "reason": self.reason,
            "severity": round(_finite(self.severity), 4),
            "ev_hurdle_bump_pct": round(_finite(self.ev_hurdle_bump_pct), 4),
            "confidence_scale": round(_finite(self.confidence_scale, 1.0), 4),
            "size_scale": round(_finite(self.size_scale, 1.0), 4),
            "targeted_winner": bool(self.targeted_winner),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ChallengePolicyDecision:
        return cls(
            challenger_strategy=str(raw["challenger_strategy"]),
            target_strategy=str(raw["target_strategy"]),
            action=str(raw["action"]),
            reason=str(raw.get("reason", "")),
            severity=float(raw.get("severity", 0.0) or 0.0),
            ev_hurdle_bump_pct=float(raw.get("ev_hurdle_bump_pct", 0.0) or 0.0),
            confidence_scale=float(raw.get("confidence_scale", 1.0) or 1.0),
            size_scale=float(raw.get("size_scale", 1.0) or 1.0),
            targeted_winner=bool(raw.get("targeted_winner", False)),
        )


@dataclass(slots=True)
class StrategyChallenge:
    """Explicit counter-argument raised by one competing strategy against another."""

    challenger_strategy: str
    target_strategy: str
    reason: str
    severity: float  # 0.0 to 1.0 penalty weight
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "challenger_strategy": self.challenger_strategy,
            "target_strategy": self.target_strategy,
            "reason": self.reason,
            "severity": round(_finite(self.severity), 4),
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StrategyChallenge:
        return cls(
            challenger_strategy=str(raw["challenger_strategy"]),
            target_strategy=str(raw["target_strategy"]),
            reason=str(raw["reason"]),
            severity=float(raw.get("severity", 0.0) or 0.0),
            evidence=dict(raw.get("evidence", {})),
        )


@dataclass(slots=True)
class StrategyHypothesisProposal:
    """Hypothesis & expected-value proposal submitted by one strategy in Loop D."""

    strategy_name: str
    instrument: str
    stance: ProposalStance
    regime_suitability: float
    raw_score: float
    adjusted_score: float
    expected_gross_return_pct: float
    expected_risk_pct: float
    win_probability: float
    confidence: float
    uncertainty_pct: float
    horizon_days: int
    entry_price: float
    stop_loss_price: float
    target_price: float
    entry_conditions: str
    exit_conditions: str
    invalidation_conditions: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    rejection_reason: str = ""
    evidence_request: str = ""
    withdrawn_reason: str = ""
    target_return_pct: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "instrument": self.instrument,
            "stance": self.stance.value,
            "regime_suitability": round(_finite(self.regime_suitability), 4),
            "raw_score": round(_finite(self.raw_score), 4),
            "adjusted_score": round(_finite(self.adjusted_score), 4),
            "expected_gross_return_pct": round(_finite(self.expected_gross_return_pct), 4),
            "target_return_pct": round(_finite(self.target_return_pct), 4),
            "expected_risk_pct": round(_finite(self.expected_risk_pct), 4),
            "win_probability": round(_finite(self.win_probability), 4),
            "confidence": round(_finite(self.confidence), 4),
            "uncertainty_pct": round(_finite(self.uncertainty_pct), 4),
            "horizon_days": int(self.horizon_days),
            "entry_price": round(_finite(self.entry_price), 4),
            "stop_loss_price": round(_finite(self.stop_loss_price), 4),
            "target_price": round(_finite(self.target_price), 4),
            "entry_conditions": self.entry_conditions,
            "exit_conditions": self.exit_conditions,
            "invalidation_conditions": list(self.invalidation_conditions),
            "evidence": list(self.evidence),
            "rejection_reason": self.rejection_reason,
            "evidence_request": self.evidence_request,
            "withdrawn_reason": self.withdrawn_reason,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StrategyHypothesisProposal:
        return cls(
            strategy_name=str(raw["strategy_name"]),
            instrument=str(raw["instrument"]),
            stance=ProposalStance(str(raw.get("stance", "WAIT"))),
            regime_suitability=float(raw.get("regime_suitability", 0.0) or 0.0),
            raw_score=float(raw.get("raw_score", 0.0) or 0.0),
            adjusted_score=float(raw.get("adjusted_score", 0.0) or 0.0),
            expected_gross_return_pct=float(raw.get("expected_gross_return_pct", 0.0) or 0.0),
            expected_risk_pct=float(raw.get("expected_risk_pct", 0.0) or 0.0),
            win_probability=float(raw.get("win_probability", 0.5) or 0.5),
            confidence=float(raw.get("confidence", 0.0) or 0.0),
            uncertainty_pct=float(raw.get("uncertainty_pct", 0.0) or 0.0),
            horizon_days=int(raw.get("horizon_days", 10) or 10),
            entry_price=float(raw.get("entry_price", 0.0) or 0.0),
            stop_loss_price=float(raw.get("stop_loss_price", 0.0) or 0.0),
            target_price=float(raw.get("target_price", 0.0) or 0.0),
            entry_conditions=str(raw.get("entry_conditions", "")),
            exit_conditions=str(raw.get("exit_conditions", "")),
            invalidation_conditions=[str(x) for x in raw.get("invalidation_conditions", [])],
            evidence=[str(x) for x in raw.get("evidence", [])],
            rejection_reason=str(raw.get("rejection_reason", "")),
            evidence_request=str(raw.get("evidence_request", "")),
            withdrawn_reason=str(raw.get("withdrawn_reason", "")),
            target_return_pct=float(
                raw.get("target_return_pct", raw.get("expected_gross_return_pct", 0.0)) or 0.0
            ),
        )


@dataclass(slots=True)
class StrategyCompetitionResult:
    """Outcome of Loop D multi-strategy competition, challenges & cost-adjusted gating."""

    instrument: str
    dossier_id: str
    candidate_id: str
    market_regime: str
    proposals: list[StrategyHypothesisProposal] = field(default_factory=list)
    challenges: list[StrategyChallenge] = field(default_factory=list)
    winner_strategy: str = "NONE"
    final_decision: DecisionAction = DecisionAction.WAIT
    decision_id: str = ""
    expected_gross_return_pct: float = 0.0
    estimated_cost_pct: float = 0.0
    expected_net_return_pct: float = 0.0
    rationale: str = ""
    shadow_only: bool = True
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    competition_id: str = field(default_factory=lambda: f"comp-{uuid4().hex[:10]}")
    challenge_decisions: list[ChallengePolicyDecision] = field(default_factory=list)
    competing_buy_strategies: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "competition_id": self.competition_id,
            "timestamp": self.timestamp.isoformat(),
            "instrument": self.instrument,
            "dossier_id": self.dossier_id,
            "candidate_id": self.candidate_id,
            "market_regime": self.market_regime,
            "proposals": [p.to_dict() for p in self.proposals],
            "challenges": [c.to_dict() for c in self.challenges],
            "challenge_decisions": [d.to_dict() for d in self.challenge_decisions],
            "competing_buy_strategies": list(self.competing_buy_strategies),
            "winner_strategy": self.winner_strategy,
            "final_decision": self.final_decision.value,
            "decision_id": self.decision_id,
            "expected_gross_return_pct": round(_finite(self.expected_gross_return_pct), 4),
            "estimated_cost_pct": round(_finite(self.estimated_cost_pct), 4),
            "expected_net_return_pct": round(_finite(self.expected_net_return_pct), 4),
            "rationale": self.rationale,
            "shadow_only": self.shadow_only,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> StrategyCompetitionResult:
        return cls(
            competition_id=str(raw["competition_id"]),
            timestamp=datetime.fromisoformat(str(raw["timestamp"])),
            instrument=str(raw["instrument"]),
            dossier_id=str(raw["dossier_id"]),
            candidate_id=str(raw["candidate_id"]),
            market_regime=str(raw.get("market_regime", "SIDEWAYS_RANGE")),
            proposals=[
                StrategyHypothesisProposal.from_dict(p)
                for p in raw.get("proposals", [])
                if isinstance(p, dict)
            ],
            challenges=[
                StrategyChallenge.from_dict(c)
                for c in raw.get("challenges", [])
                if isinstance(c, dict)
            ],
            winner_strategy=str(raw.get("winner_strategy", "NONE")),
            final_decision=DecisionAction(str(raw.get("final_decision", "WAIT"))),
            decision_id=str(raw.get("decision_id", "")),
            expected_gross_return_pct=float(raw.get("expected_gross_return_pct", 0.0) or 0.0),
            estimated_cost_pct=float(raw.get("estimated_cost_pct", 0.0) or 0.0),
            expected_net_return_pct=float(raw.get("expected_net_return_pct", 0.0) or 0.0),
            rationale=str(raw.get("rationale", "")),
            shadow_only=bool(raw.get("shadow_only", True)),
            challenge_decisions=[
                ChallengePolicyDecision.from_dict(d)
                for d in raw.get("challenge_decisions", [])
                if isinstance(d, dict)
            ],
            competing_buy_strategies=[str(s) for s in raw.get("competing_buy_strategies", [])],
        )


@dataclass(slots=True)
class ShadowOutcomeRecord:
    """Tracks shadow-mode predicted return vs subsequent market outcome after costs."""

    decision_id: str
    instrument: str
    strategy_selected: str
    final_decision: str
    market_regime: str
    entry_price: float
    stop_loss_price: float
    target_price: float
    horizon_days: int
    proposed_qty: int
    predicted_gross_return_pct: float
    predicted_net_return_pct: float
    estimated_cost_pct: float
    decision_timestamp: datetime
    latest_price: float = 0.0
    evaluated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    bars_elapsed: int = 0
    realized_gross_return_pct: float = 0.0
    realized_net_return_pct: float = 0.0
    realized_net_pnl_inr: float = 0.0
    outcome_status: ShadowOutcomeStatus = ShadowOutcomeStatus.OPEN
    close_reason: str = ""
    lifecycle_stage: ShadowLifecycleStage = ShadowLifecycleStage.PROPOSED
    target_return_pct: float = 0.0
    win_probability: float = 0.5
    confidence: float = 0.5
    slippage_bps_per_side: float = 5.0
    entry_fill_price: float = 0.0
    exit_fill_price: float = 0.0
    entry_timestamp: datetime | None = None
    exit_timestamp: datetime | None = None
    entry_charges_inr: float = 0.0
    exit_charges_inr: float = 0.0
    slippage_inr: float = 0.0
    evidence_snapshot: dict[str, Any] = field(default_factory=dict)
    trailing_stop_atr: float = 0.0
    trailing_activation_atr: float = 1.5
    atr_14_at_entry: float = 0.0
    peak_price_seen: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "instrument": self.instrument,
            "strategy_selected": self.strategy_selected,
            "final_decision": self.final_decision,
            "market_regime": self.market_regime,
            "entry_price": round(_finite(self.entry_price), 4),
            "stop_loss_price": round(_finite(self.stop_loss_price), 4),
            "target_price": round(_finite(self.target_price), 4),
            "horizon_days": int(self.horizon_days),
            "proposed_qty": int(self.proposed_qty),
            "predicted_gross_return_pct": round(_finite(self.predicted_gross_return_pct), 4),
            "predicted_net_return_pct": round(_finite(self.predicted_net_return_pct), 4),
            "estimated_cost_pct": round(_finite(self.estimated_cost_pct), 4),
            "decision_timestamp": self.decision_timestamp.isoformat(),
            "latest_price": round(_finite(self.latest_price), 4),
            "evaluated_at": self.evaluated_at.isoformat(),
            "bars_elapsed": int(self.bars_elapsed),
            "realized_gross_return_pct": round(_finite(self.realized_gross_return_pct), 4),
            "realized_net_return_pct": round(_finite(self.realized_net_return_pct), 4),
            "realized_net_pnl_inr": round(_finite(self.realized_net_pnl_inr), 2),
            "outcome_status": self.outcome_status.value,
            "close_reason": self.close_reason,
            "lifecycle_stage": self.lifecycle_stage.value,
            "target_return_pct": round(_finite(self.target_return_pct), 4),
            "win_probability": round(_finite(self.win_probability), 4),
            "confidence": round(_finite(self.confidence), 4),
            "slippage_bps_per_side": round(_finite(self.slippage_bps_per_side), 2),
            "entry_fill_price": round(_finite(self.entry_fill_price), 4),
            "exit_fill_price": round(_finite(self.exit_fill_price), 4),
            "entry_timestamp": self.entry_timestamp.isoformat() if self.entry_timestamp else None,
            "exit_timestamp": self.exit_timestamp.isoformat() if self.exit_timestamp else None,
            "entry_charges_inr": round(_finite(self.entry_charges_inr), 2),
            "exit_charges_inr": round(_finite(self.exit_charges_inr), 2),
            "slippage_inr": round(_finite(self.slippage_inr), 2),
            "evidence_snapshot": dict(self.evidence_snapshot),
            "trailing_stop_atr": round(_finite(self.trailing_stop_atr), 4),
            "trailing_activation_atr": round(_finite(self.trailing_activation_atr, 1.5), 4),
            "atr_14_at_entry": round(_finite(self.atr_14_at_entry), 4),
            "peak_price_seen": round(_finite(self.peak_price_seen), 4),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ShadowOutcomeRecord:
        st = ShadowOutcomeStatus(str(raw.get("outcome_status", "OPEN")))
        default_stage = (
            ShadowLifecycleStage.REJECTED
            if st == ShadowOutcomeStatus.NO_TRADE
            else (
                ShadowLifecycleStage.INVALIDATED
                if st == ShadowOutcomeStatus.INVALIDATED
                else (
                    ShadowLifecycleStage.EXPIRED
                    if st == ShadowOutcomeStatus.EXPIRED
                    else (
                        ShadowLifecycleStage.CLOSED
                        if st in {ShadowOutcomeStatus.WIN, ShadowOutcomeStatus.LOSS}
                        else ShadowLifecycleStage.PROPOSED
                    )
                )
            )
        )
        raw_stage = raw.get("lifecycle_stage")
        ent_ts = raw.get("entry_timestamp")
        ext_ts = raw.get("exit_timestamp")
        return cls(
            decision_id=str(raw["decision_id"]),
            instrument=str(raw["instrument"]),
            strategy_selected=str(raw.get("strategy_selected", "NONE")),
            final_decision=str(raw.get("final_decision", "WAIT")),
            market_regime=str(raw.get("market_regime", "SIDEWAYS_RANGE")),
            entry_price=float(raw.get("entry_price", 0.0) or 0.0),
            stop_loss_price=float(raw.get("stop_loss_price", 0.0) or 0.0),
            target_price=float(raw.get("target_price", 0.0) or 0.0),
            horizon_days=int(raw.get("horizon_days", 10) or 10),
            proposed_qty=int(raw.get("proposed_qty", 0) or 0),
            predicted_gross_return_pct=float(raw.get("predicted_gross_return_pct", 0.0) or 0.0),
            predicted_net_return_pct=float(raw.get("predicted_net_return_pct", 0.0) or 0.0),
            estimated_cost_pct=float(raw.get("estimated_cost_pct", 0.0) or 0.0),
            decision_timestamp=datetime.fromisoformat(str(raw["decision_timestamp"])),
            latest_price=float(raw.get("latest_price", 0.0) or 0.0),
            evaluated_at=datetime.fromisoformat(str(raw["evaluated_at"])),
            bars_elapsed=int(raw.get("bars_elapsed", 0) or 0),
            realized_gross_return_pct=float(raw.get("realized_gross_return_pct", 0.0) or 0.0),
            realized_net_return_pct=float(raw.get("realized_net_return_pct", 0.0) or 0.0),
            realized_net_pnl_inr=float(raw.get("realized_net_pnl_inr", 0.0) or 0.0),
            outcome_status=st,
            close_reason=str(raw.get("close_reason", "")),
            lifecycle_stage=(ShadowLifecycleStage(str(raw_stage)) if raw_stage else default_stage),
            target_return_pct=float(raw.get("target_return_pct", 0.0) or 0.0),
            win_probability=float(raw.get("win_probability", 0.5) or 0.5),
            confidence=float(raw.get("confidence", 0.5) or 0.5),
            slippage_bps_per_side=float(raw.get("slippage_bps_per_side", 5.0) or 5.0),
            entry_fill_price=float(raw.get("entry_fill_price", 0.0) or 0.0),
            exit_fill_price=float(raw.get("exit_fill_price", 0.0) or 0.0),
            entry_timestamp=datetime.fromisoformat(str(ent_ts)) if ent_ts else None,
            exit_timestamp=datetime.fromisoformat(str(ext_ts)) if ext_ts else None,
            entry_charges_inr=float(raw.get("entry_charges_inr", 0.0) or 0.0),
            exit_charges_inr=float(raw.get("exit_charges_inr", 0.0) or 0.0),
            slippage_inr=float(raw.get("slippage_inr", 0.0) or 0.0),
            evidence_snapshot=dict(raw.get("evidence_snapshot", {})),
            trailing_stop_atr=float(raw.get("trailing_stop_atr", 0.0) or 0.0),
            trailing_activation_atr=float(raw.get("trailing_activation_atr", 1.5) or 1.5),
            atr_14_at_entry=float(raw.get("atr_14_at_entry", 0.0) or 0.0),
            peak_price_seen=float(raw.get("peak_price_seen", 0.0) or 0.0),
        )


@dataclass(slots=True, frozen=True)
class PredictiveForecast:
    """Phase 4 ML ensemble hook contract consumed optionally by Loop D."""

    model_id: str
    expected_return_pct: float
    probability_positive: float
    uncertainty_pct: float
    horizon_days: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "expected_return_pct": _finite_opt(self.expected_return_pct),
            "probability_positive": _finite_opt(self.probability_positive),
            "uncertainty_pct": _finite_opt(self.uncertainty_pct),
            "horizon_days": self.horizon_days,
            "metadata": dict(self.metadata),
        }


@runtime_checkable
class PredictorProtocol(Protocol):
    """Protocol implemented by Phase 4 lightweight ML ensembles."""

    def predict(
        self, dossier: StockResearchDossier, market_regime: str
    ) -> PredictiveForecast | None:
        """Return calibrated return & uncertainty forecast or None if unavailable."""
        ...
