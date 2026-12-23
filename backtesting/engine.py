"""Event-driven backtest engine.

Replays candles chronologically through a strategy, executing signals with
slippage and Indian transaction costs, tracking an equity curve and realized
trade PnLs.

Phase 1 execution & accounting guarantees:
- **No look-ahead bias (default ``fill_mode="next_open"``):** signals generated
  on bar ``t`` close execute at bar ``t+1`` open (using bar ``t`` ATR).
- **Intraday EOD square-off:** for intraday intervals (``1m``, ``5m``, ``15m``),
  open positions are closed at or after ``session_config.square_off_time``
  (15:15 IST), and as a fallback on the final bar before a session date change
  or end-of-data. No new entries are permitted at/after square-off.
- **Gap-down stop handling:** if a bar opens at or below ``stop_price``, the
  stop fills at ``candle.open`` (minus slippage) rather than optimistically at
  ``stop_price``.
- **Cash & liquidity realism:** cash affordability caps position size so no
  hidden leverage occurs; optional ``max_volume_participation`` models partial
  fills and zero-volume rejections.
- **Candle sanitization:** invalid OHLC, non-positive prices, NaN/inf,
  duplicate/out-of-order bars, and non-trading days/hours are filtered and
  recorded in ``DataQualityStats``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

from backend.marketdata.models import Candle, Interval
from backtesting.costs import CostModel
from backtesting.metrics import PerformanceReport, build_report
from backtesting.session import (
    NSE_SESSION,
    SessionConfig,
    is_at_or_after_square_off,
    is_in_session,
    session_date,
)
from risk.manager import RiskManager
from strategies.base import SignalType, Strategy
from strategies.indicators import ATR

FillMode = Literal["next_open", "same_close"]


@dataclass(slots=True)
class Trade:
    instrument_token: str
    entry_price: float
    exit_price: float
    quantity: int
    pnl: float  # net of costs
    entry_time: datetime | None = None
    exit_time: datetime | None = None
    entry_cost: float = 0.0
    exit_cost: float = 0.0
    holding_bars: int = 0
    exit_reason: str = "signal"


@dataclass(slots=True)
class DataQualityStats:
    input_candles: int = 0
    valid_candles: int = 0
    dropped_invalid: int = 0
    dropped_duplicates: int = 0
    dropped_out_of_order: int = 0
    dropped_outside_session: int = 0
    rejected_orders: int = 0
    partial_fills: int = 0
    eod_square_offs: int = 0


@dataclass(slots=True)
class _OpenPosition:
    entry_price: float
    quantity: int
    entry_cost: float
    stop_price: float
    entry_bar_index: int
    entry_time: datetime | None = None


@dataclass(slots=True)
class _PendingOrder:
    signal_type: SignalType
    atr_value: float | None
    signal_session: date


@dataclass(slots=True)
class BacktestResult:
    report: PerformanceReport
    trades: list[Trade]
    equity_curve: list[float] = field(default_factory=list)
    equity_timestamps: list[datetime] = field(default_factory=list)
    data_quality: DataQualityStats = field(default_factory=DataQualityStats)
    bars_in_market: int = 0
    total_bars: int = 0


def _is_valid_candle(c: Candle) -> bool:
    prices = (c.open, c.high, c.low, c.close)
    if any(not math.isfinite(p) or p <= 0 for p in prices):
        return False
    if c.high < c.low:
        return False
    if c.high < max(c.open, c.close) or c.low > min(c.open, c.close):
        return False
    return c.volume >= 0


class BacktestEngine:
    def __init__(
        self,
        strategy: Strategy,
        initial_capital: float,
        *,
        quantity: int = 1,
        slippage_pct: float = 0.0005,
        cost_model: CostModel | None = None,
        risk_manager: RiskManager | None = None,
        atr_period: int = 14,
        trailing_stop: bool = False,
        fill_mode: FillMode = "next_open",
        intraday_square_off: bool | None = None,
        session_config: SessionConfig | None = NSE_SESSION,
        enforce_cash_cap: bool = True,
        max_volume_participation: float | None = None,
        risk_free_rate: float = 0.0,
    ) -> None:
        if fill_mode not in ("next_open", "same_close"):
            raise ValueError(f"Unsupported fill_mode: {fill_mode}")
        self._strategy = strategy
        self._initial_capital = initial_capital
        self._quantity = quantity
        self._slippage_pct = slippage_pct
        self._costs = cost_model or CostModel()
        self._risk = risk_manager
        self._atr_period = atr_period
        self._atr = ATR(atr_period) if risk_manager is not None else None
        # Trailing needs an ATR and a stop, so it's only active when risk-sized.
        self._trailing = trailing_stop and risk_manager is not None
        self._fill_mode: FillMode = fill_mode
        self._intraday_square_off = intraday_square_off
        self._session_config = session_config
        self._enforce_cash_cap = enforce_cash_cap
        self._max_volume_participation = max_volume_participation
        self._risk_free_rate = risk_free_rate

    def _should_square_off(self, interval: Interval) -> bool:
        if self._intraday_square_off is not None:
            return self._intraday_square_off
        return interval is not Interval.ONE_DAY

    def _candle_session_date(self, ts: datetime) -> date:
        if self._session_config is not None:
            return session_date(ts, self._session_config)
        return ts.date()

    def _sanitize_candles(self, candles: list[Candle]) -> tuple[list[Candle], DataQualityStats]:
        stats = DataQualityStats(input_candles=len(candles))
        clean: list[Candle] = []
        last_ts: datetime | None = None
        seen_ts: set[datetime] = set()

        for candle in candles:
            if not _is_valid_candle(candle):
                stats.dropped_invalid += 1
                continue
            if candle.start_time in seen_ts:
                stats.dropped_duplicates += 1
                continue
            if last_ts is not None and candle.start_time <= last_ts:
                stats.dropped_out_of_order += 1
                continue
            if self._session_config is not None and not is_in_session(
                candle.start_time,
                self._session_config,
                is_daily=(candle.interval is Interval.ONE_DAY),
            ):
                stats.dropped_outside_session += 1
                continue
            seen_ts.add(candle.start_time)
            last_ts = candle.start_time
            clean.append(candle)

        stats.valid_candles = len(clean)
        return clean, stats

    def run(self, candles: list[Candle]) -> BacktestResult:
        self._strategy.reset()
        if self._risk is not None:
            self._atr = ATR(self._atr_period)

        clean_candles, dq = self._sanitize_candles(candles)
        cash = self._initial_capital
        realized_pnls: list[float] = []
        trades: list[Trade] = []
        equity_curve: list[float] = [cash]
        equity_timestamps: list[datetime] = []
        open_pos: _OpenPosition | None = None
        pending: _PendingOrder | None = None
        bars_in_market = 0

        if not clean_candles:
            report = build_report(
                self._initial_capital,
                equity_curve,
                realized_pnls,
                trades=trades,
                interval=candles[0].interval if candles else None,
                risk_free_rate=self._risk_free_rate,
                total_bars=0,
                bars_in_market=0,
            )
            return BacktestResult(
                report=report,
                trades=trades,
                equity_curve=equity_curve,
                equity_timestamps=equity_timestamps,
                data_quality=dq,
                bars_in_market=0,
                total_bars=0,
            )

        is_intraday_so = self._should_square_off(clean_candles[0].interval)
        cfg = self._session_config

        def _record_close(
            pos: _OpenPosition,
            candle: Candle,
            bar_idx: int,
            *,
            raw_exit_price: float,
            reason: str,
            was_rejected: bool = False,
        ) -> None:
            nonlocal cash, open_pos
            cash, trade = self._close(
                pos,
                candle,
                cash,
                exit_price=raw_exit_price,
                holding_bars=max(1, bar_idx - pos.entry_bar_index)
                if bar_idx > pos.entry_bar_index
                else 1,
                exit_reason=reason,
            )
            trades.append(trade)
            realized_pnls.append(trade.pnl)
            if self._risk is not None:
                self._risk.record_trade(trade.pnl, now=candle.start_time)
            open_pos = None
            self._strategy.on_position_closed(
                candle.instrument_token, was_rejected=was_rejected
            )

        for i, candle in enumerate(clean_candles):
            cur_date = self._candle_session_date(candle.start_time)
            at_square_off = (
                is_intraday_so
                and cfg is not None
                and is_at_or_after_square_off(candle.start_time, cfg)
            )
            is_last_bar_of_session = (i == len(clean_candles) - 1) or (
                self._candle_session_date(clean_candles[i + 1].start_time) != cur_date
            )

            # 1. Execute pending next_open order from bar t-1 at bar t open.
            if pending is not None:
                same_session = pending.signal_session == cur_date
                if pending.signal_type is SignalType.ENTER_LONG:
                    if open_pos is None:
                        if (
                            (is_intraday_so and not same_session)
                            or at_square_off
                            or (is_intraday_so and is_last_bar_of_session)
                        ):
                            dq.rejected_orders += 1
                            self._strategy.on_position_closed(
                                candle.instrument_token, was_rejected=True
                            )
                        else:
                            open_pos, cash = self._try_open(
                                candle,
                                cash,
                                pending.atr_value,
                                raw_price=candle.open,
                                bar_index=i,
                                dq=dq,
                            )
                            if open_pos is None:
                                self._strategy.on_position_closed(
                                    candle.instrument_token, was_rejected=True
                                )
                            else:
                                self._strategy.on_entry_confirmed(candle.instrument_token)
                elif pending.signal_type is SignalType.EXIT_LONG and open_pos is not None:
                    _record_close(
                        open_pos,
                        candle,
                        i,
                        raw_exit_price=candle.open,
                        reason="signal",
                    )
                pending = None

            # 2. Update ATR on the current bar.
            atr_value = (
                self._atr.update(candle.high, candle.low, candle.close)
                if self._atr is not None
                else None
            )

            # 3. Stop enforcement (gap-down opens below stop fill at candle.open).
            if open_pos is not None and open_pos.stop_price > 0:
                if candle.open <= open_pos.stop_price:
                    _record_close(
                        open_pos,
                        candle,
                        i,
                        raw_exit_price=candle.open,
                        reason="stop_loss",
                    )
                elif candle.low <= open_pos.stop_price:
                    _record_close(
                        open_pos,
                        candle,
                        i,
                        raw_exit_price=open_pos.stop_price,
                        reason="stop_loss",
                    )

            # 4. Intraday square-off at/after square_off_time (e.g. 15:15 IST).
            if open_pos is not None and at_square_off:
                dq.eod_square_offs += 1
                so_price = (
                    candle.open if self._fill_mode == "next_open" else candle.close
                )
                _record_close(
                    open_pos,
                    candle,
                    i,
                    raw_exit_price=so_price,
                    reason="eod_square_off",
                )

            # 5. Strategy signal on completed bar.
            signal = self._strategy.on_candle(candle)
            if signal.type is SignalType.ENTER_LONG:
                if open_pos is None:
                    if at_square_off or (is_intraday_so and is_last_bar_of_session):
                        dq.rejected_orders += 1
                        self._strategy.on_position_closed(
                            candle.instrument_token, was_rejected=True
                        )
                    elif self._fill_mode == "same_close":
                        open_pos, cash = self._try_open(
                            candle,
                            cash,
                            atr_value,
                            raw_price=candle.close,
                            bar_index=i,
                            dq=dq,
                        )
                        if open_pos is None:
                            self._strategy.on_position_closed(
                                candle.instrument_token, was_rejected=True
                            )
                        else:
                            self._strategy.on_entry_confirmed(candle.instrument_token)
                    else:
                        pending = _PendingOrder(
                            SignalType.ENTER_LONG, atr_value, cur_date
                        )
            elif signal.type is SignalType.EXIT_LONG and open_pos is not None:
                if self._fill_mode == "same_close":
                    _record_close(
                        open_pos,
                        candle,
                        i,
                        raw_exit_price=candle.close,
                        reason="signal",
                    )
                else:
                    pending = _PendingOrder(
                        SignalType.EXIT_LONG, atr_value, cur_date
                    )

            # 6. Fallback square-off at last bar of an intraday session or end of data.
            if open_pos is not None and (
                (is_intraday_so and is_last_bar_of_session) or i == len(clean_candles) - 1
            ):
                if is_intraday_so:
                    dq.eod_square_offs += 1
                    reason = "eod_square_off"
                else:
                    reason = "end_of_data"
                pending = None
                _record_close(
                    open_pos,
                    candle,
                    i,
                    raw_exit_price=candle.close,
                    reason=reason,
                )

            # 7. Trailing stop ratchet (never on entry bar itself to avoid look-ahead).
            if (
                self._trailing
                and open_pos is not None
                and open_pos.entry_bar_index < i
                and atr_value is not None
                and self._risk is not None
            ):
                trailed = candle.close - self._risk.atr_multiple * atr_value
                open_pos.stop_price = max(open_pos.stop_price, trailed)

            # 8. Exposure and mark-to-market equity (1 point per candle).
            if open_pos is not None:
                bars_in_market += 1
            equity = cash + (candle.close * open_pos.quantity if open_pos else 0.0)
            equity_curve.append(equity)
            equity_timestamps.append(candle.start_time)

        report = build_report(
            self._initial_capital,
            equity_curve,
            realized_pnls,
            trades=trades,
            interval=clean_candles[0].interval,
            risk_free_rate=self._risk_free_rate,
            total_bars=len(clean_candles),
            bars_in_market=bars_in_market,
        )
        return BacktestResult(
            report=report,
            trades=trades,
            equity_curve=equity_curve,
            equity_timestamps=equity_timestamps,
            data_quality=dq,
            bars_in_market=bars_in_market,
            total_bars=len(clean_candles),
        )

    def _try_open(
        self,
        candle: Candle,
        cash: float,
        atr_value: float | None,
        *,
        raw_price: float,
        bar_index: int,
        dq: DataQualityStats,
    ) -> tuple[_OpenPosition | None, float]:
        """Attempt to open a long position, enforcing risk, liquidity, and cash caps."""
        fill = raw_price * (1 + self._slippage_pct)
        if fill <= 0:
            dq.rejected_orders += 1
            return None, cash

        if self._risk is not None:
            if atr_value is None or atr_value <= 0:
                return None, cash  # not enough data for a volatility stop yet
            if not self._risk.approve_entry(now=candle.start_time):
                return None, cash
            plan = self._risk.size_position(
                entry_price=fill, atr=atr_value, is_long=True, now=candle.start_time
            )
            if not plan.approved or plan.quantity <= 0:
                return None, cash
            planned_qty = plan.quantity
            stop = plan.stop_price
        else:
            planned_qty = self._quantity
            stop = 0.0

        qty = planned_qty

        # Optional liquidity / partial-fill simulation.
        if self._max_volume_participation is not None:
            if candle.volume <= 0:
                dq.rejected_orders += 1
                return None, cash
            max_liq_qty = int(candle.volume * self._max_volume_participation)
            if max_liq_qty <= 0:
                dq.rejected_orders += 1
                return None, cash
            if max_liq_qty < qty:
                qty = max_liq_qty
                dq.partial_fills += 1

        # Cash affordability cap: never allow hidden margin leverage.
        if self._enforce_cash_cap:
            max_aff = int(cash // fill)
            while max_aff > 0 and (
                fill * max_aff + self._costs.charges(price=fill, quantity=max_aff, is_buy=True)
                > cash
            ):
                max_aff -= 1
            if max_aff <= 0:
                dq.rejected_orders += 1
                return None, cash
            if max_aff < qty:
                qty = max_aff
                dq.partial_fills += 1

        if qty <= 0:
            dq.rejected_orders += 1
            return None, cash

        if self._risk is not None:
            self._risk.open_registered()

        entry_cost = self._costs.charges(price=fill, quantity=qty, is_buy=True)
        cash -= fill * qty + entry_cost
        return (
            _OpenPosition(
                entry_price=fill,
                quantity=qty,
                entry_cost=entry_cost,
                stop_price=stop,
                entry_bar_index=bar_index,
                entry_time=candle.start_time,
            ),
            cash,
        )

    def _close(
        self,
        pos: _OpenPosition,
        candle: Candle,
        cash: float,
        *,
        exit_price: float | None = None,
        holding_bars: int = 1,
        exit_reason: str = "signal",
    ) -> tuple[float, Trade]:
        raw = exit_price if exit_price is not None else candle.close
        fill = raw * (1 - self._slippage_pct)
        exit_cost = self._costs.charges(price=fill, quantity=pos.quantity, is_buy=False)
        proceeds = fill * pos.quantity - exit_cost
        cash += proceeds
        gross = (fill - pos.entry_price) * pos.quantity
        pnl = gross - pos.entry_cost - exit_cost
        trade = Trade(
            instrument_token=candle.instrument_token,
            entry_price=pos.entry_price,
            exit_price=fill,
            quantity=pos.quantity,
            pnl=pnl,
            entry_time=pos.entry_time,
            exit_time=candle.start_time,
            entry_cost=pos.entry_cost,
            exit_cost=exit_cost,
            holding_bars=holding_bars,
            exit_reason=exit_reason,
        )
        return cash, trade
