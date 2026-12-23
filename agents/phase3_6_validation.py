"""Phase 3.6 Chronological Split, Ablation & Independent Revalidation Harness.

Preserves an immutable historical NSE snapshot (cutoff <= 2026-12-16 23:59 UTC),
separates strict chronological windows:
- TRAIN:      2022-10-10 .. 2024-06-30  (policy & calibrator fitting ONLY)
- VALIDATION: 2024-07-01 .. 2025-06-30  (calibrator / structural ablation check)
- HOLDOUT:    2025-07-01 .. 2026-12-16  (strictly untouched final evaluation)

Evaluates Baseline A through Combined F cleanly under identical Upstox CNC cost
assumptions, reconciles strategy vs. collective trade counts without double counting,
runs entry-timing / economics / calibration sub-studies, and reports bootstrap 95%
confidence intervals + permutation p-values vs. Baseline A and matched benchmarks.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import tempfile
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from agents._quant_helpers import estimate_delivery_round_trip_cost
from agents.calibration import (
    CalibrationSample,
    FrozenProbabilityCalibrator,
    compute_probability_calibration_metrics,
    evaluate_calibration_methods,
)
from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
from agents.contracts import DecisionAction
from agents.market_state import MarketState
from agents.opportunity_contracts import (
    CandidateStatus,
    ProposalStance,
    ShadowLifecycleStage,
    ShadowOutcomeRecord,
    ShadowOutcomeStatus,
)
from agents.opportunity_discovery import OpportunityDiscoveryAgent
from agents.shadow_evaluator import (
    _utc_ts,
    simulate_shadow_record_bars,
)
from agents.stock_research import StockResearchAgent
from agents.strategy_intelligence import (
    BreakoutConfirmationStrategy,
    CompetingStrategy,
    MeanReversionPullbackStrategy,
    MomentumContinuationStrategy,
    RelativeStrengthRotationStrategy,
    StrategyIntelligenceAgent,
    VolAdjustedTrendStrategy,
)
from agents.structural_policy import StructuralPolicyConfig
from agents.validation_framework import (
    _build_snapshot_bundle,
    _forward_next_open_net_return_pct,
    compute_calibration_report,
    compute_strategy_metrics,
)
from backend.marketdata.hub import NSE_SECTOR_INDICES, LiveMarketDataHub
from backend.marketdata.models import Candle, Interval
from backend.runtime.bus import AsyncEventBus
from backtesting.costs import CostModel
from database.store import SQLiteKnowledgeStore
from strategies.portfolio.base import NIFTY50_UNIVERSE, resolve_sector

TRAIN_END_UTC = datetime(2024, 6, 30, 23, 59, 59, tzinfo=UTC)
VAL_END_UTC = datetime(2025, 6, 30, 23, 59, 59, tzinfo=UTC)
FREEZE_CUTOFF_UTC = datetime(2026, 12, 16, 23, 59, 59, tzinfo=UTC)


@dataclass(slots=True)
class FrozenNSEDataset:
    """Immutable historical NSE daily OHLCV dataset with SHA-256 fingerprint."""

    universe_candles: dict[str, list[Candle]]
    benchmark_candles: list[Candle]
    safe_haven_candles: list[Candle]
    sector_index_candles: dict[str, list[Candle]]
    cutoff_utc: str
    dataset_sha256: str


def _split_for_ts(ts: datetime) -> str:
    t = _utc_ts(ts)
    if t <= TRAIN_END_UTC:
        return "TRAIN"
    if t <= VAL_END_UTC:
        return "VALIDATION"
    return "HOLDOUT"


def _bars_to_rows(bars: list[Candle]) -> list[list[Any]]:
    return [
        [
            _utc_ts(b.start_time).isoformat(),
            round(float(b.open), 4),
            round(float(b.high), 4),
            round(float(b.low), 4),
            round(float(b.close), 4),
            int(b.volume),
        ]
        for b in bars
    ]


def _rows_to_bars(sym: str, rows: list[list[Any]]) -> list[Candle]:
    return [
        Candle(
            instrument_token=sym,
            interval=Interval.ONE_DAY,
            start_time=datetime.fromisoformat(str(r[0])),
            open=float(r[1]),
            high=float(r[2]),
            low=float(r[3]),
            close=float(r[4]),
            volume=int(r[5]),
        )
        for r in rows
    ]


def freeze_nse_dataset(
    output_path: Path = Path(".reports/phase3_6_frozen_dataset.json"),
    *,
    universe_limit: int = 30,
    lookback_days: int = 365 * 5,
    cutoff_utc: datetime = FREEZE_CUTOFF_UTC,
) -> FrozenNSEDataset:
    """Download, filter <= cutoff_utc, and deterministically freeze the NSE dataset."""
    hub = LiveMarketDataHub(history_cache_ttl_seconds=0.0)
    syms = list(NIFTY50_UNIVERSE[:universe_limit])
    targets = syms + ["^NSEI", "GOLDBEES.NS"] + list(NSE_SECTOR_INDICES.values())
    hist = hub.fetch_historical_ohlcv(
        targets, interval=Interval.ONE_DAY, lookback_days=lookback_days
    )

    def _filt(bars: list[Candle]) -> list[Candle]:
        return [b for b in bars if _utc_ts(b.start_time) <= cutoff_utc]

    univ = {s: _filt(hist.get(s, [])) for s in syms if len(_filt(hist.get(s, []))) >= 400}
    bench = _filt(hist.get("^NSEI", []))
    gold = _filt(hist.get("GOLDBEES.NS", []))
    sec = {
        k: _filt(hist.get(v, []))
        for k, v in NSE_SECTOR_INDICES.items()
        if len(_filt(hist.get(v, []))) >= 200
    }

    payload = {
        "cutoff_utc": cutoff_utc.isoformat(),
        "universe": {s: _bars_to_rows(univ[s]) for s in sorted(univ)},
        "benchmark": _bars_to_rows(bench),
        "safe_haven": _bars_to_rows(gold),
        "sectors": {k: _bars_to_rows(sec[k]) for k in sorted(sec)},
    }
    raw_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ds_hash = hashlib.sha256(raw_bytes).hexdigest()[:16]
    payload["dataset_sha256"] = ds_hash
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload), encoding="utf-8")
    return FrozenNSEDataset(
        universe_candles=univ,
        benchmark_candles=bench,
        safe_haven_candles=gold,
        sector_index_candles=sec,
        cutoff_utc=cutoff_utc.isoformat(),
        dataset_sha256=ds_hash,
    )


def load_frozen_dataset(
    path: Path = Path(".reports/phase3_6_frozen_dataset.json"),
) -> FrozenNSEDataset:
    """Load pre-frozen immutable NSE OHLCV dataset from JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    univ = {sym: _rows_to_bars(sym, rows) for sym, rows in raw["universe"].items()}
    bench = _rows_to_bars("^NSEI", raw["benchmark"])
    gold = _rows_to_bars("GOLDBEES.NS", raw["safe_haven"])
    sec = {k: _rows_to_bars(k, rows) for k, rows in raw["sectors"].items()}
    return FrozenNSEDataset(
        universe_candles=univ,
        benchmark_candles=bench,
        safe_haven_candles=gold,
        sector_index_candles=sec,
        cutoff_utc=str(raw.get("cutoff_utc", "")),
        dataset_sha256=str(raw.get("dataset_sha256", "")),
    )


