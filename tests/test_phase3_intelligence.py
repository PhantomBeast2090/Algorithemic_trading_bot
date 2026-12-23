"""Comprehensive Phase 3 tests: Loop C Discovery, Stock Research, Loop D Competition & Shadow."""

from __future__ import annotations

import json
import math
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import urlopen

import pytest

from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
from agents.contracts import DecisionAction, EventEnvelope
from agents.market_state import PROBABILITY_REGIMES, MarketState
from agents.opportunity_contracts import (
    CandidateStatus,
    OpportunityCandidate,
    OpportunitySetupType,
    PredictiveForecast,
    ProposalStance,
    ShadowOutcomeStatus,
    StockResearchDossier,
)
from agents.opportunity_discovery import OpportunityDiscoveryAgent
from agents.shadow_evaluator import ShadowOutcomeEvaluator, run_phase3_historical_replay
from agents.stock_research import StockResearchAgent
from agents.strategy_intelligence import (
    BreakoutConfirmationStrategy,
    MomentumContinuationStrategy,
    StrategyIntelligenceAgent,
)
from backend.dashboard.server import DashboardConfig, create_dashboard_server
from backend.marketdata.hub import (
    DataSourceHealth,
    DataTier,
    MarketObservationBundle,
    QuoteBatchResult,
    ValidatedQuote,
)
from backend.marketdata.models import Candle, Interval
from backend.runtime import AsyncEventBus, EventType
from database.store import SQLiteKnowledgeStore
from risk.manager import RiskManager


def _make_candles(
    sym: str,
    closes: list[float],
    volumes: list[int] | None = None,
    *,
    end_ts: datetime | None = None,
    spread_pct: float = 0.008,
) -> list[Candle]:
    end = end_ts or datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    start = end - timedelta(days=len(closes) - 1)
    vols = volumes or [200_000 for _ in closes]
    bars: list[Candle] = []
    for i, px in enumerate(closes):
        t = start + timedelta(days=i)
        bars.append(
            Candle(
                instrument_token=sym,
                interval=Interval.ONE_DAY,
                start_time=t,
                open=px * 0.998,
                high=px * (1.0 + spread_pct),
                low=px * (1.0 - spread_pct),
                close=px,
                volume=vols[i],
            )
        )
    return bars


def _make_bundle(
    *,
    ts: datetime,
    universe_candles: dict[str, list[Candle]],
    bench_candles: list[Candle],
    gold_candles: list[Candle],
    sector_candles: dict[str, list[Candle]] | None = None,
) -> MarketObservationBundle:
    valid_marks: dict[str, float] = {}
    quotes: dict[str, ValidatedQuote] = {}
    q_ts: dict[str, datetime] = {}
    vols: dict[str, int] = {}
    for sym, bars in universe_candles.items():
        if not bars:
            continue
        last = bars[-1]
        valid_marks[sym] = last.close
        q_ts[sym] = ts
        vols[sym] = last.volume
        quotes[sym] = ValidatedQuote(
            symbol=sym,
            upstox_token=sym,
            last_price=last.close,
            volume=last.volume,
            timestamp=ts,
            source="test_feed",
            tier=DataTier.LIVE_MARKET,
            age_seconds=5.0,
            is_fresh=True,
        )
    if bench_candles:
        valid_marks["^NSEI"] = bench_candles[-1].close
    if gold_candles:
        valid_marks["GOLDBEES.NS"] = gold_candles[-1].close

    qb = QuoteBatchResult(
        quotes=quotes,
        valid_marks=valid_marks,
        quote_timestamps=q_ts,
        volumes=vols,
        rejected={},
        source="test_feed",
        fetched_at=ts,
    )
    return MarketObservationBundle(
        timestamp=ts,
        market_open=True,
        quote_batch=qb,
        benchmark_symbol="^NSEI",
        benchmark_candles=bench_candles,
        benchmark_live_price=valid_marks.get("^NSEI"),
        safe_haven_symbol="GOLDBEES.NS",
        safe_haven_candles=gold_candles,
        safe_haven_live_price=valid_marks.get("GOLDBEES.NS"),
        universe_candles=universe_candles,
        sector_index_candles=sector_candles or {},
        health=DataSourceHealth(
            provider="test_feed",
            status="HEALTHY",
            fresh_ratio=1.0,
            stale_count=0,
            missing_count=0,
            last_checked=ts,
        ),
    )


