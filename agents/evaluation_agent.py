"""Agent 5: Evaluation Agent — out-of-sample diagnostics, gates, and comparison."""

from __future__ import annotations

import statistics
from datetime import UTC, date, datetime
from typing import Any

from agents.memory import MemoryAgent
from agents.schemas import (
    AgentPermission,
    AgentRole,
    EvaluationReport,
    PortfolioEvaluationReport,
    Vulnerability,
    build_portfolio_strategy,
    build_strategy_from_parameters,
    make_decision,
    require_permission,
)
from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.diagnostics import StrategyDiagnosticReport, diagnose_strategy
from backtesting.engine import BacktestEngine
from backtesting.experiments import (
    ExperimentRecord,
    ExperimentStore,
    Partition,
    compute_dataset_id,
)
from backtesting.metrics import PerformanceReport, _json_safe_float, build_report
from backtesting.monte_carlo import monte_carlo
from backtesting.multi_symbol import align_equity_curves
from backtesting.portfolio_engine import (
    PortfolioBacktestEngine,
    PortfolioBacktestResult,
    _align_multi_asset_bars,
    portfolio_walk_forward,
)
from backtesting.session import NSE_SESSION, SessionConfig
from backtesting.validation import DEFAULT_RESEARCH_GATES, ResearchGates, evaluate_research_gates
from backtesting.walkforward import (
    WalkForwardResult,
    WindowResult,
    chronological_split,
    walk_forward,
)
from risk.limits import RiskLimits
from risk.manager import RiskManager, SizingConfig
from strategies.base import Strategy
from strategies.portfolio.base import PortfolioStrategy


def _slice_partition(
    candles_by_symbol: dict[str, list[Candle]],
    partition: Partition,
) -> dict[str, list[Candle]]:
    if partition == "full":
        return {s: c for s, c in candles_by_symbol.items() if c}
    sliced: dict[str, list[Candle]] = {}
    for sym, candles in candles_by_symbol.items():
        if not candles:
            continue
        embargo = 5 if len(candles) >= 60 else (1 if len(candles) >= 25 else 0)
        split = chronological_split(candles, embargo_bars=embargo)
        chosen = (
            split.train
            if partition == "train"
            else split.validation
            if partition == "validation"
            else split.holdout
        )
        if chosen:
            sliced[sym] = chosen
    return sliced


