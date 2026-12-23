"""Strategy abstraction.

A strategy consumes candles and emits signals. It has no knowledge of brokers,
backtest vs live, or position sizing (that is the risk engine's job). This keeps
strategies pure and testable, and lets the same class run in backtest and live.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from backend.marketdata.models import Candle

_IST = ZoneInfo("Asia/Kolkata")


def session_date_ist(ts: datetime) -> date:
    """Return the Asia/Kolkata calendar date for a candle timestamp."""
    aware = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    return aware.astimezone(_IST).date()


class ProcessingMode(StrEnum):
    """Distinguishes historical warmup preparation from live execution evaluation."""

    HISTORICAL = "HISTORICAL"
    LIVE = "LIVE"


@dataclass(slots=True, frozen=True)
class StrategyContext:
    """Execution context supplied during historical preparation or state sync."""

    has_open_position: bool = False
    traded_today: bool = False
    mode: ProcessingMode = ProcessingMode.HISTORICAL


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
        """Process a live candle and return an actionable Signal (may be HOLD)."""
        raise NotImplementedError

    def on_historical_candle(self, candle: Candle) -> None:
        """Update indicators/context from one historical bar without executing trades.

        Subclasses override this to separate historical preparation from live
        execution. Default fallback safely discards any synthetic entry via
        ``on_position_closed(..., was_rejected=True)`` so third-party strategies
        cannot create phantom positions during warmup.
        """
        signal = self.on_candle(candle)
        if signal.type is SignalType.ENTER_LONG:
            self.on_position_closed(candle.instrument_token, was_rejected=True)

    def prepare_history(
        self,
        candles: Sequence[Candle],
        *,
        context: StrategyContext | None = None,
    ) -> None:
        """Idempotently prepare strategy indicators & context from historical bars."""
        seen: set[tuple[str, datetime]] | None = getattr(self, "_prepared_keys", None)
        if seen is None:
            seen = set()
            setattr(self, "_prepared_keys", seen)  # noqa: B010

        ordered = sorted(candles, key=lambda c: c.start_time)
        tokens_seen: set[str] = set()
        for candle in ordered:
            key = (candle.instrument_token, candle.start_time)
            if key in seen:
                continue
            seen.add(key)
            tokens_seen.add(candle.instrument_token)
            self.on_historical_candle(candle)

        if context is not None and (context.has_open_position or context.traded_today):
            for tok in sorted(tokens_seen):
                self.sync_position_state(
                    tok,
                    is_open=context.has_open_position,
                    traded_today=context.traded_today,
                )

    def reset(self) -> None:
        """Reset internal state between backtest runs. Override if stateful."""
        seen: set[tuple[str, datetime]] | None = getattr(self, "_prepared_keys", None)
        if seen is not None:
            seen.clear()
        return None

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        """Notify strategy that an emitted entry signal resulted in an actual fill."""
        return None

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        """Align strategy execution state with restored portfolio/broker holdings."""
        return None

    def sync_position_side(
        self,
        instrument_token: str | None = None,
        *,
        side: str = "LONG",
    ) -> None:
        """Align strategy open-position side (LONG/SHORT) on restart restore."""
        return None

    def on_session_closed(self, instrument_token: str | None = None) -> None:
        """Notify strategy that the trading session has ended (e.g., EOD square-off)."""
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

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        """Return structured state and diagnostic metadata for live observability."""
        return {"strategy": self.name}
