"""Regime-Adaptive Dual-Sleeve Portfolio Allocator.

Combines two complementary, causally governed equity alpha sleeves with a dynamic
Gold Safe-Haven Risk-Parity sleeve:
1. Core Sleeve: ``VolScaledMomentumStrategy`` (monthly cross-sectional leaders)
2. Tactical Sleeve: ``PortfolioBreakoutStrategy`` (50H/30L causal trend breakouts)
3. Defensive Sleeve: ``GOLDBEES.NS`` inverse-volatility risk parity + Cash

Regime-conditioned capital allocation:
- ``TRENDING_BULL``: allocates ``momentum_sleeve_weight`` to Momentum + remainder to Breakout
- ``HIGH_VOL_BULL`` / ``CAUTIOUS_SIDEWAYS``: shifts +10% weight toward steadier Momentum leaders
  and expands Gold safe-haven via inverse-volatility parity
- ``CONFIRMED_BEAR``: exits all equities immediately; parks up to 70% in trending Gold ETF
"""

from __future__ import annotations

from strategies.portfolio.base import (
    PortfolioContext,
    PortfolioStrategy,
    RebalanceDecision,
    classify_macro_allocation,
)
from strategies.portfolio.trend_breakout import PortfolioBreakoutStrategy
from strategies.portfolio.vol_scaled_momentum import VolScaledMomentumStrategy


class RegimeAdaptivePortfolioStrategy(PortfolioStrategy):
    """Multi-sleeve quantitative portfolio dynamically allocated by macro regime."""

    name = "regime_adaptive_portfolio"

    def __init__(
        self,
        *,
        momentum_sleeve_weight: float = 0.75,
        top_n_momentum: int = 8,
        exit_rank_momentum: int = 20,
        top_n_breakout: int = 4,
        rebalance_days: int = 21,
        gold_base_weight: float = 0.40,
        use_dynamic_gold: bool = True,
        crash_vol_threshold: float = 0.28,
        bear_sma_buffer: float = 0.96,
        bear_6m_threshold: float = -0.04,
    ) -> None:
        if not 0.0 <= momentum_sleeve_weight <= 1.0:
            raise ValueError("momentum_sleeve_weight must be in [0.0, 1.0]")
        self.momentum_sleeve_weight = momentum_sleeve_weight
        self.top_n_momentum = top_n_momentum
        self.exit_rank_momentum = exit_rank_momentum
        self.top_n_breakout = top_n_breakout
        self.rebalance_days = rebalance_days
        self.gold_base_weight = gold_base_weight
        self.use_dynamic_gold = use_dynamic_gold
        self.crash_vol_threshold = crash_vol_threshold
        self.bear_sma_buffer = bear_sma_buffer
        self.bear_6m_threshold = bear_6m_threshold

        self._momentum = VolScaledMomentumStrategy(
            top_n=top_n_momentum,
            exit_rank=exit_rank_momentum,
            rebalance_days=rebalance_days,
            gold_base_weight=gold_base_weight,
            use_dynamic_gold=use_dynamic_gold,
            crash_vol_threshold=crash_vol_threshold,
            bear_sma_buffer=bear_sma_buffer,
            bear_6m_threshold=bear_6m_threshold,
        )
        self._breakout = PortfolioBreakoutStrategy(
            top_n=top_n_breakout,
            rebalance_days=rebalance_days,
            gold_base_weight=gold_base_weight,
            use_dynamic_gold=use_dynamic_gold,
            crash_vol_threshold=crash_vol_threshold,
            bear_sma_buffer=bear_sma_buffer,
            bear_6m_threshold=bear_6m_threshold,
        )
        self.warmup_bars = max(self._momentum.warmup_bars, self._breakout.warmup_bars)
        self._was_bear = False

    def reset(self) -> None:
        self._momentum.reset()
        self._breakout.reset()
        self._was_bear = False

    def decide(self, ctx: PortfolioContext) -> RebalanceDecision:
        macro = classify_macro_allocation(
            bench_closes=ctx.benchmark_closes,
            safe_haven_closes=ctx.safe_haven_closes,
            gold_base_weight=self.gold_base_weight,
            use_dynamic_gold=self.use_dynamic_gold,
            crash_vol_threshold=self.crash_vol_threshold,
            bear_sma_buffer=self.bear_sma_buffer,
            bear_6m_threshold=self.bear_6m_threshold,
        )
        safe = ctx.safe_haven_symbol
        held_eq = {s for s in ctx.positions if s != safe}
        is_rebal = (ctx.eval_bar_index % self.rebalance_days) == 0

        if macro.is_bear:
            just_bear = not self._was_bear
            self._was_bear = True
            targets: dict[str, float] = {}
            if safe and macro.gold_budget > 0:
                targets[safe] = macro.gold_budget
            return RebalanceDecision(
                target_weights=targets,
                should_rebalance=bool(just_bear or held_eq or is_rebal),
                force_exit_symbols=held_eq,
                regime=macro.regime,
                rationale=f"CONFIRMED_BEAR: liquidating sleeves, gold={macro.gold_budget:.0%}",
                metadata={"mom_share": 0.0, "brk_share": 0.0, "gold_budget": macro.gold_budget},
            )

        self._was_bear = False
        if not is_rebal:
            return RebalanceDecision(
                target_weights={},
                should_rebalance=False,
                force_exit_symbols=set(),
                regime=macro.regime,
                rationale="Holding combined sleeves between scheduled rebalances",
            )

        # Regime-conditioned sleeve split.
        if macro.regime == "TRENDING_BULL":
            mom_share = self.momentum_sleeve_weight
        else:
            mom_share = min(0.90, self.momentum_sleeve_weight + 0.10)
        brk_share = max(0.0, 1.0 - mom_share)

        mom_budget = macro.eq_budget * mom_share
        brk_budget = macro.eq_budget * brk_share

        mom_weights, mom_meta = self._momentum.compute_target_equity_weights(ctx, mom_budget)
        brk_weights, brk_exits = (
            self._breakout.compute_target_equity_weights(ctx, brk_budget)
            if brk_budget > 0.02
            else ({}, set())
        )

        merged: dict[str, float] = dict(mom_weights)
        for sym, w in brk_weights.items():
            merged[sym] = merged.get(sym, 0.0) + w

        # Only force-exit breakout stocks not retained by the momentum sleeve.
        clean_exits = {s for s in brk_exits if s not in merged}

        if safe and macro.gold_budget > 0:
            unalloc = max(0.0, macro.eq_budget - sum(merged.values()))
            merged[safe] = min(0.70, macro.gold_budget + 0.5 * unalloc)

        return RebalanceDecision(
            target_weights=merged,
            should_rebalance=True,
            force_exit_symbols=clean_exits,
            regime=macro.regime,
            rationale=(
                f"{macro.regime}: mom={mom_share:.0%}({len(mom_meta['selected'])}) + "
                f"brk={brk_share:.0%}({len(brk_weights)}) + gold={merged.get(safe or '', 0.0):.0%}"
            ),
            metadata={
                "mom_share": mom_share,
                "brk_share": brk_share,
                "gold_budget": merged.get(safe or "", 0.0),
            },
        )
