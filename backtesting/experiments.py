"""Reproducible experiment tracking with holdout contamination protection.

Uses Python's built-in ``sqlite3`` + JSON run artifacts (no external server or
heavyweight dependencies) so experiment tracking works cleanly on modest local
hardware while capturing full provenance for every validation run.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from backend.marketdata.models import Candle, Interval

DEFAULT_EXPERIMENTS_DIR = Path(".experiments")

Partition = Literal["train", "validation", "holdout", "full"]


class HoldoutContaminationError(RuntimeError):
    """Raised when attempting repeated evaluations against the same holdout dataset."""


def compute_dataset_id(
    candles_by_symbol: dict[str, list[Candle]], interval: Interval
) -> str:
    """Compute a deterministic SHA-256 fingerprint for a candle dataset."""
    hasher = hashlib.sha256()
    hasher.update(interval.value.encode("utf-8"))
    for sym in sorted(candles_by_symbol):
        candles = candles_by_symbol[sym]
        hasher.update(f"|{sym}:{len(candles)}".encode())
        for c in candles:
            hasher.update(
                f",{c.start_time.isoformat()}:{c.open:.6f}:{c.high:.6f}:"
                f"{c.low:.6f}:{c.close:.6f}:{c.volume}".encode()
            )
    return hasher.hexdigest()[:16]


@dataclass(slots=True)
class ExperimentRecord:
    strategy_name: str
    strategy_version: str
    profile: str
    parameters: dict[str, Any]
    dataset_id: str
    symbols: list[str]
    timeframe: str
    train_period: str
    validation_period: str
    test_period: str
    partition: Partition
    cost_assumptions: dict[str, Any]
    execution_assumptions: dict[str, Any]
    performance_metrics: dict[str, Any]
    risk_metrics: dict[str, Any]
    validation_status: str
    decision_reason: str
    experiment_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExperimentRecord:
        return cls(**data)


class ExperimentStore:
    """SQLite-indexed + JSON-backed store for reproducible research experiments."""

    def __init__(self, root_dir: Path = DEFAULT_EXPERIMENTS_DIR) -> None:
        self._root = root_dir
        self._db_path = root_dir / "experiments.db"
        self._runs_dir = root_dir / "runs"
        self._init_storage()

    def _init_storage(self) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        self._runs_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS experiments (
                    experiment_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    strategy_name TEXT NOT NULL,
                    strategy_version TEXT NOT NULL,
                    profile TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    partition TEXT NOT NULL,
                    validation_status TEXT NOT NULL,
                    decision_reason TEXT NOT NULL,
                    total_return_pct REAL,
                    sharpe REAL,
                    profit_factor TEXT,
                    num_trades INTEGER,
                    artifact_path TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def holdout_access_count(self, dataset_id: str, strategy_name: str) -> int:
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM experiments
                WHERE dataset_id = ? AND strategy_name = ? AND partition = 'holdout'
                """,
                (dataset_id, strategy_name),
            ).fetchone()
        return int(row[0]) if row else 0

    def record(
        self,
        record: ExperimentRecord,
        *,
        allow_repeated_holdout: bool = False,
    ) -> Path:
        """Persist an experiment record, enforcing the holdout-access guard."""
        if (
            record.partition == "holdout"
            and not allow_repeated_holdout
            and self.holdout_access_count(record.dataset_id, record.strategy_name) >= 1
        ):
            raise HoldoutContaminationError(
                f"Holdout dataset {record.dataset_id} has already been evaluated for "
                f"{record.strategy_name}. Refusing repeated holdout access to prevent "
                "data leakage/overfitting."
            )

        artifact_path = self._runs_dir / f"{record.experiment_id}.json"
        artifact_path.write_text(
            json.dumps(record.to_dict(), indent=2, allow_nan=False)
        )

        perf = record.performance_metrics
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO experiments (
                    experiment_id, created_at, strategy_name, strategy_version,
                    profile, dataset_id, timeframe, partition, validation_status,
                    decision_reason, total_return_pct, sharpe, profit_factor,
                    num_trades, artifact_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.experiment_id,
                    record.created_at,
                    record.strategy_name,
                    record.strategy_version,
                    record.profile,
                    record.dataset_id,
                    record.timeframe,
                    record.partition,
                    record.validation_status,
                    record.decision_reason,
                    perf.get("total_return_pct"),
                    perf.get("sharpe"),
                    str(perf.get("profit_factor", "")),
                    perf.get("num_trades"),
                    str(artifact_path),
                ),
            )
            conn.commit()
        return artifact_path

    def get(self, experiment_id: str) -> ExperimentRecord | None:
        with sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT artifact_path FROM experiments WHERE experiment_id = ?",
                (experiment_id,),
            ).fetchone()
        if row is None:
            return None
        path = Path(str(row[0]))
        if not path.exists():
            return None
        return ExperimentRecord.from_dict(json.loads(path.read_text()))

    def list_recent(
        self, *, limit: int = 20, strategy_name: str | None = None
    ) -> list[ExperimentRecord]:
        query = "SELECT artifact_path FROM experiments"
        params: tuple[Any, ...]
        if strategy_name is not None:
            query += " WHERE strategy_name = ?"
            params = (strategy_name,)
        else:
            params = ()
        query += " ORDER BY created_at DESC LIMIT ?"
        params = (*params, limit)

        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(query, params).fetchall()

        records: list[ExperimentRecord] = []
        for (art_path,) in rows:
            p = Path(str(art_path))
            if p.exists():
                records.append(ExperimentRecord.from_dict(json.loads(p.read_text())))
        return records
