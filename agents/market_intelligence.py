"""Agent 3: Market Intelligence Agent.

Evaluates market regimes, volatility spikes, regime transitions, and abnormal
market conditions deterministically via ``MarketRegimeClassifier``, optionally
attaching lightweight LLM commentary without affecting classifications.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

from agents.llm import LLMProvider, safe_llm_suggest
from agents.memory import MemoryAgent
from agents.schemas import (
    AgentPermission,
    AgentRole,
    MarketIntelligenceBrief,
    make_decision,
    require_permission,
)
from backend.marketdata.models import Candle, Interval
from strategies.regime import MarketRegime, MarketRegimeClassifier, MarketRegimeSnapshot

_FAMILY_BY_REGIME: dict[MarketRegime, list[str]] = {
    MarketRegime.TRENDING_UP: ["breakout", "trend"],
    MarketRegime.HIGH_VOLATILITY: ["breakout", "trend"],
    MarketRegime.SIDEWAYS: ["mean_reversion"],
    MarketRegime.LOW_VOLATILITY: ["mean_reversion", "breakout"],
    MarketRegime.TRENDING_DOWN: ["NO_TRADE"],
    MarketRegime.ABNORMAL: ["NO_TRADE"],
}


class MarketIntelligenceAgent:
    """Classifies universe market conditions and detects regime/volatility shifts."""

    role = AgentRole.MARKET_INTELLIGENCE

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self._llm = llm

    def analyze(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        interval: Interval,
        *,
        memory: MemoryAgent | None = None,
        now: datetime | None = None,
    ) -> MarketIntelligenceBrief:
        require_permission(self.role, AgentPermission.CLASSIFY_REGIME)
        ts = now or datetime.now(UTC)
        per_symbol: dict[str, MarketRegimeSnapshot] = {}
        regime_shifts: dict[str, str] = {}
        volatility_spikes: list[str] = []
        abnormal_symbols: list[str] = []
        counts: Counter[str] = Counter()

        for sym, candles in sorted(candles_by_symbol.items()):
            if not candles:
                continue
            clf = MarketRegimeClassifier()
            snaps: list[MarketRegimeSnapshot] = []
            for c in candles:
                snap = clf.update(c)
                if snap is not None:
                    snaps.append(snap)
            if not snaps:
                continue
            latest = snaps[-1]
            per_symbol[sym] = latest
            counts[latest.primary_regime.value] += 1

            # Compare middle-slice regime against latest regime to spot transitions.
            if len(snaps) >= 6:
                mid_snap = snaps[max(0, len(snaps) - max(3, len(snaps) // 3))]
                if mid_snap.primary_regime is not latest.primary_regime:
                    regime_shifts[sym] = (
                        f"{mid_snap.primary_regime.value}->{latest.primary_regime.value}"
                    )
            if latest.vol_ratio >= 1.5:
                volatility_spikes.append(sym)
            if latest.primary_regime is MarketRegime.ABNORMAL:
                abnormal_symbols.append(sym)

        total = len(per_symbol)
        if counts:
            top_name = counts.most_common(1)[0][0]
            dominant = MarketRegime(top_name)
        else:
            dominant = MarketRegime.ABNORMAL

        non_tradable = sum(
            counts.get(r.value, 0)
            for r in (MarketRegime.ABNORMAL, MarketRegime.TRENDING_DOWN)
        )
        tradable_fraction = (total - non_tradable) / total if total > 0 else 0.0
        recommended = list(_FAMILY_BY_REGIME.get(dominant, ["NO_TRADE"]))
        if tradable_fraction < 0.35 and "NO_TRADE" not in recommended:
            recommended = ["NO_TRADE"]

        commentary = (
            safe_llm_suggest(
                self._llm,
                system_prompt="Summarize NSE regime telemetry concisely in 2 sentences.",
                user_prompt=(
                    f"interval={interval.value}, dominant={dominant.value}, "
                    f"counts={dict(counts)}, spikes={volatility_spikes}, "
                    f"abnormal={abnormal_symbols}, shifts={regime_shifts}"
                ),
                max_tokens=160,
            )
            or ""
        )

        brief = MarketIntelligenceBrief(
            timestamp=ts,
            interval=interval,
            dominant_regime=dominant,
            regime_counts=dict(counts),
            per_symbol=per_symbol,
            regime_shifts=regime_shifts,
            volatility_spikes=volatility_spikes,
            abnormal_symbols=abnormal_symbols,
            tradable_fraction=tradable_fraction,
            recommended_families=recommended,
            commentary=commentary,
        )

        if memory is not None:
            memory.record_decision(
                make_decision(
                    self.role,
                    "classify_market_regime",
                    f"Dominant={dominant.value}, tradable={tradable_fraction:.0%}, "
                    f"spikes={len(volatility_spikes)}, abnormal={len(abnormal_symbols)}",
                    evidence=brief.to_dict(),
                    outcome=dominant.value,
                    now=ts,
                )
            )
        return brief
