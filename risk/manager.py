"""RiskManager: single entry point tying sizing and limits together.

The engine asks the RiskManager two questions:
1. May I open a position now? -> approve_entry()
2. If so, how many shares, and where is the stop? -> size_position()
and reports outcomes back via record_trade().

``now`` is passed by the caller (candle/tick time) so loss-streak cooldowns
work identically in live trading and in backtests replaying historical time.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from risk.kill_switch import KillSwitch
from risk.limits import HaltReason, RiskLimitChecker, RiskLimits, RiskState
from risk.sizing import atr_stop_price, fixed_fractional_quantity


@dataclass(slots=True)
class SizingConfig:
    risk_per_trade_pct: float = 1.0
    atr_multiple: float = 2.0
    # Volatility targeting: when the instrument's ATR%-of-price exceeds this
    # target, risk budget scales down proportionally (never up past 1x), so a
    # wild tape risks fewer rupees per trade than a calm one. 0 disables.
    target_atr_pct: float = 0.0


@dataclass(slots=True)
class PositionPlan:
    quantity: int
    stop_price: float
    approved: bool
    reason: str = ""


@dataclass(slots=True, frozen=True)
class OrderCheckResult:
    """Result of deterministic pre-trade order risk validation."""

    approved: bool
    approved_quantity: int
    reason: str = ""
    warnings: tuple[str, ...] = ()


def _as_utc(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _pos_qty(pos: Any) -> int:
    if isinstance(pos, Mapping):
        return int(pos.get("quantity", 0))
    return int(getattr(pos, "quantity", 0))


def _pos_entry_price(pos: Any) -> float:
    if isinstance(pos, Mapping):
        return float(pos.get("entry_price", 0.0))
    return float(getattr(pos, "entry_price", 0.0))


class RiskManager:
    def __init__(
        self,
        starting_equity: float,
        limits: RiskLimits | None = None,
        sizing: SizingConfig | None = None,
        *,
        kill_switch: KillSwitch | None = None,
        sector_map: Mapping[str, str] | None = None,
    ) -> None:
        self._checker = RiskLimitChecker(limits or RiskLimits())
        self._sizing = sizing or SizingConfig()
        self._kill_switch = kill_switch
        self._sector_map: dict[str, str] = dict(sector_map or {})
        self.state = RiskState(starting_equity=starting_equity, equity=starting_equity)

    @property
    def limits(self) -> RiskLimits:
        return self._checker.limits

    @property
    def kill_switch(self) -> KillSwitch | None:
        return self._kill_switch

    @kill_switch.setter
    def kill_switch(self, ks: KillSwitch | None) -> None:
        self._kill_switch = ks

    @property
    def sector_map(self) -> dict[str, str]:
        return self._sector_map

    def halt(self, reason: HaltReason) -> None:
        """Engage a deterministic external halt (e.g. reconciliation drift)."""
        self._checker.trigger_external_halt(self.state, reason)

    def approve_entry(
        self,
        now: datetime | None = None,
        *,
        unrealized_pnl: float = 0.0,
        estimated_exit_costs: float = 0.0,
    ) -> bool:
        if self._kill_switch is not None and self._kill_switch.is_engaged():
            self.state.halt_reason = HaltReason.KILL_SWITCH
            return False
        return self._checker.can_open(
            self.state,
            now,
            unrealized_pnl=unrealized_pnl,
            estimated_exit_costs=estimated_exit_costs,
        )

    def size_position(
        self,
        *,
        entry_price: float,
        atr: float,
        is_long: bool = True,
        now: datetime | None = None,
    ) -> PositionPlan:
        """Compute a stop from ATR and a quantity from fixed-fractional risk."""
        if not self.approve_entry(now=now):
            return PositionPlan(0, 0.0, approved=False, reason=self.state.halt_reason.value)
        stop = atr_stop_price(
            entry_price=entry_price,
            atr=atr,
            atr_multiple=self._sizing.atr_multiple,
            is_long=is_long,
        )
        limits = self._checker.limits
        risk_pct = self._sizing.risk_per_trade_pct
        if limits.max_risk_per_trade_pct_hard > 0:
            risk_pct = min(risk_pct, limits.max_risk_per_trade_pct_hard)
        if self._sizing.target_atr_pct > 0 and entry_price > 0:
            atr_pct = (atr / entry_price) * 100.0
            if atr_pct > self._sizing.target_atr_pct:
                # Scale risk down toward the vol target; never lever up.
                risk_pct *= self._sizing.target_atr_pct / atr_pct
        qty = fixed_fractional_quantity(
            equity=self.state.equity,
            risk_per_trade_pct=risk_pct,
            entry_price=entry_price,
            stop_price=stop,
        )
        per_share_risk = abs(entry_price - stop)
        if limits.max_risk_per_trade_amount > 0 and per_share_risk > 0:
            max_risk_qty = int(limits.max_risk_per_trade_amount // per_share_risk)
            qty = min(qty, max_risk_qty)
        if qty <= 0:
            return PositionPlan(0, stop, approved=False, reason="zero_quantity")
        return PositionPlan(qty, stop, approved=True)

    def validate_order(
        self,
        *,
        instrument_token: str,
        side: str,
        quantity: int,
        price: float,
        stop_price: float = 0.0,
        equity: float | None = None,
        open_positions: Mapping[str, Any] | None = None,
        marks: Mapping[str, float] | None = None,
        now: datetime | None = None,
        data_timestamp: datetime | None = None,
        wall_clock_now: datetime | None = None,
        candle_volume: int | None = None,
        unrealized_pnl: float = 0.0,
        estimated_exit_costs: float = 0.0,
        pending_order_notional: float = 0.0,
        is_risk_reducing: bool = False,
        is_opening: bool = False,
        recent_order_timestamps: Sequence[datetime] | None = None,
        correlated_exposure_notional: float = 0.0,
    ) -> OrderCheckResult:
        """Validate a prospective order against exposure, liquidity, loss, and data-age limits.

        Risk-reducing orders (SELL closing long, or BUY covering short with
        ``is_risk_reducing=True``) are always approved (when qty > 0 and price > 0)
        so open positions are never trapped during halts or kill-switch events.
        New SHORT entries pass ``is_opening=True`` so every risk cap & KillSwitch applies.
        """
        if quantity <= 0 or not math.isfinite(price) or price <= 0:
            return OrderCheckResult(False, 0, reason="invalid_order_params")

        limits = self._checker.limits
        positions = open_positions or {}
        existing_pos = positions.get(instrument_token)
        existing_side = str(
            existing_pos.get("side", "LONG")
            if isinstance(existing_pos, Mapping)
            else getattr(existing_pos, "side", "LONG")
        ).upper() if existing_pos is not None else "LONG"
        existing_qty = _pos_qty(existing_pos) if existing_pos is not None else 0
        side_up = side.upper()
        reduces_existing = (not is_opening) and (
            is_risk_reducing
            or (side_up == "SELL" and existing_side != "SHORT")
            or (existing_qty > 0 and side_up == "BUY" and existing_side == "SHORT")
        )
        if reduces_existing:
            if limits.max_order_quantity > 0 and quantity > limits.max_order_quantity:
                return OrderCheckResult(
                    True,
                    limits.max_order_quantity,
                    warnings=("clamped:max_order_quantity",),
                )
            return OrderCheckResult(True, quantity)

        if not self.approve_entry(
            now=now,
            unrealized_pnl=unrealized_pnl,
            estimated_exit_costs=estimated_exit_costs,
        ):
            return OrderCheckResult(False, 0, reason=self.state.halt_reason.value)
        if limits.max_orders_per_minute > 0 and recent_order_timestamps is not None:
            ref_ts = _as_utc(now or wall_clock_now or datetime.now(UTC))
            cutoff = ref_ts - timedelta(seconds=60)
            recent_count = sum(1 for t in recent_order_timestamps if _as_utc(t) >= cutoff)
            if recent_count >= limits.max_orders_per_minute:
                return OrderCheckResult(False, 0, reason="order_rate_limit")
        if limits.max_data_age_seconds > 0 and data_timestamp is not None:
            ref_clock = _as_utc(wall_clock_now or datetime.now(UTC))
            age_sec = (ref_clock - _as_utc(data_timestamp)).total_seconds()
            if age_sec > limits.max_data_age_seconds:
                self.state.halt_reason = HaltReason.STALE_DATA
                return OrderCheckResult(False, 0, reason=HaltReason.STALE_DATA.value)

        if (
            limits.min_candle_volume > 0
            and candle_volume is not None
            and candle_volume < limits.min_candle_volume
        ):
            return OrderCheckResult(False, 0, reason="low_liquidity_volume")

        if (
            limits.min_avg_turnover > 0
            and candle_volume is not None
            and candle_volume * price < limits.min_avg_turnover
        ):
            return OrderCheckResult(False, 0, reason="low_liquidity_turnover")

        eff_equity = equity if equity is not None else self.state.equity
        if eff_equity <= 0:
            return OrderCheckResult(False, 0, reason="non_positive_equity")

        approved_qty = quantity
        warnings: list[str] = []
        binding_reason = ""

        if limits.max_order_quantity > 0 and approved_qty > limits.max_order_quantity:
            approved_qty = limits.max_order_quantity
            warnings.append("clamped:max_order_quantity")
            binding_reason = "max_order_quantity"

        if limits.max_risk_per_trade_amount > 0 and stop_price > 0:
            per_share_risk = abs(price - stop_price)
            if per_share_risk > 0:
                max_risk_qty = int((limits.max_risk_per_trade_amount + 1e-9) // per_share_risk)
                if max_risk_qty < approved_qty:
                    approved_qty = max_risk_qty
                    warnings.append("clamped:max_risk_per_trade_amount")
                    binding_reason = "max_risk_per_trade_amount"

        positions = open_positions or {}
        mark_map = marks or {}
        active_pos_count = sum(1 for p in positions.values() if _pos_qty(p) > 0)
        existing_pos = positions.get(instrument_token)
        existing_qty = _pos_qty(existing_pos) if existing_pos is not None else 0
        if (
            limits.max_open_positions > 0
            and existing_qty <= 0
            and active_pos_count >= limits.max_open_positions
        ):
            return OrderCheckResult(False, 0, reason=HaltReason.MAX_OPEN_POSITIONS.value)

        # Single-position exposure limit.
        if 0 < limits.max_position_exposure_pct < 100.0:
            pos = positions.get(instrument_token)
            existing_notional = 0.0
            if pos is not None:
                mark = mark_map.get(instrument_token, _pos_entry_price(pos) or price)
                existing_notional = max(0.0, _pos_qty(pos) * mark)
            max_pos_notional = eff_equity * (limits.max_position_exposure_pct / 100.0)
            remaining = max(0.0, max_pos_notional - existing_notional)
            cap_qty = int((remaining + 1e-9) // price)
            if cap_qty < approved_qty:
                approved_qty = cap_qty
                warnings.append("clamped:max_position_exposure")
                binding_reason = "max_position_exposure"

        # Total portfolio capital allocation limit (incl. pending orders).
        if 0 < limits.max_capital_allocation_pct < 100.0:
            total_notional = sum(
                max(0.0, _pos_qty(p) * mark_map.get(tok, _pos_entry_price(p) or price))
                for tok, p in positions.items()
            ) + max(0.0, pending_order_notional)
            max_alloc = eff_equity * (limits.max_capital_allocation_pct / 100.0)
            remaining = max(0.0, max_alloc - total_notional)
            cap_qty = int((remaining + 1e-9) // price)
            if cap_qty < approved_qty:
                approved_qty = cap_qty
                warnings.append("clamped:max_capital_allocation")
                binding_reason = "max_capital_allocation"

        # Correlation cluster exposure limit (optional).
        if (
            0 < limits.max_correlation_cluster_exposure_pct < 100.0
            and correlated_exposure_notional > 0
        ):
            max_corr = eff_equity * (limits.max_correlation_cluster_exposure_pct / 100.0)
            remaining = max(0.0, max_corr - correlated_exposure_notional)
            cap_qty = int((remaining + 1e-9) // price)
            if cap_qty < approved_qty:
                approved_qty = cap_qty
                warnings.append("clamped:max_correlation_cluster_exposure")
                binding_reason = "max_correlation_cluster_exposure"

        # Sector exposure limit (if token belongs to a known sector).
        sector = self._sector_map.get(instrument_token)
        if sector is not None and 0 < limits.max_sector_exposure_pct < 100.0:
            sector_notional = sum(
                max(0.0, _pos_qty(p) * mark_map.get(tok, _pos_entry_price(p) or price))
                for tok, p in positions.items()
                if self._sector_map.get(tok) == sector
            )
            max_sector = eff_equity * (limits.max_sector_exposure_pct / 100.0)
            remaining = max(0.0, max_sector - sector_notional)
            cap_qty = int((remaining + 1e-9) // price)
            if cap_qty < approved_qty:
                approved_qty = cap_qty
                warnings.append("clamped:max_sector_exposure")
                binding_reason = "max_sector_exposure"

        if approved_qty <= 0:
            return OrderCheckResult(
                False,
                0,
                reason=binding_reason or "exposure_limit",
                warnings=tuple(warnings),
            )
        return OrderCheckResult(True, approved_qty, warnings=tuple(warnings))

    def open_registered(self) -> None:
        self.state.open_positions += 1

    @property
    def atr_multiple(self) -> float:
        """Stop distance in ATRs; engines reuse it for trailing exits."""
        return self._sizing.atr_multiple

    @property
    def open_slots(self) -> int:
        """How many more positions may be opened under the concurrency limit."""
        return max(0, self._checker.limits.max_open_positions - self.state.open_positions)

    def record_trade(
        self, pnl: float, now: datetime | None = None, *, position_closed: bool = True
    ) -> None:
        if position_closed:
            self.state.open_positions = max(0, self.state.open_positions - 1)
        self._checker.register_trade_result(
            self.state, pnl, now, count_streak=position_closed
        )

    @property
    def halted(self) -> bool:
        return self.state.halted or (
            self._kill_switch is not None and self._kill_switch.is_engaged()
        )

    @property
    def halt_reason(self) -> HaltReason:
        if self._kill_switch is not None and self._kill_switch.is_engaged():
            return HaltReason.KILL_SWITCH
        return self.state.halt_reason
