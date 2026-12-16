"""Monte Carlo robustness analysis over realized trades.

A single backtest produces one equity path — but the *order* of trades was one
arbitrary draw from the distribution of possible orderings, and the trade set
itself is one sample. Resampling answers the question a desk actually cares
about: "how much of this result is edge, and how much is luck?"

Two resampling schemes:
- shuffle: permute the realized trades (same set, different order) -> shows how
  path-dependent the drawdown was.
- bootstrap: sample trades with replacement -> approximates the sampling
  distribution of outcomes if the strategy kept trading the same edge.

Reports percentiles of final return and max drawdown, 95% confidence intervals,
expectancy percentiles, probability of a profitable outcome, and probability of
breaching a drawdown threshold.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(slots=True)
class MonteCarloResult:
    n_sims: int
    return_p5: float
    return_p50: float
    return_p95: float
    max_dd_p50: float
    max_dd_p95: float
    prob_profit: float
    prob_dd_exceeds: float
    dd_threshold_pct: float
    mean_return_ci_low: float = 0.0
    mean_return_ci_high: float = 0.0
    expectancy_p5: float = 0.0
    expectancy_p95: float = 0.0

    def as_text(self) -> str:
        return (
            f"Simulations          : {self.n_sims}\n"
            f"Return  p5/p50/p95   : {self.return_p5:.2f}% / "
            f"{self.return_p50:.2f}% / {self.return_p95:.2f}%\n"
            f"Return 95% CI        : [{self.mean_return_ci_low:.2f}%, "
            f"{self.mean_return_ci_high:.2f}%]\n"
            f"Expectancy p5 / p95  : {self.expectancy_p5:,.2f} / "
            f"{self.expectancy_p95:,.2f}\n"
            f"Max DD  p50/p95      : {self.max_dd_p50:.2f}% / {self.max_dd_p95:.2f}%\n"
            f"P(profitable)        : {self.prob_profit * 100:.1f}%\n"
            f"P(max DD > {self.dd_threshold_pct:.0f}%)      : {self.prob_dd_exceeds * 100:.1f}%"
        )


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * pct
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = k - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def _path_stats(pnls: list[float], initial_capital: float) -> tuple[float, float]:
    """Return (final_return_pct, max_drawdown_pct) for one ordered PnL sequence."""
    equity = initial_capital
    peak = initial_capital
    max_dd = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)
    final_return = (equity - initial_capital) / initial_capital * 100.0
    return final_return, max_dd * 100.0


def monte_carlo(
    trade_pnls: list[float],
    initial_capital: float,
    *,
    n_sims: int = 2000,
    method: str = "bootstrap",
    dd_threshold_pct: float = 20.0,
    seed: int = 7,
) -> MonteCarloResult:
    """Resample trades to build confidence intervals on return and drawdown."""
    if method not in {"bootstrap", "shuffle"}:
        raise ValueError(f"Unsupported Monte Carlo method '{method}'; choose bootstrap or shuffle")
    rng = random.Random(seed)
    n = len(trade_pnls)
    if n == 0:
        return MonteCarloResult(0, 0, 0, 0, 0, 0, 0, 0, dd_threshold_pct)

    returns: list[float] = []
    dds: list[float] = []
    expectancies: list[float] = []
    for _ in range(n_sims):
        if method == "shuffle":
            sample = trade_pnls[:]
            rng.shuffle(sample)
        else:  # bootstrap
            sample = [trade_pnls[rng.randrange(n)] for _ in range(n)]
        ret, dd = _path_stats(sample, initial_capital)
        returns.append(ret)
        dds.append(dd)
        expectancies.append(sum(sample) / n)

    returns.sort()
    dds.sort()
    expectancies.sort()
    prob_profit = sum(1 for r in returns if r > 0) / n_sims
    prob_dd = sum(1 for d in dds if d > dd_threshold_pct) / n_sims

    return MonteCarloResult(
        n_sims=n_sims,
        return_p5=_percentile(returns, 0.05),
        return_p50=_percentile(returns, 0.50),
        return_p95=_percentile(returns, 0.95),
        max_dd_p50=_percentile(dds, 0.50),
        max_dd_p95=_percentile(dds, 0.95),
        prob_profit=prob_profit,
        prob_dd_exceeds=prob_dd,
        dd_threshold_pct=dd_threshold_pct,
        mean_return_ci_low=_percentile(returns, 0.025),
        mean_return_ci_high=_percentile(returns, 0.975),
        expectancy_p5=_percentile(expectancies, 0.05),
        expectancy_p95=_percentile(expectancies, 0.95),
    )
