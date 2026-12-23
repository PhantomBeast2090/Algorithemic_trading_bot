"""Phase 3.5 verification tests: causal execution, EV separation, lifecycle & validation."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import urlopen

import pytest

from agents._quant_helpers import series_with_live
from agents.opportunity_contracts import (
    ShadowLifecycleStage,
    ShadowOutcomeRecord,
    ShadowOutcomeStatus,
    StockResearchDossier,
)
from agents.shadow_evaluator import (
    ShadowOutcomeEvaluator,
    simulate_shadow_record_bars,
    summarize_shadow_outcomes,
)
from agents.strategy_intelligence import (
    MomentumContinuationStrategy,
    StrategyIntelligenceAgent,
)
from agents.validation_framework import (
    compute_calibration_report,
    run_comprehensive_validation,
)
from backend.dashboard.server import DashboardConfig, create_dashboard_server
from backend.marketdata.models import Candle, Interval
from backend.runtime import AsyncEventBus
from backtesting.costs import CostModel
from database.store import SQLiteKnowledgeStore


def _bar(
    sym: str, dt: datetime, o: float, h: float, low: float, c: float, v: int = 200_000
) -> Candle:
    return Candle(
        instrument_token=sym,
        interval=Interval.ONE_DAY,
        start_time=dt,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
    )


def test_series_with_live_replaces_same_ist_day_without_shifting() -> None:
    """Same IST date live quote replaces last close rather than adding an extra day."""
    d0 = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    d1 = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)  # 05:30 IST Dec 17
    live_same = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)  # 12:00 IST Dec 17
    live_next = datetime(2026, 12, 18, 6, 30, tzinfo=UTC)  # 12:00 IST Dec 18

    bars = [
        _bar("TCS.NS", d0, 100.0, 101.0, 99.0, 100.0),
        _bar("TCS.NS", d1, 100.0, 102.0, 99.5, 101.0),
    ]
    same_series = series_with_live(bars, 103.5, live_ts=live_same)
    assert same_series == [100.0, 103.5]

    next_series = series_with_live(bars, 104.0, live_ts=live_next)
    assert next_series == [100.0, 101.0, 104.0]


def test_probability_weighted_ev_separated_from_target_return() -> None:
    """Expected gross return equals p * target - (1 - p) * risk, strictly < target."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    dos = StockResearchDossier(
        candidate_id="c1",
        instrument="TCS.NS",
        sector="IT",
        last_price=1000.0,
        market_regime="TRENDING_BULL",
        ret_5d_pct=2.0,
        ret_20d_pct=5.0,
        ret_63d_pct=18.0,
        ret_126d_pct=25.0,
        dist_sma20_pct=2.0,
        dist_sma50_pct=5.0,
        dist_sma200_pct=12.0,
        timeframe_alignment_score=1.0,
        trend_r2_63d=0.80,
        efficiency_ratio_20d=0.60,
        adx_proxy_14=28.0,
        support_level=950.0,
        resistance_level=1030.0,
        dist_to_support_pct=5.0,
        dist_to_resistance_pct=3.0,
        atr_14=15.0,
        atr_14_pct=1.5,
        volume_ratio_5_20=1.2,
        up_down_volume_ratio_20d=1.3,
        volume_confirmed=True,
        vol_20d=0.18,
        vol_63d=0.18,
        vol_ratio_20_63=1.0,
        volatility_profile="NORMAL",
        rs_vs_nifty_21d_pct=6.0,
        rs_vs_sector_21d_pct=2.0,
        sector_rank=2,
        corr_to_nifty_63d=0.5,
        beta_to_nifty_63d=1.0,
        avg_corr_to_portfolio_63d=0.3,
        avg_daily_turnover_inr=500_000_000.0,
        estimated_slippage_bps=5.0,
        estimated_round_trip_cost_pct=0.5,
        estimated_round_trip_cost_inr=75.0,
        max_1d_abs_return_10d_pct=2.5,
        gap_zscore=0.2,
        passed_research=True,
        research_score=0.8,
        confidence=0.8,
        uncertainty=0.2,
        researched_at=ts,
    )
    prop = MomentumContinuationStrategy().evaluate(dos, None, None)
    expected_ev = (
        prop.win_probability * prop.target_return_pct
        - (1.0 - prop.win_probability) * prop.expected_risk_pct
    )
    assert prop.expected_gross_return_pct == pytest.approx(expected_ev, abs=1e-6)
    assert prop.target_return_pct > prop.expected_gross_return_pct