def _mean(xs: list[float]) -> float:
    return float(sum(xs) / len(xs)) if xs else 0.0


def _median(xs: list[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    m = len(s) // 2
    return float(s[m]) if len(s) % 2 == 1 else float(0.5 * (s[m - 1] + s[m]))


def permutation_test_mean_diff(
    xs_baseline: list[float],
    xs_variant: list[float],
    *,
    n_sims: int = 5000,
    seed: int = 42,
) -> dict[str, Any]:
    """Two-sided permutation test & bootstrap 95% CI for mean(variant) - mean(baseline)."""
    if len(xs_baseline) < 3 or len(xs_variant) < 3:
        return {
            "n_baseline": len(xs_baseline),
            "n_variant": len(xs_variant),
            "delta_mean_pct": round(_mean(xs_variant) - _mean(xs_baseline), 3),
            "delta_95ci_pct": [0.0, 0.0],
            "p_value_two_sided": None,
        }
    obs_diff = _mean(xs_variant) - _mean(xs_baseline)
    combined = list(xs_baseline) + list(xs_variant)
    n_a = len(xs_baseline)
    n_b = len(xs_variant)
    rng = random.Random(seed)
    extreme = 0
    for _ in range(n_sims):
        rng.shuffle(combined)
        d = _mean(combined[n_a:]) - _mean(combined[:n_a])
        if abs(d) >= abs(obs_diff) - 1e-12:
            extreme += 1
    p_val = (extreme + 1) / (n_sims + 1)

    diffs: list[float] = []
    for _ in range(min(n_sims, 2000)):
        ma = sum(xs_baseline[rng.randrange(n_a)] for _ in range(n_a)) / n_a
        mb = sum(xs_variant[rng.randrange(n_b)] for _ in range(n_b)) / n_b
        diffs.append(mb - ma)
    diffs.sort()
    lo = diffs[max(0, int(0.025 * (len(diffs) - 1)))]
    hi = diffs[min(len(diffs) - 1, int(0.975 * (len(diffs) - 1)))]
    return {
        "n_baseline": n_a,
        "n_variant": n_b,
        "delta_mean_pct": round(obs_diff, 3),
        "delta_95ci_pct": [round(lo, 3), round(hi, 3)],
        "p_value_two_sided": round(p_val, 4),
    }


def _extract_calibration_samples(
    records: list[ShadowOutcomeRecord],
    *,
    max_exit_ts: datetime | None = None,
) -> list[CalibrationSample]:
    """Convert executed shadow records into CalibrationSamples (respecting max_exit_ts)."""
    samples: list[CalibrationSample] = []
    for r in records:
        if r.outcome_status not in {
            ShadowOutcomeStatus.WIN,
            ShadowOutcomeStatus.LOSS,
            ShadowOutcomeStatus.EXPIRED,
            ShadowOutcomeStatus.INVALIDATED,
        }:
            continue
        if r.entry_fill_price <= 0:
            continue
        ex_ts = _utc_ts(r.exit_timestamp or r.evaluated_at)
        if max_exit_ts is not None and ex_ts > _utc_ts(max_exit_ts):
            continue
        snap = r.evidence_snapshot or {}
        reg_sub = str(snap.get("regime_substate", "STANDARD"))
        chals = snap.get("challenge_decisions", []) or snap.get("challenges", [])
        has_win_chal = any(
            isinstance(c, dict) and c.get("target_strategy") == r.strategy_selected for c in chals
        )
        samples.append(
            CalibrationSample(
                strategy=r.strategy_selected,
                regime=r.market_regime,
                raw_win_prob=float(r.win_probability),
                trend_r2_63d=float(snap.get("trend_r2_63d", 0.5) or 0.5),
                rs_vs_nifty_21d_pct=float(snap.get("rs_vs_nifty_21d_pct", 0.0) or 0.0),
                ext_atr_sma20=float(snap.get("ext_atr_sma20", 1.0) or 1.0),
                regime_is_healthy=(
                    1.0
                    if (reg_sub == "HEALTHY_DIRECTIONAL_BULL" or r.market_regime == "TRENDING_BULL")
                    else 0.0
                ),
                has_winner_challenge=1.0 if has_win_chal else 0.0,
                realized_win=1 if r.realized_net_pnl_inr > 0 else 0,
                realized_gross_ret_pct=float(r.realized_gross_return_pct),
                realized_net_ret_pct=float(r.realized_net_return_pct),
                estimated_cost_pct=float(r.estimated_cost_pct),
            )
        )
    return samples


def _segment_benchmarks(
    dataset: FrozenNSEDataset,
    *,
    start_ts: datetime,
    end_ts: datetime,
    horizon_days: int = 20,
    notional_inr: float = 15_000.0,
    avg_deployed_frac: float = 1.0,
) -> dict[str, Any]:
    bench_sub = [
        float(b.close)
        for b in dataset.benchmark_candles
        if _utc_ts(start_ts) <= _utc_ts(b.start_time) <= _utc_ts(end_ts) and b.close > 0
    ]
    nifty_ret = ((bench_sub[-1] / bench_sub[0] - 1.0) * 100.0) if len(bench_sub) >= 2 else 0.0
    nifty_dd = 0.0
    if bench_sub:
        pk = bench_sub[0]
        for p in bench_sub:
            pk = max(pk, p)
            nifty_dd = max(nifty_dd, (pk - p) / pk * 100.0)
    b_rets = (
        np.diff(np.asarray(bench_sub, dtype=float)) / np.asarray(bench_sub[:-1], dtype=float)
        if len(bench_sub) >= 21
        else np.array([])
    )
    nifty_sharpe = (
        float(np.mean(b_rets) / np.std(b_rets, ddof=1) * math.sqrt(252.0))
        if len(b_rets) >= 20 and np.std(b_rets, ddof=1) > 1e-12
        else 0.0
    )

    eq_rets: list[float] = []
    for bars in dataset.universe_candles.values():
        sub = [
            float(b.close)
            for b in bars
            if _utc_ts(start_ts) <= _utc_ts(b.start_time) <= _utc_ts(end_ts) and b.close > 0
        ]
        if len(sub) >= 2:
            eq_rets.append((sub[-1] / sub[0] - 1.0) * 100.0)

    cm = CostModel.upstox_delivery()
    rng = random.Random(2026)
    syms = sorted(dataset.universe_candles)
    b_dates = [
        _utc_ts(b.start_time)
        for b in dataset.benchmark_candles
        if _utc_ts(start_ts) <= _utc_ts(b.start_time) <= _utc_ts(end_ts)
    ]
    rand_rets: list[float] = []
    for dt in b_dates[::10]:
        if not syms:
            break
        s = syms[rng.randrange(len(syms))]
        r_net = _forward_next_open_net_return_pct(
            dataset.universe_candles[s],
            decision_ts=dt,
            horizon_days=horizon_days,
            slippage_bps_per_side=5.0,
            cost_model=cm,
            notional_inr=notional_inr,
        )
        if r_net is not None:
            rand_rets.append(r_net)

    return {
        "nifty50_ret_pct": round(nifty_ret, 2),
        "nifty50_exposure_matched_ret_pct": round(nifty_ret * avg_deployed_frac, 2),
        "nifty50_max_dd_pct": round(nifty_dd, 2),
        "nifty50_sharpe": round(nifty_sharpe, 3),
        "equal_weight_universe_ret_pct": round(_mean(eq_rets), 2),
        f"random_{horizon_days}d_net_mean_pct": round(_mean(rand_rets), 3),
        f"random_{horizon_days}d_win_rate_pct": round(
            sum(1 for x in rand_rets if x > 0) / len(rand_rets) * 100.0, 2
        )
        if rand_rets
        else 0.0,
        "random_samples": len(rand_rets),
    }


def _summarize_slice(
    name: str,
    records: list[ShadowOutcomeRecord],
    *,
    capital_inr: float,
    oos_years: float,
    rolling_bins: list[tuple[str, datetime, datetime]] | None,
) -> dict[str, Any]:
    perf = compute_strategy_metrics(
        name, records, capital_inr=capital_inr, oos_years=oos_years, rolling_bins=rolling_bins
    )
    cal_reg = compute_calibration_report(records, group_name=name)
    executed = [
        r
        for r in records
        if r.outcome_status
        in {
            ShadowOutcomeStatus.WIN,
            ShadowOutcomeStatus.LOSS,
            ShadowOutcomeStatus.EXPIRED,
            ShadowOutcomeStatus.INVALIDATED,
        }
        and r.entry_fill_price > 0
    ]
    cal_prob = compute_probability_calibration_metrics(
        [r.win_probability for r in executed],
        [1 if r.realized_net_pnl_inr > 0 else 0 for r in executed],
    )
    by_substate: dict[str, dict[str, Any]] = {}
    sub_groups: dict[str, list[ShadowOutcomeRecord]] = defaultdict(list)
    for r in executed:
        sub = str((r.evidence_snapshot or {}).get("regime_substate", "STANDARD"))
        sub_groups[sub].append(r)
    for sub, grp in sorted(sub_groups.items()):
        by_substate[sub] = {
            "trades": len(grp),
            "win_rate_pct": round(
                sum(1 for x in grp if x.realized_net_pnl_inr > 0) / len(grp) * 100.0, 2
            ),
            "mean_net_ret_pct": round(_mean([x.realized_net_return_pct for x in grp]), 3),
            "net_pnl_inr": round(sum(x.realized_net_pnl_inr for x in grp), 2),
        }
    return {
        "performance": perf,
        "calibration_regression": cal_reg,
        "calibration_probability": cal_prob,
        "by_substate": by_substate,
    }


async def run_policy_experiment(
    dataset: FrozenNSEDataset,
    policy: StructuralPolicyConfig,
    *,
    calibrator: FrozenProbabilityCalibrator | None = None,
    warmup_bars: int = 200,
    step_bars: int = 5,
    capital_inr: float = 100_000.0,
    min_daily_turnover_inr: float = 50_000_000.0,
    slippage_bps_per_side: float = 5.0,
) -> dict[str, Any]:
    """Run one reproducible Phase 3.6 configuration across TRAIN / VALIDATION / HOLDOUT."""
    bench = dataset.benchmark_candles
    if len(bench) <= warmup_bars + 25:
        raise ValueError(f"Insufficient benchmark bars: {len(bench)}")

    bench_utc = [_utc_ts(b.start_time) for b in bench]
    scan_indices = list(range(warmup_bars, len(bench) - 5, max(1, step_bars)))
    full_start = bench_utc[scan_indices[0]]
    full_end = bench_utc[-1]
    cost_model = CostModel.upstox_delivery()
    eff_notional = policy.economics.reference_notional_inr if policy.economics.enabled else 15_000.0

    univ_ts = {
        sym: [_utc_ts(b.start_time) for b in bars] for sym, bars in dataset.universe_candles.items()
    }
    sec_ts = {
        sec: [_utc_ts(b.start_time) for b in bars]
        for sec, bars in dataset.sector_index_candles.items()
    }
    safe_ts = [_utc_ts(b.start_time) for b in dataset.safe_haven_candles]

    strategies: list[CompetingStrategy] = [
        MomentumContinuationStrategy(),
        BreakoutConfirmationStrategy(),
        MeanReversionPullbackStrategy(),
        RelativeStrengthRotationStrategy(),
        VolAdjustedTrendStrategy(),
    ]
    for s in strategies:
        s._policy = policy

    standalone_records: dict[str, list[ShadowOutcomeRecord]] = {s.name: [] for s in strategies}
    standalone_active: dict[str, dict[str, ShadowOutcomeRecord]] = {s.name: {} for s in strategies}
    proposal_sets: dict[str, set[tuple[str, str]]] = {s.name: set() for s in strategies}

    # Reconciliation, challenge, regime & diversity counters
    funnel: Counter[str] = Counter()
    strat_buy_proposals: Counter[str] = Counter()
    decision_action_counts: Counter[str] = Counter()
    challenge_action_counts: Counter[str] = Counter()
    challenger_action_counts: dict[str, Counter[str]] = defaultdict(Counter)
    regime_scan_counts: dict[str, Counter[str]] = defaultdict(Counter)
    substate_scan_counts: dict[str, Counter[str]] = defaultdict(Counter)
    veto_cf_rets: dict[str, list[float]] = defaultdict(list)
    cf_buckets: dict[str, list[float]] = defaultdict(list)
    last_cf_idx: dict[tuple[str, str], int] = {}

    # Track daily exposure on scan dates + multi-strategy consensus attribution
    exposure_samples: dict[str, list[float]] = defaultdict(list)
    concurrent_samples: dict[str, list[int]] = defaultdict(list)
    cash_blocked_buys = 0

    with tempfile.TemporaryDirectory() as tmp:
        store = SQLiteKnowledgeStore(Path(tmp) / "p36_exp.db")
        clock = [full_start]
        bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: clock[0])

        loop_b = ContinuousMarketIntelligenceAgent(
            bus=bus, store=store, regime_policy=policy.regime, now_fn=lambda: clock[0]
        )
        loop_c = OpportunityDiscoveryAgent(
            bus=bus,
            store=store,
            min_daily_turnover_inr=min_daily_turnover_inr,
            max_candidates_per_cycle=8,
            policy=policy,
            now_fn=lambda: clock[0],
        )
        research = StockResearchAgent(
            bus=bus,
            store=store,
            reference_notional_inr=eff_notional,
            min_daily_turnover_inr=min_daily_turnover_inr,
            now_fn=lambda: clock[0],
        )
        loop_d = StrategyIntelligenceAgent(
            bus=bus,
            store=store,
            capital_inr=capital_inr,
            reference_notional_inr=eff_notional,
            policy=policy,
            calibrator=calibrator,
            now_fn=lambda: clock[0],
        )

        def _advance_standalone(ts_now: datetime, univ_slice: dict[str, list[Candle]]) -> None:
            for act_map in standalone_active.values():
                for sym, rec in list(act_map.items()):
                    simulate_shadow_record_bars(
                        rec,
                        univ_slice.get(sym, []),
                        cost_model=cost_model,
                        default_slippage_bps=rec.slippage_bps_per_side,
                        as_of=ts_now,
                    )
                    if rec.outcome_status != ShadowOutcomeStatus.OPEN:
                        act_map.pop(sym, None)

        await bus.start(recover=False)

        for scan_step, end_idx in enumerate(scan_indices):
            ts = bench_utc[end_idx]
            split = _split_for_ts(ts)
            clock[0] = ts

            cut_univ = {
                sym: bars[: bisect_right(univ_ts[sym], ts)]
                for sym, bars in dataset.universe_candles.items()
            }
            cut_sec = {
                sec: bars[: bisect_right(sec_ts[sec], ts)]
                for sec, bars in dataset.sector_index_candles.items()
            }
            cut_safe = dataset.safe_haven_candles[: bisect_right(safe_ts, ts)]

            bundle = _build_snapshot_bundle(
                ts=ts,
                universe_candles=cut_univ,
                benchmark_symbol="^NSEI",
                benchmark_candles=bench[: end_idx + 1],
                safe_haven_symbol="GOLDBEES.NS",
                safe_haven_candles=cut_safe,
                sector_index_candles=cut_sec,
            )
            ms: MarketState = await loop_b.process_bundle(bundle)
            regime_scan_counts[split][ms.primary_regime] += 1
            substate_scan_counts[split][ms.regime_substate] += 1

            for rec in store.list_shadow_outcomes(limit=500, status=ShadowOutcomeStatus.OPEN):
                if simulate_shadow_record_bars(
                    rec,
                    cut_univ.get(rec.instrument, []),
                    cost_model=cost_model,
                    default_slippage_bps=rec.slippage_bps_per_side,
                    as_of=ts,
                ):
                    store.upsert_shadow_outcome(rec)
            if loop_d.tracked_decisions:
                await loop_d.reassess_active_proposals(reason=f"regime:{ms.primary_regime}", now=ts)
            _advance_standalone(ts, cut_univ)

            open_now = store.list_shadow_outcomes(limit=500, status=ShadowOutcomeStatus.OPEN)
            deployed_inr = sum(
                (r.entry_price if r.entry_price > 0 else r.latest_price) * max(1, r.proposed_qty)
                for r in open_now
            )
            exposure_samples[split].append(min(1.0, deployed_inr / capital_inr))
            concurrent_samples[split].append(len(open_now))

            cands = await loop_c.scan_universe(bundle, ms)
            funnel["candidates_evaluated"] += len(cands)

            for cand in cands:
                sym = cand.instrument
                full_bars = dataset.universe_candles.get(sym, [])
                if cand.status == CandidateStatus.REJECTED:
                    cat = (
                        cand.rejection_reasons[0].split(":", 1)[0]
                        if cand.rejection_reasons
                        else "rejected_other"
                    )
                    funnel[f"loopc_reject:{cat}"] += 1
                    if end_idx - last_cf_idx.get((f"lc:{cat}", sym), -999) >= 10:
                        last_cf_idx[(f"lc:{cat}", sym)] = end_idx
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=eff_notional,
                        )
                        if r20 is not None:
                            cf_buckets[f"loopc_reject:{cat}"].append(r20)
                    continue

                dos = research.investigate(
                    candidate=cand,
                    symbol_candles=cut_univ.get(sym, []),
                    benchmark_candles=bundle.benchmark_candles,
                    sector_candles=cut_sec.get(cand.sector, []),
                    live_price=None,
                    market_state=ms,
                    now=ts,
                )
                funnel["dossiers_evaluated"] += 1
                if not dos.passed_research:
                    cat = dos.risk_flags[0].split(":", 1)[0] if dos.risk_flags else "research_fail"
                    funnel[f"research_reject:{cat}"] += 1
                    continue

                # Standalone independent per-strategy pass (apples-to-apples non-overlapping)
                date_key = ts.date().isoformat()
                for strat in strategies:
                    prop = strat.evaluate(dos, ms, cand)
                    funnel["strategy_proposals_evaluated"] += 1
                    if prop.stance != ProposalStance.PROPOSE_BUY:
                        continue
                    strat_buy_proposals[strat.name] += 1
                    proposal_sets[strat.name].add((date_key, sym))
                    if sym in standalone_active[strat.name]:
                        continue
                    econ = policy.economics
                    max_f = econ.max_slot_fraction if econ.enabled else 0.15
                    vol_sc = min(1.0, 0.22 / max(0.12, dos.vol_20d))
                    budget = min(eff_notional, capital_inr * max_f) * vol_sc
                    if econ.enabled:
                        budget = max(econ.min_viable_notional_inr * 0.9, budget)
                    budget = min(budget, capital_inr * max_f)
                    _, cost_pct, qty = estimate_delivery_round_trip_cost(
                        entry_price=prop.entry_price,
                        exit_price=prop.target_price,
                        notional_inr=max(prop.entry_price, budget),
                        slippage_bps_per_side=dos.estimated_slippage_bps,
                    )
                    if qty <= 0 or prop.entry_price > capital_inr * max_f:
                        continue
                    p_notional = qty * prop.entry_price
                    if econ.enabled and (
                        p_notional < econ.min_viable_notional_inr or cost_pct > econ.max_cost_pct
                    ):
                        continue
                    net_ev = prop.expected_gross_return_pct - cost_pct
                    rr = (prop.target_return_pct - cost_pct) / max(prop.expected_risk_pct, 0.25)
                    if net_ev < 0.75 or rr < 1.20 or prop.uncertainty_pct > 65.0:
                        continue
                    rec_s = ShadowOutcomeRecord(
                        decision_id=f"std-{strat.name}-{scan_step}-{sym}",
                        instrument=sym,
                        strategy_selected=strat.name,
                        final_decision="BUY",
                        market_regime=ms.primary_regime,
                        entry_price=prop.entry_price,
                        stop_loss_price=prop.stop_loss_price,
                        target_price=prop.target_price,
                        horizon_days=prop.horizon_days,
                        proposed_qty=qty,
                        predicted_gross_return_pct=prop.expected_gross_return_pct,
                        predicted_net_return_pct=net_ev,
                        estimated_cost_pct=cost_pct,
                        decision_timestamp=ts,
                        latest_price=prop.entry_price,
                        evaluated_at=ts,
                        lifecycle_stage=ShadowLifecycleStage.PROPOSED,
                        target_return_pct=prop.target_return_pct,
                        win_probability=prop.win_probability,
                        confidence=prop.confidence,
                        slippage_bps_per_side=dos.estimated_slippage_bps,
                        trailing_stop_atr=econ.trailing_stop_atr if econ.enabled else 0.0,
                        trailing_activation_atr=econ.trailing_activation_atr
                        if econ.enabled
                        else 1.5,
                        atr_14_at_entry=dos.atr_14,
                    )
                    standalone_records[strat.name].append(rec_s)
                    standalone_active[strat.name][sym] = rec_s

                # Collective Loop D evaluation
                comp = await loop_d.evaluate_dossier(dossier=dos, candidate=cand, market_state=ms)
                funnel["competitions_run"] += 1
                decision_action_counts[comp.final_decision.value] += 1

                if len(comp.competing_buy_strategies) >= 2:
                    funnel["multi_strategy_consensus_buys"] += 1

                for c_dec in comp.challenge_decisions:
                    challenge_action_counts[c_dec.action] += 1
                    challenger_action_counts[c_dec.challenger_strategy][c_dec.action] += 1
                    if c_dec.action == "HARD_VETO":
                        r20_v = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=eff_notional,
                        )
                        if r20_v is not None:
                            veto_cf_rets[c_dec.challenger_strategy].append(r20_v)

                if comp.final_decision == DecisionAction.BUY:
                    if deployed_inr + eff_notional > capital_inr * 1.0001:
                        cash_blocked_buys += 1
                    if end_idx - last_cf_idx.get(("accepted_BUY", sym), -999) >= 10:
                        last_cf_idx[("accepted_BUY", sym)] = end_idx
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=eff_notional,
                        )
                        if r20 is not None:
                            cf_buckets["accepted_BUY"].append(r20)
                elif comp.final_decision in {DecisionAction.REJECT, DecisionAction.WAIT}:
                    tag = (
                        "loopd_WAIT"
                        if comp.final_decision == DecisionAction.WAIT
                        else (
                            "loopd_reject_no_strat"
                            if comp.winner_strategy == "NONE"
                            else "loopd_reject_ev_or_policy"
                        )
                    )
                    if end_idx - last_cf_idx.get((tag, sym), -999) >= 10:
                        last_cf_idx[(tag, sym)] = end_idx
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=eff_notional,
                        )
                        if r20 is not None:
                            cf_buckets[tag].append(r20)

            await bus.drain(timeout=2.0)

        # Finalize still-OPEN trades at end of dataset
        for rec in store.list_shadow_outcomes(limit=500, status=ShadowOutcomeStatus.OPEN):
            if simulate_shadow_record_bars(
                rec,
                dataset.universe_candles.get(rec.instrument, []),
                cost_model=cost_model,
                default_slippage_bps=rec.slippage_bps_per_side,
                as_of=full_end,
            ):
                store.upsert_shadow_outcome(rec)
        _advance_standalone(full_end, dataset.universe_candles)

        collective_records = store.list_shadow_outcomes(limit=10_000)
        await bus.stop()

    # Partition collective records strictly by decision_timestamp
    rec_by_split: dict[str, list[ShadowOutcomeRecord]] = {
        "FULL": collective_records,
        "TRAIN": [r for r in collective_records if _split_for_ts(r.decision_timestamp) == "TRAIN"],
        "VALIDATION": [
            r for r in collective_records if _split_for_ts(r.decision_timestamp) == "VALIDATION"
        ],
        "HOLDOUT": [
            r for r in collective_records if _split_for_ts(r.decision_timestamp) == "HOLDOUT"
        ],
    }

    # Exact algebraic reconciliation & executed trades
    exec_all = [
        r
        for r in collective_records
        if r.outcome_status
        in {
            ShadowOutcomeStatus.WIN,
            ShadowOutcomeStatus.LOSS,
            ShadowOutcomeStatus.EXPIRED,
            ShadowOutcomeStatus.INVALIDATED,
        }
        and r.entry_fill_price > 0
    ]
    winner_exec_counts = Counter(r.strategy_selected for r in exec_all)
    reconciliation = {
        "candidates_evaluated": int(funnel["candidates_evaluated"]),
        "dossiers_evaluated": int(funnel["dossiers_evaluated"]),
        "competitions_run": int(funnel["competitions_run"]),
        "strategy_proposals_evaluated": int(funnel["strategy_proposals_evaluated"]),
        "strategy_propose_buy_total": int(sum(strat_buy_proposals.values())),
        "strategy_propose_buy_by_strategy": dict(strat_buy_proposals),
        "multi_strategy_consensus_buys": int(funnel["multi_strategy_consensus_buys"]),
        "decision_actions": dict(decision_action_counts),
        "unique_collective_buys": int(decision_action_counts.get("BUY", 0)),
        "unique_executed_trades": len(exec_all),
        "unique_executed_by_winner": dict(winner_exec_counts),
        "active_at_end": sum(
            1 for r in collective_records if r.outcome_status == ShadowOutcomeStatus.OPEN
        ),
        "expired_count": sum(
            1 for r in exec_all if r.outcome_status == ShadowOutcomeStatus.EXPIRED
        ),
        "invalidated_count": sum(
            1 for r in exec_all if r.outcome_status == ShadowOutcomeStatus.INVALIDATED
        ),
        "blocked_duplicate_holds": int(decision_action_counts.get("HOLD", 0)),
        "wait_count": int(decision_action_counts.get("WAIT", 0)),
        "rejected_count": int(decision_action_counts.get("REJECT", 0)),
        "cash_blocked_buys": int(cash_blocked_buys),
    }

    # Split rolling bins for FULL
    rolling_bins: list[tuple[str, datetime, datetime]] = []
    bin_span = max(12, len(scan_indices) // 6)
    for b_start in range(0, len(scan_indices), bin_span):
        idx_a = scan_indices[b_start]
        idx_b = scan_indices[min(len(scan_indices) - 1, b_start + bin_span - 1)]
        t_a = bench_utc[idx_a]
        t_b = bench_utc[min(len(bench) - 1, idx_b + 5)]
        rolling_bins.append((f"{t_a.date()}..{t_b.date()}", t_a, t_b))

    split_meta = {
        "FULL": (full_start, full_end, rolling_bins),
        "TRAIN": (full_start, TRAIN_END_UTC, None),
        "VALIDATION": (TRAIN_END_UTC, VAL_END_UTC, None),
        "HOLDOUT": (VAL_END_UTC, full_end, None),
    }

    splits_out: dict[str, Any] = {}
    for sp, (sp_start, sp_end, rbins) in split_meta.items():
        yrs = max(0.25, (_utc_ts(sp_end) - _utc_ts(sp_start)).days / 365.25)
        avg_dep = (
            _mean(exposure_samples.get(sp, []))
            if sp != "FULL"
            else _mean([v for xs in exposure_samples.values() for v in xs])
        )
        max_conc = max(
            concurrent_samples.get(sp, [0])
            if sp != "FULL"
            else [v for xs in concurrent_samples.values() for v in xs] or [0]
        )
        summary = _summarize_slice(
            f"{policy.name}_{sp}",
            rec_by_split[sp],
            capital_inr=capital_inr,
            oos_years=yrs,
            rolling_bins=rbins,
        )
        summary["exposure"] = {
            "avg_deployed_pct": round(avg_dep * 100.0, 2),
            "avg_idle_cash_pct": round((1.0 - avg_dep) * 100.0, 2),
            "max_concurrent_positions": int(max_conc),
        }
        summary["benchmarks"] = _segment_benchmarks(
            dataset,
            start_ts=sp_start,
            end_ts=sp_end,
            horizon_days=policy.economics.trend_horizon_days if policy.economics.enabled else 20,
            notional_inr=eff_notional,
            avg_deployed_frac=avg_dep,
        )
        splits_out[sp] = summary

    # Challenge & Consensus Diversity Audit
    unchal_rets = []
    chal_rets = []
    solo_momo = []
    solo_rs = []
    both_momo_rs = []
    for r in exec_all:
        snap = r.evidence_snapshot or {}
        if policy.challenge.enabled:
            chals = snap.get("challenge_decisions", []) or []
            win_ch = [
                c
                for c in chals
                if isinstance(c, dict)
                and c.get("target_strategy") == r.strategy_selected
                and c.get("action") != "NO_ACTION"
            ]
        else:
            raw_chals = snap.get("challenges", []) or []
            win_ch = [
                c
                for c in raw_chals
                if isinstance(c, dict) and c.get("target_strategy") == r.strategy_selected
            ]
        if win_ch:
            chal_rets.append(r.realized_net_return_pct)
        else:
            unchal_rets.append(r.realized_net_return_pct)

        buys = set(snap.get("competing_buy_strategies", []))
        has_m = "momentum_continuation" in buys
        has_r = "relative_strength" in buys
        if has_m and has_r:
            both_momo_rs.append(r.realized_net_return_pct)
        elif has_m:
            solo_momo.append(r.realized_net_return_pct)
        elif has_r:
            solo_rs.append(r.realized_net_return_pct)

    # Standalone per-strategy summary + Jaccard overlap
    yrs_full = max(0.25, (full_end - full_start).days / 365.25)
    standalone_full = {
        s.name: compute_strategy_metrics(
            s.name, standalone_records[s.name], capital_inr=capital_inr, oos_years=yrs_full
        )
        for s in strategies
    }
    standalone_holdout = {
        s.name: compute_strategy_metrics(
            s.name,
            [
                r
                for r in standalone_records[s.name]
                if _split_for_ts(r.decision_timestamp) == "HOLDOUT"
            ],
            capital_inr=capital_inr,
            oos_years=max(0.25, (full_end - VAL_END_UTC).days / 365.25),
        )
        for s in strategies
    }
    strat_names = [s.name for s in strategies]
    overlap_matrix: dict[str, dict[str, float]] = {}
    for a in strat_names:
        overlap_matrix[a] = {}
        for b in strat_names:
            sa, sb = proposal_sets[a], proposal_sets[b]
            union = len(sa | sb)
            overlap_matrix[a][b] = round(len(sa & sb) / union, 3) if union > 0 else 0.0

    # Sector & counterfactual summaries
    sec_groups: dict[str, list[ShadowOutcomeRecord]] = defaultdict(list)
    for r in exec_all:
        sec_groups[resolve_sector(r.instrument) or "UNKNOWN"].append(r)
    sector_attr = {
        sec: {
            "trades": len(grp),
            "win_rate_pct": round(
                sum(1 for x in grp if x.realized_net_pnl_inr > 0) / len(grp) * 100.0, 2
            ),
            "mean_net_ret_pct": round(_mean([x.realized_net_return_pct for x in grp]), 3),
            "net_pnl_inr": round(sum(x.realized_net_pnl_inr for x in grp), 2),
        }
        for sec, grp in sorted(sec_groups.items())
    }

    acc_cf = cf_buckets.get("accepted_BUY", [])
    fp_rate = sum(1 for x in acc_cf if x <= 0) / len(acc_cf) * 100.0 if acc_cf else 0.0
    total_strong = sum(1 for xs in cf_buckets.values() for x in xs if x >= 2.0)
    cap_strong = sum(1 for x in acc_cf if x >= 2.0)
    capture_rate = (cap_strong / total_strong * 100.0) if total_strong > 0 else 0.0

    # Deterministic SHA-256 over sorted trade log
    fp_payload = [
        {
            "ts": r.decision_timestamp.isoformat(),
            "sym": r.instrument,
            "strat": r.strategy_selected,
            "st": r.outcome_status.value,
            "net": round(r.realized_net_return_pct, 4),
        }
        for r in sorted(
            collective_records, key=lambda x: (x.decision_timestamp.isoformat(), x.instrument)
        )
    ]
    det_hash = hashlib.sha256(json.dumps(fp_payload, sort_keys=True).encode("utf-8")).hexdigest()[
        :16
    ]

    return {
        "policy": policy.to_dict(),
        "reconciliation": reconciliation,
        "splits": splits_out,
        "standalone_full": standalone_full,
        "standalone_holdout": standalone_holdout,
        "challenge_audit": {
            "actions_total": dict(challenge_action_counts),
            "by_challenger": {k: dict(v) for k, v in sorted(challenger_action_counts.items())},
            "unchallenged_executed_n": len(unchal_rets),
            "unchallenged_mean_net_pct": round(_mean(unchal_rets), 3),
            "challenged_executed_n": len(chal_rets),
            "challenged_mean_net_pct": round(_mean(chal_rets), 3),
            "hard_veto_20d_counterfactual": {
                k: {
                    "n": len(xs),
                    "mean_20d_net_pct": round(_mean(xs), 3),
                    "pct_positive": round(sum(1 for x in xs if x > 0) / len(xs) * 100.0, 2)
                    if xs
                    else 0.0,
                }
                for k, xs in sorted(veto_cf_rets.items())
            },
        },
        "regime_audit": {
            "primary_scans_by_split": {k: dict(v) for k, v in regime_scan_counts.items()},
            "substate_scans_by_split": {k: dict(v) for k, v in substate_scan_counts.items()},
        },
        "diversity_audit": {
            "proposal_jaccard_overlap": overlap_matrix,
            "solo_momentum_executed": {
                "n": len(solo_momo),
                "mean_net_pct": round(_mean(solo_momo), 3),
                "wr_pct": round(sum(1 for x in solo_momo if x > 0) / len(solo_momo) * 100.0, 2)
                if solo_momo
                else 0.0,
            },
            "solo_rs_executed": {
                "n": len(solo_rs),
                "mean_net_pct": round(_mean(solo_rs), 3),
                "wr_pct": round(sum(1 for x in solo_rs if x > 0) / len(solo_rs) * 100.0, 2)
                if solo_rs
                else 0.0,
            },
            "consensus_both_executed": {
                "n": len(both_momo_rs),
                "mean_net_pct": round(_mean(both_momo_rs), 3),
                "wr_pct": round(
                    sum(1 for x in both_momo_rs if x > 0) / len(both_momo_rs) * 100.0, 2
                )
                if both_momo_rs
                else 0.0,
            },
        },
        "sector_attribution_full": sector_attr,
        "counterfactuals": {
            "accepted_false_positive_rate_pct": round(fp_rate, 2),
            "strong_mover_capture_rate_pct": round(capture_rate, 2),
            "buckets": {
                k: {
                    "n": len(xs),
                    "mean_20d_net_pct": round(_mean(xs), 3),
                    "pct_positive": round(sum(1 for x in xs if x > 0) / len(xs) * 100.0, 2)
                    if xs
                    else 0.0,
                }
                for k, xs in sorted(cf_buckets.items())
            },
        },
        "determinism_sha256": det_hash,
        "_raw_records": collective_records,
    }


async def run_phase3_6_study(
    dataset: FrozenNSEDataset,
    *,
    baseline_git_commit: str = "",
    phase3_5_reference_hash: str = "3001d03d468a6e56",
    capital_inr: float = 100_000.0,
) -> dict[str, Any]:
    """Execute full Phase 3.6 ablation suite (A–F), sub-studies & final decision."""
    cost_model = CostModel.upstox_delivery()

    # 1. Run A (Baseline) through E + uncalibrated F0 first
    base_presets = [
        ("A_baseline", StructuralPolicyConfig.phase3_5_baseline()),
        ("B_challenge_only", StructuralPolicyConfig.phase3_6_challenge_only()),
        ("C_entry_only", StructuralPolicyConfig.phase3_6_entry_only("controlled_retracement")),
        ("D_regime_only", StructuralPolicyConfig.phase3_6_regime_only()),
        ("E_economics_only", StructuralPolicyConfig.phase3_6_economics_only()),
        (
            "F0_combined_uncal",
            StructuralPolicyConfig.phase3_6_combined(use_calibrated_probabilities=False),
        ),
    ]

    runs: dict[str, dict[str, Any]] = {}
    for key, cfg in base_presets:
        runs[key] = await run_policy_experiment(dataset, cfg, capital_inr=capital_inr)

    # 2. Fit probability calibrators strictly on TRAIN (exit <= 2024-06-30) closed trades!
    # We fit both on Baseline A TRAIN pool and Combined F0 TRAIN pool, select best method on
    # VALIDATION (2024-07-01 .. 2025-06-30) WITHOUT touching HOLDOUT, then freeze for F_combined!
    f0_records: list[ShadowOutcomeRecord] = runs["F0_combined_uncal"]["_raw_records"]
    train_cal_samples = _extract_calibration_samples(f0_records, max_exit_ts=TRAIN_END_UTC)
    val_cal_samples = _extract_calibration_samples(
        [r for r in f0_records if _split_for_ts(r.decision_timestamp) == "VALIDATION"]
    )
    holdout_cal_samples = _extract_calibration_samples(
        [r for r in f0_records if _split_for_ts(r.decision_timestamp) == "HOLDOUT"]
    )

    # Fit on F0 TRAIN pool if >= 40 samples, else Baseline A TRAIN pool
    a_records: list[ShadowOutcomeRecord] = runs["A_baseline"]["_raw_records"]
    if len(train_cal_samples) < 40:
        train_cal_samples = _extract_calibration_samples(a_records, max_exit_ts=TRAIN_END_UTC)

    cal_val_comparison = evaluate_calibration_methods(train_cal_samples, val_cal_samples)
    cal_holdout_comparison = evaluate_calibration_methods(train_cal_samples, holdout_cal_samples)

    # Select lowest-Brier calibrator on VALIDATION only (never HOLDOUT)
    cand_methods = [
        "platt_scaling",
        "logistic_regression",
        "isotonic_pava",
        "strat_regime_shrinkage",
    ]
    best_cal_method = min(
        cand_methods,
        key=lambda m: (
            9.9
            if cal_val_comparison.get(m, {}).get("eval", {}).get("brier_score") is None
            else float(cal_val_comparison[m]["eval"]["brier_score"])
        ),
    )
    frozen_cal = FrozenProbabilityCalibrator.fit_from_samples(
        train_cal_samples, method=best_cal_method
    )

    # 3. Run F_combined (Structural repairs + TRAIN-frozen calibrator)
    f_cfg = StructuralPolicyConfig.phase3_6_combined(use_calibrated_probabilities=True)
    runs["F_combined"] = await run_policy_experiment(
        dataset, f_cfg, calibrator=frozen_cal, capital_inr=capital_inr
    )

    # 4. Entry-timing comparative sub-study across modes (identical cost/accounting)
    entry_modes: dict[str, Any] = {}
    for m in (
        "controlled_retracement",
        "consolidation_tight",
        "breakout_retest",
        "atr_extension_band",
    ):
        if m == "controlled_retracement":
            res_m = runs["C_entry_only"]
        else:
            res_m = await run_policy_experiment(
                dataset, StructuralPolicyConfig.phase3_6_entry_only(m), capital_inr=capital_inr
            )
        entry_modes[m] = {
            "FULL": res_m["splits"]["FULL"]["performance"],
            "VALIDATION": res_m["splits"]["VALIDATION"]["performance"],
            "HOLDOUT": res_m["splits"]["HOLDOUT"]["performance"],
            "wait_count": res_m["reconciliation"]["wait_count"],
            "fp_rate_pct": res_m["counterfactuals"]["accepted_false_positive_rate_pct"],
        }

    # 5. Trade Economics sub-study: statutory fee schedule vs lot size + trailing/horizon variants
    lot_cost_curve: list[dict[str, Any]] = []
    for lot in (10_000.0, 15_000.0, 20_000.0, 25_000.0, 33_000.0, 50_000.0):
        c_inr, c_pct, q = estimate_delivery_round_trip_cost(
            entry_price=1000.0, exit_price=1000.0, notional_inr=lot, slippage_bps_per_side=5.0
        )
        bd_b = cost_model.itemized_charges(price=1000.0, quantity=q, is_buy=True)
        bd_s = cost_model.itemized_charges(price=1000.0, quantity=q, is_buy=False)
        dp_tot = bd_s.dp_charge * (1.0 + cost_model.gst_pct)
        lot_cost_curve.append(
            {
                "notional_inr": lot,
                "round_trip_cost_inr": round(c_inr, 2),
                "round_trip_cost_pct": round(c_pct, 3),
                "fixed_dp_pct": round(dp_tot / lot * 100.0, 3),
                "stt_pct": round((bd_b.stt + bd_s.stt) / lot * 100.0, 3),
                "slippage_pct": 0.10,
            }
        )

    economics_variants: dict[str, Any] = {}
    for label, tr_atr, hor in [
        ("E_base_15k_20d_1.8ATR", 0.0, 20),
        ("E_25k_30d_2.5ATR_fixed", 0.0, 30),
        ("E_25k_30d_2.5ATR_trail", 2.5, 30),
    ]:
        if label == "E_base_15k_20d_1.8ATR":
            res_e = runs["A_baseline"]
        elif label == "E_25k_30d_2.5ATR_fixed":
            res_e = runs["E_economics_only"]
        else:
            res_e = await run_policy_experiment(
                dataset,
                StructuralPolicyConfig.phase3_6_economics_only(
                    trailing_stop_atr=tr_atr, trend_horizon_days=hor, rs_horizon_days=hor
                ),
                capital_inr=capital_inr,
            )
        economics_variants[label] = {
            "FULL": res_e["splits"]["FULL"]["performance"],
            "VALIDATION": res_e["splits"]["VALIDATION"]["performance"],
            "HOLDOUT": res_e["splits"]["HOLDOUT"]["performance"],
        }

    # 6. Statistical comparisons vs Baseline A (permutation p-values & CIs across FULL/VAL/HOLDOUT)
    def _rets_for(run_key: str, split: str) -> list[float]:
        recs: list[ShadowOutcomeRecord] = runs[run_key]["_raw_records"]
        return [
            r.realized_net_return_pct
            for r in recs
            if r.entry_fill_price > 0
            and r.outcome_status
            in {
                ShadowOutcomeStatus.WIN,
                ShadowOutcomeStatus.LOSS,
                ShadowOutcomeStatus.EXPIRED,
                ShadowOutcomeStatus.INVALIDATED,
            }
            and (split == "FULL" or _split_for_ts(r.decision_timestamp) == split)
        ]

    ablation_comparisons: dict[str, dict[str, Any]] = {}
    for key in runs:
        ablation_comparisons[key] = {}
        for sp in ("FULL", "TRAIN", "VALIDATION", "HOLDOUT"):
            ablation_comparisons[key][sp] = permutation_test_mean_diff(
                _rets_for("A_baseline", sp), _rets_for(key, sp)
            )

    # Strip non-JSON _raw_records before packaging
    clean_runs: dict[str, Any] = {}
    for k, v in runs.items():
        clean_runs[k] = {fld: val for fld, val in v.items() if fld != "_raw_records"}

    # 7. Pre-committed Final Decision Rubric (A / B / C / D) anchored on VAL + UNTOUCHED HOLDOUT
    a_val = clean_runs["A_baseline"]["splits"]["VALIDATION"]["performance"]
    a_hld = clean_runs["A_baseline"]["splits"]["HOLDOUT"]["performance"]
    f_val = clean_runs["F_combined"]["splits"]["VALIDATION"]["performance"]
    f_hld = clean_runs["F_combined"]["splits"]["HOLDOUT"]["performance"]
    f_val_cal = clean_runs["F_combined"]["splits"]["VALIDATION"]["calibration_probability"]
    f_hld_cal = clean_runs["F_combined"]["splits"]["HOLDOUT"]["calibration_probability"]
    f_hld_perm = ablation_comparisons["F_combined"]["HOLDOUT"]
    rand_hld = float(
        clean_runs["F_combined"]["splits"]["HOLDOUT"]["benchmarks"].get("random_30d_net_mean_pct")
        or clean_runs["F_combined"]["splits"]["HOLDOUT"]["benchmarks"].get(
            "random_20d_net_mean_pct", 0.0
        )
    )
    exp_nifty_hld = float(
        clean_runs["F_combined"]["splits"]["HOLDOUT"]["benchmarks"][
            "nifty50_exposure_matched_ret_pct"
        ]
    )

    f_val_n = int(f_val["executed_trades"])
    f_hld_n = int(f_hld["executed_trades"])
    f_hld_mean = float(f_hld["mean_net_ret_pct"])
    f_hld_ci_lo = float(f_hld["net_ret_95ci_pct"][0])
    f_hld_pf = float(f_hld["profit_factor"] or 0.0)
    f_hld_ret = float(f_hld["return_on_capital_pct"])
    f_val_mean = float(f_val["mean_net_ret_pct"])
    a_val_mean = float(a_val["mean_net_ret_pct"])
    a_hld_mean = float(a_hld["mean_net_ret_pct"])
    p_hld = f_hld_perm.get("p_value_two_sided")
    f_val_brier = f_val_cal.get("brier_score")
    f_hld_brier = f_hld_cal.get("brier_score")
    a_hld_brier = clean_runs["A_baseline"]["splits"]["HOLDOUT"]["calibration_probability"].get(
        "brier_score"
    )

    proceed_d = (
        f_val_n >= 15
        and f_hld_n >= 25
        and f_hld_mean > 0.0
        and f_hld_ci_lo > 0.0
        and f_hld_pf >= 1.25
        and f_hld_mean > rand_hld
        and f_hld_ret > exp_nifty_hld
        and p_hld is not None
        and float(p_hld) < 0.05
        and f_val_brier is not None
        and float(f_val_brier) < 0.24
        and f_hld_brier is not None
        and float(f_hld_brier) < 0.24
    )
    credible_a = (
        f_val_n >= 10
        and f_hld_n >= 10
        and (
            f_val_mean > a_val_mean + 0.30
            or float(f_val["total_net_pnl_inr"]) > float(a_val["total_net_pnl_inr"])
        )
        and (
            f_hld_mean > a_hld_mean + 0.25
            or float(f_hld["total_net_pnl_inr"]) > float(a_hld["total_net_pnl_inr"])
        )
        and f_hld_brier is not None
        and a_hld_brier is not None
        and float(f_hld_brier) < float(a_hld_brier)
    )
    redesign_c = (
        (f_val_n == 0 or f_val_mean <= 0.0)
        and (f_hld_n == 0 or f_hld_mean <= 0.0)
        and (f_hld_n == 0 or (f_hld_mean <= rand_hld and (f_hld_mean - a_hld_mean) < 0.25))
    )

    if proceed_d:
        dec_code = "D"
        dec_label = "D. Evidence supports proceeding to Phase 4 predictive modelling."
    elif credible_a:
        dec_code = "A"
        dec_label = (
            "A. Structural improvements demonstrate a credible improvement, "
            "but further independent validation is required."
        )
    elif redesign_c:
        dec_code = "C"
        dec_label = (
            "C. The existing strategy architecture has fundamental limitations "
            "and requires redesign."
        )
    else:
        dec_code = "B"
        dec_label = "B. Improvements are inconclusive; further research is necessary."

    report: dict[str, Any] = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "baseline_record": {
            "git_commit": baseline_git_commit,
            "phase3_5_reference_hash": phase3_5_reference_hash,
            "frozen_dataset_sha256": dataset.dataset_sha256,
            "frozen_cutoff_utc": dataset.cutoff_utc,
            "universe_count": len(dataset.universe_candles),
            "sector_count": len(dataset.sector_index_candles),
            "splits": {
                "TRAIN": "2022-10-10 .. 2024-06-30",
                "VALIDATION": "2024-07-01 .. 2025-06-30",
                "HOLDOUT": "2025-07-01 .. 2026-12-16 (untouched final holdout)",
            },
        },
        "ablation_runs": clean_runs,
        "ablation_vs_baseline_stats": ablation_comparisons,
        "calibration_study": {
            "train_sample_n": len(train_cal_samples),
            "validation_sample_n": len(val_cal_samples),
            "holdout_sample_n": len(holdout_cal_samples),
            "selected_calibrator_on_validation": best_cal_method,
            "frozen_calibrator_train_base_rate": round(frozen_cal.train_base_rate, 4),
            "frozen_calibrator_mean_win_gross_pct": round(frozen_cal.global_win_gross_pct, 3),
            "frozen_calibrator_mean_loss_gross_pct": round(frozen_cal.global_loss_gross_pct, 3),
            "validation_method_comparison": cal_val_comparison,
            "holdout_method_comparison": cal_holdout_comparison,
        },
        "entry_timing_comparison": entry_modes,
        "trade_economics_study": {
            "lot_cost_curve": lot_cost_curve,
            "exit_geometry_variants": economics_variants,
        },
        "final_decision": {
            "code": dec_code,
            "label": dec_label,
            "criteria_snapshot": {
                "baseline_val_mean_net_pct": a_val_mean,
                "combined_val_mean_net_pct": f_val_mean,
                "baseline_holdout_mean_net_pct": a_hld_mean,
                "combined_holdout_mean_net_pct": f_hld_mean,
                "combined_holdout_95ci_pct": f_hld["net_ret_95ci_pct"],
                "combined_holdout_pf": f_hld["profit_factor"],
                "combined_holdout_vs_baseline_p": p_hld,
                "combined_holdout_brier": f_hld_cal.get("brier_score"),
                "holdout_random_benchmark_pct": rand_hld,
                "holdout_exposure_matched_nifty_pct": exp_nifty_hld,
            },
        },
    }
    json.dumps(report, allow_nan=False)
    return report
