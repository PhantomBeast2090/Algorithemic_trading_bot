"""Agent 2: Research Agent — quantitative market structure & hypothesis generation."""

from __future__ import annotations

import statistics
from datetime import UTC, datetime

from agents.llm import LLMProvider, safe_llm_suggest
from agents.memory import MemoryAgent
from agents.schemas import (
    AgentPermission,
    AgentRole,
    MarketIntelligenceBrief,
    ResearchProposal,
    make_decision,
    require_permission,
)
from backend.marketdata.models import Candle, Interval
from strategies.portfolio.base import PortfolioStrategySpec
from strategies.portfolio.registry import (
    available_portfolio_strategies,
    get_portfolio_strategy_spec,
)
from strategies.registry import StrategySpec, available_strategies, get_strategy_spec

_NSE_ROUND_TRIP_FRICTION_BPS = 20.6


def _compute_universe_stats(candles_by_symbol: dict[str, list[Candle]]) -> dict[str, float]:
    bar_ranges_bps: list[float] = []
    efficiencies: list[float] = []
    autocorrs: list[float] = []

    for candles in candles_by_symbol.values():
        if len(candles) < 10:
            continue
        for c in candles:
            if c.close > 0:
                bar_ranges_bps.append((c.high - c.low) / c.close * 10_000.0)
        closes = [c.close for c in candles if c.close > 0]
        if len(closes) >= 10:
            net_move = abs(closes[-1] - closes[0])
            path = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
            if path > 0:
                efficiencies.append(net_move / path)
            rets = [
                (closes[i] - closes[i - 1]) / closes[i - 1]
                for i in range(1, len(closes))
                if closes[i - 1] > 0
            ]
            if len(rets) >= 6:
                r1 = rets[:-1]
                r2 = rets[1:]
                m1 = sum(r1) / len(r1)
                m2 = sum(r2) / len(r2)
                cov = sum((a - m1) * (b - m2) for a, b in zip(r1, r2, strict=True))
                v1 = sum((a - m1) ** 2 for a in r1)
                v2 = sum((b - m2) ** 2 for b in r2)
                if v1 > 0 and v2 > 0:
                    autocorrs.append(cov / ((v1 * v2) ** 0.5))

    return {
        "median_bar_range_bps": statistics.median(bar_ranges_bps) if bar_ranges_bps else 0.0,
        "friction_to_range_ratio": (
            _NSE_ROUND_TRIP_FRICTION_BPS / statistics.median(bar_ranges_bps)
            if bar_ranges_bps and statistics.median(bar_ranges_bps) > 0
            else 99.0
        ),
        "avg_efficiency_ratio": sum(efficiencies) / len(efficiencies) if efficiencies else 0.0,
        "lag1_autocorr": sum(autocorrs) / len(autocorrs) if autocorrs else 0.0,
    }