def test_shadow_causal_next_open_adverse_gap_tiebreak_and_expiry() -> None:
    """Enforces next-bar open entry, gap-stop, conservative stop-first tiebreak & expiry."""
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    t1 = t0 + timedelta(days=1)
    t2 = t0 + timedelta(days=2)
    t3 = t0 + timedelta(days=3)
    cm = CostModel.upstox_delivery()

    # 1. Decision-bar t0 close is NEVER used as entry fill; next bar t1 open (102) IS!
    # Also on t2, BOTH low<=stop (95) AND high>=target (110) occur -> conservative STOP FIRST!
    rec = ShadowOutcomeRecord(
        decision_id="dec-1",
        instrument="TCS.NS",
        strategy_selected="momentum_continuation",
        final_decision="BUY",
        market_regime="TRENDING_BULL",
        entry_price=100.0,
        stop_loss_price=96.0,
        target_price=108.0,
        horizon_days=5,
        proposed_qty=10,
        predicted_gross_return_pct=2.5,
        predicted_net_return_pct=1.8,
        estimated_cost_pct=0.7,
        decision_timestamp=t0,
        latest_price=100.0,
        evaluated_at=t0,
        lifecycle_stage=ShadowLifecycleStage.PROPOSED,
        slippage_bps_per_side=10.0,
    )
    bars = [
        _bar("TCS.NS", t0, 99.0, 101.0, 98.5, 100.0),
        _bar("TCS.NS", t1, 102.0, 104.0, 101.0, 103.0),  # fills entry at 102 * 1.001
        _bar("TCS.NS", t2, 103.0, 110.0, 95.0, 106.0),  # both stop & target hit -> stop first!
    ]
    changed = simulate_shadow_record_bars(
        rec, bars, cost_model=cm, default_slippage_bps=10.0, as_of=t3
    )
    assert changed is True
    assert rec.lifecycle_stage == ShadowLifecycleStage.CLOSED
    assert rec.outcome_status == ShadowOutcomeStatus.LOSS
    assert rec.entry_price == pytest.approx(102.0)
    assert rec.entry_fill_price == pytest.approx(102.0 * 1.001)
    assert rec.exit_fill_price == pytest.approx(96.0 * 0.999)
    assert rec.bars_elapsed == 2
    assert "stop_loss_hit" in rec.close_reason
    assert rec.entry_charges_inr > 0 and rec.exit_charges_inr > 0 and rec.slippage_inr > 0

    # 2. Adverse gap open below stop exits at open (90.0) rather than stop (96.0)
    rec_gap = ShadowOutcomeRecord(
        decision_id="dec-2",
        instrument="TCS.NS",
        strategy_selected="momentum_continuation",
        final_decision="BUY",
        market_regime="TRENDING_BULL",
        entry_price=100.0,
        stop_loss_price=96.0,
        target_price=108.0,
        horizon_days=5,
        proposed_qty=10,
        predicted_gross_return_pct=2.5,
        predicted_net_return_pct=1.8,
        estimated_cost_pct=0.7,
        decision_timestamp=t0,
        latest_price=100.0,
        evaluated_at=t0,
        lifecycle_stage=ShadowLifecycleStage.PROPOSED,
        slippage_bps_per_side=10.0,
    )
    bars_gap = [
        _bar("TCS.NS", t0, 99.0, 101.0, 98.5, 100.0),
        _bar("TCS.NS", t1, 100.0, 101.0, 99.0, 100.0),
        _bar("TCS.NS", t2, 90.0, 95.0, 89.0, 91.0),  # gaps open at 90 < 96 stop
    ]
    simulate_shadow_record_bars(
        rec_gap, bars_gap, cost_model=cm, default_slippage_bps=10.0, as_of=t3
    )
    assert rec_gap.exit_fill_price == pytest.approx(90.0 * 0.999)
    assert "stop_gap_open_hit" in rec_gap.close_reason

    # 3. Expiry cleanly reaches EXPIRED after exact horizon_days bars
    rec_exp = ShadowOutcomeRecord(
        decision_id="dec-3",
        instrument="TCS.NS",
        strategy_selected="momentum_continuation",
        final_decision="BUY",
        market_regime="TRENDING_BULL",
        entry_price=100.0,
        stop_loss_price=80.0,
        target_price=150.0,
        horizon_days=2,
        proposed_qty=10,
        predicted_gross_return_pct=2.5,
        predicted_net_return_pct=1.8,
        estimated_cost_pct=0.7,
        decision_timestamp=t0,
        latest_price=100.0,
        evaluated_at=t0,
        lifecycle_stage=ShadowLifecycleStage.PROPOSED,
        slippage_bps_per_side=5.0,
    )
    simulate_shadow_record_bars(
        rec_exp,
        [
            _bar("TCS.NS", t1, 100.0, 102.0, 99.0, 101.0),
            _bar("TCS.NS", t2, 101.0, 103.0, 100.0, 102.0),
        ],
        cost_model=cm,
        default_slippage_bps=5.0,
        as_of=t3,
    )
    assert rec_exp.lifecycle_stage == ShadowLifecycleStage.EXPIRED
    assert rec_exp.outcome_status == ShadowOutcomeStatus.EXPIRED
    assert rec_exp.bars_elapsed == 2


