"""Phase 3.11 — Point-in-Time Data Provenance & Immutable Source Manifest Registry.

Tracks every authoritative NSE archive, symbol-change table, Bhavcopy anchor,
and market-data feed with content checksums, publication/effective dates, parser
versions, and verification statuses. Raw source files are cached separately from
normalized/derived tables and never overwritten by transformations.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from agents.alpha_research.contracts import sanitize_dict

DEFAULT_PIT_V2_DB_PATH = Path(".state/pit_universe_v2.db")
DEFAULT_PIT_RAW_CACHE_DIR = Path(".state/pit_raw_cache")
PARSER_VERSION = "phase3_11_v1"


class VerificationStatus(StrEnum):
    """Explicit verification confidence for PIT membership, identity & CA records."""

    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    INFERRED = "INFERRED"
    UNRESOLVED = "UNRESOLVED"
    CONFLICTING = "CONFLICTING"


class SourceType(StrEnum):
    """Canonical origin of a PIT market-data or constituent record."""

    NSE_OFFICIAL_ARCHIVE = "NSE_OFFICIAL_ARCHIVE"
    NSE_SECURITY_MASTER = "NSE_SECURITY_MASTER"
    NSE_SYMBOL_CHANGE = "NSE_SYMBOL_CHANGE"
    NSE_BHAVCOPY = "NSE_BHAVCOPY"
    YFINANCE_OHLCV = "YFINANCE_OHLCV"
    YFINANCE_ACTIONS = "YFINANCE_ACTIONS"
    SECONDARY_CORROBORATION = "SECONDARY_CORROBORATION"


class MissingDataClass(StrEnum):
    """Explicit diagnostic taxonomy for non-present OHLCV observations."""

    EXCHANGE_HOLIDAY = "EXCHANGE_HOLIDAY"
    NO_TRADE = "NO_TRADE"
    TRADING_SUSPENSION = "TRADING_SUSPENSION"
    DELISTED_MERGER = "DELISTED_MERGER"
    DELISTED_DISTRESS = "DELISTED_DISTRESS"
    PROVIDER_DATA_GAP = "PROVIDER_DATA_GAP"
    PRE_LISTING = "PRE_LISTING"
    UNKNOWN_MISSING = "UNKNOWN_MISSING"


def canonical_sha256(payload: Any, *, length: int = 16) -> str:
    """Compute a deterministic truncated SHA-256 over strictly finite JSON."""
    clean = sanitize_dict(payload) if isinstance(payload, dict) else payload
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:length]


def bytes_sha256(data: bytes) -> str:
    """Return full 64-char hex SHA-256 digest for immutable raw bytes."""
    return hashlib.sha256(data).hexdigest()


@dataclass(slots=True, frozen=True)
class SourceManifestEntry:
    """Immutable audit record for one retrieved or verified source dataset."""

    source_id: str
    provider: str
    source_type: SourceType
    endpoint_or_file: str
    retrieved_at_utc: str
    publication_date: str
    effective_date: str
    content_sha256: str
    byte_size: int
    parser_version: str
    transformations: str
    validation_status: VerificationStatus
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["source_type"] = str(self.source_type)
        raw["validation_status"] = str(self.validation_status)
        return sanitize_dict(raw)


class ProvenanceRegistry:
    """SQLite WAL source manifest registry with immutable raw-bytes caching."""

    def __init__(
        self,
        db_path: Path = DEFAULT_PIT_V2_DB_PATH,
        raw_cache_dir: Path = DEFAULT_PIT_RAW_CACHE_DIR,
    ) -> None:
        self.db_path = Path(db_path)
        self.raw_cache_dir = Path(raw_cache_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.raw_cache_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._create_schema()

    def close(self) -> None:
        """Close underlying SQLite connection cleanly."""
        self._conn.close()

    def __enter__(self) -> ProvenanceRegistry:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS source_manifest (
                source_id TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                source_type TEXT NOT NULL,
                endpoint_or_file TEXT NOT NULL,
                retrieved_at_utc TEXT NOT NULL,
                publication_date TEXT NOT NULL DEFAULT '',
                effective_date TEXT NOT NULL DEFAULT '',
                content_sha256 TEXT NOT NULL,
                byte_size INTEGER NOT NULL,
                parser_version TEXT NOT NULL,
                transformations TEXT NOT NULL,
                validation_status TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_manifest_type
                ON source_manifest(source_type, effective_date);
            """
        )
        self._conn.commit()

    def register_source(self, entry: SourceManifestEntry) -> str:
        """Insert or update a provenance manifest record and return ``source_id``."""
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO source_manifest (
                    source_id, provider, source_type, endpoint_or_file,
                    retrieved_at_utc, publication_date, effective_date,
                    content_sha256, byte_size, parser_version,
                    transformations, validation_status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.source_id,
                    entry.provider,
                    str(entry.source_type),
                    entry.endpoint_or_file,
                    entry.retrieved_at_utc,
                    entry.publication_date,
                    entry.effective_date,
                    entry.content_sha256,
                    int(entry.byte_size),
                    entry.parser_version,
                    entry.transformations,
                    str(entry.validation_status),
                    entry.notes,
                ),
            )
        return entry.source_id

    def cache_raw_bytes(self, rel_path: str, raw_bytes: bytes) -> Path:
        """Persist immutable raw source bytes in ``raw_cache_dir`` without overwriting layers."""
        target = self.raw_cache_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw_bytes)
        return target

    def read_cached_bytes(self, rel_path: str) -> bytes | None:
        """Read cached raw source bytes if present."""
        target = self.raw_cache_dir / rel_path
        if not target.exists():
            return None
        return target.read_bytes()

    def record_bytes_and_cache(
        self,
        *,
        source_id: str,
        cache_rel_path: str,
        raw_bytes: bytes,
        provider: str,
        source_type: SourceType,
        endpoint_or_file: str,
        publication_date: str,
        effective_date: str,
        transformations: str,
        validation_status: VerificationStatus,
        notes: str = "",
        retrieved_at_utc: str | None = None,
    ) -> SourceManifestEntry:
        """Cache raw bytes verbatim, compute checksum, and record manifest entry."""
        self.cache_raw_bytes(cache_rel_path, raw_bytes)
        entry = SourceManifestEntry(
            source_id=source_id,
            provider=provider,
            source_type=source_type,
            endpoint_or_file=endpoint_or_file,
            retrieved_at_utc=retrieved_at_utc or datetime.now(UTC).isoformat(),
            publication_date=publication_date,
            effective_date=effective_date,
            content_sha256=bytes_sha256(raw_bytes),
            byte_size=len(raw_bytes),
            parser_version=PARSER_VERSION,
            transformations=transformations,
            validation_status=validation_status,
            notes=notes,
        )
        self.register_source(entry)
        return entry

    def list_entries(self) -> list[SourceManifestEntry]:
        """Return all manifest entries sorted deterministically by ``source_id``."""
        rows = self._conn.execute(
            """
            SELECT source_id, provider, source_type, endpoint_or_file,
                   retrieved_at_utc, publication_date, effective_date,
                   content_sha256, byte_size, parser_version,
                   transformations, validation_status, notes
            FROM source_manifest
            ORDER BY source_id ASC
            """
        ).fetchall()
        return [
            SourceManifestEntry(
                source_id=str(r[0]),
                provider=str(r[1]),
                source_type=SourceType(str(r[2])),
                endpoint_or_file=str(r[3]),
                retrieved_at_utc=str(r[4]),
                publication_date=str(r[5]),
                effective_date=str(r[6]),
                content_sha256=str(r[7]),
                byte_size=int(r[8]),
                parser_version=str(r[9]),
                transformations=str(r[10]),
                validation_status=VerificationStatus(str(r[11])),
                notes=str(r[12]),
            )
            for r in rows
        ]

    def manifest_sha256(self) -> str:
        """Compute deterministic content-and-status digest across all registered sources."""
        fingerprints = [
            {
                "source_id": e.source_id,
                "source_type": str(e.source_type),
                "effective_date": e.effective_date,
                "content_sha256": e.content_sha256,
                "parser_version": e.parser_version,
                "validation_status": str(e.validation_status),
            }
            for e in self.list_entries()
        ]
        return canonical_sha256({"entries": fingerprints}, length=16)

    def export_manifest(self, output_path: Path | None = None) -> dict[str, Any]:
        """Build (and optionally persist) finite JSON manifest snapshot."""
        entries = self.list_entries()
        status_counts: dict[str, int] = {}
        type_counts: dict[str, int] = {}
        for e in entries:
            sk = str(e.validation_status)
            tk = str(e.source_type)
            status_counts[sk] = status_counts.get(sk, 0) + 1
            type_counts[tk] = type_counts.get(tk, 0) + 1

        payload = sanitize_dict(
            {
                "schema_version": "phase3_11_manifest_v1",
                "parser_version": PARSER_VERSION,
                "manifest_sha256": self.manifest_sha256(),
                "total_sources": len(entries),
                "status_counts": status_counts,
                "source_type_counts": type_counts,
                "entries": [e.to_dict() for e in entries],
            }
        )
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(payload, indent=2, allow_nan=False), encoding="utf-8")
        return payload


__all__ = [
    "DEFAULT_PIT_RAW_CACHE_DIR",
    "DEFAULT_PIT_V2_DB_PATH",
    "PARSER_VERSION",
    "MissingDataClass",
    "ProvenanceRegistry",
    "SourceManifestEntry",
    "SourceType",
    "VerificationStatus",
    "bytes_sha256",
    "canonical_sha256",
]
