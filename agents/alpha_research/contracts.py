"""Structured contracts for Phase 3.7 Cross-Sectional Alpha Research.

All records serialize strictly to finite JSON (``allow_nan=False``) without any
heavyweight ML or external statistical dependencies.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class ResearchStatus(StrEnum):
    """Formal empirical research classification for an alpha hypothesis."""

    REJECTED = "REJECTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    PROMISING = "PROMISING"
    REQUIRES_MORE_DATA = "REQUIRES_MORE_DATA"


class HypothesisCategory(StrEnum):
    """Canonical alpha research families (A–J) plus Phase 3 baselines."""

    CROSS_SECTIONAL_MOMENTUM = "A_CROSS_SECTIONAL_MOMENTUM"
    RESIDUAL_MOMENTUM = "B_RESIDUAL_MOMENTUM"
    SHORT_TERM_REVERSAL = "C_SHORT_TERM_REVERSAL"
    SECTOR_ROTATION = "D_SECTOR_ROTATION"
    VOLATILITY_COMPRESSION = "E_VOLATILITY_COMPRESSION"
    RELATIVE_VOLUME = "F_RELATIVE_VOLUME"
    BREADTH_DIVERGENCE = "G_BREADTH_DIVERGENCE"
    MEAN_REVERSION = "H_MEAN_REVERSION"
    TREND_PERSISTENCE_EXHAUSTION = "I_TREND_PERSISTENCE_EXHAUSTION"
    MULTI_FACTOR_INTERACTION = "J_MULTI_FACTOR_INTERACTION"
    PHASE3_BASELINE = "PHASE3_BASELINE"


def sanitize_json(obj: Any) -> Any:
    """Recursively replace non-finite floats so JSON serialization never emits NaN/Inf."""
    if isinstance(obj, float):
        return None if not math.isfinite(obj) else round(obj, 6)
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return obj


def sanitize_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """Recursively sanitize a mapping to strictly finite JSON-safe values."""
    return {str(k): sanitize_json(v) for k, v in raw.items()}


@dataclass(slots=True, frozen=True)
class AlphaHypothesisSpec:
    """Formal research specification for a candidate alpha hypothesis or baseline."""

    hypothesis_id: str
    name: str
    category: HypothesisCategory
    economic_rationale: str
    feature_definition: str
    data_requirements: str
    expected_direction: str
    evaluation_horizons: tuple[int, ...] = (5, 10, 20, 30)
    primary_horizon: int = 20
    proposed_benchmark: str = "Equal-Weight Nifty75 Universe & Nifty 50 (^NSEI)"
    failure_conditions: str = ""
    indian_market_suitability: str = ""
    is_phase3_baseline: bool = False

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["category"] = str(self.category)
        return sanitize_dict(raw)


@dataclass(slots=True)
class RegimeSliceMetrics:
    """Non-overlapping IC & significance sliced by causal market regime."""

    regime: str
    n_non_overlap: int
    n_daily: int
    mean_ic: float | None
    newey_west_tstat: float | None
    hit_rate: float | None
    sector_neutral_ic: float | None

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(asdict(self))


@dataclass(slots=True)
class HorizonMetrics:
    """Cross-sectional predictive & rank-stability metrics at one forward horizon."""

    split_name: str
    horizon_days: int
    n_daily_dates: int
    n_non_overlap: int
    mean_daily_ic: float | None
    mean_non_overlap_ic: float | None
    canonical_offset_ic: float | None
    median_offset_tstat: float | None
    newey_west_tstat: float | None
    p_value_two_sided: float | None
    bh_q_value: float | None = None
    holm_p_value: float | None = None
    bootstrap_ci_low: float | None = None
    bootstrap_ci_high: float | None = None
    ic_hit_rate: float | None = None
    ic_ir_daily: float | None = None
    market_neutral_ic: float | None = None
    market_neutral_tstat: float | None = None
    sector_neutral_ic: float | None = None
    sector_neutral_tstat: float | None = None
    rank_autocorr: float | None = None
    pct_positive_sectors: float | None = None
    sector_ics: dict[str, float] = field(default_factory=dict)
    regime_slices: dict[str, RegimeSliceMetrics] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["regime_slices"] = {k: v.to_dict() for k, v in self.regime_slices.items()}
        return sanitize_dict(raw)


@dataclass(slots=True)
class PortfolioSimMetrics:
    """Realistic CNC long-only, sector-neutral, market-neutral & L/S portfolio metrics."""

    split_name: str
    horizon_days: int
    slot_notional_inr: float
    n_rebalances: int
    avg_positions: float
    avg_turnover_pct: float
    annualized_turnover_pct: float
    cost_drag_annual_pct: float
    cost_drag_per_rebal_bps: float
    q5_gross_total_return_pct: float
    q5_gross_cagr_pct: float
    q5_net_total_return_pct: float
    q5_net_cagr_pct: float
    q5_net_sharpe: float | None
    q5_net_sortino: float | None
    q5_net_max_drawdown_pct: float
    q5_net_profit_factor: float | None
    q5_win_rate_pct: float
    univ_eqw_total_return_pct: float
    nifty_total_return_pct: float
    q5_net_excess_vs_eqw_pct: float
    q5_net_excess_vs_nifty_pct: float
    q5_excess_per_rebal_mean_pct: float | None
    q5_excess_ci_low_pct: float | None
    q5_excess_ci_high_pct: float | None
    q5_excess_nw_tstat: float | None
    calendar_offset_net_returns: dict[str, float] = field(default_factory=dict)
    ls_gross_mean_period_pct: float | None = None
    ls_gross_annual_pct: float | None = None
    ls_gross_sharpe: float | None = None
    ls_gross_tstat: float | None = None
    ls_gross_max_dd_pct: float | None = None
    ls_synth_net_annual_pct: float | None = None
    sn_q5_net_total_return_pct: float | None = None
    sn_q5_net_excess_vs_eqw_pct: float | None = None
    sn_spread_gross_mean_pct: float | None = None
    sn_spread_gross_tstat: float | None = None
    mkt_neutral_q5_net_mean_pct: float | None = None
    mkt_neutral_q5_net_tstat: float | None = None
    cost_sensitivity: dict[str, dict[str, float]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(asdict(self))


@dataclass(slots=True)
class CompetingExplanation:
    """Structured explanation emitted by an independent alpha hypothesis without collapse."""

    hypothesis_id: str
    stance: str  # BULLISH | BEARISH | NEUTRAL
    percentile: float
    z_score: float
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(asdict(self))


@dataclass(slots=True)
class CrossHypothesisChallenge:
    """Explicit inter-hypothesis disagreement preserved for research audit."""

    pattern_id: str
    challenger_id: str
    target_id: str
    symbol: str
    date_iso: str
    severity: float
    explanation: str
    fwd_20d_net_pct: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(asdict(self))


@dataclass(slots=True)
class CompetitionPatternStats:
    """Counterfactual evidence showing whether an inter-hypothesis challenge predicts returns."""

    pattern_id: str
    description: str
    split_name: str
    horizon_days: int
    n_unchallenged: int
    unchallenged_mean_net_pct: float | None
    unchallenged_win_rate_pct: float | None
    n_challenged: int
    challenged_mean_net_pct: float | None
    challenged_win_rate_pct: float | None
    spread_unchallenged_minus_challenged_pct: float | None
    permutation_p_value: float | None

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(asdict(self))


@dataclass(slots=True)
class HypothesisEvidenceRecord:
    """Full formal research record for one hypothesis across splits & horizons."""

    spec: AlphaHypothesisSpec
    status: ResearchStatus
    decision_rationale: str
    statistical_tests_summary: str
    horizon_metrics: dict[str, dict[str, HorizonMetrics]] = field(default_factory=dict)
    portfolio_metrics: dict[str, PortfolioSimMetrics] = field(default_factory=dict)
    orthogonal_ic: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(
            {
                "spec": self.spec.to_dict(),
                "status": str(self.status),
                "decision_rationale": self.decision_rationale,
                "statistical_tests_summary": self.statistical_tests_summary,
                "horizon_metrics": {
                    sp: {h: m.to_dict() for h, m in hm.items()}
                    for sp, hm in self.horizon_metrics.items()
                },
                "portfolio_metrics": {k: v.to_dict() for k, v in self.portfolio_metrics.items()},
                "orthogonal_ic": self.orthogonal_ic,
            }
        )


@dataclass(slots=True)
class Phase37ResearchReport:
    """Top-level machine-readable artifact persisted by the Phase 3.7 research engine."""

    generated_at_utc: str
    research_cutoff_utc: str
    holdout_locked_out: bool
    dataset_sha256: str
    universe_count: int
    date_range: dict[str, str]
    splits: dict[str, dict[str, Any]]
    regime_distribution: dict[str, dict[str, int]]
    survivorship_bias_disclosure: str
    hypotheses: dict[str, HypothesisEvidenceRecord]
    factor_independence: dict[str, Any]
    competition_summary: dict[str, Any]
    status_counts: dict[str, int]
    output_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(
            {
                "generated_at_utc": self.generated_at_utc,
                "research_cutoff_utc": self.research_cutoff_utc,
                "holdout_locked_out": self.holdout_locked_out,
                "dataset_sha256": self.dataset_sha256,
                "universe_count": self.universe_count,
                "date_range": self.date_range,
                "splits": self.splits,
                "regime_distribution": self.regime_distribution,
                "survivorship_bias_disclosure": self.survivorship_bias_disclosure,
                "hypotheses": {k: v.to_dict() for k, v in self.hypotheses.items()},
                "factor_independence": self.factor_independence,
                "competition_summary": self.competition_summary,
                "status_counts": self.status_counts,
                "output_sha256": self.output_sha256,
            }
        )
