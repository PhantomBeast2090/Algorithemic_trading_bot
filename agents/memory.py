"""Agent 7: Memory Agent — persistent SQLite experiment, decision, and finding store.

Prevents repeated unsuccessful hypotheses, tracks validated improvements, and
audits every agent decision in durable structured storage rather than
transient conversation history.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.schemas import AgentDecision, AgentRole, hypothesis_fingerprint

DEFAULT_MEMORY_DIR = Path(".memory")


@dataclass(slots=True)
class HypothesisRecord:
    fingerprint: str
    strategy_name: str
    base_version: str
    candidate_version: str
    hypothesis: str
    parameters: dict[str, Any]
    status: str  # PROPOSED, VALIDATED, REJECTED, INCONCLUSIVE
    metrics: dict[str, Any]
    reason: str
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: tuple[Any, ...]) -> HypothesisRecord:
        return cls(
            fingerprint=str(row[0]),
            strategy_name=str(row[1]),
            base_version=str(row[2]),
            candidate_version=str(row[3]),
            hypothesis=str(row[4]),
            parameters=json.loads(str(row[5])),
            status=str(row[6]),
            metrics=json.loads(str(row[7])),
            reason=str(row[8]),
            created_at=str(row[9]),
            updated_at=str(row[10]),
        )


@dataclass(slots=True)
class FindingRecord:
    finding_id: str
    created_at: str
    category: str
    strategy_name: str
    summary: str
    evidence: dict[str, Any]

    @classmethod
    def from_row(cls, row: tuple[Any, ...]) -> FindingRecord:
        return cls(
            finding_id=str(row[0]),
            created_at=str(row[1]),
            category=str(row[2]),
            strategy_name=str(row[3]),
            summary=str(row[4]),
            evidence=json.loads(str(row[5])),
        )


class MemoryAgent:
    """Persistent SQLite memory for decisions, hypotheses, and research findings."""

    def __init__(self, root_dir: Path = DEFAULT_MEMORY_DIR) -> None:
        self._root = root_dir
        self._db_path = root_dir / "memory.db"
        self._init_db()

    def _init_db(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS decisions (
                    decision_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    agent_role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    outcome TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS hypotheses (
                    fingerprint TEXT PRIMARY KEY,
                    strategy_name TEXT NOT NULL,
                    base_version TEXT NOT NULL,
                    candidate_version TEXT NOT NULL,
                    hypothesis TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS findings (
                    finding_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    category TEXT NOT NULL,
                    strategy_name TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    evidence_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def record_decision(self, decision: AgentDecision) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO decisions (
                    decision_id, timestamp, agent_role, action, summary, evidence_json, outcome
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.decision_id,
                    decision.timestamp.isoformat(),
                    decision.agent_role.value,
                    decision.action,
                    decision.summary,
                    json.dumps(decision.evidence, default=str),
                    decision.outcome,
                ),
            )
            conn.commit()

    def recent_decisions(
        self, *, limit: int = 50, role: AgentRole | None = None
    ) -> list[AgentDecision]:
        query = (
            "SELECT decision_id, timestamp, agent_role, action, summary, evidence_json, outcome "
            "FROM decisions"
        )
        params: tuple[Any, ...]
        if role is not None:
            query += " WHERE agent_role = ?"
            params = (role.value,)
        else:
            params = ()
        query += " ORDER BY timestamp DESC LIMIT ?"
        params = (*params, limit)

        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(query, params).fetchall()

        return [
            AgentDecision(
                decision_id=str(r[0]),
                timestamp=datetime.fromisoformat(str(r[1])),
                agent_role=AgentRole(str(r[2])),
                action=str(r[3]),
                summary=str(r[4]),
                evidence=json.loads(str(r[5])),
                outcome=str(r[6]),
            )
            for r in rows
        ]

    def record_hypothesis(
        self,
        *,
        strategy_name: str,
        base_version: str,
        candidate_version: str,
        hypothesis: str,
        parameters: dict[str, Any],
        status: str = "PROPOSED",
        metrics: dict[str, Any] | None = None,
        reason: str = "",
        fingerprint: str | None = None,
    ) -> HypothesisRecord:
        fp = fingerprint or hypothesis_fingerprint(strategy_name, parameters)
        now_iso = datetime.now(UTC).isoformat()
        rec = HypothesisRecord(
            fingerprint=fp,
            strategy_name=strategy_name,
            base_version=base_version,
            candidate_version=candidate_version,
            hypothesis=hypothesis,
            parameters=dict(parameters),
            status=status,
            metrics=dict(metrics or {}),
            reason=reason,
            created_at=now_iso,
            updated_at=now_iso,
        )
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO hypotheses (
                    fingerprint, strategy_name, base_version, candidate_version,
                    hypothesis, parameters_json, status, metrics_json, reason,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.fingerprint,
                    rec.strategy_name,
                    rec.base_version,
                    rec.candidate_version,
                    rec.hypothesis,
                    json.dumps(rec.parameters, sort_keys=True),
                    rec.status,
                    json.dumps(rec.metrics, default=str),
                    rec.reason,
                    rec.created_at,
                    rec.updated_at,
                ),
            )
            conn.commit()
        return rec

    def update_hypothesis_outcome(
        self,
        fingerprint: str,
        *,
        status: str,
        metrics: dict[str, Any] | None = None,
        reason: str = "",
    ) -> None:
        now_iso = datetime.now(UTC).isoformat()
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                UPDATE hypotheses
                SET status = ?, metrics_json = ?, reason = ?, updated_at = ?
                WHERE fingerprint = ?
                """,
                (
                    status,
                    json.dumps(metrics or {}, default=str),
                    reason,
                    now_iso,
                    fingerprint,
                ),
            )
            conn.commit()

    def was_hypothesis_tried(
        self, strategy_name: str, parameters: dict[str, Any]
    ) -> HypothesisRecord | None:
        fp = hypothesis_fingerprint(strategy_name, parameters)
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT fingerprint, strategy_name, base_version, candidate_version,
                       hypothesis, parameters_json, status, metrics_json, reason,
                       created_at, updated_at
                FROM hypotheses WHERE fingerprint = ?
                """,
                (fp,),
            ).fetchone()
        return HypothesisRecord.from_row(row) if row is not None else None

    def _list_hypotheses(
        self, *, strategy_name: str | None = None, status: str | None = None
    ) -> list[HypothesisRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if strategy_name is not None:
            clauses.append("strategy_name = ?")
            params.append(strategy_name)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        query = (
            "SELECT fingerprint, strategy_name, base_version, candidate_version, "
            "hypothesis, parameters_json, status, metrics_json, reason, "
            f"created_at, updated_at FROM hypotheses{where} ORDER BY updated_at DESC"
        )
        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [HypothesisRecord.from_row(r) for r in rows]

    def get_failed_hypotheses(
        self, strategy_name: str | None = None
    ) -> list[HypothesisRecord]:
        return self._list_hypotheses(strategy_name=strategy_name, status="REJECTED")

    def get_validated_improvements(
        self, strategy_name: str | None = None
    ) -> list[HypothesisRecord]:
        return self._list_hypotheses(strategy_name=strategy_name, status="VALIDATED")

    def store_finding(
        self,
        *,
        category: str,
        strategy_name: str,
        summary: str,
        evidence: dict[str, Any] | None = None,
    ) -> FindingRecord:
        rec = FindingRecord(
            finding_id=f"fnd-{uuid.uuid4().hex[:10]}",
            created_at=datetime.now(UTC).isoformat(),
            category=category,
            strategy_name=strategy_name,
            summary=summary,
            evidence=dict(evidence or {}),
        )
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO findings (
                    finding_id, created_at, category, strategy_name, summary, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.finding_id,
                    rec.created_at,
                    rec.category,
                    rec.strategy_name,
                    rec.summary,
                    json.dumps(rec.evidence, default=str),
                ),
            )
            conn.commit()
        return rec

    def retrieve_findings(
        self,
        *,
        strategy_name: str | None = None,
        category: str | None = None,
        limit: int = 20,
    ) -> list[FindingRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if strategy_name is not None:
            clauses.append("strategy_name = ?")
            params.append(strategy_name)
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        query = (
            "SELECT finding_id, created_at, category, strategy_name, summary, evidence_json "
            f"FROM findings{where} ORDER BY created_at DESC LIMIT ?"
        )
        params.append(limit)
        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [FindingRecord.from_row(r) for r in rows]
