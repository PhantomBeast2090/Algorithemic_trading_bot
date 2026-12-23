"""Phase I-1, I-2 & I-3 tests: quarantine, selector, scanner, short MIS & competition."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.engine.intraday_competition import IntradayStrategyCompetition
from backend.engine.intraday_scanner import (
    DEFAULT_INTRADAY_UNIVERSE,
    IntradayInstrument,
    IntradayOpportunityScanner,
    PreMarketScanner,
    ScannerConfig,
    UniverseTier,
)
from backend.engine.portfolio import OpenPosition, Portfolio
from backend.marketdata.models import Candle, Interval
from strategies.base import SignalType
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy
from strategies.regime import MarketRegime, MarketRegimeSnapshot
from strategies.registry import get_strategy_spec
from strategies.selector import (
    SelectionConfig,
    SelectionContext,
    StrategyPerformanceTracker,
    StrategySelector,
)


def _bar(tok: str, ts: datetime, o: float, h: float, lo: float, c: float, v: int = 5000) -> Candle:
    return Candle(tok, Interval.FIVE_MINUTE, o, h, lo, c, v, ts)


def test_quarantined_strategies_are_blocked_by_selector() -> None:
    assert get_strategy_spec("sma_crossover").quarantined is True
    assert get_strategy_spec("momentum_scalper").quarantined is True
    assert get_strategy_spec("opening_range_breakout").quarantined is False

    snap = MarketRegimeSnapshot(
        primary_regime=MarketRegime.TRENDING_UP,
        trend_regime="TRENDING_UP",
        volatility_regime="NORMAL_VOLATILITY",
        adx=28.0,
        plus_di=25.0,
        minus_di=10.0,
        efficiency_ratio=0.55,
        ma_slope_pct=0.2,
        atr_pct=0.8,
        realized_vol_ann=0.20,
        vol_ratio=1.1,
        is_favorable=True,
        confidence=0.8,
    )
    sel = StrategySelector(
        candidates=["sma_crossover", "momentum_scalper", "opening_range_breakout"],
        config=SelectionConfig(require_table_edge=False),
    )
    dec = sel.select(
        SelectionContext(
            regime=snap,
            avg_volume=10_000.0,
            round_trip_cost_bps=22.4,
            available_risk_budget_pct=1.0,
            open_slots=3,
            has_live_volume=True,
        )
    )
    assert dec.should_trade is True
    assert dec.selected_strategy == "opening_range_breakout"
    assert "quarantined" in dec.rejected_candidates["sma_crossover"]
    assert "quarantined" in dec.rejected_candidates["momentum_scalper"]


def test_strategy_performance_tracker_metrics() -> None:
    tr = StrategyPerformanceTracker()
    tr.record_opportunity("orb", accepted=True)
    tr.record_opportunity("orb", accepted=False)
    tr.record_trade(
        strategy_name="orb",
        gross_pnl=500.0,
        costs=56.0,
        slippage=25.0,
        hold_minutes=45.0,
        regime="TRENDING_UP",
        time_bucket="OPEN",
        direction="LONG",
    )
    tr.record_trade(
        strategy_name="orb",
        gross_pnl=-150.0,
        costs=56.0,
        slippage=25.0,
        hold_minutes=20.0,
        regime="TRENDING_UP",
        time_bucket="MID",
        direction="SHORT",
    )
    snap = tr.snapshot()["orb"]
    assert snap["opportunities"] == 2
    assert snap["accepted"] == 1
    assert snap["rejected"] == 1
    assert snap["wins"] == 1 and snap["losses"] == 1
    assert snap["long_pnl"] == 444.0
    assert snap["short_pnl"] == -206.0
    assert snap["profit_factor"] == round(444.0 / 206.0, 2)


def test_orb_short_breakdown_respects_historical_warmup_isolation() -> None:
    t0 = datetime(2026, 12, 23, 3, 45, 0, tzinfo=UTC)  # 09:15 IST
    strat = OpeningRangeBreakoutStrategy(opening_candles=3, allow_short=True)
    or_bars = [
        _bar("A", t0 + timedelta(minutes=0), 100, 102, 99, 101),
        _bar("A", t0 + timedelta(minutes=5), 101, 103, 98, 100),
        _bar("A", t0 + timedelta(minutes=10), 100, 102, 99, 100),
    ]
    strat.prepare_history(or_bars)
    assert strat.in_position is False and strat.traded_today is False
    # Live breakdown below OR low (98.0) triggers ENTER_SHORT
    sig = strat.on_candle(_bar("A", t0 + timedelta(minutes=15), 99, 99.5, 96.5, 97.0))
    assert sig.type is SignalType.ENTER_SHORT
    strat.on_entry_confirmed("A")
    # Live break above OR high (103.0) emits EXIT_SHORT
    ex = strat.on_candle(_bar("A", t0 + timedelta(minutes=20), 102, 104, 101, 103.5))
    assert ex.type is SignalType.EXIT_SHORT


def test_portfolio_short_double_entry_invariant() -> None:
    pf = Portfolio.new(100_000.0)
    pf.open(OpenPosition("SHORT1", 100, 200.0, stop_price=204.0, side="SHORT"), cost=25.0)
    # Profitable drop to 190 -> gross +1000, net +975
    assert abs(pf.gross_unrealized_pnl({"SHORT1": 190.0}) - 1000.0) < 1e-9
    assert abs(pf.unrealized_pnl({"SHORT1": 190.0}) - 975.0) < 1e-9
    assert pf.reconcile({"SHORT1": 190.0}).is_reconciled is True

    pnl = pf.close("SHORT1", 190.0, cost=30.0)
    assert abs(pnl - 945.0) < 1e-9
    assert abs(pf.cash - 100_945.0) < 1e-9
    assert pf.reconcile({}).is_reconciled is True


def test_premarket_live_scanner_and_competition_discover_long_and_short() -> None:
    t0 = datetime(2026, 12, 23, 3, 45, 0, tzinfo=UTC)
    uni = (
        IntradayInstrument(
            "BULLCO", "NSE_EQ|BULL", "IT", UniverseTier.TIER_1, mis_short_eligible=True
        ),
        IntradayInstrument(
            "BEARCO", "NSE_EQ|BEAR", "METALS", UniverseTier.TIER_1, mis_short_eligible=True
        ),
    )
    bull_bars = [
        _bar("NSE_EQ|BULL", t0 + timedelta(minutes=5 * i), 100.0, 102.0, 99.0, 100.5, 10000)
        for i in range(6)
    ]
    bull_bars.append(
        _bar("NSE_EQ|BULL", t0 + timedelta(minutes=30), 101.8, 106.0, 101.7, 105.5, 30000)
    )

    bear_bars = [
        _bar("NSE_EQ|BEAR", t0 + timedelta(minutes=5 * i), 200.0, 201.5, 198.5, 199.5, 10000)
        for i in range(6)
    ]
    bear_bars.append(
        _bar("NSE_EQ|BEAR", t0 + timedelta(minutes=30), 198.8, 198.9, 189.0, 189.5, 32000)
    )

    pm = PreMarketScanner(universe=uni)
    assert pm.scan(daily_history=None) == []  # graceful on missing pre-market

    scanner = IntradayOpportunityScanner(universe=uni, config=ScannerConfig(allow_short=True))
    cands = scanner.scan(
        candles_by_token={"NSE_EQ|BULL": bull_bars, "NSE_EQ|BEAR": bear_bars},
        spreads_bps={"NSE_EQ|BULL": 3.0, "NSE_EQ|BEAR": 3.0},
        now=t0 + timedelta(minutes=35),
    )
    dirs = {c.symbol: c.direction for c in cands if c.selected}
    assert dirs.get("BULLCO") == "LONG"
    assert dirs.get("BEARCO") == "SHORT"

    comp = IntradayStrategyCompetition(
        candidate_strategies=["opening_range_breakout", "sma_crossover"],
        allow_short=True,
    )
    winners, rejected = comp.compete(
        candidates=cands,
        candles_by_token={"NSE_EQ|BULL": bull_bars, "NSE_EQ|BEAR": bear_bars},
        now=t0 + timedelta(minutes=35),
    )
    assert len(winners) >= 1
    assert all(w.strategy_name == "opening_range_breakout" for w in winners)
    assert any("quarantined" in r.rejection_reason for r in rejected)
    assert len(DEFAULT_INTRADAY_UNIVERSE) >= 25
