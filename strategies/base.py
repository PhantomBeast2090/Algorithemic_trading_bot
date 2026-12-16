"""Strategy abstraction.

A strategy consumes candles and emits signals. It has no knowledge of brokers,
backtest vs live, or position sizing (that is the risk engine's job). This keeps
strategies pure and testable, and lets the same class run in backtest and live.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from backend.marketdata.models import Candle

_IST = ZoneInfo("Asia/Kolkata")


def session_date_ist(ts: datetime) -> date:
    """Return the Asia/Kolkata calendar date for a candle timestamp."""
    aware = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return aware.astimezone(_IST).date()


class SignalType(StrEnum):
    ENTER_LONG = "ENTER_LONG"
    EXIT_LONG = "EXIT_LONG"
    ENTER_SHORT = "ENTER_SHORT"
    EXIT_SHORT = "EXIT_SHORT"
    HOLD = "HOLD"


@dataclass(slots=True)
class Signal:
    type: SignalType
    instrument_token: str
    price: float
    reason: str = ""


class Strategy(ABC):
    """Base class for all strategies."""

    name: str = "strategy"

    @abstractmethod
    def on_candle(self, candle: Candle) -> Signal:
        """Process a candle and return a Signal (may be HOLD)."""
        raise NotImplementedError

    def reset(self) -> None:
        """Reset internal state between backtest runs. Override if stateful."""
        return None

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        """Sync strategy state when the engine closes/stops or rejects a position.

        ``was_rejected=True`` indicates an emitted ENTER_LONG never opened (e.g.
        insufficient cash, risk halt, or regime block). ``was_rejected=False``
        indicates an open position was closed externally (stop-loss or EOD).
        """
        return None