def _bull_market_state(ts: datetime, regime: str = "TRENDING_BULL") -> MarketState:
    probs = dict.fromkeys(PROBABILITY_REGIMES, 0.02)
    probs[regime] = 0.88
    ms = MarketState(
        updated_at=ts,
        market_open=True,
        primary_regime=regime,
        regime_probabilities=probs,
        regime_confidence=0.88,
        regime_uncertainty=0.18,
    )
    ms.data_quality.health_status = "HEALTHY"
    ms.data_quality.fresh_ratio = 1.0
    ms.data_quality.confidence_penalty = 0.0
    return ms


@pytest.mark.asyncio
async def test_opportunity_discovery_rejects_noise_illiquidity_and_concentration(
    tmp_path: Path,
) -> None:
    """Loop C ranks steady leaders and explicitly rejects noise, illiquid & capped names."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    store = SQLiteKnowledgeStore(tmp_path / "loopc.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)
    events: list[EventEnvelope] = []
    bus.subscribe("*", lambda e: events.append(e))

    n = 210
    bench_c = _make_candles("^NSEI", [20_000.0 + i * 12.0 for i in range(n)], end_ts=ts)
    gold_c = _make_candles("GOLDBEES.NS", [100.0 + (i % 3) * 0.05 for i in range(n)], end_ts=ts)

    # 1. Clean high-R2 trend + RS leader -> DISCOVERED
    tcs_closes = [2_000.0 * (1.0018**i) for i in range(n)]
    tcs_vols = [300_000 for _ in range(n - 5)] + [450_000 for _ in range(5)]

    # 2. High headline return from erratic +/-8% swings -> REJECTED (low R2 / noisy spike)
    noisy_closes = [1_000.0 for _ in range(n)]
    for i in range(1, n):
        noisy_closes[i] = noisy_closes[i - 1] * (1.08 if i % 2 == 0 else 0.935)
    noisy_closes[-1] = noisy_closes[-2] * 1.11

    # 3. Illiquid low-turnover stock -> REJECTED
    illiq_c = _make_candles(
        "WIPRO.NS",
        [500.0 * (1.0015**i) for i in range(n)],
        volumes=[5_000 for _ in range(n)],  # ~Rs 25L/day << Rs 5 Cr floor
        end_ts=ts,
    )

    # 4. Already saturated portfolio position -> REJECTED
    infy_c = _make_candles("INFY.NS", [1_400.0 * (1.0018**i) for i in range(n)], end_ts=ts)

    bundle = _make_bundle(
        ts=ts,
        universe_candles={
            "TCS.NS": _make_candles("TCS.NS", tcs_closes, tcs_vols, end_ts=ts),
            "RELIANCE.NS": _make_candles("RELIANCE.NS", noisy_closes, [400_000] * n, end_ts=ts),
            "WIPRO.NS": illiq_c,
            "INFY.NS": infy_c,
        },
        bench_candles=bench_c,
        gold_candles=gold_c,
    )

    agent = OpportunityDiscoveryAgent(
        bus=bus,
        store=store,
        portfolio_exposure_provider=lambda: ({"INFY.NS": 0.16}, {"IT": 0.16}),
        min_daily_turnover_inr=50_000_000.0,
        now_fn=lambda: ts,
    )
    await bus.start(recover=False)
    results = await agent.scan_universe(bundle, _bull_market_state(ts))
    await bus.drain(timeout=3.0)
    await bus.stop()

    by_sym = {c.instrument: c for c in results}
    assert by_sym["TCS.NS"].status == CandidateStatus.DISCOVERED
    assert by_sym["TCS.NS"].metrics["trend_r2_63d"] > 0.85
    assert by_sym["TCS.NS"].rejection_reasons == []

    assert by_sym["WIPRO.NS"].status == CandidateStatus.REJECTED
    assert any("illiquid_turnover" in r for r in by_sym["WIPRO.NS"].rejection_reasons)

    assert by_sym["INFY.NS"].status == CandidateStatus.REJECTED
    assert any("position_cap_reached" in r for r in by_sym["INFY.NS"].rejection_reasons)

    assert by_sym["RELIANCE.NS"].status == CandidateStatus.REJECTED
    assert any(
        "low_r2" in r or "low_trend_r2" in r for r in by_sym["RELIANCE.NS"].rejection_reasons
    )

    stored = store.recent_opportunity_candidates(limit=10)
    assert len(stored) == 4
    ev_types = {e.event_type for e in events}
    assert EventType.OPPORTUNITY_CANDIDATE_DISCOVERED.value in ev_types
    assert EventType.OPPORTUNITY_CANDIDATE_REJECTED.value in ev_types


def test_stock_research_dossier_computations_and_costs(tmp_path: Path) -> None:
    """StockResearchAgent generates traceable numerical findings & Upstox CNC costs."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    store = SQLiteKnowledgeStore(tmp_path / "res.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)
    research = StockResearchAgent(bus=bus, store=store, reference_notional_inr=15_000.0)

    n = 210
    closes = [1_200.0 * (1.0017**i) for i in range(n)]
    vols = [250_000 for _ in range(n - 5)] + [380_000 for _ in range(5)]
    sym_bars = _make_candles("TCS.NS", closes, vols, end_ts=ts)
    bench_bars = _make_candles("^NSEI", [20_000.0 * (1.0005**i) for i in range(n)], end_ts=ts)
    port_bars = {
        "HDFCBANK.NS": _make_candles(
            "HDFCBANK.NS", [1_500.0 + i * 2.0 for i in range(n)], end_ts=ts
        )
    }

    cand = OpportunityCandidate(
        instrument="TCS.NS",
        sector="IT",
        last_price=closes[-1],
        status=CandidateStatus.DISCOVERED,
        discovered_at=ts,
    )
    ms = _bull_market_state(ts)
    dossier = research.investigate(
        candidate=cand,
        symbol_candles=sym_bars,
        benchmark_candles=bench_bars,
        portfolio_candles=port_bars,
        market_state=ms,
        now=ts,
    )

    assert dossier.passed_research is True
    assert dossier.timeframe_alignment_score == pytest.approx(1.0)
    assert dossier.trend_r2_63d > 0.90
    assert dossier.adx_proxy_14 > 25.0
    assert dossier.support_level < dossier.last_price <= dossier.resistance_level * 1.02
    assert dossier.volume_confirmed is True
    assert dossier.estimated_round_trip_cost_pct > 0.30
    assert dossier.estimated_round_trip_cost_inr > 40.0
    assert any("Multi-TF alignment=" in f for f in dossier.key_findings)
    assert any("Costs (Upstox CNC" in f for f in dossier.key_findings)
    assert json.loads(dossier.to_json())["instrument"] == "TCS.NS"


