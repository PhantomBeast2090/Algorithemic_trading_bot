"""Shared-capital multi-asset portfolio backtest engine.

Solves single-symbol silo fragmentation by pooling portfolio equity across an
entire multi-stock universe + optional safe-haven ETF (e.g. ``GOLDBEES.NS``).

Guarantees:
- **Zero look-ahead bias (`next_open`):** signals/weights generated from bar ``t``
  close execute strictly at bar ``t+1`` open (sells first, then buys).
- **Causal warmup prefix:** bars prior to ``eval_start_date`` warm indicators
  without trading, so Validation/Holdout splits begin trading cleanly on bar 0.
- **Exact Upstox CNC / MIS cost modeling & cash conservation:** integer quantities,
  proportional entry cost tracking on partial trims, zero negative cash.
- **Causal corporate-action split sanitizer:** strips isolated 10x/100x Yahoo
  split artifacts without introducing future information.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from backend.marketdata.models import Candle, Interval
from backend.marketdata.yahoo import sanitize_split_anomalies
from backtesting.costs import CostModel
from backtesting.engine import Trade
from backtesting.metrics import PerformanceReport, build_report
from backtesting.validation import CostSensitivityPoint, scaled_cost_model
from backtesting.walkforward import WalkForwardResult, WindowResult, _summarize
from strategies.portfolio.base import (
    PortfolioContext,
    PortfolioPosition,
    PortfolioStrategy,
    RebalanceDecision,
)

__all__ = [
    "PortfolioBacktestEngine",
    "PortfolioBacktestResult",
    "PortfolioContext",
    "PortfolioDataQuality",
    "PortfolioPosition",
    "RebalanceDecision",
    "portfolio_cost_sensitivity",
    "portfolio_walk_forward",
]


@dataclass(slots=True)
class PortfolioDataQuality:
    symbols_loaded: int = 0
    aligned_bars: int = 0
    eval_bars: int = 0
    warmup_bars: int = 0
    split_anomalies_sanitized: int = 0
    rejected_orders: int = 0
    min_notional_skips: int = 0


@dataclass(slots=True)
class PortfolioBacktestResult:
    report: PerformanceReport
    benchmark_report: PerformanceReport | None
    alpha_cagr_pct: float
    excess_sharpe: float
    max_dd_reduction_pct: float
    trades: list[Trade]
    equity_curve: list[float] = field(default_factory=list)
    equity_timestamps: list[datetime] = field(default_factory=list)
    benchmark_equity_curve: list[float] = field(default_factory=list)
    regime_history: list[tuple[datetime, str]] = field(default_factory=list)
    allocation_history: list[tuple[datetime, dict[str, float]]] = field(default_factory=list)
    data_quality: PortfolioDataQuality = field(default_factory=PortfolioDataQuality)


@dataclass(slots=True)
class _LivePos:
    symbol: str
    quantity: int
    avg_entry_price: float
    entry_cost: float
    entry_bar_index: int
    entry_time: datetime
    peak_price: float


def _norm_ts(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _date_key(ts: datetime) -> date:
    return _norm_ts(ts).date()


def _align_multi_asset_bars(
    candles_by_symbol: dict[str, list[Candle]],
    *,
    benchmark_candles: list[Candle] | None = None,
    safe_haven_symbol: str | None = None,
    safe_haven_candles: list[Candle] | None = None,
    min_coverage_ratio: float = 0.80,
    sanitize_splits: bool = True,
) -> tuple[
    list[datetime],
    tuple[str, ...],
    dict[str, list[float]],
    dict[str, list[float]],
    dict[str, list[float]],
    dict[str, list[float]],
    dict[str, list[int]],
    list[float],
    list[float],
    int,
]:
    """Chronologically align multi-asset daily bars using strictly causal forward-fill."""
    equity_syms = tuple(sorted(s for s, cs in candles_by_symbol.items() if cs))
    if not equity_syms:
        return ([], (), {}, {}, {}, {}, {}, [], [], 0)

    anomalies = 0
    by_sym_date: dict[str, dict[date, Candle]] = {}
    date_counts: dict[date, int] = {}
    date_rep_ts: dict[date, datetime] = {}

    for sym in equity_syms:
        raw = sorted(candles_by_symbol[sym], key=lambda c: _norm_ts(c.start_time))
        if sanitize_splits:
            raw, n_fix = sanitize_split_anomalies(raw)
            anomalies += n_fix
        dmap: dict[date, Candle] = {}
        for c in raw:
            dk = _date_key(c.start_time)
            dmap[dk] = c
            date_rep_ts.setdefault(dk, _norm_ts(c.start_time))
        for dk in dmap:
            date_counts[dk] = date_counts.get(dk, 0) + 1
        by_sym_date[sym] = dmap

    min_count = max(1, int(math.ceil(len(equity_syms) * min_coverage_ratio)))
    valid_dates = sorted(dk for dk, cnt in date_counts.items() if cnt >= min_count)
    if not valid_dates:
        return ([], equity_syms, {}, {}, {}, {}, {}, [], [], anomalies)

    # First ensure leading valid date has a value per symbol: drop symbols missing too long
    # or carry forward from first seen only AFTER a symbol first prints.
    all_asset_maps: dict[str, dict[date, Candle]] = dict(by_sym_date)
    all_assets = list(equity_syms)

    bench_map: dict[date, Candle] = {}
    if benchmark_candles:
        raw_b = sorted(benchmark_candles, key=lambda c: _norm_ts(c.start_time))
        if sanitize_splits:
            raw_b, n_fix = sanitize_split_anomalies(raw_b)
            anomalies += n_fix
        bench_map = {_date_key(c.start_time): c for c in raw_b}

    haven_map: dict[date, Candle] = {}
    if safe_haven_symbol and safe_haven_candles:
        raw_g = sorted(safe_haven_candles, key=lambda c: _norm_ts(c.start_time))
        if sanitize_splits:
            raw_g, n_fix = sanitize_split_anomalies(raw_g)
            anomalies += n_fix
        haven_map = {_date_key(c.start_time): c for c in raw_g}
        if safe_haven_symbol not in all_asset_maps:
            all_asset_maps[safe_haven_symbol] = haven_map
            all_assets.append(safe_haven_symbol)

    # Only retain dates where every asset has either printed or can forward-fill
    aligned_dates: list[date] = []
    first_dates = [
        min(dmap) for dmap in by_sym_date.values() if dmap
    ]
    if haven_map:
        first_dates.append(min(haven_map))
    earliest_common = max(first_dates) if first_dates else valid_dates[0]
    for dk in valid_dates:
        if dk >= earliest_common:
            aligned_dates.append(dk)
    if not aligned_dates:
        aligned_dates = valid_dates

    opens: dict[str, list[float]] = {a: [] for a in all_assets}
    highs: dict[str, list[float]] = {a: [] for a in all_assets}
    lows: dict[str, list[float]] = {a: [] for a in all_assets}
    closes: dict[str, list[float]] = {a: [] for a in all_assets}
    volumes: dict[str, list[int]] = {a: [] for a in all_assets}
    timestamps: list[datetime] = []
    bench_closes: list[float] = []
    haven_closes: list[float] = []

    last_c: dict[str, Candle] = {}
    last_bench: float | None = None
    final_dates: list[date] = []

    for dk in aligned_dates:
        # Check if any symbol still lacks an initial print (possible if symbol started later)
        missing_init = [a for a in all_assets if dk not in all_asset_maps[a] and a not in last_c]
        if missing_init:
            # Skip date until all assets have an initial causal observation (no backward fill!)
            continue
        final_dates.append(dk)
        timestamps.append(date_rep_ts[dk])
        for a in all_assets:
            c_opt = all_asset_maps[a].get(dk)
            if c_opt is None:
                prev = last_c[a]
                opens[a].append(prev.close)
                highs[a].append(prev.close)
                lows[a].append(prev.close)
                closes[a].append(prev.close)
                volumes[a].append(0)
            else:
                last_c[a] = c_opt
                opens[a].append(c_opt.open)
                highs[a].append(c_opt.high)
                lows[a].append(c_opt.low)
                closes[a].append(c_opt.close)
                volumes[a].append(c_opt.volume)

        if benchmark_candles:
            bc = bench_map.get(dk)
            if bc is not None:
                last_bench = bc.close
                bench_closes.append(bc.close)
            elif last_bench is not None:
                bench_closes.append(last_bench)
            else:
                # Synthetic equal-weight close fallback before first bench print
                bench_closes.append(
                    sum(closes[s][-1] for s in equity_syms) / len(equity_syms)
                )
        if safe_haven_symbol and safe_haven_candles:
            haven_closes.append(closes[safe_haven_symbol][-1])

    # Discard unused symbols if zero aligned bars survived
    if not final_dates:
        return ([], equity_syms, {}, {}, {}, {}, {}, [], [], anomalies)

    return (
        timestamps,
        equity_syms,
        opens,
        highs,
        lows,
        closes,
        volumes,
        bench_closes,
        haven_closes,
        anomalies,
    )


class PortfolioBacktestEngine:
    """Shared-capital event-driven portfolio simulator using ``next_open`` execution."""

    def __init__(
        self,
        strategy: PortfolioStrategy,
        initial_capital: float = 100_000.0,
        *,
        cost_model: CostModel | None = None,
        slippage_pct: float = 0.0005,
        min_trade_notional: float = 3_500.0,
        min_weight_drift: float = 0.06,
        max_equity_position_weight: float = 0.30,
        max_safe_haven_weight: float = 0.75,
        risk_free_rate: float = 0.0,
        sanitize_splits: bool = True,
    ) -> None:
        if initial_capital <= 0:
            raise ValueError("initial_capital must be > 0")
        self.strategy = strategy
        self.initial_capital = float(initial_capital)
        self.cost_model = cost_model or CostModel.upstox_delivery()
        self.slippage_pct = float(slippage_pct)
        self.min_trade_notional = float(min_trade_notional)
        self.min_weight_drift = float(min_weight_drift)
        self.max_equity_position_weight = float(max_equity_position_weight)
        self.max_safe_haven_weight = float(max_safe_haven_weight)
        self.risk_free_rate = float(risk_free_rate)
        self.sanitize_splits = sanitize_splits

    def run(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        *,
        benchmark_candles: list[Candle] | None = None,
        safe_haven_symbol: str | None = None,
        safe_haven_candles: list[Candle] | None = None,
        eval_start_date: date | None = None,
        eval_end_date: date | None = None,
    ) -> PortfolioBacktestResult:
        self.strategy.reset()
        (
            timestamps,
            eq_syms,
            opens,
            highs,
            lows,
            closes,
            volumes,
            bench_closes,
            haven_closes,
            anomalies,
        ) = _align_multi_asset_bars(
            candles_by_symbol,
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            sanitize_splits=self.sanitize_splits,
        )

        total_bars = len(timestamps)
        if total_bars < 3 or not eq_syms:
            empty_rep = build_report(
                self.initial_capital, [self.initial_capital], [], interval=Interval.ONE_DAY
            )
            return PortfolioBacktestResult(
                report=empty_rep,
                benchmark_report=None,
                alpha_cagr_pct=0.0,
                excess_sharpe=0.0,
                max_dd_reduction_pct=0.0,
                trades=[],
                equity_curve=[self.initial_capital],
                data_quality=PortfolioDataQuality(
                    symbols_loaded=len(eq_syms),
                    aligned_bars=total_bars,
                    split_anomalies_sanitized=anomalies,
                ),
            )

        # Determine causal evaluation window indices [eval_start_idx .. eval_end_idx].
        if eval_start_date is not None:
            start_idx = next(
                (idx for idx, ts in enumerate(timestamps) if ts.date() >= eval_start_date),
                total_bars - 2,
            )
        else:
            start_idx = min(self.strategy.warmup_bars, max(0, total_bars - 3))

        if eval_end_date is not None:
            end_candidates = [
                idx for idx, ts in enumerate(timestamps) if ts.date() <= eval_end_date
            ]
            end_idx = end_candidates[-1] if end_candidates else total_bars - 1
        else:
            end_idx = total_bars - 1

        if end_idx <= start_idx:
            empty_rep = build_report(
                self.initial_capital, [self.initial_capital], [], interval=Interval.ONE_DAY
            )
            return PortfolioBacktestResult(
                report=empty_rep,
                benchmark_report=None,
                alpha_cagr_pct=0.0,
                excess_sharpe=0.0,
                max_dd_reduction_pct=0.0,
                trades=[],
                equity_curve=[self.initial_capital],
                data_quality=PortfolioDataQuality(
                    symbols_loaded=len(eq_syms),
                    aligned_bars=total_bars,
                    warmup_bars=start_idx,
                    split_anomalies_sanitized=anomalies,
                ),
            )

        cash = self.initial_capital
        live_pos: dict[str, _LivePos] = {}
        trades: list[Trade] = []
        equity_curve: list[float] = [self.initial_capital]
        equity_timestamps: list[datetime] = [timestamps[start_idx]]
        regime_history: list[tuple[datetime, str]] = []
        allocation_history: list[tuple[datetime, dict[str, float]]] = []
        bars_in_market = 0
        rejected_orders = 0
        min_notional_skips = 0

        def _exec_sell(sym: str, qty_req: int, next_i: int, reason: str) -> None:
            nonlocal cash, rejected_orders
            p = live_pos.get(sym)
            if p is None:
                return
            q = min(p.quantity, qty_req)
            if q <= 0:
                return
            raw_open = opens[sym][next_i]
            if not math.isfinite(raw_open) or raw_open <= 0:
                rejected_orders += 1
                return
            fill_px = raw_open * (1.0 - self.slippage_pct)
            cost = self.cost_model.charges(price=fill_px, quantity=q, is_buy=False)
            proceeds = fill_px * q - cost
            entry_cost_share = p.entry_cost * (q / p.quantity)
            pnl = (fill_px - p.avg_entry_price) * q - entry_cost_share - cost
            cash += proceeds
            trades.append(
                Trade(
                    instrument_token=sym,
                    entry_price=p.avg_entry_price,
                    exit_price=fill_px,
                    quantity=q,
                    pnl=pnl,
                    entry_time=p.entry_time,
                    exit_time=timestamps[next_i],
                    entry_cost=entry_cost_share,
                    exit_cost=cost,
                    holding_bars=max(1, next_i - p.entry_bar_index),
                    exit_reason=reason,
                )
            )
            if q >= p.quantity:
                live_pos.pop(sym)
            else:
                p.quantity -= q
                p.entry_cost -= entry_cost_share

        def _exec_buy(sym: str, budget: float, next_i: int) -> None:
            nonlocal cash, rejected_orders, min_notional_skips
            eff_budget = min(budget, cash * 0.995)
            if eff_budget < self.min_trade_notional:
                min_notional_skips += 1
                return
            raw_open = opens[sym][next_i]
            if not math.isfinite(raw_open) or raw_open <= 0:
                rejected_orders += 1
                return
            fill_px = raw_open * (1.0 + self.slippage_pct)
            qty = int(eff_budget // fill_px)
            if qty <= 0:
                min_notional_skips += 1
                return
            cost = self.cost_model.charges(price=fill_px, quantity=qty, is_buy=True)
            while qty > 0 and (qty * fill_px + cost) > cash:
                qty -= 1
                cost = self.cost_model.charges(price=fill_px, quantity=qty, is_buy=True)
            if qty <= 0:
                rejected_orders += 1
                return
            cash -= qty * fill_px + cost
            existing = live_pos.get(sym)
            if existing is not None:
                tot_q = existing.quantity + qty
                existing.avg_entry_price = (
                    (existing.avg_entry_price * existing.quantity) + (fill_px * qty)
                ) / tot_q
                existing.quantity = tot_q
                existing.entry_cost += cost
                existing.peak_price = max(existing.peak_price, fill_px)
            else:
                live_pos[sym] = _LivePos(
                    symbol=sym,
                    quantity=qty,
                    avg_entry_price=fill_px,
                    entry_cost=cost,
                    entry_bar_index=next_i,
                    entry_time=timestamps[next_i],
                    peak_price=fill_px,
                )

        # Simulation loop: decide strictly at close[i], fill strictly at open[i + 1].
        for i in range(start_idx, end_idx):
            # Update peak prices causally up to bar i close.
            for sym, p in live_pos.items():
                p.peak_price = max(p.peak_price, closes[sym][i])

            cur_eq = cash + sum(p.quantity * closes[sym][i] for sym, p in live_pos.items())
            if live_pos:
                bars_in_market += 1

            pos_view = {
                sym: PortfolioPosition(
                    symbol=sym,
                    quantity=p.quantity,
                    avg_entry_price=p.avg_entry_price,
                    entry_cost=p.entry_cost,
                    entry_bar_index=p.entry_bar_index,
                    entry_time=p.entry_time,
                    peak_price=p.peak_price,
                )
                for sym, p in live_pos.items()
            }

            ctx = PortfolioContext(
                bar_index=i,
                eval_bar_index=i - start_idx,
                timestamp=timestamps[i],
                equity=cur_eq,
                cash=cash,
                positions=pos_view,
                closes={s: closes[s][: i + 1] for s in eq_syms},
                opens={s: opens[s][: i + 1] for s in eq_syms},
                highs={s: highs[s][: i + 1] for s in eq_syms},
                lows={s: lows[s][: i + 1] for s in eq_syms},
                volumes={s: volumes[s][: i + 1] for s in eq_syms},
                universe_symbols=eq_syms,
                benchmark_closes=bench_closes[: i + 1] if bench_closes else [],
                safe_haven_symbol=safe_haven_symbol if haven_closes else None,
                safe_haven_closes=haven_closes[: i + 1] if haven_closes else [],
            )

            decision = self.strategy.decide(ctx)
            regime_history.append((timestamps[i], decision.regime))

            next_i = i + 1
            # Enforce concentration caps defensively.
            clean_targets: dict[str, float] = {}
            for sym, raw_w in decision.target_weights.items():
                if sym not in closes or raw_w <= 0:
                    continue
                cap = (
                    self.max_safe_haven_weight
                    if sym == safe_haven_symbol
                    else self.max_equity_position_weight
                )
                clean_targets[sym] = min(float(raw_w), cap)
            tot_w = sum(clean_targets.values())
            if tot_w > 0.99:
                scale = 0.99 / tot_w
                clean_targets = {s: w * scale for s, w in clean_targets.items()}

            if decision.should_rebalance:
                allocation_history.append((timestamps[i], dict(clean_targets)))

            # 1. Execute forced exits & target-reduction sells FIRST to free cash cleanly.
            for sym in sorted(decision.force_exit_symbols):
                if sym in live_pos:
                    _exec_sell(sym, live_pos[sym].quantity, next_i, f"{decision.regime}_exit")

            if decision.should_rebalance:
                for sym in sorted(live_pos):
                    if sym in decision.force_exit_symbols:
                        continue
                    tgt_w = clean_targets.get(sym, 0.0)
                    cur_val = live_pos[sym].quantity * closes[sym][i]
                    cur_w = cur_val / cur_eq if cur_eq > 0 else 0.0
                    if tgt_w <= 0.005:
                        _exec_sell(sym, live_pos[sym].quantity, next_i, "rebal_exit")
                    elif (cur_w - tgt_w) >= self.min_weight_drift:
                        trim_val = (cur_w - tgt_w) * cur_eq
                        next_open_px = opens[sym][next_i]
                        if next_open_px > 0:
                            sell_q = min(live_pos[sym].quantity, int(trim_val // next_open_px))
                            if sell_q > 0:
                                _exec_sell(sym, sell_q, next_i, "rebal_trim")

                # 2. Execute buys for underweight / new target assets.
                # Order equities first, safe haven last so safe haven uses residual budget.
                buy_order = sorted(
                    clean_targets,
                    key=lambda s: (1 if s == safe_haven_symbol else 0, -clean_targets[s], s),
                )
                for sym in buy_order:
                    tgt_w = clean_targets[sym]
                    cur_val = (
                        live_pos[sym].quantity * closes[sym][i] if sym in live_pos else 0.0
                    )
                    tgt_val = tgt_w * cur_eq
                    delta_val = tgt_val - cur_val
                    delta_w = delta_val / cur_eq if cur_eq > 0 else 0.0
                    if sym in live_pos and delta_w < self.min_weight_drift:
                        continue
                    if delta_val >= self.min_trade_notional:
                        _exec_buy(sym, delta_val, next_i)

            # Mark-to-market equity at bar i+1 close.
            eq_next = cash + sum(
                p.quantity * closes[sym][next_i] for sym, p in live_pos.items()
            )
            equity_curve.append(eq_next)
            equity_timestamps.append(timestamps[next_i])

        # Build Strategy PerformanceReport + aligned Benchmark PerformanceReport.
        eval_bars = end_idx - start_idx + 1
        pnls = [t.pnl for t in trades]
        report = build_report(
            self.initial_capital,
            equity_curve,
            pnls,
            trades=trades,
            interval=Interval.ONE_DAY,
            risk_free_rate=self.risk_free_rate,
            total_bars=max(1, len(equity_curve) - 1),
            bars_in_market=bars_in_market,
        )

        bench_rep: PerformanceReport | None = None
        bench_curve: list[float] = []
        if bench_closes:
            b_slice = bench_closes[start_idx : end_idx + 1]
            if b_slice and b_slice[0] > 0:
                bench_curve = [
                    self.initial_capital * (px / b_slice[0]) for px in b_slice
                ]
                bench_rep = build_report(
                    self.initial_capital,
                    bench_curve,
                    [],
                    interval=Interval.ONE_DAY,
                    risk_free_rate=self.risk_free_rate,
                    total_bars=max(1, len(bench_curve) - 1),
                )

        alpha_cagr = (
            report.cagr_pct - bench_rep.cagr_pct if bench_rep is not None else 0.0
        )
        excess_sharpe = (
            report.sharpe - bench_rep.sharpe if bench_rep is not None else 0.0
        )
        dd_reduction = (
            bench_rep.max_drawdown_pct - report.max_drawdown_pct
            if bench_rep is not None
            else 0.0
        )

        return PortfolioBacktestResult(
            report=report,
            benchmark_report=bench_rep,
            alpha_cagr_pct=alpha_cagr,
            excess_sharpe=excess_sharpe,
            max_dd_reduction_pct=dd_reduction,
            trades=trades,
            equity_curve=equity_curve,
            equity_timestamps=equity_timestamps,
            benchmark_equity_curve=bench_curve,
            regime_history=regime_history,
            allocation_history=allocation_history,
            data_quality=PortfolioDataQuality(
                symbols_loaded=len(eq_syms),
                aligned_bars=total_bars,
                eval_bars=eval_bars,
                warmup_bars=start_idx,
                split_anomalies_sanitized=anomalies,
                rejected_orders=rejected_orders,
                min_notional_skips=min_notional_skips,
            ),
        )


def portfolio_walk_forward(
    candles_by_symbol: dict[str, list[Candle]],
    strategy_factory: Callable[[], PortfolioStrategy],
    *,
    n_windows: int = 5,
    initial_capital: float = 100_000.0,
    cost_model: CostModel | None = None,
    slippage_pct: float = 0.0005,
    benchmark_candles: list[Candle] | None = None,
    safe_haven_symbol: str | None = None,
    safe_haven_candles: list[Candle] | None = None,
    eval_start_date: date | None = None,
    eval_end_date: date | None = None,
    risk_free_rate: float = 0.0,
    sanitize_splits: bool = True,
) -> WalkForwardResult:
    """Evaluate consecutive OOS windows with causal history prefix (zero state leakage)."""
    timestamps, *_ = _align_multi_asset_bars(
        candles_by_symbol,
        benchmark_candles=benchmark_candles,
        safe_haven_symbol=safe_haven_symbol,
        safe_haven_candles=safe_haven_candles,
        sanitize_splits=sanitize_splits,
    )
    if len(timestamps) < 10:
        return WalkForwardResult([], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    sample_strat = strategy_factory()
    start_idx = (
        next((i for i, ts in enumerate(timestamps) if ts.date() >= eval_start_date), 0)
        if eval_start_date is not None
        else min(sample_strat.warmup_bars, max(0, len(timestamps) - 10))
    )
    end_idx = (
        max(
            (i for i, ts in enumerate(timestamps) if ts.date() <= eval_end_date),
            default=len(timestamps) - 1,
        )
        if eval_end_date is not None
        else len(timestamps) - 1
    )

    eval_dates = [ts.date() for ts in timestamps[start_idx : end_idx + 1]]
    if len(eval_dates) < max(2, n_windows):
        return WalkForwardResult([], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    chunk_size = len(eval_dates) // n_windows
    windows: list[WindowResult] = []
    returns: list[float] = []

    for idx in range(n_windows):
        w_start_i = idx * chunk_size
        w_end_i = len(eval_dates) - 1 if idx == n_windows - 1 else ((idx + 1) * chunk_size - 1)
        w_start = eval_dates[w_start_i]
        w_end = eval_dates[w_end_i]
        engine = PortfolioBacktestEngine(
            strategy_factory(),
            initial_capital=initial_capital,
            cost_model=cost_model,
            slippage_pct=slippage_pct,
            risk_free_rate=risk_free_rate,
            sanitize_splits=sanitize_splits,
        )
        res = engine.run(
            candles_by_symbol,
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            eval_start_date=w_start,
            eval_end_date=w_end,
        )
        windows.append(
            WindowResult(
                index=idx,
                start=w_start.isoformat(),
                end=w_end.isoformat(),
                num_candles=res.data_quality.eval_bars,
                report=res.report,
            )
        )
        returns.append(res.report.total_return_pct)

    return _summarize(windows, returns)


def portfolio_cost_sensitivity(
    candles_by_symbol: dict[str, list[Candle]],
    strategy_factory: Callable[[], PortfolioStrategy],
    *,
    initial_capital: float = 100_000.0,
    multipliers: tuple[float, ...] = (0.5, 1.0, 1.5, 2.0),
    base_costs: CostModel | None = None,
    base_slippage_pct: float = 0.0005,
    benchmark_candles: list[Candle] | None = None,
    safe_haven_symbol: str | None = None,
    safe_haven_candles: list[Candle] | None = None,
    eval_start_date: date | None = None,
    eval_end_date: date | None = None,
    risk_free_rate: float = 0.0,
    sanitize_splits: bool = True,
) -> list[CostSensitivityPoint]:
    """Sweep cost & slippage multipliers across the exact same portfolio slice."""
    cost_base = base_costs or CostModel.upstox_delivery()
    points: list[CostSensitivityPoint] = []
    for mult in multipliers:
        engine = PortfolioBacktestEngine(
            strategy_factory(),
            initial_capital=initial_capital,
            cost_model=scaled_cost_model(cost_base, mult),
            slippage_pct=base_slippage_pct * mult,
            risk_free_rate=risk_free_rate,
            sanitize_splits=sanitize_splits,
        )
        res = engine.run(
            candles_by_symbol,
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            eval_start_date=eval_start_date,
            eval_end_date=eval_end_date,
        )
        rep = res.report
        points.append(
            CostSensitivityPoint(
                multiplier=mult,
                total_return_pct=rep.total_return_pct,
                sharpe=rep.sharpe,
                profit_factor=rep.profit_factor,
                total_costs=rep.total_costs,
                num_trades=rep.num_trades,
            )
        )
    return points