class ResearchAgent:
    """Analyzes empirical market statistics and proposes testable strategy hypotheses."""

    role = AgentRole.RESEARCH

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self._llm = llm

    def propose(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        interval: Interval,
        market_brief: MarketIntelligenceBrief,
        *,
        memory: MemoryAgent | None = None,
        max_proposals: int = 3,
        now: datetime | None = None,
    ) -> list[ResearchProposal]:
        require_permission(self.role, AgentPermission.PROPOSE_HYPOTHESIS)
        ts = now or datetime.now(UTC)
        stats = _compute_universe_stats(candles_by_symbol)
        candidates: list[ResearchProposal] = []

        failed_counts: dict[str, int] = {}
        if memory is not None:
            for h in memory.get_failed_hypotheses():
                failed_counts[h.strategy_name] = failed_counts.get(h.strategy_name, 0) + 1

        for name in available_strategies():
            spec: StrategySpec = get_strategy_spec(name)
            if market_brief.dominant_regime in spec.blocked_regimes:
                continue

            score = 0.5
            if market_brief.dominant_regime in spec.preferred_regimes:
                score += 0.3
            if interval in spec.recommended_intervals:
                score += 0.15
            if spec.family in market_brief.recommended_families:
                score += 0.2
            if (
                (stats["lag1_autocorr"] < -0.05 and spec.family == "mean_reversion")
                or (
                    stats["avg_efficiency_ratio"] >= 0.22
                    and spec.family in {"breakout", "trend"}
                )
            ):
                score += 0.15
            if stats["friction_to_range_ratio"] > 0.8 and name in {
                "momentum_scalper",
                "sma_crossover",
            }:
                score -= 0.45

            score -= 0.05 * min(4, failed_counts.get(name, 0))
            suggested_profile = (
                "conservative"
                if stats["friction_to_range_ratio"] > 0.7 or market_brief.volatility_spikes
                else "balanced"
            )
            rationale = (
                f"regime={market_brief.dominant_regime.value}, "
                f"bar_range={stats['median_bar_range_bps']:.1f}bps, "
                f"ER={stats['avg_efficiency_ratio']:.2f}, "
                f"autocorr={stats['lag1_autocorr']:+.2f}"
            )
            candidates.append(
                ResearchProposal(
                    strategy_name=name,
                    family=spec.family,
                    hypothesis=spec.hypothesis,
                    rationale=rationale,
                    suggested_profile=suggested_profile,
                    priority_score=round(score, 4),
                    supporting_stats=dict(stats),
                )
            )

        candidates.sort(key=lambda p: p.priority_score, reverse=True)
        selected = candidates[:max_proposals]

        llm_note = safe_llm_suggest(
            self._llm,
            system_prompt="Provide one concise quantitative research hypothesis review.",
            user_prompt=(
                f"interval={interval.value}, regime={market_brief.dominant_regime.value}, "
                f"stats={stats}, top={[p.strategy_name for p in selected]}"
            ),
            max_tokens=160,
        )
        if llm_note and selected:
            first = selected[0]
            selected[0] = ResearchProposal(
                strategy_name=first.strategy_name,
                family=first.family,
                hypothesis=first.hypothesis,
                rationale=f"{first.rationale} | note: {llm_note}",
                suggested_profile=first.suggested_profile,
                priority_score=first.priority_score,
                supporting_stats=first.supporting_stats,
            )

        if memory is not None:
            memory.record_decision(
                make_decision(
                    self.role,
                    "propose_research_candidates",
                    f"Proposed {len(selected)} strategy candidates for {interval.value}",
                    evidence={"stats": stats, "proposals": [p.to_dict() for p in selected]},
                    outcome="PROPOSED",
                    now=ts,
                )
            )
        return selected

    def propose_portfolio(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        market_brief: MarketIntelligenceBrief,
        *,
        memory: MemoryAgent | None = None,
        max_proposals: int = 3,
        now: datetime | None = None,
    ) -> list[ResearchProposal]:
        """Rank multi-asset daily portfolio strategies by empirical universe properties."""
        require_permission(self.role, AgentPermission.PROPOSE_HYPOTHESIS)
        ts = now or datetime.now(UTC)
        stats = _compute_universe_stats(candles_by_symbol)
        candidates: list[ResearchProposal] = []

        failed_counts: dict[str, int] = {}
        if memory is not None:
            for h in memory.get_failed_hypotheses():
                failed_counts[h.strategy_name] = failed_counts.get(h.strategy_name, 0) + 1

        for name in available_portfolio_strategies():
            spec: PortfolioStrategySpec = get_portfolio_strategy_spec(name)
            score = 0.65
            if market_brief.dominant_regime in spec.preferred_regimes:
                score += 0.25
            if (
                stats["avg_efficiency_ratio"] >= 0.15
                and spec.family in {"momentum", "multi_sleeve"}
            ):
                score += 0.15
            if market_brief.volatility_spikes and name == "regime_adaptive_portfolio":
                score += 0.10
            score -= 0.05 * min(4, failed_counts.get(name, 0))
            suggested_profile = "conservative" if market_brief.volatility_spikes else "balanced"
            rationale = (
                f"multi_asset_daily(N={len(candles_by_symbol)}), "
                f"regime={market_brief.dominant_regime.value}, "
                f"bar_range={stats['median_bar_range_bps']:.1f}bps, "
                f"ER={stats['avg_efficiency_ratio']:.2f}"
            )
            candidates.append(
                ResearchProposal(
                    strategy_name=name,
                    family=spec.family,
                    hypothesis=spec.hypothesis,
                    rationale=rationale,
                    suggested_profile=suggested_profile,
                    priority_score=round(score, 4),
                    supporting_stats=dict(stats),
                )
            )

        candidates.sort(key=lambda p: p.priority_score, reverse=True)
        selected = candidates[:max_proposals]

        if memory is not None:
            memory.record_decision(
                make_decision(
                    self.role,
                    "propose_portfolio_candidates",
                    f"Proposed {len(selected)} multi-asset portfolio strategies",
                    evidence={"stats": stats, "proposals": [p.to_dict() for p in selected]},
                    outcome="PROPOSED",
                    now=ts,
                )
            )
        return selected