def _extract_vulnerabilities(
    diag: StrategyDiagnosticReport,
    perf: PerformanceReport,
    wf: WalkForwardResult,
    gates: ResearchGates,
) -> list[Vulnerability]:
    vulns: list[Vulnerability] = []
    if perf.num_trades == 0:
        vulns.append(
            Vulnerability(
                code="ZERO_SIGNALS",
                severity="HIGH",
                description="Strategy generated zero executed trades on slice.",
                metric_value=0.0,
                threshold=1.0,
            )
        )
        return vulns

    if diag.gross_bps_per_trade > 0 and diag.net_bps_per_trade <= 0:
        vulns.append(
            Vulnerability(
                code="FRICTION_BLEED",
                severity="HIGH",
                description=(
                    f"Positive gross edge ({diag.gross_bps_per_trade:+.1f} bps) eroded by "
                    f"costs+slippage "
                    f"({diag.fee_bps_per_trade + diag.slippage_bps_per_trade:.1f} bps)."
                ),
                metric_value=diag.net_bps_per_trade,
                threshold=0.0,
            )
        )
    elif diag.gross_bps_per_trade <= 0:
        vulns.append(
            Vulnerability(
                code="NEGATIVE_GROSS_EDGE",
                severity="HIGH",
                description=(
                    f"Negative gross expectancy ({diag.gross_bps_per_trade:+.1f} bps/trade)."
                ),
                metric_value=diag.gross_bps_per_trade,
                threshold=0.0,
            )
        )

    stop_attr = diag.exit_attribution.get("stop_loss")
    if (
        diag.excursion.stopped_winners_pct >= 30.0
        or (stop_attr is not None and stop_attr.trades / max(1, perf.num_trades) >= 0.5)
    ):
        vulns.append(
            Vulnerability(
                code="TIGHT_STOP_OUTS",
                severity="MEDIUM",
                description=(
                    "Frequent stop-outs / stopped winners "
                    f"({diag.excursion.stopped_winners_pct:.1f}%)."
                ),
                metric_value=diag.excursion.stopped_winners_pct,
                threshold=30.0,
            )
        )

    ranging = diag.by_regime.get("RANGING") or diag.by_regime.get("SIDEWAYS")
    if ranging is not None and ranging.trades >= 3 and ranging.total_pnl < 0:
        vulns.append(
            Vulnerability(
                code="REGIME_WHIPSAW",
                severity="MEDIUM",
                description=(
                    f"Negative PnL ({ranging.total_pnl:.2f}) during sideways/ranging regime."
                ),
                metric_value=ranging.total_pnl,
                threshold=0.0,
            )
        )

    if perf.max_drawdown_pct >= gates.max_drawdown_pct:
        vulns.append(
            Vulnerability(
                code="EXCESSIVE_DRAWDOWN",
                severity="HIGH",
                description=(
                    f"Max drawdown {perf.max_drawdown_pct:.2f}% >= "
                    f"{gates.max_drawdown_pct:.1f}%."
                ),
                metric_value=perf.max_drawdown_pct,
                threshold=gates.max_drawdown_pct,
            )
        )

    if wf.windows and wf.profitable_window_pct < gates.min_wf_profitable_pct:
        vulns.append(
            Vulnerability(
                code="LOW_WALKFORWARD_STABILITY",
                severity="MEDIUM",
                description=(
                    f"Profitable WF windows {wf.profitable_window_pct:.1f}% < "
                    f"{gates.min_wf_profitable_pct:.0f}%."
                ),
                metric_value=wf.profitable_window_pct,
                threshold=gates.min_wf_profitable_pct,
            )
        )

    if perf.num_trades < gates.min_oos_trades:
        vulns.append(
            Vulnerability(
                code="INSUFFICIENT_SAMPLE",
                severity="INFO",
                description=(
                    f"OOS trade count ({perf.num_trades}) below "
                    f"{gates.min_oos_trades} statistical gate."
                ),
                metric_value=float(perf.num_trades),
                threshold=float(gates.min_oos_trades),
            )
        )

    return vulns


def _compare_to_baseline(
    candidate: PerformanceReport,
    baseline: EvaluationReport,
) -> tuple[bool, str]:
    base_perf = baseline.performance
    if candidate.num_trades == 0:
        return False, "Candidate produced 0 trades vs baseline."

    # Candidate must improve return AND not worsen drawdown excessively or Sharpe.
    better_ret = candidate.total_return_pct > base_perf.total_return_pct
    better_or_equal_sharpe = candidate.sharpe >= base_perf.sharpe
    acceptable_dd = candidate.max_drawdown_pct <= max(base_perf.max_drawdown_pct * 1.15, 2.0)

    if better_ret and better_or_equal_sharpe and acceptable_dd:
        return True, (
            f"Return improved ({base_perf.total_return_pct:+.2f}% -> "
            f"{candidate.total_return_pct:+.2f}%) and Sharpe ({base_perf.sharpe:.2f} -> "
            f"{candidate.sharpe:.2f})."
        )
    if (
        candidate.max_drawdown_pct < base_perf.max_drawdown_pct * 0.75
        and candidate.total_return_pct >= base_perf.total_return_pct
    ):
        return True, (
            f"Reduced drawdown ({base_perf.max_drawdown_pct:.2f}% -> "
            f"{candidate.max_drawdown_pct:.2f}%) without losing return."
        )
    return False, (
        f"Did not beat baseline (ret {candidate.total_return_pct:+.2f}% vs "
        f"{base_perf.total_return_pct:+.2f}%, Sharpe {candidate.sharpe:.2f} vs "
        f"{base_perf.sharpe:.2f})."
    )


