"""Tests for NSE trading session calendar and boundary helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime

from backtesting.session import (
    NSE_SESSION,
    is_at_or_after_square_off,
    is_in_session,
    is_trading_day,
    session_date,
    to_session_tz,
)


def test_ist_conversion_and_session_date() -> None:
    # 03:45 UTC == 09:15 IST; 18:45 UTC on Jul 13 == 00:15 IST on Jul 14.
    dt_open = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    assert to_session_tz(dt_open).hour == 9
    assert to_session_tz(dt_open).minute == 15
    assert session_date(dt_open) == date(2026, 7, 13)

    dt_late_utc = datetime(2026, 7, 13, 18, 45, tzinfo=UTC)
    assert session_date(dt_late_utc) == date(2026, 7, 14)


def test_weekends_and_nse_holidays() -> None:
    assert is_trading_day(date(2026, 7, 13)) is True   # Monday
    assert is_trading_day(date(2026, 7, 11)) is False  # Saturday
    assert is_trading_day(date(2026, 7, 12)) is False  # Sunday
    assert is_trading_day(date(2026, 1, 26)) is False  # Republic Day
    assert is_trading_day(date(2026, 10, 2)) is False  # Gandhi Jayanti


def test_session_hours_and_square_off() -> None:
    before_open = datetime(2026, 7, 13, 3, 40, tzinfo=UTC)     # 09:10 IST
    at_open = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)         # 09:15 IST
    at_sq_off = datetime(2026, 7, 13, 9, 45, tzinfo=UTC)       # 15:15 IST
    at_close = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)        # 15:30 IST

    assert is_in_session(before_open, NSE_SESSION) is False
    assert is_in_session(at_open, NSE_SESSION) is True
    assert is_in_session(at_sq_off, NSE_SESSION) is True
    assert is_in_session(at_close, NSE_SESSION) is False

    assert is_at_or_after_square_off(at_open, NSE_SESSION) is False
    assert is_at_or_after_square_off(at_sq_off, NSE_SESSION) is True
