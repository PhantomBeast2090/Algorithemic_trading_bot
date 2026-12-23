"""Explicit Phase 3.6 structural policy configuration & ablation presets.

Default ``phase3_5_baseline()`` disables all Phase 3.6 modifications so the
immutable Phase 3.5 baseline behavior reproduces identically without changing
any default execution or test expectation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class ChallengePolicyAction(StrEnum):
    """Structured enforcement outcomes for cross-strategy challenges in Loop D."""

    HARD_VETO = "HARD_VETO"
    REQUIRE_ADDITIONAL_EVIDENCE = "REQUIRE_ADDITIONAL_EVIDENCE"
    INCREASE_REQUIRED_EXPECTED_RETURN = "INCREASE_REQUIRED_EXPECTED_RETURN"
    REDUCE_CONFIDENCE = "REDUCE_CONFIDENCE"
    ALLOW_WITH_RESTRICTIONS = "ALLOW_WITH_RESTRICTIONS"
    NO_ACTION = "NO_ACTION"


@dataclass(slots=True, frozen=True)
class ChallengePolicyConfig:
    """Rules converting informative Loop D cross-strategy challenges into actions."""

    enabled: bool = False
    veto_unconfirmed_resistance: bool = True
    request_evidence_before_veto: bool = True
    veto_weak_sector_and_laggard: bool = True
    weak_sector_ev_bump_pct: float = 0.75
    weak_sector_conf_scale: float = 0.80
    stretch_veto_sma20_pct: float = 8.0
    stretch_veto_sma50_pct: float = 15.0
    stretch_ev_bump_pct: float = 0.50
    stretch_size_scale: float = 0.75
    stretch_conf_scale: float = 0.85
    ignore_non_winner_challenges: bool = True


@dataclass(slots=True, frozen=True)
class EntryTimingConfig:
    """Pullback, consolidation, breakout-retest, and ATR-extension entry gates."""

    enabled: bool = False
    # controlled_retracement | consolidation_tight | breakout_retest | atr_extension_band
    mode: str = "controlled_retracement"
    min_ext_atr_sma20: float = 0.25
    max_ext_atr_sma20: float = 2.40
    max_ext_atr_sma50: float = 4.50
    min_pb_from_20d_high_pct: float = -6.5
    max_pb_from_20d_high_pct: float = -1.2
    min_resistance_headroom_pct: float = 1.2
    require_volume_near_resistance: bool = True
    emit_wait_when_extended: bool = True


@dataclass(slots=True, frozen=True)
class RegimePolicyConfig:
    """Responsive multi-factor Loop B substate & strategy-role alignment rules."""

    enabled: bool = False
    ema_prior_weight: float = 0.15
    instant_override_on_stress: bool = True
    allow_mr_in_vol_recovery: bool = True
    differentiate_rs_vs_momentum: bool = True


@dataclass(slots=True, frozen=True)
class TradeEconomicsConfig:
    """CNC lot sizing, statutory cost ceiling, stop geometry & holding horizons."""

    enabled: bool = False
    reference_notional_inr: float = 15_000.0
    min_viable_notional_inr: float = 0.0
    max_slot_fraction: float = 0.15
    max_cost_pct: float = 99.0
    trend_stop_atr_mult: float = 1.8
    trend_min_stop_pct: float = 2.5
    rs_stop_atr_mult: float = 2.0
    trend_horizon_days: int = 20
    rs_horizon_days: int = 21
    breakout_horizon_days: int = 15
    breakout_target_atr_mult: float = 3.0
    mr_horizon_days: int = 7
    mr_stop_atr_mult: float = 1.5
    target_scale: float = 1.0
    trailing_stop_atr: float = 0.0
    trailing_activation_atr: float = 1.5


@dataclass(slots=True, frozen=True)
class StructuralPolicyConfig:
    """Combined Phase 3.6 experimental configuration across Loops B, C, D & Evaluator."""

    name: str = "phase3_5_baseline"
    challenge: ChallengePolicyConfig = field(default_factory=ChallengePolicyConfig)
    entry_timing: EntryTimingConfig = field(default_factory=EntryTimingConfig)
    regime: RegimePolicyConfig = field(default_factory=RegimePolicyConfig)
    economics: TradeEconomicsConfig = field(default_factory=TradeEconomicsConfig)
    use_calibrated_probabilities: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def phase3_5_baseline(cls) -> StructuralPolicyConfig:
        """Exact immutable Phase 3.5 baseline settings."""
        return cls(name="A_phase3_5_baseline")

    @classmethod
    def phase3_6_challenge_only(cls) -> StructuralPolicyConfig:
        return cls(
            name="B_challenge_enforcement_only",
            challenge=ChallengePolicyConfig(enabled=True),
        )

    @classmethod
    def phase3_6_entry_only(cls, mode: str = "controlled_retracement") -> StructuralPolicyConfig:
        return cls(
            name=f"C_entry_timing_{mode}",
            entry_timing=EntryTimingConfig(enabled=True, mode=mode),
        )

    @classmethod
    def phase3_6_regime_only(cls) -> StructuralPolicyConfig:
        return cls(
            name="D_regime_intelligence_only",
            regime=RegimePolicyConfig(enabled=True),
        )

    @classmethod
    def phase3_6_economics_only(
        cls,
        *,
        reference_notional_inr: float = 25_000.0,
        min_viable_notional_inr: float = 20_000.0,
        max_slot_fraction: float = 0.25,
        max_cost_pct: float = 0.80,
        trend_stop_atr_mult: float = 2.5,
        trend_min_stop_pct: float = 3.5,
        rs_stop_atr_mult: float = 2.5,
        trend_horizon_days: int = 30,
        rs_horizon_days: int = 30,
        breakout_horizon_days: int = 20,
        breakout_target_atr_mult: float = 3.0,
        mr_horizon_days: int = 10,
        mr_stop_atr_mult: float = 2.0,
        target_scale: float = 1.25,
        trailing_stop_atr: float = 0.0,
        trailing_activation_atr: float = 1.5,
        name: str = "E_trade_economics_only",
    ) -> StructuralPolicyConfig:
        return cls(
            name=name,
            economics=TradeEconomicsConfig(
                enabled=True,
                reference_notional_inr=reference_notional_inr,
                min_viable_notional_inr=min_viable_notional_inr,
                max_slot_fraction=max_slot_fraction,
                max_cost_pct=max_cost_pct,
                trend_stop_atr_mult=trend_stop_atr_mult,
                trend_min_stop_pct=trend_min_stop_pct,
                rs_stop_atr_mult=rs_stop_atr_mult,
                trend_horizon_days=trend_horizon_days,
                rs_horizon_days=rs_horizon_days,
                breakout_horizon_days=breakout_horizon_days,
                breakout_target_atr_mult=breakout_target_atr_mult,
                mr_horizon_days=mr_horizon_days,
                mr_stop_atr_mult=mr_stop_atr_mult,
                target_scale=target_scale,
                trailing_stop_atr=trailing_stop_atr,
                trailing_activation_atr=trailing_activation_atr,
            ),
        )

    @classmethod
    def phase3_6_combined(
        cls,
        *,
        use_calibrated_probabilities: bool = False,
        entry_mode: str = "controlled_retracement",
        trailing_stop_atr: float = 0.0,
    ) -> StructuralPolicyConfig:
        return cls(
            name="F_combined_structural_repairs",
            challenge=ChallengePolicyConfig(enabled=True),
            entry_timing=EntryTimingConfig(enabled=True, mode=entry_mode),
            regime=RegimePolicyConfig(enabled=True),
            economics=cls.phase3_6_economics_only(
                trailing_stop_atr=trailing_stop_atr,
            ).economics,
            use_calibrated_probabilities=use_calibrated_probabilities,
        )
