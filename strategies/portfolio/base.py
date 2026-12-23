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

# Official Upstox NSE_EQ instrument keys verified from
# https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz
NSE_SYMBOL_TO_UPSTOX_TOKEN: dict[str, str] = {
    "RELIANCE.NS": "NSE_EQ|INE002A01018",
    "TCS.NS": "NSE_EQ|INE467B01029",
    "HDFCBANK.NS": "NSE_EQ|INE040A01034",
    "ICICIBANK.NS": "NSE_EQ|INE090A01021",
    "INFY.NS": "NSE_EQ|INE009A01021",
    "HINDUNILVR.NS": "NSE_EQ|INE030A01027",
    "ITC.NS": "NSE_EQ|INE154A01025",
    "SBIN.NS": "NSE_EQ|INE062A01020",
    "BHARTIARTL.NS": "NSE_EQ|INE397D01024",
    "KOTAKBANK.NS": "NSE_EQ|INE237A01036",
    "LT.NS": "NSE_EQ|INE018A01030",
    "AXISBANK.NS": "NSE_EQ|INE238A01034",
    "ASIANPAINT.NS": "NSE_EQ|INE021A01026",
    "MARUTI.NS": "NSE_EQ|INE585B01010",
    "SUNPHARMA.NS": "NSE_EQ|INE044A01036",
    "TITAN.NS": "NSE_EQ|INE280A01028",
    "BAJFINANCE.NS": "NSE_EQ|INE296A01032",
    "ULTRACEMCO.NS": "NSE_EQ|INE481G01011",
    "NESTLEIND.NS": "NSE_EQ|INE239A01024",
    "WIPRO.NS": "NSE_EQ|INE075A01022",
    "HCLTECH.NS": "NSE_EQ|INE860A01027",
    "NTPC.NS": "NSE_EQ|INE733E01010",
    "POWERGRID.NS": "NSE_EQ|INE752E01010",
    "M&M.NS": "NSE_EQ|INE101A01026",
    "ONGC.NS": "NSE_EQ|INE213A01029",
    "JSWSTEEL.NS": "NSE_EQ|INE019A01038",
    "TATASTEEL.NS": "NSE_EQ|INE081A01020",
    "ADANIPORTS.NS": "NSE_EQ|INE742F01042",
    "BAJAJFINSV.NS": "NSE_EQ|INE918I01026",
    "COALINDIA.NS": "NSE_EQ|INE522F01014",
    "TECHM.NS": "NSE_EQ|INE669C01036",
    "INDUSINDBK.NS": "NSE_EQ|INE095A01012",
    "HINDALCO.NS": "NSE_EQ|INE038A01020",
    "DRREDDY.NS": "NSE_EQ|INE089A01031",
    "CIPLA.NS": "NSE_EQ|INE059A01026",
    "EICHERMOT.NS": "NSE_EQ|INE066A01021",
    "DIVISLAB.NS": "NSE_EQ|INE361B01024",
    "GRASIM.NS": "NSE_EQ|INE047A01021",
    "BRITANNIA.NS": "NSE_EQ|INE216A01030",
    "HEROMOTOCO.NS": "NSE_EQ|INE158A01026",
    "APOLLOHOSP.NS": "NSE_EQ|INE437A01024",
    "TATACONSUM.NS": "NSE_EQ|INE192A01025",
    "BPCL.NS": "NSE_EQ|INE029A01011",
    "SHRIRAMFIN.NS": "NSE_EQ|INE721A01047",
    "TRENT.NS": "NSE_EQ|INE849A01020",
    "BEL.NS": "NSE_EQ|INE263A01024",
    "BAJAJ-AUTO.NS": "NSE_EQ|INE917I01010",
    "PIDILITIND.NS": "NSE_EQ|INE318A01026",
    "SIEMENS.NS": "NSE_EQ|INE003A01024",
    "ABB.NS": "NSE_EQ|INE117A01022",
    "HAVELLS.NS": "NSE_EQ|INE176B01034",
    "GODREJCP.NS": "NSE_EQ|INE102D01028",
    "DABUR.NS": "NSE_EQ|INE016A01026",
    "MARICO.NS": "NSE_EQ|INE196A01026",
    "COLPAL.NS": "NSE_EQ|INE259A01022",
    "BERGEPAINT.NS": "NSE_EQ|INE463A01038",
    "AMBUJACEM.NS": "NSE_EQ|INE079A01024",
    "SHREECEM.NS": "NSE_EQ|INE070A01015",
    "DLF.NS": "NSE_EQ|INE271C01023",
    "CHOLAFIN.NS": "NSE_EQ|INE121A01024",
    "BANKBARODA.NS": "NSE_EQ|INE028A01039",
    "GAIL.NS": "NSE_EQ|INE129A01019",
    "IOC.NS": "NSE_EQ|INE242A01010",
    "VEDL.NS": "NSE_EQ|INE205A01025",
    "TORNTPHARM.NS": "NSE_EQ|INE685A01028",
    "LUPIN.NS": "NSE_EQ|INE326A01037",
    "AUROPHARMA.NS": "NSE_EQ|INE406A01037",
    "TVSMOTOR.NS": "NSE_EQ|INE494B01023",
    "BOSCHLTD.NS": "NSE_EQ|INE323A01026",
    "INDIGO.NS": "NSE_EQ|INE646L01027",
    "NAUKRI.NS": "NSE_EQ|INE663F01032",
    "PIIND.NS": "NSE_EQ|INE603J01030",
    "SRF.NS": "NSE_EQ|INE647A01010",
    "PAGEIND.NS": "NSE_EQ|INE761H01022",
    "MUTHOOTFIN.NS": "NSE_EQ|INE414G01012",
    "CUMMINSIND.NS": "NSE_EQ|INE298A01020",
    "GOLDBEES.NS": "NSE_EQ|INF204KB17I5",
}

