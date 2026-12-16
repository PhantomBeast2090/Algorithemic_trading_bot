"""Multi-asset portfolio strategies and versioned registry."""

from strategies.portfolio.base import (
    DEFAULT_BENCHMARK,
    DEFAULT_SAFE_HAVEN,
    NIFTY50_UNIVERSE,
    NIFTY75_UNIVERSE,
    NSE_SYMBOL_TO_UPSTOX_TOKEN,
    PortfolioContext,
    PortfolioPosition,
    PortfolioProfile,
    PortfolioStrategy,
    PortfolioStrategySpec,
    RebalanceDecision,
    resolve_upstox_token,
)
from strategies.portfolio.regime_allocator import RegimeAdaptivePortfolioStrategy
from strategies.portfolio.registry import (
    available_portfolio_strategies,
    create_portfolio_strategy,
    get_portfolio_strategy_spec,
    is_portfolio_strategy,
    list_portfolio_strategy_specs,
    list_portfolio_versions,
    register_portfolio_strategy_version,
)
from strategies.portfolio.trend_breakout import PortfolioBreakoutStrategy
from strategies.portfolio.vol_scaled_momentum import VolScaledMomentumStrategy

__all__ = [
    "DEFAULT_BENCHMARK",
    "DEFAULT_SAFE_HAVEN",
    "NIFTY50_UNIVERSE",
    "NIFTY75_UNIVERSE",
    "NSE_SYMBOL_TO_UPSTOX_TOKEN",
    "PortfolioBreakoutStrategy",
    "PortfolioContext",
    "PortfolioPosition",
    "PortfolioProfile",
    "PortfolioStrategy",
    "PortfolioStrategySpec",
    "RebalanceDecision",
    "RegimeAdaptivePortfolioStrategy",
    "VolScaledMomentumStrategy",
    "available_portfolio_strategies",
    "create_portfolio_strategy",
    "get_portfolio_strategy_spec",
    "is_portfolio_strategy",
    "list_portfolio_strategy_specs",
    "list_portfolio_versions",
    "register_portfolio_strategy_version",
    "resolve_upstox_token",
]
