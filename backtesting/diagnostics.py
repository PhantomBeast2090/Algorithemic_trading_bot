"""Strategy diagnostic analyzer (Phase 2.1).

Decomposes strategy behavior across 11 dimensions without parameter optimization:
- Gross signal edge (zero cost/slippage) vs. net execution edge
- Per-trade bps breakdown (gross edge, fees, slippage, net bps)
- Exit-reason attribution (signal, stop_loss, eod_square_off, end_of_data)
- Trade excursion analysis (MFE / MAE in % and ATR multiples, stopped winners)
- Market-regime attribution (via causal RegimeDetector)
- Entry volatility terciles (Low / Mid / High ATR%)
- Time-of-day attribution (IST session buckets)
- Per-symbol dispersion and cost sensitivity sweep
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.engine import BacktestEngine, FillMode, Trade
from backtesting.metrics import PerformanceReport, build_report
from backtesting.multi_symbol import align_equity_curves
from backtesting.session import NSE_SESSION, SessionConfig, to_session_tz
from backtesting.validation import (
    CostSensitivityPoint,
    RegimeBreakdown,
    cost_sensitivity_analysis,
    regime_performance_breakdown,
)
from risk.manager import RiskManager
from strategies.base import Strategy
from strategies.indicators import ATR

_ZERO_COST = CostModel(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


@dataclass(slots=True)
class ExitAttribution:
    reason: str
    trades: int = 0
    wins: int = 0
    win_rate: float = 0.0
    total_pnl: float = 0.0
    avg_pnl: float = 0.0


@dataclass(slots=True)
class ExcursionStats:
    avg_mfe_pct: float = 0.0
    avg_mae_pct: float = 0.0
    avg_mfe_atr: float = 0.0
    avg_mae_atr: float = 0.0
    stopped_winners_pct: float = 0.0


@dataclass(slots=True)
class BucketStats:
    label: str
    trades: int = 0
    wins: int = 0
    win_rate: float = 0.0
    total_pnl: float = 0.0
    avg_pnl: float = 0.0
    profit_factor: float = 0.0
    gross_profit: float = 0.0
    gross_loss: float = 0.0


@dataclass(slots=True)
class StrategyDiagnosticReport:
    strategy_name: str
    profile: str
    interval: Interval
    symbols: list[str]
    partition: str
    gross_report: PerformanceReport
    net_report: PerformanceReport
    gross_bps_per_trade: float
    fee_bps_per_trade: float
    slippage_bps_per_trade: float
    net_bps_per_trade: float
    exit_attribution: dict[str, ExitAttribution]
    excursion: ExcursionStats
    by_regime: dict[str, RegimeBreakdown]
    by_volatility_bucket: dict[str, BucketStats]
    by_time_of_day: dict[str, BucketStats]
    per_symbol: dict[str, PerformanceReport]
    cost_sensitivity: list[CostSensitivityPoint]
    root_causes: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            "=" * 72,
            f"STRATEGY DIAGNOSTIC: {self.strategy_name} ({self.profile}) | "
            f"{self.interval.value} | {self.partition}",
            "=" * 72,
            f"Symbols ({len(self.symbols)}): {', '.join(self.symbols)}",
            f"Gross trades={self.gross_report.num_trades} "
            f"ret={self.gross_report.total_return_pct:.2f}% "
            f"PF={_fmt_pf(self.gross_report.profit_factor)} "
            f"WR={self.gross_report.win_rate:.1f}%",
            f"Net   trades={self.net_report.num_trades} "
            f"ret={self.net_report.total_return_pct:.2f}% "
            f"PF={_fmt_pf(self.net_report.profit_factor)} "
            f"WR={self.net_report.win_rate:.1f}% "
            f"Sharpe={self.net_report.sharpe:.2f} DD={self.net_report.max_drawdown_pct:.2f}%",
            f"Per-trade bps: gross={self.gross_bps_per_trade:+.1f} bps | "
            f"fees={self.fee_bps_per_trade:.1f} bps | "
            f"slippage={self.slippage_bps_per_trade:.1f} bps | "
            f"net={self.net_bps_per_trade:+.1f} bps",
            f"Excursion: avg MFE={self.excursion.avg_mfe_pct:.2f}% "
            f"({self.excursion.avg_mfe_atr:.2f} ATR) | "
            f"avg MAE={self.excursion.avg_mae_pct:.2f}% ({self.excursion.avg_mae_atr:.2f} ATR) | "
            f"stopped winners={self.excursion.stopped_winners_pct:.1f}%",
            "Exit attribution:",
        ]
        for reason, ex in sorted(self.exit_attribution.items()):
            lines.append(
                f"  {reason:<16} n={ex.trades:>4}  WR={ex.win_rate:5.1f}%  "
                f"avg={ex.avg_pnl:8.2f}  total={ex.total_pnl:9.2f}"
            )
        lines.append("Regime breakdown:")
        for rname, rb in sorted(self.by_regime.items()):
            lines.append(
                f"  {rname:<16} n={rb.trades:>4}  WR={rb.win_rate:5.1f}%  "
                f"total={rb.total_pnl:9.2f}  PF={_fmt_pf(rb.profit_factor)}"
            )
        lines.append("Volatility terciles (entry ATR%):")
        for bname in ("LOW_ATR", "MID_ATR", "HIGH_ATR"):
            if bname in self.by_volatility_bucket:
                b = self.by_volatility_bucket[bname]
                lines.append(
                    f"  {bname:<16} n={b.trades:>4}  WR={b.win_rate:5.1f}%  "
                    f"total={b.total_pnl:9.2f}  PF={_fmt_pf(b.profit_factor)}"
                )
        lines.append("Time-of-day (IST):")
        for tname, tb in sorted(self.by_time_of_day.items()):
            lines.append(
                f"  {tname:<16} n={tb.trades:>4}  WR={tb.win_rate:5.1f}%  "
                f"total={tb.total_pnl:9.2f}  PF={_fmt_pf(tb.profit_factor)}"
            )
        lines.append(f"Root causes: {', '.join(self.root_causes) if self.root_causes else 'none'}")
        lines.append("=" * 72)
        return "\n".join(lines)


def _fmt_pf(pf: float) -> str:
    return "inf" if math.isinf(pf) else f"{pf:.2f}"


def _finalize_bucket(bucket: BucketStats) -> BucketStats:
    bucket.win_rate = (bucket.wins / bucket.trades * 100.0) if bucket.trades > 0 else 0.0
    bucket.avg_pnl = (bucket.total_pnl / bucket.trades) if bucket.trades > 0 else 0.0
    if bucket.gross_loss > 0:
        bucket.profit_factor = bucket.gross_profit / bucket.gross_loss
    elif bucket.gross_profit > 0:
        bucket.profit_factor = math.inf
    else:
        bucket.profit_factor = 0.0
    return bucket


def _add_to_bucket(buckets: dict[str, BucketStats], key: str, pnl: float) -> None:
    b = buckets.setdefault(key, BucketStats(label=key))
    b.trades += 1
    b.total_pnl += pnl
    if pnl > 0:
        b.wins += 1
        b.gross_profit += pnl
    elif pnl < 0:
        b.gross_loss += abs(pnl)


def _time_bucket(dt: datetime | None, interval: Interval, tz_name: str) -> str:
    if dt is None:
        return "UNKNOWN"
    if interval is Interval.ONE_DAY:
        return "DAILY"
    local_t = to_session_tz(dt, tz_name).time()
    hhmm = local_t.hour * 100 + local_t.minute
    if hhmm < 1015:
        return "09:15-10:15_OPEN"
    if hhmm < 1330:
        return "10:15-13:30_MID"
    return "13:30-15:15_LATE"


def diagnose_strategy(
    candles_by_symbol: dict[str, list[Candle]],
    strategy_factory: Callable[[], Strategy],
    *,
    initial_capital: float,
    interval: Interval,
    strategy_name: str,
    profile: str = "balanced",
    partition: str = "train",
    risk_manager_factory: Callable[[], RiskManager] | None = None,
    atr_period: int = 14,
    slippage_pct: float = 0.0005,
    cost_model: CostModel | None = None,
    fill_mode: FillMode = "next_open",
    session_config: SessionConfig | None = NSE_SESSION,
    intraday_square_off: bool | None = None,
) -> StrategyDiagnosticReport:
    """Run comprehensive gross-vs-net diagnostics on a strategy over a symbol universe."""
    if not candles_by_symbol:
        raise ValueError("candles_by_symbol cannot be empty")
    cm = cost_model or CostModel()
    capital_each = initial_capital / len(candles_by_symbol)

    def _run_pass(pass_costs: CostModel, pass_slip: float) -> tuple[
        PerformanceReport,
        list[Trade],
        dict[str, PerformanceReport],
    ]:
        curves: list[tuple[list[datetime], list[float]]] = []
        capitals: list[float] = []
        trades: list[Trade] = []
        pnls: list[float] = []
        per_sym: dict[str, PerformanceReport] = {}
        bars_in_mkt = 0
        for sym, candles in candles_by_symbol.items():
            if not candles:
                continue
            eng = BacktestEngine(
                strategy_factory(),
                initial_capital=capital_each,
                slippage_pct=pass_slip,
                cost_model=pass_costs,
                risk_manager=risk_manager_factory() if risk_manager_factory else None,
                atr_period=atr_period,
                fill_mode=fill_mode,
                intraday_square_off=intraday_square_off,
                session_config=session_config,
            )
            res = eng.run(candles)
            per_sym[sym] = res.report
            trades.extend(res.trades)
            pnls.extend(t.pnl for t in res.trades)
            curves.append((res.equity_timestamps, res.equity_curve))
            capitals.append(capital_each)
            bars_in_mkt += res.bars_in_market
        aligned_ts, combined_curve = align_equity_curves(curves, capitals)
        rep = build_report(
            sum(capitals),
            combined_curve,
            pnls,
            trades=trades,
            interval=interval,
            total_bars=len(aligned_ts),
            bars_in_market=round(bars_in_mkt / max(1, len(per_sym))),
        )
        return rep, trades, per_sym

    gross_rep, _, _ = _run_pass(_ZERO_COST, 0.0)
    net_rep, net_trades, per_sym = _run_pass(cm, slippage_pct)

    # Precompute per-symbol causal ATR% and timestamp->index maps for MFE/MAE & volatility buckets.
    atr_pct_lookup: dict[tuple[str, datetime], float] = {}
    atr_abs_lookup: dict[tuple[str, datetime], float] = {}
    candle_index: dict[str, dict[datetime, int]] = {}
    for sym, candles in candles_by_symbol.items():
        atr_ind = ATR(atr_period)
        idx_map: dict[datetime, int] = {}
        for idx, c in enumerate(candles):
            idx_map[c.start_time] = idx
            val = atr_ind.update(c.high, c.low, c.close)
            if val is not None and c.close > 0:
                atr_abs_lookup[(sym, c.start_time)] = val
                atr_pct_lookup[(sym, c.start_time)] = (val / c.close) * 100.0
        candle_index[sym] = idx_map

    # Per-trade bps breakdown.
    gross_bps_list: list[float] = []
    fee_bps_list: list[float] = []
    slip_bps_list: list[float] = []
    net_bps_list: list[float] = []

    mfe_pcts: list[float] = []
    mae_pcts: list[float] = []
    mfe_atrs: list[float] = []
    mae_atrs: list[float] = []
    stop_trades = 0
    stopped_winners = 0

    exit_attr: dict[str, ExitAttribution] = {}
    tod_buckets: dict[str, BucketStats] = {}
    entry_atr_trade_pairs: list[tuple[float, float]] = []

    tz_name = session_config.timezone if session_config else "Asia/Kolkata"

    for t in net_trades:
        notional = t.entry_price * t.quantity
        if notional > 0:
            raw_entry = (
                t.entry_price / (1.0 + slippage_pct)
                if slippage_pct < 1.0
                else t.entry_price
            )
            raw_exit = (
                t.exit_price / (1.0 - slippage_pct)
                if slippage_pct < 1.0
                else t.exit_price
            )
            raw_gross = (raw_exit - raw_entry) * t.quantity
            slip_cost = (
                (t.entry_price - raw_entry) * t.quantity
                + (raw_exit - t.exit_price) * t.quantity
            )
            fees = t.entry_cost + t.exit_cost
            gross_bps_list.append(raw_gross / notional * 10_000.0)
            fee_bps_list.append(fees / notional * 10_000.0)
            slip_bps_list.append(slip_cost / notional * 10_000.0)
            net_bps_list.append(t.pnl / notional * 10_000.0)

        ex = exit_attr.setdefault(t.exit_reason, ExitAttribution(reason=t.exit_reason))
        ex.trades += 1
        ex.total_pnl += t.pnl
        if t.pnl > 0:
            ex.wins += 1

        _add_to_bucket(tod_buckets, _time_bucket(t.entry_time, interval, tz_name), t.pnl)

        if t.entry_time is not None:
            e_atr_pct = atr_pct_lookup.get((t.instrument_token, t.entry_time))
            if e_atr_pct is not None:
                entry_atr_trade_pairs.append((e_atr_pct, t.pnl))

        # Causal excursion MFE/MAE across [entry_time, exit_time].
        if t.entry_time is not None and t.exit_time is not None:
            sym_candles = candles_by_symbol.get(t.instrument_token, [])
            idx_map = candle_index.get(t.instrument_token, {})
            i0 = idx_map.get(t.entry_time)
            i1 = idx_map.get(t.exit_time)
            if i0 is not None and i1 is not None and i1 >= i0 and t.entry_price > 0:
                span = sym_candles[i0 : i1 + 1]
                max_hi = max(c.high for c in span)
                min_lo = min(c.low for c in span)
                mfe_pct = max(0.0, (max_hi - t.entry_price) / t.entry_price * 100.0)
                mae_pct = max(0.0, (t.entry_price - min_lo) / t.entry_price * 100.0)
                mfe_pcts.append(mfe_pct)
                mae_pcts.append(mae_pct)
                e_atr = atr_abs_lookup.get((t.instrument_token, t.entry_time), 0.0)
                if e_atr > 0:
                    mfe_atr = max(0.0, (max_hi - t.entry_price) / e_atr)
                    mae_atr = max(0.0, (t.entry_price - min_lo) / e_atr)
                    mfe_atrs.append(mfe_atr)
                    mae_atrs.append(mae_atr)
                    if t.exit_reason == "stop_loss":
                        stop_trades += 1
                        if mfe_atr >= 1.0:
                            stopped_winners += 1

    for ex in exit_attr.values():
        ex.win_rate = (ex.wins / ex.trades * 100.0) if ex.trades > 0 else 0.0
        ex.avg_pnl = (ex.total_pnl / ex.trades) if ex.trades > 0 else 0.0

    for tb in tod_buckets.values():
        _finalize_bucket(tb)

    # Volatility terciles.
    vol_buckets: dict[str, BucketStats] = {}
    if entry_atr_trade_pairs:
        sorted_atrs = sorted(a for a, _ in entry_atr_trade_pairs)
        q1 = sorted_atrs[len(sorted_atrs) // 3]
        q2 = sorted_atrs[(2 * len(sorted_atrs)) // 3]
        for atr_val, pnl in entry_atr_trade_pairs:
            if atr_val <= q1:
                _add_to_bucket(vol_buckets, "LOW_ATR", pnl)
            elif atr_val <= q2:
                _add_to_bucket(vol_buckets, "MID_ATR", pnl)
            else:
                _add_to_bucket(vol_buckets, "HIGH_ATR", pnl)
        for vb in vol_buckets.values():
            _finalize_bucket(vb)

    excursion = ExcursionStats(
        avg_mfe_pct=sum(mfe_pcts) / len(mfe_pcts) if mfe_pcts else 0.0,
        avg_mae_pct=sum(mae_pcts) / len(mae_pcts) if mae_pcts else 0.0,
        avg_mfe_atr=sum(mfe_atrs) / len(mfe_atrs) if mfe_atrs else 0.0,
        avg_mae_atr=sum(mae_atrs) / len(mae_atrs) if mae_atrs else 0.0,
        stopped_winners_pct=(stopped_winners / stop_trades * 100.0) if stop_trades > 0 else 0.0,
    )

    by_regime = regime_performance_breakdown(candles_by_symbol, net_trades)
    sens = cost_sensitivity_analysis(
        candles_by_symbol,
        strategy_factory,
        capital_per_symbol=capital_each,
        risk_manager_factory=risk_manager_factory,
        atr_period=atr_period,
        fill_mode=fill_mode,
        session_config=session_config,
        intraday_square_off=intraday_square_off,
    )

    gross_bps = sum(gross_bps_list) / len(gross_bps_list) if gross_bps_list else 0.0
    fee_bps = sum(fee_bps_list) / len(fee_bps_list) if fee_bps_list else 0.0
    slip_bps = sum(slip_bps_list) / len(slip_bps_list) if slip_bps_list else 0.0
    net_bps = sum(net_bps_list) / len(net_bps_list) if net_bps_list else 0.0

    # Root-cause attribution.
    causes: list[str] = []
    if gross_rep.total_return_pct <= 0:
        causes.append("NEGATIVE_GROSS_SIGNAL")
    elif net_rep.total_return_pct <= 0:
        causes.append("COST_DRAG_EXCEEDS_GROSS_EDGE")
    if net_trades and (stop_trades / len(net_trades) > 0.40 or (
        "stop_loss" in exit_attr and exit_attr["stop_loss"].trades / len(net_trades) > 0.40
    )):
        causes.append("HIGH_STOP_OUT_RATE")
    if excursion.stopped_winners_pct >= 25.0:
        causes.append("PREMATURE_STOP_ON_WINNERS")
    ranging = by_regime.get("RANGING")
    if ranging and net_trades and ranging.trades / len(net_trades) > 0.50 and ranging.total_pnl < 0:
        causes.append("RANGING_WHIPSAW")
    if net_rep.payoff_ratio < 1.0 and net_rep.win_rate < 55.0 and net_rep.num_trades > 0:
        causes.append("INVERTED_PAYOFF_OR_LOW_WR")

    return StrategyDiagnosticReport(
        strategy_name=strategy_name,
        profile=profile,
        interval=interval,
        symbols=sorted(per_sym),
        partition=partition,
        gross_report=gross_rep,
        net_report=net_rep,
        gross_bps_per_trade=gross_bps,
        fee_bps_per_trade=fee_bps,
        slippage_bps_per_trade=slip_bps,
        net_bps_per_trade=net_bps,
        exit_attribution=exit_attr,
        excursion=excursion,
        by_regime=by_regime,
        by_volatility_bucket=vol_buckets,
        by_time_of_day=tod_buckets,
        per_symbol=per_sym,
        cost_sensitivity=sens,
        root_causes=causes,
    )