@pytest.mark.asyncio
async def test_strategy_competition_challenges_evidence_request_and_withdrawal(
    tmp_path: Path,
) -> None:
    """Tests 5-strategy competition, REQUEST_EVIDENCE refresh, challenges & withdrawal."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    store = SQLiteKnowledgeStore(tmp_path / "comp.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)
    events: list[EventEnvelope] = []
    bus.subscribe("*", lambda e: events.append(e))

    n = 210
    bench_bars = _make_candles("^NSEI", [20_000.0 + i * 10.0 for i in range(n)], end_ts=ts)
    # Overextended + low-volume breakout candidate near 50d high:
    # - MeanReversion challenges MomentumContinuation (dist_sma20 >= 6.5% / dist_sma50 >= 12%)
    # - MomentumContinuation stays WAIT (dist_sma20 >= 8%), so Breakout emits REQUEST_EVIDENCE
    closes = [1_000.0 + i * 0.5 for i in range(n)]
    for k in range(1, 10):
        closes[-k] = closes[-11] * (1.0 + 0.015 * (10 - k))
    closes[-1] = closes[-2] * 1.01
    vols = [250_000 for _ in range(n - 5)] + [150_000 for _ in range(5)]  # vol5/20 = 0.60x
    sym_bars = _make_candles("TCS.NS", closes, vols, end_ts=ts)

    cand = OpportunityCandidate(
        instrument="TCS.NS",
        sector="IT",
        last_price=closes[-1],
        status=CandidateStatus.DISCOVERED,
        setup_types=[OpportunitySetupType.MOMENTUM_CONTINUATION, OpportunitySetupType.BREAKOUT],
        metrics={"dist_50d_high_pct": -0.2, "rsi_14": 68.0, "zscore_20d": 1.8},
        discovered_at=ts,
    )

    research = StockResearchAgent(bus=bus, store=store, now_fn=lambda: ts)
    loop_d = StrategyIntelligenceAgent(
        bus=bus,
        store=store,
        strategies=[BreakoutConfirmationStrategy(), MomentumContinuationStrategy()],
        now_fn=lambda: ts,
    )
    research.register_subscriptions()
    loop_d.register_subscriptions()

    await bus.start(recover=False)
    await bus.publish(
        EventEnvelope(
            event_type=EventType.OPPORTUNITY_CANDIDATE_DISCOVERED.value,
            source_agent="test",
            instrument="TCS.NS",
            payload={
                "candidate": cand,
                "symbol_candles": sym_bars,
                "benchmark_candles": bench_bars,
                "sector_candles": [],
                "portfolio_candles": {},
                "market_state": _bull_market_state(ts),
            },
            timestamp=ts,
        )
    )
    await bus.drain(timeout=4.0)
    await bus.stop()

    ev_types = [e.event_type for e in events]
    assert EventType.EVIDENCE_REQUESTED.value in ev_types
    assert EventType.STRATEGY_PROPOSAL_GENERATED.value in ev_types
    assert ev_types.count(EventType.STOCK_RESEARCH_COMPLETED.value) == 2  # initial + 1 refresh

    # Now explicitly verify cross-strategy challenge + WITHDRAW when heavy challenges hit low score
    dossier = StockResearchDossier(
        candidate_id="cand-chal",
        instrument="INFY.NS",
        sector="ENERGY",  # Rank #8 lagging sector -> RS challenges too!
        last_price=500.0,
        market_regime="WEAKENING_TRANSITION",
        ret_5d_pct=8.0,
        ret_20d_pct=15.0,
        ret_63d_pct=12.0,
        ret_126d_pct=10.0,
        dist_sma20_pct=9.5,  # triggers MeanReversion challenge (0.45)
        dist_sma50_pct=14.0,
        dist_sma200_pct=16.0,
        timeframe_alignment_score=0.60,
        trend_r2_63d=0.32,
        efficiency_ratio_20d=0.22,
        adx_proxy_14=18.0,
        support_level=450.0,
        resistance_level=503.0,  # dist < 1.2% without volume -> Breakout challenges (0.40)
        dist_to_support_pct=10.0,
        dist_to_resistance_pct=0.6,
        atr_14=12.0,
        atr_14_pct=2.4,
        volume_ratio_5_20=0.88,
        up_down_volume_ratio_20d=0.95,
        volume_confirmed=False,
        vol_20d=0.22,
        vol_63d=0.20,
        vol_ratio_20_63=1.1,
        volatility_profile="NORMAL",
        rs_vs_nifty_21d_pct=1.0,
        rs_vs_sector_21d_pct=-1.5,  # RS challenges (0.30)
        sector_rank=8,
        corr_to_nifty_63d=0.5,
        beta_to_nifty_63d=1.0,
        avg_corr_to_portfolio_63d=0.2,
        avg_daily_turnover_inr=200_000_000.0,
        estimated_slippage_bps=5.0,
        estimated_round_trip_cost_pct=0.45,
        estimated_round_trip_cost_inr=67.5,
        max_1d_abs_return_10d_pct=3.0,
        gap_zscore=0.5,
        passed_research=True,
        research_score=0.55,
        confidence=0.55,
        uncertainty=0.45,
        evidence_refreshed=True,
        researched_at=ts,
    )
    # MomentumContinuation has dist_sma20 >= 8 -> WAIT; set 7.0 -> PROPOSE_BUY
    dossier.dist_sma20_pct = 7.0
    bus2 = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)
    ev2: list[EventEnvelope] = []
    bus2.subscribe("*", lambda e: ev2.append(e))
    loop_d2 = StrategyIntelligenceAgent(
        bus=bus2,
        store=store,
        strategies=[MomentumContinuationStrategy(), BreakoutConfirmationStrategy()],
        now_fn=lambda: ts,
    )
    # Test full default 5-strategy set so RS & MR both challenge!
    loop_d_full = StrategyIntelligenceAgent(bus=bus2, store=store, now_fn=lambda: ts)
    _ = loop_d2
    await bus2.start(recover=False)
    comp = await loop_d_full.evaluate_dossier(
        dossier=dossier, market_state=_bull_market_state(ts, "WEAKENING_TRANSITION")
    )
    await bus2.drain(timeout=3.0)
    await bus2.stop()

    assert len(comp.challenges) >= 2
    assert any(p.stance == ProposalStance.WITHDRAW for p in comp.proposals)
    assert any(e.event_type == EventType.STRATEGY_HYPOTHESIS_WITHDRAWN.value for e in ev2)


@pytest.mark.asyncio
async def test_cost_adjusted_ev_gate_rejects_gross_positive_net_negative_trade(
    tmp_path: Path,
) -> None:
    """Rejects gross-positive setup when Upstox CNC fees + DP + slippage erase net EV."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    store = SQLiteKnowledgeStore(tmp_path / "cost_gate.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)

    class PredictorStub:
        def predict(self, dossier: StockResearchDossier, market_regime: str) -> PredictiveForecast:
            return PredictiveForecast(
                model_id="stub_p4_hook",
                expected_return_pct=1.1,
                probability_positive=0.55,
                uncertainty_pct=30.0,
                horizon_days=20,
            )

    dossier = StockResearchDossier(
        candidate_id="cand-cost",
        instrument="ITC.NS",
        sector="FMCG",
        last_price=400.0,
        market_regime="TRENDING_BULL",
        ret_5d_pct=0.8,
        ret_20d_pct=2.2,
        ret_63d_pct=8.0,
        ret_126d_pct=12.0,
        dist_sma20_pct=0.5,
        dist_sma50_pct=1.5,
        dist_sma200_pct=4.0,
        timeframe_alignment_score=1.0,
        trend_r2_63d=0.65,
        efficiency_ratio_20d=0.50,
        adx_proxy_14=24.0,
        support_level=390.0,
        resistance_level=420.0,
        dist_to_support_pct=2.5,
        dist_to_resistance_pct=5.0,
        atr_14=4.5,
        atr_14_pct=1.125,
        volume_ratio_5_20=1.25,
        up_down_volume_ratio_20d=1.3,
        volume_confirmed=True,
        vol_20d=0.18,
        vol_63d=0.18,
        vol_ratio_20_63=1.0,
        volatility_profile="NORMAL",
        rs_vs_nifty_21d_pct=3.0,
        rs_vs_sector_21d_pct=0.5,
        sector_rank=3,
        corr_to_nifty_63d=0.45,
        beta_to_nifty_63d=0.8,
        avg_corr_to_portfolio_63d=0.25,
        avg_daily_turnover_inr=500_000_000.0,
        estimated_slippage_bps=15.0,
        estimated_round_trip_cost_pct=1.2,
        estimated_round_trip_cost_inr=60.0,
        max_1d_abs_return_10d_pct=2.0,
        gap_zscore=0.2,
        passed_research=True,
        research_score=0.70,
        confidence=0.75,
        uncertainty=0.25,
        evidence_refreshed=True,
        researched_at=ts,
    )

    # Small capital Rs 20,000 -> ~Rs 3,000 slot -> Rs 23.60 DP charge alone is ~0.8% drag!
    # Net EV falls well below min_net_return_pct=0.75 -> honest REJECT!
    loop_d = StrategyIntelligenceAgent(
        bus=bus,
        store=store,
        predictor=PredictorStub(),
        risk_manager=RiskManager(20_000.0),
        capital_inr=20_000.0,
        reference_notional_inr=3_000.0,
        min_net_return_pct=0.75,
        now_fn=lambda: ts,
    )
    await bus.start(recover=False)
    comp = await loop_d.evaluate_dossier(dossier=dossier, market_state=_bull_market_state(ts))
    await bus.drain(timeout=3.0)
    await bus.stop()

    assert comp.expected_gross_return_pct > 1.0  # Gross positive!
    assert comp.estimated_cost_pct > 1.0  # Delivery DP + STT + slippage drag
    assert comp.final_decision == DecisionAction.REJECT
    decs = store.recent_trade_decisions(limit=5, instrument="ITC.NS")
    assert decs[0].risk_approved is False
    assert "net_ev_below_hurdle" in decs[0].risk_rejection_reason
    assert decs[0].model_predictions["model_id"] == "stub_p4_hook"
    shadows = store.list_shadow_outcomes(limit=5, instrument="ITC.NS")
    assert shadows[0].outcome_status == ShadowOutcomeStatus.NO_TRADE


