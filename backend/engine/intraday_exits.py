"""Intraday Position Management & Exit Intelligence (Phase I-4).

Provides:
- Explicit ``ProtectionState`` tracking (never claiming local memory == broker SL!)
- Fee-aware breakeven locking via ``CostModel.upstox_intraday().breakeven_price()``
- Volatility-adaptive trailing stops (never loosens protective stop!)
- Cost-aware partial profit-taking (only when total notional justifies split brokerage)
- Time-based dead-money exit (frees capital for higher-utility setups)
- Pre-close entry cutoff (14:45 IST) and hard square-off (15:15 IST)
- Per-position MAE / MFE / holding-time tracking
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from enum import StrEnum

from backtesting.costs import CostModel
from backtesting.session import NSE_SESSION, SessionConfig, to_session_tz


class ProtectionState(StrEnum):
    BROKER_SL_ACTIVE = "BROKER_SL_ACTIVE"
    CLIENT_MONITOR_ACTIVE = "CLIENT_MONITOR_ACTIVE"
    DEGRADED_FEED = "DEGRADED_FEED"
    UNPROTECTED = "UNPROTECTED"


class ExitActionKind(StrEnum):
    HOLD = "HOLD"
    UPDATE_STOP = "UPDATE_STOP"
    PARTIAL_EXIT = "PARTIAL_EXIT"
    FULL_EXIT = "FULL_EXIT"


@dataclass(slots=True, frozen=True)
class ExitConfig:
    breakeven_trigger_r: float = 1.0
    partial_profit_r: float = 1.8
    partial_fraction: float = 0.5
    min_notional_for_partial_inr: float = 40_000.0
    trail_atr_mult_normal: float = 2.0
    trail_atr_mult_trend: float = 2.6
    trail_atr_mult_tight: float = 1.4
    profit_lock_r: float = 2.0
    max_stagnant_bars: int = 12
    stagnant_progress_r: float = 0.4
    entry_cutoff_time: time = time(14, 45)
    slippage_pct: float = 0.0005


@dataclass(slots=True)
class PositionExitTrack:
    instrument_token: str
    side: str  # "LONG" or "SHORT"
    entry_price: float
    quantity: int
    initial_stop_price: float
    current_stop_price: float
    entry_time: datetime
    protection_state: ProtectionState = ProtectionState.CLIENT_MONITOR_ACTIVE
    broker_sl_order_id: str | None = None
    mfe_inr: float = 0.0
    mae_inr: float = 0.0
    peak_price: float = 0.0
    trough_price: float = 0.0
    bars_held: int = 0
    partial_taken: bool = False
    breakeven_locked: bool = False
    strategy_name: str = ""

    def __post_init__(self) -> None:
        if self.peak_price <= 0:
            self.peak_price = self.entry_price
        if self.trough_price <= 0:
            self.trough_price = self.entry_price

    @property
    def is_short(self) -> bool:
        return self.side.upper() == "SHORT"

    @property
    def initial_risk_per_share(self) -> float:
        return max(1e-6, abs(self.entry_price - self.initial_stop_price))


@dataclass(slots=True, frozen=True)
class ExitDecision:
    action: ExitActionKind
    new_stop_price: float | None = None
    exit_quantity: int = 0
    reason: str = ""


class IntradayExitManager:
    """Manages active intraday exits with exact Upstox fee-aware break-even logic."""

    def __init__(
        self,
        *,
        config: ExitConfig | None = None,
        cost_model: CostModel | None = None,
        session_config: SessionConfig | None = None,
    ) -> None:
        self._config = config or ExitConfig()
        self._cost_model = cost_model or CostModel.upstox_intraday()
        self._session = session_config or NSE_SESSION
        self._tracks: dict[str, PositionExitTrack] = {}

    def register(
        self,
        *,
        instrument_token: str,
        side: str,
        entry_price: float,
        quantity: int,
        stop_price: float,
        entry_time: datetime,
        protection_state: ProtectionState = ProtectionState.CLIENT_MONITOR_ACTIVE,
        broker_sl_order_id: str | None = None,
        strategy_name: str = "",
    ) -> PositionExitTrack:
        track = PositionExitTrack(
            instrument_token=instrument_token,
            side=side.upper(),
            entry_price=entry_price,
            quantity=quantity,
            initial_stop_price=stop_price,
            current_stop_price=stop_price,
            entry_time=entry_time,
            protection_state=protection_state,
            broker_sl_order_id=broker_sl_order_id,
            strategy_name=strategy_name,
        )
        self._tracks[instrument_token] = track
        return track

    def get(self, token: str) -> PositionExitTrack | None:
        return self._tracks.get(token)

    def remove(self, token: str) -> PositionExitTrack | None:
        return self._tracks.pop(token, None)

    def is_past_entry_cutoff(self, ts: datetime) -> bool:
        return to_session_tz(ts, self._session.timezone).time() >= self._config.entry_cutoff_time

    def mark_feed_degraded(self, token: str, degraded: bool) -> None:
        track = self._tracks.get(token)
        if track is None:
            return
        if degraded:
            if track.protection_state is not ProtectionState.BROKER_SL_ACTIVE:
                track.protection_state = ProtectionState.DEGRADED_FEED
        elif track.broker_sl_order_id:
            track.protection_state = ProtectionState.BROKER_SL_ACTIVE
        else:
            track.protection_state = ProtectionState.CLIENT_MONITOR_ACTIVE

    def evaluate_tick(
        self,
        token: str,
        last_price: float,
        ts: datetime,
        *,
        spread_bps: float = 0.0,
    ) -> ExitDecision:
        track = self._tracks.get(token)
        if track is None:
            return ExitDecision(ExitActionKind.HOLD)

        track.peak_price = max(track.peak_price, last_price)
        track.trough_price = min(track.trough_price, last_price)
        pnl_inr = (
            (track.entry_price - last_price) * track.quantity
            if track.is_short
            else (last_price - track.entry_price) * track.quantity
        )
        track.mfe_inr = max(track.mfe_inr, pnl_inr)
        track.mae_inr = min(track.mae_inr, pnl_inr)

        # Hard EOD square-off
        if to_session_tz(ts, self._session.timezone).time() >= self._session.square_off_time:
            return ExitDecision(
                ExitActionKind.FULL_EXIT, exit_quantity=track.quantity, reason="eod_square_off"
            )

        # Hard protective stop
        if (track.is_short and last_price >= track.current_stop_price) or (
            not track.is_short and last_price <= track.current_stop_price
        ):
            reason = "profit_locked_stop" if track.breakeven_locked else "stop_loss"
            return ExitDecision(
                ExitActionKind.FULL_EXIT, exit_quantity=track.quantity, reason=reason
            )

        cfg = self._config
        risk_sh = track.initial_risk_per_share
        favorable = (
            (track.entry_price - last_price) if track.is_short else (last_price - track.entry_price)
        )
        r_mult = favorable / risk_sh

        # Partial profit-taking only if ticket size makes split Upstox brokerage efficient.
        notional = track.entry_price * track.quantity
        if (
            not track.partial_taken
            and r_mult >= cfg.partial_profit_r
            and notional >= cfg.min_notional_for_partial_inr
            and track.quantity >= 2
        ):
            sell_q = max(1, int(track.quantity * cfg.partial_fraction))
            if 0 < sell_q < track.quantity:
                track.partial_taken = True
                track.quantity -= sell_q
                return ExitDecision(
                    ExitActionKind.PARTIAL_EXIT,
                    exit_quantity=sell_q,
                    reason=f"partial_profit_{r_mult:.1f}R",
                )

        # Fee-aware break-even lock (never locks below true RT fees + slippage!).
        if not track.breakeven_locked and r_mult >= cfg.breakeven_trigger_r:
            be = self._cost_model.breakeven_price(
                entry_price=track.entry_price,
                quantity=track.quantity,
                is_short=track.is_short,
                slippage_pct=cfg.slippage_pct,
                spread_bps=spread_bps,
            )
            if (track.is_short and last_price < be and be < track.current_stop_price) or (
                not track.is_short and last_price > be and be > track.current_stop_price
            ):
                track.breakeven_locked = True
                track.current_stop_price = round(be, 2)
                return ExitDecision(
                    ExitActionKind.UPDATE_STOP,
                    new_stop_price=track.current_stop_price,
                    reason="fee_aware_breakeven",
                )

        return ExitDecision(ExitActionKind.HOLD)

    def evaluate_bar(
        self,
        token: str,
        *,
        high: float,
        low: float,
        close: float,
        atr: float,
        ts: datetime,
        strong_momentum: bool = False,
        superior_opportunity_waiting: bool = False,
    ) -> ExitDecision:
        track = self._tracks.get(token)
        if track is None or atr <= 0:
            return ExitDecision(ExitActionKind.HOLD)

        track.bars_held += 1
        cfg = self._config
        risk_sh = track.initial_risk_per_share
        favorable = (track.entry_price - close) if track.is_short else (close - track.entry_price)
        r_mult = favorable / risk_sh

        # Time-based dead-money exit when stalled (especially if better setup waits).
        if (
            track.bars_held >= cfg.max_stagnant_bars
            and r_mult < cfg.stagnant_progress_r
            and (superior_opportunity_waiting or track.bars_held >= cfg.max_stagnant_bars + 4)
        ):
            return ExitDecision(
                ExitActionKind.FULL_EXIT,
                exit_quantity=track.quantity,
                reason=f"time_stop_stagnant_{track.bars_held}bars",
            )

        # Volatility-adaptive trailing stop (never loosens stop!).
        if r_mult >= cfg.profit_lock_r:
            mult = cfg.trail_atr_mult_tight
        elif strong_momentum:
            mult = cfg.trail_atr_mult_trend
        else:
            mult = cfg.trail_atr_mult_normal

        if track.is_short:
            cand_stop = round(low + mult * atr, 2)
            if cand_stop < track.current_stop_price and cand_stop > close:
                track.current_stop_price = cand_stop
                return ExitDecision(
                    ExitActionKind.UPDATE_STOP,
                    new_stop_price=cand_stop,
                    reason=f"adaptive_trail_{mult:.1f}xATR",
                )
        else:
            cand_stop = round(high - mult * atr, 2)
            if cand_stop > track.current_stop_price and cand_stop < close:
                track.current_stop_price = cand_stop
                return ExitDecision(
                    ExitActionKind.UPDATE_STOP,
                    new_stop_price=cand_stop,
                    reason=f"adaptive_trail_{mult:.1f}xATR",
                )

        return ExitDecision(ExitActionKind.HOLD)
