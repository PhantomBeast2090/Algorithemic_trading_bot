"""Portfolio Donchian Channel Breakout Strategy with Gold Risk-Parity Overlay.

Hypothesis:
  Cross-sectional multi-asset 50-day high breakouts filtered by 200-SMA trend,
  exited asymmetrically at a 30-day low (strictly causal prior-bar channels),
  sized by inverse volatility across pooled capital, and paired with Gold risk
  parity outperform siloed single-stock Donchian backtests by eliminating idle-cash
  fragmentation and small-lot fee drag.
"""

from __future__ import annotations

from strategies.portfolio.base import (
    PortfolioContext,
    PortfolioStrategy,
    RebalanceDecision,
    annualized_vol,
    classify_macro_allocation,
    pct_return_skip,
    prior_max,
    prior_min,
    sma,
)


class PortfolioBreakoutStrategy(PortfolioStrategy):
    """Multi-stock causal 50H/30L breakout with Gold risk-parity overlay."""

    name = "portfolio_breakout"

    def __init__(
        self,
        *,
        top_n: int = 6,
        entry_high_period: int = 50,
        exit_low_period: int = 30,
        trend_sma_period: int = 200,
        rebalance_days: int = 21,
        gold_base_weight: float = 0.40,
        use_dynamic_gold: bool = True,
        gold_sma_period: int = 100,
        crash_vol_threshold: float = 0.28,
        bear_sma_buffer: float = 0.96,
        bear_6m_threshold: float = -0.04,
        max_equity_alloc: float = 0.98,
    ) -> None:
        if top_n < 1:
            raise ValueError("top_n must be >= 1")
        if exit_low_period >= entry_high_period:
            raise ValueError("exit_low_period must be < entry_high_period")
        if rebalance_days < 1:
            raise ValueError("rebalance_days must be >= 1")
        self.top_n = top_n
        self.entry_high_period = entry_high_period
        self.exit_low_period = exit_low_period
        self.trend_sma_period = trend_sma_period
        self.rebalance_days = rebalance_days
        self.gold_base_weight = gold_base_weight
        self.use_dynamic_gold = use_dynamic_gold
        self.gold_sma_period = gold_sma_period
        self.crash_vol_threshold = crash_vol_threshold
        self.bear_sma_buffer = bear_sma_buffer
        self.bear_6m_threshold = bear_6m_threshold
        self.max_equity_alloc = max_equity_alloc
        self.warmup_bars = max(entry_high_period + 2, trend_sma_period, 200)
        self._was_bear = False

    def reset(self) -> None:
        self._was_bear = False

    def compute_target_equity_weights(
        self, ctx: PortfolioContext, eq_budget: float
    ) -> tuple[dict[str, float], set[str]]:
        """Determine kept breakouts, channel exits, and ranked new breakouts."""
        safe = ctx.safe_haven_symbol
        held_eq = [s for s in ctx.positions if s != safe]
        exits: set[str] = set()
        kept: list[str] = []

        for sym in held_eq:
            closes = ctx.closes.get(sym, [])
            lows = ctx.lows.get(sym, [])
            ch_low = prior_min(lows, self.exit_low_period)
            if ch_low is not None and closes and closes[-1] < ch_low:
                exits.add(sym)
            else:
                kept.append(sym)

        if eq_budget <= 0.05:
            return {}, set(held_eq)

        open_slots = max(0, self.top_n - len(kept))
        candidates: list[tuple[float, str]] = []
        if open_slots > 0:
            kept_set = set(kept)
            for sym in ctx.universe_symbols:
                if sym in kept_set or sym in exits:
                    continue
                closes = ctx.closes.get(sym, [])
                highs = ctx.highs.get(sym, [])
                ch_high = prior_max(highs, self.entry_high_period)
                sma_ref = sma(closes, self.trend_sma_period)
                r6 = pct_return_skip(closes, 126, skip=0)
                v63 = annualized_vol(closes, 63)
                if (
                    ch_high is not None
                    and sma_ref is not None
                    and r6 is not None
                    and v63 is not None
                    and v63 > 0
                    and closes[-1] > ch_high
                    and closes[-1] > sma_ref
                ):
                    candidates.append((r6 / v63, sym))

        candidates.sort(key=lambda item: (-item[0], item[1]))
        added = [sym for _, sym in candidates[:open_slots]]
        desired = kept + added
        if not desired:
            return {}, exits

        inv_vols = {
            sym: 1.0 / max(annualized_vol(ctx.closes.get(sym, []), 63) or 0.25, 0.12)
            for sym in desired
        }
        tot_iv = sum(inv_vols.values())
        weights = {sym: eq_budget * (inv_vols[sym] / tot_iv) for sym in desired}
        return weights, exits

    def decide(self, ctx: PortfolioContext) -> RebalanceDecision:
        macro = classify_macro_allocation(
            bench_closes=ctx.benchmark_closes,
            safe_haven_closes=ctx.safe_haven_closes,
            gold_base_weight=self.gold_base_weight,
            use_dynamic_gold=self.use_dynamic_gold,
            gold_sma_period=self.gold_sma_period,
            crash_vol_threshold=self.crash_vol_threshold,
            bear_sma_buffer=self.bear_sma_buffer,
            bear_6m_threshold=self.bear_6m_threshold,
            max_total_alloc=self.max_equity_alloc,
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
                rationale=f"CONFIRMED_BEAR: exit breakouts, gold={macro.gold_budget:.0%}",
            )

        self._was_bear = False
        eq_weights, exits = self.compute_target_equity_weights(ctx, macro.eq_budget)
        has_new_entry = any(sym not in ctx.positions for sym in eq_weights)

        # Act daily on causal breakout entries/exits, and adjust Gold cleanly on rebalance/exit.
        should_act = bool(exits or has_new_entry or is_rebal)
        if not should_act:
            return RebalanceDecision(
                target_weights={},
                should_rebalance=False,
                force_exit_symbols=set(),
                regime=macro.regime,
                rationale="Hold active breakout positions",
            )

        targets = dict(eq_weights)
        if safe and macro.gold_budget > 0:
            targets[safe] = macro.gold_budget

        return RebalanceDecision(
            target_weights=targets,
            should_rebalance=True,
            force_exit_symbols=exits,
            regime=macro.regime,
            rationale=(
                f"{macro.regime}: active_breakouts={len(eq_weights)}, "
                f"exits={len(exits)}, gold={macro.gold_budget:.0%}"
            ),
            metadata={"eq_budget": macro.eq_budget, "gold_budget": macro.gold_budget},
        )
