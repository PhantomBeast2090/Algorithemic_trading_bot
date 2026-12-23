"""SQLite WAL persistent store for decisions, events, MarketState, and agent health.

Preserves all Phase 1 ``trade_decisions`` behavior while adding Phase 2 durable
event queue status tracking (``PENDING -> DISPATCHED / EXPIRED / DEAD_LETTER``),
``market_state_snapshots``, ``agent_health``, and ``data_source_health``.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agents.contracts import EventEnvelope, TradeDecisionRecord
from agents.market_state import MarketState
from agents.opportunity_contracts import (
    OpportunityCandidate,
    ShadowOutcomeRecord,
    ShadowOutcomeStatus,
    StockResearchDossier,
    StrategyCompetitionResult,
)

DEFAULT_KNOWLEDGE_DB_PATH = Path(".memory/decisions.db")


def _ensure_column(
    conn: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


class SQLiteKnowledgeStore:
    """Durable WAL-mode SQLite knowledge & event store across Phases 1–6."""

    def __init__(self, db_path: Path = DEFAULT_KNOWLEDGE_DB_PATH) -> None:
        self._db_path = db_path
        self._init_db()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=15.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trade_decisions (
                    decision_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    final_decision TEXT NOT NULL,
                    strategy_selected TEXT NOT NULL,
                    risk_approved INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_td_ts_inst
                ON trade_decisions (timestamp DESC, instrument)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS event_log (
                    event_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    source_agent TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    dedup_key TEXT NOT NULL,
                    expires_at TEXT,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'DISPATCHED',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT ''
                )
                """
            )
            _ensure_column(conn, "event_log", "status", "TEXT NOT NULL DEFAULT 'DISPATCHED'")
            _ensure_column(conn, "event_log", "attempts", "INTEGER NOT NULL DEFAULT 0")
            _ensure_column(conn, "event_log", "last_error", "TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_event_status_prio
                ON event_log (status, priority, timestamp)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_event_dedup
                ON event_log (dedup_key, timestamp DESC)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS market_state_snapshots (
                    state_version INTEGER PRIMARY KEY AUTOINCREMENT,
                    updated_at TEXT NOT NULL,
                    primary_regime TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_health (
                    agent_name TEXT PRIMARY KEY,
                    state TEXT NOT NULL,
                    last_heartbeat TEXT NOT NULL,
                    events_processed INTEGER NOT NULL,
                    errors INTEGER NOT NULL,
                    restarts INTEGER NOT NULL,
                    last_error TEXT NOT NULL,
                    details_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS data_source_health (
                    provider TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    fresh_ratio REAL NOT NULL,
                    stale_count INTEGER NOT NULL,
                    missing_count INTEGER NOT NULL,
                    last_checked TEXT NOT NULL,
                    last_error TEXT NOT NULL,
                    details_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS opportunity_candidates (
                    candidate_id TEXT PRIMARY KEY,
                    discovered_at TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    sector TEXT NOT NULL,
                    status TEXT NOT NULL,
                    composite_score REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_cand_ts_status
                ON opportunity_candidates (discovered_at DESC, status)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stock_research_dossiers (
                    dossier_id TEXT PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    researched_at TEXT NOT NULL,
                    passed_research INTEGER NOT NULL,
                    research_score REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_dossier_ts_inst
                ON stock_research_dossiers (researched_at DESC, instrument)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_competitions (
                    competition_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    market_regime TEXT NOT NULL,
                    winner_strategy TEXT NOT NULL,
                    final_decision TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_comp_ts_inst
                ON strategy_competitions (timestamp DESC, instrument)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_outcomes (
                    decision_id TEXT PRIMARY KEY,
                    instrument TEXT NOT NULL,
                    strategy_selected TEXT NOT NULL,
                    final_decision TEXT NOT NULL,
                    decision_timestamp TEXT NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    outcome_status TEXT NOT NULL,
                    realized_net_return_pct REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_shadow_ts_status
                ON shadow_outcomes (decision_timestamp DESC, outcome_status)
                """
            )
            conn.commit()

    # -- Phase 1 Trade Decisions ----------------------------------------
    def record_trade_decision(self, record: TradeDecisionRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO trade_decisions (
                    decision_id, timestamp, instrument, final_decision,
                    strategy_selected, risk_approved, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.decision_id,
                    record.timestamp.isoformat(),
                    record.instrument,
                    record.final_decision.value,
                    record.strategy_selected,
                    1 if record.risk_approved else 0,
                    record.to_json(),
                ),
            )
            conn.commit()

    def recent_trade_decisions(
        self, *, limit: int = 50, instrument: str | None = None
    ) -> list[TradeDecisionRecord]:
        sql = "SELECT payload_json FROM trade_decisions"
        params: tuple[Any, ...]
        if instrument is not None:
            sql += " WHERE instrument = ?"
            params = (instrument, limit)
        else:
            params = (limit,)
        sql += " ORDER BY timestamp DESC LIMIT ?"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [TradeDecisionRecord.from_dict(json.loads(str(r[0]))) for r in rows]

    # -- Persistent Event Queue & Log -----------------------------------
    def record_event(self, event: EventEnvelope) -> None:
        """Record an already-dispatched event (Phase 1 compatibility)."""
        self._upsert_event(event, status="DISPATCHED", attempts=0, last_error="")

    def enqueue_event(self, event: EventEnvelope) -> None:
        """Persist an event as ``PENDING`` prior to dispatch for crash recovery."""
        self._upsert_event(event, status="PENDING", attempts=0, last_error="")

    def _upsert_event(
        self,
        event: EventEnvelope,
        *,
        status: str,
        attempts: int,
        last_error: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO event_log (
                    event_id, timestamp, event_type, source_agent,
                    instrument, priority, dedup_key, expires_at, payload_json,
                    status, attempts, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.timestamp.isoformat(),
                    event.event_type,
                    event.source_agent,
                    event.instrument,
                    event.priority,
                    event.dedup_key,
                    event.expires_at.isoformat() if event.expires_at else None,
                    json.dumps(event.payload, default=str),
                    status,
                    attempts,
                    last_error,
                ),
            )
            conn.commit()

    def mark_event_status(
        self,
        event_id: str,
        status: str,
        *,
        attempts: int | None = None,
        last_error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            if attempts is not None and last_error is not None:
                conn.execute(
                    """
                    UPDATE event_log
                    SET status = ?, attempts = ?, last_error = ?
                    WHERE event_id = ?
                    """,
                    (status, attempts, last_error, event_id),
                )
            elif last_error is not None:
                conn.execute(
                    "UPDATE event_log SET status = ?, last_error = ? WHERE event_id = ?",
                    (status, last_error, event_id),
                )
            else:
                conn.execute(
                    "UPDATE event_log SET status = ? WHERE event_id = ?",
                    (status, event_id),
                )
            conn.commit()

    def load_pending_events(self, *, limit: int = 500) -> list[EventEnvelope]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT event_id, timestamp, event_type, source_agent, instrument,
                       priority, dedup_key, expires_at, payload_json
                FROM event_log
                WHERE status = 'PENDING'
                ORDER BY priority ASC, timestamp ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out: list[EventEnvelope] = []
        for r in rows:
            exp = datetime.fromisoformat(str(r[7])) if r[7] else None
            out.append(
                EventEnvelope(
                    event_id=str(r[0]),
                    timestamp=datetime.fromisoformat(str(r[1])),
                    event_type=str(r[2]),
                    source_agent=str(r[3]),
                    instrument=str(r[4]),
                    priority=int(r[5]),
                    dedup_key=str(r[6]),
                    expires_at=exp,
                    payload=json.loads(str(r[8])),
                )
            )
        return out

    def has_recent_dedup_key(
        self, dedup_key: str, *, window_seconds: float, now: datetime | None = None
    ) -> bool:
        if not dedup_key or window_seconds <= 0:
            return False
        ref = now or datetime.now(UTC)
        cutoff = (ref - timedelta(seconds=window_seconds)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM event_log
                WHERE dedup_key = ? AND timestamp >= ? AND status != 'EXPIRED'
                LIMIT 1
                """,
                (dedup_key, cutoff),
            ).fetchone()
        return row is not None

    def recent_events(
        self,
        *,
        limit: int = 50,
        event_type: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT event_id, timestamp, event_type, source_agent, instrument, "
            "priority, dedup_key, expires_at, payload_json, status, attempts, last_error "
            "FROM event_log"
        )
        params: tuple[Any, ...]
        if event_type is not None:
            sql += " WHERE event_type = ?"
            params = (event_type, limit)
        else:
            params = (limit,)
        sql += " ORDER BY timestamp DESC LIMIT ?"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "event_id": str(r[0]),
                "timestamp": str(r[1]),
                "event_type": str(r[2]),
                "source_agent": str(r[3]),
                "instrument": str(r[4]),
                "priority": int(r[5]),
                "dedup_key": str(r[6]),
                "expires_at": str(r[7]) if r[7] else None,
                "payload": json.loads(str(r[8])),
                "status": str(r[9]),
                "attempts": int(r[10]),
                "last_error": str(r[11]),
            }
            for r in rows
        ]

    # -- Evolving MarketState Snapshots ---------------------------------
    def save_market_state(self, state: MarketState) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO market_state_snapshots (
                    updated_at, primary_regime, confidence, payload_json
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    state.updated_at.isoformat(),
                    state.primary_regime,
                    state.regime_confidence,
                    state.to_json(),
                ),
            )
            ver = int(cur.lastrowid or state.state_version)
            state.state_version = ver
            conn.execute(
                "UPDATE market_state_snapshots SET payload_json = ? WHERE state_version = ?",
                (state.to_json(), ver),
            )
            conn.commit()
        return ver

    def load_latest_market_state(self) -> MarketState | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT state_version, payload_json
                FROM market_state_snapshots
                ORDER BY state_version DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        ms = MarketState.from_dict(json.loads(str(row[1])))
        ms.state_version = int(row[0])
        return ms

    def market_state_history(self, *, limit: int = 30) -> list[MarketState]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT state_version, payload_json
                FROM market_state_snapshots
                ORDER BY state_version DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out: list[MarketState] = []
        for row in rows:
            ms = MarketState.from_dict(json.loads(str(row[1])))
            ms.state_version = int(row[0])
            out.append(ms)
        return out

    # -- Agent & Data Source Operational Health -------------------------
    def upsert_agent_health(
        self,
        *,
        agent_name: str,
        state: str,
        last_heartbeat: datetime,
        events_processed: int,
        errors: int,
        restarts: int,
        last_error: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO agent_health (
                    agent_name, state, last_heartbeat, events_processed,
                    errors, restarts, last_error, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    agent_name,
                    state,
                    last_heartbeat.isoformat(),
                    int(events_processed),
                    int(errors),
                    int(restarts),
                    last_error,
                    json.dumps(details or {}, default=str),
                ),
            )
            conn.commit()

    def list_agent_health(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT agent_name, state, last_heartbeat, events_processed,
                       errors, restarts, last_error, details_json
                FROM agent_health
                ORDER BY agent_name ASC
                """
            ).fetchall()
        return [
            {
                "agent_name": str(r[0]),
                "state": str(r[1]),
                "last_heartbeat": str(r[2]),
                "events_processed": int(r[3]),
                "errors": int(r[4]),
                "restarts": int(r[5]),
                "last_error": str(r[6]),
                "details": json.loads(str(r[7])),
            }
            for r in rows
        ]

    def upsert_data_source_health(
        self,
        *,
        provider: str,
        status: str,
        fresh_ratio: float,
        stale_count: int,
        missing_count: int,
        last_checked: datetime,
        last_error: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO data_source_health (
                    provider, status, fresh_ratio, stale_count,
                    missing_count, last_checked, last_error, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    provider,
                    status,
                    float(fresh_ratio),
                    int(stale_count),
                    int(missing_count),
                    last_checked.isoformat(),
                    last_error,
                    json.dumps(details or {}, default=str),
                ),
            )
            conn.commit()

    def list_data_source_health(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT provider, status, fresh_ratio, stale_count,
                       missing_count, last_checked, last_error, details_json
                FROM data_source_health
                ORDER BY provider ASC
                """
            ).fetchall()
        return [
            {
                "provider": str(r[0]),
                "status": str(r[1]),
                "fresh_ratio": float(r[2]),
                "stale_count": int(r[3]),
                "missing_count": int(r[4]),
                "last_checked": str(r[5]),
                "last_error": str(r[6]),
                "details": json.loads(str(r[7])),
            }
            for r in rows
        ]

    # -- Phase 3 Discovery, Research, Competition & Shadow Outcomes -----
    def save_opportunity_candidate(self, candidate: OpportunityCandidate) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO opportunity_candidates (
                    candidate_id, discovered_at, instrument, sector, status,
                    composite_score, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate.candidate_id,
                    candidate.discovered_at.isoformat(),
                    candidate.instrument,
                    candidate.sector,
                    candidate.status.value,
                    float(candidate.composite_score),
                    candidate.to_json(),
                ),
            )
            conn.commit()

    def recent_opportunity_candidates(
        self,
        *,
        limit: int = 50,
        status: str | None = None,
        instrument: str | None = None,
    ) -> list[OpportunityCandidate]:
        sql = "SELECT payload_json FROM opportunity_candidates"
        clauses: list[str] = []
        params_list: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params_list.append(status)
        if instrument is not None:
            clauses.append("instrument = ?")
            params_list.append(instrument)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY discovered_at DESC LIMIT ?"
        params_list.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, tuple(params_list)).fetchall()
        return [OpportunityCandidate.from_dict(json.loads(str(r[0]))) for r in rows]

    def save_research_dossier(self, dossier: StockResearchDossier) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO stock_research_dossiers (
                    dossier_id, candidate_id, instrument, researched_at,
                    passed_research, research_score, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dossier.dossier_id,
                    dossier.candidate_id,
                    dossier.instrument,
                    dossier.researched_at.isoformat(),
                    1 if dossier.passed_research else 0,
                    float(dossier.research_score),
                    dossier.to_json(),
                ),
            )
            conn.commit()

    def recent_research_dossiers(
        self, *, limit: int = 50, instrument: str | None = None
    ) -> list[StockResearchDossier]:
        sql = "SELECT payload_json FROM stock_research_dossiers"
        params: tuple[Any, ...]
        if instrument is not None:
            sql += " WHERE instrument = ?"
            params = (instrument, limit)
        else:
            params = (limit,)
        sql += " ORDER BY researched_at DESC LIMIT ?"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [StockResearchDossier.from_dict(json.loads(str(r[0]))) for r in rows]

    def save_strategy_competition(self, competition: StrategyCompetitionResult) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO strategy_competitions (
                    competition_id, timestamp, instrument, market_regime,
                    winner_strategy, final_decision, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    competition.competition_id,
                    competition.timestamp.isoformat(),
                    competition.instrument,
                    competition.market_regime,
                    competition.winner_strategy,
                    competition.final_decision.value,
                    competition.to_json(),
                ),
            )
            conn.commit()

    def recent_strategy_competitions(
        self, *, limit: int = 50, instrument: str | None = None
    ) -> list[StrategyCompetitionResult]:
        sql = "SELECT payload_json FROM strategy_competitions"
        params: tuple[Any, ...]
        if instrument is not None:
            sql += " WHERE instrument = ?"
            params = (instrument, limit)
        else:
            params = (limit,)
        sql += " ORDER BY timestamp DESC LIMIT ?"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [StrategyCompetitionResult.from_dict(json.loads(str(r[0]))) for r in rows]

    def upsert_shadow_outcome(self, record: ShadowOutcomeRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO shadow_outcomes (
                    decision_id, instrument, strategy_selected, final_decision,
                    decision_timestamp, evaluated_at, outcome_status,
                    realized_net_return_pct, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.decision_id,
                    record.instrument,
                    record.strategy_selected,
                    record.final_decision,
                    record.decision_timestamp.isoformat(),
                    record.evaluated_at.isoformat(),
                    record.outcome_status.value,
                    float(record.realized_net_return_pct),
                    record.to_json(),
                ),
            )
            conn.commit()

    def list_shadow_outcomes(
        self,
        *,
        limit: int = 100,
        status: ShadowOutcomeStatus | str | None = None,
        instrument: str | None = None,
    ) -> list[ShadowOutcomeRecord]:
        sql = "SELECT payload_json FROM shadow_outcomes"
        clauses: list[str] = []
        params_list: list[Any] = []
        if status is not None:
            st = status.value if isinstance(status, ShadowOutcomeStatus) else str(status)
            clauses.append("outcome_status = ?")
            params_list.append(st)
        if instrument is not None:
            clauses.append("instrument = ?")
            params_list.append(instrument)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY decision_timestamp DESC LIMIT ?"
        params_list.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, tuple(params_list)).fetchall()
        return [ShadowOutcomeRecord.from_dict(json.loads(str(r[0]))) for r in rows]
