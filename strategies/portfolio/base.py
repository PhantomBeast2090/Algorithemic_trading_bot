"""Base types, NSE liquid universes, and causal helpers for multi-asset portfolios."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from strategies.regime import MarketRegime
from strategies.registry import StrategyStatus

PortfolioProfile = Literal["conservative", "balanced", "aggressive"]
PortfolioFamily = Literal["momentum", "breakout", "multi_sleeve"]

DEFAULT_BENCHMARK = "^NSEI"
DEFAULT_SAFE_HAVEN = "GOLDBEES.NS"

# Liquid Nifty 50 constituents with 10-year NSE daily history (excludes recent listings
# lacking full 2016-2026 history). Note: using current index members carries survivorship
# bias that must be disclosed in historical evaluations.
NIFTY50_UNIVERSE: tuple[str, ...] = (
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "ICICIBANK.NS",
    "INFY.NS",
    "HINDUNILVR.NS",
    "ITC.NS",
    "SBIN.NS",
    "BHARTIARTL.NS",
    "KOTAKBANK.NS",
    "LT.NS",
    "AXISBANK.NS",
    "ASIANPAINT.NS",
    "MARUTI.NS",
    "SUNPHARMA.NS",
    "TITAN.NS",
    "BAJFINANCE.NS",
    "ULTRACEMCO.NS",
    "NESTLEIND.NS",
    "WIPRO.NS",
    "HCLTECH.NS",
    "NTPC.NS",
    "POWERGRID.NS",
    "M&M.NS",
    "ONGC.NS",
    "JSWSTEEL.NS",
    "TATASTEEL.NS",
    "ADANIPORTS.NS",
    "BAJAJFINSV.NS",
    "COALINDIA.NS",
    "TECHM.NS",
    "INDUSINDBK.NS",
    "HINDALCO.NS",
    "DRREDDY.NS",
    "CIPLA.NS",
    "EICHERMOT.NS",
    "DIVISLAB.NS",
    "GRASIM.NS",
    "BRITANNIA.NS",
    "HEROMOTOCO.NS",
    "APOLLOHOSP.NS",
    "TATACONSUM.NS",
    "BPCL.NS",
    "SHRIRAMFIN.NS",
    "TRENT.NS",
    "BEL.NS",
    "BAJAJ-AUTO.NS",
)

# Extended NSE Large + Next-50 liquid universe (excludes PNB.NS Yahoo unadjusted jump).
NIFTY75_UNIVERSE: tuple[str, ...] = NIFTY50_UNIVERSE + (
    "PIDILITIND.NS",
    "SIEMENS.NS",
    "ABB.NS",
    "HAVELLS.NS",
    "GODREJCP.NS",
    "DABUR.NS",
    "MARICO.NS",
    "COLPAL.NS",
    "BERGEPAINT.NS",
    "AMBUJACEM.NS",
    "SHREECEM.NS",
    "DLF.NS",
    "CHOLAFIN.NS",
    "BANKBARODA.NS",
    "GAIL.NS",
    "IOC.NS",
    "VEDL.NS",
    "TORNTPHARM.NS",
    "LUPIN.NS",
    "AUROPHARMA.NS",
    "TVSMOTOR.NS",
    "BOSCHLTD.NS",
    "INDIGO.NS",
    "NAUKRI.NS",
    "PIIND.NS",
    "SRF.NS",
    "PAGEIND.NS",
    "MUTHOOTFIN.NS",
    "CUMMINSIND.NS",
)

# Verified Upstox instrument tokens present in the repository watchlists.
NSE_SYMBOL_TO_UPSTOX_TOKEN: dict[str, str] = {
    "RELIANCE.NS": "NSE_EQ|INE002A01018",
    "TATASTEEL.NS": "NSE_EQ|INE081A01020",
    "NTPC.NS": "NSE_EQ|INE733E01010",
    "POWERGRID.NS": "NSE_EQ|INE752E01010",
    "ONGC.NS": "NSE_EQ|INE213A01029",
    "COALINDIA.NS": "NSE_EQ|INE522F01014",
    "IOC.NS": "NSE_EQ|INE242A01010",
    "GAIL.NS": "NSE_EQ|INE129A01019",
    "BEL.NS": "NSE_EQ|INE263A01024",
    "SBIN.NS": "NSE_EQ|INE062A01020",
    "HDFCBANK.NS": "NSE_EQ|INE040A01034",
    "ICICIBANK.NS": "NSE_EQ|INE090A01021",
    "AXISBANK.NS": "NSE_EQ|INE238A01034",
    "KOTAKBANK.NS": "NSE_EQ|INE237A01028",
    "BANKBARODA.NS": "NSE_EQ|INE028A01039",
    "INFY.NS": "NSE_EQ|INE009A01021",
    "TCS.NS": "NSE_EQ|INE467B01029",
    "WIPRO.NS": "NSE_EQ|INE075A01022",
    "HCLTECH.NS": "NSE_EQ|INE860A01027",
    "TECHM.NS": "NSE_EQ|INE669C01036",
    "ITC.NS": "NSE_EQ|INE154A01025",
    "HINDALCO.NS": "NSE_EQ|INE038A01020",
    "VEDL.NS": "NSE_EQ|INE205A01025",
    "DLF.NS": "NSE_EQ|INE271C01023",
    "ADANIPORTS.NS": "NSE_EQ|INE742F01042",
}


def resolve_upstox_token(symbol: str) -> str | None:
    """Return the verified Upstox instrument token for a Yahoo ``.NS`` symbol, if mapped."""
    clean = symbol.strip().upper()
    if clean in NSE_SYMBOL_TO_UPSTOX_TOKEN:
        return NSE_SYMBOL_TO_UPSTOX_TOKEN[clean]
    if not clean.endswith(".NS"):
        return NSE_SYMBOL_TO_UPSTOX_TOKEN.get(f"{clean}.NS")
    return None


@dataclass(slots=True, frozen=True)
class PortfolioPosition:
    """Snapshot of a currently held asset inside ``PortfolioContext``."""

    symbol: str
    quantity: int
    avg_entry_price: float
    entry_cost: float
    entry_bar_index: int
    entry_time: datetime | None = None
    peak_price: float = 0.0


@dataclass(slots=True)
class PortfolioContext:
    """Strictly causal market & portfolio view available at bar ``t`` close.

    Every price/volume list contains ONLY bars ``0..t`` (inclusive). No future
    open, high, low, or close is exposed.
    """

    bar_index: int
    eval_bar_index: int
    timestamp: datetime
    equity: float
    cash: float
    positions: dict[str, PortfolioPosition]
    closes: dict[str, list[float]]
    opens: dict[str, list[float]]
    highs: dict[str, list[float]]
    lows: dict[str, list[float]]
    volumes: dict[str, list[int]]
    universe_symbols: tuple[str, ...]
    benchmark_closes: list[float] = field(default_factory=list)
    safe_haven_symbol: str | None = None
    safe_haven_closes: list[float] = field(default_factory=list)


@dataclass(slots=True)
class RebalanceDecision:
    """Target portfolio allocation emitted causally by a ``PortfolioStrategy``."""

    target_weights: dict[str, float]
    should_rebalance: bool = False
    force_exit_symbols: set[str] = field(default_factory=set)
    regime: str = "NEUTRAL"
    rationale: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class PortfolioStrategy(ABC):
    """Abstract base class for multi-asset portfolio allocation strategies."""

    name: str = "portfolio_strategy"
    warmup_bars: int = 252

    def reset(self) -> None:
        """Reset internal state between independent runs."""
        return None

    @abstractmethod
    def decide(self, ctx: PortfolioContext) -> RebalanceDecision:
        """Return causal target portfolio weights using only ``ctx`` (bars ``0..t``)."""
        raise NotImplementedError


@dataclass(slots=True, frozen=True)
class PortfolioStrategySpec:
    name: str
    version: str
    family: PortfolioFamily
    preferred_regimes: tuple[MarketRegime, ...]
    blocked_regimes: tuple[MarketRegime, ...]
    hypothesis: str
    status: StrategyStatus
    profiles: dict[PortfolioProfile, Callable[[], PortfolioStrategy]]
    parameters_by_profile: dict[PortfolioProfile, dict[str, Any]]


# --- Strictly causal math & macro regime helpers (shared by all portfolio strategies) ---


def sma(series: list[float], period: int) -> float | None:
    """Simple moving average over the trailing ``period`` closes (causal)."""
    if period <= 0 or len(series) < period:
        return None
    window = series[-period:]
    return sum(window) / period


def prior_max(series: list[float], period: int) -> float | None:
    """Maximum of the prior ``period`` bars strictly BEFORE the latest bar (causal)."""
    if period <= 0 or len(series) < period + 1:
        return None
    return max(series[-(period + 1) : -1])


def prior_min(series: list[float], period: int) -> float | None:
    """Minimum of the prior ``period`` bars strictly BEFORE the latest bar (causal)."""
    if period <= 0 or len(series) < period + 1:
        return None
    return min(series[-(period + 1) : -1])


def annualized_vol(
    series: list[float], period: int = 63, trading_days: float = 252.0
) -> float | None:
    """Sample annualized simple-return volatility over the trailing ``period`` returns."""
    if period < 2 or len(series) < period + 1:
        return None
    window = series[-(period + 1) :]
    rets: list[float] = []
    for prev, cur in zip(window, window[1:], strict=False):
        if prev > 0 and cur > 0:
            rets.append((cur - prev) / prev)
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(trading_days)


def pct_return_skip(series: list[float], lookback: int, skip: int = 5) -> float | None:
    """Return from ``t - lookback`` to ``t - skip`` (excludes short-term reversal noise)."""
    if lookback <= skip or len(series) <= lookback:
        return None
    start_px = series[-(lookback + 1)]
    end_px = series[-(skip + 1)] if skip > 0 else series[-1]
    if start_px <= 0 or end_px <= 0:
        return None
    return (end_px / start_px) - 1.0


@dataclass(slots=True, frozen=True)
class MacroAllocation:
    regime: str
    is_bear: bool
    eq_budget: float
    gold_budget: float
    bench_vol_20: float
    gold_trend_up: bool


def classify_macro_allocation(
    *,
    bench_closes: list[float],
    safe_haven_closes: list[float],
    gold_base_weight: float = 0.40,
    use_dynamic_gold: bool = True,
    gold_sma_period: int = 100,
    crash_vol_threshold: float = 0.28,
    bear_sma_buffer: float = 0.96,
    bear_6m_threshold: float = -0.04,
    max_total_alloc: float = 0.98,
) -> MacroAllocation:
    """Classify macro regime causally and allocate between Equity Alpha and Safe Haven."""
    has_gold = len(safe_haven_closes) >= max(gold_sma_period, 65)
    g_sma = sma(safe_haven_closes, gold_sma_period) if has_gold else None
    g_up = bool(
        has_gold
        and g_sma is not None
        and safe_haven_closes[-1] > g_sma
    )
    g_vol = annualized_vol(safe_haven_closes, 63) if has_gold else None

    b_vol_20 = annualized_vol(bench_closes, 20)
    b_sma_200 = sma(bench_closes, 200)
    b_r6 = pct_return_skip(bench_closes, 126, skip=0)
    ev = b_vol_20 if b_vol_20 is not None else 0.16

    is_bear = (b_vol_20 is not None and b_vol_20 > crash_vol_threshold) or (
        b_sma_200 is not None
        and b_r6 is not None
        and bench_closes[-1] < bear_sma_buffer * b_sma_200
        and b_r6 < bear_6m_threshold
    )

    if is_bear:
        regime = "CONFIRMED_BEAR"
        eq_budget = 0.0
        gold_budget = 0.70 if g_up else 0.0
    else:
        if has_gold and g_up:
            if use_dynamic_gold:
                gv = max(g_vol if g_vol is not None else 0.12, 0.08)
                ev_eff = max(ev, 0.10)
                rp_gold = ev_eff / (ev_eff + gv)
                gold_budget = min(
                    0.60, max(gold_base_weight, 0.5 * gold_base_weight + 0.5 * rp_gold)
                )
            else:
                gold_budget = gold_base_weight
        else:
            gold_budget = 0.0
        eq_budget = max(0.0, max_total_alloc - gold_budget)
        if b_sma_200 is not None and bench_closes[-1] > b_sma_200:
            regime = "TRENDING_BULL" if ev <= 0.20 else "HIGH_VOL_BULL"
        else:
            regime = "CAUTIOUS_SIDEWAYS"

    return MacroAllocation(
        regime=regime,
        is_bear=is_bear,
        eq_budget=eq_budget,
        gold_budget=gold_budget,
        bench_vol_20=ev,
        gold_trend_up=g_up,
    )
