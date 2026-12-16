"""Pairs trading backtest engine (dual-leg timestamp-aligned execution).

Aligns two symbol candle streams on exact timestamp intersection, applies
``next_open`` (default) or ``same_close`` fills with realistic ``CostModel``
and slippage on both legs, enforces cash capital limits (no hidden leverage),
and emits a standard ``BacktestResult`` compatible with ``monte_carlo``,
``evaluate_research_gates``, and ``ExperimentStore``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.engine import BacktestResult, DataQualityStats, FillMode, Trade
from backtesting.metrics import build_report
from backtesting.session import NSE_SESSION, SessionConfig, is_in_session, session_date
from strategies.pairs_trading import PairSignalType, PairsTradingStrategy


@dataclass(slots=True)
class _OpenPairPos:
    side: int  # +1 long spread (+A, -B), -1 short spread (-A, +B)
    qty_a: int
    qty_b: int
    entry_a: float
    entry_b: float
    entry_cost: float
    entry_bar_index: int
    entry_time: datetime
    long_only: bool


def _valid_pair_candles(
    candles: list[Candle], session_config: SessionConfig | None
) -> dict[datetime, Candle]:
    out: dict[datetime, Candle] = {}
    for c in candles:
        prices = (c.open, c.high, c.low, c.close)
        if any(not math.isfinite(p) or p <= 0 for p in prices):
            continue
        if c.high < c.low or c.high < max(c.open, c.close) or c.low > min(c.open, c.close):
            continue
        if session_config is not None and not is_in_session(
            c.start_time,
            session_config,
            is_daily=(c.interval is Interval.ONE_DAY),
        ):
            continue
        out[c.start_time] = c
    return out


class PairBacktestEngine:
    """Backtester for ``PairsTradingStrategy`` with dual-leg cost & cash accounting."""

    def __init__(
        self,
        strategy: PairsTradingStrategy,
        initial_capital: float,
        *,
        slippage_pct: float = 0.0005,
        cost_model: CostModel | None = None,
        fill_mode: FillMode = "next_open",
        intraday_square_off: bool | None = None,
        session_config: SessionConfig | None = NSE_SESSION,
        risk_free_rate: float = 0.0,
        long_only: bool = False,
    ) -> None:
        self._strategy = strategy
        self._initial_capital = initial_capital
        self._slippage_pct = slippage_pct
        self._costs = cost_model or CostModel()
        self._fill_mode: FillMode = fill_mode
        self._intraday_square_off = intraday_square_off
        self._session_config = session_config
        self._risk_free_rate = risk_free_rate
        self._long_only = long_only

    def run(
        self, candles_a: list[Candle], candles_b: list[Candle]
    ) -> BacktestResult:
        self._strategy.reset()
        map_a = _valid_pair_candles(candles_a, self._session_config)
        map_b = _valid_pair_candles(candles_b, self._session_config)
        common_ts = sorted(set(map_a) & set(map_b))

        dq = DataQualityStats(
            input_candles=min(len(candles_a), len(candles_b)),
            valid_candles=len(common_ts),
        )
        if not common_ts:
            rep = build_report(self._initial_capital, [self._initial_capital], [])
            return BacktestResult(report=rep, trades=[], equity_curve=[self._initial_capital])

        pair_label = f"{candles_a[0].instrument_token}/{candles_b[0].instrument_token}"
        interval = map_a[common_ts[0]].interval
        is_intraday_so = (
            self._intraday_square_off
            if self._intraday_square_off is not None
            else interval is not Interval.ONE_DAY
        )

        equity = self._initial_capital
        equity_curve: list[float] = [equity]
        equity_timestamps: list[datetime] = []
        trades: list[Trade] = []
        realized_pnls: list[float] = []
        open_pos: _OpenPairPos | None = None
        pending: tuple[PairSignalType, float] | None = None
        bars_in_market = 0

        def _mtm(pos: _OpenPairPos, px_a: float, px_b: float) -> float:
            if pos.long_only:
                return (px_a - pos.entry_a) * pos.qty_a - pos.entry_cost
            if pos.side == 1:
                leg_a = (px_a - pos.entry_a) * pos.qty_a
                leg_b = (pos.entry_b - px_b) * pos.qty_b
            else:
                leg_a = (pos.entry_a - px_a) * pos.qty_a
                leg_b = (px_b - pos.entry_b) * pos.qty_b
            return leg_a + leg_b - pos.entry_cost

        def _open_legs(
            sig_type: PairSignalType,
            beta: float,
            raw_a: float,
            raw_b: float,
            bar_idx: int,
            ts: datetime,
        ) -> _OpenPairPos | None:
            side = 1 if sig_type is PairSignalType.ENTER_LONG_SPREAD else -1
            if side == -1 and self._long_only:
                return None

            fill_a = (
                raw_a * (1.0 + self._slippage_pct)
                if side == 1
                else raw_a * (1.0 - self._slippage_pct)
            )
            if self._long_only:
                qty_a = int(equity // fill_a) if fill_a > 0 else 0
                if qty_a <= 0:
                    return None
                c_a = self._costs.charges(price=fill_a, quantity=qty_a, is_buy=True)
                while qty_a > 0 and qty_a * fill_a + c_a > equity:
                    qty_a -= 1
                    c_a = self._costs.charges(price=fill_a, quantity=qty_a, is_buy=True)
                if qty_a <= 0:
                    return None
                return _OpenPairPos(1, qty_a, 0, fill_a, raw_b, c_a, bar_idx, ts, True)

            # Dollar-neutral gross notional split <= equity (50% A + 50% scaled by beta).
            fill_b = (
                raw_b * (1.0 - self._slippage_pct)
                if side == 1
                else raw_b * (1.0 + self._slippage_pct)
            )
            budget = equity * 0.95
            weight_b = max(0.25, min(2.0, abs(beta)))
            notional_a = budget / (1.0 + weight_b)
            notional_b = budget - notional_a
            qty_a = int(notional_a // fill_a) if fill_a > 0 else 0
            qty_b = int(notional_b // fill_b) if fill_b > 0 else 0
            if qty_a <= 0 or qty_b <= 0:
                return None
            cost_a = self._costs.charges(price=fill_a, quantity=qty_a, is_buy=(side == 1))
            cost_b = self._costs.charges(price=fill_b, quantity=qty_b, is_buy=(side == -1))
            return _OpenPairPos(
                side, qty_a, qty_b, fill_a, fill_b, cost_a + cost_b, bar_idx, ts, False
            )

        def _close_legs(
            pos: _OpenPairPos,
            raw_a: float,
            raw_b: float,
            bar_idx: int,
            ts: datetime,
            reason: str,
        ) -> None:
            nonlocal equity, open_pos
            if pos.long_only:
                exit_a = raw_a * (1.0 - self._slippage_pct)
                exit_cost = self._costs.charges(price=exit_a, quantity=pos.qty_a, is_buy=False)
                pnl = (exit_a - pos.entry_a) * pos.qty_a - pos.entry_cost - exit_cost
                exit_b_rep = raw_b
            else:
                exit_a = (
                    raw_a * (1.0 - self._slippage_pct)
                    if pos.side == 1
                    else raw_a * (1.0 + self._slippage_pct)
                )
                exit_b = (
                    raw_b * (1.0 + self._slippage_pct)
                    if pos.side == 1
                    else raw_b * (1.0 - self._slippage_pct)
                )
                cost_a = self._costs.charges(
                    price=exit_a, quantity=pos.qty_a, is_buy=(pos.side == -1)
                )
                cost_b = self._costs.charges(
                    price=exit_b, quantity=pos.qty_b, is_buy=(pos.side == 1)
                )
                exit_cost = cost_a + cost_b
                if pos.side == 1:
                    gross = (
                        (exit_a - pos.entry_a) * pos.qty_a
                        + (pos.entry_b - exit_b) * pos.qty_b
                    )
                else:
                    gross = (
                        (pos.entry_a - exit_a) * pos.qty_a
                        + (exit_b - pos.entry_b) * pos.qty_b
                    )
                pnl = gross - pos.entry_cost - exit_cost
                exit_b_rep = exit_b

            equity += pnl
            trades.append(
                Trade(
                    instrument_token=pair_label,
                    entry_price=pos.entry_a,
                    exit_price=exit_a if pos.long_only else exit_a + 0.0 * exit_b_rep,
                    quantity=pos.qty_a,
                    pnl=pnl,
                    entry_time=pos.entry_time,
                    exit_time=ts,
                    entry_cost=pos.entry_cost,
                    exit_cost=exit_cost,
                    holding_bars=max(1, bar_idx - pos.entry_bar_index),
                    exit_reason=reason,
                )
            )
            realized_pnls.append(pnl)
            open_pos = None
            self._strategy.on_position_closed(was_rejected=False)

        for i, ts in enumerate(common_ts):
            ca = map_a[ts]
            cb = map_b[ts]
            cur_date = session_date(ts, self._session_config) if self._session_config else ts.date()
            is_last_bar = i == len(common_ts) - 1
            is_last_of_session = is_last_bar or (
                (
                    session_date(common_ts[i + 1], self._session_config)
                    if self._session_config
                    else common_ts[i + 1].date()
                )
                != cur_date
            )

            if pending is not None:
                sig_t, sig_beta = pending
                if sig_t is PairSignalType.EXIT_SPREAD and open_pos is not None:
                    _close_legs(open_pos, ca.open, cb.open, i, ts, "signal")
                elif sig_t in {
                    PairSignalType.ENTER_LONG_SPREAD,
                    PairSignalType.ENTER_SHORT_SPREAD,
                } and open_pos is None:
                    open_pos = _open_legs(sig_t, sig_beta, ca.open, cb.open, i, ts)
                    if open_pos is None:
                        self._strategy.on_position_closed(was_rejected=True)
                pending = None

            sig = self._strategy.on_pair_candles(ca, cb)
            if sig.type in {
                PairSignalType.ENTER_LONG_SPREAD,
                PairSignalType.ENTER_SHORT_SPREAD,
            } and open_pos is None:
                if self._fill_mode == "same_close":
                    open_pos = _open_legs(sig.type, sig.hedge_ratio, ca.close, cb.close, i, ts)
                    if open_pos is None:
                        self._strategy.on_position_closed(was_rejected=True)
                elif not (is_intraday_so and is_last_of_session):
                    pending = (sig.type, sig.hedge_ratio)
            elif sig.type is PairSignalType.EXIT_SPREAD and open_pos is not None:
                if self._fill_mode == "same_close":
                    _close_legs(open_pos, ca.close, cb.close, i, ts, "signal")
                else:
                    pending = (sig.type, sig.hedge_ratio)

            if open_pos is not None and ((is_intraday_so and is_last_of_session) or is_last_bar):
                reason = "eod_square_off" if is_intraday_so else "end_of_data"
                if is_intraday_so:
                    dq.eod_square_offs += 1
                pending = None
                _close_legs(open_pos, ca.close, cb.close, i, ts, reason)

            if open_pos is not None:
                bars_in_market += 1
            mtm = equity + (_mtm(open_pos, ca.close, cb.close) if open_pos is not None else 0.0)
            equity_curve.append(mtm)
            equity_timestamps.append(ts)

        rep = build_report(
            self._initial_capital,
            equity_curve,
            realized_pnls,
            trades=trades,
            interval=interval,
            risk_free_rate=self._risk_free_rate,
            total_bars=len(common_ts),
            bars_in_market=bars_in_market,
        )
        return BacktestResult(
            report=rep,
            trades=trades,
            equity_curve=equity_curve,
            equity_timestamps=equity_timestamps,
            data_quality=dq,
            bars_in_market=bars_in_market,
            total_bars=len(common_ts),
        )
