"""Intraday Multi-Strategy Competition Engine (Phase I-3).

Evaluates all eligible non-quarantined intraday strategies against discovered
``IntradayOpportunityCandidate`` objects, resolves conflicting signals per
instrument, enforces single-owner coordination, and outputs structured
cost-adjusted ``IntradayTradeProposal`` records (long and short MIS).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from backend.engine.intraday_scanner import IntradayOpportunityCandidate
from backend.marketdata.models import Candle
from backtesting.costs import CostModel
from strategies.base import SignalType, Strategy
from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy
from strategies.regime import MarketRegime, MarketRegimeClassifier
from strategies.registry import create_strategy, get_strategy_spec
from strategies.selector import RegimePerformanceTable


@dataclass(slots=True, frozen=True)
class IntradayTradeProposal:
    proposal_id: str
    timestamp: datetime
    instrument_token: str
    symbol: str
    sector: str
    direction: str  # "LONG" or "SHORT"
    strategy_name: str
    entry_price: float
    stop_price: float
    target_price: float
    holding_minutes_expected: int
    reasoning: str
    required_data: tuple[str, ...]
    invalidation_conditions: tuple[str, ...]
    estimated_round_trip_cost_inr: float
    estimated_round_trip_cost_bps: float
    expected_gross_bps: float
    expected_net_bps: float
    expected_net_inr: float
    atr_pct: float
    spread_bps: float
    reference_notional_inr: float
    accepted: bool = False
    rejection_reason: str = ""
    competing_strategies: tuple[str, ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)


class IntradayStrategyCompetition:
    """Runs eligible intraday strategies in parallel per candidate without conflicts."""

    def __init__(
        self,
        *,
        candidate_strategies: Sequence[str] | None = None,
        performance_table: RegimePerformanceTable | None = None,
        cost_model: CostModel | None = None,
        allow_short: bool = True,
        default_atr_multiple: float = 2.0,
        default_slippage_bps_per_side: float = 5.0,
        min_net_bps: float = 5.0,
        include_quarantined: bool = False,
    ) -> None:
        self._strategy_names = list(
            candidate_strategies
            or (
                "opening_range_breakout",
                "volume_volatility_breakout",
                "donchian_breakout",
                "ema_trend_following",
                "rsi_mean_reversion",
                "vwap_mean_reversion",
            )
        )
        self._table = performance_table
        self._cost_model = cost_model or CostModel.upstox_intraday()
        self._allow_short = allow_short
        self._atr_multiple = default_atr_multiple
        self._slip_bps_side = default_slippage_bps_per_side
        self._min_net_bps = min_net_bps
        self._include_quarantined = include_quarantined
        self._active_owners: dict[str, str] = {}

    def _build_strategy(self, name: str) -> Strategy:
        if name == "opening_range_breakout":
            return OpeningRangeBreakoutStrategy(allow_short=self._allow_short)
        return create_strategy(name, profile="balanced")

    def release_owner(self, token: str) -> None:
        self._active_owners.pop(token, None)

    def compete(
        self,
        *,
        candidates: Sequence[IntradayOpportunityCandidate],
        candles_by_token: Mapping[str, Sequence[Candle]],
        active_positions: Mapping[str, object] | None = None,
        pending_tokens: set[str] | None = None,
        now: datetime | None = None,
    ) -> tuple[list[IntradayTradeProposal], list[IntradayTradeProposal]]:
        """Return ``(winning_proposals, rejected_proposals)``."""
        ts = now or datetime.now(UTC)
        held = set(active_positions or {})
        pending = pending_tokens or set()
        winners: list[IntradayTradeProposal] = []
        rejected: list[IntradayTradeProposal] = []

        for cand in candidates:
            if not cand.selected:
                continue
            token = cand.instrument_token
            if token in held or token in pending or token in self._active_owners:
                continue
            bars = candles_by_token.get(token)
            if not bars or len(bars) < 4:
                continue

            has_volume = any(b.volume > 0 for b in bars)
            clf = MarketRegimeClassifier(periods_per_year=252.0 * 75.0)
            snap = None
            for b in bars:
                snap = clf.update(b)
            regime = snap.primary_regime if snap is not None else MarketRegime.SIDEWAYS

            proposals: list[IntradayTradeProposal] = []
            for sname in self._strategy_names:
                spec = get_strategy_spec(sname)
                if spec.quarantined and not self._include_quarantined:
                    rejected.append(
                        self._make_rejected(
                            cand, sname, ts, f"quarantined:{spec.quarantine_reason}"
                        )
                    )
                    continue
                if spec.requires_volume and not has_volume:
                    rejected.append(self._make_rejected(cand, sname, ts, "missing_live_volume"))
                    continue
                if regime in spec.blocked_regimes:
                    rejected.append(
                        self._make_rejected(cand, sname, ts, f"blocked_in_{regime.value}")
                    )
                    continue
                if cand.direction == "SHORT" and (
                    not self._allow_short or not spec.supports_short or not cand.mis_short_eligible
                ):
                    rejected.append(
                        self._make_rejected(cand, sname, ts, "short_unsupported_or_ineligible")
                    )
                    continue

                strat = self._build_strategy(sname)
                # Strict historical/live separation: prepare all bars except the last bar.
                strat.prepare_history(bars[:-1])
                sig = strat.on_candle(bars[-1])
                want_sig = (
                    SignalType.ENTER_SHORT if cand.direction == "SHORT" else SignalType.ENTER_LONG
                )
                if sig.type is not want_sig:
                    continue

                entry_px = cand.price
                stop_dist = max(
                    entry_px * 0.0025, entry_px * (cand.atr_pct / 100.0) * self._atr_multiple
                )
                if cand.direction == "SHORT":
                    stop_px = entry_px + stop_dist
                    target_px = max(0.05, entry_px - 2.0 * stop_dist)
                else:
                    stop_px = max(0.05, entry_px - stop_dist)
                    target_px = entry_px + 2.0 * stop_dist

                qty = max(1, int(cand.reference_notional_inr // entry_px))
                notional = qty * entry_px
                rt_fee = self._cost_model.round_trip_cost(
                    entry_price=entry_px,
                    exit_price=entry_px,
                    quantity=qty,
                    is_short=(cand.direction == "SHORT"),
                )
                fee_bps = (rt_fee / notional * 10_000.0) if notional > 0 else 0.0
                spread_bps = (
                    cand.spread_bps if cand.spread_bps is not None else 2.0 * self._slip_bps_side
                )
                total_cost_bps = fee_bps + spread_bps

                # Uncertainty-shrunk expectancy adjustment if regime table is supplied.
                gross_bps = cand.expected_gross_bps
                if self._table is not None:
                    entry = self._table.get(sname, regime)
                    if entry is not None and entry.trades > 0:
                        shrink = entry.trades / (entry.trades + 20.0)
                        gross_bps = (1.0 - shrink) * gross_bps + shrink * (
                            entry.expectancy_bps + total_cost_bps
                        )
                net_bps = gross_bps - total_cost_bps
                net_inr = notional * (net_bps / 10_000.0)

                if net_bps < self._min_net_bps:
                    rejected.append(
                        self._make_rejected(
                            cand,
                            sname,
                            ts,
                            f"net_bps_below_hurdle:{net_bps:.1f}<{self._min_net_bps:.1f}",
                        )
                    )
                    continue

                proposals.append(
                    IntradayTradeProposal(
                        proposal_id=f"ip-{token[-6:]}-{sname[:6]}-{int(ts.timestamp())}",
                        timestamp=ts,
                        instrument_token=token,
                        symbol=cand.symbol,
                        sector=cand.sector,
                        direction=cand.direction,
                        strategy_name=sname,
                        entry_price=entry_px,
                        stop_price=round(stop_px, 2),
                        target_price=round(target_px, 2),
                        holding_minutes_expected=int(sum(spec.expected_holding_minutes) / 2),
                        reasoning=(
                            f"[{regime.value}] {sig.reason} | setups={','.join(cand.setup_types)}"
                        ),
                        required_data=("ohlcv", "volume") if spec.requires_volume else ("ohlcv",),
                        invalidation_conditions=(
                            f"stop={stop_px:.2f}",
                            f"regime_flip:{','.join(r.value for r in spec.blocked_regimes)}",
                            "15:15_IST_square_off",
                        ),
                        estimated_round_trip_cost_inr=round(rt_fee, 2),
                        estimated_round_trip_cost_bps=round(total_cost_bps, 2),
                        expected_gross_bps=round(gross_bps, 2),
                        expected_net_bps=round(net_bps, 2),
                        expected_net_inr=round(net_inr, 2),
                        atr_pct=cand.atr_pct,
                        spread_bps=round(spread_bps, 2),
                        reference_notional_inr=round(notional, 2),
                        accepted=False,
                        metadata={"regime": regime.value, "rvol": cand.rvol},
                    )
                )

            if not proposals:
                continue
            proposals.sort(key=lambda p: (-p.expected_net_inr, p.estimated_round_trip_cost_bps))
            best = proposals[0]
            losers = [p.strategy_name for p in proposals[1:]]
            self._active_owners[token] = best.strategy_name
            winners.append(
                IntradayTradeProposal(
                    proposal_id=best.proposal_id,
                    timestamp=best.timestamp,
                    instrument_token=best.instrument_token,
                    symbol=best.symbol,
                    sector=best.sector,
                    direction=best.direction,
                    strategy_name=best.strategy_name,
                    entry_price=best.entry_price,
                    stop_price=best.stop_price,
                    target_price=best.target_price,
                    holding_minutes_expected=best.holding_minutes_expected,
                    reasoning=best.reasoning,
                    required_data=best.required_data,
                    invalidation_conditions=best.invalidation_conditions,
                    estimated_round_trip_cost_inr=best.estimated_round_trip_cost_inr,
                    estimated_round_trip_cost_bps=best.estimated_round_trip_cost_bps,
                    expected_gross_bps=best.expected_gross_bps,
                    expected_net_bps=best.expected_net_bps,
                    expected_net_inr=best.expected_net_inr,
                    atr_pct=best.atr_pct,
                    spread_bps=best.spread_bps,
                    reference_notional_inr=best.reference_notional_inr,
                    accepted=True,
                    competing_strategies=tuple(losers),
                    metadata=best.metadata,
                )
            )
            for loser in proposals[1:]:
                rejected.append(
                    self._make_rejected(
                        cand, loser.strategy_name, ts, f"outcompeted_by:{best.strategy_name}"
                    )
                )

        winners.sort(key=lambda p: -p.expected_net_inr)
        return winners, rejected

    @staticmethod
    def _make_rejected(
        cand: IntradayOpportunityCandidate,
        strategy_name: str,
        ts: datetime,
        reason: str,
    ) -> IntradayTradeProposal:
        return IntradayTradeProposal(
            proposal_id=f"ip-rej-{cand.instrument_token[-6:]}-{strategy_name[:6]}",
            timestamp=ts,
            instrument_token=cand.instrument_token,
            symbol=cand.symbol,
            sector=cand.sector,
            direction=cand.direction,
            strategy_name=strategy_name,
            entry_price=cand.price,
            stop_price=0.0,
            target_price=0.0,
            holding_minutes_expected=0,
            reasoning="",
            required_data=(),
            invalidation_conditions=(),
            estimated_round_trip_cost_inr=0.0,
            estimated_round_trip_cost_bps=cand.estimated_cost_bps,
            expected_gross_bps=cand.expected_gross_bps,
            expected_net_bps=cand.expected_net_bps,
            expected_net_inr=cand.expected_net_inr,
            atr_pct=cand.atr_pct,
            spread_bps=cand.spread_bps or 0.0,
            reference_notional_inr=cand.reference_notional_inr,
            accepted=False,
            rejection_reason=reason,
        )
