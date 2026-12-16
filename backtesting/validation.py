"""Quantitative validation gates, sensitivity diagnostics, and regime attribution.

Implements Phase 1.4 validation standards:
- Honest Research Gate evaluation (PASSED / REJECTED / INCONCLUSIVE) with
  multiple-testing bias warnings.
- Transaction cost & slippage sensitivity sweep (0.5x to 2.0x).
- Parameter stability diagnostic across variants (never optimizes on holdout).
- Causal market-regime performance breakdown (uses only data up to entry).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.marketdata.models import Candle
from backtesting.costs import CostModel
from backtesting.engine import BacktestEngine, FillMode, Trade
from backtesting.metrics import PerformanceReport
from backtesting.monte_carlo import MonteCarloResult
from backtesting.session import NSE_SESSION, SessionConfig
from backtesting.walkforward import WalkForwardResult
from risk.manager import RiskManager
from strategies.base import Strategy
from strategies.regime import RegimeDetector

ValidationStatus = Literal["PASSED", "REJECTED", "INCONCLUSIVE"]


@dataclass(slots=True, frozen=True)
class ResearchGates:
    min_profit_factor: float = 1.20
    min_sharpe: float = 1.0
    max_drawdown_pct: float = 10.0
    min_wf_profitable_pct: float = 60.0
    min_oos_trades: int = 100
    min_mc_prob_profit: float = 0.70


@dataclass(slots=True)
class ValidationDecision:
    status: ValidationStatus
    passed_gates: list[str]
    failed_gates: list[str]
    warnings: list[str]
    summary: str

    def as_text(self) -> str:
        lines = [
            f"Decision        : {self.status}",
            f"Summary         : {self.summary}",
            f"Passed gates    : {', '.join(self.passed_gates) if self.passed_gates else 'none'}",
            f"Failed gates    : {', '.join(self.failed_gates) if self.failed_gates else 'none'}",
        ]
        if self.warnings:
            lines.append(f"Warnings        : {'; '.join(self.warnings)}")
        return "\n".join(lines)


DEFAULT_RESEARCH_GATES = ResearchGates()


def evaluate_research_gates(
    report: PerformanceReport,
    wf: WalkForwardResult,
    mc: MonteCarloResult,
    *,
    gates: ResearchGates = DEFAULT_RESEARCH_GATES,
    n_variants_tested: int = 1,
) -> ValidationDecision:
    """Evaluate a strategy against quantitative research gates without sugar-coating."""
    passed: list[str] = []
    failed: list[str] = []
    warnings: list[str] = []

    if report.profit_factor > gates.min_profit_factor:
        passed.append(f"profit_factor>{gates.min_profit_factor:.2f}")
    else:
        failed.append(
            f"profit_factor ({report.profit_factor:.2f} <= {gates.min_profit_factor:.2f})"
        )

    if report.sharpe > gates.min_sharpe:
        passed.append(f"sharpe>{gates.min_sharpe:.2f}")
    else:
        failed.append(f"sharpe ({report.sharpe:.2f} <= {gates.min_sharpe:.2f})")

    if report.max_drawdown_pct < gates.max_drawdown_pct:
        passed.append(f"max_dd<{gates.max_drawdown_pct:.1f}%")
    else:
        failed.append(
            f"max_dd ({report.max_drawdown_pct:.2f}% >= {gates.max_drawdown_pct:.1f}%)"
        )

    if wf.profitable_window_pct >= gates.min_wf_profitable_pct:
        passed.append(f"wf_profitable>={gates.min_wf_profitable_pct:.0f}%")
    else:
        failed.append(
            f"wf_profitable ({wf.profitable_window_pct:.1f}% < "
            f"{gates.min_wf_profitable_pct:.0f}%)"
        )

    if mc.prob_profit >= gates.min_mc_prob_profit:
        passed.append(f"mc_prob_profit>={gates.min_mc_prob_profit * 100:.0f}%")
    else:
        failed.append(
            f"mc_prob_profit ({mc.prob_profit * 100:.1f}% < "
            f"{gates.min_mc_prob_profit * 100:.0f}%)"
        )

    enough_trades = report.num_trades >= gates.min_oos_trades
    if enough_trades:
        passed.append(f"oos_trades>={gates.min_oos_trades}")
    else:
        failed.append(f"oos_trades ({report.num_trades} < {gates.min_oos_trades})")
        warnings.append(
            f"Small OOS sample ({report.num_trades} trades < {gates.min_oos_trades})"
        )

    if n_variants_tested > 1:
        warnings.append(
            f"Multiple-testing caution: {n_variants_tested} variants evaluated; "
            "apply stricter hair-cut to marginal metrics"
        )

    non_sample_failures = [f for f in failed if not f.startswith("oos_trades")]
    if not failed:
        status: ValidationStatus = "PASSED"
        summary = "All quantitative research gates satisfied out-of-sample."
    elif not enough_trades and (
        not non_sample_failures
        or (report.total_return_pct > 0 and report.expectancy > 0)
    ):
        status = "INCONCLUSIVE"
        summary = (
            f"Insufficient OOS sample ({report.num_trades} < {gates.min_oos_trades} trades); "
            "edge cannot be confirmed or rejected reliably."
        )
    else:
        status = "REJECTED"
        summary = f"Failed {len(failed)} gate(s): {', '.join(failed)}."

    return ValidationDecision(
        status=status,
        passed_gates=passed,
        failed_gates=failed,
        warnings=warnings,
        summary=summary,
    )


@dataclass(slots=True)
class CostSensitivityPoint:
    multiplier: float
    total_return_pct: float
    sharpe: float
    profit_factor: float
    total_costs: float
    num_trades: int


def scaled_cost_model(base: CostModel, multiplier: float) -> CostModel:
    return CostModel(
        brokerage_flat=base.brokerage_flat * multiplier,
        brokerage_pct=base.brokerage_pct * multiplier,
        stt_pct_sell=base.stt_pct_sell * multiplier,
        exchange_txn_pct=base.exchange_txn_pct * multiplier,
        sebi_pct=base.sebi_pct * multiplier,
        stamp_duty_pct_buy=base.stamp_duty_pct_buy * multiplier,
        gst_pct=base.gst_pct,
        ipft_pct=base.ipft_pct * multiplier,
        schedule_name=base.schedule_name,
        stt_pct_buy=base.stt_pct_buy * multiplier,
        dp_charge_sell=base.dp_charge_sell * multiplier,
    )


def cost_sensitivity_analysis(
    candles_by_symbol: dict[str, list[Candle]],
    strategy_factory: Callable[[], Strategy],
    *,
    capital_per_symbol: float,
    multipliers: tuple[float, ...] = (0.5, 1.0, 1.5, 2.0),
    base_costs: CostModel | None = None,
    base_slippage_pct: float = 0.0005,
    risk_manager_factory: Callable[[], RiskManager] | None = None,
    atr_period: int = 14,
    fill_mode: FillMode = "next_open",
    session_config: SessionConfig | None = NSE_SESSION,
    intraday_square_off: bool | None = None,
    risk_free_rate: float = 0.0,
) -> list[CostSensitivityPoint]:
    """Run identical strategies across cost/slippage multipliers."""
    from backtesting.metrics import build_report
    from backtesting.multi_symbol import align_equity_curves

    cost_base = base_costs or CostModel()
    points: list[CostSensitivityPoint] = []
    if not candles_by_symbol:
        return points

    first_candles = next(iter(candles_by_symbol.values()))
    interval = first_candles[0].interval if first_candles else None

    for mult in multipliers:
        cm = scaled_cost_model(cost_base, mult)
        slip = base_slippage_pct * mult
        curves = []
        capitals = []
        trades: list[Trade] = []
        pnls: list[float] = []
        bars_in_market = 0
        for candles in candles_by_symbol.values():
            if not candles:
                continue
            engine = BacktestEngine(
                strategy_factory(),
                initial_capital=capital_per_symbol,
                slippage_pct=slip,
                cost_model=cm,
                risk_manager=risk_manager_factory() if risk_manager_factory else None,
                atr_period=atr_period,
                fill_mode=fill_mode,
                intraday_square_off=intraday_square_off,
                session_config=session_config,
                risk_free_rate=risk_free_rate,
            )
            res = engine.run(candles)
            curves.append((res.equity_timestamps, res.equity_curve))
            capitals.append(capital_per_symbol)
            trades.extend(res.trades)
            pnls.extend(t.pnl for t in res.trades)
            bars_in_market += res.bars_in_market

        aligned_ts, combined_curve = align_equity_curves(curves, capitals)
        rep = build_report(
            sum(capitals),
            combined_curve,
            pnls,
            trades=trades,
            interval=interval,
            risk_free_rate=risk_free_rate,
            total_bars=len(aligned_ts),
            bars_in_market=round(bars_in_market / max(1, len(capitals))),
        )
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


@dataclass(slots=True)
class VariantPerformance:
    label: str
    total_return_pct: float
    sharpe: float
    profit_factor: float
    num_trades: int


@dataclass(slots=True)
class ParameterStabilityReport:
    variants: list[VariantPerformance]
    mean_return_pct: float
    std_return_pct: float
    min_return_pct: float
    max_return_pct: float
    fraction_profitable: float


def parameter_stability_analysis(
    candles: list[Candle],
    variants: dict[str, Callable[[], Strategy]],
    *,
    initial_capital: float = 100_000.0,
    risk_manager_factory: Callable[[], RiskManager] | None = None,
    atr_period: int = 14,
    fill_mode: FillMode = "next_open",
    session_config: SessionConfig | None = NSE_SESSION,
) -> ParameterStabilityReport:
    """Measure return dispersion across neighboring parameter variants."""
    perf: list[VariantPerformance] = []
    for label, factory in variants.items():
        engine = BacktestEngine(
            factory(),
            initial_capital=initial_capital,
            risk_manager=risk_manager_factory() if risk_manager_factory else None,
            atr_period=atr_period,
            fill_mode=fill_mode,
            session_config=session_config,
        )
        res = engine.run(candles)
        perf.append(
            VariantPerformance(
                label=label,
                total_return_pct=res.report.total_return_pct,
                sharpe=res.report.sharpe,
                profit_factor=res.report.profit_factor,
                num_trades=res.report.num_trades,
            )
        )
    if not perf:
        return ParameterStabilityReport([], 0.0, 0.0, 0.0, 0.0, 0.0)
    rets = [v.total_return_pct for v in perf]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1) if len(rets) > 1 else 0.0
    frac_prof = sum(1 for r in rets if r > 0) / len(rets)
    return ParameterStabilityReport(
        variants=perf,
        mean_return_pct=mean,
        std_return_pct=var**0.5,
        min_return_pct=min(rets),
        max_return_pct=max(rets),
        fraction_profitable=frac_prof,
    )


@dataclass(slots=True)
class RegimeBreakdown:
    regime: str
    trades: int = 0
    wins: int = 0
    total_pnl: float = 0.0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    win_rate: float = 0.0
    avg_pnl: float = 0.0
    profit_factor: float = 0.0
    pnls: list[float] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        pf: float | str = (
            "inf" if math.isinf(self.profit_factor) else self.profit_factor
        )
        return {
            "regime": self.regime,
            "trades": self.trades,
            "wins": self.wins,
            "win_rate": self.win_rate,
            "total_pnl": self.total_pnl,
            "avg_pnl": self.avg_pnl,
            "profit_factor": pf,
        }


def regime_performance_breakdown(
    candles_by_symbol: dict[str, list[Candle]],
    trades: list[Trade],
    *,
    lookback: int = 20,
    er_threshold: float = 0.35,
    use_full_classifier: bool = False,
) -> dict[str, RegimeBreakdown]:
    """Attribute each trade to the causal market regime at entry time (no leakage)."""
    from strategies.regime import MarketRegimeClassifier

    regime_at_time: dict[tuple[str, Any], str] = {}
    for sym, candles in candles_by_symbol.items():
        if use_full_classifier:
            classifier = MarketRegimeClassifier(
                er_lookback=lookback, er_threshold=er_threshold
            )
            for candle in candles:
                snap = classifier.update(candle)
                label = snap.primary_regime.value if snap is not None else "WARMUP"
                regime_at_time[(sym, candle.start_time)] = label
        else:
            detector = RegimeDetector(lookback=lookback, er_threshold=er_threshold)
            for candle in candles:
                reg = detector.update(candle.close)
                label = reg.state.value if reg is not None else "WARMUP"
                regime_at_time[(sym, candle.start_time)] = label

    buckets: dict[str, RegimeBreakdown] = {}
    for trade in trades:
        label = regime_at_time.get((trade.instrument_token, trade.entry_time), "UNKNOWN")
        b = buckets.setdefault(label, RegimeBreakdown(regime=label))
        b.trades += 1
        b.total_pnl += trade.pnl
        b.pnls.append(trade.pnl)
        if trade.pnl > 0:
            b.wins += 1
            b.gross_profit += trade.pnl
        elif trade.pnl < 0:
            b.gross_loss += abs(trade.pnl)

    for b in buckets.values():
        b.win_rate = (b.wins / b.trades * 100.0) if b.trades > 0 else 0.0
        b.avg_pnl = (b.total_pnl / b.trades) if b.trades > 0 else 0.0
        if b.gross_loss > 0:
            b.profit_factor = b.gross_profit / b.gross_loss
        elif b.gross_profit > 0:
            b.profit_factor = math.inf
        else:
            b.profit_factor = 0.0

    return buckets
