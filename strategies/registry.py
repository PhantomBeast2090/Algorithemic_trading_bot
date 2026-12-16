"""Versioned strategy registry: maps strategy names, versions, and profiles.

Provides:
- ``StrategyStatus`` lifecycle enum (experimental -> backtesting -> validation ->
  paper_trading -> approved -> rejected / deprecated).
- ``StrategySpec`` metadata (family, preferred/blocked regimes, recommended
  intervals, hypothesis, parameter presets, status, version).
- Backward-compatible ``available_strategies``, ``available_profiles``,
  ``create_strategy``, ``create_per_instrument_strategy``, ``PerInstrumentStrategy``.
- Version-control helpers: ``get_strategy_spec``, ``list_strategy_specs``,
  ``list_versions``, ``register_strategy_version``.
- Separate pair-strategy helpers: ``available_pair_strategies``, ``create_pair_strategy``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from backend.marketdata.models import Candle, Interval
from strategies.base import Signal, Strategy
from strategies.donchian_breakout import DonchianBreakoutStrategy
from strategies.ema_trend_following import EmaTrendFollowingStrategy
from strategies.momentum_scalper import MomentumScalperStrategy
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy
from strategies.pairs_trading import PairsTradingStrategy
from strategies.regime import MarketRegime, RegimeFilteredStrategy, RegimeMode
from strategies.rsi_mean_reversion import RsiMeanReversionStrategy
from strategies.sma_crossover import SmaCrossoverStrategy
from strategies.volume_volatility_breakout import VolumeVolatilityBreakoutStrategy
from strategies.vwap_mean_reversion import VwapMeanReversionStrategy

StrategyProfile = Literal["conservative", "balanced", "aggressive"]
StrategyFamily = Literal["trend", "mean_reversion", "breakout", "pairs"]

_PROFILES: tuple[StrategyProfile, ...] = ("conservative", "balanced", "aggressive")


class StrategyStatus(StrEnum):
    EXPERIMENTAL = "EXPERIMENTAL"
    BACKTESTING = "BACKTESTING"
    VALIDATION = "VALIDATION"
    PAPER_TRADING = "PAPER_TRADING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    DEPRECATED = "DEPRECATED"


@dataclass(slots=True, frozen=True)
class StrategySpec:
    name: str
    version: str
    family: StrategyFamily
    preferred_regimes: tuple[MarketRegime, ...]
    blocked_regimes: tuple[MarketRegime, ...]
    recommended_intervals: tuple[Interval, ...]
    hypothesis: str
    status: StrategyStatus
    profiles: dict[StrategyProfile, Callable[[], Strategy]]
    parameters_by_profile: dict[StrategyProfile, dict[str, Any]]


@dataclass(slots=True, frozen=True)
class PairStrategySpec:
    name: str
    version: str
    family: StrategyFamily
    preferred_regimes: tuple[MarketRegime, ...]
    blocked_regimes: tuple[MarketRegime, ...]
    recommended_intervals: tuple[Interval, ...]
    hypothesis: str
    status: StrategyStatus
    profiles: dict[StrategyProfile, Callable[[], PairsTradingStrategy]]
    parameters_by_profile: dict[StrategyProfile, dict[str, Any]]


_REGIME_MODES: dict[str, RegimeMode] = {
    "sma_crossover": "trend",
    "opening_range_breakout": "trend",
    "momentum_scalper": "trend",
    "vwap_mean_reversion": "range",
    "rsi_mean_reversion": "range",
    "donchian_breakout": "trend",
    "ema_trend_following": "trend",
    "volume_volatility_breakout": "trend",
}


_VERSIONED_REGISTRY: dict[str, dict[str, StrategySpec]] = {
    "sma_crossover": {
        "1.0.0": StrategySpec(
            name="sma_crossover",
            version="1.0.0",
            family="trend",
            preferred_regimes=(MarketRegime.TRENDING_UP,),
            blocked_regimes=(
                MarketRegime.TRENDING_DOWN,
                MarketRegime.SIDEWAYS,
                MarketRegime.ABNORMAL,
            ),
            recommended_intervals=(Interval.FIFTEEN_MINUTE, Interval.ONE_DAY),
            hypothesis="Fast SMA above slow SMA captures sustained directional trend.",
            status=StrategyStatus.REJECTED,
            profiles={
                "conservative": lambda: SmaCrossoverStrategy(fast=8, slow=30),
                "balanced": SmaCrossoverStrategy,
                "aggressive": lambda: SmaCrossoverStrategy(fast=3, slow=8),
            },
            parameters_by_profile={
                "conservative": {"fast": 8, "slow": 30},
                "balanced": {"fast": 5, "slow": 20},
                "aggressive": {"fast": 3, "slow": 8},
            },
        ),
    },
    "opening_range_breakout": {
        "1.0.0": StrategySpec(
            name="opening_range_breakout",
            version="1.0.0",
            family="breakout",
            preferred_regimes=(MarketRegime.TRENDING_UP, MarketRegime.HIGH_VOLATILITY),
            blocked_regimes=(MarketRegime.TRENDING_DOWN, MarketRegime.ABNORMAL),
            recommended_intervals=(Interval.FIFTEEN_MINUTE,),
            hypothesis="Early session range breakout captures institutional opening order flow.",
            status=StrategyStatus.VALIDATION,
            profiles={
                "conservative": lambda: OpeningRangeBreakoutStrategy(
                    opening_candles=4, breakout_buffer_pct=0.1
                ),
                "balanced": OpeningRangeBreakoutStrategy,
                "aggressive": lambda: OpeningRangeBreakoutStrategy(
                    opening_candles=1, breakout_buffer_pct=0.0
                ),
            },
            parameters_by_profile={
                "conservative": {"opening_candles": 4, "breakout_buffer_pct": 0.1},
                "balanced": {"opening_candles": 3, "breakout_buffer_pct": 0.0},
                "aggressive": {"opening_candles": 1, "breakout_buffer_pct": 0.0},
            },
        ),
    },
    "vwap_mean_reversion": {
        "1.0.0": StrategySpec(
            name="vwap_mean_reversion",
            version="1.0.0",
            family="mean_reversion",
            preferred_regimes=(MarketRegime.SIDEWAYS, MarketRegime.LOW_VOLATILITY),
            blocked_regimes=(MarketRegime.TRENDING_DOWN, MarketRegime.ABNORMAL),
            recommended_intervals=(Interval.FIVE_MINUTE, Interval.FIFTEEN_MINUTE),
            hypothesis="Intraday deviations below VWAP revert toward institutional VWAP anchor.",
            status=StrategyStatus.REJECTED,
            profiles={
                "conservative": lambda: VwapMeanReversionStrategy(
                    deviation_pct=0.75, rsi_floor=35.0
                ),
                "balanced": VwapMeanReversionStrategy,
                "aggressive": lambda: VwapMeanReversionStrategy(
                    deviation_pct=0.25, rsi_floor=20.0
                ),
            },
            parameters_by_profile={
                "conservative": {"deviation_pct": 0.75, "rsi_floor": 35.0},
                "balanced": {"deviation_pct": 0.5, "rsi_floor": 30.0},
                "aggressive": {"deviation_pct": 0.25, "rsi_floor": 20.0},
            },
        ),
    },
    "momentum_scalper": {
        "1.0.0": StrategySpec(
            name="momentum_scalper",
            version="1.0.0",
            family="trend",
            preferred_regimes=(MarketRegime.TRENDING_UP, MarketRegime.HIGH_VOLATILITY),
            blocked_regimes=(
                MarketRegime.TRENDING_DOWN,
                MarketRegime.SIDEWAYS,
                MarketRegime.LOW_VOLATILITY,
                MarketRegime.ABNORMAL,
            ),
            recommended_intervals=(Interval.FIFTEEN_MINUTE,),
            hypothesis="Fast EMA cross up captures short impulse; fails in choppy tape.",
            status=StrategyStatus.REJECTED,
            profiles={
                "conservative": lambda: MomentumScalperStrategy(
                    fast=5, slow=15, min_atr_pct=0.15
                ),
                "balanced": MomentumScalperStrategy,
                "aggressive": lambda: MomentumScalperStrategy(
                    fast=2, slow=6, min_atr_pct=0.0
                ),
            },
            parameters_by_profile={
                "conservative": {"fast": 5, "slow": 15, "min_atr_pct": 0.15},
                "balanced": {"fast": 3, "slow": 9, "min_atr_pct": 0.0},
                "aggressive": {"fast": 2, "slow": 6, "min_atr_pct": 0.0},
            },
        ),
    },
    "rsi_mean_reversion": {
        "1.0.0": StrategySpec(
            name="rsi_mean_reversion",
            version="1.0.0",
            family="mean_reversion",
            preferred_regimes=(
                MarketRegime.SIDEWAYS,
                MarketRegime.LOW_VOLATILITY,
                MarketRegime.TRENDING_UP,
            ),
            blocked_regimes=(MarketRegime.TRENDING_DOWN, MarketRegime.ABNORMAL),
            recommended_intervals=(Interval.FIFTEEN_MINUTE, Interval.ONE_DAY),
            hypothesis="Oversold RSI pullbacks above macro EMA revert to short-term SMA.",
            status=StrategyStatus.BACKTESTING,
            profiles={
                "conservative": lambda: RsiMeanReversionStrategy(
                    rsi_period=14, oversold=28.0, exit_rsi=55.0, trend_ema_period=50
                ),
                "balanced": RsiMeanReversionStrategy,
                "aggressive": lambda: RsiMeanReversionStrategy(
                    rsi_period=10,
                    oversold=35.0,
                    exit_rsi=60.0,
                    trend_ema_period=30,
                    require_uptick=False,
                ),
            },
            parameters_by_profile={
                "conservative": {
                    "rsi_period": 14,
                    "oversold": 28.0,
                    "exit_rsi": 55.0,
                    "trend_ema_period": 50,
                },
                "balanced": {
                    "rsi_period": 14,
                    "oversold": 32.0,
                    "exit_rsi": 55.0,
                    "trend_ema_period": 50,
                },
                "aggressive": {
                    "rsi_period": 10,
                    "oversold": 35.0,
                    "exit_rsi": 60.0,
                    "trend_ema_period": 30,
                },
            },
        ),
    },
    "donchian_breakout": {
        "1.0.0": StrategySpec(
            name="donchian_breakout",
            version="1.0.0",
            family="breakout",
            preferred_regimes=(MarketRegime.TRENDING_UP, MarketRegime.HIGH_VOLATILITY),
            blocked_regimes=(MarketRegime.TRENDING_DOWN, MarketRegime.ABNORMAL),
            recommended_intervals=(Interval.FIFTEEN_MINUTE, Interval.ONE_DAY),
            hypothesis="Causal N-bar breakouts with asymmetric exits capture trend legs.",
            status=StrategyStatus.BACKTESTING,
            profiles={
                "conservative": lambda: DonchianBreakoutStrategy(
                    entry_period=30, exit_period=15, min_adx=20.0
                ),
                "balanced": DonchianBreakoutStrategy,
                "aggressive": lambda: DonchianBreakoutStrategy(
                    entry_period=12, exit_period=6, min_adx=0.0
                ),
            },
            parameters_by_profile={
                "conservative": {"entry_period": 30, "exit_period": 15, "min_adx": 20.0},
                "balanced": {"entry_period": 20, "exit_period": 10, "min_adx": 0.0},
                "aggressive": {"entry_period": 12, "exit_period": 6, "min_adx": 0.0},
            },
        ),
    },
    "ema_trend_following": {
        "1.0.0": StrategySpec(
            name="ema_trend_following",
            version="1.0.0",
            family="trend",
            preferred_regimes=(MarketRegime.TRENDING_UP,),
            blocked_regimes=(
                MarketRegime.TRENDING_DOWN,
                MarketRegime.SIDEWAYS,
                MarketRegime.ABNORMAL,
            ),
            recommended_intervals=(Interval.FIFTEEN_MINUTE, Interval.ONE_DAY),
            hypothesis="ADX + DI + slope gating cuts ranging whipsaws in EMA trends.",
            status=StrategyStatus.BACKTESTING,
            profiles={
                "conservative": lambda: EmaTrendFollowingStrategy(
                    fast=15, slow=45, min_adx=25.0, require_slope=True
                ),
                "balanced": EmaTrendFollowingStrategy,
                "aggressive": lambda: EmaTrendFollowingStrategy(
                    fast=8, slow=21, min_adx=16.0, require_slope=False
                ),
            },
            parameters_by_profile={
                "conservative": {"fast": 15, "slow": 45, "min_adx": 25.0, "require_slope": True},
                "balanced": {"fast": 12, "slow": 36, "min_adx": 20.0, "require_slope": True},
                "aggressive": {"fast": 8, "slow": 21, "min_adx": 16.0, "require_slope": False},
            },
        ),
    },
    "volume_volatility_breakout": {
        "1.0.0": StrategySpec(
            name="volume_volatility_breakout",
            version="1.0.0",
            family="breakout",
            preferred_regimes=(MarketRegime.TRENDING_UP, MarketRegime.HIGH_VOLATILITY),
            blocked_regimes=(
                MarketRegime.TRENDING_DOWN,
                MarketRegime.LOW_VOLATILITY,
                MarketRegime.ABNORMAL,
            ),
            recommended_intervals=(Interval.FIFTEEN_MINUTE, Interval.ONE_DAY),
            hypothesis="Volume surge + ATR range expansion confirm institutional breakouts.",
            status=StrategyStatus.BACKTESTING,
            profiles={
                "conservative": lambda: VolumeVolatilityBreakoutStrategy(
                    lookback=25, volume_multiple=1.8, range_atr_multiple=1.4, exit_ema_period=12
                ),
                "balanced": VolumeVolatilityBreakoutStrategy,
                "aggressive": lambda: VolumeVolatilityBreakoutStrategy(
                    lookback=12, volume_multiple=1.2, range_atr_multiple=1.0, exit_ema_period=8
                ),
            },
            parameters_by_profile={
                "conservative": {"lookback": 25, "volume_multiple": 1.8, "range_atr_multiple": 1.4},
                "balanced": {"lookback": 20, "volume_multiple": 1.5, "range_atr_multiple": 1.2},
                "aggressive": {"lookback": 12, "volume_multiple": 1.2, "range_atr_multiple": 1.0},
            },
        ),
    },
}

_DEFAULT_VERSIONS: dict[str, str] = dict.fromkeys(_VERSIONED_REGISTRY, "1.0.0")

_PAIR_REGISTRY: dict[str, PairStrategySpec] = {
    "pairs_trading": PairStrategySpec(
        name="pairs_trading",
        version="1.0.0",
        family="pairs",
        preferred_regimes=(MarketRegime.SIDEWAYS, MarketRegime.LOW_VOLATILITY),
        blocked_regimes=(MarketRegime.ABNORMAL,),
        recommended_intervals=(Interval.ONE_DAY, Interval.FIFTEEN_MINUTE),
        hypothesis="Rolling OLS cointegration spread z-score mean-reverts across sector peers.",
        status=StrategyStatus.BACKTESTING,
        profiles={
            "conservative": lambda: PairsTradingStrategy(
                lookback=90, entry_z=2.25, exit_z=0.25, stop_z=3.75, max_adf_tstat=-2.5
            ),
            "balanced": PairsTradingStrategy,
            "aggressive": lambda: PairsTradingStrategy(
                lookback=45, entry_z=1.5, exit_z=0.2, stop_z=3.0, max_adf_tstat=-1.5
            ),
        },
        parameters_by_profile={
            "conservative": {"lookback": 90, "entry_z": 2.25, "exit_z": 0.25, "stop_z": 3.75},
            "balanced": {"lookback": 60, "entry_z": 2.0, "exit_z": 0.25, "stop_z": 3.5},
            "aggressive": {"lookback": 45, "entry_z": 1.5, "exit_z": 0.2, "stop_z": 3.0},
        },
    ),
}


class PerInstrumentStrategy(Strategy):
    """Run an independent strategy instance per instrument token."""

    def __init__(self, factory: Callable[[], Strategy], name: str) -> None:
        self.name = name
        self._factory = factory
        self._strategies: dict[str, Strategy] = {}

    def reset(self) -> None:
        self._strategies.clear()

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        if instrument_token is not None:
            strat = self._strategies.get(instrument_token)
            if strat is not None:
                strat.on_position_closed(instrument_token, was_rejected=was_rejected)
            return
        for tok, strat in self._strategies.items():
            strat.on_position_closed(tok, was_rejected=was_rejected)

    def on_candle(self, candle: Candle) -> Signal:
        strategy = self._strategies.setdefault(candle.instrument_token, self._factory())
        return strategy.on_candle(candle)


def available_strategies() -> list[str]:
    return sorted(_VERSIONED_REGISTRY)


def available_pair_strategies() -> list[str]:
    return sorted(_PAIR_REGISTRY)


def available_profiles() -> list[str]:
    return list(_PROFILES)


def list_versions(name: str) -> list[str]:
    if name not in _VERSIONED_REGISTRY:
        raise KeyError(
            f"Unknown strategy '{name}'. Available: {', '.join(available_strategies())}"
        )
    return sorted(_VERSIONED_REGISTRY[name])


def get_strategy_spec(name: str, version: str | None = None) -> StrategySpec:
    if name not in _VERSIONED_REGISTRY:
        raise KeyError(
            f"Unknown strategy '{name}'. Available: {', '.join(available_strategies())}"
        )
    ver = version or _DEFAULT_VERSIONS[name]
    versions = _VERSIONED_REGISTRY[name]
    if ver not in versions:
        raise KeyError(
            f"Unknown version '{ver}' for '{name}'. Available: {', '.join(sorted(versions))}"
        )
    return versions[ver]


def list_strategy_specs() -> list[StrategySpec | PairStrategySpec]:
    specs: list[StrategySpec | PairStrategySpec] = [
        get_strategy_spec(name) for name in available_strategies()
    ]
    specs.extend(_PAIR_REGISTRY[name] for name in available_pair_strategies())
    return specs


def register_strategy_version(
    spec: StrategySpec, *, set_default: bool = True
) -> None:
    """Register a new versioned strategy specification (used for controlled experiments)."""
    versions = _VERSIONED_REGISTRY.setdefault(spec.name, {})
    versions[spec.version] = spec
    if set_default or spec.name not in _DEFAULT_VERSIONS:
        _DEFAULT_VERSIONS[spec.name] = spec.version


def create_strategy(
    name: str,
    profile: StrategyProfile | str = "balanced",
    *,
    regime_filter: bool = False,
    version: str | None = None,
) -> Strategy:
    return _strategy_factory(
        name, profile, regime_filter=regime_filter, version=version
    )()


def create_per_instrument_strategy(
    name: str,
    profile: StrategyProfile | str = "balanced",
    *,
    regime_filter: bool = False,
    version: str | None = None,
) -> Strategy:
    factory = _strategy_factory(
        name, profile, regime_filter=regime_filter, version=version
    )
    suffix = ":regime" if regime_filter else ""
    return PerInstrumentStrategy(factory, name=f"{name}:{profile}{suffix}:per_instrument")


def create_pair_strategy(
    name: str = "pairs_trading",
    profile: StrategyProfile | str = "balanced",
    *,
    long_only: bool = False,
) -> PairsTradingStrategy:
    if name not in _PAIR_REGISTRY:
        raise KeyError(
            f"Unknown pair strategy '{name}'. Available: {', '.join(available_pair_strategies())}"
        )
    if profile not in _PROFILES:
        raise KeyError(
            f"Unknown profile '{profile}'. Available: {', '.join(available_profiles())}"
        )
    spec = _PAIR_REGISTRY[name]
    strat = spec.profiles[profile]()
    if long_only:
        params = dict(spec.parameters_by_profile[profile])
        return PairsTradingStrategy(**params, long_only=True)
    return strat


def _strategy_factory(
    name: str,
    profile: StrategyProfile | str,
    *,
    regime_filter: bool = False,
    version: str | None = None,
) -> Callable[[], Strategy]:
    spec = get_strategy_spec(name, version=version)
    if profile not in _PROFILES:
        raise KeyError(
            f"Unknown profile '{profile}'. Available: {', '.join(available_profiles())}"
        )
    base = spec.profiles[profile]
    if not regime_filter:
        return base
    mode = _REGIME_MODES.get(name, "trend")
    return lambda: RegimeFilteredStrategy(base(), mode)
