"""Strategy Selection Engine (Phase 2.4).

Selects among registered strategies — or explicitly chooses **NO_TRADE** —
based on:
1. Current market regime (``MarketRegimeSnapshot`` from ``MarketRegimeClassifier``)
2. Strategy's historical performance in that regime (``RegimePerformanceTable``,
   calibrated strictly on Train history — never on Holdout)
3. Recent strategy degradation (win rate / drawdown / return)
4. Expected gross edge vs. transaction cost & slippage hurdle
5. Liquidity (average volume) and volatility bounds (ATR%)
6. Risk budget and open-position capacity

Includes ``AdaptiveSelectorStrategy``, a causal ``Strategy`` wrapper that keeps
all candidate strategies warm on every bar, selects the highest-scoring eligible
strategy when flat (or stays flat if NO_TRADE), and routes exits from the active
strategy unfiltered while a position is open.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from backend.marketdata.models import Candle
from backtesting.validation import RegimeBreakdown
from strategies.base import Signal, SignalType, Strategy
from strategies.regime import MarketRegime, MarketRegimeClassifier, MarketRegimeSnapshot
from strategies.registry import (
    StrategyProfile,
    StrategySpec,
    create_strategy,
    get_strategy_spec,
)


@dataclass(slots=True, frozen=True)
class RegimePerformanceEntry:
    trades: int
    win_rate: float
    profit_factor: float
    expectancy_bps: float
    sharpe: float = 0.0


class RegimePerformanceTable:
    """Lookup table of historical strategy performance conditioned on MarketRegime."""

    def __init__(
        self,
        entries: dict[tuple[str, MarketRegime], RegimePerformanceEntry] | None = None,
    ) -> None:
        self._entries: dict[tuple[str, MarketRegime], RegimePerformanceEntry] = dict(entries or {})

    def set_entry(
        self, strategy_name: str, regime: MarketRegime, entry: RegimePerformanceEntry
    ) -> None:
        self._entries[(strategy_name, regime)] = entry

    def get(self, strategy_name: str, regime: MarketRegime) -> RegimePerformanceEntry | None:
        return self._entries.get((strategy_name, regime))

    @classmethod
    def from_regime_breakdowns(
        cls,
        breakdowns_by_strategy: dict[str, dict[str, RegimeBreakdown]],
        *,
        avg_notional: float = 12_500.0,
    ) -> RegimePerformanceTable:
        table = cls()
        for strat_name, buckets in breakdowns_by_strategy.items():
            for reg_label, rb in buckets.items():
                try:
                    reg = MarketRegime(reg_label)
                except ValueError:
                    continue
                exp_bps = (rb.avg_pnl / avg_notional * 10_000.0) if avg_notional > 0 else 0.0
                table.set_entry(
                    strat_name,
                    reg,
                    RegimePerformanceEntry(
                        trades=rb.trades,
                        win_rate=rb.win_rate,
                        profit_factor=rb.profit_factor,
                        expectancy_bps=exp_bps,
                    ),
                )
        return table


@dataclass(slots=True, frozen=True)
class DegradationState:
    recent_trades: int = 0
    recent_win_rate: float = 50.0
    recent_return_pct: float = 0.0
    rolling_drawdown_pct: float = 0.0
    is_degraded: bool = False


@dataclass(slots=True, frozen=True)
class SelectionConfig:
    min_regime_trades: int = 5
    min_regime_profit_factor: float = 1.05
    cost_safety_multiplier: float = 1.25
    min_avg_volume: float = 1_000.0
    min_atr_pct: float = 0.15
    max_atr_pct: float = 8.0
    max_recent_drawdown_pct: float = 5.0
    min_recent_win_rate: float = 20.0
    min_score_threshold: float = 0.0
    require_table_edge: bool = False
    include_quarantined: bool = False
    expectancy_shrinkage_k: float = 20.0
    cooldown_bars_after_exit: int = 0


@dataclass(slots=True)
class SelectionContext:
    regime: MarketRegimeSnapshot
    avg_volume: float
    round_trip_cost_bps: float
    available_risk_budget_pct: float
    open_slots: int
    is_halted: bool = False
    degradation_by_strategy: dict[str, DegradationState] = field(default_factory=dict)
    spread_bps: float = 0.0
    has_live_volume: bool = True


@dataclass(slots=True)
class SelectionDecision:
    should_trade: bool
    selected_strategy: str | None
    selected_profile: StrategyProfile | None
    score: float
    regime: MarketRegime
    reason: str
    candidate_scores: dict[str, float] = field(default_factory=dict)
    rejected_candidates: dict[str, str] = field(default_factory=dict)


class StrategySelector:
    """Deterministic, auditable strategy selector with explicit NO_TRADE capability."""

    def __init__(
        self,
        *,
        candidates: list[str] | None = None,
        profile: StrategyProfile = "balanced",
        performance_table: RegimePerformanceTable | None = None,
        config: SelectionConfig | None = None,
    ) -> None:
        self._candidates = candidates or [
            "opening_range_breakout",
            "donchian_breakout",
            "ema_trend_following",
            "volume_volatility_breakout",
            "rsi_mean_reversion",
        ]
        self._profile: StrategyProfile = profile
        self._table = performance_table
        self._config = config or SelectionConfig()

    def select(
        self,
        context: SelectionContext,
        candidates: list[str] | None = None,
    ) -> SelectionDecision:
        cfg = self._config
        reg = context.regime
        primary = reg.primary_regime

        # Global no-trade gates.
        if context.is_halted:
            return self._no_trade(primary, "risk_halted")
        if context.open_slots <= 0:
            return self._no_trade(primary, "no_open_slots")
        if context.available_risk_budget_pct <= 0:
            return self._no_trade(primary, "insufficient_risk_budget")
        if not reg.is_favorable or primary is MarketRegime.ABNORMAL:
            return self._no_trade(primary, "abnormal_market_regime")
        if context.avg_volume < cfg.min_avg_volume:
            return self._no_trade(
                primary, f"illiquid avg_vol={context.avg_volume:.0f} < {cfg.min_avg_volume:.0f}"
            )
        if reg.atr_pct < cfg.min_atr_pct or reg.atr_pct > cfg.max_atr_pct:
            return self._no_trade(
                primary,
                f"atr_pct={reg.atr_pct:.2f}% outside "
                f"[{cfg.min_atr_pct:.2f}%, {cfg.max_atr_pct:.2f}%]",
            )

        names = candidates if candidates is not None else self._candidates
        scores: dict[str, float] = {}
        rejected: dict[str, str] = {}

        for name in names:
            spec = get_strategy_spec(name)
            rejection = self._check_candidate(spec, context)
            if rejection is not None:
                rejected[name] = rejection
                continue
            scores[name] = self._score_candidate(spec, context)

        if not scores:
            return SelectionDecision(
                should_trade=False,
                selected_strategy=None,
                selected_profile=None,
                score=0.0,
                regime=primary,
                reason="all_candidates_rejected",
                candidate_scores={},
                rejected_candidates=rejected,
            )

        best_name = max(scores, key=lambda k: scores[k])
        best_score = scores[best_name]
        if best_score < cfg.min_score_threshold:
            rejected[best_name] = f"score {best_score:.2f} < {cfg.min_score_threshold:.2f}"
            return SelectionDecision(
                should_trade=False,
                selected_strategy=None,
                selected_profile=None,
                score=best_score,
                regime=primary,
                reason="below_min_score_threshold",
                candidate_scores=scores,
                rejected_candidates=rejected,
            )

        return SelectionDecision(
            should_trade=True,
            selected_strategy=best_name,
            selected_profile=self._profile,
            score=best_score,
            regime=primary,
            reason=f"selected {best_name} for {primary.value}",
            candidate_scores=scores,
            rejected_candidates=rejected,
        )

    def _check_candidate(self, spec: StrategySpec, context: SelectionContext) -> str | None:
        cfg = self._config
        primary = context.regime.primary_regime

        if spec.quarantined and not cfg.include_quarantined:
            return f"quarantined:{spec.quarantine_reason or 'poor_oos_evidence'}"
        if spec.requires_volume and not context.has_live_volume:
            return "missing_live_volume"
        if primary in spec.blocked_regimes:
            return f"blocked_in_{primary.value}"
        if spec.preferred_regimes and primary not in spec.preferred_regimes:
            return f"not_preferred_in_{primary.value}"

        deg = context.degradation_by_strategy.get(spec.name)
        if deg is not None:
            if deg.is_degraded:
                return "strategy_degraded"
            if deg.rolling_drawdown_pct >= cfg.max_recent_drawdown_pct:
                return f"recent_dd_{deg.rolling_drawdown_pct:.1f}%"
            if deg.recent_trades >= 10 and deg.recent_win_rate < cfg.min_recent_win_rate:
                return f"low_recent_wr_{deg.recent_win_rate:.1f}%"

        if self._table is not None:
            entry = self._table.get(spec.name, primary)
            if entry is None:
                if cfg.require_table_edge:
                    return f"no_history_in_{primary.value}"
            elif entry.trades >= cfg.min_regime_trades:
                if entry.profit_factor < cfg.min_regime_profit_factor:
                    return f"low_regime_pf_{entry.profit_factor:.2f}"
                hurdle_bps = cfg.cost_safety_multiplier * context.round_trip_cost_bps
                # entry.expectancy_bps is net; verify gross edge exceeds cost hurdle
                gross_bps = entry.expectancy_bps + context.round_trip_cost_bps
                if entry.expectancy_bps <= 0 and gross_bps < hurdle_bps:
                    return f"negative_expectancy_{entry.expectancy_bps:.1f}bps"
            elif cfg.require_table_edge:
                return f"insufficient_regime_trades_{entry.trades}"

        return None

    def _score_candidate(self, spec: StrategySpec, context: SelectionContext) -> float:
        primary = context.regime.primary_regime
        score = 1.0 if primary in spec.preferred_regimes else 0.0
        score += 0.5 * context.regime.confidence

        if self._table is not None:
            entry = self._table.get(spec.name, primary)
            if entry is not None and entry.trades > 0:
                pf_capped = (
                    3.0 if math.isinf(entry.profit_factor) else min(3.0, entry.profit_factor)
                )
                shrink = entry.trades / (
                    entry.trades + max(1.0, self._config.expectancy_shrinkage_k)
                )
                adj_exp_bps = entry.expectancy_bps * shrink - context.spread_bps
                score += (pf_capped - 1.0) * 1.5 * shrink
                score += max(-1.5, min(2.5, adj_exp_bps / 25.0))
                score += max(-1.0, min(1.5, entry.sharpe * 0.5 * shrink))
        elif context.spread_bps > 0:
            score -= context.spread_bps / 50.0

        deg = context.degradation_by_strategy.get(spec.name)
        if deg is not None and deg.recent_trades >= 5:
            score -= deg.rolling_drawdown_pct * 0.1
        return score

    @staticmethod
    def _no_trade(regime: MarketRegime, reason: str) -> SelectionDecision:
        return SelectionDecision(
            should_trade=False,
            selected_strategy=None,
            selected_profile=None,
            score=0.0,
            regime=regime,
            reason=reason,
        )


@dataclass(slots=True)
class StrategyTradeStat:
    opportunities: int = 0
    accepted: int = 0
    rejected: int = 0
    gross_pnl: float = 0.0
    net_pnl: float = 0.0
    costs: float = 0.0
    slippage: float = 0.0
    wins: int = 0
    losses: int = 0
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    total_hold_minutes: float = 0.0
    peak_pnl: float = 0.0
    max_drawdown: float = 0.0
    by_regime: dict[str, float] = field(default_factory=dict)
    by_time_bucket: dict[str, float] = field(default_factory=dict)
    long_pnl: float = 0.0
    short_pnl: float = 0.0

    @property
    def win_rate_pct(self) -> float:
        total = self.wins + self.losses
        return (self.wins / total * 100.0) if total > 0 else 0.0

    @property
    def profit_factor(self) -> float:
        if self.gross_loss <= 0:
            return math.inf if self.gross_profit > 0 else 0.0
        return self.gross_profit / self.gross_loss

    @property
    def expectancy_inr(self) -> float:
        total = self.wins + self.losses
        return (self.net_pnl / total) if total > 0 else 0.0

    @property
    def avg_hold_minutes(self) -> float:
        total = self.wins + self.losses
        return (self.total_hold_minutes / total) if total > 0 else 0.0


class StrategyPerformanceTracker:
    """Tracks per-strategy intraday performance across regimes, time & direction."""

    def __init__(self) -> None:
        self._stats: dict[str, StrategyTradeStat] = {}

    def _get(self, name: str) -> StrategyTradeStat:
        return self._stats.setdefault(name, StrategyTradeStat())

    def record_opportunity(self, strategy_name: str, *, accepted: bool) -> None:
        st = self._get(strategy_name)
        st.opportunities += 1
        if accepted:
            st.accepted += 1
        else:
            st.rejected += 1

    def record_trade(
        self,
        *,
        strategy_name: str,
        gross_pnl: float,
        costs: float,
        slippage: float = 0.0,
        hold_minutes: float = 0.0,
        regime: str = "UNKNOWN",
        time_bucket: str = "MID",
        direction: str = "LONG",
    ) -> None:
        st = self._get(strategy_name)
        net = gross_pnl - costs
        st.gross_pnl += gross_pnl
        st.net_pnl += net
        st.costs += costs
        st.slippage += slippage
        st.total_hold_minutes += max(0.0, hold_minutes)
        if net > 0:
            st.wins += 1
            st.gross_profit += net
        elif net < 0:
            st.losses += 1
            st.gross_loss += abs(net)
        st.peak_pnl = max(st.peak_pnl, st.net_pnl)
        st.max_drawdown = max(st.max_drawdown, st.peak_pnl - st.net_pnl)
        st.by_regime[regime] = st.by_regime.get(regime, 0.0) + net
        st.by_time_bucket[time_bucket] = st.by_time_bucket.get(time_bucket, 0.0) + net
        if direction.upper() == "SHORT":
            st.short_pnl += net
        else:
            st.long_pnl += net

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            name: {
                "opportunities": st.opportunities,
                "accepted": st.accepted,
                "rejected": st.rejected,
                "gross_pnl": round(st.gross_pnl, 2),
                "net_pnl": round(st.net_pnl, 2),
                "costs": round(st.costs, 2),
                "slippage": round(st.slippage, 2),
                "wins": st.wins,
                "losses": st.losses,
                "win_rate_pct": round(st.win_rate_pct, 2),
                "profit_factor": (
                    "inf" if math.isinf(st.profit_factor) else round(st.profit_factor, 2)
                ),
                "expectancy_inr": round(st.expectancy_inr, 2),
                "max_drawdown": round(st.max_drawdown, 2),
                "avg_hold_minutes": round(st.avg_hold_minutes, 1),
                "long_pnl": round(st.long_pnl, 2),
                "short_pnl": round(st.short_pnl, 2),
                "by_regime": {k: round(v, 2) for k, v in st.by_regime.items()},
                "by_time_bucket": {k: round(v, 2) for k, v in st.by_time_bucket.items()},
            }
            for name, st in sorted(self._stats.items())
        }


class AdaptiveSelectorStrategy(Strategy):
    """Causal Strategy adapter executing ``StrategySelector`` inside Backtest/Live engines."""

    name = "adaptive_selector"

    def __init__(
        self,
        *,
        candidates: list[str] | None = None,
        profile: StrategyProfile = "balanced",
        performance_table: RegimePerformanceTable | None = None,
        selection_config: SelectionConfig | None = None,
        classifier: MarketRegimeClassifier | None = None,
        round_trip_cost_bps: float = 20.6,
        available_risk_budget_pct: float = 1.0,
        open_slots: int = 3,
    ) -> None:
        self._candidate_names = candidates or [
            "opening_range_breakout",
            "donchian_breakout",
            "ema_trend_following",
            "volume_volatility_breakout",
            "rsi_mean_reversion",
        ]
        self._profile: StrategyProfile = profile
        self._selector = StrategySelector(
            candidates=self._candidate_names,
            profile=profile,
            performance_table=performance_table,
            config=selection_config,
        )
        self._classifier = classifier or MarketRegimeClassifier()
        self._round_trip_cost_bps = round_trip_cost_bps
        self._available_risk_budget_pct = available_risk_budget_pct
        self._open_slots = open_slots
        self._strategies: dict[str, Strategy] = {}
        self._volumes: list[int] = []
        self._active_strategy: str | None = None
        self._active_side: str = "LONG"
        self._cooldown_remaining: int = 0
        self._pending_order: bool = False
        self.last_decision: SelectionDecision | None = None
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._classifier.reset()
        self._strategies = {
            name: create_strategy(name, profile=self._profile) for name in self._candidate_names
        }
        self._volumes = []
        self._active_strategy = None
        self._active_side = "LONG"
        self._cooldown_remaining = 0
        self._pending_order = False
        self.last_decision = None

    def set_pending_order(self, active: bool) -> None:
        self._pending_order = active

    def on_historical_candle(self, candle: Candle) -> None:
        self._classifier.update(candle)
        self._volumes.append(candle.volume)
        if len(self._volumes) > 20:
            self._volumes.pop(0)
        for strat in self._strategies.values():
            strat.on_historical_candle(candle)
        self._active_strategy = None

    def on_entry_confirmed(self, instrument_token: str | None = None) -> None:
        self._pending_order = False
        if self._active_strategy is not None:
            strat = self._strategies.get(self._active_strategy)
            if strat is not None:
                strat.on_entry_confirmed(instrument_token)

    def sync_position_state(
        self,
        instrument_token: str | None = None,
        *,
        is_open: bool,
        traded_today: bool = False,
    ) -> None:
        if not is_open:
            self._active_strategy = None
        if self._active_strategy is not None and self._active_strategy in self._strategies:
            self._strategies[self._active_strategy].sync_position_state(
                instrument_token, is_open=is_open, traded_today=traded_today
            )
        else:
            for strat in self._strategies.values():
                strat.sync_position_state(
                    instrument_token, is_open=is_open, traded_today=traded_today
                )

    def on_session_closed(self, instrument_token: str | None = None) -> None:
        self._active_strategy = None
        for strat in self._strategies.values():
            strat.on_session_closed(instrument_token)

    def state_snapshot(self, instrument_token: str | None = None) -> dict[str, Any]:
        snap: dict[str, Any] = {
            "strategy": self.name,
            "strategy_state": "IN_POSITION" if self._active_strategy else "READY",
            "active_strategy": self._active_strategy,
            "last_regime": (
                self.last_decision.regime.value if self.last_decision is not None else None
            ),
        }
        if self._active_strategy and self._active_strategy in self._strategies:
            snap["active_child_state"] = self._strategies[self._active_strategy].state_snapshot(
                instrument_token
            )
        return snap

    def on_position_closed(
        self, instrument_token: str | None = None, *, was_rejected: bool = False
    ) -> None:
        self._pending_order = False
        if not was_rejected and self._selector._config.cooldown_bars_after_exit > 0:
            self._cooldown_remaining = self._selector._config.cooldown_bars_after_exit
        if self._active_strategy is not None:
            strat = self._strategies.get(self._active_strategy)
            if strat is not None:
                strat.on_position_closed(instrument_token, was_rejected=was_rejected)
            self._active_strategy = None
            self._active_side = "LONG"
        else:
            for strat in self._strategies.values():
                strat.on_position_closed(instrument_token, was_rejected=was_rejected)

    def on_candle(self, candle: Candle) -> Signal:
        snap = self._classifier.update(candle)
        self._volumes.append(candle.volume)
        if len(self._volumes) > 20:
            self._volumes.pop(0)
        avg_vol = sum(self._volumes) / len(self._volumes)

        # Keep every candidate strategy warm on every bar.
        signals: dict[str, Signal] = {
            name: strat.on_candle(candle) for name, strat in self._strategies.items()
        }

        hold = Signal(SignalType.HOLD, candle.instrument_token, candle.close)

        # If currently in a position, forward the active strategy's exit unfiltered.
        if self._active_strategy is not None:
            sig = signals[self._active_strategy]
            expected_exit = (
                SignalType.EXIT_SHORT if self._active_side == "SHORT" else SignalType.EXIT_LONG
            )
            if sig.type is expected_exit:
                self._active_strategy = None
                self._active_side = "LONG"
                if self._selector._config.cooldown_bars_after_exit > 0:
                    self._cooldown_remaining = self._selector._config.cooldown_bars_after_exit
                return sig
            # Keep non-active candidates synchronized if they emit entry signals.
            for name, s in signals.items():
                if name != self._active_strategy and s.type in {
                    SignalType.ENTER_LONG,
                    SignalType.ENTER_SHORT,
                }:
                    self._strategies[name].on_position_closed(
                        candle.instrument_token, was_rejected=True
                    )
            return hold

        if self._pending_order:
            for name, s in signals.items():
                if s.type in {SignalType.ENTER_LONG, SignalType.ENTER_SHORT}:
                    self._strategies[name].on_position_closed(
                        candle.instrument_token, was_rejected=True
                    )
            return Signal(
                SignalType.HOLD, candle.instrument_token, candle.close, reason="PENDING_ORDER"
            )

        if self._cooldown_remaining > 0:
            self._cooldown_remaining -= 1
            for name, s in signals.items():
                if s.type in {SignalType.ENTER_LONG, SignalType.ENTER_SHORT}:
                    self._strategies[name].on_position_closed(
                        candle.instrument_token, was_rejected=True
                    )
            return Signal(
                SignalType.HOLD, candle.instrument_token, candle.close, reason="POST_EXIT_COOLDOWN"
            )

        if snap is None:
            for name, s in signals.items():
                if s.type is SignalType.ENTER_LONG:
                    self._strategies[name].on_position_closed(
                        candle.instrument_token, was_rejected=True
                    )
            return hold

        decision = self._selector.select(
            SelectionContext(
                regime=snap,
                avg_volume=avg_vol,
                round_trip_cost_bps=self._round_trip_cost_bps,
                available_risk_budget_pct=self._available_risk_budget_pct,
                open_slots=self._open_slots,
                has_live_volume=avg_vol > 0,
            )
        )
        self.last_decision = decision

        if not decision.should_trade or decision.selected_strategy is None:
            for name, s in signals.items():
                if s.type in {SignalType.ENTER_LONG, SignalType.ENTER_SHORT}:
                    self._strategies[name].on_position_closed(
                        candle.instrument_token, was_rejected=True
                    )
            return Signal(
                SignalType.HOLD,
                candle.instrument_token,
                candle.close,
                reason=f"NO_TRADE ({decision.reason})",
            )

        chosen = decision.selected_strategy
        chosen_signal = signals[chosen]
        for name, s in signals.items():
            if name != chosen and s.type in {SignalType.ENTER_LONG, SignalType.ENTER_SHORT}:
                self._strategies[name].on_position_closed(
                    candle.instrument_token, was_rejected=True
                )

        if chosen_signal.type in {SignalType.ENTER_LONG, SignalType.ENTER_SHORT}:
            self._active_strategy = chosen
            self._active_side = "SHORT" if chosen_signal.type is SignalType.ENTER_SHORT else "LONG"
            return Signal(
                chosen_signal.type,
                candle.instrument_token,
                candle.close,
                reason=f"[{chosen}|{decision.regime.value}] {chosen_signal.reason}",
            )
        return hold
