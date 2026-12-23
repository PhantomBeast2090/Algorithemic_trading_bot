"""Loop D: Strategy Intelligence Agent & Multi-Strategy Competition Framework.

Evaluates each researched candidate across five independent strategy hypotheses,
facilitates cross-strategy challenges and evidence requests, enforces Upstox
delivery cost-adjusted expected-value & risk gating, persists 25-field
``TradeDecisionRecord`` objects strictly in shadow mode (zero live orders), and
reassesses or withdraws hypotheses when incoming MarketState events invalidate them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agents._quant_helpers import estimate_delivery_round_trip_cost
from agents.calibration import FrozenProbabilityCalibrator
from agents.contracts import DecisionAction, EventEnvelope, TradeDecisionRecord
from agents.market_state import MarketState
from agents.opportunity_contracts import (
    ChallengePolicyDecision,
    OpportunityCandidate,
    PredictorProtocol,
    ProposalStance,
    ShadowLifecycleStage,
    ShadowOutcomeRecord,
    ShadowOutcomeStatus,
    StockResearchDossier,
    StrategyChallenge,
    StrategyCompetitionResult,
    StrategyHypothesisProposal,
)
from agents.structural_policy import (
    ChallengePolicyAction,
    ChallengePolicyConfig,
    EntryTimingConfig,
    RegimePolicyConfig,
    StructuralPolicyConfig,
)
from backend.marketdata.hub import MarketObservationBundle
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from database.store import SQLiteKnowledgeStore
from risk.manager import RiskManager
from strategies.portfolio.base import resolve_upstox_token


def _expected_gross_ev_pct(
    win_probability: float, target_return_pct: float, risk_pct: float
) -> float:
    """Probability-weighted expected gross return: p * target - (1 - p) * stop."""
    p = max(0.0, min(1.0, float(win_probability)))
    return p * float(target_return_pct) - (1.0 - p) * float(risk_pct)


def _regime_substate_multiplier(
    strategy_name: str,
    market_state: MarketState | None,
    regime_cfg: RegimePolicyConfig,
) -> float:
    if not regime_cfg.enabled or market_state is None:
        return 1.0
    sub = getattr(market_state, "regime_substate", "STANDARD")
    table: dict[str, dict[str, float]] = {
        "HEALTHY_DIRECTIONAL_BULL": {
            "momentum_continuation": 1.00,
            "breakout": 1.00,
            "relative_strength": 1.00,
            "vol_adjusted_trend": 1.00,
            "mean_reversion": 0.90,
        },
        "CHOPPY_BULL": {
            "momentum_continuation": 0.55,
            "breakout": 0.65,
            "relative_strength": 0.85,
            "vol_adjusted_trend": 0.75,
            "mean_reversion": 1.10,
        },
        "ROTATIONAL_MARKET": {
            "momentum_continuation": 0.65,
            "breakout": 0.80,
            "relative_strength": 1.05,
            "vol_adjusted_trend": 0.80,
            "mean_reversion": 0.90,
        },
        "NARROW_PARTICIPATION_RALLY": {
            "momentum_continuation": 0.50,
            "breakout": 0.55,
            "relative_strength": 0.70,
            "vol_adjusted_trend": 0.65,
            "mean_reversion": 0.85,
        },
        "WEAKENING_BULL": {
            "momentum_continuation": 0.45,
            "breakout": 0.50,
            "relative_strength": 0.65,
            "vol_adjusted_trend": 0.60,
            "mean_reversion": 0.85,
        },
        "VOLATILITY_DRIVEN_RECOVERY": {
            "momentum_continuation": 0.65,
            "breakout": 0.80,
            "relative_strength": 0.90,
            "vol_adjusted_trend": 0.70,
            "mean_reversion": 1.15,
        },
        "CONFIRMED_BEAR": {
            "momentum_continuation": 0.25,
            "breakout": 0.25,
            "relative_strength": 0.40,
            "vol_adjusted_trend": 0.30,
            "mean_reversion": 0.80,
        },
    }
    return float(table.get(sub, {}).get(strategy_name, 1.0))


def _check_entry_timing(
    strategy_name: str,
    dossier: StockResearchDossier,
    entry_cfg: EntryTimingConfig,
) -> tuple[ProposalStance | None, str]:
    """Evaluate causal entry-timing geometry before committing trend/RS capital."""
    if not entry_cfg.enabled or strategy_name not in {
        "momentum_continuation",
        "relative_strength",
    }:
        return None, ""

    atr_pct = max(dossier.atr_14_pct, 0.25)
    ext20 = (
        dossier.extension_atr_sma20
        if dossier.extension_atr_sma20 != 0.0
        else dossier.dist_sma20_pct / atr_pct
    )
    ext50 = (
        dossier.extension_atr_sma50
        if dossier.extension_atr_sma50 != 0.0
        else dossier.dist_sma50_pct / atr_pct
    )
    pb20 = dossier.pullback_from_20d_high_pct
    rng5 = dossier.consolidation_range_5d_atr
    hold_action = (
        ProposalStance.WAIT if entry_cfg.emit_wait_when_extended else ProposalStance.REJECT
    )

    if ext20 < entry_cfg.min_ext_atr_sma20:
        return (
            ProposalStance.REJECT,
            f"entry_timing_broken_sma20:ext20={ext20:.2f}<{entry_cfg.min_ext_atr_sma20:.2f}",
        )

    mode = entry_cfg.mode
    if mode == "controlled_retracement":
        if (
            entry_cfg.require_volume_near_resistance
            and dossier.dist_to_resistance_pct <= entry_cfg.min_resistance_headroom_pct
            and not dossier.volume_confirmed
        ):
            return hold_action, "entry_timing_wait_resistance_volume"
        if ext20 > entry_cfg.max_ext_atr_sma20 or ext50 > entry_cfg.max_ext_atr_sma50:
            return (
                hold_action,
                f"entry_timing_wait_atr_extension:ext20={ext20:.2f},ext50={ext50:.2f}",
            )
        vol_breakout_ok = (
            dossier.dist_to_resistance_pct <= 1.2
            and dossier.volume_confirmed
            and dossier.volume_ratio_5_20 >= 1.15
        )
        if pb20 > entry_cfg.max_pb_from_20d_high_pct and not vol_breakout_ok:
            return hold_action, f"entry_timing_wait_retracement:pb20={pb20:+.2f}%"
        if pb20 < entry_cfg.min_pb_from_20d_high_pct:
            return hold_action, f"entry_timing_deep_pullback:pb20={pb20:+.2f}%"
    elif mode == "consolidation_tight":
        if rng5 > 3.0 or dossier.dist_to_resistance_pct <= 1.0:
            return hold_action, f"entry_timing_wide_range:rng5={rng5:.2f}"
    elif mode == "breakout_retest":
        pb_band = (
            entry_cfg.min_pb_from_20d_high_pct <= pb20 <= entry_cfg.max_pb_from_20d_high_pct
            and dossier.volume_confirmed
        )
        if not dossier.breakout_retest_detected and not pb_band:
            return hold_action, "entry_timing_no_retest_or_pullback"
    elif mode == "atr_extension_band" and (ext20 > 2.25 or ext50 > entry_cfg.max_ext_atr_sma50):
        return hold_action, f"entry_timing_atr_band_exceeded:ext20={ext20:.2f}"

    return None, ""


def evaluate_challenge_policy(
    *,
    winner_strategy: str,
    challenges: list[StrategyChallenge],
    dossier: StockResearchDossier,
    cfg: ChallengePolicyConfig,
) -> tuple[
    list[ChallengePolicyDecision],
    bool,
    str,
    bool,
    str,
    float,
    float,
    float,
]:
    """Map cross-strategy challenges onto explicit structured enforcement actions."""
    decisions: list[ChallengePolicyDecision] = []
    vetoed = False
    veto_reason = ""
    req_evidence = False
    ev_reason = ""
    ev_bump = 0.0
    conf_scale = 1.0
    size_scale = 1.0

    for chal in challenges:
        targets_winner = chal.target_strategy == winner_strategy
        if not targets_winner:
            decisions.append(
                ChallengePolicyDecision(
                    challenger_strategy=chal.challenger_strategy,
                    target_strategy=chal.target_strategy,
                    action=ChallengePolicyAction.NO_ACTION.value,
                    reason=f"non_winner_target:{chal.target_strategy}",
                    severity=chal.severity,
                    targeted_winner=False,
                )
            )
            continue

        if not cfg.enabled:
            decisions.append(
                ChallengePolicyDecision(
                    challenger_strategy=chal.challenger_strategy,
                    target_strategy=chal.target_strategy,
                    action=ChallengePolicyAction.NO_ACTION.value,
                    reason="policy_disabled_baseline",
                    severity=chal.severity,
                    targeted_winner=True,
                )
            )
            continue

        action = ChallengePolicyAction.NO_ACTION
        c_bump = 0.0
        c_conf = 1.0
        c_size = 1.0
        detail = chal.reason

        if chal.challenger_strategy == "breakout" and cfg.veto_unconfirmed_resistance:
            if cfg.request_evidence_before_veto and not dossier.evidence_refreshed:
                action = ChallengePolicyAction.REQUIRE_ADDITIONAL_EVIDENCE
                req_evidence = True
                ev_reason = chal.reason
            else:
                action = ChallengePolicyAction.HARD_VETO
                vetoed = True
                veto_reason = f"challenge_hard_veto:breakout_resistance:{chal.reason}"

        elif chal.challenger_strategy == "relative_strength":
            sec_rank = dossier.sector_rank or 99
            if (
                cfg.veto_weak_sector_and_laggard
                and sec_rank >= 6
                and dossier.rs_vs_sector_21d_pct < 0.0
            ):
                action = ChallengePolicyAction.HARD_VETO
                vetoed = True
                veto_reason = f"challenge_hard_veto:weak_sector_laggard:rank={sec_rank}"
            elif sec_rank >= 6:
                action = ChallengePolicyAction.INCREASE_REQUIRED_EXPECTED_RETURN
                c_bump = cfg.weak_sector_ev_bump_pct
                c_conf = cfg.weak_sector_conf_scale
            else:
                # Strong sector catch-up (sec_rank < 6, rs_vs_sector < 0) performed well on TRAIN;
                # allow with modest sizing & confidence discipline rather than penalizing blindly.
                action = ChallengePolicyAction.ALLOW_WITH_RESTRICTIONS
                c_conf = 0.90
                c_size = 0.85

        elif chal.challenger_strategy == "mean_reversion":
            if (
                dossier.dist_sma20_pct >= cfg.stretch_veto_sma20_pct
                or dossier.dist_sma50_pct >= cfg.stretch_veto_sma50_pct
            ):
                action = ChallengePolicyAction.HARD_VETO
                vetoed = True
                veto_reason = f"challenge_hard_veto:mr_stretch:d20={dossier.dist_sma20_pct:+.1f}%"
            else:
                action = ChallengePolicyAction.ALLOW_WITH_RESTRICTIONS
                c_bump = cfg.stretch_ev_bump_pct
                c_conf = cfg.stretch_conf_scale
                c_size = cfg.stretch_size_scale

        elif chal.challenger_strategy == "vol_adjusted_trend":
            if dossier.volatility_profile == "SHOCK" or dossier.dist_sma200_pct < -5.0:
                action = ChallengePolicyAction.HARD_VETO
                vetoed = True
                veto_reason = "challenge_hard_veto:falling_knife"
            else:
                action = ChallengePolicyAction.REDUCE_CONFIDENCE
                c_conf = 0.80
                c_size = 0.75

        elif chal.challenger_strategy == "momentum_continuation":
            action = ChallengePolicyAction.HARD_VETO
            vetoed = True
            veto_reason = f"challenge_hard_veto:weak_impulse:{chal.reason}"

        ev_bump += c_bump
        conf_scale *= c_conf
        size_scale = min(size_scale, c_size)
        decisions.append(
            ChallengePolicyDecision(
                challenger_strategy=chal.challenger_strategy,
                target_strategy=chal.target_strategy,
                action=action.value,
                reason=detail,
                severity=chal.severity,
                ev_hurdle_bump_pct=c_bump,
                confidence_scale=c_conf,
                size_scale=c_size,
                targeted_winner=True,
            )
        )

    return (
        decisions,
        vetoed,
        veto_reason,
        req_evidence,
        ev_reason,
        ev_bump,
        conf_scale,
        size_scale,
    )


class CompetingStrategy(ABC):
    """Base contract for independently testable strategies competing in Loop D."""

    name: str
    horizon_days: int
    regime_suitability_map: dict[str, float]
    _policy: StructuralPolicyConfig | None = None

    def suitability_for_regime(self, regime: str) -> float:
        return float(self.regime_suitability_map.get(regime, 0.35))

    @abstractmethod
    def evaluate(
        self,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        candidate: OpportunityCandidate | None = None,
    ) -> StrategyHypothesisProposal:
        """Independently score, propose, wait, reject, or request more evidence."""

    def challenge(
        self,
        target: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
    ) -> StrategyChallenge | None:
        """Optionally raise an evidence-backed objection against another strategy."""
        _ = (target, dossier, market_state)
        return None


class MomentumContinuationStrategy(CompetingStrategy):
    name = "momentum_continuation"
    horizon_days = 20
    regime_suitability_map = {
        "TRENDING_BULL": 1.00,
        "HIGH_VOL_BULL": 0.78,
        "RECOVERY_TRANSITION": 0.72,
        "SIDEWAYS_RANGE": 0.45,
        "WEAKENING_TRANSITION": 0.30,
        "CONFIRMED_BEAR": 0.05,
        "ABNORMAL": 0.00,
    }

    def evaluate(
        self,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        candidate: OpportunityCandidate | None = None,
    ) -> StrategyHypothesisProposal:
        _ = candidate
        pol = self._policy or StructuralPolicyConfig.phase3_5_baseline()
        econ = pol.economics
        regime = market_state.primary_regime if market_state else dossier.market_regime
        suit = self.suitability_for_regime(regime) * _regime_substate_multiplier(
            self.name, market_state, pol.regime
        )
        px = dossier.last_price
        stop_atr_m = econ.trend_stop_atr_mult if econ.enabled else 1.8
        min_stop_f = (econ.trend_min_stop_pct / 100.0) if econ.enabled else 0.025
        eff_horizon = econ.trend_horizon_days if econ.enabled else self.horizon_days
        tgt_scale = econ.target_scale if econ.enabled else 1.0
        min_r2 = 0.40 if (pol.regime.enabled and pol.regime.differentiate_rs_vs_momentum) else 0.30

        stop_dist = max(stop_atr_m * dossier.atr_14, px * min_stop_f)
        stop_px = max(0.01, px - stop_dist)
        risk_pct = (stop_dist / px * 100.0) if px > 0 else 4.0

        reasons_reject: list[str] = []
        if suit < 0.25:
            reasons_reject.append(f"unsuitable_regime:{regime}")
        if dossier.dist_sma50_pct <= 0 or dossier.dist_sma200_pct <= 0:
            reasons_reject.append(
                f"below_trend_sma:d50={dossier.dist_sma50_pct:+.1f}%,d200={dossier.dist_sma200_pct:+.1f}%"
            )
        if dossier.trend_r2_63d < min_r2:
            reasons_reject.append(
                f"weak_trend_stability:r2={dossier.trend_r2_63d:.2f}<{min_r2:.2f}"
            )
        if dossier.rs_vs_nifty_21d_pct < 0.5:
            reasons_reject.append(f"insufficient_rs:{dossier.rs_vs_nifty_21d_pct:+.1f}%")

        # Expected gross return anchored conservatively to risk & observed drift
        drift_20d = min(
            14.0, max(0.0, dossier.ret_63d_pct * 0.30 + dossier.rs_vs_nifty_21d_pct * 0.45)
        )
        target_ret = min(15.0, max(1.5, drift_20d * max(0.5, suit) * tgt_scale))
        target_px = px * (1.0 + target_ret / 100.0)
        win_prob = max(0.35, min(0.68, 0.44 + 0.16 * dossier.trend_r2_63d + 0.08 * suit))
        gross_ret = _expected_gross_ev_pct(win_prob, target_ret, risk_pct)
        raw_score = suit * (
            0.45 * dossier.trend_r2_63d
            + 0.35 * dossier.timeframe_alignment_score
            + 0.20 * min(1.0, dossier.adx_proxy_14 / 35.0)
        )
        conf = max(0.10, min(0.92, raw_score * (1.0 - dossier.uncertainty * 0.35)))

        timing_stance, timing_reason = _check_entry_timing(self.name, dossier, pol.entry_timing)
        if reasons_reject:
            stance = ProposalStance.REJECT
        elif timing_stance is not None:
            stance = timing_stance
            reasons_reject.append(timing_reason)
        elif dossier.dist_sma20_pct >= 8.0:
            stance = ProposalStance.WAIT
            reasons_reject.append(f"extended_above_sma20:{dossier.dist_sma20_pct:+.1f}%>=8%")
        else:
            stance = ProposalStance.PROPOSE_BUY

        return StrategyHypothesisProposal(
            strategy_name=self.name,
            instrument=dossier.instrument,
            stance=stance,
            regime_suitability=suit,
            raw_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.4,
            adjusted_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.4,
            expected_gross_return_pct=gross_ret,
            target_return_pct=target_ret,
            expected_risk_pct=risk_pct,
            win_probability=win_prob,
            confidence=conf,
            uncertainty_pct=dossier.uncertainty * 100.0,
            horizon_days=eff_horizon,
            entry_price=px,
            stop_loss_price=stop_px,
            target_price=target_px,
            entry_conditions=(
                f"Price>{dossier.support_level:.2f} above SMA50/200 "
                f"with R2={dossier.trend_r2_63d:.2f}"
            ),
            exit_conditions=(
                f"Target +{target_ret:.2f}% ({target_px:.2f}) or 20d momentum breakdown"
            ),
            invalidation_conditions=[
                f"Close < {stop_px:.2f}",
                "Regime shifts to CONFIRMED_BEAR or ABNORMAL",
            ],
            evidence=[
                f"R2_63d={dossier.trend_r2_63d:.2f}",
                f"Alignment={dossier.timeframe_alignment_score:.0%}",
                f"RS_Nifty={dossier.rs_vs_nifty_21d_pct:+.2f}%",
            ],
            rejection_reason="; ".join(reasons_reject),
        )

    def challenge(
        self,
        target: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
    ) -> StrategyChallenge | None:
        _ = market_state
        if target.strategy_name == "breakout" and dossier.ret_20d_pct <= 0.0:
            return StrategyChallenge(
                challenger_strategy=self.name,
                target_strategy=target.strategy_name,
                reason=(
                    f"Breakout lacks 20d trend impulse (ret_20d={dossier.ret_20d_pct:+.2f}% <= 0%)."
                ),
                severity=0.35,
                evidence={"ret_20d_pct": dossier.ret_20d_pct},
            )
        return None


class BreakoutConfirmationStrategy(CompetingStrategy):
    name = "breakout"
    horizon_days = 15
    regime_suitability_map = {
        "TRENDING_BULL": 0.92,
        "HIGH_VOL_BULL": 0.85,
        "RECOVERY_TRANSITION": 0.78,
        "SIDEWAYS_RANGE": 0.55,
        "WEAKENING_TRANSITION": 0.25,
        "CONFIRMED_BEAR": 0.05,
        "ABNORMAL": 0.00,
    }

    def evaluate(
        self,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        candidate: OpportunityCandidate | None = None,
    ) -> StrategyHypothesisProposal:
        pol = self._policy or StructuralPolicyConfig.phase3_5_baseline()
        econ = pol.economics
        regime = market_state.primary_regime if market_state else dossier.market_regime
        suit = self.suitability_for_regime(regime) * _regime_substate_multiplier(
            self.name, market_state, pol.regime
        )
        px = dossier.last_price
        stop_atr_m = max(2.2, econ.trend_stop_atr_mult) if econ.enabled else 1.6
        stop_dist = max(stop_atr_m * dossier.atr_14, px * 0.025)
        stop_px = max(
            0.01, min(px - stop_dist, max(dossier.support_level, px - 2.4 * dossier.atr_14))
        )
        risk_pct = max(0.5, (px - stop_px) / px * 100.0) if px > 0 else 4.0

        dist_50h = (
            candidate.metrics.get("dist_50d_high_pct", -dossier.dist_to_resistance_pct)
            if candidate is not None
            else -dossier.dist_to_resistance_pct
        )
        near_breakout = dist_50h >= -2.0

        brk_mult = econ.breakout_target_atr_mult if econ.enabled else 3.0
        eff_horizon = econ.breakout_horizon_days if econ.enabled else self.horizon_days
        target_ret = min(13.0, max(2.0, (dossier.atr_14_pct * brk_mult) * max(0.5, suit)))
        target_px = px * (1.0 + target_ret / 100.0)
        raw_score = suit * (
            0.40 * (1.0 if near_breakout else 0.25)
            + 0.35 * min(1.0, dossier.volume_ratio_5_20 / 1.4)
            + 0.25 * min(1.0, dossier.trend_r2_63d / 0.75)
        )
        win_prob = max(
            0.32, min(0.65, 0.42 + 0.12 * (1.0 if dossier.volume_confirmed else 0.0) + 0.08 * suit)
        )
        gross_ret = _expected_gross_ev_pct(win_prob, target_ret, risk_pct)
        conf = max(0.10, min(0.90, raw_score))

        stance = ProposalStance.PROPOSE_BUY
        rej = ""
        ev_req = ""
        if suit < 0.25:
            stance = ProposalStance.REJECT
            rej = f"unsuitable_regime:{regime}"
        elif not near_breakout:
            stance = ProposalStance.REJECT
            rej = f"not_near_breakout:dist_50d_high={dist_50h:+.2f}%"
        elif dossier.volume_ratio_5_20 < 0.85 and not dossier.evidence_refreshed:
            stance = ProposalStance.REQUEST_EVIDENCE
            ev_req = (
                f"Low breakout volume ({dossier.volume_ratio_5_20:.2f}x < 0.85x); "
                "request research refresh."
            )
        elif not dossier.volume_confirmed:
            stance = ProposalStance.REJECT
            rej = f"unconfirmed_breakout_volume:{dossier.volume_ratio_5_20:.2f}x"

        return StrategyHypothesisProposal(
            strategy_name=self.name,
            instrument=dossier.instrument,
            stance=stance,
            regime_suitability=suit,
            raw_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.45,
            adjusted_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.45,
            expected_gross_return_pct=gross_ret,
            target_return_pct=target_ret,
            expected_risk_pct=risk_pct,
            win_probability=win_prob,
            confidence=conf,
            uncertainty_pct=dossier.uncertainty * 100.0,
            horizon_days=eff_horizon,
            entry_price=px,
            stop_loss_price=stop_px,
            target_price=target_px,
            entry_conditions=(
                f"Breakout above {dossier.resistance_level:.2f} confirmed by vol ratio >= 1.0x"
            ),
            exit_conditions=(
                f"Target +{target_ret:.2f}% ({target_px:.2f}) or failed breakout < {stop_px:.2f}"
            ),
            invalidation_conditions=[
                f"Close below {stop_px:.2f}",
                "Volume ratio drops below 0.70x",
            ],
            evidence=[
                f"dist_50d_high={dist_50h:+.2f}%",
                f"vol5/20={dossier.volume_ratio_5_20:.2f}x",
                f"ATR14={dossier.atr_14_pct:.2f}%",
            ],
            rejection_reason=rej,
            evidence_request=ev_req,
        )

    def challenge(
        self,
        target: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
    ) -> StrategyChallenge | None:
        _ = market_state
        if (
            target.strategy_name in {"momentum_continuation", "relative_strength"}
            and dossier.dist_to_resistance_pct <= 1.2
            and not dossier.volume_confirmed
        ):
            return StrategyChallenge(
                challenger_strategy=self.name,
                target_strategy=target.strategy_name,
                reason=(
                    f"Overhead resistance only {dossier.dist_to_resistance_pct:.2f}% away "
                    f"({dossier.resistance_level:.2f}) without volume confirmation."
                ),
                severity=0.40,
                evidence={
                    "dist_to_resistance_pct": dossier.dist_to_resistance_pct,
                    "volume_confirmed": dossier.volume_confirmed,
                },
            )
        return None


class MeanReversionPullbackStrategy(CompetingStrategy):
    name = "mean_reversion"
    horizon_days = 7
    regime_suitability_map = {
        "SIDEWAYS_RANGE": 1.00,
        "TRENDING_BULL": 0.65,
        "HIGH_VOL_BULL": 0.55,
        "WEAKENING_TRANSITION": 0.45,
        "RECOVERY_TRANSITION": 0.70,
        "CONFIRMED_BEAR": 0.35,
        "ABNORMAL": 0.00,
    }

    def evaluate(
        self,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        candidate: OpportunityCandidate | None = None,
    ) -> StrategyHypothesisProposal:
        pol = self._policy or StructuralPolicyConfig.phase3_5_baseline()
        econ = pol.economics
        regime = market_state.primary_regime if market_state else dossier.market_regime
        suit = self.suitability_for_regime(regime) * _regime_substate_multiplier(
            self.name, market_state, pol.regime
        )
        px = dossier.last_price
        rsi_14 = candidate.metrics.get("rsi_14", 50.0) if candidate else 50.0
        z20 = candidate.metrics.get("zscore_20d", 0.0) if candidate else 0.0

        mr_atr_m = econ.mr_stop_atr_mult if econ.enabled else 1.5
        eff_horizon = econ.mr_horizon_days if econ.enabled else self.horizon_days
        stop_dist = max(mr_atr_m * dossier.atr_14, px * 0.025)
        stop_px = max(0.01, px - stop_dist)
        risk_pct = (stop_dist / px * 100.0) if px > 0 else 3.5

        is_pullback = (rsi_14 <= 40.0 or z20 <= -1.15) and dossier.dist_sma200_pct > -4.0
        target_ret = min(8.5, max(1.5, abs(min(0.0, dossier.dist_sma20_pct)) * 0.85 + 1.2))
        target_px = px * (1.0 + target_ret / 100.0)
        raw_score = suit * (
            0.55 * max(0.0, min(1.0, (-z20) / 2.2)) + 0.45 * max(0.0, (45.0 - rsi_14) / 20.0)
        )
        win_prob = max(0.38, min(0.70, 0.48 + 0.14 * suit))
        gross_ret = _expected_gross_ev_pct(win_prob, target_ret, risk_pct)

        allow_vol_rec_mr = (
            pol.regime.enabled
            and pol.regime.allow_mr_in_vol_recovery
            and getattr(market_state, "regime_substate", "") == "VOLATILITY_DRIVEN_RECOVERY"
        )
        if regime == "ABNORMAL" or (dossier.volatility_profile == "SHOCK" and not allow_vol_rec_mr):
            stance = ProposalStance.REJECT
            rej = f"shock_or_abnormal:{regime}/{dossier.volatility_profile}"
        elif not is_pullback:
            stance = ProposalStance.REJECT
            rej = f"not_oversold_pullback:RSI={rsi_14:.1f},Z20={z20:+.2f}"
        else:
            stance = ProposalStance.PROPOSE_BUY
            rej = ""

        return StrategyHypothesisProposal(
            strategy_name=self.name,
            instrument=dossier.instrument,
            stance=stance,
            regime_suitability=suit,
            raw_score=raw_score if stance == ProposalStance.PROPOSE_BUY else 0.1,
            adjusted_score=raw_score if stance == ProposalStance.PROPOSE_BUY else 0.1,
            expected_gross_return_pct=gross_ret,
            target_return_pct=target_ret,
            expected_risk_pct=risk_pct,
            win_probability=win_prob,
            confidence=max(0.10, min(0.88, raw_score)),
            uncertainty_pct=dossier.uncertainty * 100.0,
            horizon_days=eff_horizon,
            entry_price=px,
            stop_loss_price=stop_px,
            target_price=target_px,
            entry_conditions=(
                f"Oversold Z20={z20:+.2f}, RSI={rsi_14:.1f} "
                f"near support {dossier.support_level:.2f}"
            ),
            exit_conditions=(
                f"Reversion to SMA20 (~+{target_ret:.2f}%) or max {eff_horizon}d hold"
            ),
            invalidation_conditions=[f"Close < {stop_px:.2f}", "Regime shifts to ABNORMAL"],
            evidence=[
                f"RSI14={rsi_14:.1f}",
                f"Z20={z20:+.2f}",
                f"dist_SMA200={dossier.dist_sma200_pct:+.1f}%",
            ],
            rejection_reason=rej,
        )

    def challenge(
        self,
        target: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
    ) -> StrategyChallenge | None:
        _ = market_state
        if target.strategy_name in {"momentum_continuation", "breakout"} and (
            dossier.dist_sma20_pct >= 6.5 or dossier.dist_sma50_pct >= 12.0
        ):
            return StrategyChallenge(
                challenger_strategy=self.name,
                target_strategy=target.strategy_name,
                reason=(
                    f"Short-term MR stretch risk: dist_SMA20={dossier.dist_sma20_pct:+.1f}%, "
                    f"dist_SMA50={dossier.dist_sma50_pct:+.1f}%."
                ),
                severity=0.45,
                evidence={
                    "dist_sma20_pct": dossier.dist_sma20_pct,
                    "dist_sma50_pct": dossier.dist_sma50_pct,
                },
            )
        return None


class RelativeStrengthRotationStrategy(CompetingStrategy):
    name = "relative_strength"
    horizon_days = 21
    regime_suitability_map = {
        "TRENDING_BULL": 0.95,
        "SIDEWAYS_RANGE": 0.72,
        "HIGH_VOL_BULL": 0.75,
        "RECOVERY_TRANSITION": 0.70,
        "WEAKENING_TRANSITION": 0.42,
        "CONFIRMED_BEAR": 0.10,
        "ABNORMAL": 0.00,
    }

    def evaluate(
        self,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        candidate: OpportunityCandidate | None = None,
    ) -> StrategyHypothesisProposal:
        _ = candidate
        pol = self._policy or StructuralPolicyConfig.phase3_5_baseline()
        econ = pol.economics
        regime = market_state.primary_regime if market_state else dossier.market_regime
        suit = self.suitability_for_regime(regime) * _regime_substate_multiplier(
            self.name, market_state, pol.regime
        )
        px = dossier.last_price
        rs_atr_m = econ.rs_stop_atr_mult if econ.enabled else 2.0
        min_stop_f = (econ.trend_min_stop_pct / 100.0) if econ.enabled else 0.03
        eff_horizon = econ.rs_horizon_days if econ.enabled else self.horizon_days
        tgt_scale = econ.target_scale if econ.enabled else 1.0

        stop_dist = max(rs_atr_m * dossier.atr_14, px * min_stop_f)
        stop_px = max(0.01, px - stop_dist)
        risk_pct = (stop_dist / px * 100.0) if px > 0 else 4.5

        diff_rs = pol.regime.enabled and pol.regime.differentiate_rs_vs_momentum
        sec_ok = (
            (not diff_rs) or (dossier.sector_rank or 99) <= 4 or dossier.rs_vs_nifty_21d_pct >= 5.0
        )
        strong_rs = (
            dossier.rs_vs_nifty_21d_pct >= 2.0 and dossier.rs_vs_sector_21d_pct >= 0.0 and sec_ok
        )
        target_ret = min(
            15.0,
            max(
                2.0,
                (dossier.rs_vs_nifty_21d_pct * 0.55 + dossier.ret_20d_pct * 0.25)
                * max(0.5, suit)
                * tgt_scale,
            ),
        )
        target_px = px * (1.0 + target_ret / 100.0)
        sec_bonus = 1.0 if (dossier.sector_rank or 99) <= 3 else 0.55
        raw_score = suit * (
            0.45 * min(1.0, max(0.0, dossier.rs_vs_nifty_21d_pct / 10.0))
            + 0.30 * sec_bonus
            + 0.25 * dossier.trend_r2_63d
        )
        if diff_rs and (dossier.sector_rank or 99) <= 3 and dossier.rs_vs_nifty_21d_pct >= 3.0:
            raw_score = min(1.0, raw_score + 0.12)
        win_prob = max(0.35, min(0.67, 0.45 + 0.14 * dossier.trend_r2_63d))
        gross_ret = _expected_gross_ev_pct(win_prob, target_ret, risk_pct)

        timing_stance, timing_reason = _check_entry_timing(self.name, dossier, pol.entry_timing)
        if suit < 0.25 or not strong_rs:
            stance = ProposalStance.REJECT
            rej = (
                f"rs_insufficient_or_bear:RS_Nifty={dossier.rs_vs_nifty_21d_pct:+.1f}%,"
                f"sector_rank={dossier.sector_rank},regime={regime}"
            )
        elif timing_stance is not None:
            stance = timing_stance
            rej = timing_reason
        else:
            stance = ProposalStance.PROPOSE_BUY
            rej = ""

        return StrategyHypothesisProposal(
            strategy_name=self.name,
            instrument=dossier.instrument,
            stance=stance,
            regime_suitability=suit,
            raw_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.35,
            adjusted_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.35,
            expected_gross_return_pct=gross_ret,
            target_return_pct=target_ret,
            expected_risk_pct=risk_pct,
            win_probability=win_prob,
            confidence=max(0.10, min(0.90, raw_score)),
            uncertainty_pct=dossier.uncertainty * 100.0,
            horizon_days=eff_horizon,
            entry_price=px,
            stop_loss_price=stop_px,
            target_price=target_px,
            entry_conditions=(
                f"Leader RS vs Nifty={dossier.rs_vs_nifty_21d_pct:+.1f}% "
                f"in sector #{dossier.sector_rank or '?'}"
            ),
            exit_conditions=f"Target +{target_ret:.2f}% or RS drops below benchmark",
            invalidation_conditions=[f"Close < {stop_px:.2f}", "Sector drops into bottom 3 ranks"],
            evidence=[
                f"RS_Nifty_21d={dossier.rs_vs_nifty_21d_pct:+.2f}%",
                f"RS_Sector_21d={dossier.rs_vs_sector_21d_pct:+.2f}%",
                f"sector_rank={dossier.sector_rank}",
            ],
            rejection_reason=rej,
        )

    def challenge(
        self,
        target: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
    ) -> StrategyChallenge | None:
        _ = market_state
        if (dossier.sector_rank or 0) >= 6 or dossier.rs_vs_sector_21d_pct < 0.0:
            return StrategyChallenge(
                challenger_strategy=self.name,
                target_strategy=target.strategy_name,
                reason=(
                    f"Weak sector leadership: {dossier.sector} rank=#{dossier.sector_rank}, "
                    f"RS_vs_sector={dossier.rs_vs_sector_21d_pct:+.2f}%."
                ),
                severity=0.30,
                evidence={
                    "sector_rank": dossier.sector_rank,
                    "rs_vs_sector_21d_pct": dossier.rs_vs_sector_21d_pct,
                },
            )
        return None


class VolAdjustedTrendStrategy(CompetingStrategy):
    name = "vol_adjusted_trend"
    horizon_days = 25
    regime_suitability_map = {
        "TRENDING_BULL": 0.98,
        "HIGH_VOL_BULL": 0.80,
        "SIDEWAYS_RANGE": 0.42,
        "RECOVERY_TRANSITION": 0.65,
        "WEAKENING_TRANSITION": 0.35,
        "CONFIRMED_BEAR": 0.05,
        "ABNORMAL": 0.00,
    }

    def evaluate(
        self,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
        candidate: OpportunityCandidate | None = None,
    ) -> StrategyHypothesisProposal:
        _ = candidate
        pol = self._policy or StructuralPolicyConfig.phase3_5_baseline()
        econ = pol.economics
        regime = market_state.primary_regime if market_state else dossier.market_regime
        suit = self.suitability_for_regime(regime) * _regime_substate_multiplier(
            self.name, market_state, pol.regime
        )
        px = dossier.last_price
        vat_atr_m = max(2.2, econ.trend_stop_atr_mult) if econ.enabled else 2.2
        eff_horizon = econ.trend_horizon_days if econ.enabled else self.horizon_days
        tgt_scale = econ.target_scale if econ.enabled else 1.0

        stop_dist = max(vat_atr_m * dossier.atr_14, px * 0.03)
        stop_px = max(0.01, px - stop_dist)
        risk_pct = (stop_dist / px * 100.0) if px > 0 else 4.5

        vol_ratio_good = (
            dossier.vol_20d <= 0.34
            and dossier.trend_r2_63d >= 0.42
            and dossier.efficiency_ratio_20d >= 0.25
        )
        sharpe_trend = (dossier.ret_63d_pct / 100.0) / max(0.08, dossier.vol_63d)
        target_ret = min(15.0, max(1.8, sharpe_trend * 3.8 * max(0.5, suit) * tgt_scale))
        target_px = px * (1.0 + target_ret / 100.0)
        win_prob = max(0.36, min(0.68, 0.46 + 0.16 * dossier.efficiency_ratio_20d))
        gross_ret = _expected_gross_ev_pct(win_prob, target_ret, risk_pct)
        raw_score = suit * (
            0.45 * dossier.trend_r2_63d
            + 0.30 * dossier.efficiency_ratio_20d
            + 0.25 * min(1.0, max(0.0, sharpe_trend / 2.5))
        )

        if suit < 0.25 or not vol_ratio_good or dossier.dist_sma200_pct <= 0:
            stance = ProposalStance.REJECT
            rej = (
                f"trend_vol_quality_unmet:r2={dossier.trend_r2_63d:.2f},"
                f"eff={dossier.efficiency_ratio_20d:.2f},vol20={dossier.vol_20d:.1%}"
            )
        else:
            stance = ProposalStance.PROPOSE_BUY
            rej = ""

        return StrategyHypothesisProposal(
            strategy_name=self.name,
            instrument=dossier.instrument,
            stance=stance,
            regime_suitability=suit,
            raw_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.35,
            adjusted_score=raw_score if stance == ProposalStance.PROPOSE_BUY else raw_score * 0.35,
            expected_gross_return_pct=gross_ret,
            target_return_pct=target_ret,
            expected_risk_pct=risk_pct,
            win_probability=win_prob,
            confidence=max(0.10, min(0.92, raw_score)),
            uncertainty_pct=dossier.uncertainty * 100.0,
            horizon_days=eff_horizon,
            entry_price=px,
            stop_loss_price=stop_px,
            target_price=target_px,
            entry_conditions=(
                f"Low-vol steady trend (R2={dossier.trend_r2_63d:.2f}, "
                f"Eff={dossier.efficiency_ratio_20d:.2f}, vol20={dossier.vol_20d:.1%})"
            ),
            exit_conditions=f"Target +{target_ret:.2f}% or volatility expansion/SMA50 break",
            invalidation_conditions=[f"Close < {stop_px:.2f}", "vol_20d > 38%"],
            evidence=[
                f"R2={dossier.trend_r2_63d:.2f}",
                f"Eff={dossier.efficiency_ratio_20d:.2f}",
                f"vol20={dossier.vol_20d:.1%}",
            ],
            rejection_reason=rej,
        )

    def challenge(
        self,
        target: StrategyHypothesisProposal,
        dossier: StockResearchDossier,
        market_state: MarketState | None,
    ) -> StrategyChallenge | None:
        _ = market_state
        if target.strategy_name == "mean_reversion" and (
            dossier.dist_sma200_pct < -2.0 or dossier.volatility_profile in {"EXPANDING", "SHOCK"}
        ):
            return StrategyChallenge(
                challenger_strategy=self.name,
                target_strategy=target.strategy_name,
                reason=(
                    f"Catching falling knife risk: dist_SMA200={dossier.dist_sma200_pct:+.1f}%, "
                    f"vol_profile={dossier.volatility_profile}."
                ),
                severity=0.50,
                evidence={
                    "dist_sma200_pct": dossier.dist_sma200_pct,
                    "volatility_profile": dossier.volatility_profile,
                },
            )
        return None


@dataclass(slots=True)
class _TrackedDecision:
    decision: TradeDecisionRecord
    dossier: StockResearchDossier
    proposal: StrategyHypothesisProposal
    competition: StrategyCompetitionResult


class StrategyIntelligenceAgent:
    """Loop D: Multi-strategy competition, cost-adjusted EV & event reassessment."""

    name = "loop_d_strategy_intelligence"

    def __init__(
        self,
        *,
        bus: AsyncEventBus,
        store: SQLiteKnowledgeStore | None = None,
        strategies: list[CompetingStrategy] | None = None,
        predictor: PredictorProtocol | None = None,
        risk_manager: RiskManager | None = None,
        capital_inr: float = 100_000.0,
        reference_notional_inr: float = 15_000.0,
        min_net_return_pct: float = 0.75,
        min_risk_reward: float = 1.20,
        max_uncertainty_pct: float = 65.0,
        policy: StructuralPolicyConfig | None = None,
        calibrator: FrozenProbabilityCalibrator | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store or bus.store
        self._policy = policy or StructuralPolicyConfig.phase3_5_baseline()
        self._calibrator = calibrator
        self._strategies: list[CompetingStrategy] = strategies or [
            MomentumContinuationStrategy(),
            BreakoutConfirmationStrategy(),
            MeanReversionPullbackStrategy(),
            RelativeStrengthRotationStrategy(),
            VolAdjustedTrendStrategy(),
        ]
        for s in self._strategies:
            s._policy = self._policy
        self._predictor = predictor
        self._risk_manager = risk_manager
        self._capital_inr = max(1_000.0, float(capital_inr))
        eff_notional = (
            self._policy.economics.reference_notional_inr
            if self._policy.economics.enabled
            else reference_notional_inr
        )
        self._ref_notional = max(1_000.0, float(eff_notional))
        self._min_net_ret = float(min_net_return_pct)
        self._min_rr = float(min_risk_reward)
        self._max_uncertainty_pct = float(max_uncertainty_pct)
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

        self._latest_state: MarketState | None = (
            self._store.load_latest_market_state() if self._store is not None else None
        )
        self._tracked: dict[str, _TrackedDecision] = {}
        self._events_processed = 0

    @property
    def tracked_decisions(self) -> dict[str, TradeDecisionRecord]:
        return {k: v.decision for k, v in self._tracked.items()}

    def register_subscriptions(self) -> None:
        self._bus.subscribe(EventType.STOCK_RESEARCH_COMPLETED, self.on_event)
        self._bus.subscribe(EventType.MARKET_OBSERVATION_UPDATED, self.on_event)
        self._bus.subscribe(EventType.MARKET_REGIME_CHANGED, self.on_event)
        self._bus.subscribe(EventType.VOLATILITY_EXPANSION_DETECTED, self.on_event)
        self._bus.subscribe(EventType.CORRELATION_BREAKDOWN, self.on_event)
        self._bus.subscribe(EventType.LIQUIDITY_DETERIORATION, self.on_event)
        self._bus.subscribe(EventType.MARKET_ANOMALY_DETECTED, self.on_event)
        self._bus.subscribe(EventType.MARKET_SNAPSHOT_READY, self.on_event)

    async def on_event(self, event: EventEnvelope) -> None:
        self._events_processed += 1
        et = event.event_type

        if et == EventType.STOCK_RESEARCH_COMPLETED.value:
            raw_dos = event.payload.get("dossier")
            if isinstance(raw_dos, StockResearchDossier):
                dossier = raw_dos
            elif isinstance(raw_dos, dict):
                dossier = StockResearchDossier.from_dict(raw_dos)
            else:
                return
            raw_cand = event.payload.get("candidate")
            cand = (
                raw_cand
                if isinstance(raw_cand, OpportunityCandidate)
                else (
                    OpportunityCandidate.from_dict(raw_cand) if isinstance(raw_cand, dict) else None
                )
            )
            ms = event.payload.get("market_state")
            if isinstance(ms, MarketState):
                self._latest_state = ms
            await self.evaluate_dossier(
                dossier=dossier, candidate=cand, market_state=self._latest_state
            )
            return

        if et == EventType.MARKET_OBSERVATION_UPDATED.value:
            if self._store is not None:
                loaded = self._store.load_latest_market_state()
                if loaded is not None:
                    self._latest_state = loaded
            return

        if et == EventType.MARKET_SNAPSHOT_READY.value:
            bundle = event.payload.get("bundle")
            if isinstance(bundle, MarketObservationBundle) and self._tracked:
                await self._reassess_on_bundle(bundle)
            return

        if et in {
            EventType.MARKET_REGIME_CHANGED.value,
            EventType.VOLATILITY_EXPANSION_DETECTED.value,
            EventType.CORRELATION_BREAKDOWN.value,
            EventType.LIQUIDITY_DETERIORATION.value,
            EventType.MARKET_ANOMALY_DETECTED.value,
        }:
            if self._store is not None:
                loaded = self._store.load_latest_market_state()
                if loaded is not None:
                    self._latest_state = loaded
            if self._tracked:
                await self.reassess_active_proposals(reason=f"event:{et}", now=event.timestamp)

    async def _reassess_on_bundle(self, bundle: MarketObservationBundle) -> None:
        now = bundle.timestamp
        for sym, tracked in list(self._tracked.items()):
            live_px = bundle.quote_batch.valid_marks.get(sym)
            bars = bundle.universe_candles.get(sym, [])
            cur_px = live_px if live_px and live_px > 0 else (bars[-1].close if bars else 0.0)
            if (
                cur_px > 0
                and tracked.proposal.stop_loss_price > 0
                and cur_px <= tracked.proposal.stop_loss_price
            ):
                await self._withdraw_tracked(
                    sym,
                    reason=f"invalidation_stop_breached:{cur_px:.2f}<={tracked.proposal.stop_loss_price:.2f}",
                    now=now,
                    latest_price=cur_px,
                )

    async def reassess_active_proposals(
        self, *, reason: str, now: datetime | None = None
    ) -> list[str]:
        """Re-evaluate open shadow proposals whenever market conditions shift."""
        ts = now or self._now_fn()
        ms = self._latest_state
        withdrawn_syms: list[str] = []

        for sym, tracked in list(self._tracked.items()):
            triggers: list[str] = []
            if ms is not None:
                if ms.primary_regime in {"ABNORMAL"}:
                    triggers.append("regime_ABNORMAL")
                elif (
                    ms.primary_regime == "CONFIRMED_BEAR"
                    and tracked.proposal.strategy_name != "mean_reversion"
                ):
                    triggers.append(
                        f"regime_CONFIRMED_BEAR_invalidates_{tracked.proposal.strategy_name}"
                    )
                if ms.volatility.regime == "SHOCK":
                    triggers.append(f"volatility_SHOCK:{ms.volatility.vol_20d:.1%}")
                if (
                    ms.correlation.regime == "BREAKDOWN_SPIKE"
                    and tracked.proposal.strategy_name
                    in {
                        "momentum_continuation",
                        "breakout",
                    }
                ):
                    triggers.append("correlation_breakdown_spike")

            if triggers:
                await self._bus.publish(
                    build_event(
                        EventType.REASSESSMENT_TRIGGERED,
                        source_agent=self.name,
                        instrument=sym,
                        priority=EventPriority.HIGH,
                        dedup_key=f"reassess:{sym}:{reason}",
                        ttl_seconds=600.0,
                        payload={
                            "instrument": sym,
                            "decision_id": tracked.decision.decision_id,
                            "reason": reason,
                            "triggers": triggers,
                        },
                        now=ts,
                    )
                )
                await self._withdraw_tracked(
                    sym,
                    reason="; ".join(triggers),
                    now=ts,
                    latest_price=tracked.decision.evidence.get(
                        "entry_price", tracked.dossier.last_price
                    ),
                )
                withdrawn_syms.append(sym)
        return withdrawn_syms

    async def _withdraw_tracked(
        self, sym: str, *, reason: str, now: datetime, latest_price: float
    ) -> None:
        tracked = self._tracked.pop(sym, None)
        if tracked is None:
            return
        tracked.proposal.stance = ProposalStance.WITHDRAW
        tracked.proposal.withdrawn_reason = reason

        await self._bus.publish(
            build_event(
                EventType.STRATEGY_HYPOTHESIS_WITHDRAWN,
                source_agent=self.name,
                instrument=sym,
                priority=EventPriority.HIGH,
                dedup_key=f"withdraw:{sym}:{tracked.decision.decision_id}",
                ttl_seconds=900.0,
                payload={
                    "instrument": sym,
                    "strategy_name": tracked.proposal.strategy_name,
                    "decision_id": tracked.decision.decision_id,
                    "reason": reason,
                },
                now=now,
            )
        )

        # Persist updated REJECT/REASSESS TradeDecisionRecord & INVALIDATED shadow outcome.
        rev_dec = TradeDecisionRecord.from_dict(tracked.decision.to_dict())
        rev_dec.timestamp = now
        rev_dec.final_decision = DecisionAction.REJECT
        rev_dec.risk_approved = False
        rev_dec.risk_rejection_reason = f"withdrawn_on_reassessment:{reason}"
        rev_dec.decision_rationale = f"Hypothesis invalidated & withdrawn: {reason}"
        if self._store is not None:
            self._store.record_trade_decision(rev_dec)
            existing = self._store.list_shadow_outcomes(limit=5, instrument=sym)
            match = next(
                (x for x in existing if x.decision_id == tracked.decision.decision_id), None
            )
            if match is not None:
                match.outcome_status = ShadowOutcomeStatus.INVALIDATED
                match.lifecycle_stage = ShadowLifecycleStage.INVALIDATED
                match.close_reason = reason
                match.latest_price = float(latest_price)
                match.exit_fill_price = float(latest_price)
                match.exit_timestamp = now
                match.evaluated_at = now
                self._store.upsert_shadow_outcome(match)

    def _has_active_shadow_position(self, instrument: str) -> bool:
        """Prevent duplicate overlapping shadow positions on the same symbol."""
        if self._store is not None:
            open_rows = self._store.list_shadow_outcomes(
                limit=5, status=ShadowOutcomeStatus.OPEN, instrument=instrument
            )
            if not open_rows:
                self._tracked.pop(instrument, None)
                return False
            return True
        return instrument in self._tracked

    async def evaluate_dossier(
        self,
        *,
        dossier: StockResearchDossier,
        candidate: OpportunityCandidate | None = None,
        market_state: MarketState | None = None,
    ) -> StrategyCompetitionResult:
        """Run 5-strategy competition, cross-challenges, EV after costs & shadow gate."""
        ms = market_state or self._latest_state
        now = dossier.researched_at
        regime = ms.primary_regime if ms else dossier.market_regime

        if self._has_active_shadow_position(dossier.instrument):
            hold_dec = TradeDecisionRecord(
                instrument=dossier.instrument,
                direction="NONE",
                horizon="none",
                market_regime=regime,
                sector_context=f"{dossier.sector} (rank #{dossier.sector_rank})",
                opportunity_explanation=" | ".join(dossier.key_findings[:2]),
                strategy_selected="NONE",
                alternative_strategies=[],
                model_predictions={"phase4_ml_hook": "statistical_baseline_only"},
                execution_method="SHADOW_CNC_PROPOSAL",
                portfolio_impact="Active non-overlapping shadow position already tracked",
                risk_approved=False,
                risk_rejection_reason="active_shadow_position_exists",
                final_decision=DecisionAction.HOLD,
                decision_rationale=(
                    f"Non-overlapping shadow rule: active trade open on {dossier.instrument}"
                ),
                timestamp=now,
                evidence={"shadow_only": True, "candidate_id": dossier.candidate_id},
            )
            comp = StrategyCompetitionResult(
                instrument=dossier.instrument,
                dossier_id=dossier.dossier_id,
                candidate_id=dossier.candidate_id,
                market_regime=regime,
                winner_strategy="NONE",
                final_decision=DecisionAction.HOLD,
                decision_id=hold_dec.decision_id,
                rationale=hold_dec.decision_rationale,
                shadow_only=True,
                timestamp=now,
            )
            if self._store is not None:
                self._store.record_trade_decision(hold_dec)
                self._store.save_strategy_competition(comp)
            return comp

        # 1. Generate independent strategy proposals
        proposals: list[StrategyHypothesisProposal] = []
        for strat in self._strategies:
            prop = strat.evaluate(dossier, ms, candidate)
            proposals.append(prop)
            await self._bus.publish(
                build_event(
                    EventType.STRATEGY_PROPOSAL_GENERATED,
                    source_agent=self.name,
                    instrument=dossier.instrument,
                    priority=EventPriority.LOW,
                    dedup_key=f"prop:{dossier.instrument}:{prop.strategy_name}:{dossier.dossier_id}",
                    ttl_seconds=300.0,
                    payload=prop.to_dict(),
                    now=now,
                )
            )

        # 2. Cross-strategy challenges against active PROPOSE_BUY hypotheses
        challenges: list[StrategyChallenge] = []
        buy_props = [p for p in proposals if p.stance == ProposalStance.PROPOSE_BUY]
        competing_buys = [p.strategy_name for p in buy_props]
        for target in buy_props:
            for challenger in self._strategies:
                if challenger.name == target.strategy_name:
                    continue
                chal = challenger.challenge(target, dossier, ms)
                if chal is None:
                    continue
                challenges.append(chal)
                if not self._policy.challenge.enabled:
                    target.adjusted_score = max(0.0, target.adjusted_score - chal.severity * 0.25)
                    target.confidence = max(0.05, target.confidence * (1.0 - chal.severity * 0.25))
                elif chal.challenger_strategy in {
                    "breakout",
                    "relative_strength",
                    "mean_reversion",
                }:
                    # Modest ranking tie-break when enabled; hard enforcement runs below
                    target.adjusted_score = max(0.0, target.adjusted_score - chal.severity * 0.15)
                await self._bus.publish(
                    build_event(
                        EventType.STRATEGY_CHALLENGE_RAISED,
                        source_agent=self.name,
                        instrument=dossier.instrument,
                        priority=EventPriority.NORMAL,
                        dedup_key=f"chal:{dossier.instrument}:{chal.challenger_strategy}->{chal.target_strategy}:{dossier.dossier_id}",
                        ttl_seconds=600.0,
                        payload=chal.to_dict(),
                        now=now,
                    )
                )

        # 3. Withdraw hypotheses heavily undermined by challenges
        for prop in buy_props:
            if not self._policy.challenge.enabled and prop.adjusted_score < 0.22:
                prop.stance = ProposalStance.WITHDRAW
                prop.withdrawn_reason = (
                    f"adjusted_score_collapsed:{prop.adjusted_score:.3f}<0.22_after_challenges"
                )
                await self._bus.publish(
                    build_event(
                        EventType.STRATEGY_HYPOTHESIS_WITHDRAWN,
                        source_agent=self.name,
                        instrument=dossier.instrument,
                        priority=EventPriority.NORMAL,
                        dedup_key=f"withdraw_comp:{dossier.instrument}:{prop.strategy_name}:{dossier.dossier_id}",
                        ttl_seconds=600.0,
                        payload=prop.to_dict(),
                        now=now,
                    )
                )

        # 4. Handle REQUEST_EVIDENCE or WAIT entry-timing stances before finalizing
        ev_requests = [p for p in proposals if p.stance == ProposalStance.REQUEST_EVIDENCE]
        wait_requests = [p for p in proposals if p.stance == ProposalStance.WAIT]
        remaining_buys = [p for p in proposals if p.stance == ProposalStance.PROPOSE_BUY]
        remaining_buys.sort(key=lambda p: (-p.adjusted_score, -p.expected_gross_return_pct))

        if (
            ev_requests
            and not dossier.evidence_refreshed
            and (not remaining_buys or ev_requests[0].raw_score >= remaining_buys[0].adjusted_score)
        ):
            req = ev_requests[0]
            await self._bus.publish(
                build_event(
                    EventType.EVIDENCE_REQUESTED,
                    source_agent=self.name,
                    instrument=dossier.instrument,
                    priority=EventPriority.HIGH,
                    dedup_key=f"ev_req:{dossier.candidate_id}:{req.strategy_name}",
                    ttl_seconds=300.0,
                    payload={
                        "candidate_id": dossier.candidate_id,
                        "instrument": dossier.instrument,
                        "strategy": req.strategy_name,
                        "reason": req.evidence_request,
                    },
                    now=now,
                )
            )
            wait_dec = TradeDecisionRecord(
                instrument=dossier.instrument,
                direction="NONE",
                horizon=f"cnc_{req.horizon_days}d",
                market_regime=regime,
                sector_context=f"{dossier.sector} (rank #{dossier.sector_rank})",
                opportunity_explanation=" | ".join(dossier.key_findings[:2]),
                strategy_selected=req.strategy_name,
                alternative_strategies=[
                    p.strategy_name for p in proposals if p.strategy_name != req.strategy_name
                ],
                model_predictions={"phase4_ml_hook": "statistical_baseline_only"},
                expected_gross_return_pct=req.expected_gross_return_pct,
                probability_positive=req.win_probability,
                uncertainty_pct=req.uncertainty_pct,
                expected_volatility_pct=dossier.vol_20d * 100.0,
                entry_conditions=req.entry_conditions,
                execution_method="SHADOW_CNC_PROPOSAL",
                stop_and_invalidation="; ".join(req.invalidation_conditions),
                profit_taking_conditions=req.exit_conditions,
                expected_holding_period=f"{req.horizon_days} trading days",
                estimated_transaction_costs_inr=dossier.estimated_round_trip_cost_inr,
                estimated_cost_pct=dossier.estimated_round_trip_cost_pct,
                expected_net_return_pct=req.expected_gross_return_pct
                - dossier.estimated_round_trip_cost_pct,
                risk_reward_ratio=None,
                portfolio_impact=f"Shadow wait; {req.evidence_request}",
                position_size_qty=0,
                position_notional_inr=0.0,
                risk_approved=False,
                risk_rejection_reason="awaiting_additional_evidence",
                final_decision=DecisionAction.WAIT,
                decision_rationale=req.evidence_request,
                timestamp=now,
                evidence={
                    "shadow_only": True,
                    "candidate_id": dossier.candidate_id,
                    "dossier_id": dossier.dossier_id,
                },
            )
            comp = StrategyCompetitionResult(
                instrument=dossier.instrument,
                dossier_id=dossier.dossier_id,
                candidate_id=dossier.candidate_id,
                market_regime=regime,
                proposals=proposals,
                challenges=challenges,
                winner_strategy=req.strategy_name,
                final_decision=DecisionAction.WAIT,
                decision_id=wait_dec.decision_id,
                expected_gross_return_pct=wait_dec.expected_gross_return_pct,
                estimated_cost_pct=wait_dec.estimated_cost_pct,
                expected_net_return_pct=wait_dec.expected_net_return_pct,
                rationale=req.evidence_request,
                shadow_only=True,
                timestamp=now,
                competing_buy_strategies=competing_buys,
            )
            if self._store is not None:
                self._store.record_trade_decision(wait_dec)
                self._store.save_strategy_competition(comp)
            return comp

        if not remaining_buys and wait_requests and self._policy.entry_timing.enabled:
            w_prop = wait_requests[0]
            wait_dec = TradeDecisionRecord(
                instrument=dossier.instrument,
                direction="NONE",
                horizon=f"cnc_{w_prop.horizon_days}d",
                market_regime=regime,
                sector_context=f"{dossier.sector} (rank #{dossier.sector_rank})",
                opportunity_explanation=" | ".join(dossier.key_findings[:2]),
                strategy_selected=w_prop.strategy_name,
                alternative_strategies=[
                    p.strategy_name for p in proposals if p.strategy_name != w_prop.strategy_name
                ],
                model_predictions={"phase4_ml_hook": "statistical_baseline_only"},
                expected_gross_return_pct=w_prop.expected_gross_return_pct,
                probability_positive=w_prop.win_probability,
                uncertainty_pct=w_prop.uncertainty_pct,
                expected_volatility_pct=dossier.vol_20d * 100.0,
                entry_conditions=w_prop.entry_conditions,
                execution_method="SHADOW_CNC_PROPOSAL",
                stop_and_invalidation="; ".join(w_prop.invalidation_conditions),
                profit_taking_conditions=w_prop.exit_conditions,
                expected_holding_period=f"{w_prop.horizon_days} trading days",
                estimated_transaction_costs_inr=dossier.estimated_round_trip_cost_inr,
                estimated_cost_pct=dossier.estimated_round_trip_cost_pct,
                expected_net_return_pct=w_prop.expected_gross_return_pct
                - dossier.estimated_round_trip_cost_pct,
                risk_reward_ratio=None,
                portfolio_impact=f"Entry timing WAIT; {w_prop.rejection_reason}",
                position_size_qty=0,
                position_notional_inr=0.0,
                risk_approved=False,
                risk_rejection_reason=w_prop.rejection_reason or "entry_timing_wait",
                final_decision=DecisionAction.WAIT,
                decision_rationale=w_prop.rejection_reason or "entry_timing_wait",
                timestamp=now,
                evidence={
                    "shadow_only": True,
                    "candidate_id": dossier.candidate_id,
                    "dossier_id": dossier.dossier_id,
                },
            )
            comp = StrategyCompetitionResult(
                instrument=dossier.instrument,
                dossier_id=dossier.dossier_id,
                candidate_id=dossier.candidate_id,
                market_regime=regime,
                proposals=proposals,
                challenges=challenges,
                winner_strategy=w_prop.strategy_name,
                final_decision=DecisionAction.WAIT,
                decision_id=wait_dec.decision_id,
                expected_gross_return_pct=wait_dec.expected_gross_return_pct,
                estimated_cost_pct=wait_dec.estimated_cost_pct,
                expected_net_return_pct=wait_dec.expected_net_return_pct,
                rationale=wait_dec.decision_rationale,
                shadow_only=True,
                timestamp=now,
                competing_buy_strategies=competing_buys,
            )
            if self._store is not None:
                self._store.record_trade_decision(wait_dec)
                self._store.save_strategy_competition(comp)
            return comp

        # 5. Select winning strategy OR reject cleanly
        if not remaining_buys:
            reasons = [
                p.rejection_reason or p.withdrawn_reason
                for p in proposals
                if (p.rejection_reason or p.withdrawn_reason)
            ]
            summary = "No strategy proposed BUY: " + (
                " | ".join(reasons[:3]) or "insufficient edge"
            )
            rej_dec = TradeDecisionRecord(
                instrument=dossier.instrument,
                direction="NONE",
                horizon="none",
                market_regime=regime,
                sector_context=f"{dossier.sector} (rank #{dossier.sector_rank})",
                opportunity_explanation=" | ".join(dossier.key_findings[:2]),
                strategy_selected="NONE",
                alternative_strategies=[p.strategy_name for p in proposals],
                model_predictions={"phase4_ml_hook": "statistical_baseline_only"},
                expected_gross_return_pct=0.0,
                probability_positive=0.0,
                uncertainty_pct=dossier.uncertainty * 100.0,
                expected_volatility_pct=dossier.vol_20d * 100.0,
                execution_method="SHADOW_CNC_PROPOSAL",
                stop_and_invalidation="; ".join(dossier.invalidation_conditions),
                estimated_transaction_costs_inr=dossier.estimated_round_trip_cost_inr,
                estimated_cost_pct=dossier.estimated_round_trip_cost_pct,
                expected_net_return_pct=-dossier.estimated_round_trip_cost_pct,
                portfolio_impact="Shadow rejected — 0 capital allocated",
                risk_approved=False,
                risk_rejection_reason="no_strategy_proposal_survived",
                final_decision=DecisionAction.REJECT,
                decision_rationale=summary,
                timestamp=now,
                evidence={
                    "shadow_only": True,
                    "candidate_id": dossier.candidate_id,
                    "dossier_id": dossier.dossier_id,
                },
            )
            comp = StrategyCompetitionResult(
                instrument=dossier.instrument,
                dossier_id=dossier.dossier_id,
                candidate_id=dossier.candidate_id,
                market_regime=regime,
                proposals=proposals,
                challenges=challenges,
                winner_strategy="NONE",
                final_decision=DecisionAction.REJECT,
                decision_id=rej_dec.decision_id,
                expected_gross_return_pct=0.0,
                estimated_cost_pct=dossier.estimated_round_trip_cost_pct,
                expected_net_return_pct=-dossier.estimated_round_trip_cost_pct,
                rationale=summary,
                shadow_only=True,
                timestamp=now,
                competing_buy_strategies=competing_buys,
            )
            if self._store is not None:
                self._store.record_trade_decision(rej_dec)
                self._store.save_strategy_competition(comp)
            await self._emit_decision_event(rej_dec, comp, now)
            return comp

        winner = remaining_buys[0]

        # 5b. Structured Challenge Policy Enforcement (Phase 3.6)
        (
            chal_decisions,
            chal_vetoed,
            chal_veto_reason,
            chal_req_ev,
            chal_ev_reason,
            chal_ev_bump,
            chal_conf_scale,
            chal_size_scale,
        ) = evaluate_challenge_policy(
            winner_strategy=winner.strategy_name,
            challenges=challenges,
            dossier=dossier,
            cfg=self._policy.challenge,
        )
        winner_has_challenge = any(d.targeted_winner for d in chal_decisions)

        if self._policy.challenge.enabled and chal_req_ev and not chal_vetoed:
            wait_dec = TradeDecisionRecord(
                instrument=dossier.instrument,
                direction="NONE",
                horizon=f"cnc_{winner.horizon_days}d",
                market_regime=regime,
                sector_context=f"{dossier.sector} (rank #{dossier.sector_rank})",
                opportunity_explanation=" | ".join(dossier.key_findings[:2]),
                strategy_selected=winner.strategy_name,
                alternative_strategies=[
                    p.strategy_name for p in proposals if p.strategy_name != winner.strategy_name
                ],
                model_predictions={"phase4_ml_hook": "statistical_baseline_only"},
                expected_gross_return_pct=winner.expected_gross_return_pct,
                probability_positive=winner.win_probability,
                uncertainty_pct=winner.uncertainty_pct,
                expected_volatility_pct=dossier.vol_20d * 100.0,
                entry_conditions=winner.entry_conditions,
                execution_method="SHADOW_CNC_PROPOSAL",
                stop_and_invalidation="; ".join(winner.invalidation_conditions),
                profit_taking_conditions=winner.exit_conditions,
                expected_holding_period=f"{winner.horizon_days} trading days",
                estimated_transaction_costs_inr=dossier.estimated_round_trip_cost_inr,
                estimated_cost_pct=dossier.estimated_round_trip_cost_pct,
                expected_net_return_pct=winner.expected_gross_return_pct
                - dossier.estimated_round_trip_cost_pct,
                risk_reward_ratio=None,
                portfolio_impact=f"Challenge REQUIRE_ADDITIONAL_EVIDENCE: {chal_ev_reason}",
                position_size_qty=0,
                position_notional_inr=0.0,
                risk_approved=False,
                risk_rejection_reason="challenge_require_additional_evidence",
                final_decision=DecisionAction.WAIT,
                decision_rationale=(
                    f"Challenge policy REQUIRE_ADDITIONAL_EVIDENCE: {chal_ev_reason}"
                ),
                timestamp=now,
                evidence={
                    "shadow_only": True,
                    "candidate_id": dossier.candidate_id,
                    "dossier_id": dossier.dossier_id,
                    "challenge_decisions": [d.to_dict() for d in chal_decisions],
                },
            )
            comp = StrategyCompetitionResult(
                instrument=dossier.instrument,
                dossier_id=dossier.dossier_id,
                candidate_id=dossier.candidate_id,
                market_regime=regime,
                proposals=proposals,
                challenges=challenges,
                challenge_decisions=chal_decisions,
                competing_buy_strategies=competing_buys,
                winner_strategy=winner.strategy_name,
                final_decision=DecisionAction.WAIT,
                decision_id=wait_dec.decision_id,
                expected_gross_return_pct=wait_dec.expected_gross_return_pct,
                estimated_cost_pct=wait_dec.estimated_cost_pct,
                expected_net_return_pct=wait_dec.expected_net_return_pct,
                rationale=wait_dec.decision_rationale,
                shadow_only=True,
                timestamp=now,
            )
            if self._store is not None:
                self._store.record_trade_decision(wait_dec)
                self._store.save_strategy_competition(comp)
            return comp

        if self._policy.challenge.enabled:
            winner.confidence = max(0.05, winner.confidence * chal_conf_scale)

        # 6. Empirical Calibration (Phase 3.6) / Phase 4 ML hook + Sizing & Cost-Adjusted EV Gate
        ml_info: dict[str, Any] = {"phase4_ml_hook": "statistical_baseline_only"}
        if self._calibrator is not None and self._policy.use_calibrated_probabilities:
            raw_p = winner.win_probability
            raw_ev = winner.expected_gross_return_pct
            p_cal, ev_cal, emp_ev_cal = self._calibrator.predict_proposal(
                proposal=winner,
                dossier=dossier,
                market_state=ms,
                has_winner_challenge=winner_has_challenge,
            )
            winner.win_probability = p_cal
            winner.confidence = max(0.05, min(0.95, p_cal * chal_conf_scale))
            winner.expected_gross_return_pct = ev_cal
            winner.uncertainty_pct = (1.0 - winner.confidence) * 100.0
            ml_info = {
                "calibrator": self._calibrator.method_name,
                "raw_win_probability": round(raw_p, 4),
                "calibrated_win_probability": round(p_cal, 4),
                "raw_gross_ev_pct": round(raw_ev, 4),
                "calibrated_gross_ev_pct": round(ev_cal, 4),
                "empirical_payoff_ev_pct": round(emp_ev_cal, 4),
            }
        if self._predictor is not None:
            forecast = self._predictor.predict(dossier, regime)
            if forecast is not None:
                ml_info = forecast.to_dict()

        # Shadow position budget (Phase 3.6 raises lot size & cap cleanly when economics enabled)
        econ = self._policy.economics
        max_slot_frac = econ.max_slot_fraction if econ.enabled else 0.15
        vol_scale = min(1.0, 0.22 / max(0.12, dossier.vol_20d))
        target_budget = min(self._ref_notional, self._capital_inr * max_slot_frac) * vol_scale
        if econ.enabled:
            target_budget = max(econ.min_viable_notional_inr * 0.9, target_budget)
        target_budget *= chal_size_scale
        target_budget = min(target_budget, self._capital_inr * max_slot_frac)

        cost_inr, cost_pct, prop_qty = estimate_delivery_round_trip_cost(
            entry_price=winner.entry_price,
            exit_price=winner.target_price,
            notional_inr=max(winner.entry_price, target_budget),
            slippage_bps_per_side=dossier.estimated_slippage_bps,
        )
        # Ensure we use >= 1 share only if single share fits max portfolio slot budget
        if winner.entry_price > self._capital_inr * max_slot_frac:
            prop_qty = 0
            cost_inr = dossier.estimated_round_trip_cost_inr
            cost_pct = dossier.estimated_round_trip_cost_pct

        prop_notional = prop_qty * winner.entry_price
        net_ret_pct = winner.expected_gross_return_pct - cost_pct
        target_reward_net = (
            winner.target_return_pct or winner.expected_gross_return_pct
        ) - cost_pct
        rr_ratio = target_reward_net / max(winner.expected_risk_pct, 0.25)
        eff_min_net = self._min_net_ret + (chal_ev_bump if self._policy.challenge.enabled else 0.0)

        gate_failures: list[str] = []
        if self._policy.challenge.enabled and chal_vetoed:
            gate_failures.append(chal_veto_reason)
        if prop_qty <= 0:
            gate_failures.append(
                f"share_price_exceeds_{max_slot_frac:.0%}_cap:{winner.entry_price:.2f}"
            )
        if econ.enabled and prop_notional < econ.min_viable_notional_inr:
            gate_failures.append(
                f"below_min_viable_notional:Rs{prop_notional:.0f}<Rs{econ.min_viable_notional_inr:.0f}"
            )
        if econ.enabled and cost_pct > econ.max_cost_pct:
            gate_failures.append(
                f"cost_drag_above_ceiling:{cost_pct:.2f}%>{econ.max_cost_pct:.2f}%"
            )
        if net_ret_pct < eff_min_net:
            gate_failures.append(
                f"net_ev_below_hurdle:{net_ret_pct:+.2f}%<{eff_min_net:.2f}% (cost={cost_pct:.2f}%)"
            )
        if rr_ratio < self._min_rr:
            gate_failures.append(f"risk_reward_below_min:{rr_ratio:.2f}<{self._min_rr:.2f}")
        if winner.uncertainty_pct > self._max_uncertainty_pct:
            gate_failures.append(
                f"uncertainty_too_high:{winner.uncertainty_pct:.1f}%>{self._max_uncertainty_pct:.1f}%"
            )
        if ms is not None and ms.data_quality.health_status == "OUTAGE":
            gate_failures.append("market_data_outage")
        if self._risk_manager is not None and prop_qty > 0:
            tok = resolve_upstox_token(dossier.instrument) or dossier.instrument
            verdict = self._risk_manager.validate_order(
                instrument_token=tok,
                side="BUY",
                quantity=prop_qty,
                price=winner.entry_price,
                stop_price=winner.stop_loss_price,
                equity=self._capital_inr,
            )
            if not verdict.approved:
                gate_failures.append(f"risk_manager_rejected:{verdict.reason}")

        risk_ok = len(gate_failures) == 0
        final_action = DecisionAction.BUY if risk_ok else DecisionAction.REJECT
        rationale = (
            f"Winner={winner.strategy_name} (adj_score={winner.adjusted_score:.3f}, "
            f"gross={winner.expected_gross_return_pct:+.2f}%, cost={cost_pct:.2f}%, "
            f"net_ev={net_ret_pct:+.2f}%, R:R={rr_ratio:.2f}); challenges={len(challenges)}"
        )
        if gate_failures:
            rationale += f" | REJECTED: {'; '.join(gate_failures)}"

        decision = TradeDecisionRecord(
            instrument=dossier.instrument,
            direction="LONG" if risk_ok else "NONE",
            horizon=f"cnc_{winner.horizon_days}d",
            market_regime=regime,
            sector_context=(
                f"{dossier.sector} (rank #{dossier.sector_rank}, "
                f"RS21={dossier.rs_vs_sector_21d_pct:+.1f}%)"
            ),
            opportunity_explanation=" | ".join(dossier.key_findings[:2]),
            strategy_selected=winner.strategy_name,
            alternative_strategies=[
                p.strategy_name for p in proposals if p.strategy_name != winner.strategy_name
            ],
            model_predictions=ml_info,
            expected_gross_return_pct=winner.expected_gross_return_pct,
            probability_positive=winner.win_probability,
            uncertainty_pct=winner.uncertainty_pct,
            expected_volatility_pct=dossier.vol_20d * 100.0,
            entry_conditions=winner.entry_conditions,
            execution_method="SHADOW_CNC_PROPOSAL",
            stop_and_invalidation="; ".join(winner.invalidation_conditions),
            profit_taking_conditions=winner.exit_conditions,
            expected_holding_period=f"{winner.horizon_days} trading days",
            estimated_transaction_costs_inr=cost_inr,
            estimated_cost_pct=cost_pct,
            expected_net_return_pct=net_ret_pct,
            risk_reward_ratio=rr_ratio,
            portfolio_impact=(
                f"Shadow notional Rs {prop_notional:,.0f} "
                f"({prop_notional / self._capital_inr:.1%} of capital), "
                f"avg portfolio corr={dossier.avg_corr_to_portfolio_63d:.2f}"
            ),
            position_size_qty=prop_qty if risk_ok else 0,
            position_notional_inr=prop_notional if risk_ok else 0.0,
            risk_approved=risk_ok,
            risk_rejection_reason="; ".join(gate_failures),
            final_decision=final_action,
            decision_rationale=rationale,
            timestamp=now,
            evidence={
                "shadow_only": True,
                "candidate_id": dossier.candidate_id,
                "dossier_id": dossier.dossier_id,
                "entry_price": winner.entry_price,
                "stop_loss_price": winner.stop_loss_price,
                "target_price": winner.target_price,
                "challenges": [c.to_dict() for c in challenges],
                "challenge_decisions": [d.to_dict() for d in chal_decisions],
                "competing_buy_strategies": competing_buys,
                "competing_stances": {p.strategy_name: p.stance.value for p in proposals},
            },
        )

        comp = StrategyCompetitionResult(
            instrument=dossier.instrument,
            dossier_id=dossier.dossier_id,
            candidate_id=dossier.candidate_id,
            market_regime=regime,
            proposals=proposals,
            challenges=challenges,
            challenge_decisions=chal_decisions,
            competing_buy_strategies=competing_buys,
            winner_strategy=winner.strategy_name,
            final_decision=final_action,
            decision_id=decision.decision_id,
            expected_gross_return_pct=winner.expected_gross_return_pct,
            estimated_cost_pct=cost_pct,
            expected_net_return_pct=net_ret_pct,
            rationale=rationale,
            shadow_only=True,
            timestamp=now,
        )

        if self._store is not None:
            self._store.record_trade_decision(decision)
            self._store.save_strategy_competition(comp)
            ev_snap = {
                "market_regime": regime,
                "regime_substate": getattr(ms, "regime_substate", "STANDARD") if ms else "STANDARD",
                "regime_confidence": ms.regime_confidence if ms else 0.5,
                "vol_20d": dossier.vol_20d,
                "trend_r2_63d": dossier.trend_r2_63d,
                "adx_proxy_14": dossier.adx_proxy_14,
                "rs_vs_nifty_21d_pct": dossier.rs_vs_nifty_21d_pct,
                "rs_vs_sector_21d_pct": dossier.rs_vs_sector_21d_pct,
                "ext_atr_sma20": dossier.extension_atr_sma20,
                "pullback_from_20d_high_pct": dossier.pullback_from_20d_high_pct,
                "avg_daily_turnover_inr": dossier.avg_daily_turnover_inr,
                "challenges": [c.to_dict() for c in challenges],
                "challenge_decisions": [d.to_dict() for d in chal_decisions],
                "competing_buy_strategies": competing_buys,
                "competing_stances": {p.strategy_name: p.stance.value for p in proposals},
                "gate_failures": list(gate_failures),
            }
            self._store.upsert_shadow_outcome(
                ShadowOutcomeRecord(
                    decision_id=decision.decision_id,
                    instrument=dossier.instrument,
                    strategy_selected=winner.strategy_name,
                    final_decision=final_action.value,
                    market_regime=regime,
                    entry_price=winner.entry_price,
                    stop_loss_price=winner.stop_loss_price,
                    target_price=winner.target_price,
                    horizon_days=winner.horizon_days,
                    proposed_qty=prop_qty if risk_ok else 0,
                    predicted_gross_return_pct=winner.expected_gross_return_pct,
                    predicted_net_return_pct=net_ret_pct,
                    estimated_cost_pct=cost_pct,
                    decision_timestamp=now,
                    latest_price=winner.entry_price,
                    evaluated_at=now,
                    outcome_status=(
                        ShadowOutcomeStatus.OPEN if risk_ok else ShadowOutcomeStatus.NO_TRADE
                    ),
                    close_reason="" if risk_ok else "; ".join(gate_failures),
                    lifecycle_stage=(
                        ShadowLifecycleStage.PROPOSED if risk_ok else ShadowLifecycleStage.REJECTED
                    ),
                    target_return_pct=winner.target_return_pct or winner.expected_gross_return_pct,
                    win_probability=winner.win_probability,
                    confidence=winner.confidence,
                    slippage_bps_per_side=dossier.estimated_slippage_bps,
                    evidence_snapshot=ev_snap,
                    trailing_stop_atr=econ.trailing_stop_atr if econ.enabled else 0.0,
                    trailing_activation_atr=econ.trailing_activation_atr if econ.enabled else 1.5,
                    atr_14_at_entry=dossier.atr_14,
                )
            )

        if risk_ok:
            self._tracked[dossier.instrument] = _TrackedDecision(
                decision=decision,
                dossier=dossier,
                proposal=winner,
                competition=comp,
            )

        await self._emit_decision_event(decision, comp, now)
        return comp

    async def _emit_decision_event(
        self,
        decision: TradeDecisionRecord,
        comp: StrategyCompetitionResult,
        now: datetime,
    ) -> None:
        await self._bus.publish(
            build_event(
                EventType.TRADE_DECISION_PROPOSED,
                source_agent=self.name,
                instrument=decision.instrument,
                priority=(
                    EventPriority.HIGH
                    if decision.final_decision == DecisionAction.BUY
                    else EventPriority.NORMAL
                ),
                dedup_key=f"dec:{decision.decision_id}",
                ttl_seconds=900.0,
                payload={
                    "decision_id": decision.decision_id,
                    "instrument": decision.instrument,
                    "final_decision": decision.final_decision.value,
                    "strategy_selected": decision.strategy_selected,
                    "expected_net_return_pct": decision.expected_net_return_pct,
                    "competition_id": comp.competition_id,
                    "shadow_only": True,
                },
                now=now,
            )
        )
