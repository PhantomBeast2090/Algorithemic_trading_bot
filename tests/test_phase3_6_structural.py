"""Phase 3.6 regression tests: challenge policies, entry timing, regime intelligence,
trade economics, pure-NumPy probability calibration, reconciliation & ablation harness.
"""

from __future__ import annotations

import json
import math
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import urlopen

import pytest

from agents.calibration import (
    CalibrationSample,
    FrozenProbabilityCalibrator,
    IsotonicCalibrator,
    LogisticProbabilityCalibrator,
    PlattCalibrator,
    StratRegimeShrinkageCalibrator,
    compute_probability_calibration_metrics,
    evaluate_calibration_methods,
)
from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
from agents.contracts import DecisionAction
from agents.opportunity_contracts import (
    ProposalStance,
    ShadowLifecycleStage,
    ShadowOutcomeRecord,
    ShadowOutcomeStatus,
    StockResearchDossier,
    StrategyChallenge,
    StrategyHypothesisProposal,
)
from agents.phase3_6_validation import FrozenNSEDataset, run_policy_experiment
from agents.shadow_evaluator import simulate_shadow_record_bars
from agents.strategy_intelligence import (
    MomentumContinuationStrategy,
    StrategyIntelligenceAgent,
    evaluate_challenge_policy,
)
from agents.structural_policy import (
    ChallengePolicyAction,
    ChallengePolicyConfig,
    RegimePolicyConfig,
    StructuralPolicyConfig,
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
from backend.runtime import AsyncEventBus
from backtesting.costs import CostModel
from database.store import SQLiteKnowledgeStore


def _make_dossier(
    *,
    sym: str = "TCS.NS",
    px: float = 1000.0,
    dist_sma20: float = 2.0,
    dist_sma50: float = 5.0,
    dist_sma200: float = 12.0,
    dist_res: float = 3.0,
    pb20h: float = -2.2,
    ext_atr20: float = 1.2,
    ext_atr50: float = 2.5,
    rng5_atr: float = 2.0,
    vol_conf: bool = True,
    vol_ratio: float = 1.2,
    sector_rank: int = 2,
    rs_sec: float = 2.0,
    vol_prof: str = "NORMAL",
    refreshed: bool = False,
) -> StockResearchDossier:
    return StockResearchDossier(
        candidate_id="c-p36",
        instrument=sym,
        sector="IT",
        last_price=px,
        market_regime="TRENDING_BULL",
        ret_5d_pct=1.2,
        ret_20d_pct=5.0,
        ret_63d_pct=18.0,
        ret_126d_pct=25.0,
        dist_sma20_pct=dist_sma20,
        dist_sma50_pct=dist_sma50,
        dist_sma200_pct=dist_sma200,
        timeframe_alignment_score=1.0,
        trend_r2_63d=0.78,
        efficiency_ratio_20d=0.55,
        adx_proxy_14=28.0,
        support_level=px * 0.94,
        resistance_level=px * (1.0 + dist_res / 100.0),
        dist_to_support_pct=6.0,
        dist_to_resistance_pct=dist_res,
        atr_14=15.0,
        atr_14_pct=1.5,
        volume_ratio_5_20=vol_ratio,
        up_down_volume_ratio_20d=1.3,
        volume_confirmed=vol_conf,
        vol_20d=0.18,
        vol_63d=0.18,
        vol_ratio_20_63=1.0,
        volatility_profile=vol_prof,
        rs_vs_nifty_21d_pct=6.0,
        rs_vs_sector_21d_pct=rs_sec,
        sector_rank=sector_rank,
        corr_to_nifty_63d=0.5,
        beta_to_nifty_63d=1.0,
        avg_corr_to_portfolio_63d=0.25,
        avg_daily_turnover_inr=500_000_000.0,
        estimated_slippage_bps=5.0,
        estimated_round_trip_cost_pct=0.60,
        estimated_round_trip_cost_inr=150.0,
        max_1d_abs_return_10d_pct=2.4,
        gap_zscore=0.2,
        passed_research=True,
        research_score=0.82,
        confidence=0.80,
        uncertainty=0.20,
        evidence_refreshed=refreshed,
        researched_at=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),
        pullback_from_20d_high_pct=pb20h,
        extension_atr_sma20=ext_atr20,
        extension_atr_sma50=ext_atr50,
        consolidation_range_5d_atr=rng5_atr,
        breakout_retest_detected=False,
    )