UPSTOX_TOKEN_TO_NSE_SYMBOL: dict[str, str] = {
    tok: sym for sym, tok in NSE_SYMBOL_TO_UPSTOX_TOKEN.items()
}

NSE_SYMBOL_TO_SECTOR: dict[str, str] = {
    # BANKING (7)
    "HDFCBANK.NS": "BANKING",
    "ICICIBANK.NS": "BANKING",
    "SBIN.NS": "BANKING",
    "KOTAKBANK.NS": "BANKING",
    "AXISBANK.NS": "BANKING",
    "INDUSINDBK.NS": "BANKING",
    "BANKBARODA.NS": "BANKING",
    # FINANCIAL_SERVICES (5)
    "BAJFINANCE.NS": "FINANCIAL_SERVICES",
    "BAJAJFINSV.NS": "FINANCIAL_SERVICES",
    "SHRIRAMFIN.NS": "FINANCIAL_SERVICES",
    "CHOLAFIN.NS": "FINANCIAL_SERVICES",
    "MUTHOOTFIN.NS": "FINANCIAL_SERVICES",
    # IT (5)
    "TCS.NS": "IT",
    "INFY.NS": "IT",
    "WIPRO.NS": "IT",
    "HCLTECH.NS": "IT",
    "TECHM.NS": "IT",
    # ENERGY (8)
    "RELIANCE.NS": "ENERGY",
    "ONGC.NS": "ENERGY",
    "NTPC.NS": "ENERGY",
    "POWERGRID.NS": "ENERGY",
    "COALINDIA.NS": "ENERGY",
    "BPCL.NS": "ENERGY",
    "GAIL.NS": "ENERGY",
    "IOC.NS": "ENERGY",
    # AUTO (7)
    "MARUTI.NS": "AUTO",
    "M&M.NS": "AUTO",
    "EICHERMOT.NS": "AUTO",
    "HEROMOTOCO.NS": "AUTO",
    "BAJAJ-AUTO.NS": "AUTO",
    "TVSMOTOR.NS": "AUTO",
    "BOSCHLTD.NS": "AUTO",
    # FMCG (9)
    "HINDUNILVR.NS": "FMCG",
    "ITC.NS": "FMCG",
    "NESTLEIND.NS": "FMCG",
    "BRITANNIA.NS": "FMCG",
    "TATACONSUM.NS": "FMCG",
    "GODREJCP.NS": "FMCG",
    "DABUR.NS": "FMCG",
    "MARICO.NS": "FMCG",
    "COLPAL.NS": "FMCG",
    # PHARMA (7)
    "SUNPHARMA.NS": "PHARMA",
    "DRREDDY.NS": "PHARMA",
    "CIPLA.NS": "PHARMA",
    "DIVISLAB.NS": "PHARMA",
    "TORNTPHARM.NS": "PHARMA",
    "LUPIN.NS": "PHARMA",
    "AUROPHARMA.NS": "PHARMA",
    # HEALTHCARE (1)
    "APOLLOHOSP.NS": "HEALTHCARE",
    # METALS (4)
    "JSWSTEEL.NS": "METALS",
    "TATASTEEL.NS": "METALS",
    "HINDALCO.NS": "METALS",
    "VEDL.NS": "METALS",
    # INFRA_CAPITAL_GOODS (6)
    "LT.NS": "INFRA_CAPITAL_GOODS",
    "ADANIPORTS.NS": "INFRA_CAPITAL_GOODS",
    "BEL.NS": "INFRA_CAPITAL_GOODS",
    "SIEMENS.NS": "INFRA_CAPITAL_GOODS",
    "ABB.NS": "INFRA_CAPITAL_GOODS",
    "CUMMINSIND.NS": "INFRA_CAPITAL_GOODS",
    # CEMENT_MATERIALS (7)
    "ULTRACEMCO.NS": "CEMENT_MATERIALS",
    "GRASIM.NS": "CEMENT_MATERIALS",
    "AMBUJACEM.NS": "CEMENT_MATERIALS",
    "SHREECEM.NS": "CEMENT_MATERIALS",
    "ASIANPAINT.NS": "CEMENT_MATERIALS",
    "BERGEPAINT.NS": "CEMENT_MATERIALS",
    "PIDILITIND.NS": "CEMENT_MATERIALS",
    # CONSUMER_DURABLES (4)
    "TITAN.NS": "CONSUMER_DURABLES",
    "TRENT.NS": "CONSUMER_DURABLES",
    "HAVELLS.NS": "CONSUMER_DURABLES",
    "PAGEIND.NS": "CONSUMER_DURABLES",
    # TELECOM (1)
    "BHARTIARTL.NS": "TELECOM",
    # CHEMICALS (2)
    "PIIND.NS": "CHEMICALS",
    "SRF.NS": "CHEMICALS",
    # REALTY (1)
    "DLF.NS": "REALTY",
    # AVIATION_INTERNET (2)
    "INDIGO.NS": "AVIATION_INTERNET",
    "NAUKRI.NS": "AVIATION_INTERNET",
    # SAFE HAVEN (1)
    "GOLDBEES.NS": "GOLD_ETF",
}


