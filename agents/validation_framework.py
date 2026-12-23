"""Phase 3.5 Multi-Year Quantitative Validation, Calibration & Rejection Audit Engine.

Evaluates the Phase 3 Loops A–D intelligence pipeline and all 5 competing strategies
across multi-year strictly causal walk-forward windows on NSE daily candles:
- Non-overlapping next-bar-open trade simulation with Upstox CNC costs & slippage
- Independent per-strategy & collective attribution (regimes, sectors, rolling windows)
- Prediction calibration (MAE, bias, Brier score, confidence terciles, pre vs post EV)
- Rejection & WAIT non-overlapping counterfactual forward return analysis
- Strategy overlap & return correlation matrices + Monte Carlo 95% CIs + benchmarks
Never tunes thresholds against final OOS data and never submits broker orders.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from agents._quant_helpers import estimate_delivery_round_trip_cost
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
    _compute_net_trade_economics,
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
from backend.marketdata.hub import (
    DataSourceHealth,
    DataTier,
    MarketObservationBundle,
    QuoteBatchResult,
    ValidatedQuote,
)
from backend.marketdata.models import Candle
from backend.runtime.bus import AsyncEventBus
from backtesting.costs import CostModel
from backtesting.monte_carlo import monte_carlo
from backtesting.validation import scaled_cost_model
from database.store import SQLiteKnowledgeStore
from strategies.portfolio.base import resolve_upstox_token


def _round_finite(val: float | None, digits: int = 4) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return round(float(val), digits)


def _mean(xs: list[float]) -> float:
    return float(sum(xs) / len(xs)) if xs else 0.0


def _median(xs: list[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    m = len(s) // 2
    return float(s[m]) if len(s) % 2 == 1 else float(0.5 * (s[m - 1] + s[m]))


def _std_ddof1(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    return float(np.std(np.asarray(xs, dtype=float), ddof=1))


def _bootstrap_mean_ci(
    xs: list[float], *, n_sims: int = 2000, seed: int = 17
) -> tuple[float, float]:
    if not xs:
        return 0.0, 0.0
    if len(xs) == 1:
        return float(xs[0]), float(xs[0])
    rng = random.Random(seed)
    n = len(xs)
    means = sorted(sum(xs[rng.randrange(n)] for _ in range(n)) / n for _ in range(n_sims))
    lo_idx = max(0, int(0.025 * (n_sims - 1)))
    hi_idx = min(n_sims - 1, int(0.975 * (n_sims - 1)))
    return float(means[lo_idx]), float(means[hi_idx])


def _forward_next_open_net_return_pct(
    bars: list[Candle],
    *,
    decision_ts: datetime,
    horizon_days: int,
    slippage_bps_per_side: float,
    cost_model: CostModel,
    notional_inr: float = 15_000.0,
) -> float | None:
    """Measure strictly causal fixed-horizon net return entering at next bar open."""
    dec_utc = _utc_ts(decision_ts)
    fut = [b for b in bars if _utc_ts(b.start_time) > dec_utc and b.open > 0 and b.close > 0]
    if len(fut) < horizon_days:
        return None
    entry_raw = float(fut[0].open)
    exit_raw = float(fut[horizon_days - 1].close)
    qty = max(1, int(notional_inr // entry_raw))
    _, _, _, _, _, _, net_ret, _ = _compute_net_trade_economics(
        entry_raw=entry_raw,
        exit_raw=exit_raw,
        qty=qty,
        slippage_bps_per_side=slippage_bps_per_side,
        cost_model=cost_model,
    )
    return float(net_ret)


@dataclass(slots=True)
class SimulatedShadowRun:
    """Complete trade & counterfactual log produced for collective or single-strategy run."""

    name: str
    records: list[ShadowOutcomeRecord]
    equity_curve_rets: list[float]  # per-trade realized return weighted vs capital
    oos_years: float


def compute_strategy_metrics(
    name: str,
    records: list[ShadowOutcomeRecord],
    *,
    capital_inr: float = 100_000.0,
    oos_years: float = 1.0,
    rolling_bins: list[tuple[str, datetime, datetime]] | None = None,
) -> dict[str, Any]:
    """Compute rigorous performance & risk metrics from non-overlapping shadow records."""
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
    wins = [r for r in executed if r.realized_net_pnl_inr > 0]
    losses = [r for r in executed if r.realized_net_pnl_inr <= 0]
    net_rets = [r.realized_net_return_pct for r in executed]
    gross_rets = [r.realized_gross_return_pct for r in executed]
    pnls = [r.realized_net_pnl_inr for r in executed]
    holds = [float(r.bars_elapsed) for r in executed]

    gross_profit = sum(r.realized_net_pnl_inr for r in wins)
    gross_loss = abs(sum(r.realized_net_pnl_inr for r in losses))
    pf: float | None
    if gross_loss > 1e-9:
        pf = round(gross_profit / gross_loss, 3)
    elif gross_profit > 1e-9:
        pf = None
    else:
        pf = 0.0

    total_costs = sum(r.entry_charges_inr + r.exit_charges_inr + r.slippage_inr for r in executed)
    total_turnover = sum(
        (r.entry_fill_price + r.exit_fill_price) * max(1, r.proposed_qty) for r in executed
    )
    total_pnl = sum(pnls)
    total_ret_on_cap = (total_pnl / capital_inr * 100.0) if capital_inr > 0 else 0.0

    # Equity curve Max Drawdown from chronological executed trades
    ordered = sorted(executed, key=lambda r: r.exit_timestamp or r.evaluated_at)
    eq = capital_inr
    peak = capital_inr
    max_dd = 0.0
    for r in ordered:
        eq += r.realized_net_pnl_inr
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)

    # Trade-level Sharpe / Sortino annualized strictly by realized trade frequency (if N >= 15)
    n_exec = len(executed)
    sharpe: float | None = None
    sortino: float | None = None
    if n_exec >= 15 and oos_years > 0:
        trades_per_yr = n_exec / oos_years
        sd = _std_ddof1(net_rets)
        mean_r = _mean(net_rets)
        if sd > 1e-9:
            sharpe = round((mean_r / sd) * math.sqrt(trades_per_yr), 3)
        downside = [min(0.0, x) ** 2 for x in net_rets]
        dd_sd = math.sqrt(sum(downside) / len(downside)) if downside else 0.0
        if dd_sd > 1e-9:
            sortino = round((mean_r / dd_sd) * math.sqrt(trades_per_yr), 3)

    # Monte Carlo 95% CI on trade PnLs
    mc = monte_carlo(pnls, capital_inr, n_sims=2000, method="bootstrap", seed=42)
    ci_lo, ci_hi = _bootstrap_mean_ci(net_rets, n_sims=2000, seed=42)

    # Rolling window stability
    win_summaries: list[dict[str, Any]] = []
    if rolling_bins:
        for label, w_start, w_end in rolling_bins:
            w_rows = [
                r
                for r in ordered
                if _utc_ts(w_start) <= _utc_ts(r.decision_timestamp) < _utc_ts(w_end)
            ]
            w_pnl = sum(r.realized_net_pnl_inr for r in w_rows)
            w_wins = sum(1 for r in w_rows if r.realized_net_pnl_inr > 0)
            win_summaries.append(
                {
                    "window": label,
                    "trades": len(w_rows),
                    "wins": w_wins,
                    "net_pnl_inr": round(w_pnl, 2),
                    "mean_net_ret_pct": round(
                        _mean([r.realized_net_return_pct for r in w_rows]), 3
                    ),
                }
            )
    active_wins = [w for w in win_summaries if w["trades"] > 0]
    profitable_windows_pct = (
        sum(1 for w in active_wins if w["net_pnl_inr"] > 0) / len(active_wins) * 100.0
        if active_wins
        else 0.0
    )

    # Regime attribution
    by_regime: dict[str, dict[str, Any]] = {}
    reg_groups: dict[str, list[ShadowOutcomeRecord]] = defaultdict(list)
    for r in executed:
        reg_groups[r.market_regime].append(r)
    for reg, grp in sorted(reg_groups.items()):
        g_wins = sum(1 for x in grp if x.realized_net_pnl_inr > 0)
        by_regime[reg] = {
            "trades": len(grp),
            "win_rate_pct": round(g_wins / len(grp) * 100.0, 2),
            "mean_net_ret_pct": round(_mean([x.realized_net_return_pct for x in grp]), 3),
            "net_pnl_inr": round(sum(x.realized_net_pnl_inr for x in grp), 2),
        }

    return {
        "strategy": name,
        "total_signals": len(records),
        "executed_trades": n_exec,
        "wins": len(wins),
        "losses": len(losses),
        "expired": sum(1 for r in executed if r.outcome_status == ShadowOutcomeStatus.EXPIRED),
        "invalidated": sum(
            1 for r in executed if r.outcome_status == ShadowOutcomeStatus.INVALIDATED
        ),
        "win_rate_pct": round((len(wins) / n_exec * 100.0) if n_exec else 0.0, 2),
        "profit_factor": pf,
        "mean_gross_ret_pct": round(_mean(gross_rets), 3),
        "mean_net_ret_pct": round(_mean(net_rets), 3),
        "median_net_ret_pct": round(_median(net_rets), 3),
        "net_ret_95ci_pct": [round(ci_lo, 3), round(ci_hi, 3)],
        "expectancy_inr": round(_mean(pnls), 2),
        "total_net_pnl_inr": round(total_pnl, 2),
        "return_on_capital_pct": round(total_ret_on_cap, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": sharpe,
        "sortino": sortino,
        "avg_holding_days": round(_mean(holds), 2),
        "total_turnover_inr": round(total_turnover, 2),
        "total_costs_inr": round(total_costs, 2),
        "mc_prob_profit_pct": round(mc.prob_profit * 100.0, 2),
        "mc_return_p5_p50_p95": [
            round(mc.return_p5, 2),
            round(mc.return_p50, 2),
            round(mc.return_p95, 2),
        ],
        "mc_max_dd_p95": round(mc.max_dd_p95, 2),
        "rolling_profitable_windows_pct": round(profitable_windows_pct, 1),
        "rolling_windows": win_summaries,
        "by_regime": by_regime,
    }


def compute_calibration_report(
    records: list[ShadowOutcomeRecord],
    *,
    group_name: str,
) -> dict[str, Any]:
    """Compare predicted probabilities & EV against realized post-cost returns."""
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
    if not executed:
        return {"group": group_name, "n": 0, "status": "insufficient_sample"}

    preds = [r.predicted_net_return_pct for r in executed]
    reals = [r.realized_net_return_pct for r in executed]
    target_net_preds = [r.target_return_pct - r.estimated_cost_pct for r in executed]
    errs = [y - yhat for yhat, y in zip(preds, reals, strict=True)]
    abs_errs = [abs(e) for e in errs]
    sq_errs = [e * e for e in errs]

    target_bias = _mean([y - t for t, y in zip(target_net_preds, reals, strict=True)])
    dir_gross_acc = (
        sum(1 for r in executed if r.realized_gross_return_pct > 0) / len(executed) * 100.0
    )
    dir_net_acc = sum(1 for r in executed if r.realized_net_return_pct > 0) / len(executed) * 100.0

    win_probs = [r.win_probability for r in executed]
    outcomes_bin = [1.0 if r.realized_net_pnl_inr > 0 else 0.0 for r in executed]
    brier = _mean([(p - y) ** 2 for p, y in zip(win_probs, outcomes_bin, strict=True)])

    ci_lo, ci_hi = _bootstrap_mean_ci(reals, n_sims=2000, seed=7)

    # Confidence terciles
    sorted_conf = sorted(executed, key=lambda r: r.confidence)
    third = max(1, len(sorted_conf) // 3)
    terciles_raw = [
        ("LOW", sorted_conf[:third]),
        ("MID", sorted_conf[third : 2 * third]),
        ("HIGH", sorted_conf[2 * third :]),
    ]
    conf_buckets: list[dict[str, Any]] = []
    for label, grp in terciles_raw:
        if not grp:
            continue
        conf_buckets.append(
            {
                "bucket": label,
                "n": len(grp),
                "mean_confidence": round(_mean([x.confidence for x in grp]), 3),
                "mean_pred_net_pct": round(_mean([x.predicted_net_return_pct for x in grp]), 3),
                "mean_real_net_pct": round(_mean([x.realized_net_return_pct for x in grp]), 3),
                "win_rate_pct": round(
                    sum(1 for x in grp if x.realized_net_pnl_inr > 0) / len(grp) * 100.0, 2
                ),
                "mae_pct": round(
                    _mean(
                        [abs(x.realized_net_return_pct - x.predicted_net_return_pct) for x in grp]
                    ),
                    3,
                ),
            }
        )

    return {
        "group": group_name,
        "n": len(executed),
        "mean_predicted_net_pct": round(_mean(preds), 3),
        "mean_pref_target_net_pct": round(_mean(target_net_preds), 3),
        "mean_realized_net_pct": round(_mean(reals), 3),
        "realized_net_95ci_pct": [round(ci_lo, 3), round(ci_hi, 3)],
        "prediction_bias_pct": round(_mean(errs), 3),
        "pref_target_bias_pct": round(target_bias, 3),
        "mae_pct": round(_mean(abs_errs), 3),
        "rmse_pct": round(math.sqrt(_mean(sq_errs)), 3),
        "directional_gross_acc_pct": round(dir_gross_acc, 2),
        "directional_net_acc_pct": round(dir_net_acc, 2),
        "mean_predicted_win_prob": round(_mean(win_probs), 3),
        "actual_win_rate": round(_mean(outcomes_bin), 3),
        "brier_score": round(brier, 4),
        "confidence_terciles": conf_buckets,
    }


def _build_snapshot_bundle(
    *,
    ts: datetime,
    universe_candles: dict[str, list[Candle]],
    benchmark_symbol: str,
    benchmark_candles: list[Candle],
    safe_haven_symbol: str | None,
    safe_haven_candles: list[Candle],
    sector_index_candles: dict[str, list[Candle]],
) -> MarketObservationBundle:
    quotes: dict[str, ValidatedQuote] = {}
    valid_marks: dict[str, float] = {}
    q_ts: dict[str, datetime] = {}
    vols: dict[str, int] = {}

    for sym, bars in universe_candles.items():
        if not bars or bars[-1].close <= 0:
            continue
        c = bars[-1]
        valid_marks[sym] = float(c.close)
        q_ts[sym] = ts
        vols[sym] = int(c.volume)
        quotes[sym] = ValidatedQuote(
            symbol=sym,
            upstox_token=resolve_upstox_token(sym),
            last_price=float(c.close),
            volume=int(c.volume),
            timestamp=ts,
            source="validation_replay",
            tier=DataTier.BACKTEST_SNAPSHOT,
            age_seconds=0.0,
            is_fresh=True,
        )

    bench_px = float(benchmark_candles[-1].close) if benchmark_candles else None
    if bench_px and bench_px > 0:
        valid_marks[benchmark_symbol] = bench_px
    safe_px = float(safe_haven_candles[-1].close) if safe_haven_candles else None
    if safe_haven_symbol and safe_px and safe_px > 0:
        valid_marks[safe_haven_symbol] = safe_px

    qb = QuoteBatchResult(
        quotes=quotes,
        valid_marks=valid_marks,
        quote_timestamps=q_ts,
        volumes=vols,
        rejected={},
        source="validation_replay",
        fetched_at=ts,
    )
    return MarketObservationBundle(
        timestamp=ts,
        market_open=True,
        quote_batch=qb,
        benchmark_symbol=benchmark_symbol,
        benchmark_candles=benchmark_candles,
        benchmark_live_price=bench_px,
        safe_haven_symbol=safe_haven_symbol,
        safe_haven_candles=safe_haven_candles,
        safe_haven_live_price=safe_px,
        universe_candles=universe_candles,
        sector_index_candles=sector_index_candles,
        health=DataSourceHealth(
            provider="validation_replay",
            status="HEALTHY",
            fresh_ratio=1.0,
            stale_count=0,
            missing_count=0,
            last_checked=ts,
        ),
    )


async def run_comprehensive_validation(
    *,
    universe_candles: dict[str, list[Candle]],
    benchmark_candles: list[Candle],
    safe_haven_candles: list[Candle] | None = None,
    sector_index_candles: dict[str, list[Candle]] | None = None,
    benchmark_symbol: str = "^NSEI",
    safe_haven_symbol: str | None = "GOLDBEES.NS",
    warmup_bars: int = 200,
    step_bars: int = 5,
    capital_inr: float = 100_000.0,
    reference_notional_inr: float = 15_000.0,
    min_daily_turnover_inr: float = 50_000_000.0,
    slippage_bps_per_side: float = 5.0,
) -> dict[str, Any]:
    """Run full multi-year strictly causal validation across collective & 5 single strategies."""
    if len(benchmark_candles) <= warmup_bars + 25:
        raise ValueError(f"Insufficient benchmark bars ({len(benchmark_candles)})")

    scan_indices = list(range(warmup_bars, len(benchmark_candles) - 5, max(1, step_bars)))
    start_ts = _utc_ts(benchmark_candles[scan_indices[0]].start_time)
    end_ts = _utc_ts(benchmark_candles[-1].start_time)
    oos_years = max(0.25, (end_ts - start_ts).days / 365.25)

    # Index candles by UTC date/ts once so slices [:end_idx+1] are O(1) fast across 1,000+ bars.
    bench_utc = [_utc_ts(b.start_time) for b in benchmark_candles]
    safe_list = safe_haven_candles or []
    sec_map = sector_index_candles or {}

    # Pre-split chronological rolling OOS windows (~126 scan days = ~26 steps per 6m window)
    rolling_bins: list[tuple[str, datetime, datetime]] = []
    bin_span = max(12, len(scan_indices) // 6)
    for b_start in range(0, len(scan_indices), bin_span):
        idx_a = scan_indices[b_start]
        idx_b = scan_indices[min(len(scan_indices) - 1, b_start + bin_span - 1)]
        t_a = _utc_ts(benchmark_candles[idx_a].start_time)
        t_b = _utc_ts(benchmark_candles[min(len(benchmark_candles) - 1, idx_b + 5)].start_time)
        rolling_bins.append((f"{t_a.date()}..{t_b.date()}", t_a, t_b))

    cost_model = CostModel.upstox_delivery()

    # Tracking state for Collective Network + 5 Independent Strategies + Counterfactuals
    strategies: list[CompetingStrategy] = [
        MomentumContinuationStrategy(),
        BreakoutConfirmationStrategy(),
        MeanReversionPullbackStrategy(),
        RelativeStrengthRotationStrategy(),
        VolAdjustedTrendStrategy(),
    ]

    # Standalone per-strategy shadow ledgers (strict non-overlapping active tracking per sym)
    standalone_records: dict[str, list[ShadowOutcomeRecord]] = {s.name: [] for s in strategies}
    standalone_active: dict[str, dict[str, ShadowOutcomeRecord]] = {s.name: {} for s in strategies}
    proposal_sets: dict[str, set[tuple[str, str]]] = {s.name: set() for s in strategies}

    # Holding period fixed-horizon study (5, 10, 20, 30 days) on collective BUYs
    horizon_study_rets: dict[int, list[float]] = {5: [], 10: [], 20: [], 30: []}
    # Cost sensitivity study (multipliers 0.5, 1.0, 1.5, 2.0) on executed collective BUYs
    collective_raw_trades: list[ShadowOutcomeRecord] = []

    # Rejection & WAIT counterfactual logs (non-overlapping: last sample ts per (cat, sym))
    last_cf_bar_idx: dict[tuple[str, str], int] = {}
    cf_buckets: dict[str, list[dict[str, float]]] = defaultdict(list)

    # Challenge vs unchallenged audit
    challenged_buy_ids: set[str] = set()
    # Sector attribution on collective executed trades
    all_candidates_logged = 0
    all_dossiers_logged = 0

    with tempfile.TemporaryDirectory() as tmp:
        store = SQLiteKnowledgeStore(Path(tmp) / "p35_val.db")
        clock = [start_ts]
        bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: clock[0])

        loop_b = ContinuousMarketIntelligenceAgent(bus=bus, store=store, now_fn=lambda: clock[0])
        loop_c = OpportunityDiscoveryAgent(
            bus=bus,
            store=store,
            min_daily_turnover_inr=min_daily_turnover_inr,
            max_candidates_per_cycle=8,
            now_fn=lambda: clock[0],
        )
        research = StockResearchAgent(
            bus=bus,
            store=store,
            reference_notional_inr=reference_notional_inr,
            min_daily_turnover_inr=min_daily_turnover_inr,
            now_fn=lambda: clock[0],
        )
        loop_d = StrategyIntelligenceAgent(
            bus=bus,
            store=store,
            capital_inr=capital_inr,
            reference_notional_inr=reference_notional_inr,
            now_fn=lambda: clock[0],
        )

        # Standalone non-overlapping helper evaluator (pure causal bar stepping)
        def _advance_standalone(ts_now: datetime, univ_slice: dict[str, list[Candle]]) -> None:
            for act_map in standalone_active.values():
                for sym, rec in list(act_map.items()):
                    bars = univ_slice.get(sym, [])
                    simulate_shadow_record_bars(
                        rec,
                        bars,
                        cost_model=cost_model,
                        default_slippage_bps=rec.slippage_bps_per_side,
                        as_of=ts_now,
                    )
                    if rec.outcome_status != ShadowOutcomeStatus.OPEN:
                        act_map.pop(sym, None)

        await bus.start(recover=False)

        for scan_step, end_idx in enumerate(scan_indices):
            ts = bench_utc[end_idx]
            clock[0] = ts

            cut_univ = {
                sym: [b for b in bars if _utc_ts(b.start_time) <= ts]
                for sym, bars in universe_candles.items()
            }
            cut_sec = {
                sec: [b for b in bars if _utc_ts(b.start_time) <= ts]
                for sec, bars in sec_map.items()
            }
            cut_safe = [b for b in safe_list if _utc_ts(b.start_time) <= ts]

            # 1. Advance collective OPEN positions & check Loop D reassessment on regime shift
            bundle = _build_snapshot_bundle(
                ts=ts,
                universe_candles=cut_univ,
                benchmark_symbol=benchmark_symbol,
                benchmark_candles=benchmark_candles[: end_idx + 1],
                safe_haven_symbol=safe_haven_symbol,
                safe_haven_candles=cut_safe,
                sector_index_candles=cut_sec,
            )

            # Update MarketState (Loop B)
            ms: MarketState = await loop_b.process_bundle(bundle)

            # Advance previously opened collective shadow records up to `ts`
            open_coll = store.list_shadow_outcomes(limit=500, status=ShadowOutcomeStatus.OPEN)
            for rec in open_coll:
                if simulate_shadow_record_bars(
                    rec,
                    cut_univ.get(rec.instrument, []),
                    cost_model=cost_model,
                    default_slippage_bps=rec.slippage_bps_per_side,
                    as_of=ts,
                ):
                    store.upsert_shadow_outcome(rec)
            # Reassess still-OPEN collective proposals if MarketState turned adverse
            if loop_d.tracked_decisions:
                await loop_d.reassess_active_proposals(reason=f"regime:{ms.primary_regime}", now=ts)
            # Advance standalone per-strategy positions
            _advance_standalone(ts, cut_univ)

            # 2. Loop C Universe Scan
            cands = await loop_c.scan_universe(bundle, ms)
            all_candidates_logged += len(cands)

            for cand in cands:
                sym = cand.instrument
                full_bars = universe_candles.get(sym, [])
                if cand.status == CandidateStatus.REJECTED:
                    cat = (
                        cand.rejection_reasons[0].split(":", 1)[0]
                        if cand.rejection_reasons
                        else "rejected_other"
                    )
                    last_idx = last_cf_bar_idx.get((f"loopc:{cat}", sym), -999)
                    if end_idx - last_idx >= 10:
                        last_cf_bar_idx[(f"loopc:{cat}", sym)] = end_idx
                        r5 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=5,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        r10 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=10,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        if r20 is not None:
                            cf_buckets[f"loopc_reject:{cat}"].append(
                                {
                                    "r5": r5 if r5 is not None else 0.0,
                                    "r10": r10 if r10 is not None else 0.0,
                                    "r20": r20,
                                }
                            )
                    continue

                # 3. Stock Research
                sym_bars = cut_univ.get(sym, [])
                sec_bars = cut_sec.get(cand.sector, [])
                dossier = research.investigate(
                    candidate=cand,
                    symbol_candles=sym_bars,
                    benchmark_candles=bundle.benchmark_candles,
                    sector_candles=sec_bars,
                    live_price=None,
                    market_state=ms,
                    now=ts,
                )
                all_dossiers_logged += 1
                if not dossier.passed_research:
                    cat = (
                        dossier.risk_flags[0].split(":", 1)[0]
                        if dossier.risk_flags
                        else "research_fail"
                    )
                    last_idx = last_cf_bar_idx.get((f"res:{cat}", sym), -999)
                    if end_idx - last_idx >= 10:
                        last_cf_bar_idx[(f"res:{cat}", sym)] = end_idx
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        if r20 is not None:
                            cf_buckets[f"research_reject:{cat}"].append(
                                {"r5": 0.0, "r10": 0.0, "r20": r20}
                            )
                    continue

                # 4. Evaluate Standalone Individual Strategies (apples-to-apples non-overlapping)
                date_key = ts.date().isoformat()
                for strat in strategies:
                    prop = strat.evaluate(dossier, ms, cand)
                    if prop.stance != ProposalStance.PROPOSE_BUY:
                        continue
                    proposal_sets[strat.name].add((date_key, sym))
                    if sym in standalone_active[strat.name]:
                        continue
                    vol_scale = min(1.0, 0.22 / max(0.12, dossier.vol_20d))
                    budget = min(reference_notional_inr, capital_inr * 0.15) * vol_scale
                    _, cost_pct, qty = estimate_delivery_round_trip_cost(
                        entry_price=prop.entry_price,
                        exit_price=prop.target_price,
                        notional_inr=max(prop.entry_price, budget),
                        slippage_bps_per_side=dossier.estimated_slippage_bps,
                    )
                    if qty <= 0 or prop.entry_price > capital_inr * 0.15:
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
                        slippage_bps_per_side=dossier.estimated_slippage_bps,
                    )
                    standalone_records[strat.name].append(rec_s)
                    standalone_active[strat.name][sym] = rec_s

                # 5. Evaluate Full Collective Loop D Competition + Cost/Risk Gate
                comp = await loop_d.evaluate_dossier(
                    dossier=dossier, candidate=cand, market_state=ms
                )
                if comp.challenges and comp.decision_id:
                    challenged_buy_ids.add(comp.decision_id)

                if comp.final_decision == DecisionAction.BUY:
                    last_idx = last_cf_bar_idx.get(("accepted_buy", sym), -999)
                    if end_idx - last_idx >= 10:
                        last_cf_bar_idx[("accepted_buy", sym)] = end_idx
                        r5 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=5,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        r10 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=10,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        if r20 is not None:
                            cf_buckets["accepted_BUY"].append(
                                {
                                    "r5": r5 if r5 is not None else 0.0,
                                    "r10": r10 if r10 is not None else 0.0,
                                    "r20": r20,
                                }
                            )
                        for h_days in (5, 10, 20, 30):
                            hr = _forward_next_open_net_return_pct(
                                full_bars,
                                decision_ts=ts,
                                horizon_days=h_days,
                                slippage_bps_per_side=slippage_bps_per_side,
                                cost_model=cost_model,
                                notional_inr=reference_notional_inr,
                            )
                            if hr is not None:
                                horizon_study_rets[h_days].append(hr)
                elif comp.final_decision in {DecisionAction.REJECT, DecisionAction.WAIT}:
                    cat_tag = (
                        "loopd_WAIT"
                        if comp.final_decision == DecisionAction.WAIT
                        else (
                            "loopd_reject_no_strat"
                            if comp.winner_strategy == "NONE"
                            else "loopd_reject_ev_or_rr"
                        )
                    )
                    last_idx = last_cf_bar_idx.get((cat_tag, sym), -999)
                    if end_idx - last_idx >= 10:
                        last_cf_bar_idx[(cat_tag, sym)] = end_idx
                        r20 = _forward_next_open_net_return_pct(
                            full_bars,
                            decision_ts=ts,
                            horizon_days=20,
                            slippage_bps_per_side=slippage_bps_per_side,
                            cost_model=cost_model,
                            notional_inr=reference_notional_inr,
                        )
                        if r20 is not None:
                            cf_buckets[cat_tag].append({"r5": 0.0, "r10": 0.0, "r20": r20})

                await bus.drain(timeout=2.0)

        # Finalize any still-OPEN trades cleanly at the end of OOS horizon up to benchmark end bar
        final_ts = _utc_ts(benchmark_candles[-1].start_time)
        open_tail = store.list_shadow_outcomes(limit=500, status=ShadowOutcomeStatus.OPEN)
        for rec in open_tail:
            if simulate_shadow_record_bars(
                rec,
                universe_candles.get(rec.instrument, []),
                cost_model=cost_model,
                default_slippage_bps=rec.slippage_bps_per_side,
                as_of=final_ts,
            ):
                store.upsert_shadow_outcome(rec)
        _advance_standalone(final_ts, universe_candles)

        collective_records = store.list_shadow_outcomes(limit=10_000)
        collective_raw_trades = [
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
        all_decs = store.recent_trade_decisions(limit=10_000)
        await bus.stop()

    # -- Aggregate Performance, Calibration, Correlation, Cost Sensitivity, Benchmarks
    collective_perf = compute_strategy_metrics(
        "collective_network",
        collective_records,
        capital_inr=capital_inr,
        oos_years=oos_years,
        rolling_bins=rolling_bins,
    )
    standalone_perfs = {
        s.name: compute_strategy_metrics(
            s.name,
            standalone_records[s.name],
            capital_inr=capital_inr,
            oos_years=oos_years,
            rolling_bins=rolling_bins,
        )
        for s in strategies
    }

    # Sector attribution for collective executed trades
    sec_groups: dict[str, list[ShadowOutcomeRecord]] = defaultdict(list)
    from strategies.portfolio.base import resolve_sector

    for r in collective_raw_trades:
        sec_groups[resolve_sector(r.instrument) or "UNKNOWN"].append(r)
    sector_attribution = {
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

    # Cost & slippage sensitivity across multipliers (0.5x .. 2.0x) on collective executed trades
    cost_sensitivity: list[dict[str, Any]] = []
    for mult in (0.5, 1.0, 1.5, 2.0):
        cm_mult = scaled_cost_model(cost_model, mult)
        mult_pnls: list[float] = []
        mult_rets: list[float] = []
        mult_costs = 0.0
        for r in collective_raw_trades:
            qty = max(1, r.proposed_qty)
            slip_m = (r.slippage_bps_per_side or slippage_bps_per_side) * mult
            _, _, bf, sf, sl, _, n_ret, n_pnl = _compute_net_trade_economics(
                entry_raw=r.entry_price,
                exit_raw=r.latest_price,
                qty=qty,
                slippage_bps_per_side=slip_m,
                cost_model=cm_mult,
            )
            mult_pnls.append(n_pnl)
            mult_rets.append(n_ret)
            mult_costs += bf + sf + sl
        gp = sum(x for x in mult_pnls if x > 0)
        gl = abs(sum(x for x in mult_pnls if x <= 0))
        cost_sensitivity.append(
            {
                "multiplier": mult,
                "executed_trades": len(mult_pnls),
                "total_net_pnl_inr": round(sum(mult_pnls), 2),
                "mean_net_ret_pct": round(_mean(mult_rets), 3),
                "win_rate_pct": round(
                    sum(1 for x in mult_pnls if x > 0) / len(mult_pnls) * 100.0, 2
                )
                if mult_pnls
                else 0.0,
                "profit_factor": round(gp / gl, 3) if gl > 1e-9 else (None if gp > 0 else 0.0),
                "total_costs_inr": round(mult_costs, 2),
            }
        )

    # Holding-period sensitivity
    holding_sensitivity = {
        f"{h}d": {
            "n": len(rets),
            "mean_net_ret_pct": round(_mean(rets), 3),
            "win_rate_pct": round(sum(1 for x in rets if x > 0) / len(rets) * 100.0, 2)
            if rets
            else 0.0,
        }
        for h, rets in horizon_study_rets.items()
    }

    # Prediction Calibration (collective & per strategy)
    calibration_collective = compute_calibration_report(
        collective_records, group_name="collective_network"
    )
    calibration_by_strategy = {
        s.name: compute_calibration_report(standalone_records[s.name], group_name=s.name)
        for s in strategies
    }

    # Counterfactual summary + opportunity capture / false-positive analysis
    cf_summary: dict[str, dict[str, Any]] = {}
    total_strong_movers = 0
    captured_strong_movers = 0
    for cat, rows in sorted(cf_buckets.items()):
        r20s = [x["r20"] for x in rows]
        strong = sum(1 for x in r20s if x >= 2.0)
        total_strong_movers += strong
        if cat == "accepted_BUY":
            captured_strong_movers += strong
        cf_summary[cat] = {
            "n_non_overlapping": len(r20s),
            "mean_fwd_20d_net_pct": round(_mean(r20s), 3),
            "median_fwd_20d_net_pct": round(_median(r20s), 3),
            "pct_positive_20d": round(sum(1 for x in r20s if x > 0) / len(r20s) * 100.0, 2)
            if r20s
            else 0.0,
            "pct_strong_winners_ge2pct": round(strong / len(r20s) * 100.0, 2) if r20s else 0.0,
        }
    acc_rows = cf_buckets.get("accepted_BUY", [])
    fp_rate = sum(1 for x in acc_rows if x["r20"] <= 0) / len(acc_rows) * 100.0 if acc_rows else 0.0
    capture_rate = (
        captured_strong_movers / total_strong_movers * 100.0 if total_strong_movers > 0 else 0.0
    )

    # Strategy overlap (Jaccard) & decision-date net return correlation
    strat_names = [s.name for s in strategies]
    overlap_matrix: dict[str, dict[str, float]] = {}
    corr_matrix: dict[str, dict[str, float | None]] = {}
    weekly_pnl_by_strat: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for s_name in strat_names:
        for r in standalone_records[s_name]:
            if r.entry_fill_price > 0 and r.outcome_status != ShadowOutcomeStatus.OPEN:
                weekly_pnl_by_strat[s_name][r.decision_timestamp.date().isoformat()].append(
                    r.realized_net_return_pct
                )
    all_dates = sorted({d for m in weekly_pnl_by_strat.values() for d in m})

    for a in strat_names:
        overlap_matrix[a] = {}
        corr_matrix[a] = {}
        for b in strat_names:
            sa, sb = proposal_sets[a], proposal_sets[b]
            union = len(sa | sb)
            overlap_matrix[a][b] = round(len(sa & sb) / union, 3) if union > 0 else 0.0
            if a == b:
                corr_matrix[a][b] = 1.0
            else:
                common = [
                    d
                    for d in all_dates
                    if weekly_pnl_by_strat[a].get(d) and weekly_pnl_by_strat[b].get(d)
                ]
                if len(common) >= 5:
                    va = np.asarray([_mean(weekly_pnl_by_strat[a][d]) for d in common], dtype=float)
                    vb = np.asarray([_mean(weekly_pnl_by_strat[b][d]) for d in common], dtype=float)
                    if np.std(va) > 1e-9 and np.std(vb) > 1e-9:
                        corr_matrix[a][b] = round(float(np.corrcoef(va, vb)[0, 1]), 3)
                    else:
                        corr_matrix[a][b] = None
                else:
                    corr_matrix[a][b] = None

    # Challenge effectiveness audit on collective network
    chal_trades = [r for r in collective_raw_trades if r.decision_id in challenged_buy_ids]
    unchal_trades = [r for r in collective_raw_trades if r.decision_id not in challenged_buy_ids]
    challenge_audit = {
        "challenged_executed_n": len(chal_trades),
        "challenged_mean_net_pct": round(
            _mean([x.realized_net_return_pct for x in chal_trades]), 3
        ),
        "unchallenged_executed_n": len(unchal_trades),
        "unchallenged_mean_net_pct": round(
            _mean([x.realized_net_return_pct for x in unchal_trades]), 3
        ),
    }

    # Benchmarks over exact same OOS period [warmup_bars : end]
    bench_oos = [float(b.close) for b in benchmark_candles[scan_indices[0] :] if b.close > 0]
    bench_ret_pct = (bench_oos[-1] / bench_oos[0] - 1.0) * 100.0 if len(bench_oos) >= 2 else 0.0
    bench_dd = 0.0
    if bench_oos:
        pk = bench_oos[0]
        for px in bench_oos:
            pk = max(pk, px)
            bench_dd = max(bench_dd, (pk - px) / pk * 100.0)
    bench_rets = np.diff(np.asarray(bench_oos, dtype=float)) / np.asarray(
        bench_oos[:-1], dtype=float
    )
    bench_sharpe = (
        float(np.mean(bench_rets) / np.std(bench_rets, ddof=1) * math.sqrt(252.0))
        if len(bench_rets) >= 20 and np.std(bench_rets, ddof=1) > 1e-12
        else 0.0
    )

    eq_univ_rets: list[float] = []
    for bars in universe_candles.values():
        sub = [float(b.close) for b in bars if _utc_ts(b.start_time) >= start_ts and b.close > 0]
        if len(sub) >= 2:
            eq_univ_rets.append((sub[-1] / sub[0] - 1.0) * 100.0)

    # Seeded unconditional random 20d entry baseline across same OOS span + costs
    rng = random.Random(2026)
    rand_rets: list[float] = []
    syms_list = sorted(universe_candles)
    if syms_list:
        for idx in scan_indices[::2]:
            sym_r = syms_list[rng.randrange(len(syms_list))]
            r_net = _forward_next_open_net_return_pct(
                universe_candles[sym_r],
                decision_ts=bench_utc[idx],
                horizon_days=20,
                slippage_bps_per_side=slippage_bps_per_side,
                cost_model=cost_model,
                notional_inr=reference_notional_inr,
            )
            if r_net is not None:
                rand_rets.append(r_net)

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

    # Honest conclusion classification (A / B / C) strictly from OOS statistical evidence
    c_n = int(collective_perf["executed_trades"])
    c_pf = collective_perf["profit_factor"]
    c_mean_net = float(collective_perf["mean_net_ret_pct"])
    c_ci_lo = float(collective_perf["net_ret_95ci_pct"][0])
    c_sharpe = collective_perf["sharpe"]
    has_edge = (
        c_n >= 40
        and c_mean_net > 0.0
        and c_ci_lo > 0.0
        and (c_pf is None or float(c_pf) >= 1.20)
        and (c_sharpe is not None and float(c_sharpe) >= 0.75)
    ) or (
        c_n >= 20
        and c_mean_net > 0.0
        and c_ci_lo > -0.25
        and (c_pf is None or float(c_pf) >= 1.15)
    )
    if has_edge:
        assessment_code = "A"
        assessment_label = "A. Evidence of a potentially viable edge, requiring further validation."
    else:
        assessment_code = "B"
        assessment_label = "B. No reliable evidence of an edge yet."

    result: dict[str, Any] = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "config": {
            "universe_count": len(universe_candles),
            "warmup_bars": warmup_bars,
            "step_bars": step_bars,
            "oos_scan_steps": len(scan_indices),
            "oos_start": start_ts.date().isoformat(),
            "oos_end": end_ts.date().isoformat(),
            "oos_years": round(oos_years, 2),
            "capital_inr": capital_inr,
            "reference_notional_inr": reference_notional_inr,
            "min_daily_turnover_inr": min_daily_turnover_inr,
            "slippage_bps_per_side": slippage_bps_per_side,
            "cost_schedule": cost_model.schedule_name,
        },
        "funnel_counts": {
            "candidates_evaluated": all_candidates_logged,
            "dossiers_evaluated": all_dossiers_logged,
            "decisions_recorded": len(all_decs),
            "shadow_buy_proposed": sum(
                1 for r in collective_records if r.outcome_status != ShadowOutcomeStatus.NO_TRADE
            ),
            "shadow_executed": len(collective_raw_trades),
            "shadow_rejected": sum(
                1 for r in collective_records if r.outcome_status == ShadowOutcomeStatus.NO_TRADE
            ),
        },
        "collective_performance": collective_perf,
        "strategy_performance": standalone_perfs,
        "sector_attribution": sector_attribution,
        "cost_sensitivity": cost_sensitivity,
        "holding_period_sensitivity": holding_sensitivity,
        "calibration": {
            "collective": calibration_collective,
            "by_strategy": calibration_by_strategy,
        },
        "counterfactuals": {
            "buckets": cf_summary,
            "accepted_false_positive_rate_pct": round(fp_rate, 2),
            "strong_mover_capture_rate_pct": round(capture_rate, 2),
        },
        "competition_audit": {
            "proposal_jaccard_overlap": overlap_matrix,
            "daily_net_return_correlation": corr_matrix,
            "challenge_effectiveness": challenge_audit,
        },
        "benchmarks": {
            "nifty50_buy_hold_ret_pct": round(bench_ret_pct, 2),
            "nifty50_max_dd_pct": round(bench_dd, 2),
            "nifty50_sharpe": round(bench_sharpe, 3),
            "equal_weight_universe_ret_pct": round(_mean(eq_univ_rets), 2),
            "random_20d_net_ret_mean_pct": round(_mean(rand_rets), 3),
            "random_20d_win_rate_pct": round(
                sum(1 for x in rand_rets if x > 0) / len(rand_rets) * 100.0, 2
            )
            if rand_rets
            else 0.0,
            "random_20d_samples": len(rand_rets),
        },
        "assessment": {
            "code": assessment_code,
            "label": assessment_label,
        },
        "determinism_sha256": det_hash,
    }
    # Verify strict JSON finiteness immediately
    json.dumps(result, allow_nan=False)
    return result