def test_challenge_policy_covers_all_six_actions() -> None:
    """Every ChallengePolicyAction branch triggers deterministically under its rule."""
    cfg = ChallengePolicyConfig(enabled=True)

    # 1. Non-winner target -> NO_ACTION
    decs, veto, _, req_ev, _, _, _, _ = evaluate_challenge_policy(
        winner_strategy="momentum_continuation",
        challenges=[
            StrategyChallenge("breakout", "relative_strength", "non-winner", 0.4),
        ],
        dossier=_make_dossier(),
        cfg=cfg,
    )
    assert decs[0].action == ChallengePolicyAction.NO_ACTION.value
    assert not veto and not req_ev

    # 2. Breakout unconfirmed resistance -> REQUIRE_ADDITIONAL_EVIDENCE then HARD_VETO
    decs_req, veto_req, _, req_ev2, _, _, _, _ = evaluate_challenge_policy(
        winner_strategy="momentum_continuation",
        challenges=[StrategyChallenge("breakout", "momentum_continuation", "res", 0.4)],
        dossier=_make_dossier(refreshed=False),
        cfg=cfg,
    )
    assert decs_req[0].action == ChallengePolicyAction.REQUIRE_ADDITIONAL_EVIDENCE.value
    assert req_ev2 and not veto_req

    decs_veto, veto2, _, _, _, _, _, _ = evaluate_challenge_policy(
        winner_strategy="momentum_continuation",
        challenges=[StrategyChallenge("breakout", "momentum_continuation", "res", 0.4)],
        dossier=_make_dossier(refreshed=True),
        cfg=cfg,
    )
    assert decs_veto[0].action == ChallengePolicyAction.HARD_VETO.value
    assert veto2

    # 3. Weak sector rank >= 6 & positive rs_sec -> INCREASE_REQUIRED_EXPECTED_RETURN
    decs_ev, _, _, _, _, bump, cscale, _ = evaluate_challenge_policy(
        winner_strategy="momentum_continuation",
        challenges=[StrategyChallenge("relative_strength", "momentum_continuation", "sec", 0.3)],
        dossier=_make_dossier(sector_rank=7, rs_sec=1.5),
        cfg=cfg,
    )
    assert decs_ev[0].action == ChallengePolicyAction.INCREASE_REQUIRED_EXPECTED_RETURN.value
    assert bump == pytest.approx(cfg.weak_sector_ev_bump_pct)
    assert cscale == pytest.approx(cfg.weak_sector_conf_scale)

    # 4. Catch-up in strong sector (rank < 6, rs_sec < 0) -> ALLOW_WITH_RESTRICTIONS
    decs_all, _, _, _, _, _, _, sscale = evaluate_challenge_policy(
        winner_strategy="momentum_continuation",
        challenges=[StrategyChallenge("relative_strength", "momentum_continuation", "lag", 0.3)],
        dossier=_make_dossier(sector_rank=2, rs_sec=-1.0),
        cfg=cfg,
    )
    assert decs_all[0].action == ChallengePolicyAction.ALLOW_WITH_RESTRICTIONS.value
    assert sscale < 1.0

    # 5. Moderate falling-knife challenge -> REDUCE_CONFIDENCE
    decs_rc, veto_rc, _, _, _, _, cscale_rc, _ = evaluate_challenge_policy(
        winner_strategy="mean_reversion",
        challenges=[StrategyChallenge("vol_adjusted_trend", "mean_reversion", "vol", 0.5)],
        dossier=_make_dossier(dist_sma200=-2.5, vol_prof="EXPANDING"),
        cfg=cfg,
    )
    assert decs_rc[0].action == ChallengePolicyAction.REDUCE_CONFIDENCE.value
    assert not veto_rc and cscale_rc < 1.0


