"""Tests for the strategy registry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend.marketdata.models import Candle, Interval
from strategies.base import SignalType, Strategy
from strategies.regime import MarketRegime
from strategies.registry import (
    StrategySpec,
    StrategyStatus,
    available_pair_strategies,
    available_profiles,
    available_strategies,
    create_pair_strategy,
    create_per_instrument_strategy,
    create_strategy,
    get_strategy_spec,
    list_versions,
    register_strategy_version,
)


def test_lists_all_strategies() -> None:
    names = available_strategies()
    for expected in (
        "opening_range_breakout",
        "vwap_mean_reversion",
        "sma_crossover",
        "momentum_scalper",
        "rsi_mean_reversion",
        "donchian_breakout",
        "ema_trend_following",
        "volume_volatility_breakout",
    ):
        assert expected in names
    assert "pairs_trading" in available_pair_strategies()
    pair_strat = create_pair_strategy("pairs_trading", profile="balanced")
    assert pair_strat.name == "pairs_trading"


def test_versioned_registry_metadata_and_custom_version() -> None:
    spec = get_strategy_spec("donchian_breakout", version="1.0.0")
    assert spec.family == "breakout"
    assert MarketRegime.TRENDING_UP in spec.preferred_regimes
    assert "1.0.0" in list_versions("donchian_breakout")

    custom = StrategySpec(
        name="donchian_breakout",
        version="1.1.0-exp",
        family="breakout",
        preferred_regimes=(MarketRegime.TRENDING_UP,),
        blocked_regimes=(MarketRegime.ABNORMAL,),
        recommended_intervals=(Interval.ONE_DAY,),
        hypothesis="Experimental faster exit",
        status=StrategyStatus.EXPERIMENTAL,
        profiles=spec.profiles,
        parameters_by_profile=spec.parameters_by_profile,
    )
    register_strategy_version(custom, set_default=False)
    assert "1.1.0-exp" in list_versions("donchian_breakout")
    assert get_strategy_spec("donchian_breakout").version == "1.0.0"
    exp_spec = get_strategy_spec("donchian_breakout", version="1.1.0-exp")
    assert exp_spec.status is StrategyStatus.EXPERIMENTAL


def test_create_known_strategy() -> None:
    strat = create_strategy("opening_range_breakout")
    assert isinstance(strat, Strategy)


def test_lists_profiles() -> None:
    assert available_profiles() == ["conservative", "balanced", "aggressive"]


def test_aggressive_orb_enters_earlier_than_balanced() -> None:
    base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)
    first = _candle(100, base, high=101, low=99)
    breakout = _candle(102, base + timedelta(minutes=5), high=102, low=101)

    aggressive = create_strategy("opening_range_breakout", profile="aggressive")
    balanced = create_strategy("opening_range_breakout", profile="balanced")

    aggressive.on_candle(first)
    balanced.on_candle(first)

    assert aggressive.on_candle(breakout).type is SignalType.ENTER_LONG
    assert balanced.on_candle(breakout).type is SignalType.HOLD


def test_per_instrument_strategy_keeps_symbol_state_separate() -> None:
    strat = create_per_instrument_strategy("opening_range_breakout", profile="aggressive")
    base = datetime(2026, 7, 11, 9, 15, tzinfo=UTC)

    assert (
        strat.on_candle(_candle(100, base, high=101, low=99, token="A")).type
        is SignalType.HOLD
    )
    assert (
        strat.on_candle(
            _candle(102, base + timedelta(minutes=5), high=102, low=101, token="A")
        ).type
        is SignalType.ENTER_LONG
    )
    assert (
        strat.on_candle(_candle(200, base, high=201, low=199, token="B")).type
        is SignalType.HOLD
    )
    assert (
        strat.on_candle(
            _candle(202, base + timedelta(minutes=5), high=202, low=201, token="B")
        ).type
        is SignalType.ENTER_LONG
    )


def test_unknown_strategy_raises() -> None:
    with pytest.raises(KeyError):
        create_strategy("does_not_exist")


def test_unknown_profile_raises() -> None:
    with pytest.raises(KeyError):
        create_strategy("opening_range_breakout", profile="turbo")


def _candle(price: float, ts: datetime, high: float, low: float, token: str = "T") -> Candle:
    return Candle(
        instrument_token=token,
        interval=Interval.FIVE_MINUTE,
        open=price,
        high=high,
        low=low,
        close=price,
        volume=100,
        start_time=ts,
    )
