"""Agent 6: Repair Agent — hypothesis-driven candidate version generator.

Interprets structured diagnostic vulnerabilities, generates bounded schema-valid
parameter mutations as new ``EXPERIMENTAL`` versions in ``PromotionRegistry``,
and checks ``MemoryAgent`` so failed or previously evaluated parameterizations
are never repeated. This agent NEVER modifies deployed/approved strategies directly.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from agents.llm import LLMProvider, safe_llm_suggest
from agents.memory import MemoryAgent
from agents.promotion import PromotionRegistry
from agents.schemas import (
    AgentPermission,
    AgentRole,
    EvaluationReport,
    ParameterValidationError,
    PortfolioEvaluationReport,
    RepairCandidate,
    hypothesis_fingerprint,
    make_decision,
    require_permission,
    validate_candidate_parameters,
    validate_portfolio_parameters,
)
from strategies.portfolio.registry import is_portfolio_strategy


def _candidate_mutations(
    strategy_name: str,
    params: dict[str, Any],
    vuln_codes: set[str],
) -> list[tuple[str, str, tuple[str, ...], dict[str, Any]]]:
    """Return ordered ``(hypothesis, rationale, target_vulns, new_params)`` mutations."""
    out: list[tuple[str, str, tuple[str, ...], dict[str, Any]]] = []
    p = dict(params)

    if strategy_name == "donchian_breakout":
        if "FRICTION_BLEED" in vuln_codes or "NEGATIVE_GROSS_EDGE" in vuln_codes:
            p1 = dict(p)
            p1["entry_period"] = min(60, int(p.get("entry_period", 20)) + 10)
            p1["exit_period"] = min(p1["entry_period"] - 2, int(p.get("exit_period", 10)) + 5)
            out.append(
                (
                    "Extend Donchian breakout horizon to target trend legs exceeding friction.",
                    "Response to friction bleed / weak gross edge.",
                    ("FRICTION_BLEED", "NEGATIVE_GROSS_EDGE"),
                    p1,
                )
            )
        if "REGIME_WHIPSAW" in vuln_codes or "LOW_WALKFORWARD_STABILITY" in vuln_codes:
            p2 = dict(p)
            p2["min_adx"] = max(20.0, float(p.get("min_adx", 0.0)) + 10.0)
            out.append(
                (
                    "Add ADX trend-strength confirmation to filter choppy breakout traps.",
                    "Response to ranging whipsaw / low walk-forward stability.",
                    ("REGIME_WHIPSAW", "LOW_WALKFORWARD_STABILITY"),
                    p2,
                )
            )
        if "ZERO_SIGNALS" in vuln_codes or "INSUFFICIENT_SAMPLE" in vuln_codes:
            p3 = dict(p)
            p3["entry_period"] = max(8, int(p.get("entry_period", 20)) - 6)
            exit_base = int(p.get("exit_period", 10)) - 3
            p3["exit_period"] = max(4, min(p3["entry_period"] - 2, exit_base))
            p3["min_adx"] = 0.0
            out.append(
                (
                    "Shorten channel lookback and relax ADX floor to capture breakouts.",
                    "Response to sparse/zero breakout signals.",
                    ("ZERO_SIGNALS", "INSUFFICIENT_SAMPLE"),
                    p3,
                )
            )

    elif strategy_name == "ema_trend_following":
        if "FRICTION_BLEED" in vuln_codes or "TIGHT_STOP_OUTS" in vuln_codes:
            p1 = dict(p)
            p1["fast"] = min(30, int(p.get("fast", 12)) + 4)
            p1["slow"] = max(p1["fast"] + 8, min(90, int(p.get("slow", 36)) + 12))
            out.append(
                (
                    "Slow down fast/slow EMAs to reduce churn and stay in sustained trends.",
                    "Response to high turnover / friction bleed.",
                    ("FRICTION_BLEED", "TIGHT_STOP_OUTS"),
                    p1,
                )
            )
        if "REGIME_WHIPSAW" in vuln_codes or "NEGATIVE_GROSS_EDGE" in vuln_codes:
            p2 = dict(p)
            p2["min_adx"] = min(35.0, float(p.get("min_adx", 20.0)) + 5.0)
            p2["require_slope"] = True
            out.append(
                (
                    "Tighten ADX and slow-EMA slope confirmation to cut counter-trend entries.",
                    "Response to whipsaw losses.",
                    ("REGIME_WHIPSAW", "NEGATIVE_GROSS_EDGE"),
                    p2,
                )
            )
        if "ZERO_SIGNALS" in vuln_codes or "INSUFFICIENT_SAMPLE" in vuln_codes:
            p3 = dict(p)
            p3["min_adx"] = max(10.0, float(p.get("min_adx", 20.0)) - 8.0)
            p3["require_slope"] = False
            out.append(
                (
                    "Relax ADX gate while retaining directional DI dominance for more trends.",
                    "Response to low signal sample size.",
                    ("ZERO_SIGNALS", "INSUFFICIENT_SAMPLE"),
                    p3,
                )
            )

    elif strategy_name == "rsi_mean_reversion":
        if "ZERO_SIGNALS" in vuln_codes or "INSUFFICIENT_SAMPLE" in vuln_codes:
            p1 = dict(p)
            p1["oversold"] = min(40.0, float(p.get("oversold", 32.0)) + 5.0)
            p1["trend_ema_period"] = max(20, int(p.get("trend_ema_period", 50)) - 20)
            p1["require_uptick"] = False
            out.append(
                (
                    "Widen oversold zone and shorten macro EMA filter for reachable pullbacks.",
                    "Balanced RSI thresholds rarely trigger in shallow pullbacks.",
                    ("ZERO_SIGNALS", "INSUFFICIENT_SAMPLE"),
                    p1,
                )
            )
        if "NEGATIVE_GROSS_EDGE" in vuln_codes or "FRICTION_BLEED" in vuln_codes:
            p2 = dict(p)
            p2["exit_rsi"] = min(70.0, float(p.get("exit_rsi", 55.0)) + 5.0)
            p2["oversold"] = max(20.0, float(p.get("oversold", 32.0)) - 4.0)
            out.append(
                (
                    "Demand deeper pullback and hold longer to mean reversion target.",
                    "Improve per-trade gross edge relative to round-trip costs.",
                    ("NEGATIVE_GROSS_EDGE", "FRICTION_BLEED"),
                    p2,
                )
            )

    elif strategy_name == "volume_volatility_breakout":
        if "FRICTION_BLEED" in vuln_codes or "NEGATIVE_GROSS_EDGE" in vuln_codes:
            p1 = dict(p)
            p1["volume_multiple"] = min(3.0, float(p.get("volume_multiple", 1.5)) + 0.3)
            p1["range_atr_multiple"] = min(2.5, float(p.get("range_atr_multiple", 1.2)) + 0.3)
            p1["exit_ema_period"] = min(20, int(p.get("exit_ema_period", 10)) + 4)
            out.append(
                (
                    "Require stronger volume/range thrust and longer exit EMA for expansion legs.",
                    "Filter marginal breakouts that fail to clear friction.",
                    ("FRICTION_BLEED", "NEGATIVE_GROSS_EDGE"),
                    p1,
                )
            )
        if "ZERO_SIGNALS" in vuln_codes or "INSUFFICIENT_SAMPLE" in vuln_codes:
            p2 = dict(p)
            p2["volume_multiple"] = max(1.1, float(p.get("volume_multiple", 1.5)) - 0.25)
            p2["range_atr_multiple"] = max(0.8, float(p.get("range_atr_multiple", 1.2)) - 0.2)
            out.append(
                (
                    "Lower expansion thresholds slightly to increase statistical sample.",
                    "Strict expansion gate triggered too infrequently.",
                    ("ZERO_SIGNALS", "INSUFFICIENT_SAMPLE"),
                    p2,
                )
            )

    elif strategy_name in {"sma_crossover", "momentum_scalper"}:
        p1 = dict(p)
        p1["fast"] = min(20, int(p.get("fast", 5)) + 4)
        p1["slow"] = max(p1["fast"] + 8, min(90, int(p.get("slow", 20)) + 20))
        if strategy_name == "momentum_scalper":
            p1["min_atr_pct"] = min(1.0, float(p.get("min_atr_pct", 0.0)) + 0.15)
        out.append(
            (
                "Lengthen MA horizon and add volatility floor to escape high-churn fee drag.",
                "Short-horizon crossovers bleed out to 20.6 bps NSE friction.",
                ("FRICTION_BLEED", "REGIME_WHIPSAW", "NEGATIVE_GROSS_EDGE"),
                p1,
            )
        )

    elif strategy_name == "opening_range_breakout":
        p1 = dict(p)
        p1["opening_candles"] = min(6, int(p.get("opening_candles", 3)) + 1)
        p1["breakout_buffer_pct"] = min(0.5, float(p.get("breakout_buffer_pct", 0.0)) + 0.15)
        out.append(
            (
                "Add breakout buffer above wider opening range to reject false opening spikes.",
                "Response to false ORB breakouts / early stop-outs.",
                ("NEGATIVE_GROSS_EDGE", "TIGHT_STOP_OUTS"),
                p1,
            )
        )

    elif strategy_name == "vwap_mean_reversion":
        p1 = dict(p)
        p1["deviation_pct"] = min(2.0, float(p.get("deviation_pct", 0.5)) + 0.35)
        p1["rsi_floor"] = min(45.0, float(p.get("rsi_floor", 30.0)) + 5.0)
        out.append(
            (
                "Demand larger VWAP discount so reversion profit covers transaction costs.",
                "Small VWAP deviations fail to cover friction and asymmetric stop losses.",
                ("NEGATIVE_GROSS_EDGE", "FRICTION_BLEED"),
                p1,
            )
        )

    # Portfolio-level alpha mutations (Step 4.4)
    elif strategy_name == "vol_scaled_momentum":
        if "EXCESSIVE_DRAWDOWN" in vuln_codes or "LOW_WALKFORWARD_STABILITY" in vuln_codes:
            p1 = dict(p)
            gw = float(p.get("gold_base_weight", 0.35))
            cvt = float(p.get("crash_vol_threshold", 0.28))
            p1["gold_base_weight"] = min(0.55, round(gw + 0.10, 2))
            p1["crash_vol_threshold"] = max(0.22, round(cvt - 0.03, 2))
            out.append(
                (
                    "Increase Gold risk-parity floor and lower crash-vol trigger "
                    "to curb bear drawdowns.",
                    "Response to drawdown / walk-forward dispersion.",
                    ("EXCESSIVE_DRAWDOWN", "LOW_WALKFORWARD_STABILITY"),
                    p1,
                )
            )
        if "FRICTION_BLEED" in vuln_codes or "BENCHMARK_UNDERPERFORMANCE" in vuln_codes:
            p2 = dict(p)
            top_n = int(p.get("top_n", 8))
            p2["exit_rank"] = min(36, max(top_n + 4, int(p.get("exit_rank", 20)) + 4))
            p2["rebalance_days"] = min(35, int(p.get("rebalance_days", 21)) + 4)
            out.append(
                (
                    "Widen rank-exit hysteresis and lengthen rebalance cadence "
                    "to cut CNC turnover drag.",
                    "Response to transaction friction / lag.",
                    ("FRICTION_BLEED", "BENCHMARK_UNDERPERFORMANCE"),
                    p2,
                )
            )
        if "INSUFFICIENT_SAMPLE" in vuln_codes or "ZERO_SIGNALS" in vuln_codes:
            p3 = dict(p)
            p3["top_n"] = min(14, int(p.get("top_n", 8)) + 2)
            p3["exit_rank"] = max(p3["top_n"] + 4, int(p.get("exit_rank", 20)) + 2)
            out.append(
                (
                    "Expand top-N equity slots to raise diversification "
                    "and statistical sample size.",
                    "Response to low closed-trade count.",
                    ("INSUFFICIENT_SAMPLE", "ZERO_SIGNALS"),
                    p3,
                )
            )

    elif strategy_name == "portfolio_breakout":
        if "EXCESSIVE_DRAWDOWN" in vuln_codes or "FRICTION_BLEED" in vuln_codes:
            p1 = dict(p)
            gw = float(p.get("gold_base_weight", 0.40))
            p1["gold_base_weight"] = min(0.55, round(gw + 0.08, 2))
            p1["exit_low_period"] = min(45, int(p.get("exit_low_period", 30)) + 5)
            out.append(
                (
                    "Raise Gold defense floor and give winners wider trailing 35d channel room.",
                    "Response to breakout whipsaw / drawdown.",
                    ("EXCESSIVE_DRAWDOWN", "FRICTION_BLEED"),
                    p1,
                )
            )
        if "INSUFFICIENT_SAMPLE" in vuln_codes or "ZERO_SIGNALS" in vuln_codes:
            p2 = dict(p)
            p2["top_n"] = min(12, int(p.get("top_n", 6)) + 2)
            p2["entry_high_period"] = max(25, int(p.get("entry_high_period", 50)) - 10)
            out.append(
                (
                    "Lower breakout lookback slightly and add equity slots "
                    "for more sample coverage.",
                    "Response to sparse breakout count.",
                    ("INSUFFICIENT_SAMPLE", "ZERO_SIGNALS"),
                    p2,
                )
            )

    elif strategy_name == "regime_adaptive_portfolio":
        if "EXCESSIVE_DRAWDOWN" in vuln_codes or "LOW_WALKFORWARD_STABILITY" in vuln_codes:
            p1 = dict(p)
            msw = float(p.get("momentum_sleeve_weight", 0.75))
            gw = float(p.get("gold_base_weight", 0.40))
            p1["momentum_sleeve_weight"] = min(0.90, round(msw + 0.10, 2))
            p1["gold_base_weight"] = min(0.55, round(gw + 0.05, 2))
            out.append(
                (
                    "Tilt regime allocator toward lower-churn Momentum core "
                    "and raise Gold defense floor.",
                    "Response to drawdown / regime instability.",
                    ("EXCESSIVE_DRAWDOWN", "LOW_WALKFORWARD_STABILITY"),
                    p1,
                )
            )
        if "BENCHMARK_UNDERPERFORMANCE" in vuln_codes:
            p2 = dict(p)
            gw = float(p.get("gold_base_weight", 0.40))
            p2["gold_base_weight"] = max(0.20, round(gw - 0.10, 2))
            out.append(
                (
                    "Reduce Gold base weight in bull markets to capture higher equity alpha beta.",
                    "Response to bull-market benchmark lag.",
                    ("BENCHMARK_UNDERPERFORMANCE",),
                    p2,
                )
            )

    # Always provide a safe conservative fallback mutation if needed.
    if not out:
        p_fallback = dict(p)
        if "min_adx" in p_fallback:
            p_fallback["min_adx"] = min(35.0, float(p_fallback["min_adx"]) + 5.0)
            out.append(
                (
                    "Tighten ADX selectivity filter cleanly within schema bounds.",
                    "General drawdown/stability improvement hypothesis.",
                    tuple(sorted(vuln_codes) or ("GENERAL",)),
                    p_fallback,
                )
            )
    return out


class RepairAgent:
    """Proposes bounded, deduplicated EXPERIMENTAL candidate versions from diagnostics."""

    role = AgentRole.REPAIR

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self._llm = llm

    def propose_repairs(
        self,
        evaluation: EvaluationReport | PortfolioEvaluationReport,
        *,
        memory: MemoryAgent,
        promotion_registry: PromotionRegistry,
        max_candidates: int = 2,
        now: datetime | None = None,
    ) -> list[RepairCandidate]:
        require_permission(self.role, AgentPermission.PROPOSE_VERSION)
        ts = now or datetime.now(UTC)
        vuln_codes = {v.code for v in evaluation.vulnerabilities}
        raw_mutations = _candidate_mutations(
            evaluation.strategy_name, evaluation.parameters, vuln_codes
        )

        # Track versions already created in this call so next_experimental_version increments.
        candidates: list[RepairCandidate] = []
        base_fp = hypothesis_fingerprint(evaluation.strategy_name, evaluation.parameters)
        is_port = is_portfolio_strategy(evaluation.strategy_name)

        for hypothesis, rationale, targets, cand_params in raw_mutations:
            if len(candidates) >= max_candidates:
                break
            try:
                cleaned = (
                    validate_portfolio_parameters(evaluation.strategy_name, cand_params)
                    if is_port
                    else validate_candidate_parameters(evaluation.strategy_name, cand_params)
                )
            except ParameterValidationError:
                continue

            fp = hypothesis_fingerprint(evaluation.strategy_name, cleaned)
            if fp == base_fp or memory.was_hypothesis_tried(evaluation.strategy_name, cleaned):
                continue

            llm_hint = safe_llm_suggest(
                self._llm,
                system_prompt="Refine this quantitative repair hypothesis in 1 sentence.",
                user_prompt=(
                    f"strategy={evaluation.strategy_name}, vulns={sorted(vuln_codes)}, "
                    f"hypothesis={hypothesis}, params={cleaned}"
                ),
                max_tokens=100,
            )
            eff_rationale = f"{rationale} ({llm_hint})" if llm_hint else rationale

            new_ver = promotion_registry.next_experimental_version(
                evaluation.strategy_name, evaluation.strategy_version
            )
            promotion_registry.register_experimental(
                strategy_name=evaluation.strategy_name,
                version=new_ver,
                parameters=cleaned,
                base_version=evaluation.strategy_version,
                hypothesis=hypothesis,
                actor=self.role.value,
            )
            memory.record_hypothesis(
                strategy_name=evaluation.strategy_name,
                base_version=evaluation.strategy_version,
                candidate_version=new_ver,
                hypothesis=hypothesis,
                parameters=cleaned,
                status="PROPOSED",
                reason=eff_rationale,
                fingerprint=fp,
            )
            candidates.append(
                RepairCandidate(
                    strategy_name=evaluation.strategy_name,
                    base_version=evaluation.strategy_version,
                    candidate_version=new_ver,
                    hypothesis=hypothesis,
                    rationale=eff_rationale,
                    target_vulnerabilities=targets,
                    parameters=cleaned,
                    fingerprint=fp,
                )
            )

        memory.record_decision(
            make_decision(
                self.role,
                "propose_repair_candidates",
                (
                    f"Generated {len(candidates)} EXPERIMENTAL versions for "
                    f"{evaluation.strategy_name} v{evaluation.strategy_version}"
                ),
                evidence={
                    "vulnerabilities": sorted(vuln_codes),
                    "versions": [c.candidate_version for c in candidates],
                },
                outcome=f"GENERATED_{len(candidates)}",
                now=ts,
            )
        )
        return candidates