def test_entry_timing_waits_on_extension_and_accepts_controlled_pullback() -> None:
    """Extended highs emit WAIT while controlled retracements emit PROPOSE_BUY."""
    pol = StructuralPolicyConfig.phase3_6_entry_only("controlled_retracement")
    strat = MomentumContinuationStrategy()
    strat._policy = pol

    extended = _make_dossier(pb20h=-0.1, ext_atr20=3.1, ext_atr50=5.2, dist_res=0.8, vol_conf=False)
    p_ext = strat.evaluate(extended, None, None)
    assert p_ext.stance == ProposalStance.WAIT

    pullback = _make_dossier(pb20h=-2.3, ext_atr20=1.2, ext_atr50=2.5, dist_res=3.0, vol_conf=True)
    p_pb = strat.evaluate(pullback, None, None)
    assert p_pb.stance == ProposalStance.PROPOSE_BUY

    # Verify default baseline keeps Phase 3.5 behavior (PROPOSE_BUY on dist_sma20=5.0)
    base = MomentumContinuationStrategy()
    p_base = base.evaluate(_make_dossier(pb20h=-0.1, ext_atr20=3.1, dist_sma20=5.0), None, None)
    assert p_base.stance == ProposalStance.PROPOSE_BUY


@pytest.mark.asyncio
async def test_regime_intelligence_separates_weakening_from_healthy_bull(tmp_path: Path) -> None:
    """Loop B RegimePolicyConfig avoids sticky TRENDING_BULL when breadth/50d break."""
    store = SQLiteKnowledgeStore(tmp_path / "reg.db")
    t0 = datetime(2025, 1, 1, 9, 0, tzinfo=UTC)
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: t0)
    agent = ContinuousMarketIntelligenceAgent(
        bus=bus, store=store, regime_policy=RegimePolicyConfig(enabled=True), now_fn=lambda: t0
    )

    # Construct 210 benchmark bars that rally strongly then fade below SMA50 while above SMA200
    bench_bars: list[Candle] = []
    px = 20_000.0
    for i in range(220):
        t = t0 + timedelta(days=i)
        if i < 185:
            px *= 1.0022
        else:
            px *= 0.9965
        bench_bars.append(
            Candle(
                instrument_token="^NSEI",
                interval=Interval.ONE_DAY,
                open=px,
                high=px * 1.004,
                low=px * 0.996,
                close=px,
                volume=1,
                start_time=t,
            )
        )

    # Construct 6 stocks also pulling back below SMA50
    univ: dict[str, list[Candle]] = {}
    for sym in ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS"]:
        spx = 1000.0
        sbars: list[Candle] = []
        for i in range(220):
            t = t0 + timedelta(days=i)
            spx *= 1.002 if i < 180 else 0.9955
            sbars.append(
                Candle(
                    instrument_token=sym,
                    interval=Interval.ONE_DAY,
                    open=spx,
                    high=spx * 1.005,
                    low=spx * 0.995,
                    close=spx,
                    volume=200_000,
                    start_time=t,
                )
            )
        univ[sym] = sbars

    qb = QuoteBatchResult(
        quotes={
            s: ValidatedQuote(
                s, None, b[-1].close, b[-1].volume, t0, "test", DataTier.LIVE_MARKET, 0.0, True
            )
            for s, b in univ.items()
        },
        valid_marks={s: b[-1].close for s, b in univ.items()},
        quote_timestamps=dict.fromkeys(univ, t0),
        volumes={s: b[-1].volume for s, b in univ.items()},
        rejected={},
        source="test",
        fetched_at=t0,
    )
    bundle = MarketObservationBundle(
        timestamp=t0,
        market_open=True,
        quote_batch=qb,
        benchmark_symbol="^NSEI",
        benchmark_candles=bench_bars,
        benchmark_live_price=bench_bars[-1].close,
        safe_haven_symbol=None,
        safe_haven_candles=[],
        safe_haven_live_price=None,
        universe_candles=univ,
        sector_index_candles={},
        health=DataSourceHealth("test", "HEALTHY", 1.0, 0, 0, t0),
    )
    ms = await agent.process_bundle(bundle)
    assert ms.regime_substate == "WEAKENING_BULL"
    assert ms.primary_regime in {"WEAKENING_TRANSITION", "SIDEWAYS_RANGE"}
    assert ms.participation_healthy is False


