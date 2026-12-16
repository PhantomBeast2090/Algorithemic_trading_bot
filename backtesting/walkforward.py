"""Walk-forward (rolling out-of-sample) analysis and chronological splits.

Provides:
- ``walk_forward``: slices candle history on trading-session boundaries into
  consecutive out-of-sample windows, running a fresh strategy (and risk
  manager) per window with matching ``atr_period``, ``fill_mode``, and
  ``session_config`` so state never leaks across windows.
- ``chronological_split``: partitions candles cleanly on session boundaries into
  ``train``, ``validation``, and ``holdout`` sets with an optional embargo gap.
- ``rolling_walk_forward``: explicit rolling train/test OOS evaluation with
  embargo sessions between train and test slices.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.engine import BacktestEngine, FillMode
from backtesting.metrics import PerformanceReport
from backtesting.session import NSE_SESSION, SessionConfig, session_date
from risk.manager import RiskManager
from strategies.base import Strategy


@dataclass(slots=True)
class WindowResult:
    index: int
    start: str
    end: str
    num_candles: int
    report: PerformanceReport
    train_start: str | None = None
    train_end: str | None = None


@dataclass(slots=True)
class WalkForwardResult:
    windows: list[WindowResult]
    profitable_window_pct: float
    mean_return_pct: float
    std_return_pct: float
    worst_window_pct: float
    best_window_pct: float
    consistency: float  # mean/std of window returns — higher is steadier

    def as_text(self) -> str:
        lines = [
            f"Windows              : {len(self.windows)}",
            f"Profitable windows   : {self.profitable_window_pct:.1f}%",
            f"Mean window return   : {self.mean_return_pct:.2f}%",
            f"Std window return    : {self.std_return_pct:.2f}%",
            f"Best / worst window  : {self.best_window_pct:.2f}% / {self.worst_window_pct:.2f}%",
            f"Consistency (mean/std): {self.consistency:.2f}",
        ]
        return "\n".join(lines)


@dataclass(slots=True)
class ChronologicalSplit:
    train: list[Candle]
    validation: list[Candle]
    holdout: list[Candle]
    embargo_bars: int = 0


def _group_by_session(
    candles: list[Candle], session_config: SessionConfig | None
) -> list[list[Candle]]:
    if not candles:
        return []
    groups: list[list[Candle]] = []
    cur_date: date | None = None
    cur_group: list[Candle] = []
    for candle in candles:
        cdate = (
            session_date(candle.start_time, session_config)
            if session_config is not None
            else candle.start_time.date()
        )
        if cur_date is None or cdate != cur_date:
            if cur_group:
                groups.append(cur_group)
            cur_date = cdate
            cur_group = [candle]
        else:
            cur_group.append(candle)
    if cur_group:
        groups.append(cur_group)
    return groups


def _split(
    candles: list[Candle],
    n_windows: int,
    *,
    split_by_session: bool = True,
    session_config: SessionConfig | None = NSE_SESSION,
) -> list[list[Candle]]:
    if n_windows <= 1 or len(candles) < n_windows:
        return [candles] if candles else []

    if split_by_session:
        sessions = _group_by_session(candles, session_config)
        if len(sessions) >= n_windows:
            size = len(sessions) // n_windows
            windows: list[list[Candle]] = []
            for i in range(n_windows):
                start = i * size
                end = len(sessions) if i == n_windows - 1 else (i + 1) * size
                chunk = [c for sess in sessions[start:end] for c in sess]
                if chunk:
                    windows.append(chunk)
            return windows

    size = len(candles) // n_windows
    windows = []
    for i in range(n_windows):
        start = i * size
        end = len(candles) if i == n_windows - 1 else (i + 1) * size
        chunk = candles[start:end]
        if chunk:
            windows.append(chunk)
    return windows


def chronological_split(
    candles: list[Candle],
    *,
    train_frac: float = 0.6,
    val_frac: float = 0.2,
    holdout_frac: float = 0.2,
    embargo_bars: int = 0,
    session_config: SessionConfig | None = NSE_SESSION,
) -> ChronologicalSplit:
    """Split candles chronologically on session boundaries with an optional embargo."""
    if not candles:
        return ChronologicalSplit([], [], [], embargo_bars=embargo_bars)
    if abs((train_frac + val_frac + holdout_frac) - 1.0) > 1e-6:
        raise ValueError("train_frac + val_frac + holdout_frac must equal 1.0")
    if embargo_bars < 0:
        raise ValueError("embargo_bars must be >= 0")

    sessions = _group_by_session(candles, session_config)
    n_sess = len(sessions)
    if n_sess >= 3:
        t_end = max(1, int(round(n_sess * train_frac)))
        v_end = max(t_end + 1, int(round(n_sess * (train_frac + val_frac))))
        v_end = min(v_end, n_sess - 1)
        train = [c for s in sessions[:t_end] for c in s]
        val_raw = [c for s in sessions[t_end:v_end] for c in s]
        hold_raw = [c for s in sessions[v_end:] for c in s]
    else:
        n = len(candles)
        t_end = int(n * train_frac)
        v_end = int(n * (train_frac + val_frac))
        train = candles[:t_end]
        val_raw = candles[t_end:v_end]
        hold_raw = candles[v_end:]

    validation = val_raw[embargo_bars:] if embargo_bars > 0 else val_raw
    holdout = hold_raw[embargo_bars:] if embargo_bars > 0 else hold_raw
    return ChronologicalSplit(
        train=train,
        validation=validation,
        holdout=holdout,
        embargo_bars=embargo_bars,
    )


def walk_forward(
    candles: list[Candle],
    strategy_factory: Callable[[], Strategy],
    *,
    n_windows: int = 5,
    initial_capital: float = 100_000.0,
    interval: Interval = Interval.ONE_MINUTE,
    cost_model: CostModel | None = None,
    risk_manager_factory: Callable[[], RiskManager] | None = None,
    slippage_pct: float = 0.0005,
    atr_period: int = 14,
    trailing_stop: bool = False,
    fill_mode: FillMode = "next_open",
    intraday_square_off: bool | None = None,
    session_config: SessionConfig | None = NSE_SESSION,
    risk_free_rate: float = 0.0,
    split_by_session: bool = True,
) -> WalkForwardResult:
    """Run the strategy on each consecutive OOS window and summarize stability.

    A fresh strategy instance (and risk manager, if provided) is created per
    window so state never leaks across windows.
    """
    _ = interval  # retained in signature for backward compatibility; engine uses candle.interval
    windows = _split(
        candles,
        n_windows,
        split_by_session=split_by_session,
        session_config=session_config,
    )
    results: list[WindowResult] = []
    returns: list[float] = []

    for i, chunk in enumerate(windows):
        engine = BacktestEngine(
            strategy_factory(),
            initial_capital=initial_capital,
            slippage_pct=slippage_pct,
            cost_model=cost_model,
            risk_manager=risk_manager_factory() if risk_manager_factory else None,
            atr_period=atr_period,
            trailing_stop=trailing_stop,
            fill_mode=fill_mode,
            intraday_square_off=intraday_square_off,
            session_config=session_config,
            risk_free_rate=risk_free_rate,
        )
        result = engine.run(chunk)
        results.append(
            WindowResult(
                index=i,
                start=chunk[0].start_time.isoformat(),
                end=chunk[-1].start_time.isoformat(),
                num_candles=len(chunk),
                report=result.report,
            )
        )
        returns.append(result.report.total_return_pct)

    return _summarize(results, returns)


def rolling_walk_forward(
    candles: list[Candle],
    strategy_factory: Callable[[], Strategy],
    *,
    train_sessions: int = 10,
    test_sessions: int = 5,
    step_sessions: int = 5,
    embargo_sessions: int = 1,
    initial_capital: float = 100_000.0,
    cost_model: CostModel | None = None,
    risk_manager_factory: Callable[[], RiskManager] | None = None,
    slippage_pct: float = 0.0005,
    atr_period: int = 14,
    trailing_stop: bool = False,
    fill_mode: FillMode = "next_open",
    intraday_square_off: bool | None = None,
    session_config: SessionConfig | None = NSE_SESSION,
    risk_free_rate: float = 0.0,
) -> WalkForwardResult:
    """Evaluate rolling train/embargo/OOS-test windows on session boundaries."""
    sessions = _group_by_session(candles, session_config)
    results: list[WindowResult] = []
    returns: list[float] = []

    idx = 0
    window_num = 0
    while idx + train_sessions + embargo_sessions + test_sessions <= len(sessions):
        train_slice = sessions[idx : idx + train_sessions]
        test_start = idx + train_sessions + embargo_sessions
        test_slice = sessions[test_start : test_start + test_sessions]
        train_candles = [c for s in train_slice for c in s]
        test_candles = [c for s in test_slice for c in s]
        if test_candles:
            engine = BacktestEngine(
                strategy_factory(),
                initial_capital=initial_capital,
                slippage_pct=slippage_pct,
                cost_model=cost_model,
                risk_manager=risk_manager_factory() if risk_manager_factory else None,
                atr_period=atr_period,
                trailing_stop=trailing_stop,
                fill_mode=fill_mode,
                intraday_square_off=intraday_square_off,
                session_config=session_config,
                risk_free_rate=risk_free_rate,
            )
            result = engine.run(test_candles)
            results.append(
                WindowResult(
                    index=window_num,
                    start=test_candles[0].start_time.isoformat(),
                    end=test_candles[-1].start_time.isoformat(),
                    num_candles=len(test_candles),
                    report=result.report,
                    train_start=train_candles[0].start_time.isoformat() if train_candles else None,
                    train_end=train_candles[-1].start_time.isoformat() if train_candles else None,
                )
            )
            returns.append(result.report.total_return_pct)
            window_num += 1
        idx += max(1, step_sessions)

    return _summarize(results, returns)


def _summarize(results: list[WindowResult], returns: list[float]) -> WalkForwardResult:
    if not returns:
        return WalkForwardResult([], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    n = len(returns)
    profitable = sum(1 for r in returns if r > 0)
    mean = sum(returns) / n
    if n > 1:
        var = sum((r - mean) ** 2 for r in returns) / (n - 1)
        std = var ** 0.5
    else:
        std = 0.0
    consistency = (mean / std) if std > 0 else 0.0
    return WalkForwardResult(
        windows=results,
        profitable_window_pct=profitable / n * 100.0,
        mean_return_pct=mean,
        std_return_pct=std,
        worst_window_pct=min(returns),
        best_window_pct=max(returns),
        consistency=consistency,
    )