@pytest.mark.asyncio
async def test_non_overlapping_shadow_position_blocks_duplicate_entry(tmp_path: Path) -> None:
    """Loop D refuses duplicate overlapping BUY while same symbol remains OPEN."""
    ts = datetime(2026, 12, 17, 6, 0, tzinfo=UTC)
    store = SQLiteKnowledgeStore(tmp_path / "overlap.db")
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: ts)
    loop_d = StrategyIntelligenceAgent(bus=bus, store=store, now_fn=lambda: ts)

    dos = StockResearchDossier(
        candidate_id="c-ov",
        instrument="TCS.NS",
        sector="IT",
        last_price=1000.0,
        market_regime="TRENDING_BULL",
        ret_5d_pct=2.0,
        ret_20d_pct=5.0,
        ret_63d_pct=25.0,
        ret_126d_pct=30.0,
        dist_sma20_pct=2.0,
        dist_sma50_pct=5.0,
        dist_sma200_pct=12.0,
        timeframe_alignment_score=1.0,
        trend_r2_63d=0.85,
        efficiency_ratio_20d=0.65,
        adx_proxy_14=30.0,
        support_level=950.0,
        resistance_level=1030.0,
        dist_to_support_pct=5.0,
        dist_to_resistance_pct=3.0,
        atr_14=15.0,
        atr_14_pct=1.5,
        volume_ratio_5_20=1.25,
        up_down_volume_ratio_20d=1.35,
        volume_confirmed=True,
        vol_20d=0.18,
        vol_63d=0.18,
        vol_ratio_20_63=1.0,
        volatility_profile="NORMAL",
        rs_vs_nifty_21d_pct=6.0,
        rs_vs_sector_21d_pct=2.0,
        sector_rank=2,
        corr_to_nifty_63d=0.5,
        beta_to_nifty_63d=1.0,
        avg_corr_to_portfolio_63d=0.3,
        avg_daily_turnover_inr=500_000_000.0,
        estimated_slippage_bps=5.0,
        estimated_round_trip_cost_pct=0.5,
        estimated_round_trip_cost_inr=75.0,
        max_1d_abs_return_10d_pct=2.5,
        gap_zscore=0.2,
        passed_research=True,
        research_score=0.85,
        confidence=0.85,
        uncertainty=0.15,
        researched_at=ts,
    )
    await bus.start(recover=False)
    c1 = await loop_d.evaluate_dossier(dossier=dos)
    assert c1.final_decision.value == "BUY"
    assert (
        store.list_shadow_outcomes(limit=5, instrument="TCS.NS")[0].lifecycle_stage
        == ShadowLifecycleStage.PROPOSED
    )

    c2 = await loop_d.evaluate_dossier(dossier=dos)
    assert c2.final_decision.value == "HOLD"
    assert "Non-overlapping" in c2.rationale
    await bus.drain(timeout=2.0)
    await bus.stop()


