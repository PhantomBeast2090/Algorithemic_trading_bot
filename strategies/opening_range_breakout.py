"""Opening Range Breakout (ORB) strategy with explicit historical/live lifecycle.

Defines the opening range as the high/low of the first N candles of the IST
session (default 3 x 5m = 09:15-09:30 IST). Strictly separates:
- Historical context preparation (``on_historical_candle`` / ``prepare_history``):
  builds the session opening range and records whether a historical breakout
  occurred prior to startup, WITHOUT creating phantom positions or consuming
  daily trade allowances.
- Live execution lifecycle (``on_candle`` + ``on_entry_confirmed`` +
  ``on_position_closed`` + ``on_session_closed``): manages explicit transitions
  through INITIALISING -> OPENING_RANGE_BUILDING -> READY -> BREAKOUT_DETECTED ->
  ENTRY_PENDING -> IN_POSITION -> TRADED_TODAY -> SESSION_CLOSED.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from backend.marketdata.models import Candle
from strategies.base import ProcessingMode, Signal, SignalType, Strategy, session_date_ist


class OrbState(StrEnum):
    """Explicit ORB lifecycle states separating context from execution."""

    INITIALISING = "INITIALISING"
    OPENING_RANGE_BUILDING = "OPENING_RANGE_BUILDING"
    READY = "READY"
    BREAKOUT_DETECTED = "BREAKOUT_DETECTED"
    ENTRY_PENDING = "ENTRY_PENDING"
    IN_POSITION = "IN_POSITION"
    TRADED_TODAY = "TRADED_TODAY"
    SESSION_CLOSED = "SESSION_CLOSED"


class OpeningRangeBreakoutStrategy(Strategy):
    name = "opening_range_breakout"

    def __init__(
        self,
        opening_candles: int = 3,
        breakout_buffer_pct: float = 0.0,
        allow_short: bool = False,
    ) -> None:
        if opening_candles < 1:
            raise ValueError("opening_candles must be >= 1")
        self._opening_candles = opening_candles
        self._breakout_buffer_pct = breakout_buffer_pct
        self._allow_short = allow_short
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._session: date | None = None
        self._count = 0
        self._range_high: float | None = None
        self._range_low: float | None = None
        self._state: OrbState = OrbState.INITIALISING
        self._in_position = False
        self._position_side: str = "LONG"
        self._traded_today = False
        self._historical_breakout_seen = False
        self._historical_breakdown_seen = False
        self._historical_breakout_time: datetime | None = None
        self._historical_breakout_price: float | None = None
        self._last_failed_condition = ""
        self._last_mode: ProcessingMode = ProcessingMode.LIVE

    @property
    def state(self) -> OrbState:
        return self._state

    @property
    def range_high(self) -> float | None:
        return self._range_high

    @property
    def range_low(self) -> float | None:
        return self._range_low

    @property
    def historical_breakout_seen(self) -> bool:
        return self._historical_breakout_seen

    @property
    def in_position(self) -> bool:
        return self._in_position

    @property
    def traded_today(self) -> bool:
        return self._traded_today

    def _start_session(self, candle: Candle) -> None:
        self._session = session_date_ist(candle.start_time)
        self._count = 0
        self._range_high = None
        self._range_low = None
        self._state = OrbState.OPENING_RANGE_BUILDING
        self._in_position = False
        self._position_side = "LONG"
        self._traded_today = False
        self._historical_breakout_seen = False
        self._historical_breakdown_seen = False
        self._historical_breakout_time = None
        self._historical_breakout_price = None
        self._last_failed_condition = ""

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        self._in_position = True
        self._traded_today = True
        self._state = OrbState.IN_POSITION
        self._last_failed_condition = ""

    def sync_position_side(
        self,
        instrument_token: str | None = None,
        *,
        side: str = "LONG",
    ) -> None:
        self._position_side = side.upper()

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        if is_open:
            self._in_position = True
            self._traded_today = True
            self._state = OrbState.IN_POSITION
            self._last_failed_condition = ""
        elif traded_today:
            self._in_position = False
            self._traded_today = True
            self._state = OrbState.TRADED_TODAY
        else:
            self._in_position = False
            if self._state in {OrbState.IN_POSITION, OrbState.ENTRY_PENDING}:
                self._state = (
                    OrbState.READY
                    if (
                        self._count >= self._opening_candles
                        and self._range_high is not None
                    )
                    else OrbState.OPENING_RANGE_BUILDING
                )

    def on_session_closed(self, instrument_token: str | None = None) -> None:
        self._in_position = False
        self._state = OrbState.SESSION_CLOSED
        self._last_failed_condition = "SESSION_CLOSED"

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._in_position = False
        if was_rejected:
            # Order/risk rejection must not consume the daily trade allowance.
            self._traded_today = False
            self._state = (
                OrbState.READY
                if (
                    self._count >= self._opening_candles
                    and self._range_high is not None
                )
                else OrbState.OPENING_RANGE_BUILDING
            )
            self._last_failed_condition = "RISK_OR_ORDER_REJECTED"
            return

        self._traded_today = True
        if self._state is not OrbState.SESSION_CLOSED:
            self._state = OrbState.TRADED_TODAY
        self._last_failed_condition = "DAILY_TRADE_LIMIT_REACHED"

    def on_historical_candle(self, candle: Candle) -> None:
        """Build ORB session context from historical candles without side effects."""
        self._process_candle(candle, mode=ProcessingMode.HISTORICAL)

    def on_candle(self, candle: Candle) -> Signal:
        """Evaluate live ORB candle and emit entry/exit signals safely."""
        return self._process_candle(candle, mode=ProcessingMode.LIVE)

    def _breakout_price(self) -> float | None:
        if self._range_high is None:
            return None
        return self._range_high * (1.0 + self._breakout_buffer_pct / 100.0)

    def _process_candle(self, candle: Candle, *, mode: ProcessingMode) -> Signal:
        self._last_mode = mode
        candle_date = session_date_ist(candle.start_time)
        if self._session is None or candle_date != self._session:
            self._start_session(candle)

        def _hold(reason: str) -> Signal:
            self._last_failed_condition = reason
            return Signal(
                SignalType.HOLD,
                candle.instrument_token,
                candle.close,
                reason=reason,
            )

        # Build the opening range from the first N candles of the session.
        if self._count < self._opening_candles:
            self._state = OrbState.OPENING_RANGE_BUILDING
            self._range_high = (
                candle.high if self._range_high is None else max(self._range_high, candle.high)
            )
            self._range_low = (
                candle.low if self._range_low is None else min(self._range_low, candle.low)
            )
            self._count += 1
            if self._count >= self._opening_candles:
                self._state = OrbState.READY
                msg = (
                    "OPENING_RANGE_READY"
                    if mode is ProcessingMode.LIVE
                    else "HISTORICAL_WARMUP"
                )
                return _hold(msg)
            return _hold("OPENING_RANGE_NOT_READY")

        if self._range_high is None or self._range_low is None:
            return _hold("OPENING_RANGE_NOT_READY")

        breakout_price = self._breakout_price()
        assert breakout_price is not None
        breakdown_price = self._range_low * (1.0 - self._breakout_buffer_pct / 100.0)

        # Historical preparation mode: record market context ONLY; never mutate
        # execution state (_in_position, _traded_today, ENTRY_PENDING).
        if mode is ProcessingMode.HISTORICAL:
            if candle.close > breakout_price and not self._historical_breakout_seen:
                self._historical_breakout_seen = True
                self._historical_breakout_time = candle.start_time
                self._historical_breakout_price = candle.close
            if (
                self._allow_short
                and candle.close < breakdown_price
                and not self._historical_breakdown_seen
            ):
                self._historical_breakdown_seen = True
                self._historical_breakout_time = candle.start_time
                self._historical_breakout_price = candle.close
            if self._state in {OrbState.INITIALISING, OrbState.OPENING_RANGE_BUILDING}:
                self._state = OrbState.READY
            return _hold("HISTORICAL_WARMUP")

        # Live execution mode.
        if self._state is OrbState.SESSION_CLOSED:
            return _hold("SESSION_CLOSED")

        if self._state is OrbState.IN_POSITION or self._in_position:
            if self._position_side == "SHORT" and candle.close > self._range_high:
                self._in_position = False
                self._traded_today = True
                self._state = OrbState.TRADED_TODAY
                self._last_failed_condition = ""
                return Signal(
                    SignalType.EXIT_SHORT,
                    candle.instrument_token,
                    candle.close,
                    reason=f"BREAK_ABOVE_OR_HIGH:{self._range_high:.2f}",
                )
            if self._position_side != "SHORT" and candle.close < self._range_low:
                self._in_position = False
                self._traded_today = True
                self._state = OrbState.TRADED_TODAY
                self._last_failed_condition = ""
                return Signal(
                    SignalType.EXIT_LONG,
                    candle.instrument_token,
                    candle.close,
                    reason=f"BREAK_BELOW_OR_LOW:{self._range_low:.2f}",
                )
            return _hold("IN_POSITION_HOLDING")

        if self._state is OrbState.ENTRY_PENDING:
            return _hold("ENTRY_PENDING")

        if self._traded_today or self._state is OrbState.TRADED_TODAY:
            self._state = OrbState.TRADED_TODAY
            return _hold("DAILY_TRADE_LIMIT_REACHED")

        # Late-entry safety rule: if the session breakout already occurred before
        # startup warmup completed, do not chase a stale mid-day breakout.
        if self._historical_breakout_seen or (
            self._allow_short and self._historical_breakdown_seen
        ):
            return _hold("BREAKOUT_ALREADY_OCCURRED_BEFORE_STARTUP")

        if candle.close > breakout_price:
            self._position_side = "LONG"
            self._state = OrbState.BREAKOUT_DETECTED
            self._state = OrbState.ENTRY_PENDING
            self._last_failed_condition = ""
            return Signal(
                SignalType.ENTER_LONG,
                candle.instrument_token,
                candle.close,
                reason=f"VALID_ENTRY_SIGNAL: break above OR high {self._range_high:.2f}",
            )

        if self._allow_short and candle.close < breakdown_price:
            self._position_side = "SHORT"
            self._state = OrbState.BREAKOUT_DETECTED
            self._state = OrbState.ENTRY_PENDING
            self._last_failed_condition = ""
            return Signal(
                SignalType.ENTER_SHORT,
                candle.instrument_token,
                candle.close,
                reason=f"VALID_SHORT_SIGNAL: break below OR low {self._range_low:.2f}",
            )

        return _hold("PRICE_BELOW_BREAKOUT_LEVEL")

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        bp = self._breakout_price()
        return {
            "strategy": self.name,
            "strategy_state": self._state.value,
            "mode": self._last_mode.value,
            "session_date": self._session.isoformat() if self._session else None,
            "opening_candles_seen": self._count,
            "opening_candles_required": self._opening_candles,
            "or_high": round(self._range_high, 4) if self._range_high is not None else None,
            "or_low": round(self._range_low, 4) if self._range_low is not None else None,
            "breakout_level": round(bp, 4) if bp is not None else None,
            "historical_breakout_seen": self._historical_breakout_seen,
            "in_position": self._in_position,
            "traded_today": self._traded_today,
            "failed_condition": self._last_failed_condition,
        }