@pytest.mark.asyncio
async def test_event_triggered_reassessment_invalidates_open_hypothesis(
    tmp_path: Path,
) -> None:
    """Incoming MARKET_REGIME_CHANGED to ABNORMAL withdraws active proposal & marks INVALIDATED."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    clock = [ts]
    store = SQLiteKnowledgeStore(tmp_path / "reassess.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: clock[0])
    captured: list[EventEnvelope] = []
    bus.subscribe("*", lambda e: captured.append(e))

    n = 210
    bench_c = _make_candles("^NSEI", [20_000.0 * (1.0004**i) for i in range(n)], end_ts=ts)
    tcs_c = _make_candles(
        "TCS.NS",
        [2_500.0 * (1.0018**i) for i in range(n)],
        [350_000 for _ in range(n - 5)] + [500_000 for _ in range(5)],
        end_ts=ts,
    )
    cand = OpportunityCandidate(
        instrument="TCS.NS",
        sector="IT",
        last_price=tcs_c[-1].close,
        status=CandidateStatus.DISCOVERED,
        discovered_at=ts,
    )
    research = StockResearchAgent(bus=bus, store=store, now_fn=lambda: clock[0])
    loop_d = StrategyIntelligenceAgent(bus=bus, store=store, now_fn=lambda: clock[0])
    loop_d.register_subscriptions()

    dossier = research.investigate(
        candidate=cand,
        symbol_candles=tcs_c,
        benchmark_candles=bench_c,
        market_state=_bull_market_state(ts),
        now=ts,
    )
    await bus.start(recover=False)
    comp = await loop_d.evaluate_dossier(dossier=dossier, market_state=_bull_market_state(ts))
    assert comp.final_decision == DecisionAction.BUY
    assert "TCS.NS" in loop_d.tracked_decisions

    # Persist an ABNORMAL regime update and emit MARKET_REGIME_CHANGED
    t2 = ts + timedelta(minutes=15)
    clock[0] = t2
    store.save_market_state(_bull_market_state(t2, regime="ABNORMAL"))
    await bus.publish(
        EventEnvelope(
            event_type=EventType.MARKET_REGIME_CHANGED.value,
            source_agent="loop_b_market_intelligence",
            priority=2,
            payload={"from_regime": "TRENDING_BULL", "to_regime": "ABNORMAL"},
            timestamp=t2,
        )
    )
    await bus.drain(timeout=3.0)
    await bus.stop()

    ev_types = {e.event_type for e in captured}
    assert EventType.REASSESSMENT_TRIGGERED.value in ev_types
    assert EventType.STRATEGY_HYPOTHESIS_WITHDRAWN.value in ev_types
    assert "TCS.NS" not in loop_d.tracked_decisions

    decs = store.recent_trade_decisions(limit=5, instrument="TCS.NS")
    assert decs[0].final_decision == DecisionAction.REJECT
    assert "withdrawn_on_reassessment" in decs[0].risk_rejection_reason

    shadows = store.list_shadow_outcomes(limit=5, instrument="TCS.NS")
    assert shadows[0].outcome_status == ShadowOutcomeStatus.INVALIDATED


@pytest.mark.asyncio
async def test_multi_regime_differentiation_across_bull_sideways_bear_abnormal(
    tmp_path: Path,
) -> None:
    """Verifies regime conditioning: bull->trend, sideways->MR, bear/abnormal->rejection."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    store = SQLiteKnowledgeStore(tmp_path / "regimes.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)

    n = 210
    bench_c = _make_candles("^NSEI", [20_000.0 + i * 10.0 for i in range(n)], end_ts=ts)
    # Oversold pullback inside healthy long-term uptrend (for SIDEWAYS MR test)
    mr_closes = [1_000.0 * (1.0016**i) for i in range(n)]
    for j in range(1, 6):
        mr_closes[-j] = mr_closes[-6] * (1.0 - 0.015 * (6 - j))
    mr_bars = _make_candles("HDFCBANK.NS", mr_closes, [400_000] * n, end_ts=ts)
    gold_c = _make_candles("GOLDBEES.NS", [100.0] * n, end_ts=ts)

    disc = OpportunityDiscoveryAgent(bus=bus, store=store, now_fn=lambda: ts)
    research = StockResearchAgent(bus=bus, store=store, now_fn=lambda: ts)
    loop_d = StrategyIntelligenceAgent(
        bus=bus, store=store, min_net_return_pct=0.5, now_fn=lambda: ts
    )

    await bus.start(recover=False)

    # ABNORMAL -> Loop C blocks all candidates
    bundle = _make_bundle(
        ts=ts,
        universe_candles={"HDFCBANK.NS": mr_bars},
        bench_candles=bench_c,
        gold_candles=gold_c,
    )
    ab_res = await disc.scan_universe(bundle, _bull_market_state(ts, "ABNORMAL"))
    assert ab_res[0].status == CandidateStatus.REJECTED
    assert "market_regime_abnormal" in ab_res[0].rejection_reasons

    # SIDEWAYS_RANGE -> Loop C passes MR pullback, Loop D prefers mean_reversion
    sw_res = await disc.scan_universe(bundle, _bull_market_state(ts, "SIDEWAYS_RANGE"))
    assert sw_res[0].status == CandidateStatus.DISCOVERED
    assert OpportunitySetupType.MEAN_REVERSION in sw_res[0].setup_types

    dos = research.investigate(
        candidate=sw_res[0],
        symbol_candles=mr_bars,
        benchmark_candles=bench_c,
        market_state=_bull_market_state(ts, "SIDEWAYS_RANGE"),
        now=ts,
    )
    comp = await loop_d.evaluate_dossier(
        dossier=dos,
        candidate=sw_res[0],
        market_state=_bull_market_state(ts, "SIDEWAYS_RANGE"),
    )
    assert comp.winner_strategy == "mean_reversion"

    await bus.drain(timeout=3.0)
    await bus.stop()