@pytest.mark.asyncio
async def test_validation_framework_calibration_and_dashboard_validation_api(
    tmp_path: Path,
) -> None:
    """Runs multi-regime synthetic validation, checks calibration stats & GET /api/validation."""
    n = 280
    end_ts = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    start_ts = end_ts - timedelta(days=n - 1)
    bench = [
        _bar(
            "^NSEI",
            start_ts + timedelta(days=i),
            20_000.0 + i * 12.0,
            20_000.0 + i * 12.0 + 40.0,
            20_000.0 + i * 12.0 - 40.0,
            20_000.0 + i * 12.0,
        )
        for i in range(n)
    ]
    gold = [
        _bar(
            "GOLDBEES.NS",
            start_ts + timedelta(days=i),
            100.0,
            100.2,
            99.8,
            100.0,
        )
        for i in range(n)
    ]
    univ = {
        sym: [
            _bar(
                sym,
                start_ts + timedelta(days=i),
                1_000.0 * (rate**i),
                1_000.0 * (rate**i) * 1.01,
                1_000.0 * (rate**i) * 0.99,
                1_000.0 * (rate**i),
                350_000,
            )
            for i in range(n)
        ]
        for sym, rate in [("TCS.NS", 1.0020), ("INFY.NS", 1.0016), ("RELIANCE.NS", 0.9992)]
    }

    rep = await run_comprehensive_validation(
        universe_candles=univ,
        benchmark_candles=bench,
        safe_haven_candles=gold,
        warmup_bars=180,
        step_bars=10,
        min_daily_turnover_inr=10_000_000.0,
    )
    assert rep["config"]["universe_count"] == 3
    assert "collective_performance" in rep
    assert len(rep["strategy_performance"]) == 5
    assert len(rep["cost_sensitivity"]) == 4
    assert "accepted_false_positive_rate_pct" in rep["counterfactuals"]
    assert "proposal_jaccard_overlap" in rep["competition_audit"]
    assert rep["assessment"]["code"] in {"A", "B", "C"}
    assert json.dumps(rep, allow_nan=False)

    # Test compute_calibration_report directly on sample outcomes
    cal = compute_calibration_report(
        [
            ShadowOutcomeRecord(
                decision_id="d1",
                instrument="TCS.NS",
                strategy_selected="momentum_continuation",
                final_decision="BUY",
                market_regime="TRENDING_BULL",
                entry_price=100.0,
                stop_loss_price=95.0,
                target_price=110.0,
                horizon_days=10,
                proposed_qty=10,
                predicted_gross_return_pct=3.0,
                predicted_net_return_pct=2.2,
                estimated_cost_pct=0.8,
                decision_timestamp=start_ts,
                latest_price=105.0,
                evaluated_at=end_ts,
                entry_fill_price=100.1,
                realized_gross_return_pct=5.0,
                realized_net_return_pct=4.1,
                realized_net_pnl_inr=410.0,
                outcome_status=ShadowOutcomeStatus.WIN,
                lifecycle_stage=ShadowLifecycleStage.CLOSED,
                target_return_pct=10.0,
                win_probability=0.60,
                confidence=0.80,
            )
        ],
        group_name="unit",
    )
    assert cal["n"] == 1
    assert cal["brier_score"] == pytest.approx(0.16, abs=1e-4)

    val_path = tmp_path / "phase3_5_val.json"
    val_path.write_text(json.dumps(rep, allow_nan=False), encoding="utf-8")
    server = create_dashboard_server(
        DashboardConfig(
            host="127.0.0.1",
            port=0,
            state_path=tmp_path / "no_state.json",
            journal_path=tmp_path / "no_journal.json",
            validation_report_path=val_path,
        )
    )
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/validation", timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    finally:
        server.shutdown()
        server.server_close()

    assert payload["available"] is True
    assert payload["report"]["determinism_sha256"] == rep["determinism_sha256"]
    _ = (ShadowOutcomeEvaluator, summarize_shadow_outcomes)
