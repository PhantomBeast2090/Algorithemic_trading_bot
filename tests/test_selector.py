"""Tests for StrategySelector and AdaptiveSelectorStrategy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.marketdata.models import Candle, Interval
from backtesting.engine import BacktestEngine
from strategies.regime import MarketRegime, MarketRegimeSnapshot
from strategies.selector import (
    AdaptiveSelectorStrategy,
    DegradationState,
    RegimePerformanceEntry,
    RegimePerformanceTable,
    SelectionConfig,
    SelectionContext,
    StrategySelector,
)


def _snapshot(
    primary: MarketRegime,
    *,
    is_favorable: bool = True,
    atr_pct: float = 0.8,
) -> MarketRegimeSnapshot:
    return MarketRegimeSnapshot(
        primary_regime=primary,
        trend_regime="TRENDING_UP" if primary is MarketRegime.TRENDING_UP else "SIDEWAYS",
        volatility_regime="ABNORMAL" if primary is MarketRegime.ABNORMAL else "NORMAL_VOLATILITY",
        adx=30.0 if primary is MarketRegime.TRENDING_UP else 14.0,
        plus_di=28.0,
        minus_di=14.0,
        efficiency_ratio=0.7 if primary is MarketRegime.TRENDING_UP else 0.15,
        ma_slope_pct=0.2,
        atr_pct=atr_pct,
        realized_vol_ann=0.20,
        vol_ratio=1.0,
        is_favorable=is_favorable,
        confidence=0.8,
    )


def test_selector_chooses_no_trade_under_hostile_conditions() -> None:
    selector = StrategySelector()

    # 1. Abnormal regime -> NO_TRADE
    dec_ab = selector.select(
        SelectionContext(_snapshot(MarketRegime.ABNORMAL, is_favorable=False), 5000, 20.6, 1.0, 3)
    )
    assert dec_ab.should_trade is False
    assert dec_ab.reason == "abnormal_market_regime"

    # 2. Illiquid -> NO_TRADE
    dec_liq = selector.select(
        SelectionContext(_snapshot(MarketRegime.TRENDING_UP), 100.0, 20.6, 1.0, 3)
    )
    assert dec_liq.should_trade is False
    assert "illiquid" in dec_liq.reason

    # 3. Risk halted -> NO_TRADE
    dec_halt = selector.select(
        SelectionContext(_snapshot(MarketRegime.TRENDING_UP), 5000, 20.6, 1.0, 3, is_halted=True)
    )
    assert dec_halt.should_trade is False
    assert dec_halt.reason == "risk_halted"


def test_selector_picks_regime_appropriate_and_non_degraded_strategy() -> None:
    table = RegimePerformanceTable()
    table.set_entry(
        "donchian_breakout",
        MarketRegime.TRENDING_UP,
        RegimePerformanceEntry(
            trades=20, win_rate=55.0, profit_factor=1.8, expectancy_bps=40.0, sharpe=1.5
        ),
    )
    table.set_entry(
        "ema_trend_following",
        MarketRegime.TRENDING_UP,
        RegimePerformanceEntry(
            trades=20, win_rate=50.0, profit_factor=1.4, expectancy_bps=25.0, sharpe=1.1
        ),
    )
    table.set_entry(
        "rsi_mean_reversion",
        MarketRegime.SIDEWAYS,
        RegimePerformanceEntry(
            trades=20, win_rate=60.0, profit_factor=1.6, expectancy_bps=30.0, sharpe=1.3
        ),
    )

    selector = StrategySelector(
        candidates=["donchian_breakout", "ema_trend_following", "rsi_mean_reversion"],
        performance_table=table,
        config=SelectionConfig(require_table_edge=True),
    )

    # In TRENDING_UP, picks highest-scoring donchian_breakout.
    dec_up = selector.select(
        SelectionContext(_snapshot(MarketRegime.TRENDING_UP), 5000, 20.6, 1.0, 3)
    )
    assert dec_up.should_trade is True
    assert dec_up.selected_strategy == "donchian_breakout"

    # If donchian_breakout is degraded, switches to ema_trend_following.
    dec_deg = selector.select(
        SelectionContext(
            _snapshot(MarketRegime.TRENDING_UP),
            5000,
            20.6,
            1.0,
            3,
            degradation_by_strategy={"donchian_breakout": DegradationState(is_degraded=True)},
        )
    )
    assert dec_deg.should_trade is True
    assert dec_deg.selected_strategy == "ema_trend_following"
    assert dec_deg.rejected_candidates["donchian_breakout"] == "strategy_degraded"

    # In SIDEWAYS, picks rsi_mean_reversion.
    dec_side = selector.select(
        SelectionContext(_snapshot(MarketRegime.SIDEWAYS), 5000, 20.6, 1.0, 3)
    )
    assert dec_side.should_trade is True
    assert dec_side.selected_strategy == "rsi_mean_reversion"


def test_adaptive_selector_runs_cleanly_in_backtest_engine() -> None:
    base = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    candles = []
    p = 100.0
    for i in range(60):
        candles.append(
            Candle(
                "T",
                Interval.FIVE_MINUTE,
                p,
                p + 0.6,
                p - 0.4,
                p + 0.4,
                5000,
                base + timedelta(minutes=5 * i),
            )
        )
        p += 0.5
    strat = AdaptiveSelectorStrategy(
        candidates=["donchian_breakout", "rsi_mean_reversion"],
    )
    res = BacktestEngine(strat, initial_capital=50_000.0).run(candles)
    assert res.total_bars == 60
    assert len(res.equity_curve) == 61