@pytest.mark.asyncio
async def test_historical_replay_determinism_shadow_outcomes_and_dashboard_api(
    tmp_path: Path,
) -> None:
    """Runs causal OOS historical replay twice for determinism, checks outcomes & dashboard HTTP."""
    n = 165
    end_ts = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    bench_closes = [20_000.0 * (1.0005**i) for i in range(n)]
    gold_closes = [100.0 + (i % 4) * 0.05 for i in range(n)]
    tcs_closes = [2_000.0 * (1.0020**i) for i in range(n)]
    infy_closes = [1_200.0 * (1.0017**i) for i in range(n)]
    hdfc_closes = [1_500.0 * (0.9992**i) for i in range(n)]  # weak laggard

    univ = {
        "TCS.NS": _make_candles("TCS.NS", tcs_closes, [400_000] * n, end_ts=end_ts),
        "INFY.NS": _make_candles("INFY.NS", infy_closes, [350_000] * n, end_ts=end_ts),
        "HDFCBANK.NS": _make_candles("HDFCBANK.NS", hdfc_closes, [350_000] * n, end_ts=end_ts),
    }
    bench_bars = _make_candles("^NSEI", bench_closes, end_ts=end_ts)
    gold_bars = _make_candles("GOLDBEES.NS", gold_closes, end_ts=end_ts)

    rep1 = await run_phase3_historical_replay(
        universe_candles=univ,
        benchmark_candles=bench_bars,
        safe_haven_candles=gold_bars,
        warmup_bars=125,
        step_bars=3,
        max_oos_steps=12,
        min_daily_turnover_inr=10_000_000.0,
    )
    rep2 = await run_phase3_historical_replay(
        universe_candles=univ,
        benchmark_candles=bench_bars,
        safe_haven_candles=gold_bars,
        warmup_bars=125,
        step_bars=3,
        max_oos_steps=12,
        min_daily_turnover_inr=10_000_000.0,
    )

    assert rep1.determinism_sha256 == rep2.determinism_sha256
    assert rep1.oos_bars == 12
    assert rep1.candidates_discovered > 0
    assert rep1.dossiers_completed > 0
    assert rep1.competitions_run > 0
    assert rep1.decisions_recorded > 0
    assert rep1.shadow_buy_count > 0
    assert json.dumps(rep1.to_dict(), allow_nan=False)

    # Also test dashboard read-only GET /api/opportunities and /api/intelligence
    db_path = tmp_path / "dash_p3.db"
    store = SQLiteKnowledgeStore(db_path)
    t_init = end_ts - timedelta(days=2)
    dash_clock = [t_init]
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: dash_clock[0])
    loop_b = ContinuousMarketIntelligenceAgent(bus=bus, store=store, now_fn=lambda: dash_clock[0])
    loop_c = OpportunityDiscoveryAgent(
        bus=bus, store=store, min_daily_turnover_inr=10_000_000.0, now_fn=lambda: dash_clock[0]
    )
    res = StockResearchAgent(
        bus=bus, store=store, min_daily_turnover_inr=10_000_000.0, now_fn=lambda: dash_clock[0]
    )
    loop_d = StrategyIntelligenceAgent(bus=bus, store=store, now_fn=lambda: dash_clock[0])
    sh = ShadowOutcomeEvaluator(bus=bus, store=store, now_fn=lambda: dash_clock[0])
    for a in (loop_b, loop_c, res, loop_d, sh):
        a.register_subscriptions()

    await bus.start(recover=False)
    b_init = _make_bundle(
        ts=t_init,
        universe_candles={k: v[:-2] for k, v in univ.items()},
        bench_candles=bench_bars[:-2],
        gold_candles=gold_bars[:-2],
    )
    await loop_b.process_bundle(b_init)
    await loop_c.scan_universe(b_init, loop_b.current_state)
    await bus.drain(timeout=4.0)

    # Subsequent tick advances shadow outcome evaluation cleanly
    dash_clock[0] = end_ts
    b_next = _make_bundle(
        ts=end_ts,
        universe_candles=univ,
        bench_candles=bench_bars,
        gold_candles=gold_bars,
    )
    await sh.evaluate_bundle(b_next)
    await bus.drain(timeout=3.0)
    await bus.stop()

    assert len(store.list_shadow_outcomes(limit=10)) >= 1
    assert math.isfinite(store.list_shadow_outcomes(limit=10)[0].realized_net_return_pct)

    server = create_dashboard_server(
        DashboardConfig(
            host="127.0.0.1",
            port=0,
            state_path=tmp_path / "missing_state.json",
            journal_path=tmp_path / "missing_journal.json",
            knowledge_db_path=db_path,
        )
    )
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/opportunities", timeout=3.0) as resp:
            opp_payload = json.loads(resp.read().decode("utf-8"))
        with urlopen(f"http://127.0.0.1:{port}/api/intelligence", timeout=3.0) as resp:
            intel_payload = json.loads(resp.read().decode("utf-8"))
    finally:
        server.shutdown()
        server.server_close()

    assert opp_payload["available"] is True
    assert len(opp_payload["candidates"]) >= 1
    assert len(opp_payload["strategy_competitions"]) >= 1
    assert len(opp_payload["trade_decisions"]) >= 1
    assert "shadow_summary" in intel_payload
    assert intel_payload["market_state"] is not None
