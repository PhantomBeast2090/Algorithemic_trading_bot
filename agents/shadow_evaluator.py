"""Shadow-mode prediction vs. outcome evaluator & strictly causal historical replay.

Compares Phase 3 shadow trade recommendations against subsequent price action after
realistic Upstox CNC delivery charges & slippage, and runs causal bar-by-bar
historical out-of-sample replays through the full Loops A–D event network.
Never submits live or sandbox broker orders.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
from agents.contracts import EventEnvelope
from agents.opportunity_contracts import (
    ShadowLifecycleStage,
    ShadowOutcomeRecord,
    ShadowOutcomeStatus,
)
from agents.opportunity_discovery import OpportunityDiscoveryAgent
from agents.stock_research import StockResearchAgent
from agents.strategy_intelligence import StrategyIntelligenceAgent
from backend.marketdata.hub import (
    DataSourceHealth,
    DataTier,
    MarketObservationBundle,
    QuoteBatchResult,
    ValidatedQuote,
)
from backend.marketdata.models import Candle
from backend.runtime.bus import AsyncEventBus
from backend.runtime.events import EventPriority, EventType, build_event
from backtesting.costs import CostModel
from database.store import SQLiteKnowledgeStore
from strategies.portfolio.base import resolve_upstox_token


def _utc_ts(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _compute_net_trade_economics(
    *,
    entry_raw: float,
    exit_raw: float,
    qty: int,
    slippage_bps_per_side: float,
    cost_model: CostModel,
) -> tuple[float, float, float, float, float, float, float, float]:
    """Return itemized entry/exit fills, Upstox fees, slippage & net/gross return tuple."""
    slip_frac = max(0.0, float(slippage_bps_per_side)) / 10_000.0
    entry_fill = float(entry_raw) * (1.0 + slip_frac)
    exit_fill = float(exit_raw) * (1.0 - slip_frac)
    buy_fee = cost_model.charges(price=entry_fill, quantity=qty, is_buy=True)
    sell_fee = cost_model.charges(price=exit_fill, quantity=qty, is_buy=False)
    slip_inr = (float(entry_raw) * slip_frac + float(exit_raw) * slip_frac) * qty
    gross_val_diff = (float(exit_raw) - float(entry_raw)) * qty
    entry_base = float(entry_raw) * qty
    gross_ret = ((float(exit_raw) / float(entry_raw)) - 1.0) * 100.0 if entry_raw > 0 else 0.0
    net_pnl = (exit_fill - entry_fill) * qty - (buy_fee + sell_fee)
    # entry_fill/exit_fill already embed per-side slippage vs gross_val_diff.
    _ = gross_val_diff
    net_ret = (net_pnl / entry_base * 100.0) if entry_base > 0 else 0.0
    return entry_fill, exit_fill, buy_fee, sell_fee, slip_inr, gross_ret, net_ret, net_pnl


def simulate_shadow_record_bars(
    rec: ShadowOutcomeRecord,
    candles: list[Candle],
    *,
    cost_model: CostModel,
    default_slippage_bps: float = 5.0,
    live_price: float | None = None,
    as_of: datetime,
) -> bool:
    """Causally advance ``rec`` strictly across bars with ``bar_ts > rec.evaluated_at``.

    Transitions ``PROPOSED -> ACTIVE -> CLOSED / EXPIRED`` without any look-ahead.
    Returns True if ``rec`` changed.
    """
    if rec.outcome_status != ShadowOutcomeStatus.OPEN:
        return False

    as_of_utc = _utc_ts(as_of)
    eval_utc = _utc_ts(rec.evaluated_at)
    dec_utc = _utc_ts(rec.decision_timestamp)
    slip_bps = rec.slippage_bps_per_side if rec.slippage_bps_per_side > 0 else default_slippage_bps
    qty = max(1, rec.proposed_qty)

    subsequent = [
        b
        for b in candles
        if eval_utc < _utc_ts(b.start_time) <= as_of_utc and _utc_ts(b.start_time) > dec_utc
    ]
    changed = False

    for bar in subsequent:
        bar_ts = _utc_ts(bar.start_time)
        open_px = float(bar.open) if bar.open > 0 else float(bar.close)
        if open_px <= 0 or bar.close <= 0:
            continue

        if rec.lifecycle_stage == ShadowLifecycleStage.PROPOSED:
            entry_fill = open_px * (1.0 + slip_bps / 10_000.0)
            rec.entry_price = open_px
            rec.entry_fill_price = entry_fill
            rec.entry_timestamp = bar_ts
            rec.peak_price_seen = max(open_px, float(bar.high))
            rec.entry_charges_inr = cost_model.charges(price=entry_fill, quantity=qty, is_buy=True)
            rec.lifecycle_stage = ShadowLifecycleStage.ACTIVE
            changed = True

        rec.bars_elapsed += 1
        rec.evaluated_at = bar_ts
        changed = True

        entry_raw = rec.entry_price if rec.entry_price > 0 else open_px
        exit_raw = float(bar.close)
        stop_px = rec.stop_loss_price
        tgt_px = rec.target_price

        terminal_status: ShadowOutcomeStatus | None = None
        terminal_stage: ShadowLifecycleStage | None = None
        close_reason = ""

        # Conservative causal ordering: adverse gap at open -> intraday stop -> target -> horizon.
        if stop_px > 0 and open_px <= stop_px:
            exit_raw = open_px
            terminal_status = ShadowOutcomeStatus.LOSS
            terminal_stage = ShadowLifecycleStage.CLOSED
            close_reason = f"stop_gap_open_hit:{open_px:.2f}"
        elif stop_px > 0 and bar.low <= stop_px:
            exit_raw = stop_px
            terminal_status = ShadowOutcomeStatus.LOSS
            terminal_stage = ShadowLifecycleStage.CLOSED
            close_reason = f"stop_loss_hit:{stop_px:.2f}"
        elif tgt_px > 0 and bar.high >= tgt_px:
            exit_raw = tgt_px
            terminal_status = ShadowOutcomeStatus.WIN
            terminal_stage = ShadowLifecycleStage.CLOSED
            close_reason = f"target_reached:{tgt_px:.2f}"
        elif rec.bars_elapsed >= rec.horizon_days:
            exit_raw = float(bar.close)
            terminal_status = ShadowOutcomeStatus.EXPIRED
            terminal_stage = ShadowLifecycleStage.EXPIRED
            close_reason = f"horizon_expired_{rec.horizon_days}d"

        # Causal ATR trailing stop update strictly AFTER bar t exit checks (applies bar t+1 onward).
        if terminal_status is None and rec.trailing_stop_atr > 0 and rec.atr_14_at_entry > 0:
            rec.peak_price_seen = max(rec.peak_price_seen, float(bar.high))
            if rec.peak_price_seen >= entry_raw + rec.trailing_activation_atr * rec.atr_14_at_entry:
                trailed = rec.peak_price_seen - rec.trailing_stop_atr * rec.atr_14_at_entry
                if trailed > rec.stop_loss_price:
                    rec.stop_loss_price = trailed

        e_fill, x_fill, buy_fee, sell_fee, slip_inr, g_ret, n_ret, n_pnl = (
            _compute_net_trade_economics(
                entry_raw=entry_raw,
                exit_raw=exit_raw,
                qty=qty,
                slippage_bps_per_side=slip_bps,
                cost_model=cost_model,
            )
        )
        rec.entry_fill_price = e_fill
        rec.entry_charges_inr = buy_fee
        rec.exit_charges_inr = sell_fee
        rec.slippage_inr = slip_inr
        rec.latest_price = exit_raw
        rec.realized_gross_return_pct = g_ret
        rec.realized_net_return_pct = n_ret
        rec.realized_net_pnl_inr = n_pnl

        if terminal_status is not None and terminal_stage is not None:
            if close_reason.startswith("stop_") and n_pnl > 0:
                terminal_status = ShadowOutcomeStatus.WIN
                close_reason = close_reason.replace("stop_loss_hit", "trailing_stop_profit")
            rec.exit_fill_price = x_fill
            rec.exit_timestamp = bar_ts
            rec.outcome_status = terminal_status
            rec.lifecycle_stage = terminal_stage
            rec.close_reason = close_reason
            break

    # Live intraday MTM update when active & live quote arrives without a newer daily bar.
    if (
        not subsequent
        and live_price is not None
        and live_price > 0
        and as_of_utc > eval_utc
        and as_of_utc > dec_utc
        and rec.lifecycle_stage == ShadowLifecycleStage.ACTIVE
    ):
        entry_raw = rec.entry_price if rec.entry_price > 0 else float(live_price)
        _, _, buy_fee, sell_fee, slip_inr, g_ret, n_ret, n_pnl = _compute_net_trade_economics(
            entry_raw=entry_raw,
            exit_raw=float(live_price),
            qty=qty,
            slippage_bps_per_side=slip_bps,
            cost_model=cost_model,
        )
        rec.entry_charges_inr = buy_fee
        rec.exit_charges_inr = sell_fee
        rec.slippage_inr = slip_inr
        rec.latest_price = float(live_price)
        rec.realized_gross_return_pct = g_ret
        rec.realized_net_return_pct = n_ret
        rec.realized_net_pnl_inr = n_pnl
        rec.evaluated_at = as_of_utc
        changed = True

    return changed


def summarize_shadow_outcomes(store: SQLiteKnowledgeStore) -> dict[str, Any]:
    """Compute honest shadow evaluation telemetry across stored ``ShadowOutcomeRecord`` rows."""
    rows = store.list_shadow_outcomes(limit=10_000)
    open_rows = [r for r in rows if r.outcome_status == ShadowOutcomeStatus.OPEN]
    realized_rows = [
        r
        for r in rows
        if r.outcome_status
        in {ShadowOutcomeStatus.WIN, ShadowOutcomeStatus.LOSS, ShadowOutcomeStatus.EXPIRED}
    ]
    expired_rows = [r for r in rows if r.outcome_status == ShadowOutcomeStatus.EXPIRED]
    inv_rows = [r for r in rows if r.outcome_status == ShadowOutcomeStatus.INVALIDATED]
    no_trade = [r for r in rows if r.outcome_status == ShadowOutcomeStatus.NO_TRADE]

    wins = [r for r in realized_rows if r.realized_net_pnl_inr > 0]
    losses = [r for r in realized_rows if r.realized_net_pnl_inr <= 0]
    gross_profit = sum(r.realized_net_pnl_inr for r in wins)
    gross_loss = abs(sum(r.realized_net_pnl_inr for r in losses))

    pf: float | None
    if gross_loss > 1e-9:
        pf = round(gross_profit / gross_loss, 3)
    elif gross_profit > 1e-9:
        pf = None  # Infinite / no closed losses yet (never report 0.0 when profitable)
    else:
        pf = 0.0

    by_strat: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "wins": 0, "losses": 0, "open": 0, "net_pnl_inr": 0.0}
    )
    by_regime: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "wins": 0, "losses": 0, "open": 0, "net_pnl_inr": 0.0}
    )

    for r in rows:
        if r.outcome_status == ShadowOutcomeStatus.NO_TRADE:
            continue
        for bucket in (by_strat[r.strategy_selected], by_regime[r.market_regime]):
            bucket["total"] += 1
            if r.outcome_status == ShadowOutcomeStatus.OPEN:
                bucket["open"] += 1
            elif r.outcome_status in {
                ShadowOutcomeStatus.WIN,
                ShadowOutcomeStatus.LOSS,
                ShadowOutcomeStatus.EXPIRED,
            }:
                if r.realized_net_pnl_inr > 0:
                    bucket["wins"] += 1
                else:
                    bucket["losses"] += 1
                bucket["net_pnl_inr"] = round(bucket["net_pnl_inr"] + r.realized_net_pnl_inr, 2)

    all_evaluated = realized_rows + open_rows
    mean_pred = (
        sum(r.predicted_net_return_pct for r in all_evaluated) / len(all_evaluated)
        if all_evaluated
        else 0.0
    )
    mean_real = (
        sum(r.realized_net_return_pct for r in realized_rows) / len(realized_rows)
        if realized_rows
        else 0.0
    )

    return {
        "total_records": len(rows),
        "open_count": len(open_rows),
        "closed_count": len(realized_rows),
        "expired_count": len(expired_rows),
        "invalidated_count": len(inv_rows),
        "no_trade_count": len(no_trade),
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate_pct": round(
            (len(wins) / len(realized_rows) * 100.0) if realized_rows else 0.0, 2
        ),
        "profit_factor": pf,
        "mean_predicted_net_pct": round(mean_pred, 3),
        "mean_realized_net_pct": round(mean_real, 3),
        "total_realized_net_pnl_inr": round(sum(r.realized_net_pnl_inr for r in realized_rows), 2),
        "by_strategy": dict(by_strat),
        "by_regime": dict(by_regime),
    }


class ShadowOutcomeEvaluator:
    """Marks open shadow trade proposals to market and tracks net prediction accuracy."""

    name = "shadow_outcome_evaluator"

    def __init__(
        self,
        *,
        bus: AsyncEventBus,
        store: SQLiteKnowledgeStore | None = None,
        slippage_bps_per_side: float = 5.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store or bus.store
        self._slip_bps = max(0.0, float(slippage_bps_per_side))
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._cost_model = CostModel.upstox_delivery()
        self._events_processed = 0

    def register_subscriptions(self) -> None:
        self._bus.subscribe(EventType.MARKET_SNAPSHOT_READY, self.on_event)
        self._bus.subscribe(EventType.STRATEGY_HYPOTHESIS_WITHDRAWN, self.on_event)

    async def on_event(self, event: EventEnvelope) -> None:
        self._events_processed += 1
        if self._store is None:
            return
        if event.event_type == EventType.MARKET_SNAPSHOT_READY.value:
            bundle = event.payload.get("bundle")
            if isinstance(bundle, MarketObservationBundle):
                await self.evaluate_bundle(bundle)
        elif event.event_type == EventType.STRATEGY_HYPOTHESIS_WITHDRAWN.value:
            dec_id = str(event.payload.get("decision_id", ""))
            reason = str(event.payload.get("reason", "withdrawn"))
            if not dec_id:
                return
            for rec in self._store.list_shadow_outcomes(limit=50, status=ShadowOutcomeStatus.OPEN):
                if rec.decision_id == dec_id:
                    rec.outcome_status = ShadowOutcomeStatus.INVALIDATED
                    rec.close_reason = reason
                    rec.evaluated_at = event.timestamp
                    self._store.upsert_shadow_outcome(rec)

    async def evaluate_bundle(self, bundle: MarketObservationBundle) -> list[ShadowOutcomeRecord]:
        if self._store is None:
            return []
        open_records = self._store.list_shadow_outcomes(limit=500, status=ShadowOutcomeStatus.OPEN)
        updated: list[ShadowOutcomeRecord] = []
        now = bundle.timestamp

        for rec in open_records:
            live_px = bundle.quote_batch.valid_marks.get(rec.instrument)
            bars = bundle.universe_candles.get(rec.instrument, [])
            changed = simulate_shadow_record_bars(
                rec,
                bars,
                cost_model=self._cost_model,
                default_slippage_bps=self._slip_bps,
                live_price=live_px,
                as_of=now,
            )
            if not changed:
                continue

            self._store.upsert_shadow_outcome(rec)
            updated.append(rec)

            await self._bus.publish(
                build_event(
                    EventType.SHADOW_OUTCOME_UPDATED,
                    source_agent=self.name,
                    instrument=rec.instrument,
                    priority=EventPriority.LOW,
                    dedup_key=(
                        f"shadow:{rec.decision_id}:{rec.bars_elapsed}:{rec.outcome_status.value}"
                    ),
                    ttl_seconds=300.0,
                    payload=rec.to_dict(),
                    now=now,
                )
            )
        return updated


@dataclass(slots=True)
class Phase3ReplayReport:
    """Strictly out-of-sample causal replay report for Phase 3 agents."""

    warmup_bars: int
    oos_bars: int
    oos_start: str
    oos_end: str
    candidates_discovered: int
    candidates_rejected: int
    dossiers_completed: int
    competitions_run: int
    decisions_recorded: int
    shadow_buy_count: int
    shadow_reject_count: int
    shadow_wait_count: int
    outcome_summary: dict[str, Any] = field(default_factory=dict)
    determinism_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _causal_bundle(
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
            source="causal_historical_replay",
            tier=DataTier.BACKTEST_SNAPSHOT,
            age_seconds=0.0,
            is_fresh=True,
        )

    bench_px = float(benchmark_candles[-1].close) if benchmark_candles else None
    if bench_px and bench_px > 0:
        valid_marks[benchmark_symbol] = bench_px
        q_ts[benchmark_symbol] = ts
    safe_px = float(safe_haven_candles[-1].close) if safe_haven_candles else None
    if safe_haven_symbol and safe_px and safe_px > 0:
        valid_marks[safe_haven_symbol] = safe_px
        q_ts[safe_haven_symbol] = ts

    qb = QuoteBatchResult(
        quotes=quotes,
        valid_marks=valid_marks,
        quote_timestamps=q_ts,
        volumes=vols,
        rejected={},
        source="causal_historical_replay",
        fetched_at=ts,
    )
    health = DataSourceHealth(
        provider="causal_historical_replay",
        status="HEALTHY",
        fresh_ratio=1.0,
        stale_count=0,
        missing_count=0,
        last_checked=ts,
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
        health=health,
    )


async def run_phase3_historical_replay(
    *,
    universe_candles: dict[str, list[Candle]],
    benchmark_candles: list[Candle],
    safe_haven_candles: list[Candle] | None = None,
    sector_index_candles: dict[str, list[Candle]] | None = None,
    benchmark_symbol: str = "^NSEI",
    safe_haven_symbol: str | None = "GOLDBEES.NS",
    warmup_bars: int = 130,
    step_bars: int = 1,
    max_oos_steps: int = 40,
    capital_inr: float = 100_000.0,
    min_daily_turnover_inr: float = 10_000_000.0,
) -> Phase3ReplayReport:
    """Walk historical bars causally through Loops B -> C -> Research -> D -> Shadow."""
    if len(benchmark_candles) <= warmup_bars + 2:
        raise ValueError(f"Need > {warmup_bars + 2} benchmark bars, got {len(benchmark_candles)}")

    with tempfile.TemporaryDirectory() as tmp:
        store = SQLiteKnowledgeStore(Path(tmp) / "replay.db")
        bench_slices = benchmark_candles[warmup_bars:]
        indices = list(
            range(
                warmup_bars,
                min(len(benchmark_candles), warmup_bars + max_oos_steps * step_bars),
                max(1, step_bars),
            )
        )
        if not indices:
            indices = [warmup_bars]

        clock = [benchmark_candles[indices[0]].start_time]
        bus = AsyncEventBus(store=store, dedup_window_seconds=0.0, now_fn=lambda: clock[0])

        loop_b = ContinuousMarketIntelligenceAgent(bus=bus, store=store, now_fn=lambda: clock[0])
        loop_c = OpportunityDiscoveryAgent(
            bus=bus,
            store=store,
            min_daily_turnover_inr=min_daily_turnover_inr,
            now_fn=lambda: clock[0],
        )
        research = StockResearchAgent(
            bus=bus,
            store=store,
            min_daily_turnover_inr=min_daily_turnover_inr,
            now_fn=lambda: clock[0],
        )
        loop_d = StrategyIntelligenceAgent(
            bus=bus,
            store=store,
            capital_inr=capital_inr,
            now_fn=lambda: clock[0],
        )
        shadow = ShadowOutcomeEvaluator(bus=bus, store=store, now_fn=lambda: clock[0])

        loop_b.register_subscriptions()
        loop_c.register_subscriptions()
        research.register_subscriptions()
        loop_d.register_subscriptions()
        shadow.register_subscriptions()

        await bus.start(recover=False)
        for end_idx in indices:
            ts = benchmark_candles[end_idx].start_time
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            clock[0] = ts
            # Strictly causal slicing [:end_idx + 1] — zero future bars visible
            cut_univ = {
                sym: [
                    b
                    for b in bars
                    if (
                        b.start_time.replace(tzinfo=UTC)
                        if b.start_time.tzinfo is None
                        else b.start_time
                    )
                    <= ts
                ]
                for sym, bars in universe_candles.items()
            }
            cut_sec = {
                sec: [
                    b
                    for b in bars
                    if (
                        b.start_time.replace(tzinfo=UTC)
                        if b.start_time.tzinfo is None
                        else b.start_time
                    )
                    <= ts
                ]
                for sec, bars in (sector_index_candles or {}).items()
            }
            cut_safe = [
                b
                for b in (safe_haven_candles or [])
                if (
                    b.start_time.replace(tzinfo=UTC)
                    if b.start_time.tzinfo is None
                    else b.start_time
                )
                <= ts
            ]
            bundle = _causal_bundle(
                ts=ts,
                universe_candles=cut_univ,
                benchmark_symbol=benchmark_symbol,
                benchmark_candles=benchmark_candles[: end_idx + 1],
                safe_haven_symbol=safe_haven_symbol,
                safe_haven_candles=cut_safe,
                sector_index_candles=cut_sec,
            )
            await bus.publish(
                build_event(
                    EventType.MARKET_SNAPSHOT_READY,
                    source_agent="causal_replay",
                    priority=EventPriority.NORMAL,
                    ttl_seconds=300.0,
                    payload={"bundle": bundle},
                    now=ts,
                )
            )
            await bus.drain(timeout=5.0)
        await bus.stop()

        cands = store.recent_opportunity_candidates(limit=10_000)
        dossiers = store.recent_research_dossiers(limit=10_000)
        comps = store.recent_strategy_competitions(limit=10_000)
        decs = store.recent_trade_decisions(limit=10_000)
        summary = summarize_shadow_outcomes(store)

        disc_cnt = sum(1 for c in cands if c.status.value != "REJECTED")
        rej_cnt = sum(1 for c in cands if c.status.value == "REJECTED")
        buy_cnt = sum(1 for d in decs if d.final_decision.value == "BUY")
        d_rej_cnt = sum(1 for d in decs if d.final_decision.value == "REJECT")
        wait_cnt = sum(1 for d in decs if d.final_decision.value == "WAIT")

        fp_rows = [
            {
                "ts": d.timestamp.isoformat(),
                "inst": d.instrument,
                "strat": d.strategy_selected,
                "act": d.final_decision.value,
                "net": round(float(d.expected_net_return_pct), 4),
            }
            for d in sorted(
                decs, key=lambda x: (x.timestamp.isoformat(), x.instrument, x.strategy_selected)
            )
        ]
        fp = hashlib.sha256(json.dumps(fp_rows, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        _ = bench_slices
        return Phase3ReplayReport(
            warmup_bars=warmup_bars,
            oos_bars=len(indices),
            oos_start=benchmark_candles[indices[0]].start_time.isoformat(),
            oos_end=benchmark_candles[indices[-1]].start_time.isoformat(),
            candidates_discovered=disc_cnt,
            candidates_rejected=rej_cnt,
            dossiers_completed=len(dossiers),
            competitions_run=len(comps),
            decisions_recorded=len(decs),
            shadow_buy_count=buy_cnt,
            shadow_reject_count=d_rej_cnt,
            shadow_wait_count=wait_cnt,
            outcome_summary=summary,
            determinism_sha256=fp,
        )


def is_report_finite(report: Phase3ReplayReport) -> bool:
    """Validate that summary figures contain zero NaN/Inf artifacts."""
    raw = json.dumps(report.to_dict(), allow_nan=False)
    _ = raw
    return math.isfinite(float(report.outcome_summary.get("win_rate_pct", 0.0)))
