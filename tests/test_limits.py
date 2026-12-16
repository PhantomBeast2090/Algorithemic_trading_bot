"""Tests for risk limits and circuit breakers."""

from __future__ import annotations

from risk.limits import HaltReason, RiskLimitChecker, RiskLimits, RiskState


def _state(equity: float = 10_000) -> RiskState:
    return RiskState(starting_equity=equity, equity=equity)


def test_daily_loss_halts() -> None:
    checker = RiskLimitChecker(RiskLimits(max_daily_loss_pct=3.0))
    state = _state()
    checker.register_trade_result(state, -350)  # 3.5% loss > 3% limit
    assert state.halted
    assert state.halt_reason is HaltReason.DAILY_LOSS
    assert checker.can_open(state) is False


def test_consecutive_losses_halts() -> None:
    checker = RiskLimitChecker(RiskLimits(max_consecutive_losses=3, max_daily_loss_pct=100))
    state = _state()
    for _ in range(3):
        checker.register_trade_result(state, -10)
    assert state.halted
    assert state.halt_reason is HaltReason.CONSECUTIVE_LOSSES


def test_win_resets_consecutive_losses() -> None:
    checker = RiskLimitChecker(RiskLimits(max_consecutive_losses=3, max_daily_loss_pct=100))
    state = _state()
    checker.register_trade_result(state, -10)
    checker.register_trade_result(state, -10)
    checker.register_trade_result(state, 50)  # win resets the streak
    assert state.consecutive_losses == 0
    assert not state.halted


def test_max_open_positions_blocks_entry() -> None:
    checker = RiskLimitChecker(RiskLimits(max_open_positions=2, max_daily_loss_pct=100))
    state = _state()
    state.open_positions = 2
    assert checker.can_open(state) is False
    assert state.halt_reason is HaltReason.MAX_OPEN_POSITIONS


def test_loss_streak_cooldown_expires_and_resumes() -> None:
    from datetime import UTC, datetime, timedelta

    checker = RiskLimitChecker(
        RiskLimits(max_consecutive_losses=3, max_daily_loss_pct=100, cooldown_minutes=15)
    )
    state = _state()
    t0 = datetime(2026, 7, 17, 10, 0, tzinfo=UTC)
    for _ in range(3):
        checker.register_trade_result(state, -10, now=t0)
    assert state.halted
    assert state.halt_reason is HaltReason.CONSECUTIVE_LOSSES
    assert state.cooldown_until == t0 + timedelta(minutes=15)

    # Still inside the cooldown window: entries stay blocked.
    assert checker.can_open(state, now=t0 + timedelta(minutes=5)) is False
    # After the window: entries resume and the streak resets.
    assert checker.can_open(state, now=t0 + timedelta(minutes=16)) is True
    assert state.consecutive_losses == 0
    assert not state.halted


def test_loss_streak_without_clock_stays_halted() -> None:
    # No `now` passed (legacy callers): behaviour degrades to the old hard halt.
    checker = RiskLimitChecker(
        RiskLimits(max_consecutive_losses=2, max_daily_loss_pct=100)
    )
    state = _state()
    checker.register_trade_result(state, -10)
    checker.register_trade_result(state, -10)
    assert state.halted
    assert checker.can_open(state) is False


def test_daily_loss_halt_is_hard_same_day_but_resets_next_session() -> None:
    from datetime import UTC, datetime, timedelta

    checker = RiskLimitChecker(RiskLimits(max_daily_loss_pct=3.0, cooldown_minutes=1))
    state = _state()
    # 2026-07-17 10:00 IST = 04:30 UTC
    t0 = datetime(2026, 7, 17, 4, 30, tzinfo=UTC)
    checker.register_trade_result(state, -350, now=t0)
    assert state.halt_reason is HaltReason.DAILY_LOSS
    # Hours later on the SAME IST trading day: daily-loss halt does not resume.
    assert checker.can_open(state, now=t0 + timedelta(hours=3)) is False

    # Next IST trading day (2026-07-18 09:15 IST = 03:45 UTC): daily loss resets!
    next_day = datetime(2026, 7, 18, 3, 45, tzinfo=UTC)
    assert checker.can_open(state, now=next_day) is True
    assert state.daily_realized_pnl == 0.0
    assert not state.halted


def test_max_drawdown_never_resets_across_sessions() -> None:
    from datetime import UTC, datetime, timedelta

    checker = RiskLimitChecker(
        RiskLimits(max_daily_loss_pct=50.0, max_drawdown_pct=10.0)
    )
    state = _state(10_000)
    t0 = datetime(2026, 7, 17, 4, 30, tzinfo=UTC)
    checker.register_trade_result(state, -1_200, now=t0)
    assert state.halt_reason is HaltReason.MAX_DRAWDOWN
    assert checker.can_open(state, now=t0 + timedelta(days=1)) is False


def test_external_halt_and_partial_trade_pnl_without_streak_increment() -> None:
    checker = RiskLimitChecker(RiskLimits(max_consecutive_losses=2, max_daily_loss_pct=50.0))
    state = _state(10_000)

    # Partial closes update PnL/equity without counting toward consecutive loss streak twice.
    checker.register_trade_result(state, -50, count_streak=False)
    checker.register_trade_result(state, -50, count_streak=False)
    assert state.consecutive_losses == 0
    assert not state.halted
    assert state.realized_pnl == -100

    checker.trigger_external_halt(state, HaltReason.RECONCILIATION_DRIFT)
    assert state.halted
    assert state.halt_reason is HaltReason.RECONCILIATION_DRIFT
    assert checker.can_open(state) is False
