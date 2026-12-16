"""NSE trading session calendar and intraday boundary helpers.

All intraday session checks normalize timestamps to ``Asia/Kolkata`` (IST).
Naive timestamps are assumed to be UTC before conversion to IST, matching the
existing engine convention.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Official NSE equity market holidays (excluding weekends).
NSE_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        date(2025, 2, 26),   # Mahashivratri
        date(2025, 3, 14),   # Holi
        date(2025, 3, 31),   # Id-Ul-Fitr
        date(2025, 4, 10),   # Shri Mahavir Jayanti
        date(2025, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
        date(2025, 4, 18),   # Good Friday
        date(2025, 5, 1),    # Maharashtra Day
        date(2025, 8, 15),   # Independence Day
        date(2025, 8, 27),   # Ganesh Chaturthi
        date(2025, 10, 2),   # Mahatma Gandhi Jayanti / Dussehra
        date(2025, 10, 21),  # Diwali Laxmi Pujan
        date(2025, 10, 22),  # Diwali Balipratipada
        date(2025, 11, 5),   # Prakash Gurpurb Sri Guru Nanak Dev
        date(2025, 12, 25),  # Christmas
        # 2026
        date(2026, 1, 26),   # Republic Day
        date(2026, 3, 3),    # Holi
        date(2026, 3, 26),   # Shri Ram Navami
        date(2026, 3, 31),   # Shri Mahavir Jayanti
        date(2026, 4, 3),    # Good Friday
        date(2026, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
        date(2026, 5, 1),    # Maharashtra Day
        date(2026, 5, 28),   # Bakri Id
        date(2026, 6, 26),   # Muharram
        date(2026, 9, 14),   # Ganesh Chaturthi
        date(2026, 10, 2),   # Mahatma Gandhi Jayanti
        date(2026, 10, 20),  # Dussehra
        date(2026, 11, 10),  # Diwali Balipratipada
        date(2026, 11, 24),  # Prakash Gurpurb Sri Guru Nanak Dev
        date(2026, 12, 25),  # Christmas
    }
)


@dataclass(slots=True, frozen=True)
class SessionConfig:
    """Exchange session rules for candle filtering and intraday square-off."""

    timezone: str = "Asia/Kolkata"
    session_start: time = time(9, 15)
    session_end: time = time(15, 30)
    square_off_time: time = time(15, 15)
    holidays: frozenset[date] = NSE_HOLIDAYS
    skip_weekends: bool = True
    enforce_session_window: bool = True


NSE_SESSION = SessionConfig()


def to_session_tz(dt: datetime, tz_name: str = "Asia/Kolkata") -> datetime:
    """Convert ``dt`` to the session timezone (naive timestamps treated as UTC)."""
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return aware.astimezone(ZoneInfo(tz_name))


def session_date(dt: datetime, config: SessionConfig = NSE_SESSION) -> date:
    """Return the exchange-local calendar date for ``dt``."""
    return to_session_tz(dt, config.timezone).date()


def is_trading_day(d: date, config: SessionConfig = NSE_SESSION) -> bool:
    """Return True if ``d`` is not a weekend (when configured) or exchange holiday."""
    if config.skip_weekends and d.weekday() >= 5:
        return False
    return d not in config.holidays


def is_in_session(
    dt: datetime,
    config: SessionConfig = NSE_SESSION,
    *,
    is_daily: bool = False,
) -> bool:
    """Return True if ``dt`` falls on a trading day and inside regular market hours."""
    local = to_session_tz(dt, config.timezone)
    if not is_trading_day(local.date(), config):
        return False
    if is_daily or not config.enforce_session_window:
        return True
    local_time = local.time()
    return config.session_start <= local_time < config.session_end


def is_at_or_after_square_off(dt: datetime, config: SessionConfig = NSE_SESSION) -> bool:
    """Return True if exchange-local time of ``dt`` is at or past ``square_off_time``."""
    local_time = to_session_tz(dt, config.timezone).time()
    return local_time >= config.square_off_time
