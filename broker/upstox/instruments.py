"""Upstox NSE instrument master loader and validator.

Validates configured ``NSE_EQ|ISIN`` instrument keys against Upstox's
authoritative NSE instrument master JSON before warmup or WebSocket
subscription, flagging stale/replaced ISINs (e.g., post-split changes).
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

UPSTOX_NSE_MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
DEFAULT_MASTER_CACHE_PATH = Path(".reports/cache/upstox_nse_master.json")


@dataclass(slots=True, frozen=True)
class InstrumentMasterEntry:
    instrument_key: str
    trading_symbol: str
    name: str
    isin: str
    segment: str
    instrument_type: str
    exchange_token: str = ""
    lot_size: int = 1
    tick_size: float = 0.05


@dataclass(slots=True)
class InstrumentValidationReport:
    valid_tokens: list[str]
    invalid_tokens: list[str]
    suggested_replacements: dict[str, str] = field(default_factory=dict)
    quarantined: dict[str, str] = field(default_factory=dict)
    master_nse_eq_count: int = 0
    checked_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "master_nse_eq_count": self.master_nse_eq_count,
            "valid_count": len(self.valid_tokens),
            "invalid_count": len(self.invalid_tokens),
            "valid_tokens": list(self.valid_tokens),
            "invalid_tokens": list(self.invalid_tokens),
            "suggested_replacements": dict(self.suggested_replacements),
            "quarantined": dict(self.quarantined),
        }


def _default_fetch_master(url: str = UPSTOX_NSE_MASTER_URL) -> list[dict[str, Any]]:
    resp = httpx.get(url, timeout=30.0)
    resp.raise_for_status()
    raw = gzip.decompress(resp.content)
    parsed = json.loads(raw)
    if not isinstance(parsed, list):
        raise ValueError("Unexpected Upstox NSE instrument master format: expected list")
    return parsed


def _index_entries(
    rows: Sequence[dict[str, Any]],
) -> tuple[dict[str, InstrumentMasterEntry], dict[str, InstrumentMasterEntry]]:
    by_key: dict[str, InstrumentMasterEntry] = {}
    by_symbol: dict[str, InstrumentMasterEntry] = {}
    for row in rows:
        if row.get("segment") != "NSE_EQ":
            continue
        key = str(row.get("instrument_key") or "").strip()
        sym = str(row.get("trading_symbol") or "").strip().upper()
        if not key:
            continue
        entry = InstrumentMasterEntry(
            instrument_key=key,
            trading_symbol=sym,
            name=str(row.get("name") or ""),
            isin=str(row.get("isin") or ""),
            segment="NSE_EQ",
            instrument_type=str(row.get("instrument_type") or ""),
            exchange_token=str(row.get("exchange_token") or ""),
            lot_size=int(row.get("lot_size") or 1),
            tick_size=float(row.get("tick_size") or 0.05),
        )
        by_key[key] = entry
        if sym and entry.instrument_type == "EQ":
            by_symbol[sym] = entry
    return by_key, by_symbol


def load_upstox_nse_master(
    *,
    fetcher: Callable[[], list[dict[str, Any]]] | None = None,
    cache_path: Path | None = DEFAULT_MASTER_CACHE_PATH,
    max_age_hours: float = 12.0,
) -> tuple[dict[str, InstrumentMasterEntry], dict[str, InstrumentMasterEntry]]:
    """Load Upstox NSE_EQ master indexed by instrument_key and trading_symbol."""
    now = datetime.now(UTC)
    if fetcher is None and cache_path is not None and cache_path.exists():
        mtime = datetime.fromtimestamp(cache_path.stat().st_mtime, tz=UTC)
        if (now - mtime) <= timedelta(hours=max_age_hours):
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                return _index_entries(cached)

    rows = fetcher() if fetcher is not None else _default_fetch_master()
    if cache_path is not None and fetcher is None:
        compact = [r for r in rows if r.get("segment") == "NSE_EQ"]
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(compact), encoding="utf-8")
    return _index_entries(rows)


def validate_instruments(
    tokens: Sequence[str],
    *,
    symbol_hints: Mapping[str, str] | None = None,
    by_key: Mapping[str, InstrumentMasterEntry],
    by_symbol: Mapping[str, InstrumentMasterEntry],
) -> InstrumentValidationReport:
    """Validate ``tokens`` against the Upstox NSE_EQ master without silent fallback."""
    hints = symbol_hints or {}
    valid: list[str] = []
    invalid: list[str] = []
    suggestions: dict[str, str] = {}
    quarantined: dict[str, str] = {}

    for tok in tokens:
        if tok in by_key:
            valid.append(tok)
            continue
        invalid.append(tok)
        sym = hints.get(tok, "").strip().upper()
        alt = by_symbol.get(sym) if sym else None
        if alt is not None:
            suggestions[tok] = alt.instrument_key
            quarantined[tok] = (
                f"invalid_instrument_key:not_in_nse_eq_master;"
                f"suggested={alt.instrument_key}({sym})"
            )
        else:
            quarantined[tok] = "invalid_instrument_key:not_in_nse_eq_master"

    return InstrumentValidationReport(
        valid_tokens=valid,
        invalid_tokens=invalid,
        suggested_replacements=suggestions,
        quarantined=quarantined,
        master_nse_eq_count=len(by_key),
        checked_at=datetime.now(UTC).isoformat(),
    )
