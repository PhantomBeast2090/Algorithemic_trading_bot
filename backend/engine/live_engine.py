"""Live trading engine.

Wires the separated execution layers together for real-time paper trading:
  live ticks -> candle aggregation -> strategy -> risk validation/sizing
  -> idempotent order management -> broker -> reconciliation -> monitoring

Resilience:
- State (portfolio + order journal) is persisted atomically after every state
  change so a crash/restart resumes cleanly.
- Kill switch, stale-data guard, liquidity filter, exposure caps, trailing
  stops, and NSE 15:15 IST EOD square-off enforce deterministic protection.
- Broker order outcomes (fills, partial fills, rejections, ambiguous errors)
  are explicitly inspected instead of assuming order submission == full fill.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from backend.engine.monitoring import (
    ExecutionMonitor,
    TradingEventHandler,
    chain_event_handlers,
)
from backend.engine.order_manager import ManagedOrder, OrderManager, OrderManagerConfig
from backend.engine.portfolio import Portfolio
from backend.engine.reconciler import BrokerReconciliationReport, PositionReconciler
from backend.engine.state_store import StateStore
from backend.logging_config import get_logger
from backend.marketdata.aggregator import CandleAggregator
from backend.marketdata.models import Candle, Interval, Tick
from backtesting.costs import CostModel
from backtesting.session import NSE_SESSION, SessionConfig, is_at_or_after_square_off
from broker.base import Broker
from broker.errors import InvalidExecutionPriceError, OrderAmbiguousError
from broker.models import FillSource, OrderSide, OrderStatus, OrderType
from risk.kill_switch import KillSwitch
from risk.limits import HaltReason
from risk.manager import RiskManager
from strategies.base import ProcessingMode, SignalType, Strategy
from strategies.indicators import ATR

log = get_logger("engine.live")


@dataclass(slots=True, frozen=True)
class SizingAuditRecord:
    """Transparent record explaining every step of position-size reduction."""

    token: str
    direction: str
    original_qty: int
    risk_approved_qty: int
    final_qty: int
    price_assumption: float
    proposed_notional: float
    approved_notional: float
    final_notional: float
    binding_constraints: tuple[str, ...]
    remaining_cash: float
    remaining_risk_capacity: float
    redistributed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class _PendingOrderTrack:
    client_order_id: str
    token: str
    side: OrderSide
    booked_filled_qty: int
    reference_price: float
    stop_price: float
    bar_time: datetime
    reason: str
    position_side: str = "LONG"


class LiveTradingEngine:
    def __init__(
        self,
        *,
        broker: Broker,
        strategy: Strategy,
        risk: RiskManager,
        interval: Interval,
        starting_cash: float,
        state_store: StateStore | None = None,
        atr_period: int = 14,
        trailing_stop: bool = False,
        event_handler: TradingEventHandler | None = None,
        order_manager: OrderManager | None = None,
        cost_model: CostModel | None = None,
        slippage_pct: float = 0.0,
        session_config: SessionConfig | None = None,
        enforce_eod_square_off: bool = False,
        kill_switch: KillSwitch | None = None,
        reconciler: PositionReconciler | None = None,
        reconcile_with_broker: bool = False,
        monitor: ExecutionMonitor | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        allow_short: bool = False,
        short_eligible_tokens: set[str] | None = None,
        max_spread_bps: float = 0.0,
        use_limit_collars: bool = False,
        limit_collar_bps: float = 15.0,
    ) -> None:
        self._broker = broker
        self._monitor = monitor
        self._event_handler = chain_event_handlers(
            monitor.handle_event if monitor is not None else None,
            event_handler,
        )
        if order_manager is not None:
            self._orders = order_manager
        else:
            self._orders = OrderManager(
                broker,
                config=OrderManagerConfig(
                    allow_simulated_fills=bool(getattr(broker, "is_sandbox", False)),
                ),
                event_handler=self._emit,
            )

        self._strategy = strategy
        self._risk = risk
        if kill_switch is not None and self._risk.kill_switch is None:
            self._risk.kill_switch = kill_switch
        self._kill_switch = kill_switch or self._risk.kill_switch
        self._state_store = state_store or StateStore()
        self._trailing = trailing_stop
        self._cost_model = cost_model
        self._slippage_pct = max(0.0, slippage_pct)
        self._session_config = session_config or NSE_SESSION
        self._enforce_eod_square_off = enforce_eod_square_off
        self._reconciler = reconciler or PositionReconciler(
            kill_switch=self._kill_switch, halt_on_drift=True
        )
        self._reconcile_with_broker = reconcile_with_broker
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))
        self._allow_short = allow_short
        self._short_eligible_tokens = short_eligible_tokens
        self._max_spread_bps = max(0.0, max_spread_bps)
        self._use_limit_collars = use_limit_collars
        self._limit_collar_bps = max(0.0, limit_collar_bps)

        # One ATR per instrument: mixing candles from different symbols into a
        # single ATR makes true range span unrelated price levels.
        self._atr_period = atr_period
        self._atrs: dict[str, ATR] = {}
        self._warmed_candle_keys: set[tuple[str, datetime]] = set()
        self._last_prices: dict[str, float] = {}
        self._last_bids: dict[str, float] = {}
        self._last_asks: dict[str, float] = {}
        self._last_tick_time: dict[str, datetime] = {}
        self._entry_bar_time: dict[str, datetime] = {}
        self._pending_fills: dict[str, _PendingOrderTrack] = {}
        self._recent_order_timestamps: list[datetime] = []
        self._sizing_audits: list[SizingAuditRecord] = []
        self._aggregator = CandleAggregator(
            interval,
            self._on_candle,
            on_anomaly=self._on_data_anomaly,
        )

        restored = self._state_store.load()
        self._portfolio = restored or Portfolio.new(starting_cash)
        self._emit(
            "engine_started",
            {
                "strategy": strategy.name,
                "starting_cash": starting_cash,
                "atr_period": atr_period,
                "trailing_stop": trailing_stop,
                "eod_square_off": enforce_eod_square_off,
            },
        )
        if restored is not None:
            restored_equity = restored.equity({})
            self._risk.state.open_positions = len(restored.positions)
            self._risk.state.equity = restored_equity
            self._risk.state.peak_equity = max(self._risk.state.peak_equity, restored_equity)
            for tok, pos in restored.positions.items():
                self._strategy.sync_position_state(tok, is_open=True, traded_today=True)
                self._strategy.sync_position_side(tok, side=pos.side)
            log.info(
                "state_restored",
                cash=restored.cash,
                open_positions=len(restored.positions),
            )
            self._emit(
                "state_restored",
                {
                    "cash": restored.cash,
                    "equity": restored_equity,
                    "open_positions": len(restored.positions),
                },
            )

    @property
    def portfolio(self) -> Portfolio:
        return self._portfolio

    @property
    def order_manager(self) -> OrderManager:
        return self._orders

    @property
    def kill_switch(self) -> KillSwitch | None:
        return self._kill_switch

    @property
    def sizing_audits(self) -> list[SizingAuditRecord]:
        return list(self._sizing_audits)

    def _estimated_open_exit_costs(self) -> float:
        if self._cost_model is None:
            return 0.0
        total = 0.0
        for tok, pos in self._portfolio.positions.items():
            mark = self._last_prices.get(tok, pos.entry_price)
            total += self._cost_model.charges(
                price=mark, quantity=pos.quantity, is_buy=pos.is_short
            )
        return total

    def _pending_entry_notional(self) -> float:
        total = 0.0
        for tr in self._pending_fills.values():
            managed = self._orders.get_managed_order(tr.client_order_id)
            if managed is None:
                continue
            rem = managed.remaining_quantity
            if rem > 0 and (
                (tr.side is OrderSide.BUY and tr.position_side == "LONG")
                or (tr.side is OrderSide.SELL and tr.position_side == "SHORT")
            ):
                total += rem * tr.reference_price
        return total

    def _current_spread_bps(self, token: str) -> float | None:
        bid = self._last_bids.get(token, 0.0)
        ask = self._last_asks.get(token, 0.0)
        if bid > 0 and ask >= bid:
            mid = 0.5 * (bid + ask)
            if mid > 0:
                return (ask - bid) / mid * 10_000.0
        return None

    def _on_data_anomaly(self, event: str, data: dict[str, Any]) -> None:
        self._emit(event, data)

    def atr_readiness(self) -> dict[str, dict[str, Any]]:
        """Report per-instrument ATR(period) availability for entry gating."""
        result: dict[str, dict[str, Any]] = {}
        for tok, atr in sorted(self._atrs.items()):
            val = atr.value
            ready = val is not None and math.isfinite(val) and val > 0
            result[tok] = {
                "atr": round(val, 4) if ready and val is not None else None,
                "ready": ready,
            }
        return result

    def warmup(
        self,
        candles: list[Candle],
        *,
        completed_only_before: datetime | None = None,
    ) -> None:
        """Idempotently prime indicators and strategy context without executing trades."""
        cutoff_utc: datetime | None = None
        if completed_only_before is not None:
            cutoff_utc = (
                completed_only_before.astimezone(UTC)
                if completed_only_before.tzinfo is not None
                else completed_only_before.replace(tzinfo=UTC)
            )
        unseen: list[Candle] = []
        skipped_invalid = 0
        skipped_incomplete = 0
        for candle in sorted(candles, key=lambda c: c.start_time):
            ohlc = (candle.open, candle.high, candle.low, candle.close)
            if not all(math.isfinite(v) and v > 0 for v in ohlc) or candle.high < candle.low:
                skipped_invalid += 1
                continue
            if cutoff_utc is not None:
                c_start = (
                    candle.start_time.astimezone(UTC)
                    if candle.start_time.tzinfo is not None
                    else candle.start_time.replace(tzinfo=UTC)
                )
                if c_start + timedelta(seconds=candle.interval.seconds) > cutoff_utc:
                    skipped_incomplete += 1
                    continue
            key = (candle.instrument_token, candle.start_time)
            if key in self._warmed_candle_keys:
                continue
            self._warmed_candle_keys.add(key)
            unseen.append(candle)

        by_token: dict[str, int] = {}
        for candle in unseen:
            token = candle.instrument_token
            atr = self._atrs.setdefault(token, ATR(self._atr_period))
            atr.update(candle.high, candle.low, candle.close)
            by_token[token] = by_token.get(token, 0) + 1

        if unseen:
            self._strategy.prepare_history(unseen)

        # Ensure strategy execution state matches actual restored open positions.
        for tok, pos in self._portfolio.positions.items():
            self._strategy.sync_position_state(tok, is_open=True, traded_today=True)
            self._strategy.sync_position_side(tok, side=pos.side)

        for token, count in by_token.items():
            atr_value = self._atrs[token].value
            atr_ready = atr_value is not None and math.isfinite(atr_value) and atr_value > 0
            snap = self._strategy.state_snapshot(token)
            log.info(
                "warmup_complete",
                mode=ProcessingMode.HISTORICAL.value,
                token=token,
                candles=count,
                atr=round(atr_value, 2) if atr_ready and atr_value is not None else None,
                atr_ready=atr_ready,
                skipped_invalid=skipped_invalid,
                skipped_incomplete=skipped_incomplete,
                strategy_state=snap.get("strategy_state"),
                or_high=snap.get("or_high"),
                or_low=snap.get("or_low"),
                historical_breakout_seen=snap.get("historical_breakout_seen"),
            )
            self._emit(
                "warmup",
                {
                    "mode": ProcessingMode.HISTORICAL.value,
                    "token": token,
                    "candles": count,
                    "atr": round(atr_value, 2) if atr_ready and atr_value is not None else None,
                    "atr_ready": atr_ready,
                    "strategy_state": snap.get("strategy_state"),
                    "strategy_snapshot": snap,
                },
            )

    def on_tick(
        self,
        instrument_token: str,
        last_price: float,
        volume: int,
        timestamp: datetime,
        *,
        bid_price: float = 0.0,
        ask_price: float = 0.0,
        atp: float = 0.0,
        exchange_timestamp: datetime | None = None,
    ) -> None:
        """Feed a tick into stops, EOD/kill-switch guards, and the candle aggregator."""
        if not math.isfinite(last_price) or last_price <= 0 or volume < 0:
            self._emit(
                "invalid_tick",
                {"token": instrument_token, "price": last_price, "volume": volume},
            )
            return

        self._last_prices[instrument_token] = last_price
        self._last_tick_time[instrument_token] = exchange_timestamp or timestamp
        if bid_price > 0:
            self._last_bids[instrument_token] = bid_price
        if ask_price > 0:
            self._last_asks[instrument_token] = ask_price

        # Monitor realized + unrealized daily loss continuously on ticks.
        if self._portfolio.positions:
            unr = self._portfolio.unrealized_pnl(self._last_prices)
            est_exit = self._estimated_open_exit_costs()
            self._risk.approve_entry(
                now=timestamp,
                unrealized_pnl=unr,
                estimated_exit_costs=est_exit,
            )

        if self._kill_switch is not None and self._kill_switch.is_engaged():
            ks_status = self._kill_switch.status()
            if ks_status.flatten_positions and self._portfolio.positions:
                self._emit(
                    "kill_switch_engaged",
                    {"reason": ks_status.reason, "flatten": True},
                )
                self.flatten_all(self._last_prices, reason="kill_switch", now=timestamp)

        if (
            self._enforce_eod_square_off
            and self._portfolio.positions
            and is_at_or_after_square_off(timestamp, self._session_config)
        ):
            self._emit(
                "eod_square_off",
                {
                    "timestamp": timestamp.isoformat(),
                    "open_positions": len(self._portfolio.positions),
                },
            )
            self.flatten_all(self._last_prices, reason="eod_square_off", now=timestamp)

        self._check_stop(instrument_token, last_price, now=timestamp)
        self._emit(
            "tick",
            {
                "token": instrument_token,
                "price": last_price,
                "volume": volume,
                "timestamp": timestamp,
            },
        )
        self._aggregator.add_tick(
            Tick(
                instrument_token=instrument_token,
                last_price=last_price,
                volume=volume,
                timestamp=timestamp,
            )
        )

    def _check_stop(self, token: str, last_price: float, *, now: datetime | None = None) -> None:
        position = self._portfolio.positions.get(token)
        if position is None:
            return
        breached = (
            last_price >= position.stop_price
            if position.is_short
            else last_price <= position.stop_price
        )
        if breached:
            self._emit(
                "stop_triggered",
                {
                    "token": token,
                    "side": position.side,
                    "last_price": last_price,
                    "stop": position.stop_price,
                },
            )
            self._close_position(
                token,
                exit_price=last_price,
                reason="stop_loss",
                now=now or self._wall_clock(),
            )

    def _on_candle(self, candle: Candle) -> None:
        token = candle.instrument_token
        self._last_prices[token] = candle.close
        atr = self._atrs.setdefault(token, ATR(self._atr_period))
        atr_value = atr.update(candle.high, candle.low, candle.close)

        # Ratchet ATR trailing stop on completed bars strictly after the entry bar.
        if (
            self._trailing
            and self._portfolio.has_position(token)
            and atr_value is not None
            and self._entry_bar_time.get(token) != candle.start_time
        ):
            pos = self._portfolio.positions[token]
            if pos.is_short:
                candidate_stop = candle.low + self._risk.atr_multiple * atr_value
                if candidate_stop < pos.stop_price:
                    pos.stop_price = candidate_stop
                    self._state_store.save(self._portfolio)
                    self._emit(
                        "trailing_stop_updated",
                        {"token": token, "side": "SHORT", "stop": round(candidate_stop, 4)},
                    )
            else:
                candidate_stop = candle.high - self._risk.atr_multiple * atr_value
                if candidate_stop > pos.stop_price:
                    pos.stop_price = candidate_stop
                    self._state_store.save(self._portfolio)
                    self._emit(
                        "trailing_stop_updated",
                        {"token": token, "side": "LONG", "stop": round(candidate_stop, 4)},
                    )

        in_eod_window = self._enforce_eod_square_off and is_at_or_after_square_off(
            candle.start_time, self._session_config
        )
        if in_eod_window and not self._portfolio.has_position(token):
            self._strategy.on_session_closed(token)

        signal = self._strategy.on_candle(candle)
        snap = self._strategy.state_snapshot(token)
        failed_cond = snap.get("failed_condition") or (
            signal.reason if signal.type is SignalType.HOLD else ""
        )

        log.info(
            "candle",
            mode=ProcessingMode.LIVE.value,
            token=token,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            atr=round(atr_value, 2) if atr_value is not None else None,
            strategy_state=snap.get("strategy_state"),
            or_high=snap.get("or_high"),
            or_low=snap.get("or_low"),
            failed_condition=failed_cond,
            signal=signal.type.value,
            signal_reason=signal.reason,
            in_position=self._portfolio.has_position(token),
        )
        self._emit(
            "candle",
            {
                "mode": ProcessingMode.LIVE.value,
                "token": token,
                "start_time": candle.start_time,
                "open": candle.open,
                "high": candle.high,
                "low": candle.low,
                "close": candle.close,
                "volume": candle.volume,
                "atr": round(atr_value, 2) if atr_value is not None else None,
                "strategy_state": snap.get("strategy_state"),
                "failed_condition": failed_cond,
                "strategy_snapshot": snap,
                "signal": signal.type.value,
                "signal_reason": signal.reason,
            },
        )

        if signal.type is SignalType.ENTER_LONG and not self._portfolio.has_position(token):
            if in_eod_window:
                self._emit(
                    "entry_skipped",
                    {
                        "token": token,
                        "reason": "eod_square_off_window",
                        "risk_approved": False,
                        "order_submitted": False,
                    },
                )
                self._strategy.on_position_closed(token, was_rejected=True)
                self._strategy.on_session_closed(token)
                return
            self._emit(
                "entry_signal",
                {
                    "token": token,
                    "side": "LONG",
                    "price": signal.price,
                    "signal_reason": signal.reason,
                },
            )
            self._enter_position(candle, atr_value, is_short=False)
        elif signal.type is SignalType.ENTER_SHORT and not self._portfolio.has_position(token):
            if not self._allow_short or (
                self._short_eligible_tokens is not None and token not in self._short_eligible_tokens
            ):
                self._emit(
                    "entry_skipped",
                    {
                        "token": token,
                        "reason": "short_not_permitted",
                        "risk_approved": False,
                        "order_submitted": False,
                    },
                )
                self._strategy.on_position_closed(token, was_rejected=True)
                return
            if in_eod_window:
                self._emit(
                    "entry_skipped",
                    {
                        "token": token,
                        "reason": "eod_square_off_window",
                        "risk_approved": False,
                        "order_submitted": False,
                    },
                )
                self._strategy.on_position_closed(token, was_rejected=True)
                self._strategy.on_session_closed(token)
                return
            self._emit(
                "entry_signal",
                {
                    "token": token,
                    "side": "SHORT",
                    "price": signal.price,
                    "signal_reason": signal.reason,
                },
            )
            self._enter_position(candle, atr_value, is_short=True)
        elif signal.type is SignalType.EXIT_LONG and self._portfolio.has_position(token):
            if not self._portfolio.positions[token].is_short:
                self._emit(
                    "exit_signal",
                    {
                        "token": token,
                        "side": "LONG",
                        "price": signal.price,
                        "signal_reason": signal.reason,
                    },
                )
                self._close_position(
                    token, exit_price=candle.close, reason="signal", now=candle.start_time
                )
        elif signal.type is SignalType.EXIT_SHORT and self._portfolio.has_position(token):
            if self._portfolio.positions[token].is_short:
                self._emit(
                    "exit_signal",
                    {
                        "token": token,
                        "side": "SHORT",
                        "price": signal.price,
                        "signal_reason": signal.reason,
                    },
                )
                self._close_position(
                    token, exit_price=candle.close, reason="signal", now=candle.start_time
                )
        elif signal.type in {SignalType.EXIT_LONG, SignalType.EXIT_SHORT}:
            self._emit("exit_skipped", {"token": token, "reason": "no_open_position"})

    @staticmethod
    def _validated_fill_price(managed: ManagedOrder) -> float:
        px = managed.average_price
        if not math.isfinite(px) or px <= 0:
            raise InvalidExecutionPriceError(
                f"Order {managed.client_order_id} ({managed.status.value}) has invalid "
                f"execution price {px}; refusing silent market-price fallback."
            )
        return px

    def _trade_cost(self, price: float, quantity: int, *, is_buy: bool) -> float:
        if self._cost_model is None or price <= 0 or quantity <= 0:
            return 0.0
        return self._cost_model.charges(price=price, quantity=quantity, is_buy=is_buy)

    def _charges_breakdown(
        self, price: float, quantity: int, *, is_buy: bool
    ) -> dict[str, Any] | None:
        if self._cost_model is None or price <= 0 or quantity <= 0:
            return None
        return self._cost_model.itemized_charges(
            price=price, quantity=quantity, is_buy=is_buy
        ).to_dict()

    def _enter_long(self, candle: Candle, atr_value: float | None) -> None:
        self._enter_position(candle, atr_value, is_short=False)

    def _enter_position(self, candle: Candle, atr_value: float | None, *, is_short: bool) -> None:
        token = candle.instrument_token
        direction = "SHORT" if is_short else "LONG"
        order_side = OrderSide.SELL if is_short else OrderSide.BUY
        if not math.isfinite(candle.close) or candle.close <= 0:
            log.warning(
                "entry_blocked",
                token=token,
                side=direction,
                diagnostic_code="INVALID_PRICE",
                price=candle.close,
                order_submitted=False,
            )
            self._emit(
                "entry_blocked",
                {
                    "token": token,
                    "side": direction,
                    "reason": "INVALID_PRICE",
                    "diagnostic_code": "INVALID_PRICE",
                    "risk_approved": False,
                    "order_submitted": False,
                },
            )
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        if atr_value is None or not math.isfinite(atr_value) or atr_value <= 0:
            log.warning(
                "entry_skipped",
                reason="ATR unavailable",
                side=direction,
                token=token,
                atr=atr_value,
                diagnostic_code="ATR_UNAVAILABLE",
                order_submitted=False,
            )
            self._emit(
                "entry_skipped", {"token": token, "side": direction, "reason": "ATR unavailable"}
            )
            self._emit(
                "entry_blocked",
                {
                    "token": token,
                    "side": direction,
                    "reason": "ATR_UNAVAILABLE",
                    "diagnostic_code": "ATR_UNAVAILABLE",
                    "risk_approved": False,
                    "order_submitted": False,
                },
            )
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        if self._max_spread_bps > 0:
            spread = self._current_spread_bps(token)
            if spread is not None and spread > self._max_spread_bps:
                log.info(
                    "entry_skipped", reason="wide_spread", token=token, spread_bps=round(spread, 2)
                )
                self._emit(
                    "entry_skipped",
                    {"token": token, "side": direction, "reason": f"wide_spread:{spread:.1f}bps"},
                )
                self._strategy.on_position_closed(token, was_rejected=True)
                return

        unr = self._portfolio.unrealized_pnl(self._last_prices)
        est_exit = self._estimated_open_exit_costs()
        if not self._risk.approve_entry(
            now=candle.start_time, unrealized_pnl=unr, estimated_exit_costs=est_exit
        ):
            reason = self._risk.halt_reason.value
            log.info("entry_blocked", token=token, side=direction, reason=reason)
            self._emit("entry_blocked", {"token": token, "side": direction, "reason": reason})
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        plan = self._risk.size_position(
            entry_price=candle.close,
            atr=atr_value,
            is_long=not is_short,
            now=candle.start_time,
        )
        self._emit(
            "position_plan",
            {
                "token": token,
                "side": direction,
                "approved": plan.approved,
                "quantity": plan.quantity,
                "stop": plan.stop_price,
                "reason": plan.reason,
            },
        )
        if not plan.approved or plan.quantity <= 0:
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        stop_valid = (
            math.isfinite(plan.stop_price)
            and plan.stop_price > 0
            and (
                (not is_short and plan.stop_price < candle.close)
                or (is_short and plan.stop_price > candle.close)
            )
        )
        if not stop_valid:
            log.warning(
                "entry_blocked",
                token=token,
                side=direction,
                diagnostic_code="INVALID_STOP",
                price=candle.close,
                stop=plan.stop_price,
                order_submitted=False,
            )
            self._emit(
                "entry_blocked",
                {
                    "token": token,
                    "side": direction,
                    "reason": "INVALID_STOP",
                    "diagnostic_code": "INVALID_STOP",
                    "risk_approved": False,
                    "order_submitted": False,
                },
            )
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        ref_entry = (
            candle.close * (1.0 - self._slippage_pct)
            if is_short
            else candle.close * (1.0 + self._slippage_pct)
        )
        cur_equity = self._portfolio.equity(self._last_prices)
        pending_notional = self._pending_entry_notional()
        risk_check = self._risk.validate_order(
            instrument_token=token,
            side=order_side.value,
            quantity=plan.quantity,
            price=ref_entry,
            stop_price=plan.stop_price,
            equity=cur_equity,
            open_positions=self._portfolio.positions,
            marks=self._last_prices,
            now=candle.start_time,
            data_timestamp=self._last_tick_time.get(token, candle.start_time),
            wall_clock_now=self._wall_clock(),
            candle_volume=candle.volume,
            unrealized_pnl=unr,
            estimated_exit_costs=est_exit,
            pending_order_notional=pending_notional,
            is_risk_reducing=False,
            is_opening=True,
            recent_order_timestamps=self._recent_order_timestamps,
        )
        binding: list[str] = list(risk_check.warnings)
        if not risk_check.approved or risk_check.approved_quantity <= 0:
            audit_rej = SizingAuditRecord(
                token=token,
                direction=direction,
                original_qty=plan.quantity,
                risk_approved_qty=0,
                final_qty=0,
                price_assumption=ref_entry,
                proposed_notional=round(plan.quantity * ref_entry, 2),
                approved_notional=0.0,
                final_notional=0.0,
                binding_constraints=tuple(binding + [risk_check.reason]),
                remaining_cash=round(self._portfolio.cash, 2),
                remaining_risk_capacity=round(
                    max(
                        0.0,
                        cur_equity * (self._risk.limits.max_capital_allocation_pct / 100.0)
                        - pending_notional,
                    ),
                    2,
                ),
            )
            self._sizing_audits.append(audit_rej)
            self._emit("sizing_audit", audit_rej.to_dict())
            log.info(
                "entry_blocked",
                token=token,
                side=direction,
                reason="RISK_VALIDATION_FAILED",
                risk_reason=risk_check.reason,
                order_submitted=False,
            )
            self._emit(
                "entry_blocked",
                {
                    "token": token,
                    "side": direction,
                    "reason": risk_check.reason,
                    "diagnostic_code": "RISK_VALIDATION_FAILED",
                    "risk_approved": False,
                    "order_submitted": False,
                },
            )
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        # Affordability cap split across open slots so one symbol cannot starve others.
        slots = max(1, self._risk.open_slots)
        available_cash = max(0.0, self._portfolio.cash - pending_notional)
        cash_budget = available_cash / slots
        affordable = int(cash_budget // ref_entry) if ref_entry > 0 else 0
        quantity = min(risk_check.approved_quantity, affordable)
        if affordable < risk_check.approved_quantity:
            binding.append("clamped:slot_cash_cap")

        max_alloc_notional = cur_equity * (self._risk.limits.max_capital_allocation_pct / 100.0)
        deployed_now = sum(
            p.quantity * self._last_prices.get(t, p.entry_price)
            for t, p in self._portfolio.positions.items()
        )
        rem_risk_cap = max(
            0.0, max_alloc_notional - deployed_now - pending_notional - quantity * ref_entry
        )
        audit = SizingAuditRecord(
            token=token,
            direction=direction,
            original_qty=plan.quantity,
            risk_approved_qty=risk_check.approved_quantity,
            final_qty=max(0, quantity),
            price_assumption=round(ref_entry, 4),
            proposed_notional=round(plan.quantity * ref_entry, 2),
            approved_notional=round(risk_check.approved_quantity * ref_entry, 2),
            final_notional=round(max(0, quantity) * ref_entry, 2),
            binding_constraints=tuple(binding),
            remaining_cash=round(max(0.0, available_cash - max(0, quantity) * ref_entry), 2),
            remaining_risk_capacity=round(rem_risk_cap, 2),
        )
        self._sizing_audits.append(audit)
        if audit.final_qty < audit.original_qty:
            log.info("sizing_audit", **audit.to_dict())
        self._emit("sizing_audit", audit.to_dict())

        if quantity <= 0:
            log.info(
                "entry_skipped",
                reason="insufficient_cash",
                token=token,
                side=direction,
                cash=round(self._portfolio.cash, 2),
                price=ref_entry,
            )
            self._emit(
                "entry_skipped", {"token": token, "side": direction, "reason": "insufficient_cash"}
            )
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        order_type = OrderType.MARKET
        limit_px = 0.0
        if self._use_limit_collars:
            order_type = OrderType.LIMIT
            limit_px = OrderManager.marketable_limit_price(
                side=order_side,
                reference_price=candle.close,
                bid_price=self._last_bids.get(token, 0.0),
                ask_price=self._last_asks.get(token, 0.0),
                collar_bps=self._limit_collar_bps,
            )

        idem_prefix = "short" if is_short else "buy"
        idem_key = f"{idem_prefix}:{token}:{candle.start_time.isoformat()}"
        sched_name = (
            self._cost_model.schedule_name if self._cost_model is not None else "zero_costs"
        )
        try:
            self._recent_order_timestamps.append(candle.start_time)
            managed = self._orders.submit_order(
                token,
                quantity,
                order_side,
                idempotency_key=idem_key,
                order_type=order_type,
                price=limit_px,
                reason="entry_signal",
                reference_price=candle.close,
                simulated_slippage_pct=self._slippage_pct,
                estimated_charges_fn=lambda px, q, is_buy: self._trade_cost(px, q, is_buy=is_buy),
                cost_schedule_name=sched_name,
            )
        except InvalidExecutionPriceError as exc:
            self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
            log.error("entry_invalid_execution_price", token=token, error=str(exc))
            self._emit("execution_price_validation_failed", {"token": token, "reason": str(exc)})
            self._strategy.on_position_closed(token, was_rejected=True)
            return
        except OrderAmbiguousError as exc:
            self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
            log.error("entry_order_ambiguous", token=token, error=str(exc))
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        if managed.status is OrderStatus.REJECTED or (
            managed.is_terminal and managed.filled_quantity <= 0
        ):
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        if managed.filled_quantity > 0:
            try:
                fill_price = self._validated_fill_price(managed)
            except InvalidExecutionPriceError as exc:
                self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
                log.error("entry_invalid_execution_price", token=token, error=str(exc))
                self._emit(
                    "execution_price_validation_failed", {"token": token, "reason": str(exc)}
                )
                self._strategy.on_position_closed(token, was_rejected=True)
                return
            self._apply_buy_fill(
                token=token,
                qty=managed.filled_quantity,
                fill_price=fill_price,
                ref_price=candle.close,
                stop_price=plan.stop_price,
                bar_time=candle.start_time,
                order_id=managed.broker_order_id or managed.client_order_id,
                requested_qty=managed.requested_quantity,
                managed=managed,
                position_side=direction,
            )

        if managed.is_active:
            self._pending_fills[managed.client_order_id] = _PendingOrderTrack(
                client_order_id=managed.client_order_id,
                token=token,
                side=order_side,
                booked_filled_qty=managed.filled_quantity,
                reference_price=candle.close,
                stop_price=plan.stop_price,
                bar_time=candle.start_time,
                reason="entry_signal",
                position_side=direction,
            )

    def _apply_buy_fill(
        self,
        *,
        token: str,
        qty: int,
        fill_price: float,
        ref_price: float,
        stop_price: float,
        bar_time: datetime,
        order_id: str,
        requested_qty: int,
        managed: ManagedOrder | None = None,
        position_side: str = "LONG",
    ) -> None:
        is_short = position_side.upper() == "SHORT"
        entry_cost = self._trade_cost(fill_price, qty, is_buy=not is_short)
        breakdown = self._charges_breakdown(fill_price, qty, is_buy=not is_short)
        had_pos = self._portfolio.has_position(token)
        if not had_pos:
            self._risk.open_registered()
        self._portfolio.add_to_position(
            token,
            qty,
            fill_price,
            cost=entry_cost,
            stop_price=stop_price,
            side=position_side.upper(),
        )
        self._strategy.on_entry_confirmed(token)
        self._entry_bar_time[token] = bar_time
        self._state_store.save(self._portfolio)
        is_sim = managed.is_simulated_fill if managed is not None else False
        fill_src = (
            managed.fill_source.value if managed is not None else FillSource.ACTUAL_BROKER.value
        )
        slip_pct = (
            managed.estimated_slippage_pct
            if managed is not None and is_sim
            else self._slippage_pct
            if is_sim
            else 0.0
        )
        slip_amt = (
            managed.estimated_slippage_amount
            if managed is not None
            else (abs(fill_price - ref_price) * qty if is_sim else 0.0)
        )
        self._emit(
            "position_opened",
            {
                "token": token,
                "side": position_side.upper(),
                "quantity": qty,
                "requested_quantity": requested_qty,
                "entry": fill_price,
                "reference_price": ref_price,
                "broker_average_price": (
                    managed.broker_average_price if managed is not None else fill_price
                ),
                "fill_source": fill_src,
                "is_simulated_fill": is_sim,
                "estimated_slippage_pct": slip_pct,
                "estimated_slippage_amount": slip_amt,
                "stop": stop_price,
                "cost": entry_cost,
                "estimated_charges": entry_cost if breakdown is not None else 0.0,
                "cost_schedule_name": (
                    self._cost_model.schedule_name if self._cost_model is not None else "zero_costs"
                ),
                "costs_are_estimated": self._cost_model is not None,
                "charges_breakdown": breakdown,
                "order_id": order_id,
                "equity": self._portfolio.equity({**self._last_prices, token: fill_price}),
            },
        )

    def _close_position(
        self,
        token: str,
        *,
        exit_price: float,
        reason: str,
        now: datetime | None = None,
    ) -> ManagedOrder | None:
        position = self._portfolio.positions.get(token)
        if position is None:
            return None
        ts = now or self._wall_clock()
        exit_side = OrderSide.BUY if position.is_short else OrderSide.SELL
        side_tag = "cover" if position.is_short else "sell"
        idem_key = f"{side_tag}:{token}:{reason}:{ts.isoformat()}:{position.quantity}"
        sched_name = (
            self._cost_model.schedule_name if self._cost_model is not None else "zero_costs"
        )
        try:
            self._recent_order_timestamps.append(ts)
            managed = self._orders.submit_order(
                token,
                position.quantity,
                exit_side,
                idempotency_key=idem_key,
                reason=reason,
                reference_price=exit_price,
                simulated_slippage_pct=self._slippage_pct,
                estimated_charges_fn=lambda px, q, is_buy: self._trade_cost(px, q, is_buy=is_buy),
                cost_schedule_name=sched_name,
            )
        except InvalidExecutionPriceError as exc:
            self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
            log.error("exit_invalid_execution_price", token=token, reason=reason, error=str(exc))
            self._emit(
                "execution_price_validation_failed",
                {"token": token, "reason": str(exc)},
            )
            self._emit("exit_failed", {"token": token, "reason": str(exc)})
            return None
        except OrderAmbiguousError as exc:
            log.error("exit_order_ambiguous", token=token, reason=reason, error=str(exc))
            self._emit("exit_failed", {"token": token, "reason": str(exc)})
            return None

        if managed.filled_quantity > 0:
            sell_qty = min(managed.filled_quantity, position.quantity)
            try:
                fill_price = self._validated_fill_price(managed)
            except InvalidExecutionPriceError as exc:
                self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
                log.error(
                    "exit_invalid_execution_price", token=token, reason=reason, error=str(exc)
                )
                self._emit(
                    "execution_price_validation_failed", {"token": token, "reason": str(exc)}
                )
                self._emit("exit_failed", {"token": token, "reason": str(exc)})
                return None
            self._apply_sell_fill(
                token=token,
                qty=sell_qty,
                fill_price=fill_price,
                ref_price=exit_price,
                reason=reason,
                now=ts,
                managed=managed,
            )
        else:
            self._emit(
                "exit_failed",
                {
                    "token": token,
                    "reason": managed.status_message or managed.status.value,
                    "order_id": managed.broker_order_id or managed.client_order_id,
                },
            )

        if managed.is_active:
            self._pending_fills[managed.client_order_id] = _PendingOrderTrack(
                client_order_id=managed.client_order_id,
                token=token,
                side=OrderSide.SELL,
                booked_filled_qty=managed.filled_quantity,
                reference_price=exit_price,
                stop_price=position.stop_price,
                bar_time=ts,
                reason=reason,
            )
        return managed

    def _apply_sell_fill(
        self,
        *,
        token: str,
        qty: int,
        fill_price: float,
        ref_price: float,
        reason: str,
        now: datetime,
        managed: ManagedOrder | None = None,
    ) -> None:
        position = self._portfolio.positions.get(token)
        if position is None:
            return
        sell_qty = min(qty, position.quantity)
        if sell_qty <= 0:
            return
        exit_cost = self._trade_cost(fill_price, sell_qty, is_buy=position.is_short)
        breakdown = self._charges_breakdown(fill_price, sell_qty, is_buy=position.is_short)
        is_sim = managed.is_simulated_fill if managed is not None else False
        fill_src = (
            managed.fill_source.value if managed is not None else FillSource.ACTUAL_BROKER.value
        )
        slip_pct = (
            managed.estimated_slippage_pct
            if managed is not None and is_sim
            else self._slippage_pct
            if is_sim
            else 0.0
        )
        slip_amt = (
            managed.estimated_slippage_amount
            if managed is not None
            else (abs(fill_price - ref_price) * sell_qty if is_sim else 0.0)
        )
        is_full_close = sell_qty >= position.quantity

        if is_full_close:
            pnl = self._portfolio.close(token, fill_price, cost=exit_cost)
            self._risk.record_trade(pnl, now=now, position_closed=True)
            self._strategy.on_position_closed(token, was_rejected=False)
            self._entry_bar_time.pop(token, None)
            self._state_store.save(self._portfolio)
            log.info("position_closed", token=token, pnl=round(pnl, 2), reason=reason)
            self._emit(
                "position_closed",
                {
                    "token": token,
                    "quantity": sell_qty,
                    "exit": fill_price,
                    "reference_price": ref_price,
                    "broker_average_price": (
                        managed.broker_average_price if managed is not None else fill_price
                    ),
                    "fill_source": fill_src,
                    "is_simulated_fill": is_sim,
                    "estimated_slippage_pct": slip_pct,
                    "estimated_slippage_amount": slip_amt,
                    "cost": exit_cost,
                    "estimated_charges": exit_cost if breakdown is not None else 0.0,
                    "costs_are_estimated": self._cost_model is not None,
                    "charges_breakdown": breakdown,
                    "pnl": pnl,
                    "reason": reason,
                    "equity": self._portfolio.equity(self._last_prices),
                },
            )
        else:
            pnl = self._portfolio.close_partial(token, sell_qty, fill_price, cost=exit_cost)
            self._risk.record_trade(pnl, now=now, position_closed=False)
            self._state_store.save(self._portfolio)
            log.info(
                "position_partially_closed",
                token=token,
                qty=sell_qty,
                remaining=self._portfolio.positions[token].quantity,
                pnl=round(pnl, 2),
                reason=reason,
            )
            self._emit(
                "position_partially_closed",
                {
                    "token": token,
                    "quantity": sell_qty,
                    "exit": fill_price,
                    "reference_price": ref_price,
                    "broker_average_price": (
                        managed.broker_average_price if managed is not None else fill_price
                    ),
                    "fill_source": fill_src,
                    "is_simulated_fill": is_sim,
                    "estimated_slippage_pct": slip_pct,
                    "estimated_slippage_amount": slip_amt,
                    "cost": exit_cost,
                    "estimated_charges": exit_cost if breakdown is not None else 0.0,
                    "costs_are_estimated": self._cost_model is not None,
                    "charges_breakdown": breakdown,
                    "pnl": pnl,
                    "reason": reason,
                    "equity": self._portfolio.equity(self._last_prices),
                },
            )

    def sync_open_orders(self, *, now: datetime | None = None) -> list[ManagedOrder]:
        """Poll working orders and apply any incremental fill deltas to the portfolio."""
        ts = now or self._wall_clock()
        try:
            updated = self._orders.sync_open_orders()
        except InvalidExecutionPriceError as exc:
            self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
            log.error("sync_invalid_execution_price", error=str(exc))
            self._emit("execution_price_validation_failed", {"reason": str(exc)})
            return []
        for cid, track in list(self._pending_fills.items()):
            managed = self._orders.get_managed_order(cid)
            if managed is None:
                del self._pending_fills[cid]
                continue
            delta = managed.filled_quantity - track.booked_filled_qty
            if delta > 0:
                try:
                    fill_px = self._validated_fill_price(managed)
                except InvalidExecutionPriceError as exc:
                    self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
                    log.error(
                        "sync_invalid_execution_price",
                        token=track.token,
                        client_order_id=cid,
                        error=str(exc),
                    )
                    self._emit(
                        "execution_price_validation_failed",
                        {"token": track.token, "client_order_id": cid, "reason": str(exc)},
                    )
                    continue
                if track.side is OrderSide.BUY and track.position_side == "LONG":
                    self._apply_buy_fill(
                        token=track.token,
                        qty=delta,
                        fill_price=fill_px,
                        ref_price=track.reference_price,
                        stop_price=track.stop_price,
                        bar_time=track.bar_time,
                        order_id=managed.broker_order_id or managed.client_order_id,
                        requested_qty=managed.requested_quantity,
                        managed=managed,
                        position_side="LONG",
                    )
                elif track.side is OrderSide.SELL and track.position_side == "SHORT":
                    self._apply_buy_fill(
                        token=track.token,
                        qty=delta,
                        fill_price=fill_px,
                        ref_price=track.reference_price,
                        stop_price=track.stop_price,
                        bar_time=track.bar_time,
                        order_id=managed.broker_order_id or managed.client_order_id,
                        requested_qty=managed.requested_quantity,
                        managed=managed,
                        position_side="SHORT",
                    )
                else:
                    self._apply_sell_fill(
                        token=track.token,
                        qty=delta,
                        fill_price=fill_px,
                        ref_price=track.reference_price,
                        reason=track.reason,
                        now=ts,
                        managed=managed,
                    )
                track.booked_filled_qty = managed.filled_quantity

            if managed.is_terminal:
                if (
                    track.side is OrderSide.BUY
                    and track.booked_filled_qty == 0
                    and not self._portfolio.has_position(track.token)
                ):
                    self._strategy.on_position_closed(track.token, was_rejected=True)
                del self._pending_fills[cid]
        return updated

    def flatten_all(
        self,
        marks: dict[str, float] | None = None,
        *,
        reason: str = "flatten",
        now: datetime | None = None,
    ) -> list[ManagedOrder]:
        """Close all open positions immediately at available mark or entry prices."""
        ts = now or self._wall_clock()
        mark_map = marks or self._last_prices
        results: list[ManagedOrder] = []
        for token in list(self._portfolio.positions):
            pos = self._portfolio.positions[token]
            px = mark_map.get(token, self._last_prices.get(token, pos.entry_price))
            managed = self._close_position(token, exit_price=px, reason=reason, now=ts)
            if managed is not None:
                results.append(managed)
        return results

    def reconcile(
        self,
        marks: dict[str, float] | None = None,
        *,
        now: datetime | None = None,
    ) -> BrokerReconciliationReport:
        """Verify portfolio accounting and positions against order ledger or broker."""
        ts = now or self._wall_clock()
        mark_map = marks or self._last_prices
        if self._reconcile_with_broker:
            report = self._reconciler.reconcile_with_broker(
                self._portfolio,
                self._broker,
                mark_map,
                order_manager=self._orders,
                now=ts,
            )
        else:
            report = self._reconciler.reconcile_with_order_ledger(
                self._portfolio,
                self._orders,
                mark_map,
                now=ts,
            )
        if self._monitor is not None:
            self._monitor.record_reconciliation(report)
        self._emit("reconciliation", report.to_dict())
        if not report.is_clean:
            self._risk.halt(HaltReason.RECONCILIATION_DRIFT)
        return report

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        if self._event_handler is None:
            return
        try:
            self._event_handler(event, data)
        except Exception:
            log.exception("event_handler_failed", event_name=event)