def test_causal_atr_trailing_stop_updates_strictly_next_bar() -> None:
    """Trailing stop lifts only after bar t check, never triggering retroactively same bar."""
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    cm = CostModel.upstox_delivery()
    rec = ShadowOutcomeRecord(
        decision_id="trail-1",
        instrument="TCS.NS",
        strategy_selected="momentum_continuation",
        final_decision="BUY",
        market_regime="TRENDING_BULL",
        entry_price=100.0,
        stop_loss_price=95.0,
        target_price=150.0,
        horizon_days=10,
        proposed_qty=25,
        predicted_gross_return_pct=2.0,
        predicted_net_return_pct=1.4,
        estimated_cost_pct=0.6,
        decision_timestamp=t0,
        latest_price=100.0,
        evaluated_at=t0,
        lifecycle_stage=ShadowLifecycleStage.PROPOSED,
        trailing_stop_atr=2.0,
        trailing_activation_atr=1.5,
        atr_14_at_entry=4.0,
    )
    # Bar t1 opens 100, rallies to high 115 (>= 100 + 1.5*4 = 106), low=96 (> 95 initial stop).
    # Trailing stop becomes max(95, 115 - 2*4=107) = 107 AFTER bar t1 close!
    # Bar t2 low drops to 105.0 <= 107 -> exits at 107.0 (net profitable after fees!).
    bars = [
        Candle(
            instrument_token="TCS.NS",
            interval=Interval.ONE_DAY,
            open=100.0,
            high=115.0,
            low=96.0,
            close=112.0,
            volume=100_000,
            start_time=t0 + timedelta(days=1),
        ),
        Candle(
            instrument_token="TCS.NS",
            interval=Interval.ONE_DAY,
            open=111.0,
            high=112.0,
            low=105.0,
            close=106.0,
            volume=100_000,
            start_time=t0 + timedelta(days=2),
        ),
    ]
    changed = simulate_shadow_record_bars(rec, bars, cost_model=cm, as_of=t0 + timedelta(days=3))
    assert changed is True
    assert rec.outcome_status == ShadowOutcomeStatus.WIN
    assert rec.realized_net_pnl_inr > 0
    assert rec.stop_loss_price == pytest.approx(107.0)
    assert rec.latest_price == pytest.approx(107.0)


@pytest.mark.asyncio
async def test_economics_min_notional_and_calibration_engine(tmp_path: Path) -> None:
    """Tests ₹20k min viable notional gate, PAVA monotonicity, empty Brier=None & cal methods."""
    store = SQLiteKnowledgeStore(tmp_path / "econ.db")
    t0 = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
    bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: t0)
    pol = StructuralPolicyConfig.phase3_6_economics_only(min_viable_notional_inr=20_000.0)
    # Force low capital slot budget so notional < 20k triggers gate failure cleanly
    loop_d = StrategyIntelligenceAgent(
        bus=bus, store=store, capital_inr=60_000.0, policy=pol, now_fn=lambda: t0
    )
    comp = await loop_d.evaluate_dossier(dossier=_make_dossier(px=1000.0))
    assert comp.final_decision == DecisionAction.REJECT
    assert "below_min_viable_notional" in comp.rationale

    # Empty probability calibration metrics return None rather than 0.0
    empty_m = compute_probability_calibration_metrics([], [])
    assert empty_m["n"] == 0
    assert empty_m["brier_score"] is None
    assert empty_m["log_loss"] is None

    # Isotonic PAVA enforces monotone non-decreasing predictions
    iso = IsotonicCalibrator().fit(
        [0.2, 0.4, 0.6, 0.8, 0.3, 0.5, 0.7, 0.9], [0, 1, 0, 1, 0, 1, 1, 1]
    )
    preds = [iso.predict(x) for x in (0.2, 0.4, 0.6, 0.8)]
    assert all(preds[i] <= preds[i + 1] + 1e-12 for i in range(len(preds) - 1))

    # Full calibrator comparison across all 5 methods produces finite Brier/LogLoss
    samples = [
        CalibrationSample(
            strategy="momentum_continuation" if i % 2 == 0 else "relative_strength",
            regime="TRENDING_BULL" if i % 3 else "SIDEWAYS_RANGE",
            raw_win_prob=0.45 + 0.02 * (i % 8),
            trend_r2_63d=0.4 + 0.05 * (i % 6),
            rs_vs_nifty_21d_pct=1.0 + (i % 5),
            ext_atr_sma20=1.2,
            regime_is_healthy=1.0 if i % 3 else 0.0,
            has_winner_challenge=0.0 if i % 2 == 0 else 1.0,
            realized_win=1 if (i % 2 == 0 and i % 3 != 0) else 0,
            realized_gross_ret_pct=4.5 if (i % 2 == 0 and i % 3 != 0) else -3.5,
            realized_net_ret_pct=3.9 if (i % 2 == 0 and i % 3 != 0) else -4.1,
            estimated_cost_pct=0.60,
        )
        for i in range(30)
    ]
    cmp_res = evaluate_calibration_methods(samples[:20], samples[20:])
    for m_name in (
        "platt_scaling",
        "logistic_regression",
        "isotonic_pava",
        "strat_regime_shrinkage",
    ):
        assert math.isfinite(cmp_res[m_name]["eval"]["brier_score"])
        assert math.isfinite(cmp_res[m_name]["eval"]["log_loss"])
    assert isinstance(
        PlattCalibrator()
        .fit([s.raw_win_prob for s in samples], [s.realized_win for s in samples])
        .predict(0.5),
        float,
    )
    assert isinstance(LogisticProbabilityCalibrator().fit(samples), LogisticProbabilityCalibrator)
    assert isinstance(StratRegimeShrinkageCalibrator().fit(samples), StratRegimeShrinkageCalibrator)
    frz = FrozenProbabilityCalibrator.fit_from_samples(samples, method="platt_scaling")
    p_cal, brk_ev, _ = frz.predict_proposal(
        proposal=StrategyHypothesisProposal(
            strategy_name="momentum_continuation",
            instrument="TCS.NS",
            stance=ProposalStance.PROPOSE_BUY,
            regime_suitability=1.0,
            raw_score=0.7,
            adjusted_score=0.7,
            expected_gross_return_pct=2.5,
            expected_risk_pct=3.5,
            win_probability=0.62,
            confidence=0.62,
            uncertainty_pct=38.0,
            horizon_days=30,
            entry_price=1000.0,
            stop_loss_price=965.0,
            target_price=1075.0,
            entry_conditions="ok",
            exit_conditions="ok",
            target_return_pct=7.5,
        ),
        dossier=_make_dossier(),
        market_state=None,
        has_winner_challenge=False,
    )
    assert 0.05 <= p_cal <= 0.95 and math.isfinite(brk_ev)


