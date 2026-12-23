"""Persistent evolving ``MarketState`` specification for Phase 2+ intelligence loops.

Captures probabilistic regime estimates, benchmark conditions, volatility & change-point
metrics, market breadth, sector strength & rotation, cross-asset correlations, liquidity,
recent significant observations, unresolved hypotheses, and data-quality health.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

PROBABILITY_REGIMES: tuple[str, ...] = (
    "TRENDING_BULL",
    "HIGH_VOL_BULL",
    "SIDEWAYS_RANGE",
    "WEAKENING_TRANSITION",
    "RECOVERY_TRANSITION",
    "CONFIRMED_BEAR",
    "ABNORMAL",
)


def _finite(value: float, default: float = 0.0) -> float:
    return float(value) if math.isfinite(value) else default


@dataclass(slots=True)
class BenchmarkCondition:
    symbol: str = "^NSEI"
    last_price: float = 0.0
    ret_1d_pct: float = 0.0
    ret_5d_pct: float = 0.0
    ret_21d_pct: float = 0.0
    ret_126d_pct: float = 0.0
    dist_sma50_pct: float = 0.0
    dist_sma200_pct: float = 0.0
    trend_state: str = "NEUTRAL"  # STRONG_UP | UP | NEUTRAL | WEAK | DOWN

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "last_price": round(_finite(self.last_price), 4),
            "ret_1d_pct": round(_finite(self.ret_1d_pct), 4),
            "ret_5d_pct": round(_finite(self.ret_5d_pct), 4),
            "ret_21d_pct": round(_finite(self.ret_21d_pct), 4),
            "ret_126d_pct": round(_finite(self.ret_126d_pct), 4),
            "dist_sma50_pct": round(_finite(self.dist_sma50_pct), 4),
            "dist_sma200_pct": round(_finite(self.dist_sma200_pct), 4),
            "trend_state": self.trend_state,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BenchmarkCondition:
        return cls(
            symbol=str(raw.get("symbol", "^NSEI")),
            last_price=float(raw.get("last_price", 0.0) or 0.0),
            ret_1d_pct=float(raw.get("ret_1d_pct", 0.0) or 0.0),
            ret_5d_pct=float(raw.get("ret_5d_pct", 0.0) or 0.0),
            ret_21d_pct=float(raw.get("ret_21d_pct", 0.0) or 0.0),
            ret_126d_pct=float(raw.get("ret_126d_pct", 0.0) or 0.0),
            dist_sma50_pct=float(raw.get("dist_sma50_pct", 0.0) or 0.0),
            dist_sma200_pct=float(raw.get("dist_sma200_pct", 0.0) or 0.0),
            trend_state=str(raw.get("trend_state", "NEUTRAL")),
        )


@dataclass(slots=True)
class VolatilityState:
    vol_10d: float = 0.0
    vol_20d: float = 0.0
    vol_63d: float = 0.0
    vol_ratio_10_63: float = 1.0
    regime: str = "NORMAL"  # CONTRACTING | NORMAL | EXPANDING | SHOCK
    cusum_score: float = 0.0
    change_point_detected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "vol_10d": round(_finite(self.vol_10d), 6),
            "vol_20d": round(_finite(self.vol_20d), 6),
            "vol_63d": round(_finite(self.vol_63d), 6),
            "vol_ratio_10_63": round(_finite(self.vol_ratio_10_63, 1.0), 4),
            "regime": self.regime,
            "cusum_score": round(_finite(self.cusum_score), 4),
            "change_point_detected": bool(self.change_point_detected),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> VolatilityState:
        return cls(
            vol_10d=float(raw.get("vol_10d", 0.0) or 0.0),
            vol_20d=float(raw.get("vol_20d", 0.0) or 0.0),
            vol_63d=float(raw.get("vol_63d", 0.0) or 0.0),
            vol_ratio_10_63=float(raw.get("vol_ratio_10_63", 1.0) or 1.0),
            regime=str(raw.get("regime", "NORMAL")),
            cusum_score=float(raw.get("cusum_score", 0.0) or 0.0),
            change_point_detected=bool(raw.get("change_point_detected", False)),
        )


@dataclass(slots=True)
class BreadthCondition:
    advancers: int = 0
    decliners: int = 0
    unchanged: int = 0
    adv_dec_ratio: float = 1.0
    pct_above_sma50: float = 50.0
    pct_above_sma200: float = 50.0
    pct_positive_21d: float = 50.0
    breadth_state: str = "HEALTHY"  # THRUST | HEALTHY | NARROWING | DETERIORATING | WASHED_OUT
    breadth_delta_pct: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "advancers": self.advancers,
            "decliners": self.decliners,
            "unchanged": self.unchanged,
            "adv_dec_ratio": round(_finite(self.adv_dec_ratio, 1.0), 4),
            "pct_above_sma50": round(_finite(self.pct_above_sma50, 50.0), 2),
            "pct_above_sma200": round(_finite(self.pct_above_sma200, 50.0), 2),
            "pct_positive_21d": round(_finite(self.pct_positive_21d, 50.0), 2),
            "breadth_state": self.breadth_state,
            "breadth_delta_pct": round(_finite(self.breadth_delta_pct), 2),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BreadthCondition:
        return cls(
            advancers=int(raw.get("advancers", 0) or 0),
            decliners=int(raw.get("decliners", 0) or 0),
            unchanged=int(raw.get("unchanged", 0) or 0),
            adv_dec_ratio=float(raw.get("adv_dec_ratio", 1.0) or 1.0),
            pct_above_sma50=float(raw.get("pct_above_sma50", 50.0) or 50.0),
            pct_above_sma200=float(raw.get("pct_above_sma200", 50.0) or 50.0),
            pct_positive_21d=float(raw.get("pct_positive_21d", 50.0) or 50.0),
            breadth_state=str(raw.get("breadth_state", "HEALTHY")),
            breadth_delta_pct=float(raw.get("breadth_delta_pct", 0.0) or 0.0),
        )


@dataclass(slots=True)
class SectorMetrics:
    sector: str
    source_symbol: str
    ret_5d_pct: float
    ret_21d_pct: float
    rs_vs_benchmark_21d_pct: float
    breadth_pct: float
    rank: int
    prev_rank: int | None = None
    rank_change: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sector": self.sector,
            "source_symbol": self.source_symbol,
            "ret_5d_pct": round(_finite(self.ret_5d_pct), 4),
            "ret_21d_pct": round(_finite(self.ret_21d_pct), 4),
            "rs_vs_benchmark_21d_pct": round(_finite(self.rs_vs_benchmark_21d_pct), 4),
            "breadth_pct": round(_finite(self.breadth_pct), 2),
            "rank": self.rank,
            "prev_rank": self.prev_rank,
            "rank_change": self.rank_change,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SectorMetrics:
        return cls(
            sector=str(raw["sector"]),
            source_symbol=str(raw.get("source_symbol", "constituents")),
            ret_5d_pct=float(raw.get("ret_5d_pct", 0.0) or 0.0),
            ret_21d_pct=float(raw.get("ret_21d_pct", 0.0) or 0.0),
            rs_vs_benchmark_21d_pct=float(raw.get("rs_vs_benchmark_21d_pct", 0.0) or 0.0),
            breadth_pct=float(raw.get("breadth_pct", 0.0) or 0.0),
            rank=int(raw.get("rank", 0) or 0),
            prev_rank=int(raw["prev_rank"]) if raw.get("prev_rank") is not None else None,
            rank_change=int(raw.get("rank_change", 0) or 0),
        )


@dataclass(slots=True)
class CorrelationState:
    avg_pairwise_corr_20d: float = 0.0
    avg_pairwise_corr_63d: float = 0.0
    corr_delta: float = 0.0
    equity_gold_corr_20d: float = 0.0
    regime: str = "NORMAL"  # DISPERSED | NORMAL | ELEVATED | BREAKDOWN_SPIKE

    def to_dict(self) -> dict[str, Any]:
        return {
            "avg_pairwise_corr_20d": round(_finite(self.avg_pairwise_corr_20d), 4),
            "avg_pairwise_corr_63d": round(_finite(self.avg_pairwise_corr_63d), 4),
            "corr_delta": round(_finite(self.corr_delta), 4),
            "equity_gold_corr_20d": round(_finite(self.equity_gold_corr_20d), 4),
            "regime": self.regime,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CorrelationState:
        return cls(
            avg_pairwise_corr_20d=float(raw.get("avg_pairwise_corr_20d", 0.0) or 0.0),
            avg_pairwise_corr_63d=float(raw.get("avg_pairwise_corr_63d", 0.0) or 0.0),
            corr_delta=float(raw.get("corr_delta", 0.0) or 0.0),
            equity_gold_corr_20d=float(raw.get("equity_gold_corr_20d", 0.0) or 0.0),
            regime=str(raw.get("regime", "NORMAL")),
        )


@dataclass(slots=True)
class LiquidityState:
    volume_ratio_5_20: float = 1.0
    median_turnover_ratio: float = 1.0
    low_liquidity_fraction: float = 0.0
    state: str = "NORMAL"  # EXPANDING | NORMAL | THINNING | DETERIORATING

    def to_dict(self) -> dict[str, Any]:
        return {
            "volume_ratio_5_20": round(_finite(self.volume_ratio_5_20, 1.0), 4),
            "median_turnover_ratio": round(_finite(self.median_turnover_ratio, 1.0), 4),
            "low_liquidity_fraction": round(_finite(self.low_liquidity_fraction), 4),
            "state": self.state,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LiquidityState:
        return cls(
            volume_ratio_5_20=float(raw.get("volume_ratio_5_20", 1.0) or 1.0),
            median_turnover_ratio=float(raw.get("median_turnover_ratio", 1.0) or 1.0),
            low_liquidity_fraction=float(raw.get("low_liquidity_fraction", 0.0) or 0.0),
            state=str(raw.get("state", "NORMAL")),
        )


@dataclass(slots=True)
class MarketObservationNote:
    timestamp: str
    category: str
    summary: str
    confidence: float
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MarketObservationNote:
        return cls(
            timestamp=str(raw["timestamp"]),
            category=str(raw["category"]),
            summary=str(raw["summary"]),
            confidence=float(raw.get("confidence", 0.0) or 0.0),
            evidence=dict(raw.get("evidence", {})),
        )


@dataclass(slots=True)
class MarketHypothesis:
    hypothesis_id: str
    created_at: str
    updated_at: str
    statement: str
    supporting_evidence: list[str] = field(default_factory=list)
    invalidation_condition: str = ""
    confidence: float = 0.5
    status: str = "OPEN"  # OPEN | CONFIRMED | INVALIDATED

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MarketHypothesis:
        return cls(
            hypothesis_id=str(raw["hypothesis_id"]),
            created_at=str(raw["created_at"]),
            updated_at=str(raw["updated_at"]),
            statement=str(raw["statement"]),
            supporting_evidence=[str(x) for x in raw.get("supporting_evidence", [])],
            invalidation_condition=str(raw.get("invalidation_condition", "")),
            confidence=float(raw.get("confidence", 0.5) or 0.5),
            status=str(raw.get("status", "OPEN")),
        )


@dataclass(slots=True)
class DataQualitySummary:
    source: str = "unknown"
    health_status: str = "HEALTHY"  # HEALTHY | DEGRADED | OUTAGE
    fresh_ratio: float = 1.0
    confidence_penalty: float = 0.0
    stale_symbols: list[str] = field(default_factory=list)
    missing_symbols: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "health_status": self.health_status,
            "fresh_ratio": round(_finite(self.fresh_ratio), 4),
            "confidence_penalty": round(_finite(self.confidence_penalty), 4),
            "stale_symbols": list(self.stale_symbols),
            "missing_symbols": list(self.missing_symbols),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DataQualitySummary:
        return cls(
            source=str(raw.get("source", "unknown")),
            health_status=str(raw.get("health_status", "HEALTHY")),
            fresh_ratio=float(raw.get("fresh_ratio", 1.0) or 1.0),
            confidence_penalty=float(raw.get("confidence_penalty", 0.0) or 0.0),
            stale_symbols=[str(x) for x in raw.get("stale_symbols", [])],
            missing_symbols=[str(x) for x in raw.get("missing_symbols", [])],
        )


@dataclass(slots=True)
class MarketState:
    """Persistent evolving belief state maintained by the Market Intelligence Agent."""

    state_version: int = 1
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    market_open: bool = False
    primary_regime: str = "SIDEWAYS_RANGE"
    regime_probabilities: dict[str, float] = field(
        default_factory=lambda: {
            r: round(1.0 / len(PROBABILITY_REGIMES), 4) for r in PROBABILITY_REGIMES
        }
    )
    regime_confidence: float = 0.5
    regime_uncertainty: float = 0.5
    benchmark: BenchmarkCondition = field(default_factory=BenchmarkCondition)
    volatility: VolatilityState = field(default_factory=VolatilityState)
    breadth: BreadthCondition = field(default_factory=BreadthCondition)
    sectors: list[SectorMetrics] = field(default_factory=list)
    leading_sectors: list[str] = field(default_factory=list)
    lagging_sectors: list[str] = field(default_factory=list)
    rotation_detected: bool = False
    rotation_summary: str = ""
    correlation: CorrelationState = field(default_factory=CorrelationState)
    liquidity: LiquidityState = field(default_factory=LiquidityState)
    recent_observations: list[MarketObservationNote] = field(default_factory=list)
    unresolved_hypotheses: list[MarketHypothesis] = field(default_factory=list)
    data_quality: DataQualitySummary = field(default_factory=DataQualitySummary)
    regime_substate: str = "STANDARD"
    trend_persistence: float = 0.5
    sector_dispersion_pct: float = 0.0
    participation_healthy: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_version": self.state_version,
            "updated_at": self.updated_at.isoformat(),
            "market_open": self.market_open,
            "primary_regime": self.primary_regime,
            "regime_substate": self.regime_substate,
            "trend_persistence": round(_finite(self.trend_persistence, 0.5), 4),
            "sector_dispersion_pct": round(_finite(self.sector_dispersion_pct, 0.0), 4),
            "participation_healthy": bool(self.participation_healthy),
            "regime_probabilities": {
                k: round(_finite(v), 6) for k, v in self.regime_probabilities.items()
            },
            "regime_confidence": round(_finite(self.regime_confidence), 4),
            "regime_uncertainty": round(_finite(self.regime_uncertainty), 4),
            "benchmark": self.benchmark.to_dict(),
            "volatility": self.volatility.to_dict(),
            "breadth": self.breadth.to_dict(),
            "sectors": [s.to_dict() for s in self.sectors],
            "leading_sectors": list(self.leading_sectors),
            "lagging_sectors": list(self.lagging_sectors),
            "rotation_detected": self.rotation_detected,
            "rotation_summary": self.rotation_summary,
            "correlation": self.correlation.to_dict(),
            "liquidity": self.liquidity.to_dict(),
            "recent_observations": [o.to_dict() for o in self.recent_observations[-20:]],
            "unresolved_hypotheses": [h.to_dict() for h in self.unresolved_hypotheses],
            "data_quality": self.data_quality.to_dict(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MarketState:
        return cls(
            state_version=int(raw.get("state_version", 1) or 1),
            updated_at=datetime.fromisoformat(str(raw["updated_at"])),
            market_open=bool(raw.get("market_open", False)),
            primary_regime=str(raw.get("primary_regime", "SIDEWAYS_RANGE")),
            regime_probabilities={
                str(k): float(v) for k, v in dict(raw.get("regime_probabilities", {})).items()
            },
            regime_confidence=float(raw.get("regime_confidence", 0.5) or 0.5),
            regime_uncertainty=float(raw.get("regime_uncertainty", 0.5) or 0.5),
            benchmark=BenchmarkCondition.from_dict(dict(raw.get("benchmark", {}))),
            volatility=VolatilityState.from_dict(dict(raw.get("volatility", {}))),
            breadth=BreadthCondition.from_dict(dict(raw.get("breadth", {}))),
            sectors=[
                SectorMetrics.from_dict(s) for s in raw.get("sectors", []) if isinstance(s, dict)
            ],
            leading_sectors=[str(s) for s in raw.get("leading_sectors", [])],
            lagging_sectors=[str(s) for s in raw.get("lagging_sectors", [])],
            rotation_detected=bool(raw.get("rotation_detected", False)),
            rotation_summary=str(raw.get("rotation_summary", "")),
            correlation=CorrelationState.from_dict(dict(raw.get("correlation", {}))),
            liquidity=LiquidityState.from_dict(dict(raw.get("liquidity", {}))),
            recent_observations=[
                MarketObservationNote.from_dict(o)
                for o in raw.get("recent_observations", [])
                if isinstance(o, dict)
            ],
            unresolved_hypotheses=[
                MarketHypothesis.from_dict(h)
                for h in raw.get("unresolved_hypotheses", [])
                if isinstance(h, dict)
            ],
            data_quality=DataQualitySummary.from_dict(dict(raw.get("data_quality", {}))),
            regime_substate=str(raw.get("regime_substate", "STANDARD")),
            trend_persistence=float(raw.get("trend_persistence", 0.5) or 0.5),
            sector_dispersion_pct=float(raw.get("sector_dispersion_pct", 0.0) or 0.0),
            participation_healthy=bool(raw.get("participation_healthy", True)),
        )
