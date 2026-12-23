"""Unified structured contracts for Trade Decisions and Phase-2+ Event/Knowledge buses."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4


class DecisionAction(StrEnum):
    """Explicit 7-way outcome vocabulary from Section 6 of the Master Directive."""

    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    WAIT = "WAIT"
    REDUCE = "REDUCE"
    REJECT = "REJECT"
    REASSESS = "REASSESS"


def _json_safe(value: float | None) -> float | None:
    if value is None:
        return None
    if math.isfinite(value):
        return float(value)
    return None


@dataclass(slots=True)
class TradeDecisionRecord:
    """25-field structured decision contract emitted for every evaluated trade candidate."""

    # Core identification & context (1-6)
    instrument: str
    direction: str  # LONG, EXIT, HOLD, NONE
    horizon: str  # e.g. cnc_swing_21d, intraday_5m
    market_regime: str
    sector_context: str
    opportunity_explanation: str

    # Strategy & Predictive Intelligence (7-13)
    strategy_selected: str
    alternative_strategies: list[str] = field(default_factory=list)
    model_predictions: dict[str, Any] = field(default_factory=dict)
    expected_gross_return_pct: float = 0.0
    probability_positive: float | None = None
    uncertainty_pct: float | None = None
    expected_volatility_pct: float | None = None

    # Execution & Exit Structure (14-18)
    entry_conditions: str = ""
    execution_method: str = "MARKET_CNC"
    stop_and_invalidation: str = ""
    profit_taking_conditions: str = ""
    expected_holding_period: str = ""

    # Cost, Net Expected Value & Sizing (19-25)
    estimated_transaction_costs_inr: float = 0.0
    estimated_cost_pct: float = 0.0
    expected_net_return_pct: float = 0.0
    risk_reward_ratio: float | None = None
    portfolio_impact: str = ""
    position_size_qty: int = 0
    position_notional_inr: float = 0.0
    risk_approved: bool = False
    risk_rejection_reason: str = ""
    final_decision: DecisionAction = DecisionAction.WAIT
    decision_rationale: str = ""

    # Provenance & Audit Metadata
    decision_id: str = field(default_factory=lambda: f"dec-{uuid4().hex[:12]}")
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a strict finite JSON dictionary."""
        return {
            "decision_id": self.decision_id,
            "timestamp": self.timestamp.isoformat(),
            "instrument": self.instrument,
            "direction": self.direction,
            "horizon": self.horizon,
            "market_regime": self.market_regime,
            "sector_context": self.sector_context,
            "opportunity_explanation": self.opportunity_explanation,
            "strategy_selected": self.strategy_selected,
            "alternative_strategies": list(self.alternative_strategies),
            "model_predictions": dict(self.model_predictions),
            "expected_gross_return_pct": _json_safe(self.expected_gross_return_pct),
            "probability_positive": _json_safe(self.probability_positive),
            "uncertainty_pct": _json_safe(self.uncertainty_pct),
            "expected_volatility_pct": _json_safe(self.expected_volatility_pct),
            "entry_conditions": self.entry_conditions,
            "execution_method": self.execution_method,
            "stop_and_invalidation": self.stop_and_invalidation,
            "profit_taking_conditions": self.profit_taking_conditions,
            "expected_holding_period": self.expected_holding_period,
            "estimated_transaction_costs_inr": _json_safe(self.estimated_transaction_costs_inr),
            "estimated_cost_pct": _json_safe(self.estimated_cost_pct),
            "expected_net_return_pct": _json_safe(self.expected_net_return_pct),
            "risk_reward_ratio": _json_safe(self.risk_reward_ratio),
            "portfolio_impact": self.portfolio_impact,
            "position_size_qty": self.position_size_qty,
            "position_notional_inr": _json_safe(self.position_notional_inr),
            "risk_approved": self.risk_approved,
            "risk_rejection_reason": self.risk_rejection_reason,
            "final_decision": self.final_decision.value,
            "decision_rationale": self.decision_rationale,
            "evidence": dict(self.evidence),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TradeDecisionRecord:
        return cls(
            decision_id=str(raw["decision_id"]),
            timestamp=datetime.fromisoformat(str(raw["timestamp"])),
            instrument=str(raw["instrument"]),
            direction=str(raw["direction"]),
            horizon=str(raw["horizon"]),
            market_regime=str(raw["market_regime"]),
            sector_context=str(raw.get("sector_context", "")),
            opportunity_explanation=str(raw.get("opportunity_explanation", "")),
            strategy_selected=str(raw.get("strategy_selected", "")),
            alternative_strategies=[str(s) for s in raw.get("alternative_strategies", [])],
            model_predictions=dict(raw.get("model_predictions", {})),
            expected_gross_return_pct=float(raw.get("expected_gross_return_pct") or 0.0),
            probability_positive=(
                float(raw["probability_positive"])
                if raw.get("probability_positive") is not None
                else None
            ),
            uncertainty_pct=(
                float(raw["uncertainty_pct"])
                if raw.get("uncertainty_pct") is not None
                else None
            ),
            expected_volatility_pct=(
                float(raw["expected_volatility_pct"])
                if raw.get("expected_volatility_pct") is not None
                else None
            ),
            entry_conditions=str(raw.get("entry_conditions", "")),
            execution_method=str(raw.get("execution_method", "MARKET_CNC")),
            stop_and_invalidation=str(raw.get("stop_and_invalidation", "")),
            profit_taking_conditions=str(raw.get("profit_taking_conditions", "")),
            expected_holding_period=str(raw.get("expected_holding_period", "")),
            estimated_transaction_costs_inr=float(
                raw.get("estimated_transaction_costs_inr") or 0.0
            ),
            estimated_cost_pct=float(raw.get("estimated_cost_pct") or 0.0),
            expected_net_return_pct=float(raw.get("expected_net_return_pct") or 0.0),
            risk_reward_ratio=(
                float(raw["risk_reward_ratio"])
                if raw.get("risk_reward_ratio") is not None
                else None
            ),
            portfolio_impact=str(raw.get("portfolio_impact", "")),
            position_size_qty=int(raw.get("position_size_qty") or 0),
            position_notional_inr=float(raw.get("position_notional_inr") or 0.0),
            risk_approved=bool(raw.get("risk_approved", False)),
            risk_rejection_reason=str(raw.get("risk_rejection_reason", "")),
            final_decision=DecisionAction(str(raw.get("final_decision", "WAIT"))),
            decision_rationale=str(raw.get("decision_rationale", "")),
            evidence=dict(raw.get("evidence", {})),
        )


@dataclass(slots=True, frozen=True)
class EventEnvelope:
    """Phase-2+ typed event envelope for inter-loop agent messaging."""

    event_type: str
    source_agent: str
    instrument: str = "*"
    priority: int = 5
    dedup_key: str = ""
    expires_at: datetime | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: f"evt-{uuid4().hex[:12]}")
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


EventHandler = Callable[[EventEnvelope], Coroutine[Any, Any, None] | None]


@runtime_checkable
class EventBus(Protocol):
    """Phase-2+ asynchronous publish/subscribe interface boundary."""

    async def publish(self, event: EventEnvelope) -> bool:
        """Enqueue ``event`` returning False if deduplicated or expired."""
        ...

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        """Register ``handler`` to receive matching events."""
        ...


@runtime_checkable
class KnowledgeStore(Protocol):
    """Persistent knowledge-store interface shared across trading & research loops."""

    def record_trade_decision(self, record: TradeDecisionRecord) -> None:
        """Persist a 25-field ``TradeDecisionRecord``."""
        ...

    def recent_trade_decisions(
        self, *, limit: int = 50, instrument: str | None = None
    ) -> list[TradeDecisionRecord]:
        """Retrieve recent recorded trade decisions (newest first)."""
        ...

    def record_event(self, event: EventEnvelope) -> None:
        """Persist an emitted system/agent event for replay & audit."""
        ...