class EvaluationAgent:
    """Evaluates strategies chronologically out-of-sample and logs reproducible experiments."""

    role = AgentRole.EVALUATION

    def evaluate(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        *,
        strategy_name: str,
        strategy_version: str,
        profile: str = "balanced",
        parameters: dict[str, Any] | None = None,
        interval: Interval = Interval.FIFTEEN_MINUTE,
        initial_capital: float = 100_000.0,
        partition: Partition = "validation",
        baseline_report: EvaluationReport | None = None,
        gates: ResearchGates = DEFAULT_RESEARCH_GATES,
        experiment_store: ExperimentStore | None = None,
        memory: MemoryAgent | None = None,
        risk_limits: RiskLimits | None = None,
        sizing_config: SizingConfig | None = None,
        atr_period: int = 14,
        slippage_pct: float = 0.0005,
        cost_model: CostModel | None = None,
        session_config: SessionConfig = NSE_SESSION,
        now: datetime | None = None,
    ) -> EvaluationReport:
        require_permission(self.role, AgentPermission.RUN_EVALUATION)
        ts = now or datetime.now(UTC)
        sliced = _slice_partition(candles_by_symbol, partition)
        if not sliced:
            raise ValueError(f"No candle data available for partition '{partition}'")

        from strategies.registry import get_strategy_spec

        spec = get_strategy_spec(strategy_name, version=strategy_version)
        profile_map: dict[str, dict[str, Any]] = {
            str(k): v for k, v in spec.parameters_by_profile.items()
        }
        eff_params = (
            dict(parameters)
            if parameters is not None
            else dict(profile_map.get(profile, {}))
        )

        def _sf() -> Strategy:
            return build_strategy_from_parameters(strategy_name, eff_params)

        cap_each = initial_capital / len(sliced)
        eff_costs = cost_model if cost_model is not None else CostModel()

        def _rf() -> RiskManager:
            return RiskManager(
                starting_equity=cap_each,
                limits=risk_limits or RiskLimits(),
                sizing=sizing_config or SizingConfig(),
            )

        diag = diagnose_strategy(
            sliced,
            _sf,
            initial_capital=initial_capital,
            interval=interval,
            strategy_name=strategy_name,
            profile=profile,
            partition=partition,
            risk_manager_factory=_rf,
            atr_period=atr_period,
            slippage_pct=slippage_pct,
            cost_model=eff_costs,
            session_config=session_config,
        )

        # Multi-symbol aligned portfolio run & walk-forward aggregation on this partition.
        per_sym_curves: list[tuple[list[datetime], list[float]]] = []
        all_trades = []
        all_windows: list[WindowResult] = []
        for sym_candles in sliced.values():
            eng = BacktestEngine(
                _sf(),
                initial_capital=cap_each,
                slippage_pct=slippage_pct,
                cost_model=eff_costs,
                risk_manager=_rf(),
                atr_period=atr_period,
                fill_mode="next_open",
                session_config=session_config,
            )
            res = eng.run(sym_candles)
            all_trades.extend(res.trades)
            if res.equity_timestamps:
                per_sym_curves.append((res.equity_timestamps, res.equity_curve))
            wf_sym = walk_forward(
                sym_candles,
                _sf,
                n_windows=3,
                initial_capital=cap_each,
                interval=interval,
                cost_model=eff_costs,
                risk_manager_factory=_rf,
                slippage_pct=slippage_pct,
                atr_period=atr_period,
                fill_mode="next_open",
                session_config=session_config,
            )
            all_windows.extend(wf_sym.windows)

        all_trades.sort(key=lambda t: t.exit_time or t.entry_time or ts)
        aligned_ts, combined_eq = align_equity_curves(
            per_sym_curves, [cap_each] * len(per_sym_curves)
        )
        if not combined_eq:
            combined_eq = [initial_capital]
        perf = build_report(
            initial_capital,
            combined_eq,
            [t.pnl for t in all_trades],
            trades=all_trades,
            interval=interval,
            total_bars=len(aligned_ts) if aligned_ts else None,
        )

        win_rets = [w.report.total_return_pct for w in all_windows]
        prof_pct = (
            sum(1 for r in win_rets if r > 0) / len(win_rets) * 100.0 if win_rets else 0.0
        )
        mean_wf = sum(win_rets) / len(win_rets) if win_rets else 0.0
        std_wf = statistics.stdev(win_rets) if len(win_rets) >= 2 else 0.0
        wf_agg = WalkForwardResult(
            windows=all_windows,
            profitable_window_pct=prof_pct,
            mean_return_pct=mean_wf,
            std_return_pct=std_wf,
            worst_window_pct=min(win_rets) if win_rets else 0.0,
            best_window_pct=max(win_rets) if win_rets else 0.0,
            consistency=(mean_wf / std_wf) if std_wf > 0 else 0.0,
        )

        mc = monte_carlo([t.pnl for t in all_trades], initial_capital, n_sims=1000, seed=42)
        gate_decision = evaluate_research_gates(perf, wf_agg, mc, gates=gates)
        vulns = _extract_vulnerabilities(diag, perf, wf_agg, gates)

        beats_base: bool | None = None
        comp_notes = ""
        if baseline_report is not None:
            beats_base, comp_notes = _compare_to_baseline(perf, baseline_report)

        dataset_id = compute_dataset_id(sliced, interval)
        exp_id: str | None = None
        if experiment_store is not None:
            all_ts = [c.start_time for cs in sliced.values() for c in cs]
            period_str = (
                f"{min(all_ts).date().isoformat()}..{max(all_ts).date().isoformat()}"
                if all_ts
                else ""
            )
            exp_rec = ExperimentRecord(
                strategy_name=strategy_name,
                strategy_version=strategy_version,
                profile=profile,
                parameters=eff_params,
                dataset_id=dataset_id,
                symbols=sorted(sliced),
                timeframe=interval.value,
                train_period=period_str if partition == "train" else "chronological_60%",
                validation_period=period_str if partition == "validation" else "chronological_20%",
                test_period=period_str if partition == "holdout" else "reserved",
                partition=partition,
                cost_assumptions={"slippage_pct": slippage_pct, "charges": "CostModel"},
                execution_assumptions={"fill_mode": "next_open", "atr_period": atr_period},
                performance_metrics={
                    "total_return_pct": perf.total_return_pct,
                    "sharpe": perf.sharpe,
                    "profit_factor": perf.profit_factor,
                    "num_trades": perf.num_trades,
                },
                risk_metrics={"max_drawdown_pct": perf.max_drawdown_pct},
                validation_status=gate_decision.status,
                decision_reason=gate_decision.summary,
            )
            experiment_store.record(exp_rec)
            exp_id = exp_rec.experiment_id

        report = EvaluationReport(
            strategy_name=strategy_name,
            strategy_version=strategy_version,
            profile=profile,
            parameters=eff_params,
            interval=interval,
            partition=partition,
            dataset_id=dataset_id,
            experiment_id=exp_id,
            performance=perf,
            walk_forward=wf_agg,
            monte_carlo=mc,
            gate_decision=gate_decision,
            diagnostics=diag,
            vulnerabilities=vulns,
            beats_baseline=beats_base,
            comparison_notes=comp_notes,
        )

        if memory is not None:
            memory.record_decision(
                make_decision(
                    self.role,
                    "evaluate_strategy",
                    (
                        f"Evaluated {strategy_name} v{strategy_version} ({partition}): "
                        f"status={gate_decision.status}, ret={perf.total_return_pct:+.2f}%, "
                        f"trades={perf.num_trades}"
                    ),
                    evidence=report.to_dict(),
                    outcome=gate_decision.status,
                    now=ts,
                )
            )
        return report

    def evaluate_portfolio(
        self,
        candles_by_symbol: dict[str, list[Candle]],
        *,
        strategy_name: str,
        strategy_version: str = "1.0.0",
        profile: str = "balanced",
        parameters: dict[str, Any] | None = None,
        initial_capital: float = 100_000.0,
        partition: Partition = "validation",
        benchmark_candles: list[Candle] | None = None,
        safe_haven_symbol: str | None = None,
        safe_haven_candles: list[Candle] | None = None,
        baseline_report: PortfolioEvaluationReport | None = None,
        gates: ResearchGates = DEFAULT_RESEARCH_GATES,
        experiment_store: ExperimentStore | None = None,
        memory: MemoryAgent | None = None,
        slippage_pct: float = 0.0005,
        cost_model: CostModel | None = None,
        risk_free_rate: float = 0.0,
        now: datetime | None = None,
    ) -> PortfolioEvaluationReport:
        """Chronologically evaluate a multi-asset ``PortfolioStrategy`` out-of-sample."""
        require_permission(self.role, AgentPermission.RUN_EVALUATION)
        ts = now or datetime.now(UTC)

        from strategies.portfolio.registry import get_portfolio_strategy_spec

        spec = get_portfolio_strategy_spec(strategy_name, version=strategy_version)
        profile_map: dict[str, dict[str, Any]] = {
            str(k): v for k, v in spec.parameters_by_profile.items()
        }
        eff_params = (
            dict(parameters)
            if parameters is not None
            else dict(profile_map.get(profile, {}))
        )

        def _pf_factory() -> PortfolioStrategy:
            return build_portfolio_strategy(strategy_name, eff_params)

        timestamps, *_ = _align_multi_asset_bars(
            candles_by_symbol,
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            sanitize_splits=True,
        )
        n_dates = len(timestamps)
        if n_dates < 10:
            raise ValueError(f"Insufficient aligned bars ({n_dates}) for portfolio evaluation")

        embargo = 5 if n_dates >= 60 else (1 if n_dates >= 25 else 0)
        t_end_i = max(1, int(round(n_dates * 0.60))) - 1
        v_start_i = min(n_dates - 2, t_end_i + 1 + embargo)
        v_end_i = max(v_start_i, min(n_dates - 2, int(round(n_dates * 0.80)) - 1))
        h_start_i = min(n_dates - 1, v_end_i + 1 + embargo)

        eval_start: date | None
        eval_end: date | None
        if partition == "train":
            eval_start = None
            eval_end = timestamps[t_end_i].date()
            id_start = timestamps[0].date()
            id_end = eval_end
        elif partition == "validation":
            eval_start = timestamps[v_start_i].date()
            eval_end = timestamps[v_end_i].date()
            id_start, id_end = eval_start, eval_end
        elif partition == "holdout":
            eval_start = timestamps[h_start_i].date()
            eval_end = timestamps[-1].date()
            id_start, id_end = eval_start, eval_end
        else:
            eval_start = None
            eval_end = None
            id_start, id_end = timestamps[0].date(), timestamps[-1].date()

        eff_costs = cost_model if cost_model is not None else CostModel.upstox_delivery()
        engine = PortfolioBacktestEngine(
            _pf_factory(),
            initial_capital=initial_capital,
            cost_model=eff_costs,
            slippage_pct=slippage_pct,
            risk_free_rate=risk_free_rate,
        )
        res: PortfolioBacktestResult = engine.run(
            candles_by_symbol,
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            eval_start_date=eval_start,
            eval_end_date=eval_end,
        )
        wf = portfolio_walk_forward(
            candles_by_symbol,
            _pf_factory,
            n_windows=5,
            initial_capital=initial_capital,
            cost_model=eff_costs,
            slippage_pct=slippage_pct,
            benchmark_candles=benchmark_candles,
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=safe_haven_candles,
            eval_start_date=(
                res.equity_timestamps[0].date() if res.equity_timestamps else eval_start
            ),
            eval_end_date=eval_end,
            risk_free_rate=risk_free_rate,
        )
        mc = monte_carlo(
            [t.pnl for t in res.trades], initial_capital, n_sims=1000, seed=42
        )
        gate_decision = evaluate_research_gates(res.report, wf, mc, gates=gates)

        vulns: list[Vulnerability] = []
        perf = res.report
        if perf.num_trades == 0:
            vulns.append(
                Vulnerability(
                    code="ZERO_SIGNALS",
                    severity="HIGH",
                    description="Portfolio generated zero closed trades on slice.",
                    metric_value=0.0,
                    threshold=1.0,
                )
            )
        else:
            gross_pnl = sum(t.pnl + t.entry_cost + t.exit_cost for t in res.trades)
            if gross_pnl > 0 and perf.total_return_pct <= 0:
                vulns.append(
                    Vulnerability(
                        code="FRICTION_BLEED",
                        severity="HIGH",
                        description=(
                            f"Positive gross PnL (Rs {gross_pnl:,.0f}) eroded by fees/slippage "
                            f"(costs Rs {perf.total_costs:,.0f})."
                        ),
                        metric_value=perf.total_return_pct,
                        threshold=0.0,
                    )
                )
            elif gross_pnl <= 0:
                vulns.append(
                    Vulnerability(
                        code="NEGATIVE_GROSS_EDGE",
                        severity="HIGH",
                        description=f"Negative gross realized PnL (Rs {gross_pnl:,.0f}).",
                        metric_value=gross_pnl,
                        threshold=0.0,
                    )
                )

        if perf.max_drawdown_pct >= gates.max_drawdown_pct:
            vulns.append(
                Vulnerability(
                    code="EXCESSIVE_DRAWDOWN",
                    severity="MEDIUM",
                    description=(
                        f"Max drawdown {perf.max_drawdown_pct:.2f}% >= "
                        f"{gates.max_drawdown_pct:.1f}%."
                    ),
                    metric_value=perf.max_drawdown_pct,
                    threshold=gates.max_drawdown_pct,
                )
            )
        if wf.windows and wf.profitable_window_pct < gates.min_wf_profitable_pct:
            vulns.append(
                Vulnerability(
                    code="LOW_WALKFORWARD_STABILITY",
                    severity="MEDIUM",
                    description=(
                        f"Profitable WF windows {wf.profitable_window_pct:.1f}% < "
                        f"{gates.min_wf_profitable_pct:.0f}%."
                    ),
                    metric_value=wf.profitable_window_pct,
                    threshold=gates.min_wf_profitable_pct,
                )
            )
        if res.benchmark_report is not None and res.alpha_cagr_pct < 0:
            vulns.append(
                Vulnerability(
                    code="BENCHMARK_UNDERPERFORMANCE",
                    severity="MEDIUM",
                    description=(
                        f"CAGR {perf.cagr_pct:.2f}% lagged benchmark "
                        f"{res.benchmark_report.cagr_pct:.2f}%."
                    ),
                    metric_value=res.alpha_cagr_pct,
                    threshold=0.0,
                )
            )
        if perf.num_trades < gates.min_oos_trades:
            vulns.append(
                Vulnerability(
                    code="INSUFFICIENT_SAMPLE",
                    severity="INFO",
                    description=(
                        f"Closed trades ({perf.num_trades}) below "
                        f"{gates.min_oos_trades} statistical gate."
                    ),
                    metric_value=float(perf.num_trades),
                    threshold=float(gates.min_oos_trades),
                )
            )

        beats_base: bool | None = None
        comp_notes = ""
        if baseline_report is not None:
            bp = baseline_report.performance
            if perf.num_trades == 0:
                beats_base, comp_notes = False, "Candidate produced 0 closed trades."
            elif (
                perf.sharpe >= bp.sharpe
                and perf.total_return_pct > bp.total_return_pct
                and perf.max_drawdown_pct <= max(bp.max_drawdown_pct * 1.15, 5.0)
            ):
                beats_base = True
                comp_notes = (
                    f"Return improved ({bp.total_return_pct:+.2f}% -> "
                    f"{perf.total_return_pct:+.2f}%) "
                    f"& Sharpe ({bp.sharpe:.2f} -> {perf.sharpe:.2f})."
                )
            elif perf.max_drawdown_pct < bp.max_drawdown_pct * 0.80 and perf.sharpe >= bp.sharpe:
                beats_base = True
                comp_notes = (
                    f"Reduced drawdown ({bp.max_drawdown_pct:.2f}% -> "
                    f"{perf.max_drawdown_pct:.2f}%) "
                    f"with Sharpe {perf.sharpe:.2f}."
                )
            else:
                beats_base = False
                comp_notes = (
                    f"Did not beat baseline (ret {perf.total_return_pct:+.2f}% vs "
                    f"{bp.total_return_pct:+.2f}%, Sharpe {perf.sharpe:.2f} vs {bp.sharpe:.2f})."
                )

        sliced_for_id = {
            s: [c for c in cs if id_start <= c.start_time.date() <= id_end]
            for s, cs in candles_by_symbol.items()
        }
        dataset_id = compute_dataset_id(sliced_for_id, Interval.ONE_DAY)

        exp_id: str | None = None
        if experiment_store is not None:
            period_str = f"{id_start.isoformat()}..{id_end.isoformat()}"
            exp_rec = ExperimentRecord(
                strategy_name=strategy_name,
                strategy_version=strategy_version,
                profile=profile,
                parameters=eff_params,
                dataset_id=dataset_id,
                symbols=sorted(candles_by_symbol),
                timeframe=Interval.ONE_DAY.value,
                train_period=period_str if partition == "train" else "chronological_60%",
                validation_period=period_str if partition == "validation" else "chronological_20%",
                test_period=period_str if partition == "holdout" else "reserved",
                partition=partition,
                cost_assumptions={
                    "slippage_pct": slippage_pct,
                    "charges": eff_costs.schedule_name,
                },
                execution_assumptions={
                    "fill_mode": "next_open",
                    "shared_capital": True,
                    "safe_haven": safe_haven_symbol,
                },
                performance_metrics={
                    "total_return_pct": _json_safe_float(perf.total_return_pct),
                    "cagr_pct": _json_safe_float(perf.cagr_pct),
                    "sharpe": _json_safe_float(perf.sharpe),
                    "profit_factor": _json_safe_float(perf.profit_factor),
                    "num_trades": perf.num_trades,
                    "alpha_cagr_pct": _json_safe_float(res.alpha_cagr_pct),
                },
                risk_metrics={"max_drawdown_pct": perf.max_drawdown_pct},
                validation_status=gate_decision.status,
                decision_reason=gate_decision.summary,
            )
            experiment_store.record(exp_rec)
            exp_id = exp_rec.experiment_id

        regime_counts: dict[str, int] = {}
        for _, reg in res.regime_history:
            regime_counts[reg] = regime_counts.get(reg, 0) + 1

        report = PortfolioEvaluationReport(
            strategy_name=strategy_name,
            strategy_version=strategy_version,
            profile=profile,
            parameters=eff_params,
            partition=partition,
            dataset_id=dataset_id,
            experiment_id=exp_id,
            performance=perf,
            benchmark_performance=res.benchmark_report,
            alpha_cagr_pct=res.alpha_cagr_pct,
            excess_sharpe=res.excess_sharpe,
            max_dd_reduction_pct=res.max_dd_reduction_pct,
            walk_forward=wf,
            monte_carlo=mc,
            gate_decision=gate_decision,
            vulnerabilities=vulns,
            regime_summary=regime_counts,
            beats_baseline=beats_base,
            comparison_notes=comp_notes,
        )

        if memory is not None:
            memory.record_decision(
                make_decision(
                    self.role,
                    "evaluate_portfolio_strategy",
                    (
                        f"Evaluated {strategy_name} v{strategy_version} ({partition}): "
                        f"status={gate_decision.status}, ret={perf.total_return_pct:+.2f}%, "
                        f"Sh={perf.sharpe:.2f}, DD={perf.max_drawdown_pct:.2f}%, "
                        f"trades={perf.num_trades}"
                    ),
                    evidence=report.to_dict(),
                    outcome=gate_decision.status,
                    now=ts,
                )
            )
        return report
