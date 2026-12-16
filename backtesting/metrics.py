"""Performance metrics for a completed backtest.

Computes standard risk-adjusted and trade-quality metrics from an equity curve
and realized trade records.

Conventions & definitions:
- ``profit_factor``: ``gross_profit / gross_loss`` when ``gross_loss > 0``,
  ``math.inf`` when ``gross_profit > 0`` and ``gross_loss == 0``, else ``0.0``.
- ``sharpe``: annualized excess return mean / sample std (ddof=1), using
  ``risk_free_rate`` converted to per-bar rate.
- ``sortino``: annualized excess return mean / target semi-deviation across
  ALL ``N`` return observations (``sqrt(mean(min(0, r - rf_per)^2))``).
- ``avg_holding_bars``: uses exact ``Trade.holding_bars`` when recorded,
  avoiding overnight/weekend wall-clock inflation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from backend.marketdata.models import Interval

if TYPE_CHECKING:
    from backtesting.engine import Trade

# NSE regular session is 6h15m = 375 one-minute bars per trading day, 252
# trading days per year.
_NSE_BARS_PER_DAY = 375
_TRADING_DAYS = 252

_PERIODS_PER_YEAR: dict[Interval, float] = {
    Interval.ONE_MINUTE: _TRADING_DAYS * _NSE_BARS_PER_DAY,
    Interval.FIVE_MINUTE: _TRADING_DAYS * (_NSE_BARS_PER_DAY / 5),
    Interval.FIFTEEN_MINUTE: _TRADING_DAYS * (_NSE_BARS_PER_DAY / 15),
    Interval.ONE_DAY: float(_TRADING_DAYS),
}


def periods_per_year_for(interval: Interval) -> float:
    """Annualization factor (bars per year) for a candle interval."""
    return _PERIODS_PER_YEAR.get(interval, float(_TRADING_DAYS))


def _json_safe_float(value: float) -> float | str | None:
    if math.isnan(value):
        return None
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    return value


def _fmt_ratio(value: float) -> str:
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if math.isnan(value):
        return "nan"
    return f"{value:.2f}"


@dataclass(slots=True)
class PerformanceReport:
    initial_capital: float
    final_equity: float
    total_return_pct: float
    num_trades: int
    win_rate: float
    profit_factor: float
    avg_win: float
    avg_loss: float
    expectancy: float
    max_drawdown_pct: float
    sharpe: float
    sortino: float
    cagr_pct: float = 0.0
    calmar: float = 0.0
    recovery_factor: float = 0.0
    max_dd_duration: int = 0  # in bars (equity-curve steps)
    avg_holding_bars: float = 0.0  # avg trade duration, in candle bars
    annualized_return_pct: float = 0.0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    total_costs: float = 0.0
    payoff_ratio: float = 0.0
    avg_holding_minutes: float = 0.0
    turnover: float = 0.0
    exposure_pct: float = 0.0
    max_consecutive_wins: int = 0
    max_consecutive_losses: int = 0
    risk_free_rate: float = 0.0
    return_frequency: str = "1d"

    def as_text(self) -> str:
        return (
            f"Initial capital : {self.initial_capital:,.2f}\n"
            f"Final equity    : {self.final_equity:,.2f}\n"
            f"Total return    : {self.total_return_pct:.2f}%\n"
            f"Annualized ret  : {self.annualized_return_pct:.2f}%\n"
            f"CAGR            : {self.cagr_pct:.2f}%\n"
            f"Trades          : {self.num_trades}\n"
            f"Win rate        : {self.win_rate:.2f}%\n"
            f"Profit factor   : {_fmt_ratio(self.profit_factor)}\n"
            f"Payoff ratio    : {_fmt_ratio(self.payoff_ratio)}\n"
            f"Avg win / loss  : {self.avg_win:,.2f} / {self.avg_loss:,.2f}\n"
            f"Gross P / L     : {self.gross_profit:,.2f} / {self.gross_loss:,.2f}\n"
            f"Total costs     : {self.total_costs:,.2f}\n"
            f"Expectancy      : {self.expectancy:,.2f}\n"
            f"Max drawdown    : {self.max_drawdown_pct:.2f}%\n"
            f"Max DD duration : {self.max_dd_duration} bars\n"
            f"Avg holding     : {self.avg_holding_bars:.1f} bars "
            f"({self.avg_holding_minutes:.1f} min)\n"
            f"Turnover        : {self.turnover:.2f}x\n"
            f"Exposure        : {self.exposure_pct:.2f}%\n"
            f"Win/Loss streak : {self.max_consecutive_wins} / {self.max_consecutive_losses}\n"
            f"Sharpe (rf={self.risk_free_rate:.1%}) : {_fmt_ratio(self.sharpe)}\n"
            f"Sortino         : {_fmt_ratio(self.sortino)}\n"
            f"Calmar          : {_fmt_ratio(self.calmar)}\n"
            f"Recovery factor : {_fmt_ratio(self.recovery_factor)}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "initial_capital": _json_safe_float(self.initial_capital),
            "final_equity": _json_safe_float(self.final_equity),
            "total_return_pct": _json_safe_float(self.total_return_pct),
            "annualized_return_pct": _json_safe_float(self.annualized_return_pct),
            "cagr_pct": _json_safe_float(self.cagr_pct),
            "num_trades": self.num_trades,
            "win_rate": _json_safe_float(self.win_rate),
            "profit_factor": _json_safe_float(self.profit_factor),
            "payoff_ratio": _json_safe_float(self.payoff_ratio),
            "avg_win": _json_safe_float(self.avg_win),
            "avg_loss": _json_safe_float(self.avg_loss),
            "gross_profit": _json_safe_float(self.gross_profit),
            "gross_loss": _json_safe_float(self.gross_loss),
            "total_costs": _json_safe_float(self.total_costs),
            "expectancy": _json_safe_float(self.expectancy),
            "max_drawdown_pct": _json_safe_float(self.max_drawdown_pct),
            "max_dd_duration": self.max_dd_duration,
            "avg_holding_bars": _json_safe_float(self.avg_holding_bars),
            "avg_holding_minutes": _json_safe_float(self.avg_holding_minutes),
            "turnover": _json_safe_float(self.turnover),
            "exposure_pct": _json_safe_float(self.exposure_pct),
            "max_consecutive_wins": self.max_consecutive_wins,
            "max_consecutive_losses": self.max_consecutive_losses,
            "sharpe": _json_safe_float(self.sharpe),
            "sortino": _json_safe_float(self.sortino),
            "calmar": _json_safe_float(self.calmar),
            "recovery_factor": _json_safe_float(self.recovery_factor),
            "risk_free_rate": _json_safe_float(self.risk_free_rate),
            "return_frequency": self.return_frequency,
        }


def _max_drawdown_pct(equity_curve: list[float]) -> float:
    peak = -math.inf
    max_dd = 0.0
    for value in equity_curve:
        peak = max(peak, value)
        if peak > 0:
            dd = (peak - value) / peak
            max_dd = max(max_dd, dd)
    return max_dd * 100.0


def _max_drawdown_duration(equity_curve: list[float]) -> int:
    """Longest run (in bars) the curve spent below a prior peak before recovering."""
    peak = -math.inf
    longest = 0
    current = 0
    for value in equity_curve:
        if value >= peak:
            peak = value
            current = 0
        else:
            current += 1
            longest = max(longest, current)
    return longest


def _returns(equity_curve: list[float]) -> list[float]:
    rets: list[float] = []
    for prev, cur in zip(equity_curve, equity_curve[1:], strict=False):
        if prev != 0:
            rets.append((cur - prev) / prev)
    return rets


def _per_period_rf(risk_free_rate: float, periods_per_year: float) -> float:
    if risk_free_rate == 0.0 or periods_per_year <= 0:
        return 0.0
    return float((1.0 + risk_free_rate) ** (1.0 / periods_per_year) - 1.0)


def _sharpe(
    returns: list[float], periods_per_year: float, risk_free_rate: float = 0.0
) -> float:
    if len(returns) < 2:
        return 0.0
    rf_per = _per_period_rf(risk_free_rate, periods_per_year)
    excess = [r - rf_per for r in returns]
    mean = sum(excess) / len(excess)
    variance = sum((r - mean) ** 2 for r in excess) / (len(excess) - 1)
    std = math.sqrt(variance)
    if std == 0:
        return 0.0
    return float((mean / std) * math.sqrt(periods_per_year))


def _sortino(
    returns: list[float], periods_per_year: float, risk_free_rate: float = 0.0
) -> float:
    if len(returns) < 2:
        return 0.0
    rf_per = _per_period_rf(risk_free_rate, periods_per_year)
    excess = [r - rf_per for r in returns]
    mean = sum(excess) / len(excess)
    # Full-N target semi-deviation below the per-period risk-free target.
    downside_sq = sum(min(0.0, r) ** 2 for r in excess)
    dstd = math.sqrt(downside_sq / len(excess))
    if dstd == 0:
        return math.inf if mean > 0 else 0.0
    return float((mean / dstd) * math.sqrt(periods_per_year))


def _cagr_pct(
    initial_capital: float,
    final_equity: float,
    n_return_periods: int,
    periods_per_year: float,
) -> float:
    if initial_capital <= 0 or n_return_periods <= 0 or periods_per_year <= 0:
        return 0.0
    if final_equity <= 0:
        return -100.0
    years = n_return_periods / periods_per_year
    if years <= 0:
        return 0.0
    ratio = final_equity / initial_capital
    return float((ratio ** (1.0 / years) - 1.0) * 100.0)


def _avg_holding(trades: list[Trade] | None, bar_seconds: float) -> tuple[float, float]:
    if not trades:
        return 0.0, 0.0
    minutes_list: list[float] = []
    for t in trades:
        if t.entry_time is not None and t.exit_time is not None:
            seconds = max(0.0, (t.exit_time - t.entry_time).total_seconds())
            minutes_list.append(seconds / 60.0)
    avg_minutes = sum(minutes_list) / len(minutes_list) if minutes_list else 0.0

    if any(t.holding_bars > 0 for t in trades):
        avg_bars = sum(t.holding_bars for t in trades) / len(trades)
        return avg_bars, avg_minutes

    if bar_seconds > 0 and minutes_list:
        avg_bars = sum((m * 60.0) / bar_seconds for m in minutes_list) / len(minutes_list)
        return avg_bars, avg_minutes
    return 0.0, avg_minutes


def _streaks(trade_pnls: list[float]) -> tuple[int, int]:
    max_wins = 0
    max_losses = 0
    cur_wins = 0
    cur_losses = 0
    for pnl in trade_pnls:
        if pnl > 0:
            cur_wins += 1
            cur_losses = 0
            max_wins = max(max_wins, cur_wins)
        elif pnl < 0:
            cur_losses += 1
            cur_wins = 0
            max_losses = max(max_losses, cur_losses)
        else:
            cur_wins = 0
            cur_losses = 0
    return max_wins, max_losses


def build_report(
    initial_capital: float,
    equity_curve: list[float],
    trade_pnls: list[float],
    *,
    periods_per_year: float = float(_TRADING_DAYS),
    trades: list[Trade] | None = None,
    interval: Interval | None = None,
    risk_free_rate: float = 0.0,
    total_bars: int | None = None,
    bars_in_market: int | None = None,
) -> PerformanceReport:
    """Build a full performance report.

    ``periods_per_year`` (or ``interval``, which derives it) sets the Sharpe/
    Sortino/CAGR annualization. ``trades`` (with entry/exit times and bar counts)
    enables turnover, cost, and holding-duration metrics.
    """
    if interval is not None:
        periods_per_year = periods_per_year_for(interval)
    bar_seconds = float(interval.seconds) if interval is not None else 0.0
    freq_label = interval.value if interval is not None else f"{periods_per_year:.0f}/yr"

    final_equity = equity_curve[-1] if equity_curve else initial_capital
    total_return = (
        (final_equity - initial_capital) / initial_capital * 100.0
        if initial_capital
        else 0.0
    )
    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    win_rate = (len(wins) / len(trade_pnls) * 100.0) if trade_pnls else 0.0
    if gross_loss > 0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0:
        profit_factor = math.inf
    else:
        profit_factor = 0.0

    avg_win = (gross_profit / len(wins)) if wins else 0.0
    avg_loss = (-gross_loss / len(losses)) if losses else 0.0
    if avg_loss < 0:
        payoff_ratio = avg_win / abs(avg_loss)
    elif avg_win > 0:
        payoff_ratio = math.inf
    else:
        payoff_ratio = 0.0

    expectancy = (sum(trade_pnls) / len(trade_pnls)) if trade_pnls else 0.0

    returns = _returns(equity_curve)
    annualized_return_pct = (
        (sum(returns) / len(returns)) * periods_per_year * 100.0 if returns else 0.0
    )
    max_dd = _max_drawdown_pct(equity_curve)
    net_profit = final_equity - initial_capital
    cagr = _cagr_pct(initial_capital, final_equity, len(returns), periods_per_year)
    max_dd_frac = max_dd / 100.0
    calmar = (cagr / max_dd) if max_dd > 0 else 0.0
    recovery = (net_profit / (max_dd_frac * initial_capital)) if max_dd_frac > 0 else 0.0

    avg_bars, avg_minutes = _avg_holding(trades, bar_seconds)
    max_wins, max_losses = _streaks(trade_pnls)
    total_costs = sum(t.entry_cost + t.exit_cost for t in trades) if trades else 0.0
    if trades and initial_capital > 0:
        traded_notional = sum(
            (t.entry_price + t.exit_price) * t.quantity for t in trades
        )
        turnover = traded_notional / initial_capital
    else:
        turnover = 0.0

    n_bars = total_bars if total_bars is not None else len(returns)
    if bars_in_market is not None and n_bars > 0:
        exposure_pct = (bars_in_market / n_bars) * 100.0
    else:
        exposure_pct = 0.0

    return PerformanceReport(
        initial_capital=initial_capital,
        final_equity=final_equity,
        total_return_pct=total_return,
        num_trades=len(trade_pnls),
        win_rate=win_rate,
        profit_factor=profit_factor,
        avg_win=avg_win,
        avg_loss=avg_loss,
        expectancy=expectancy,
        max_drawdown_pct=max_dd,
        sharpe=_sharpe(returns, periods_per_year, risk_free_rate=risk_free_rate),
        sortino=_sortino(returns, periods_per_year, risk_free_rate=risk_free_rate),
        cagr_pct=cagr,
        calmar=calmar,
        recovery_factor=recovery,
        max_dd_duration=_max_drawdown_duration(equity_curve),
        avg_holding_bars=avg_bars,
        annualized_return_pct=annualized_return_pct,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        total_costs=total_costs,
        payoff_ratio=payoff_ratio,
        avg_holding_minutes=avg_minutes,
        turnover=turnover,
        exposure_pct=exposure_pct,
        max_consecutive_wins=max_wins,
        max_consecutive_losses=max_losses,
        risk_free_rate=risk_free_rate,
        return_frequency=freq_label,
    )
