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
from dataclasses import dataclass
from datetime import UTC, datetime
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
from broker.models import FillSource, OrderSide, OrderStatus
from risk.kill_switch import KillSwitch
from risk.limits import HaltReason
from risk.manager import RiskManager
from strategies.base import SignalType, Strategy
from strategies.indicators import ATR

log = get_logger("engine.live")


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

        # One ATR per instrument: mixing candles from different symbols into a
        # single ATR makes true range span unrelated price levels.
        self._atr_period = atr_period
        self._atrs: dict[str, ATR] = {}
        self._last_prices: dict[str, float] = {}
        self._last_tick_time: dict[str, datetime] = {}
        self._entry_bar_time: dict[str, datetime] = {}
        self._pending_fills: dict[str, _PendingOrderTrack] = {}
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

    def _on_data_anomaly(self, event: str, data: dict[str, Any]) -> None:
        self._emit(event, data)

    def warmup(self, candles: list[Candle]) -> None:
        """Prime indicators and strategy state from historical candles."""
        for candle in candles:
            token = candle.instrument_token
            atr = self._atrs.setdefault(token, ATR(self._atr_period))
            atr.update(candle.high, candle.low, candle.close)
            self._strategy.on_candle(candle)  # signals intentionally discarded
        by_token: dict[str, int] = {}
        for candle in candles:
            by_token[candle.instrument_token] = by_token.get(candle.instrument_token, 0) + 1
        for token, count in by_token.items():
            atr_value = self._atrs[token].value
            log.info(
                "warmup_complete",
                token=token,
                candles=count,
                atr=round(atr_value, 2) if atr_value is not None else None,
            )
            self._emit(
                "warmup",
                {
                    "token": token,
                    "candles": count,
                    "atr": round(atr_value, 2) if atr_value is not None else None,
                },
            )

    def on_tick(
        self,
        instrument_token: str,
        last_price: float,
        volume: int,
        timestamp: datetime,
    ) -> None:
        """Feed a tick into stops, EOD/kill-switch guards, and the candle aggregator."""
        if not math.isfinite(last_price) or last_price <= 0 or volume < 0:
            self._emit(
                "invalid_tick",
                {"token": instrument_token, "price": last_price, "volume": volume},
            )
            return

        self._last_prices[instrument_token] = last_price
        self._last_tick_time[instrument_token] = timestamp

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

    def _check_stop(
        self, token: str, last_price: float, *, now: datetime | None = None
    ) -> None:
        position = self._portfolio.positions.get(token)
        if position is None:
            return
        if last_price <= position.stop_price:
            self._emit(
                "stop_triggered",
                {"token": token, "last_price": last_price, "stop": position.stop_price},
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
            candidate_stop = candle.high - self._risk.atr_multiple * atr_value
            if candidate_stop > pos.stop_price:
                pos.stop_price = candidate_stop
                self._state_store.save(self._portfolio)
                self._emit(
                    "trailing_stop_updated",
                    {"token": token, "stop": round(candidate_stop, 4)},
                )

        signal = self._strategy.on_candle(candle)

        log.info(
            "candle",
            token=token,
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            atr=round(atr_value, 2) if atr_value is not None else None,
            signal=signal.type.value,
            in_position=self._portfolio.has_position(token),
        )
        self._emit(
            "candle",
            {
                "token": token,
                "start_time": candle.start_time,
                "open": candle.open,
                "high": candle.high,
                "low": candle.low,
                "close": candle.close,
                "volume": candle.volume,
                "atr": round(atr_value, 2) if atr_value is not None else None,
                "signal": signal.type.value,
                "signal_reason": signal.reason,
            },
        )

        if signal.type is SignalType.ENTER_LONG and not self._portfolio.has_position(token):
            if self._enforce_eod_square_off and is_at_or_after_square_off(
                candle.start_time, self._session_config
            ):
                self._emit(
                    "entry_skipped",
                    {"token": token, "reason": "eod_square_off_window"},
                )
                self._strategy.on_position_closed(token, was_rejected=True)
                return
            self._emit(
                "entry_signal",
                {"token": token, "price": signal.price, "signal_reason": signal.reason},
            )
            self._enter_long(candle, atr_value)
        elif signal.type is SignalType.EXIT_LONG and self._portfolio.has_position(token):
            self._emit(
                "exit_signal",
                {"token": token, "price": signal.price, "signal_reason": signal.reason},
            )
            self._close_position(
                token, exit_price=candle.close, reason="signal", now=candle.start_time
            )
        elif signal.type is SignalType.EXIT_LONG:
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
        token = candle.instrument_token
        if atr_value is None:
            log.warning("entry_skipped", reason="ATR unavailable")
            self._emit("entry_skipped", {"token": token, "reason": "ATR unavailable"})
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        if not self._risk.approve_entry(now=candle.start_time):
            reason = self._risk.halt_reason.value
            log.info("entry_blocked", reason=reason)
            self._emit("entry_blocked", {"token": token, "reason": reason})
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        plan = self._risk.size_position(
            entry_price=candle.close, atr=atr_value, is_long=True, now=candle.start_time
        )
        self._emit(
            "position_plan",
            {
                "token": token,
                "approved": plan.approved,
                "quantity": plan.quantity,
                "stop": plan.stop_price,
                "reason": plan.reason,
            },
        )
        if not plan.approved or plan.quantity <= 0:
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        ref_entry = candle.close * (1.0 + self._slippage_pct)
        risk_check = self._risk.validate_order(
            instrument_token=token,
            side="BUY",
            quantity=plan.quantity,
            price=ref_entry,
            stop_price=plan.stop_price,
            equity=self._portfolio.equity(self._last_prices),
            open_positions=self._portfolio.positions,
            marks=self._last_prices,
            now=candle.start_time,
            data_timestamp=self._last_tick_time.get(token, candle.start_time),
            wall_clock_now=self._wall_clock(),
            candle_volume=candle.volume,
        )
        if not risk_check.approved or risk_check.approved_quantity <= 0:
            log.info("entry_blocked", token=token, reason=risk_check.reason)
            self._emit("entry_blocked", {"token": token, "reason": risk_check.reason})
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        # Affordability cap split across open slots so one symbol cannot starve others.
        slots = max(1, self._risk.open_slots)
        cash_budget = self._portfolio.cash / slots
        affordable = int(cash_budget // ref_entry) if ref_entry > 0 else 0
        quantity = min(risk_check.approved_quantity, affordable)
        if quantity <= 0:
            log.info(
                "entry_skipped",
                reason="insufficient_cash",
                token=token,
                cash=round(self._portfolio.cash, 2),
                price=ref_entry,
            )
            self._emit("entry_skipped", {"token": token, "reason": "insufficient_cash"})
            self._strategy.on_position_closed(token, was_rejected=True)
            return

        idem_key = f"buy:{token}:{candle.start_time.isoformat()}"
        try:
            managed = self._orders.submit_order(
                token,
                quantity,
                OrderSide.BUY,
                idempotency_key=idem_key,
                reason="entry_signal",
                reference_price=candle.close,
                simulated_slippage_pct=self._slippage_pct,
                estimated_charges_fn=lambda px, q, is_buy: self._trade_cost(
                    px, q, is_buy=is_buy
                ),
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
            )

        if managed.is_active:
            self._pending_fills[managed.client_order_id] = _PendingOrderTrack(
                client_order_id=managed.client_order_id,
                token=token,
                side=OrderSide.BUY,
                booked_filled_qty=managed.filled_quantity,
                reference_price=candle.close,
                stop_price=plan.stop_price,
                bar_time=candle.start_time,
                reason="entry_signal",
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
    ) -> None:
        entry_cost = self._trade_cost(fill_price, qty, is_buy=True)
        breakdown = self._charges_breakdown(fill_price, qty, is_buy=True)
        had_pos = self._portfolio.has_position(token)
        if not had_pos:
            self._risk.open_registered()
        self._portfolio.add_to_position(
            token,
            qty,
            fill_price,
            cost=entry_cost,
            stop_price=stop_price,
        )
        self._entry_bar_time[token] = bar_time
        self._state_store.save(self._portfolio)
        is_sim = managed.is_simulated_fill if managed is not None else False
        fill_src = (
            managed.fill_source.value if managed is not None else FillSource.ACTUAL_BROKER.value
        )
        slip_pct = (
            managed.estimated_slippage_pct
            if managed is not None and is_sim
            else self._slippage_pct if is_sim else 0.0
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
        idem_key = f"sell:{token}:{reason}:{ts.isoformat()}:{position.quantity}"
        try:
            managed = self._orders.submit_order(
                token,
                position.quantity,
                OrderSide.SELL,
                idempotency_key=idem_key,
                reason=reason,
                reference_price=exit_price,
                simulated_slippage_pct=self._slippage_pct,
                estimated_charges_fn=lambda px, q, is_buy: self._trade_cost(
                    px, q, is_buy=is_buy
                ),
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
        exit_cost = self._trade_cost(fill_price, sell_qty, is_buy=False)
        breakdown = self._charges_breakdown(fill_price, sell_qty, is_buy=False)
        is_sim = managed.is_simulated_fill if managed is not None else False
        fill_src = (
            managed.fill_source.value if managed is not None else FillSource.ACTUAL_BROKER.value
        )
        slip_pct = (
            managed.estimated_slippage_pct
            if managed is not None and is_sim
            else self._slippage_pct if is_sim else 0.0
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
                if track.side is OrderSide.BUY:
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
