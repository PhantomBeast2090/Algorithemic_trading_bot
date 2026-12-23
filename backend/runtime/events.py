"""Event taxonomy, priority levels, and factory helpers for Phase 2+ Loops A–J."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import IntEnum, StrEnum
from typing import Any

from agents.contracts import EventEnvelope


class EventType(StrEnum):
    """Consistent Phase-2 intelligence taxonomy across DataHub & Loops A–B."""

    # Loop A: Data Acquisition & Feed Health
    MARKET_TICK_RECEIVED = "MARKET_TICK_RECEIVED"
    MARKET_CANDLE_CLOSED = "MARKET_CANDLE_CLOSED"
    MARKET_SNAPSHOT_READY = "MARKET_SNAPSHOT_READY"
    DATA_SOURCE_DEGRADED = "DATA_SOURCE_DEGRADED"
    DATA_SOURCE_RECOVERED = "DATA_SOURCE_RECOVERED"

    # Loop B: Market Intelligence & Evolving MarketState
    MARKET_OBSERVATION_UPDATED = "MARKET_OBSERVATION_UPDATED"
    MARKET_REGIME_CHANGED = "MARKET_REGIME_CHANGED"
    VOLATILITY_EXPANSION_DETECTED = "VOLATILITY_EXPANSION_DETECTED"
    VOLATILITY_CONTRACTION_DETECTED = "VOLATILITY_CONTRACTION_DETECTED"
    BREADTH_DETERIORATION = "BREADTH_DETERIORATION"
    BREADTH_IMPROVEMENT = "BREADTH_IMPROVEMENT"
    SECTOR_ROTATION_DETECTED = "SECTOR_ROTATION_DETECTED"
    CORRELATION_BREAKDOWN = "CORRELATION_BREAKDOWN"
    LIQUIDITY_DETERIORATION = "LIQUIDITY_DETERIORATION"
    MARKET_ANOMALY_DETECTED = "MARKET_ANOMALY_DETECTED"

    # Loop C: Opportunity Discovery
    OPPORTUNITY_CANDIDATE_DISCOVERED = "OPPORTUNITY_CANDIDATE_DISCOVERED"
    OPPORTUNITY_CANDIDATE_REJECTED = "OPPORTUNITY_CANDIDATE_REJECTED"
    OPPORTUNITY_INVALIDATED = "OPPORTUNITY_INVALIDATED"

    # Stock Research Agent
    STOCK_RESEARCH_COMPLETED = "STOCK_RESEARCH_COMPLETED"
    STOCK_RESEARCH_FAILED = "STOCK_RESEARCH_FAILED"
    EVIDENCE_REQUESTED = "EVIDENCE_REQUESTED"

    # Loop D: Strategy Competition, Decisions & Shadow Outcomes
    STRATEGY_PROPOSAL_GENERATED = "STRATEGY_PROPOSAL_GENERATED"
    STRATEGY_CHALLENGE_RAISED = "STRATEGY_CHALLENGE_RAISED"
    STRATEGY_HYPOTHESIS_WITHDRAWN = "STRATEGY_HYPOTHESIS_WITHDRAWN"
    TRADE_DECISION_PROPOSED = "TRADE_DECISION_PROPOSED"
    REASSESSMENT_TRIGGERED = "REASSESSMENT_TRIGGERED"
    SHADOW_OUTCOME_UPDATED = "SHADOW_OUTCOME_UPDATED"

    # Runtime Supervision & Health
    AGENT_HEARTBEAT = "AGENT_HEARTBEAT"
    AGENT_ERROR = "AGENT_ERROR"
    RUNTIME_STARTED = "RUNTIME_STARTED"
    RUNTIME_STOPPED = "RUNTIME_STOPPED"


class EventPriority(IntEnum):
    """Smaller numeric integer = higher dispatch priority in PriorityQueue."""

    CRITICAL = 1
    HIGH = 2
    NORMAL = 5
    LOW = 8


def build_event(
    event_type: EventType | str,
    source_agent: str,
    *,
    instrument: str = "*",
    priority: EventPriority | int = EventPriority.NORMAL,
    dedup_key: str = "",
    ttl_seconds: float | None = None,
    payload: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> EventEnvelope:
    """Construct a typed ``EventEnvelope`` with optional TTL expiration."""
    ts = now or datetime.now(UTC)
    exp = (ts + timedelta(seconds=ttl_seconds)) if ttl_seconds and ttl_seconds > 0 else None
    et = event_type.value if isinstance(event_type, EventType) else str(event_type)
    return EventEnvelope(
        event_type=et,
        source_agent=source_agent,
        instrument=instrument,
        priority=int(priority),
        dedup_key=dedup_key,
        expires_at=exp,
        payload=dict(payload or {}),
        timestamp=ts,
    )
