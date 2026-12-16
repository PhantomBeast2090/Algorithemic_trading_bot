"""Volatility-Scaled Cross-Sectional Momentum Portfolio Strategy.

Hypothesis:
  NSE large-cap equities exhibit strong 6M/12M risk-adjusted price momentum
  (skipping the most recent 5 days to avoid short-term reversal noise). Weighting
  leaders by inverse realized volatility, applying rank-exit hysteresis, and
  pairing the equity sleeve with a dynamic inverse-volatility Gold ETF safe haven
  overlay during bull/sideways regimes and full cash/Gold rotation during confirmed
  bear/crash regimes generates positive net CAGR after full Upstox CNC fees while
  cutting maximum drawdown roughly in half versus Nifty 50 buy-and-hold.
"""

from __future__ import annotations

from typing import Any

from strategies.portfolio.base import (
    PortfolioContext,
    PortfolioStrategy,
    RebalanceDecision,
    annualized_vol,
    classify_macro_allocation,
    pct_return_skip,
    sma,
)


class VolScaledMomentumStrategy(PortfolioStrategy):
    """Cross-sectional volatility-scaled momentum with Gold risk-parity overlay."""

    name = "vol_scaled_momentum"

    def __init__(
        self,
        *,
        top_n: int = 8,
        exit_rank: int = 20,
        rebalance_days: int = 21,
        lookback_short: int = 126,
        lookback_long: int = 252,
        skip_days: int = 5,
        trend_sma_period: int = 150,
        min_6m_return: float = 0.0,
        gold_base_weight: float = 0.35,
        use_dynamic_gold: bool = True,
        gold_sma_period: int = 100,
        crash_vol_threshold: float = 0.28,
        bear_sma_buffer: float = 0.96,
        bear_6m_threshold: float = -0.04,
        max_equity_alloc: float = 0.98,
    ) -> None:
        if top_n < 1:
            raise ValueError("top_n must be >= 1")
        if exit_rank <= top_n:
            raise ValueError("exit_rank must be > top_n")
        if rebalance_days < 1:
            raise ValueError("rebalance_days must be >= 1")
        if not 0.0 <= gold_base_weight <= 0.70:
            raise ValueError("gold_base_weight must be in [0.0, 0.70]")
        self.top_n = top_n
        self.exit_rank = exit_rank
        self.rebalance_days = rebalance_days
        self.lookback_short = lookback_short
        self.lookback_long = lookback_long
        self.skip_days = skip_days
        self.trend_sma_period = trend_sma_period
        self.min_6m_return = min_6m_return
        self.gold_base_weight = gold_base_weight
        self.use_dynamic_gold = use_dynamic_gold
        self.gold_sma_period = gold_sma_period
        self.crash_vol_threshold = crash_vol_threshold
        self.bear_sma_buffer = bear_sma_buffer
        self.bear_6m_threshold = bear_6m_threshold
        self.max_equity_alloc = max_equity_alloc
        self.warmup_bars = max(lookback_long + 1, trend_sma_period, 200)
        self._was_bear = False

    def reset(self) -> None:
        self._was_bear = False

    def score_universe(self, ctx: PortfolioContext) -> list[tuple[str, float]]:
        """Score universe causally by equal blend of 6M & 12M vol-scaled momentum."""
        scored: list[tuple[str, float]] = []
        for sym in ctx.universe_symbols:
            closes = ctx.closes.get(sym, [])
            r6 = pct_return_skip(closes, self.lookback_short, self.skip_days)
            r12 = pct_return_skip(closes, self.lookback_long, self.skip_days)
            v63 = annualized_vol(closes, 63)
            v126 = annualized_vol(closes, 126)
            if r6 is None or r12 is None or v63 is None or v126 is None or v63 <= 0 or v126 <= 0:
                continue
            sc = 0.5 * (r6 / v63) + 0.5 * (r12 / v126)
            scored.append((sym, sc))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored

    def compute_target_equity_weights(
        self, ctx: PortfolioContext, eq_budget: float
    ) -> tuple[dict[str, float], dict[str, Any]]:
        """Select & inverse-vol weight equities with rank hysteresis."""
        safe = ctx.safe_haven_symbol
        held_eq = [s for s in ctx.positions if s != safe]
        if eq_budget <= 0.05:
            return {}, {"ranks": {}, "kept": [], "selected": []}

        scored = self.score_universe(ctx)
        ranks = {sym: idx + 1 for idx, (sym, _) in enumerate(scored)}

        kept: list[str] = []
        for sym in held_eq:
            closes = ctx.closes.get(sym, [])
            if not closes:
                continue
            sma_ref = sma(closes, self.trend_sma_period)
            r6 = pct_return_skip(closes, self.lookback_short, skip=0)
            rk = ranks.get(sym, 999)
            if (
                rk <= self.exit_rank
                and sma_ref is not None
                and closes[-1] > sma_ref
                and r6 is not None
                and r6 > self.min_6m_return
            ):
                kept.append(sym)

        open_slots = max(0, self.top_n - len(kept))
        added: list[str] = []
        kept_set = set(kept)
        for sym, _ in scored:
            if len(added) >= open_slots:
                break
            if sym in kept_set:
                continue
            closes = ctx.closes.get(sym, [])
            if not closes:
                continue
            sma_ref = sma(closes, self.trend_sma_period)
            r6 = pct_return_skip(closes, self.lookback_short, skip=0)
            if (
                sma_ref is not None
                and closes[-1] > sma_ref
                and r6 is not None
                and r6 > self.min_6m_return
            ):
                added.append(sym)

        desired = kept + added
        if not desired:
            return {}, {"ranks": ranks, "kept": [], "selected": []}

        inv_vols: dict[str, float] = {}
        for sym in desired:
            v63 = annualized_vol(ctx.closes.get(sym, []), 63)
            inv_vols[sym] = 1.0 / max(v63 if v63 is not None else 0.25, 0.12)
        tot_iv = sum(inv_vols.values())
        weights = {sym: eq_budget * (inv_vols[sym] / tot_iv) for sym in desired}
        return weights, {"ranks": ranks, "kept": kept, "selected": desired}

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

        # Immediate risk-off exit & Gold safe-haven rotation on confirmed bear shock.
        if macro.is_bear:
            just_entered_bear = not self._was_bear
            self._was_bear = True
            targets: dict[str, float] = {}
            if safe and macro.gold_budget > 0:
                targets[safe] = macro.gold_budget
            return RebalanceDecision(
                target_weights=targets,
                should_rebalance=bool(just_entered_bear or held_eq or is_rebal),
                force_exit_symbols=held_eq,
                regime=macro.regime,
                rationale=(
                    f"CONFIRMED_BEAR (bench_vol20={macro.bench_vol_20:.1%}); "
                    f"exiting equities, gold_target={macro.gold_budget:.0%}"
                ),
                metadata={"eq_budget": 0.0, "gold_budget": macro.gold_budget},
            )

        self._was_bear = False
        if not is_rebal:
            return RebalanceDecision(
                target_weights={},
                should_rebalance=False,
                force_exit_symbols=set(),
                regime=macro.regime,
                rationale="Hold existing positions between rebalance dates",
            )

        eq_weights, meta = self.compute_target_equity_weights(ctx, macro.eq_budget)
        targets = dict(eq_weights)
        if safe and macro.gold_budget > 0:
            # If fewer equities qualified than slots, unallocated equity sits in cash/gold cap
            unalloc_eq = max(0.0, macro.eq_budget - sum(eq_weights.values()))
            targets[safe] = min(0.70, macro.gold_budget + 0.5 * unalloc_eq)

        return RebalanceDecision(
            target_weights=targets,
            should_rebalance=True,
            force_exit_symbols=set(),
            regime=macro.regime,
            rationale=(
                f"{macro.regime}: selected {len(eq_weights)} equities "
                f"(eq={sum(eq_weights.values()):.0%}, gold={targets.get(safe or '', 0.0):.0%})"
            ),
            metadata={
                "eq_budget": macro.eq_budget,
                "gold_budget": targets.get(safe or "", 0.0),
                "selected": meta["selected"],
            },
        )