@pytest.mark.asyncio
async def test_policy_experiment_reconciliation_and_dashboard_phase36_route(tmp_path: Path) -> None:
    """Verifies trade-count reconciliation & /api/validation/phase36."""
    start = datetime(2024, 1, 1, 9, 0, tzinfo=UTC)
    bench = [
        Candle(
            instrument_token="^NSEI",
            interval=Interval.ONE_DAY,
            open=20000 + i * 12,
            high=20050 + i * 12,
            low=19950 + i * 12,
            close=20020 + i * 12,
            volume=1,
            start_time=start + timedelta(days=i),
        )
        for i in range(260)
    ]
    univ = {}
    for sym, drift in [("RELIANCE.NS", 0.0018), ("TCS.NS", 0.0015), ("INFY.NS", -0.0005)]:
        px = 1000.0
        bars = []
        for i in range(260):
            px *= 1.0 + drift + (0.004 if i % 7 == 0 else -0.002)
            bars.append(
                Candle(
                    instrument_token=sym,
                    interval=Interval.ONE_DAY,
                    open=px * 0.995,
                    high=px * 1.01,
                    low=px * 0.99,
                    close=px,
                    volume=400_000,
                    start_time=start + timedelta(days=i),
                )
            )
        univ[sym] = bars
    ds = FrozenNSEDataset(
        universe_candles=univ,
        benchmark_candles=bench,
        safe_haven_candles=[],
        sector_index_candles={},
        cutoff_utc=bench[-1].start_time.isoformat(),
        dataset_sha256="syn-test",
    )
    res = await run_policy_experiment(
        ds, StructuralPolicyConfig.phase3_5_baseline(), warmup_bars=120, step_bars=10
    )
    rec = res["reconciliation"]
    assert rec["unique_executed_trades"] == sum(rec["unique_executed_by_winner"].values())
    assert res["determinism_sha256"]

    # Read-only GET /api/validation/phase36 HTTP test
    p36_file = tmp_path / "p36.json"
    p36_file.write_text(
        json.dumps({"final_decision": {"code": "B", "label": "B. Test"}, "ablation_runs": {}}),
        encoding="utf-8",
    )
    srv = create_dashboard_server(
        DashboardConfig(host="127.0.0.1", port=0, phase36_report_path=p36_file)
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        with urlopen(f"http://127.0.0.1:{port}/api/validation/phase36", timeout=3) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body["available"] is True
            assert body["report"]["final_decision"]["code"] == "B"
    finally:
        srv.shutdown()
        srv.server_close()
