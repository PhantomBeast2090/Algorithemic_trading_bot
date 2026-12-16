"""Versioned registry for multi-asset portfolio strategies."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from strategies.portfolio.base import (
    PortfolioProfile,
    PortfolioStrategy,
    PortfolioStrategySpec,
)
from strategies.portfolio.regime_allocator import RegimeAdaptivePortfolioStrategy
from strategies.portfolio.trend_breakout import PortfolioBreakoutStrategy
from strategies.portfolio.vol_scaled_momentum import VolScaledMomentumStrategy
from strategies.regime import MarketRegime
from strategies.registry import StrategyStatus

_PROFILES: tuple[PortfolioProfile, ...] = ("conservative", "balanced", "aggressive")

_PORTFOLIO_REGISTRY: dict[str, dict[str, PortfolioStrategySpec]] = {
    "vol_scaled_momentum": {
        "1.0.0": PortfolioStrategySpec(
            name="vol_scaled_momentum",
            version="1.0.0",
            family="momentum",
            preferred_regimes=(MarketRegime.TRENDING_UP, MarketRegime.LOW_VOLATILITY),
            blocked_regimes=(MarketRegime.ABNORMAL,),
            hypothesis=(
                "Vol-scaled 6M/12M cross-sectional momentum with rank hysteresis and "
                "inverse-vol Gold ETF risk parity outperforms Nifty 50 net of CNC fees."
            ),
            status=StrategyStatus.VALIDATION,
            profiles={
                "conservative": lambda: VolScaledMomentumStrategy(
                    top_n=10, exit_rank=24, rebalance_days=21, gold_base_weight=0.45
                ),
                "balanced": VolScaledMomentumStrategy,
                "aggressive": lambda: VolScaledMomentumStrategy(
                    top_n=6, exit_rank=16, rebalance_days=21, gold_base_weight=0.25
                ),
            },
            parameters_by_profile={
                "conservative": {
                    "top_n": 10,
                    "exit_rank": 24,
                    "rebalance_days": 21,
                    "gold_base_weight": 0.45,
                    "crash_vol_threshold": 0.26,
                },
                "balanced": {
                    "top_n": 8,
                    "exit_rank": 20,
                    "rebalance_days": 21,
                    "gold_base_weight": 0.35,
                    "crash_vol_threshold": 0.28,
                },
                "aggressive": {
                    "top_n": 6,
                    "exit_rank": 16,
                    "rebalance_days": 21,
                    "gold_base_weight": 0.25,
                    "crash_vol_threshold": 0.32,
                },
            },
        ),
    },
    "portfolio_breakout": {
        "1.0.0": PortfolioStrategySpec(
            name="portfolio_breakout",
            version="1.0.0",
            family="breakout",
            preferred_regimes=(MarketRegime.TRENDING_UP, MarketRegime.HIGH_VOLATILITY),
            blocked_regimes=(MarketRegime.ABNORMAL,),
            hypothesis=(
                "Shared-capital 50-day breakout / 30-day trailing channel exit with "
                "Gold risk-parity defense eliminates idle-cash fragmentation."
            ),
            status=StrategyStatus.BACKTESTING,
            profiles={
                "conservative": lambda: PortfolioBreakoutStrategy(
                    top_n=8, entry_high_period=55, exit_low_period=30, gold_base_weight=0.45
                ),
                "balanced": PortfolioBreakoutStrategy,
                "aggressive": lambda: PortfolioBreakoutStrategy(
                    top_n=5, entry_high_period=40, exit_low_period=25, gold_base_weight=0.25
                ),
            },
            parameters_by_profile={
                "conservative": {
                    "top_n": 8,
                    "entry_high_period": 55,
                    "exit_low_period": 30,
                    "gold_base_weight": 0.45,
                    "crash_vol_threshold": 0.26,
                },
                "balanced": {
                    "top_n": 6,
                    "entry_high_period": 50,
                    "exit_low_period": 30,
                    "gold_base_weight": 0.40,
                    "crash_vol_threshold": 0.28,
                },
                "aggressive": {
                    "top_n": 5,
                    "entry_high_period": 40,
                    "exit_low_period": 25,
                    "gold_base_weight": 0.25,
                    "crash_vol_threshold": 0.32,
                },
            },
        ),
    },
    "regime_adaptive_portfolio": {
        "1.0.0": PortfolioStrategySpec(
            name="regime_adaptive_portfolio",
            version="1.0.0",
            family="multi_sleeve",
            preferred_regimes=(
                MarketRegime.TRENDING_UP,
                MarketRegime.SIDEWAYS,
                MarketRegime.LOW_VOLATILITY,
            ),
            blocked_regimes=(MarketRegime.ABNORMAL,),
            hypothesis=(
                "Regime-conditioned dual-sleeve allocation blending core vol-scaled "
                "momentum + tactical breakouts + dynamic Gold risk parity improves "
                "risk-adjusted consistency across market cycles."
            ),
            status=StrategyStatus.VALIDATION,
            profiles={
                "conservative": lambda: RegimeAdaptivePortfolioStrategy(
                    momentum_sleeve_weight=0.80,
                    top_n_momentum=10,
                    exit_rank_momentum=24,
                    top_n_breakout=4,
                    gold_base_weight=0.45,
                ),
                "balanced": RegimeAdaptivePortfolioStrategy,
                "aggressive": lambda: RegimeAdaptivePortfolioStrategy(
                    momentum_sleeve_weight=0.65,
                    top_n_momentum=6,
                    exit_rank_momentum=16,
                    top_n_breakout=5,
                    gold_base_weight=0.25,
                ),
            },
            parameters_by_profile={
                "conservative": {
                    "momentum_sleeve_weight": 0.80,
                    "top_n_momentum": 10,
                    "exit_rank_momentum": 24,
                    "top_n_breakout": 4,
                    "rebalance_days": 21,
                    "gold_base_weight": 0.45,
                    "crash_vol_threshold": 0.26,
                },
                "balanced": {
                    "momentum_sleeve_weight": 0.75,
                    "top_n_momentum": 8,
                    "exit_rank_momentum": 20,
                    "top_n_breakout": 4,
                    "rebalance_days": 21,
                    "gold_base_weight": 0.40,
                    "crash_vol_threshold": 0.28,
                },
                "aggressive": {
                    "momentum_sleeve_weight": 0.65,
                    "top_n_momentum": 6,
                    "exit_rank_momentum": 16,
                    "top_n_breakout": 5,
                    "rebalance_days": 21,
                    "gold_base_weight": 0.25,
                    "crash_vol_threshold": 0.32,
                },
            },
        ),
    },
}

_DEFAULT_PORTFOLIO_VERSIONS: dict[str, str] = dict.fromkeys(_PORTFOLIO_REGISTRY, "1.0.0")


def available_portfolio_strategies() -> list[str]:
    return sorted(_PORTFOLIO_REGISTRY)


def is_portfolio_strategy(name: str) -> bool:
    return name in _PORTFOLIO_REGISTRY


def list_portfolio_versions(name: str) -> list[str]:
    if name not in _PORTFOLIO_REGISTRY:
        raise KeyError(
            f"Unknown portfolio strategy '{name}'. "
            f"Available: {', '.join(available_portfolio_strategies())}"
        )
    return sorted(_PORTFOLIO_REGISTRY[name])


def get_portfolio_strategy_spec(
    name: str, version: str | None = None
) -> PortfolioStrategySpec:
    if name not in _PORTFOLIO_REGISTRY:
        raise KeyError(
            f"Unknown portfolio strategy '{name}'. "
            f"Available: {', '.join(available_portfolio_strategies())}"
        )
    ver = version or _DEFAULT_PORTFOLIO_VERSIONS[name]
    versions = _PORTFOLIO_REGISTRY[name]
    if ver not in versions:
        raise KeyError(
            f"Unknown version '{ver}' for portfolio strategy '{name}'. "
            f"Available: {', '.join(sorted(versions))}"
        )
    return versions[ver]


def list_portfolio_strategy_specs() -> list[PortfolioStrategySpec]:
    return [get_portfolio_strategy_spec(name) for name in available_portfolio_strategies()]


def register_portfolio_strategy_version(
    spec: PortfolioStrategySpec, *, set_default: bool = True
) -> None:
    versions = _PORTFOLIO_REGISTRY.setdefault(spec.name, {})
    versions[spec.version] = spec
    if set_default or spec.name not in _DEFAULT_PORTFOLIO_VERSIONS:
        _DEFAULT_PORTFOLIO_VERSIONS[spec.name] = spec.version


def create_portfolio_strategy(
    name: str,
    profile: PortfolioProfile | str = "balanced",
    *,
    version: str | None = None,
    parameters: dict[str, Any] | None = None,
) -> PortfolioStrategy:
    spec = get_portfolio_strategy_spec(name, version=version)
    if parameters:
        cls_map: dict[str, Callable[..., PortfolioStrategy]] = {
            "vol_scaled_momentum": VolScaledMomentumStrategy,
            "portfolio_breakout": PortfolioBreakoutStrategy,
            "regime_adaptive_portfolio": RegimeAdaptivePortfolioStrategy,
        }
        factory = cls_map.get(name)
        if factory is None:
            raise KeyError(f"Unsupported portfolio strategy '{name}'")
        return factory(**parameters)
    if profile not in _PROFILES:
        raise KeyError(f"Unknown profile '{profile}'. Available: {', '.join(_PROFILES)}")
    return spec.profiles[profile]()
