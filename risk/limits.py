"""Risk limits and circuit breakers.

Tracks per-session state (daily realized PnL, cumulative equity peak, consecutive
losses) and decides whether new trades are allowed. Used by both backtest and
live engines so capital-preservation rules are identical everywhere.

Halt semantics:
- ``DAILY_LOSS`` is evaluated against the current IST trading session's starting
  equity and automatically resets on the next NSE trading day.
- ``CONSECUTIVE_LOSSES`` triggers a timed cooldown (``cooldown_minutes``) and
  resets on cooldown expiry or on the next trading day.
- ``MAX_DRAWDOWN`` from peak equity is a HARD halt across sessions (never
  auto-cleared).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")


def _session_day_ist(now: datetime) -> date:
    aware = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return aware.astimezone(_IST).date()


class HaltReason(StrEnum):
    NONE = "NONE"
    DAILY_LOSS = "DAILY_LOSS"
    MAX_DRAWDOWN = "MAX_DRAWDOWN"
    CONSECUTIVE_LOSSES = "CONSECUTIVE_LOSSES"
    MAX_OPEN_POSITIONS = "MAX_OPEN_POSITIONS"
    KILL_SWITCH = "KILL_SWITCH"
    STALE_DATA = "STALE_DATA"
    RECONCILIATION_DRIFT = "RECONCILIATION_DRIFT"


@dataclass(slots=True)
class RiskLimits:
    max_daily_loss_pct: float = 3.0
    max_drawdown_pct: float = 10.0
    max_consecutive_losses: int = 4
    max_open_positions: int = 3
    cooldown_minutes: float = 15.0  # loss-streak pause before entries resume
    max_position_exposure_pct: float = 100.0
    max_sector_exposure_pct: float = 100.0
    max_capital_allocation_pct: float = 100.0
    max_order_quantity: int = 0  # 0 disables fixed-share cap
    min_candle_volume: int = 0  # 0 disables min-volume liquidity filter
    min_avg_turnover: float = 0.0  # 0.0 disables INR notional liquidity filter
    max_data_age_seconds: float = 0.0  # 0.0 disables stale-quote protection
    max_risk_per_trade_amount: float = 0.0  # 0.0 disables hard rupee risk cap
    max_risk_per_trade_pct_hard: float = 5.0  # absolute hard % ceiling per trade
    max_orders_per_minute: int = 0  # 0 disables per-minute order rate limit
    max_correlation_cluster_exposure_pct: float = 100.0  # 100 disables cluster cap


@dataclass(slots=True)
class RiskState:
    starting_equity: float
    equity: float
    peak_equity: float = field(init=False)
    daily_starting_equity: float = field(init=False)
    realized_pnl: float = 0.0
    daily_realized_pnl: float = 0.0
    current_session_date: date | None = None
    consecutive_losses: int = 0
    open_positions: int = 0
    halted: bool = False
    halt_reason: HaltReason = HaltReason.NONE
    cooldown_until: datetime | None = None

    def __post_init__(self) -> None:
        self.peak_equity = self.starting_equity
        self.daily_starting_equity = self.equity


class RiskLimitChecker:
    """Evaluates limits against the current risk state."""

    def __init__(self, limits: RiskLimits) -> None:
        self._limits = limits

    @property
    def limits(self) -> RiskLimits:
        return self._limits

    def register_trade_result(
        self,
        state: RiskState,
        pnl: float,
        now: datetime | None = None,
        *,
        count_streak: bool = True,
    ) -> None:
        """Update state after a trade closes (or partially closes)."""
        self._maybe_roll_session(state, now)
        state.realized_pnl += pnl
        state.daily_realized_pnl += pnl
        state.equity += pnl
        state.peak_equity = max(state.peak_equity, state.equity)
        if count_streak:
            if pnl < 0:
                state.consecutive_losses += 1
            else:
                state.consecutive_losses = 0
        self._evaluate(state, now)

    def trigger_external_halt(self, state: RiskState, reason: HaltReason) -> None:
        """Trigger a hard operational halt (e.g. reconciliation drift)."""
        state.halted = True
        state.halt_reason = reason

    def can_open(
        self,
        state: RiskState,
        now: datetime | None = None,
        *,
        unrealized_pnl: float = 0.0,
        estimated_exit_costs: float = 0.0,
    ) -> bool:
        """Return True if a new position may be opened right now."""
        self._maybe_roll_session(state, now)
        self._maybe_end_cooldown(state, now)
        self._evaluate(
            state,
            now,
            unrealized_pnl=unrealized_pnl,
            estimated_exit_costs=estimated_exit_costs,
        )
        if state.halted:
            return False
        if state.open_positions >= self._limits.max_open_positions:
            state.halt_reason = HaltReason.MAX_OPEN_POSITIONS
            return False
        state.halt_reason = HaltReason.NONE
        return True

    def _maybe_roll_session(self, state: RiskState, now: datetime | None) -> None:
        """Reset daily-scoped counters when ``now`` crosses into a new IST day."""
        if now is None:
            return
        day = _session_day_ist(now)
        if state.current_session_date is None:
            state.current_session_date = day
            state.daily_starting_equity = state.equity
            return
        if day == state.current_session_date:
            return
        state.current_session_date = day
        state.daily_realized_pnl = 0.0
        state.daily_starting_equity = state.equity
        state.consecutive_losses = 0
        state.cooldown_until = None
        if state.halted and state.halt_reason in {
            HaltReason.DAILY_LOSS,
            HaltReason.CONSECUTIVE_LOSSES,
        }:
            state.halted = False
            state.halt_reason = HaltReason.NONE

    def _maybe_end_cooldown(self, state: RiskState, now: datetime | None) -> None:
        """Auto-resume after a loss-streak cooldown expires (streak resets)."""
        if (
            state.halted
            and state.halt_reason is HaltReason.CONSECUTIVE_LOSSES
            and now is not None
            and state.cooldown_until is not None
            and now >= state.cooldown_until
        ):
            state.halted = False
            state.halt_reason = HaltReason.NONE
            state.consecutive_losses = 0
            state.cooldown_until = None

    def _evaluate(
        self,
        state: RiskState,
        now: datetime | None = None,
        *,
        unrealized_pnl: float = 0.0,
        estimated_exit_costs: float = 0.0,
    ) -> None:
        # Daily loss limit (realized + unrealized - est exit costs). Resets on new day.
        denom = (
            state.daily_starting_equity
            if state.daily_starting_equity > 0
            else state.starting_equity
        )
        effective_daily_pnl = (
            state.daily_realized_pnl + unrealized_pnl - max(0.0, estimated_exit_costs)
        )
        daily_loss_pct = (-effective_daily_pnl / denom * 100.0) if denom > 0 else 0.0
        if daily_loss_pct >= self._limits.max_daily_loss_pct:
            state.halted = True
            state.halt_reason = HaltReason.DAILY_LOSS
            return
        # Max drawdown from peak (including unrealized losses). Hard halt across sessions.
        effective_equity = state.equity + unrealized_pnl - max(0.0, estimated_exit_costs)
        if state.peak_equity > 0:
            dd_pct = (state.peak_equity - effective_equity) / state.peak_equity * 100.0
            if dd_pct >= self._limits.max_drawdown_pct:
                state.halted = True
                state.halt_reason = HaltReason.MAX_DRAWDOWN
                return
        # Consecutive-loss circuit breaker: timed cooldown, not a day-killer.
        if state.consecutive_losses >= self._limits.max_consecutive_losses:
            state.halted = True
            state.halt_reason = HaltReason.CONSECUTIVE_LOSSES
            if now is not None and state.cooldown_until is None:
                state.cooldown_until = now + timedelta(
                    minutes=self._limits.cooldown_minutes
                )