def resolve_upstox_token(symbol: str) -> str | None:
    """Return the verified Upstox instrument token for a Yahoo ``.NS`` symbol, if mapped."""
    clean = symbol.strip().upper()
    if clean in NSE_SYMBOL_TO_UPSTOX_TOKEN:
        return NSE_SYMBOL_TO_UPSTOX_TOKEN[clean]
    if not clean.endswith(".NS"):
        return NSE_SYMBOL_TO_UPSTOX_TOKEN.get(f"{clean}.NS")
    return None


def resolve_nse_symbol(symbol_or_token: str) -> str:
    """Normalize a Yahoo ``.NS`` symbol or Upstox ``NSE_EQ|ISIN`` token to canonical NSE symbol."""
    clean = symbol_or_token.strip().upper()
    if clean in UPSTOX_TOKEN_TO_NSE_SYMBOL:
        return UPSTOX_TOKEN_TO_NSE_SYMBOL[clean]
    if clean in NSE_SYMBOL_TO_UPSTOX_TOKEN:
        return clean
    if (
        "|" not in clean
        and not clean.endswith(".NS")
        and f"{clean}.NS" in NSE_SYMBOL_TO_UPSTOX_TOKEN
    ):
        return f"{clean}.NS"
    return symbol_or_token.strip()


def resolve_sector(symbol_or_token: str) -> str | None:
    """Resolve the NSE sector label for a Yahoo symbol or Upstox token, if known."""
    sym = resolve_nse_symbol(symbol_or_token).upper()
    if sym in NSE_SYMBOL_TO_SECTOR:
        return NSE_SYMBOL_TO_SECTOR[sym]
    if not sym.endswith(".NS"):
        return NSE_SYMBOL_TO_SECTOR.get(f"{sym}.NS")
    return None


@dataclass(slots=True, frozen=True)
class UniverseMetadata:
    """Explicit disclosure of universe coverage and survivorship-bias boundaries."""

    name: str
    actual_count: int
    nominal_index_count: int
    survivorship_bias_disclosed: bool
    notes: str


def get_universe_metadata(universe: str) -> UniverseMetadata:
    """Return accurate member count and survivorship-bias disclosure for a universe preset."""
    key = universe.strip().lower()
    if key == "nifty50":
        return UniverseMetadata(
            name="nifty50",
            actual_count=len(NIFTY50_UNIVERSE),
            nominal_index_count=50,
            survivorship_bias_disclosed=True,
            notes=(
                "Covers 47 liquid Nifty 50 constituents with 10y (2016-2026) Yahoo history; "
                "3 recent index additions excluded. Static 2026 membership introduces "
                "historical survivorship bias across multi-year backtests."
            ),
        )
    if key == "nifty75":
        return UniverseMetadata(
            name="nifty75",
            actual_count=len(NIFTY75_UNIVERSE),
            nominal_index_count=75,
            survivorship_bias_disclosed=True,
            notes=(
                "Covers 76 liquid Large + Next-50 constituents; static 2026 membership "
                "carries survivorship bias across multi-year backtests."
            ),
        )
    custom = [s.strip() for s in universe.split(",") if s.strip()]
    return UniverseMetadata(
        name="custom",
        actual_count=len(set(custom)),
        nominal_index_count=len(set(custom)),
        survivorship_bias_disclosed=True,
        notes="Custom symbol list; verify constituent availability at evaluation timestamps.",
    )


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
