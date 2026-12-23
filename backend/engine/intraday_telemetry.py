"""Intraday Trade Lifecycle Tracking, Daily Profitability & Shadow Orchestrator (Phase I-6).

Provides:
- Complete ``TradeLifecycleRecord`` (discovery -> competition -> allocation -> risk ->
  fill provenance -> MAE/MFE -> exit provenance -> exact ``CostModel.upstox_intraday()``)
- Separate missed/rejected opportunity log
- ``DailyProfitabilityReport`` with 5-class daily taxonomy and multi-dimensional attribution
- ``ControlledAdaptationAdvisor`` (strictly read-only offline diagnostics)
- ``IntradayShadowOrchestrator`` wiring I-0..I-6 end-to-end with ZERO broker order submissions
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from backend.engine.intraday_allocator import (
    AllocatorConfig,
    IntradayCapitalAllocator,
    IntradayCapitalState,
)
from backend.engine.intraday_competition import IntradayStrategyCompetition
from backend.engine.intraday_scanner import (
    DEFAULT_INTRADAY_UNIVERSE,
    IntradayInstrument,
    IntradayOpportunityCandidate,
    IntradayOpportunityScanner,
    PreMarketScanner,
    ScannerConfig,
)
from backend.marketdata.models import Candle
from backtesting.costs import CostModel
from risk.manager import RiskManager
from strategies.indicators import ATR


class DayClassification(StrEnum):
    EXCEPTIONAL_PROFITABLE = "EXCEPTIONAL_PROFITABLE"
    PROFITABLE = "PROFITABLE"
    FLAT_LOW_OPPORTUNITY = "FLAT_LOW_OPPORTUNITY"
    LOSING = "LOSING"
    CORRECTLY_AVOIDED = "CORRECTLY_AVOIDED"


@dataclass(slots=True)
class TradeLifecycleRecord:
    trade_id: str
    discovered_at: datetime
    instrument_token: str
    symbol: str
    direction: str  # LONG or SHORT
    strategy_selected: str
    competing_strategies: tuple[str, ...]
    risk_approved: bool
    risk_reason: str
    planned_entry: float
    fill_status: str
    fill_source: str  # actual_broker / simulated / shadow_only
    fill_price: float
    quantity: int
    stop_price: float
    target_price: float
    exit_time: datetime | None = None
    exit_reason: str = ""
    exit_price: float = 0.0
    exit_fill_source: str = ""
    gross_pnl: float = 0.0
    costs_inr: float = 0.0
    slippage_inr: float = 0.0
    net_pnl: float = 0.0
    mae_inr: float = 0.0
    mfe_inr: float = 0.0
    holding_minutes: float = 0.0
    regime: str = "UNKNOWN"
    time_bucket: str = "MID"
    outcome: str = "OPEN"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["discovered_at"] = self.discovered_at.isoformat()
        d["exit_time"] = self.exit_time.isoformat() if self.exit_time else None
        return d


@dataclass(slots=True)
class DailyProfitabilityReport:
    session_date: str
    generated_at: datetime
    day_class: DayClassification
    starting_capital: float
    ending_equity: float
    realized_net_pnl: float
    unrealized_net_pnl: float
    gross_realized_pnl: float
    total_costs_inr: float
    total_slippage_inr: float
    avg_deployed_capital: float
    max_deployed_capital: float
    capital_utilisation_pct: float
    trades: int
    winners: int
    losers: int
    avg_winner_inr: float
    avg_loser_inr: float
    profit_factor: float | None
    expectancy_inr: float
    opportunities_discovered: int
    opportunities_rejected: int
    by_strategy: dict[str, float] = field(default_factory=dict)
    by_instrument: dict[str, float] = field(default_factory=dict)
    by_time_bucket: dict[str, float] = field(default_factory=dict)
    by_regime: dict[str, float] = field(default_factory=dict)
    long_net_pnl: float = 0.0
    short_net_pnl: float = 0.0
    shadow_only: bool = True

    def to_dict(self) -> dict[str, Any]:
        pf = (
            None
            if self.profit_factor is None
            else ("inf" if math.isinf(self.profit_factor) else round(self.profit_factor, 2))
        )
        return {
            "session_date": self.session_date,
            "generated_at": self.generated_at.isoformat(),
            "day_class": self.day_class.value,
            "starting_capital": round(self.starting_capital, 2),
            "ending_equity": round(self.ending_equity, 2),
            "realized_net_pnl": round(self.realized_net_pnl, 2),
            "unrealized_net_pnl": round(self.unrealized_net_pnl, 2),
            "gross_realized_pnl": round(self.gross_realized_pnl, 2),
            "total_costs_inr": round(self.total_costs_inr, 2),
            "total_slippage_inr": round(self.total_slippage_inr, 2),
            "avg_deployed_capital": round(self.avg_deployed_capital, 2),
            "max_deployed_capital": round(self.max_deployed_capital, 2),
            "capital_utilisation_pct": round(self.capital_utilisation_pct, 2),
            "trades": self.trades,
            "winners": self.winners,
            "losers": self.losers,
            "avg_winner_inr": round(self.avg_winner_inr, 2),
            "avg_loser_inr": round(self.avg_loser_inr, 2),
            "profit_factor": pf,
            "expectancy_inr": round(self.expectancy_inr, 2),
            "opportunities_discovered": self.opportunities_discovered,
            "opportunities_rejected": self.opportunities_rejected,
            "by_strategy": {k: round(v, 2) for k, v in self.by_strategy.items()},
            "by_instrument": {k: round(v, 2) for k, v in self.by_instrument.items()},
            "by_time_bucket": {k: round(v, 2) for k, v in self.by_time_bucket.items()},
            "by_regime": {k: round(v, 2) for k, v in self.by_regime.items()},
            "long_net_pnl": round(self.long_net_pnl, 2),
            "short_net_pnl": round(self.short_net_pnl, 2),
            "shadow_only": self.shadow_only,
        }


def build_daily_profitability_report(
    *,
    session_date: str,
    starting_capital: float,
    trades: Sequence[TradeLifecycleRecord],
    opportunities_discovered: int,
    opportunities_rejected: int,
    unrealized_net_pnl: float = 0.0,
    avg_deployed_capital: float = 0.0,
    max_deployed_capital: float = 0.0,
    shadow_only: bool = True,
    now: datetime | None = None,
) -> DailyProfitabilityReport:
    ts = now or datetime.now(UTC)
    closed = [t for t in trades if t.outcome != "OPEN"]
    gross = sum(t.gross_pnl for t in closed)
    costs = sum(t.costs_inr for t in closed)
    slip = sum(t.slippage_inr for t in closed)
    net_real = sum(t.net_pnl for t in closed)
    wins = [t.net_pnl for t in closed if t.net_pnl > 0]
    losses = [t.net_pnl for t in closed if t.net_pnl < 0]
    gp = sum(wins)
    gl = abs(sum(losses))
    pf: float | None = (math.inf if gp > 0 else None) if gl <= 0 else (gp / gl)

    by_strat: dict[str, float] = {}
    by_inst: dict[str, float] = {}
    by_tod: dict[str, float] = {}
    by_reg: dict[str, float] = {}
    long_pnl = 0.0
    short_pnl = 0.0
    for t in closed:
        by_strat[t.strategy_selected] = by_strat.get(t.strategy_selected, 0.0) + t.net_pnl
        by_inst[t.symbol] = by_inst.get(t.symbol, 0.0) + t.net_pnl
        by_tod[t.time_bucket] = by_tod.get(t.time_bucket, 0.0) + t.net_pnl
        by_reg[t.regime] = by_reg.get(t.regime, 0.0) + t.net_pnl
        if t.direction.upper() == "SHORT":
            short_pnl += t.net_pnl
        else:
            long_pnl += t.net_pnl

    total_net = net_real + unrealized_net_pnl
    ret_pct = (total_net / starting_capital * 100.0) if starting_capital > 0 else 0.0
    if not closed and opportunities_discovered == 0:
        day_cls = DayClassification.CORRECTLY_AVOIDED
    elif ret_pct >= 1.5:
        day_cls = DayClassification.EXCEPTIONAL_PROFITABLE
    elif total_net > 0 and abs(ret_pct) > 0.15:
        day_cls = DayClassification.PROFITABLE
    elif abs(ret_pct) <= 0.15:
        day_cls = DayClassification.FLAT_LOW_OPPORTUNITY
    else:
        day_cls = DayClassification.LOSING

    util = (avg_deployed_capital / starting_capital * 100.0) if starting_capital > 0 else 0.0
    return DailyProfitabilityReport(
        session_date=session_date,
        generated_at=ts,
        day_class=day_cls,
        starting_capital=starting_capital,
        ending_equity=starting_capital + total_net,
        realized_net_pnl=net_real,
        unrealized_net_pnl=unrealized_net_pnl,
        gross_realized_pnl=gross,
        total_costs_inr=costs,
        total_slippage_inr=slip,
        avg_deployed_capital=avg_deployed_capital,
        max_deployed_capital=max_deployed_capital,
        capital_utilisation_pct=util,
        trades=len(closed),
        winners=len(wins),
        losers=len(losses),
        avg_winner_inr=(sum(wins) / len(wins)) if wins else 0.0,
        avg_loser_inr=(sum(losses) / len(losses)) if losses else 0.0,
        profit_factor=pf,
        expectancy_inr=(net_real / len(closed)) if closed else 0.0,
        opportunities_discovered=opportunities_discovered,
        opportunities_rejected=opportunities_rejected,
        by_strategy=by_strat,
        by_instrument=by_inst,
        by_time_bucket=by_tod,
        by_regime=by_reg,
        long_net_pnl=long_pnl,
        short_net_pnl=short_pnl,
        shadow_only=shadow_only,
    )


class ControlledAdaptationAdvisor:
    """Strictly read-only offline diagnostic advisor (never mutates live rules)."""

    @staticmethod
    def diagnose(trades: Sequence[TradeLifecycleRecord]) -> list[str]:
        closed = [t for t in trades if t.outcome != "OPEN"]
        if not closed:
            return ["Insufficient closed trades for adaptation diagnostics."]
        notes: list[str] = []
        total_gross = sum(t.gross_pnl for t in closed)
        total_costs = sum(t.costs_inr for t in closed)
        if total_gross > 0 and total_costs / total_gross > 0.40:
            notes.append(
                f"COST_DRAG: fees Rs {total_costs:.0f} consumed >40% of gross "
                f"profit Rs {total_gross:.0f}."
            )
        premature = [t for t in closed if t.net_pnl <= 0 and t.mfe_inr > max(50.0, abs(t.mae_inr))]
        if len(premature) >= 2:
            notes.append(
                f"PREMATURE_OR_TIGHT_EXIT: {len(premature)} losing trades had strong positive MFE."
            )
        by_strat: dict[str, list[float]] = {}
        for t in closed:
            by_strat.setdefault(t.strategy_selected, []).append(t.net_pnl)
        for sname, vals in by_strat.items():
            if len(vals) >= 10 and sum(vals) < 0:
                notes.append(
                    f"STRATEGY_REVIEW: {sname} net Rs {sum(vals):+.2f} across {len(vals)} trades."
                )
        if not notes:
            notes.append("No systematic failure flags triggered on current sample.")
        return notes


class IntradayShadowOrchestrator:
    """Full end-to-end intraday decision pipeline strictly in NON-TRADING shadow mode."""

    def __init__(
        self,
        *,
        universe: Sequence[IntradayInstrument] = DEFAULT_INTRADAY_UNIVERSE,
        starting_capital: float = 100_000.0,
        scanner_config: ScannerConfig | None = None,
        allocator_config: AllocatorConfig | None = None,
        allow_short: bool = True,
        cost_model: CostModel | None = None,
    ) -> None:
        self._cost_model = cost_model or CostModel.upstox_intraday()
        self._pre_market = PreMarketScanner(universe=universe)
        self._scanner = IntradayOpportunityScanner(
            universe=universe, config=scanner_config, cost_model=self._cost_model
        )
        self._competition = IntradayStrategyCompetition(
            cost_model=self._cost_model, allow_short=allow_short
        )
        self._allocator = IntradayCapitalAllocator(config=allocator_config)
        self._starting_capital = starting_capital

    def run_cycle(
        self,
        *,
        candles_by_token: Mapping[str, Sequence[Candle]],
        risk_manager: RiskManager,
        daily_history: Mapping[str, Sequence[Candle]] | None = None,
        spreads_bps: Mapping[str, float] | None = None,
        adv_turnover_inr: Mapping[str, float] | None = None,
        now: datetime | None = None,
        report_path: Path | None = None,
    ) -> dict[str, Any]:
        ts = now or datetime.now(UTC)
        pre_cands = self._pre_market.scan(daily_history=daily_history)
        candidates: list[IntradayOpportunityCandidate] = self._scanner.scan(
            candles_by_token=candles_by_token,
            spreads_bps=spreads_bps,
            adv_turnover_inr=adv_turnover_inr,
            now=ts,
        )
        selected_cands = [c for c in candidates if c.selected]
        rejected_cands = [c for c in candidates if not c.selected]

        winners, comp_rejected = self._competition.compete(
            candidates=candidates,
            candles_by_token=candles_by_token,
            now=ts,
        )
        cap_state = IntradayCapitalState(
            starting_capital=self._starting_capital,
            cash=self._starting_capital,
            open_long_notional=0.0,
            open_short_notional=0.0,
            pending_buy_notional=0.0,
            pending_short_notional=0.0,
            realized_pnl=0.0,
            unrealized_pnl=0.0,
        )
        marks = {tok: bars[-1].close for tok, bars in candles_by_token.items() if bars}
        alloc = self._allocator.allocate_batch(
            proposals=winners,
            capital_state=cap_state,
            risk_manager=risk_manager,
            marks=marks,
            now=ts,
        )
        shadow_decisions = [
            TradeLifecycleRecord(
                trade_id=f"shd-{o.proposal.proposal_id}",
                discovered_at=ts,
                instrument_token=o.proposal.instrument_token,
                symbol=o.proposal.symbol,
                direction=o.proposal.direction,
                strategy_selected=o.proposal.strategy_name,
                competing_strategies=o.proposal.competing_strategies,
                risk_approved=True,
                risk_reason="approved_shadow",
                planned_entry=o.proposal.entry_price,
                fill_status="SHADOW_ONLY",
                fill_source="shadow_only",
                fill_price=o.proposal.entry_price,
                quantity=o.final_qty,
                stop_price=o.proposal.stop_price,
                target_price=o.proposal.target_price,
                costs_inr=o.proposal.estimated_round_trip_cost_inr,
                regime=str(o.proposal.metadata.get("regime", "UNKNOWN")),
                outcome="OPEN",
            ).to_dict()
            for o in alloc.orders
        ]
        deployed_shadow = sum(o.notional_inr for o in alloc.orders)
        report = build_daily_profitability_report(
            session_date=ts.date().isoformat(),
            starting_capital=self._starting_capital,
            trades=[],
            opportunities_discovered=len(candidates),
            opportunities_rejected=len(rejected_cands) + len(comp_rejected),
            avg_deployed_capital=deployed_shadow,
            max_deployed_capital=deployed_shadow,
            shadow_only=True,
            now=ts,
        )
        payload: dict[str, Any] = {
            "timestamp": ts.isoformat(),
            "shadow_only": True,
            "orders_submitted": 0,
            "pre_market_count": len(pre_cands),
            "opportunities_total": len(candidates),
            "opportunities_selected": len(selected_cands),
            "opportunities_rejected": len(rejected_cands),
            "competition_winners": len(winners),
            "competition_rejected": len(comp_rejected),
            "allocator_orders": len(alloc.orders),
            "allocator_expected_net_inr": alloc.total_expected_net_inr,
            "allocator_rationale": alloc.rationale,
            "shadow_decisions": shadow_decisions,
            "rejected_opportunities": [
                {
                    "symbol": c.symbol,
                    "direction": c.direction,
                    "reason": c.rejection_reason or "below_rank_cutoff",
                    "expected_net_inr": c.expected_net_inr,
                }
                for c in rejected_cands
            ],
            "daily_report": report.to_dict(),
        }
        atr_by_symbol: dict[str, dict[str, Any]] = {}
        atr_ready_count = 0
        for tok, bars in sorted(candles_by_token.items()):
            ind = ATR(14)
            for b in bars:
                ind.update(b.high, b.low, b.close)
            val = ind.value
            ready = val is not None and math.isfinite(val) and val > 0
            if ready:
                atr_ready_count += 1
            atr_by_symbol[tok] = {
                "candles": len(bars),
                "atr_14": round(val, 4) if ready and val is not None else None,
                "ready": ready,
            }
        payload["atr_readiness"] = {
            "period": 14,
            "ready_count": atr_ready_count,
            "not_ready_count": len(candles_by_token) - atr_ready_count,
            "by_symbol": atr_by_symbol,
        }
        if report_path is not None:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = report_path.with_name(f".{report_path.name}.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, report_path)
        return payload
