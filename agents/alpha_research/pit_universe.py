"""Phase 3.11 — Point-in-Time Security Identity, Corporate Actions & Universe Builder.

Maintains strict separation between raw unadjusted exchange prices, causal/full
split adjustments, and total-return series; stores canonical ISIN-keyed security
identities with multi-hop symbol histories; ingests official NSE ``mcwb`` monthly
index archives (Nifty 50, Nifty Next 50, Nifty 100), NSE ``EQUITY_L.csv``, NSE
``symbolchange.csv``, NSE Bhavcopy anchors, and Yahoo Finance raw OHLCV + actions
strictly bounded to ``trade_date <= 2025-06-30``.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from agents.alpha_research.contracts import sanitize_dict
from agents.alpha_research.dataset import PHASE37_RESEARCH_CUTOFF_UTC, _utc_ts
from agents.alpha_research.pit_provenance import (
    DEFAULT_PIT_RAW_CACHE_DIR,
    DEFAULT_PIT_V2_DB_PATH,
    MissingDataClass,
    ProvenanceRegistry,
    SourceType,
    VerificationStatus,
    canonical_sha256,
)
from strategies.portfolio.base import resolve_sector

RESEARCH_CUTOFF_DATE = "2025-06-30"
RESEARCH_END_EXCLUSIVE = "2025-07-01"

NSE_EQUITY_MASTER_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
NSE_SYMBOL_CHANGE_URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
NSE_MCWB_URL_TMPL = "https://nsearchives.nseindia.com/content/indices/mcwb_{slug}.zip"
NSE_BHAV_URL_TMPL = (
    "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
)
NSE_INDEX_LIST_URLS: dict[str, str] = {
    "NIFTY50": "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv",
    "NIFTY100": "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv",
    "NIFTY200": "https://www.niftyindices.com/IndexConstituent/ind_nifty200list.csv",
    "NIFTY500": "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
}
BHAVCOPY_ANCHOR_DATES: tuple[str, ...] = (
    "2019-12-31",
    "2021-03-31",
    "2022-12-30",
    "2023-07-11",
    "2025-06-30",
)

AdjustmentMode = Literal["raw", "split_causal", "split_full", "total_return"]
UniverseQueryMode = Literal["strict", "research"]


class CorporateActionType(StrEnum):
    """Supported corporate action event types stored independently of price bars."""

    STOCK_SPLIT = "STOCK_SPLIT"
    REVERSE_SPLIT = "REVERSE_SPLIT"
    BONUS = "BONUS"
    RIGHTS = "RIGHTS"
    CASH_DIVIDEND = "CASH_DIVIDEND"
    SPECIAL_DIVIDEND = "SPECIAL_DIVIDEND"
    MERGER = "MERGER"
    DEMERGER = "DEMERGER"
    SPIN_OFF = "SPIN_OFF"
    DELISTING = "DELISTING"
    RELISTING = "RELISTING"
    SYMBOL_CHANGE = "SYMBOL_CHANGE"
    OTHER = "OTHER"


# Verified historical delisted / merged / DVR entities missing from current EQUITY_L.csv
KNOWN_HISTORICAL_ENTITIES: dict[str, dict[str, str]] = {
    "HDFC": {
        "isin": "INE001A01036",
        "company_name": "Housing Development Finance Corporation Limited",
        "listing_date": "1996-04-22",
        "status": "DELISTED_MERGER",
        "industry": "FINANCIAL_SERVICES",
        "merged_into": "INE040A01034",  # HDFCBANK
        "effective_date": "2023-07-13",
        "evidence": "HDFC-HDFC Bank all-stock amalgamation (1 HDFC -> 1.68 HDFCBANK).",
    },
    "TATAMTRDVR": {
        "isin": "IN9155A01020",
        "company_name": "Tata Motors Limited - DVR",
        "listing_date": "2008-11-12",
        "status": "DELISTED_MERGER",
        "industry": "AUTOMOBILES",
        "merged_into": "INE155A01022",  # TATAMOTORS / TMPV
        "effective_date": "2024-09-01",
        "evidence": "NCLT capital-reduction cancellation (10 DVR -> 7 Ordinary shares).",
    },
    "MINDTREE": {
        "isin": "INE018I01017",
        "company_name": "Mindtree Limited",
        "listing_date": "2007-03-07",
        "status": "DELISTED_MERGER",
        "industry": "IT",
        "merged_into": "INE214T01019",  # LTIM / LTM
        "effective_date": "2022-11-14",
        "evidence": "Mindtree-L&T Infotech merger creating LTIMindtree.",
    },
    "GSKCONS": {
        "isin": "INE264A01014",
        "company_name": "GlaxoSmithKline Consumer Healthcare Limited",
        "listing_date": "1996-01-01",
        "status": "DELISTED_MERGER",
        "industry": "FMCG",
        "merged_into": "INE030A01027",  # HINDUNILVR
        "effective_date": "2020-04-01",
        "evidence": "GSK Consumer Healthcare amalgamation with Hindustan Unilever.",
    },
    "SRTRANSFIN": {
        "isin": "INE721A01013",
        "company_name": "Shriram Transport Finance Company Limited",
        "listing_date": "1996-01-01",
        "status": "SYMBOL_CHANGED",
        "industry": "FINANCIAL_SERVICES",
        "merged_into": "INE721A01047",
        "effective_date": "2022-12-20",
        "evidence": "NSE symbolchange.csv SRTRANSFIN->SHRIRAMFIN (20-DEC-2022).",
    },
    "INFRATEL": {
        "isin": "INE121J01017",
        "company_name": "Bharti Infratel Limited",
        "listing_date": "2012-12-28",
        "status": "SYMBOL_CHANGED",
        "industry": "TELECOM_MEDIA",
        "merged_into": "INE121J01017",
        "effective_date": "2020-12-18",
        "evidence": "NSE symbolchange.csv INFRATEL->INDUSTOWER (18-DEC-2020).",
    },
    "DHFL": {
        "isin": "INE202B01012",
        "company_name": "Dewan Housing Finance Corporation Limited",
        "listing_date": "1996-01-01",
        "status": "DELISTED_DISTRESS",
        "industry": "FINANCIAL_SERVICES",
        "merged_into": "",
        "effective_date": "2021-06-14",
        "evidence": "IBC insolvency resolution / delisting.",
    },
    "RELCAPITAL": {
        "isin": "INE013A01015",
        "company_name": "Reliance Capital Limited",
        "listing_date": "1996-01-01",
        "status": "DELISTED_DISTRESS",
        "industry": "FINANCIAL_SERVICES",
        "merged_into": "",
        "effective_date": "2024-02-27",
        "evidence": "IBC resolution plan delisting.",
    },
    "RCOM": {
        "isin": "INE330H01018",
        "company_name": "Reliance Communications Limited",
        "listing_date": "2006-03-06",
        "status": "DELISTED_DISTRESS",
        "industry": "TELECOM_MEDIA",
        "merged_into": "",
        "effective_date": "2020-01-01",
        "evidence": "IBC insolvency trading suspension / removal.",
    },
    "CADILAHC": {
        "isin": "INE010B01027",
        "company_name": "Cadila Healthcare Limited",
        "listing_date": "2000-04-18",
        "status": "SYMBOL_CHANGED",
        "industry": "PHARMA_HEALTHCARE",
        "merged_into": "INE010B01027",
        "effective_date": "2022-03-07",
        "evidence": "NSE symbolchange.csv CADILAHC->ZYDUSLIFE (07-MAR-2022).",
    },
}

_MONTH_ABBR = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


@dataclass(slots=True, frozen=True)
class SecurityIdentityRecord:
    """Point-in-time resolved security identity."""

    security_id: str
    isin: str
    nse_symbol: str
    yahoo_symbol: str
    company_name: str
    listing_date: str
    status: str
    industry: str
    verification_status: VerificationStatus

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["verification_status"] = str(self.verification_status)
        return sanitize_dict(raw)


@dataclass(slots=True, frozen=True)
class MembershipRecord:
    """Dated universe constituent span with authoritative verification metadata."""

    universe_id: str
    security_id: str
    nse_symbol: str
    isin: str
    effective_start: str
    effective_end: str
    announcement_date: str
    publication_date: str
    source_id: str
    source_url: str
    source_type: SourceType
    verification_status: VerificationStatus
    confidence: str
    evidence: str

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["source_type"] = str(self.source_type)
        raw["verification_status"] = str(self.verification_status)
        return sanitize_dict(raw)


@dataclass(slots=True, frozen=True)
class CorporateActionEvent:
    """Structured corporate action stored independently from OHLCV price rows."""

    security_id: str
    nse_symbol: str
    event_type: CorporateActionType
    announcement_ts: str
    ex_date: str
    record_date: str
    effective_date: str
    adjustment_factor: float
    cash_consideration: float
    source_id: str
    verification_status: VerificationStatus
    evidence: str = ""

    def to_dict(self) -> dict[str, Any]:
        raw = asdict(self)
        raw["event_type"] = str(self.event_type)
        raw["verification_status"] = str(self.verification_status)
        return sanitize_dict(raw)


@dataclass(slots=True, frozen=True)
class RawOHLCVBar:
    """Single unadjusted exchange-level daily OHLCV observation."""

    security_id: str
    nse_symbol: str
    trade_date: str
    open_raw: float
    high_raw: float
    low_raw: float
    close_raw: float
    adj_close_provider: float | None
    volume: int
    turnover_inr: float | None
    num_trades: int | None
    deliv_qty: int | None
    deliv_pct: float | None
    source_id: str
    quality_flag: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return sanitize_dict(asdict(self))


def _parse_nse_date(raw: str) -> str:
    s = raw.strip()
    if not s or s.upper() in {"NA", "N/A", "-"}:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return s
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    start = f"{year:04d}-{month:02d}-01"
    end = f"{year + 1:04d}-01-01" if month == 12 else f"{year:04d}-{month + 1:02d}-01"
    return start, end


def _parse_mcwb_header_ym(header_line: str) -> tuple[int, int] | None:
    m = re.search(
        r"(january|february|march|april|may|june|july|august|september|october|november|december"
        r"|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+(\d{4})",
        header_line.lower(),
    )
    if not m:
        return None
    mo = _MONTH_MAP.get(m.group(1))
    yr = int(m.group(2))
    return (yr, mo) if mo is not None else None


def _http_fetch(url: str, *, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return bytes(resp.read())


def compute_price_series(
    raw_bars: list[RawOHLCVBar],
    actions: list[CorporateActionEvent],
    *,
    adjustment: AdjustmentMode = "raw",
    as_of_date: str | None = None,
) -> list[dict[str, Any]]:
    """Compute explicit raw, causal/full split-adjusted, or total-return OHLC series.

    - ``raw``: untouched exchange execution prices.
    - ``split_causal``: uses ONLY splits/bonuses with ``ex_date <= as_of_date`` (zero
      future-split leakage into pre-announcement features or simulated fills).
    - ``split_full``: full backward split-adjusted series up to research cutoff.
    - ``total_return``: full split + cash-dividend reinvested series up to cutoff.
    """
    ordered = sorted(raw_bars, key=lambda b: b.trade_date)
    if adjustment == "split_causal" and as_of_date is None:
        raise ValueError("split_causal requires explicit as_of_date to prevent lookahead")

    split_events: list[tuple[str, float]] = []
    div_events: list[tuple[str, float]] = []
    for ev in actions:
        if adjustment == "split_causal" and as_of_date is not None and ev.ex_date > as_of_date:
            continue
        if ev.ex_date > RESEARCH_CUTOFF_DATE:
            continue
        if ev.event_type in {
            CorporateActionType.STOCK_SPLIT,
            CorporateActionType.REVERSE_SPLIT,
            CorporateActionType.BONUS,
        }:
            if ev.adjustment_factor > 0.0 and math.isfinite(ev.adjustment_factor):
                split_events.append((ev.ex_date, float(ev.adjustment_factor)))
        elif (
            ev.event_type
            in {
                CorporateActionType.CASH_DIVIDEND,
                CorporateActionType.SPECIAL_DIVIDEND,
            }
            and ev.cash_consideration > 0.0
            and math.isfinite(ev.cash_consideration)
        ):
            div_events.append((ev.ex_date, float(ev.cash_consideration)))

    # Index pre-ex close for dividend reinvestment multiplier
    close_by_idx = [float(b.close_raw) for b in ordered]
    dates = [b.trade_date for b in ordered]
    div_mults: list[tuple[str, float]] = []
    if adjustment == "total_return" and div_events:
        for ex_dt, cash in div_events:
            # Find last close strictly prior to ex_dt
            prev_c = 0.0
            for idx, td in enumerate(dates):
                if td < ex_dt and close_by_idx[idx] > 0.0:
                    prev_c = close_by_idx[idx]
            if prev_c > cash > 0.0:
                div_mults.append((ex_dt, 1.0 - cash / prev_c))

    out: list[dict[str, Any]] = []
    for bar in ordered:
        if adjustment == "split_causal" and as_of_date is not None and bar.trade_date > as_of_date:
            continue
        price_scale = 1.0
        vol_scale = 1.0
        if adjustment != "raw":
            for ex_dt, fac in split_events:
                if bar.trade_date < ex_dt:
                    price_scale /= fac
                    vol_scale *= fac
            if adjustment == "total_return":
                for ex_dt, dm in div_mults:
                    if bar.trade_date < ex_dt:
                        price_scale *= dm
        out.append(
            {
                "trade_date": bar.trade_date,
                "open": round(bar.open_raw * price_scale, 4),
                "high": round(bar.high_raw * price_scale, 4),
                "low": round(bar.low_raw * price_scale, 4),
                "close": round(bar.close_raw * price_scale, 4),
                "volume": int(round(bar.volume * vol_scale)),
                "adjustment_mode": adjustment,
                "price_factor": round(price_scale, 8),
                "quality_flag": bar.quality_flag,
            }
        )
    return out


class PITUniverseBuilder:
    """SQLite WAL Point-in-Time historical universe, identity & OHLCV reconstruction engine."""

    def __init__(
        self,
        db_path: Path = DEFAULT_PIT_V2_DB_PATH,
        raw_cache_dir: Path = DEFAULT_PIT_RAW_CACHE_DIR,
    ) -> None:
        self.db_path = Path(db_path)
        self.raw_cache_dir = Path(raw_cache_dir)
        self.provenance = ProvenanceRegistry(self.db_path, self.raw_cache_dir)
        self._conn = self.provenance._conn
        self._create_schema()

    def close(self) -> None:
        """Close underlying SQLite connection cleanly."""
        self.provenance.close()

    def __enter__(self) -> PITUniverseBuilder:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS securities (
                security_id TEXT PRIMARY KEY,
                isin TEXT NOT NULL DEFAULT '',
                company_name TEXT NOT NULL DEFAULT '',
                listing_date TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                series TEXT NOT NULL DEFAULT 'EQ',
                face_value REAL,
                industry TEXT NOT NULL DEFAULT 'OTHER',
                source_id TEXT NOT NULL DEFAULT '',
                verification_status TEXT NOT NULL DEFAULT 'UNRESOLVED'
            );

            CREATE TABLE IF NOT EXISTS security_symbol_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                security_id TEXT NOT NULL,
                nse_symbol TEXT NOT NULL,
                yahoo_symbol TEXT NOT NULL DEFAULT '',
                effective_start TEXT NOT NULL,
                effective_end TEXT NOT NULL,
                change_reason TEXT NOT NULL DEFAULT '',
                source_id TEXT NOT NULL DEFAULT '',
                verification_status TEXT NOT NULL DEFAULT 'VERIFIED',
                UNIQUE (security_id, nse_symbol, effective_start)
            );
            CREATE INDEX IF NOT EXISTS idx_sym_hist_lookup
                ON security_symbol_history(nse_symbol, effective_start, effective_end);

            CREATE TABLE IF NOT EXISTS identity_relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_security_id TEXT NOT NULL,
                child_security_id TEXT NOT NULL,
                relationship_type TEXT NOT NULL,
                effective_date TEXT NOT NULL,
                ratio TEXT NOT NULL DEFAULT '',
                evidence TEXT NOT NULL DEFAULT '',
                source_id TEXT NOT NULL DEFAULT '',
                verification_status TEXT NOT NULL DEFAULT 'VERIFIED',
                UNIQUE (parent_security_id, child_security_id, relationship_type, effective_date)
            );

            CREATE TABLE IF NOT EXISTS universe_membership (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                universe_id TEXT NOT NULL,
                security_id TEXT NOT NULL,
                nse_symbol TEXT NOT NULL,
                isin TEXT NOT NULL DEFAULT '',
                effective_start TEXT NOT NULL,
                effective_end TEXT NOT NULL,
                announcement_date TEXT NOT NULL DEFAULT '',
                publication_date TEXT NOT NULL DEFAULT '',
                source_id TEXT NOT NULL,
                source_url TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL,
                verification_status TEXT NOT NULL,
                confidence TEXT NOT NULL DEFAULT '',
                evidence TEXT NOT NULL DEFAULT '',
                UNIQUE (universe_id, security_id, nse_symbol, effective_start, source_id)
            );
            CREATE INDEX IF NOT EXISTS idx_univ_mem_span
                ON universe_membership(
                    universe_id, effective_start, effective_end, verification_status
                );

            CREATE TABLE IF NOT EXISTS corporate_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                security_id TEXT NOT NULL,
                nse_symbol TEXT NOT NULL,
                event_type TEXT NOT NULL,
                announcement_ts TEXT NOT NULL DEFAULT '',
                ex_date TEXT NOT NULL,
                record_date TEXT NOT NULL DEFAULT '',
                effective_date TEXT NOT NULL,
                adjustment_factor REAL NOT NULL DEFAULT 1.0,
                cash_consideration REAL NOT NULL DEFAULT 0.0,
                source_id TEXT NOT NULL,
                verification_status TEXT NOT NULL,
                evidence TEXT NOT NULL DEFAULT '',
                CHECK (
                    ex_date <= '2025-06-30'
                    OR effective_date <= '2025-06-30'
                    OR event_type = 'SYMBOL_CHANGE'
                ),
                UNIQUE (security_id, event_type, ex_date, effective_date, source_id)
            );
            CREATE INDEX IF NOT EXISTS idx_ca_lookup
                ON corporate_actions(security_id, ex_date);

            CREATE TABLE IF NOT EXISTS ohlcv_raw (
                security_id TEXT NOT NULL,
                nse_symbol TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                open_raw REAL NOT NULL,
                high_raw REAL NOT NULL,
                low_raw REAL NOT NULL,
                close_raw REAL NOT NULL,
                adj_close_provider REAL,
                volume INTEGER NOT NULL,
                turnover_inr REAL,
                num_trades INTEGER,
                deliv_qty INTEGER,
                deliv_pct REAL,
                source_id TEXT NOT NULL,
                quality_flag TEXT NOT NULL DEFAULT 'OK',
                CHECK (trade_date <= '2025-06-30'),
                PRIMARY KEY (security_id, trade_date)
            );
            CREATE INDEX IF NOT EXISTS idx_ohlcv_sym_dt
                ON ohlcv_raw(nse_symbol, trade_date);

            CREATE TABLE IF NOT EXISTS missing_data_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                security_id TEXT NOT NULL,
                nse_symbol TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                missing_class TEXT NOT NULL,
                bars_missing INTEGER NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                UNIQUE (security_id, start_date, end_date, missing_class)
            );
            """
        )
        self._conn.commit()

    def _fetch_or_cache(
        self,
        *,
        source_id: str,
        cache_rel_path: str,
        url: str,
        provider: str,
        source_type: SourceType,
        publication_date: str,
        effective_date: str,
        transformations: str,
        offline_cache_only: bool,
        throttle_s: float = 0.0,
    ) -> bytes | None:
        cached = self.provenance.read_cached_bytes(cache_rel_path)
        if cached is not None:
            self.provenance.record_bytes_and_cache(
                source_id=source_id,
                cache_rel_path=cache_rel_path,
                raw_bytes=cached,
                provider=provider,
                source_type=source_type,
                endpoint_or_file=url,
                publication_date=publication_date,
                effective_date=effective_date,
                transformations=transformations,
                validation_status=VerificationStatus.VERIFIED,
                notes="Loaded verbatim from immutable local raw cache.",
            )
            return cached
        if offline_cache_only:
            return None
        try:
            if throttle_s > 0.0:
                time.sleep(throttle_s)
            data = _http_fetch(url)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.provenance.record_bytes_and_cache(
                source_id=source_id,
                cache_rel_path=f"{cache_rel_path}.err.txt",
                raw_bytes=f"ERROR: {exc}".encode(),
                provider=provider,
                source_type=source_type,
                endpoint_or_file=url,
                publication_date=publication_date,
                effective_date=effective_date,
                transformations=transformations,
                validation_status=VerificationStatus.UNRESOLVED,
                notes=f"Download failed: {exc}",
            )
            return None
        self.provenance.record_bytes_and_cache(
            source_id=source_id,
            cache_rel_path=cache_rel_path,
            raw_bytes=data,
            provider=provider,
            source_type=source_type,
            endpoint_or_file=url,
            publication_date=publication_date,
            effective_date=effective_date,
            transformations=transformations,
            validation_status=VerificationStatus.VERIFIED,
        )
        return data

    def upsert_security(
        self,
        *,
        security_id: str,
        isin: str,
        company_name: str,
        listing_date: str,
        status: str,
        industry: str,
        source_id: str,
        verification_status: VerificationStatus,
        series: str = "EQ",
        face_value: float | None = None,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO securities (
                    security_id, isin, company_name, listing_date,
                    status, series, face_value, industry, source_id, verification_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    security_id,
                    isin,
                    company_name,
                    listing_date,
                    status,
                    series,
                    face_value,
                    industry,
                    source_id,
                    str(verification_status),
                ),
            )

    def add_symbol_history(
        self,
        *,
        security_id: str,
        nse_symbol: str,
        yahoo_symbol: str,
        effective_start: str,
        effective_end: str,
        change_reason: str,
        source_id: str,
        verification_status: VerificationStatus,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO security_symbol_history (
                    security_id, nse_symbol, yahoo_symbol,
                    effective_start, effective_end, change_reason,
                    source_id, verification_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    security_id,
                    nse_symbol,
                    yahoo_symbol,
                    effective_start,
                    effective_end,
                    change_reason,
                    source_id,
                    str(verification_status),
                ),
            )

    def add_membership(self, rec: MembershipRecord) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO universe_membership (
                    universe_id, security_id, nse_symbol, isin,
                    effective_start, effective_end, announcement_date,
                    publication_date, source_id, source_url, source_type,
                    verification_status, confidence, evidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.universe_id,
                    rec.security_id,
                    rec.nse_symbol,
                    rec.isin,
                    rec.effective_start,
                    rec.effective_end,
                    rec.announcement_date,
                    rec.publication_date,
                    rec.source_id,
                    rec.source_url,
                    str(rec.source_type),
                    str(rec.verification_status),
                    rec.confidence,
                    rec.evidence,
                ),
            )

    def add_corporate_action(self, ev: CorporateActionEvent) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO corporate_actions (
                    security_id, nse_symbol, event_type, announcement_ts,
                    ex_date, record_date, effective_date,
                    adjustment_factor, cash_consideration,
                    source_id, verification_status, evidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev.security_id,
                    ev.nse_symbol,
                    str(ev.event_type),
                    ev.announcement_ts,
                    ev.ex_date,
                    ev.record_date,
                    ev.effective_date,
                    float(ev.adjustment_factor),
                    float(ev.cash_consideration),
                    ev.source_id,
                    str(ev.verification_status),
                    ev.evidence,
                ),
            )

    def ingest_nse_identity_masters(self, *, offline_cache_only: bool = False) -> dict[str, int]:
        """Ingest official NSE EQUITY_L, symbolchange, index ISINs & merger identities."""
        eq_bytes = self._fetch_or_cache(
            source_id="nse_equity_l",
            cache_rel_path="nse/EQUITY_L.csv",
            url=NSE_EQUITY_MASTER_URL,
            provider="NSE India",
            source_type=SourceType.NSE_SECURITY_MASTER,
            publication_date="",
            effective_date=RESEARCH_CUTOFF_DATE,
            transformations="CSV parsed into ISIN-keyed securities & initial symbol spans.",
            offline_cache_only=offline_cache_only,
        )
        sc_bytes = self._fetch_or_cache(
            source_id="nse_symbolchange",
            cache_rel_path="nse/symbolchange.csv",
            url=NSE_SYMBOL_CHANGE_URL,
            provider="NSE India",
            source_type=SourceType.NSE_SYMBOL_CHANGE,
            publication_date="",
            effective_date=RESEARCH_CUTOFF_DATE,
            transformations="Multi-hop old->new symbol chains linked strictly by exact match.",
            offline_cache_only=offline_cache_only,
        )

        # Optional industry lookup from official Nifty 500 constituent master
        industry_by_isin: dict[str, str] = {}
        for idx_key, idx_url in NSE_INDEX_LIST_URLS.items():
            raw_idx = self._fetch_or_cache(
                source_id=f"nse_list_{idx_key.lower()}",
                cache_rel_path=f"nse/ind_{idx_key.lower()}list.csv",
                url=idx_url,
                provider="NSE Indices",
                source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                publication_date="",
                effective_date="",
                transformations="Used ONLY for ISIN/industry metadata; NOT historical membership.",
                offline_cache_only=offline_cache_only,
            )
            if raw_idx:
                txt = raw_idx.decode("utf-8", errors="replace")
                if "Symbol" in txt[:200]:
                    for row in csv.DictReader(io.StringIO(txt)):
                        isin = (row.get("ISIN Code") or "").strip()
                        ind = (row.get("Industry") or "").strip()
                        if isin and ind:
                            industry_by_isin[isin] = ind

        sym_to_isin: dict[str, str] = {}
        n_sec = 0
        if eq_bytes:
            txt = eq_bytes.decode("utf-8", errors="replace")
            for row in csv.DictReader(io.StringIO(txt)):
                clean_row = {k.strip(): v.strip() for k, v in row.items() if k}
                sym = clean_row.get("SYMBOL", "")
                isin = clean_row.get("ISIN NUMBER", "")
                if not sym or not isin:
                    continue
                sym_to_isin[sym] = isin
                list_dt = _parse_nse_date(clean_row.get("DATE OF LISTING", "")) or "1996-01-01"
                fv_str = clean_row.get("FACE VALUE", "")
                fv = float(fv_str) if fv_str.replace(".", "", 1).isdigit() else None
                ind = industry_by_isin.get(isin) or resolve_sector(f"{sym}.NS") or "OTHER"
                self.upsert_security(
                    security_id=isin,
                    isin=isin,
                    company_name=clean_row.get("NAME OF COMPANY", sym),
                    listing_date=list_dt,
                    status="ACTIVE",
                    series=clean_row.get("SERIES", "EQ"),
                    face_value=fv,
                    industry=ind,
                    source_id="nse_equity_l",
                    verification_status=VerificationStatus.VERIFIED,
                )
                self.add_symbol_history(
                    security_id=isin,
                    nse_symbol=sym,
                    yahoo_symbol=f"{sym}.NS",
                    effective_start=list_dt,
                    effective_end="9999-12-31",
                    change_reason="Current NSE EQUITY_L symbol",
                    source_id="nse_equity_l",
                    verification_status=VerificationStatus.VERIFIED,
                )
                n_sec += 1

        # Build backward multi-hop symbol chains from official symbolchange.csv
        n_sc = 0
        if sc_bytes:
            txt = sc_bytes.decode("utf-8", errors="replace")
            sc_edges: list[tuple[str, str, str, str]] = []
            for row in csv.DictReader(io.StringIO(txt)):
                c = {k.strip(): v.strip() for k, v in row.items() if k}
                old_s = c.get("OLD SYMBOL", "")
                new_s = c.get("NEW SYMBOL", "")
                eff_dt = _parse_nse_date(c.get("EFFECTIVE DATE", ""))
                comp = c.get("NAME OF THE COMPANY", "")
                if old_s and new_s and eff_dt:
                    sc_edges.append((eff_dt, old_s, new_s, comp))
            # Walk descending in effective_date so multi-hop chains LTM<-LTIM<-LTI resolve cleanly
            sc_edges.sort(key=lambda item: item[0], reverse=True)
            next_sym_map: dict[str, str] = {}
            for eff_dt, old_s, new_s, comp in sc_edges:
                next_sym_map[old_s] = new_s
                cur = new_s
                seen_hop = {old_s}
                while cur not in sym_to_isin and cur in next_sym_map and cur not in seen_hop:
                    seen_hop.add(cur)
                    cur = next_sym_map[cur]
                isin_match = sym_to_isin.get(cur)
                if not isin_match and old_s in KNOWN_HISTORICAL_ENTITIES:
                    isin_match = KNOWN_HISTORICAL_ENTITIES[old_s]["isin"]
                if not isin_match:
                    continue
                sym_to_isin[old_s] = isin_match
                cur_yahoo = f"{cur}.NS" if cur in sym_to_isin else f"{old_s}.NS"
                # Clamp previous open symbol span at eff_dt; record old_s up to eff_dt
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE security_symbol_history
                        SET effective_start = ?
                        WHERE security_id = ? AND nse_symbol = ? AND effective_start < ?
                        """,
                        (eff_dt, isin_match, new_s, eff_dt),
                    )
                self.add_symbol_history(
                    security_id=isin_match,
                    nse_symbol=old_s,
                    yahoo_symbol=cur_yahoo,
                    effective_start="1996-01-01",
                    effective_end=eff_dt,
                    change_reason=f"Symbol change {old_s}->{new_s} ({comp})",
                    source_id="nse_symbolchange",
                    verification_status=VerificationStatus.VERIFIED,
                )
                self.add_corporate_action(
                    CorporateActionEvent(
                        security_id=isin_match,
                        nse_symbol=old_s,
                        event_type=CorporateActionType.SYMBOL_CHANGE,
                        announcement_ts="",
                        ex_date=eff_dt if eff_dt <= RESEARCH_CUTOFF_DATE else "",
                        record_date="",
                        effective_date=eff_dt,
                        adjustment_factor=1.0,
                        cash_consideration=0.0,
                        source_id="nse_symbolchange",
                        verification_status=VerificationStatus.VERIFIED,
                        evidence=f"NSE official symbol change: {old_s} -> {new_s}",
                    )
                )
                n_sc += 1

        # Seed verified historical mergers/delistings missing from current EQUITY_L
        for sym, info in KNOWN_HISTORICAL_ENTITIES.items():
            isin = info["isin"]
            if sym not in sym_to_isin:
                sym_to_isin[sym] = isin
                self.upsert_security(
                    security_id=isin,
                    isin=isin,
                    company_name=info["company_name"],
                    listing_date=info["listing_date"],
                    status=info["status"],
                    industry=info["industry"],
                    source_id="nse_known_historical_registry",
                    verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                )
                self.add_symbol_history(
                    security_id=isin,
                    nse_symbol=sym,
                    yahoo_symbol=f"{sym}.NS",
                    effective_start=info["listing_date"],
                    effective_end=info["effective_date"],
                    change_reason=info["status"],
                    source_id="nse_known_historical_registry",
                    verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                )
            eff = info["effective_date"]
            target_id = info["merged_into"]
            if eff <= RESEARCH_CUTOFF_DATE:
                ca_type = (
                    CorporateActionType.MERGER
                    if info["status"] == "DELISTED_MERGER"
                    else (
                        CorporateActionType.DELISTING
                        if info["status"] == "DELISTED_DISTRESS"
                        else CorporateActionType.SYMBOL_CHANGE
                    )
                )
                self.add_corporate_action(
                    CorporateActionEvent(
                        security_id=isin,
                        nse_symbol=sym,
                        event_type=ca_type,
                        announcement_ts="",
                        ex_date=eff,
                        record_date="",
                        effective_date=eff,
                        adjustment_factor=1.0,
                        cash_consideration=0.0,
                        source_id="nse_known_historical_registry",
                        verification_status=VerificationStatus.VERIFIED,
                        evidence=info["evidence"],
                    )
                )
            if target_id and target_id != isin:
                with self._conn:
                    self._conn.execute(
                        """
                        INSERT OR REPLACE INTO identity_relationships (
                            parent_security_id, child_security_id, relationship_type,
                            effective_date, ratio, evidence, source_id, verification_status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            target_id,
                            isin,
                            "MERGED_INTO",
                            eff,
                            "",
                            info["evidence"],
                            "nse_known_historical_registry",
                            str(VerificationStatus.VERIFIED),
                        ),
                    )
        return {"securities_master": n_sec, "symbol_changes_linked": n_sc}

    def resolve_security_id(self, nse_symbol: str, as_of_date: str = RESEARCH_CUTOFF_DATE) -> str:
        """Resolve an NSE trading symbol to canonical ``security_id`` at ``as_of_date``."""
        sym = nse_symbol.strip().upper().removesuffix(".NS")
        row = self._conn.execute(
            """
            SELECT security_id FROM security_symbol_history
            WHERE nse_symbol = ? AND effective_start <= ? AND effective_end > ?
            LIMIT 1
            """,
            (sym, as_of_date, as_of_date),
        ).fetchone()
        if row:
            return str(row[0])
        row_any = self._conn.execute(
            """
            SELECT security_id FROM security_symbol_history
            WHERE nse_symbol = ?
            ORDER BY effective_end DESC LIMIT 1
            """,
            (sym,),
        ).fetchone()
        if row_any:
            return str(row_any[0])
        if sym in KNOWN_HISTORICAL_ENTITIES:
            return KNOWN_HISTORICAL_ENTITIES[sym]["isin"]
        return f"UNRESOLVED::{sym}"

    def resolve_yahoo_ticker(self, security_id: str) -> str:
        """Return latest Yahoo ``.NS`` ticker alias for fetching historical OHLCV."""
        row = self._conn.execute(
            """
            SELECT yahoo_symbol, nse_symbol FROM security_symbol_history
            WHERE security_id = ?
            ORDER BY effective_end DESC LIMIT 1
            """,
            (security_id,),
        ).fetchone()
        if row:
            return str(row[0] or f"{row[1]}.NS")
        if security_id.startswith("UNRESOLVED::"):
            return f"{security_id.split('::', 1)[1]}.NS"
        return f"{security_id}.NS"

    def ingest_nse_mcwb_history(
        self,
        *,
        start_ym: tuple[int, int] = (2016, 12),
        end_ym: tuple[int, int] = (2025, 6),
        offline_cache_only: bool = False,
    ) -> dict[str, Any]:
        """Download/parse NSE monthly ``mcwb`` archives strictly ``<= 2025-06``."""
        if end_ym > (2025, 6):
            raise ValueError(f"Holdout guard: end_ym {end_ym} exceeds research cutoff 2025-06")

        months: list[tuple[int, int]] = []
        y, m = start_ym
        while (y, m) <= end_ym:
            months.append((y, m))
            m += 1
            if m == 13:
                m = 1
                y += 1

        monthly_sets: dict[
            str, dict[tuple[int, int], tuple[VerificationStatus, str, str, list[str]]]
        ] = {
            "NIFTY50": {},
            "NIFTY_NEXT_50": {},
            "NIFTY100": {},
        }
        conflicting_months: list[dict[str, str]] = []
        missing_months: list[str] = []

        for yr, mo in months:
            slug = f"{_MONTH_ABBR[mo - 1]}{yr % 100:02d}"
            src_id = f"nse_mcwb_{slug}"
            url = NSE_MCWB_URL_TMPL.format(slug=slug)
            start_dt, _ = _month_bounds(yr, mo)
            raw_zip = self._fetch_or_cache(
                source_id=src_id,
                cache_rel_path=f"nse/mcwb_{slug}.zip",
                url=url,
                provider="NSE Indices",
                source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                publication_date=start_dt,
                effective_date=start_dt,
                transformations="Extracted NIFTY50 & NIFTY_NEXT_50 CSV constituent lists.",
                offline_cache_only=offline_cache_only,
                throttle_s=0.10,
            )
            if raw_zip is None:
                missing_months.append(slug)
                continue

            try:
                zf = zipfile.ZipFile(io.BytesIO(raw_zip))
            except zipfile.BadZipFile:
                missing_months.append(slug)
                continue

            n50_syms: list[str] = []
            nn50_syms: list[str] = []
            header_conflict = False
            hdr_note = ""

            for fn in zf.namelist():
                fn_l = fn.lower()
                txt = zf.open(fn).read().decode("utf-8", errors="replace")
                rows = list(csv.reader(io.StringIO(txt)))
                hdr_line = rows[0][0].strip() if rows and rows[0] else ""
                parsed_ym = _parse_mcwb_header_ym(hdr_line)
                if parsed_ym is not None and parsed_ym != (yr, mo):
                    header_conflict = True
                    hdr_note = f"{fn} internal header={parsed_ym} != expected {(yr, mo)}"
                syms = [
                    r[1].strip().upper() for r in rows if len(r) >= 3 and r[0].strip().isdigit()
                ]
                if "next50" in fn_l:
                    nn50_syms = syms
                elif "nifty50" in fn_l:
                    n50_syms = syms

            st = VerificationStatus.CONFLICTING if header_conflict else VerificationStatus.VERIFIED
            if header_conflict:
                conflicting_months.append({"slug": slug, "detail": hdr_note})
                self.provenance.record_bytes_and_cache(
                    source_id=src_id,
                    cache_rel_path=f"nse/mcwb_{slug}.zip",
                    raw_bytes=raw_zip,
                    provider="NSE Indices",
                    source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                    endpoint_or_file=url,
                    publication_date=start_dt,
                    effective_date=start_dt,
                    transformations="Header mismatch detected during validation.",
                    validation_status=VerificationStatus.CONFLICTING,
                    notes=hdr_note,
                )

            if n50_syms:
                monthly_sets["NIFTY50"][(yr, mo)] = (st, src_id, url, n50_syms)
            if nn50_syms:
                monthly_sets["NIFTY_NEXT_50"][(yr, mo)] = (st, src_id, url, nn50_syms)
            if n50_syms and nn50_syms:
                u100 = sorted(set(n50_syms) | set(nn50_syms))
                monthly_sets["NIFTY100"][(yr, mo)] = (st, src_id, url, u100)

        # Convert clean monthly holdings into half-open membership intervals
        # Deduplicate across contiguous VERIFIED months per (universe_id, security_id, symbol)
        with self._conn:
            self._conn.execute(
                "DELETE FROM universe_membership "
                "WHERE universe_id IN ('NIFTY50', 'NIFTY_NEXT_50', 'NIFTY100')"
            )

        intervals_written: dict[str, int] = {}
        for uid, m_map in monthly_sets.items():
            # Active tracking: key -> (start_dt, end_dt, src_id, url, st)
            open_spans: dict[tuple[str, str], tuple[str, str, str, str, VerificationStatus]] = {}
            flushed = 0
            for ym in months:
                start_dt, end_dt = _month_bounds(ym[0], ym[1])
                entry = m_map.get(ym)
                cur_keys: dict[tuple[str, str], tuple[str, str, VerificationStatus]] = {}
                if entry is not None:
                    st, src_id, url, syms = entry
                    for sym in syms:
                        sec_id = self.resolve_security_id(sym, start_dt)
                        if sec_id.startswith("UNRESOLVED::"):
                            self.upsert_security(
                                security_id=sec_id,
                                isin="",
                                company_name=sym,
                                listing_date=start_dt,
                                status="EXITED_OR_UNRESOLVED",
                                industry=resolve_pit_sector_fallback(sym),
                                source_id=src_id,
                                verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                            )
                        cur_keys[(sec_id, sym)] = (src_id, url, st)

                # Close keys absent or changing status this month
                for key in list(open_spans.keys()):
                    o_start, o_end, o_src, o_url, o_st = open_spans[key]
                    if key in cur_keys and cur_keys[key][2] == o_st:
                        open_spans[key] = (o_start, end_dt, o_src, o_url, o_st)
                    else:
                        sec_id, sym = key
                        isin = "" if sec_id.startswith("UNRESOLVED::") else sec_id
                        self.add_membership(
                            MembershipRecord(
                                universe_id=uid,
                                security_id=sec_id,
                                nse_symbol=sym,
                                isin=isin,
                                effective_start=o_start,
                                effective_end=o_end,
                                announcement_date="",
                                publication_date=o_start,
                                source_id=o_src,
                                source_url=o_url,
                                source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                                verification_status=o_st,
                                confidence="HIGH"
                                if o_st == VerificationStatus.VERIFIED
                                else "CONFLICTING",
                                evidence=(
                                    f"Official NSE monthly {uid} market-cap & weightage archive."
                                ),
                            )
                        )
                        flushed += 1
                        del open_spans[key]

                for key, (c_src, c_url, c_st) in cur_keys.items():
                    if key not in open_spans:
                        open_spans[key] = (start_dt, end_dt, c_src, c_url, c_st)

            for (sec_id, sym), (o_start, o_end, o_src, o_url, o_st) in open_spans.items():
                isin = "" if sec_id.startswith("UNRESOLVED::") else sec_id
                self.add_membership(
                    MembershipRecord(
                        universe_id=uid,
                        security_id=sec_id,
                        nse_symbol=sym,
                        isin=isin,
                        effective_start=o_start,
                        effective_end=o_end,
                        announcement_date="",
                        publication_date=o_start,
                        source_id=o_src,
                        source_url=o_url,
                        source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                        verification_status=o_st,
                        confidence="HIGH" if o_st == VerificationStatus.VERIFIED else "CONFLICTING",
                        evidence=f"Official NSE monthly {uid} market-cap & weightage archive.",
                    )
                )
                flushed += 1
            intervals_written[uid] = flushed

        return {
            "months_requested": len(months),
            "missing_months": missing_months,
            "conflicting_months": conflicting_months,
            "intervals_written": intervals_written,
            "unresolved_broader_universes": {
                "NIFTY200": (
                    "Official NSE monthly archive unavailable in public static mcwb feed; "
                    "marked UNRESOLVED."
                ),
                "NIFTY500": (
                    "Official NSE monthly archive unavailable in public static mcwb feed; "
                    "marked UNRESOLVED."
                ),
            },
        }

    def ingest_raw_ohlcv_and_actions(
        self,
        *,
        universe_ids: tuple[str, ...] = ("NIFTY50", "NIFTY_NEXT_50", "NIFTY100"),
        offline_cache_only: bool = False,
    ) -> dict[str, Any]:
        """Fetch raw unadjusted OHLCV & actions (<=2025-06-30); verify Bhavcopy."""
        u_ph = ",".join("?" for _ in universe_ids)
        rows = self._conn.execute(
            f"""
            SELECT DISTINCT security_id, nse_symbol
            FROM universe_membership
            WHERE universe_id IN ({u_ph})
            ORDER BY security_id, effective_start
            """,
            list(universe_ids),
        ).fetchall()
        sec_to_sym: dict[str, str] = {}
        for sec_id, sym in rows:
            sec_to_sym.setdefault(str(sec_id), str(sym))

        # Add ^NSEI and GOLDBEES.NS benchmark/safe-haven raw bars
        sec_to_sym["INDEX::^NSEI"] = "^NSEI"
        sec_to_sym["ETF::GOLDBEES"] = "GOLDBEES.NS"

        yf_ticker_map: dict[str, str] = {}
        for sec_id, nse_sym in sec_to_sym.items():
            if nse_sym in {"^NSEI", "GOLDBEES.NS"}:
                yf_ticker_map[sec_id] = nse_sym
            else:
                yf_ticker_map[sec_id] = self.resolve_yahoo_ticker(sec_id)

        raw_cache_file = "yfinance/raw_ohlcv_actions_nifty100_20250630.json"
        cached_yf = self.provenance.read_cached_bytes(raw_cache_file)
        if cached_yf is not None:
            yf_payload: dict[str, Any] = json.loads(cached_yf.decode("utf-8"))
        elif offline_cache_only:
            yf_payload = {"bars": {}, "splits": {}, "dividends": {}, "failed": []}
        else:
            import yfinance as yf

            unique_tickers = sorted(set(yf_ticker_map.values()))
            bars_out: dict[str, list[dict[str, Any]]] = {}
            splits_out: dict[str, list[dict[str, Any]]] = {}
            divs_out: dict[str, list[dict[str, Any]]] = {}
            failed_t: list[str] = []

            # Fetch in clean individual history() calls with actions=True, auto_adjust=False
            for tkr in unique_tickers:
                try:
                    df = yf.Ticker(tkr).history(
                        start="2016-12-01",
                        end=RESEARCH_END_EXCLUSIVE,
                        interval="1d",
                        auto_adjust=False,
                        actions=True,
                    )
                except Exception:  # noqa: BLE001
                    df = None
                if df is None or df.empty:
                    failed_t.append(tkr)
                    continue
                t_bars: list[dict[str, Any]] = []
                t_splits: list[dict[str, Any]] = []
                t_divs: list[dict[str, Any]] = []
                for ts, row in df.iterrows():
                    dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
                    d_iso = _utc_ts(dt).date().isoformat()
                    if d_iso > RESEARCH_CUTOFF_DATE:
                        continue
                    o_v = float(row["Open"]) if math.isfinite(float(row["Open"])) else 0.0
                    h_v = float(row["High"]) if math.isfinite(float(row["High"])) else 0.0
                    l_v = float(row["Low"]) if math.isfinite(float(row["Low"])) else 0.0
                    c_v = float(row["Close"]) if math.isfinite(float(row["Close"])) else 0.0
                    ac_raw = row.get("Adj Close", c_v)
                    ac_v = float(ac_raw) if math.isfinite(float(ac_raw)) else None
                    v_raw = row.get("Volume", 0)
                    v_i = int(v_raw) if math.isfinite(float(v_raw)) and float(v_raw) >= 0 else 0
                    t_bars.append(
                        {
                            "trade_date": d_iso,
                            "open_raw": round(o_v, 4),
                            "high_raw": round(h_v, 4),
                            "low_raw": round(l_v, 4),
                            "close_raw": round(c_v, 4),
                            "adj_close_provider": round(ac_v, 4) if ac_v is not None else None,
                            "volume": v_i,
                        }
                    )
                    sp = float(row.get("Stock Splits", 0.0) or 0.0)
                    if math.isfinite(sp) and sp > 0.0 and abs(sp - 1.0) > 1e-6:
                        t_splits.append({"ex_date": d_iso, "factor": round(sp, 6)})
                    dv = float(row.get("Dividends", 0.0) or 0.0)
                    if math.isfinite(dv) and dv > 0.0:
                        t_divs.append({"ex_date": d_iso, "cash": round(dv, 6)})
                if t_bars:
                    bars_out[tkr] = t_bars
                    if t_splits:
                        splits_out[tkr] = t_splits
                    if t_divs:
                        divs_out[tkr] = t_divs
                else:
                    failed_t.append(tkr)

            yf_payload = {
                "cutoff": RESEARCH_CUTOFF_DATE,
                "bars": bars_out,
                "splits": splits_out,
                "dividends": divs_out,
                "failed": failed_t,
            }
            raw_bytes = json.dumps(yf_payload, sort_keys=True, allow_nan=False).encode("utf-8")
            self.provenance.record_bytes_and_cache(
                source_id="yfinance_raw_nifty100_20250630",
                cache_rel_path=raw_cache_file,
                raw_bytes=raw_bytes,
                provider="Yahoo Finance (yfinance)",
                source_type=SourceType.YFINANCE_OHLCV,
                endpoint_or_file="yf.Ticker.history(auto_adjust=False, actions=True)",
                publication_date="",
                effective_date=RESEARCH_CUTOFF_DATE,
                transformations=(
                    "Strict <=2025-06-30 filter; unadjusted OHLCV & raw split/div actions."
                ),
                validation_status=VerificationStatus.PARTIALLY_VERIFIED,
                notes=f"Failed/delisted Yahoo tickers={len(failed_t)}",
            )

        if cached_yf is not None:
            self.provenance.record_bytes_and_cache(
                source_id="yfinance_raw_nifty100_20250630",
                cache_rel_path=raw_cache_file,
                raw_bytes=cached_yf,
                provider="Yahoo Finance (yfinance)",
                source_type=SourceType.YFINANCE_OHLCV,
                endpoint_or_file="yf.Ticker.history(auto_adjust=False, actions=True)",
                publication_date="",
                effective_date=RESEARCH_CUTOFF_DATE,
                transformations="Strict <=2025-06-30 filter; loaded from immutable local cache.",
                validation_status=VerificationStatus.PARTIALLY_VERIFIED,
                notes=f"Failed/delisted Yahoo tickers={len(yf_payload.get('failed', []))}",
            )

        # Persist raw bars & corporate actions cleanly into normalized SQLite layers
        ohlcv_rows: list[tuple[Any, ...]] = []
        ca_count = 0
        bars_map = yf_payload.get("bars", {})
        splits_map = yf_payload.get("splits", {})
        divs_map = yf_payload.get("dividends", {})

        for sec_id, nse_sym in sec_to_sym.items():
            tkr = yf_ticker_map[sec_id]
            for b in bars_map.get(tkr, []):
                if str(b["trade_date"]) > RESEARCH_CUTOFF_DATE:
                    raise ValueError(f"Post-cutoff OHLCV bar rejected: {tkr} {b['trade_date']}")
                ohlcv_rows.append(
                    (
                        sec_id,
                        nse_sym,
                        b["trade_date"],
                        float(b["open_raw"]),
                        float(b["high_raw"]),
                        float(b["low_raw"]),
                        float(b["close_raw"]),
                        float(b["adj_close_provider"])
                        if b.get("adj_close_provider") is not None
                        else None,
                        int(b["volume"]),
                        None,
                        None,
                        None,
                        None,
                        "yfinance_raw_nifty100_20250630",
                        "OK",
                    )
                )
            for sp in splits_map.get(tkr, []):
                fac = float(sp["factor"])
                ca_type = (
                    CorporateActionType.STOCK_SPLIT
                    if fac >= 1.0
                    else CorporateActionType.REVERSE_SPLIT
                )
                self.add_corporate_action(
                    CorporateActionEvent(
                        security_id=sec_id,
                        nse_symbol=nse_sym,
                        event_type=ca_type,
                        announcement_ts="",
                        ex_date=str(sp["ex_date"]),
                        record_date="",
                        effective_date=str(sp["ex_date"]),
                        adjustment_factor=fac,
                        cash_consideration=0.0,
                        source_id="yfinance_raw_nifty100_20250630",
                        verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                        evidence=f"Yahoo Finance Stock Splits ratio={fac}",
                    )
                )
                ca_count += 1
            for dv in divs_map.get(tkr, []):
                self.add_corporate_action(
                    CorporateActionEvent(
                        security_id=sec_id,
                        nse_symbol=nse_sym,
                        event_type=CorporateActionType.CASH_DIVIDEND,
                        announcement_ts="",
                        ex_date=str(dv["ex_date"]),
                        record_date="",
                        effective_date=str(dv["ex_date"]),
                        adjustment_factor=1.0,
                        cash_consideration=float(dv["cash"]),
                        source_id="yfinance_raw_nifty100_20250630",
                        verification_status=VerificationStatus.PARTIALLY_VERIFIED,
                        evidence=f"Yahoo Finance Cash Dividend INR={dv['cash']}",
                    )
                )
                ca_count += 1

        with self._conn:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO ohlcv_raw (
                    security_id, nse_symbol, trade_date,
                    open_raw, high_raw, low_raw, close_raw, adj_close_provider, volume,
                    turnover_inr, num_trades, deliv_qty, deliv_pct, source_id, quality_flag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ohlcv_rows,
            )

        # Cross-verify raw prices against NSE Official Full Bhavcopy on 5 anchor dates
        bhav_audit = self._ingest_bhavcopy_anchors(offline_cache_only=offline_cache_only)
        quality_audit = self.validate_ohlcv_quality(universe_ids=universe_ids)
        return {
            "securities_requested": len(sec_to_sym),
            "bars_inserted": len(ohlcv_rows),
            "corporate_actions_inserted": ca_count,
            "failed_yahoo_tickers": yf_payload.get("failed", []),
            "bhavcopy_anchor_audit": bhav_audit,
            "quality_audit": quality_audit,
        }

    def _ingest_bhavcopy_anchors(self, *, offline_cache_only: bool) -> dict[str, Any]:
        """Download/cross-check NSE Full Bhavcopy (turnover, trades, delivery) on 5 anchor dates."""
        matched = 0
        exact_1pct = 0
        diverged: list[dict[str, Any]] = []
        delisted_present_in_nse: list[dict[str, Any]] = []

        for d_iso in BHAVCOPY_ANCHOR_DATES:
            if d_iso > RESEARCH_CUTOFF_DATE:
                continue
            dt = datetime.strptime(d_iso, "%Y-%m-%d")
            ddmmyyyy = dt.strftime("%d%m%Y")
            src_id = f"nse_bhav_{ddmmyyyy}"
            url = NSE_BHAV_URL_TMPL.format(ddmmyyyy=ddmmyyyy)
            raw_csv = self._fetch_or_cache(
                source_id=src_id,
                cache_rel_path=f"nse/sec_bhavdata_full_{ddmmyyyy}.csv",
                url=url,
                provider="NSE India",
                source_type=SourceType.NSE_BHAVCOPY,
                publication_date=d_iso,
                effective_date=d_iso,
                transformations=(
                    "Cross-checked EQ series CLOSE_PRICE & extracted delivery/turnover."
                ),
                offline_cache_only=offline_cache_only,
                throttle_s=0.10,
            )
            if raw_csv is None:
                continue

            bhav_by_sym: dict[str, dict[str, Any]] = {}
            for row in csv.DictReader(io.StringIO(raw_csv.decode("utf-8", errors="replace"))):
                c = {k.strip(): v.strip() for k, v in row.items() if k}
                if c.get("SERIES") != "EQ":
                    continue
                sym = c.get("SYMBOL", "")
                if not sym:
                    continue
                try:
                    bhav_by_sym[sym] = {
                        "close": float(c["CLOSE_PRICE"]),
                        "turnover_inr": float(c.get("TURNOVER_LACS", 0) or 0) * 100_000.0,
                        "num_trades": int(float(c.get("NO_OF_TRADES", 0) or 0)),
                        "deliv_qty": int(float(c.get("DELIV_QTY", 0) or 0)),
                        "deliv_pct": float(c.get("DELIV_PER", 0) or 0),
                    }
                except (ValueError, KeyError):
                    continue

            # Compare against ohlcv_raw on d_iso for all active securities on d_iso
            db_rows = self._conn.execute(
                """
                SELECT m.security_id, m.nse_symbol, o.close_raw
                FROM universe_membership m
                LEFT JOIN ohlcv_raw o
                    ON o.security_id = m.security_id AND o.trade_date = ?
                WHERE m.effective_start <= ? AND m.effective_end > ?
                """,
                (d_iso, d_iso, d_iso),
            ).fetchall()

            seen_sec: set[str] = set()
            for sec_id, nse_sym, yf_close in db_rows:
                s_id = str(sec_id)
                sym = str(nse_sym)
                if s_id in seen_sec:
                    continue
                seen_sec.add(s_id)
                b_rec = bhav_by_sym.get(sym)
                if b_rec is None:
                    continue
                if yf_close is None:
                    delisted_present_in_nse.append(
                        {"trade_date": d_iso, "symbol": sym, "nse_close": b_rec["close"]}
                    )
                    continue
                matched += 1
                rel_diff = abs(float(yf_close) - b_rec["close"]) / max(b_rec["close"], 1e-6)
                if rel_diff <= 0.01:
                    exact_1pct += 1
                else:
                    diverged.append(
                        {
                            "trade_date": d_iso,
                            "symbol": sym,
                            "nse_close": b_rec["close"],
                            "yf_close": float(yf_close),
                            "rel_diff_pct": round(rel_diff * 100.0, 2),
                        }
                    )
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE ohlcv_raw
                        SET turnover_inr = ?, num_trades = ?, deliv_qty = ?, deliv_pct = ?
                        WHERE security_id = ? AND trade_date = ?
                        """,
                        (
                            b_rec["turnover_inr"],
                            b_rec["num_trades"],
                            b_rec["deliv_qty"],
                            b_rec["deliv_pct"],
                            s_id,
                            d_iso,
                        ),
                    )
        return {
            "anchor_dates": list(BHAVCOPY_ANCHOR_DATES),
            "matched_observations": matched,
            "within_1pct_raw_close": exact_1pct,
            "parity_pct": round(exact_1pct / matched * 100.0, 2) if matched else 0.0,
            "diverged_samples": diverged[:20],
            "active_in_nse_missing_in_yf": delisted_present_in_nse,
        }

    def validate_ohlcv_quality(
        self,
        *,
        universe_ids: tuple[str, ...] = ("NIFTY50", "NIFTY_NEXT_50", "NIFTY100"),
    ) -> dict[str, Any]:
        """Audit bar-level anomalies and classify missing trading sessions cleanly."""
        bench_dates = [
            str(r[0])
            for r in self._conn.execute(
                "SELECT trade_date FROM ohlcv_raw "
                "WHERE security_id = 'INDEX::^NSEI' ORDER BY trade_date"
            ).fetchall()
        ]
        if not bench_dates:
            return {"benchmark_sessions": 0, "anomalies": {}, "missing_classes": {}}

        bench_idx = {d: i for i, d in enumerate(bench_dates)}
        anomalies: dict[str, int] = {
            "zero_or_neg_price": 0,
            "invalid_ohlc": 0,
            "negative_volume": 0,
            "zero_volume_bars": 0,
            "unexplained_price_jump": 0,
        }
        missing_counts: dict[str, int] = {str(c): 0 for c in MissingDataClass}

        with self._conn:
            self._conn.execute("DELETE FROM missing_data_audit")

        u_ph = ",".join("?" for _ in universe_ids)
        mem_rows = self._conn.execute(
            f"""
            SELECT security_id, nse_symbol, MIN(effective_start), MAX(effective_end)
            FROM universe_membership
            WHERE universe_id IN ({u_ph})
            GROUP BY security_id
            """,
            list(universe_ids),
        ).fetchall()

        audit_inserts: list[tuple[Any, ...]] = []
        for sec_id_raw, nse_sym_raw, m_start, m_end in mem_rows:
            sec_id = str(sec_id_raw)
            nse_sym = str(nse_sym_raw)
            sec_meta = self._conn.execute(
                "SELECT listing_date, status FROM securities WHERE security_id = ?", (sec_id,)
            ).fetchone()
            list_dt = str(sec_meta[0]) if sec_meta and sec_meta[0] else ""
            sec_status = str(sec_meta[1]) if sec_meta and sec_meta[1] else "ACTIVE"

            ca_dates = {
                str(r[0])
                for r in self._conn.execute(
                    """
                    SELECT ex_date FROM corporate_actions
                    WHERE security_id = ?
                      AND event_type IN ('STOCK_SPLIT', 'REVERSE_SPLIT', 'BONUS', 'DEMERGER')
                    """,
                    (sec_id,),
                ).fetchall()
            }

            bars = self._conn.execute(
                """
                SELECT trade_date, open_raw, high_raw, low_raw, close_raw, volume
                FROM ohlcv_raw
                WHERE security_id = ?
                ORDER BY trade_date
                """,
                (sec_id,),
            ).fetchall()

            bar_dates: set[str] = set()
            prev_close = 0.0
            updates: list[tuple[str, str, str]] = []
            for td_raw, op_v, hi_v, lo_v, cl_v, vol_v in bars:
                td = str(td_raw)
                bar_dates.add(td)
                flag = "OK"
                if op_v <= 0 or cl_v <= 0 or hi_v <= 0 or lo_v <= 0:
                    anomalies["zero_or_neg_price"] += 1
                    flag = "ZERO_OR_NEG_PRICE"
                elif hi_v < max(op_v, cl_v) or lo_v > min(op_v, cl_v) or hi_v < lo_v:
                    anomalies["invalid_ohlc"] += 1
                    flag = "INVALID_OHLC"
                elif vol_v < 0:
                    anomalies["negative_volume"] += 1
                    flag = "NEGATIVE_VOLUME"
                elif vol_v == 0:
                    anomalies["zero_volume_bars"] += 1
                    flag = "ZERO_VOLUME"

                if prev_close > 0 and cl_v > 0:
                    ret = abs(cl_v / prev_close - 1.0)
                    if ret > 0.35 and td not in ca_dates:
                        anomalies["unexplained_price_jump"] += 1
                        flag = "UNEXPLAINED_JUMP"
                if cl_v > 0:
                    prev_close = float(cl_v)
                if flag != "OK":
                    updates.append((flag, sec_id, td))

            if updates:
                with self._conn:
                    self._conn.executemany(
                        "UPDATE ohlcv_raw SET quality_flag = ? "
                        "WHERE security_id = ? AND trade_date = ?",
                        updates,
                    )

            # Classify missing dates during [max(bench[0], m_start), min(bench[-1], m_end))
            active_bench = [d for d in bench_dates if str(m_start) <= d < str(m_end)]
            if not active_bench:
                continue
            missing_active = [d for d in active_bench if d not in bar_dates]
            if not missing_active:
                continue

            if not bar_dates:
                m_cls = (
                    MissingDataClass.DELISTED_MERGER
                    if sec_status == "DELISTED_MERGER"
                    else (
                        MissingDataClass.DELISTED_DISTRESS
                        if sec_status == "DELISTED_DISTRESS"
                        else MissingDataClass.PROVIDER_DATA_GAP
                    )
                )
                missing_counts[str(m_cls)] += len(missing_active)
                audit_inserts.append(
                    (
                        sec_id,
                        nse_sym,
                        missing_active[0],
                        missing_active[-1],
                        str(m_cls),
                        len(missing_active),
                        f"Entire membership span absent in Yahoo OHLCV (status={sec_status}).",
                    )
                )
                continue

            min_bar_d = min(bar_dates)
            max_bar_d = max(bar_dates)
            # Group contiguous missing dates into clean spans
            span_start = missing_active[0]
            span_prev_i = bench_idx[span_start]
            cur_list = [span_start]
            spans: list[list[str]] = []
            for d in missing_active[1:]:
                idx = bench_idx[d]
                if idx == span_prev_i + 1:
                    cur_list.append(d)
                else:
                    spans.append(cur_list)
                    cur_list = [d]
                span_prev_i = idx
            spans.append(cur_list)

            for sp in spans:
                s0, s1, cnt = sp[0], sp[-1], len(sp)
                if s1 < min_bar_d and (not list_dt or s1 < list_dt):
                    m_cls = MissingDataClass.PRE_LISTING
                    det = f"Dates precede first observed listing/bar {min_bar_d}."
                elif s0 > max_bar_d:
                    m_cls = (
                        MissingDataClass.DELISTED_MERGER
                        if sec_status == "DELISTED_MERGER"
                        else (
                            MissingDataClass.DELISTED_DISTRESS
                            if sec_status == "DELISTED_DISTRESS"
                            else MissingDataClass.PROVIDER_DATA_GAP
                        )
                    )
                    det = f"Post-last-bar gap (last={max_bar_d}, status={sec_status})."
                elif cnt >= 5:
                    m_cls = MissingDataClass.TRADING_SUSPENSION
                    det = f"Multi-session internal gap ({cnt} bars) between active dates."
                elif cnt <= 2:
                    m_cls = MissingDataClass.NO_TRADE
                    det = "Short 1-2d missing bar inside active span (no-trade or minor gap)."
                else:
                    m_cls = MissingDataClass.UNKNOWN_MISSING
                    det = f"Unclassified internal {cnt}-day missing interval."
                missing_counts[str(m_cls)] += cnt
                audit_inserts.append((sec_id, nse_sym, s0, s1, str(m_cls), cnt, det))

        with self._conn:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO missing_data_audit (
                    security_id, nse_symbol, start_date, end_date,
                    missing_class, bars_missing, details
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                audit_inserts,
            )

        return {
            "benchmark_sessions": len(bench_dates),
            "anomalies": anomalies,
            "missing_classes": missing_counts,
            "missing_spans_logged": len(audit_inserts),
        }

    # --- Reusable PIT Universe Builder API (Directive Phase 4) ---

    def get_universe_on_date(
        self,
        universe_id: str,
        as_of_date: str,
        *,
        mode: UniverseQueryMode = "strict",
    ) -> list[MembershipRecord]:
        """Return historical universe members active at ``as_of_date`` (``start <= t < end``)."""
        if as_of_date > RESEARCH_CUTOFF_DATE:
            raise ValueError(
                f"Holdout leakage blocked: requested date {as_of_date} > {RESEARCH_CUTOFF_DATE}"
            )
        allowed: tuple[str, ...]
        if mode == "strict":
            allowed = (str(VerificationStatus.VERIFIED),)
        elif mode == "research":
            allowed = (
                str(VerificationStatus.VERIFIED),
                str(VerificationStatus.PARTIALLY_VERIFIED),
            )
        else:
            raise ValueError(f"Unsupported query mode {mode!r}; expected 'strict' or 'research'")

        ph = ",".join("?" for _ in allowed)
        rows = self._conn.execute(
            f"""
            SELECT universe_id, security_id, nse_symbol, isin,
                   effective_start, effective_end, announcement_date,
                   publication_date, source_id, source_url, source_type,
                   verification_status, confidence, evidence
            FROM universe_membership
            WHERE universe_id = ?
              AND effective_start <= ?
              AND effective_end > ?
              AND verification_status IN ({ph})
            ORDER BY nse_symbol ASC
            """,
            [universe_id, as_of_date, as_of_date, *allowed],
        ).fetchall()
        return [
            MembershipRecord(
                universe_id=str(r[0]),
                security_id=str(r[1]),
                nse_symbol=str(r[2]),
                isin=str(r[3]),
                effective_start=str(r[4]),
                effective_end=str(r[5]),
                announcement_date=str(r[6]),
                publication_date=str(r[7]),
                source_id=str(r[8]),
                source_url=str(r[9]),
                source_type=SourceType(str(r[10])),
                verification_status=VerificationStatus(str(r[11])),
                confidence=str(r[12]),
                evidence=str(r[13]),
            )
            for r in rows
        ]

    def get_security_membership_history(self, security_id: str) -> list[MembershipRecord]:
        """Return chronological index-membership intervals for ``security_id``."""
        rows = self._conn.execute(
            """
            SELECT universe_id, security_id, nse_symbol, isin,
                   effective_start, effective_end, announcement_date,
                   publication_date, source_id, source_url, source_type,
                   verification_status, confidence, evidence
            FROM universe_membership
            WHERE security_id = ?
            ORDER BY universe_id, effective_start ASC
            """,
            (security_id,),
        ).fetchall()
        return [
            MembershipRecord(
                universe_id=str(r[0]),
                security_id=str(r[1]),
                nse_symbol=str(r[2]),
                isin=str(r[3]),
                effective_start=str(r[4]),
                effective_end=str(r[5]),
                announcement_date=str(r[6]),
                publication_date=str(r[7]),
                source_id=str(r[8]),
                source_url=str(r[9]),
                source_type=SourceType(str(r[10])),
                verification_status=VerificationStatus(str(r[11])),
                confidence=str(r[12]),
                evidence=str(r[13]),
            )
            for r in rows
        ]

    def get_constituent_changes(
        self,
        universe_id: str,
        start_date: str,
        end_date: str,
    ) -> dict[str, list[dict[str, str]]]:
        """Return additions & removals in ``[start_date, end_date]`` strictly ``<= cutoff``."""
        hi_bound = min(end_date, RESEARCH_CUTOFF_DATE)
        adds = self._conn.execute(
            """
            SELECT effective_start, security_id, nse_symbol, verification_status
            FROM universe_membership
            WHERE universe_id = ? AND effective_start > ? AND effective_start <= ?
            ORDER BY effective_start, nse_symbol
            """,
            (universe_id, start_date, hi_bound),
        ).fetchall()
        rems = self._conn.execute(
            """
            SELECT effective_end, security_id, nse_symbol, verification_status
            FROM universe_membership
            WHERE universe_id = ? AND effective_end >= ? AND effective_end <= ?
            ORDER BY effective_end, nse_symbol
            """,
            (universe_id, start_date, hi_bound),
        ).fetchall()
        return {
            "additions": [
                {
                    "date": str(r[0]),
                    "security_id": str(r[1]),
                    "nse_symbol": str(r[2]),
                    "verification_status": str(r[3]),
                }
                for r in adds
            ],
            "removals": [
                {
                    "date": str(r[0]),
                    "security_id": str(r[1]),
                    "nse_symbol": str(r[2]),
                    "verification_status": str(r[3]),
                }
                for r in rems
            ],
        }

    def get_security_identity(
        self,
        security_id: str,
        as_of_date: str = RESEARCH_CUTOFF_DATE,
    ) -> SecurityIdentityRecord | None:
        """Resolve exact trading symbol, ISIN & metadata for ``security_id`` at ``as_of_date``."""
        sec = self._conn.execute(
            """
            SELECT security_id, isin, company_name, listing_date,
                   status, industry, verification_status
            FROM securities
            WHERE security_id = ?
            """,
            (security_id,),
        ).fetchone()
        if not sec:
            return None
        sym_row = self._conn.execute(
            """
            SELECT nse_symbol, yahoo_symbol
            FROM security_symbol_history
            WHERE security_id = ? AND effective_start <= ? AND effective_end > ?
            ORDER BY effective_end DESC LIMIT 1
            """,
            (security_id, as_of_date, as_of_date),
        ).fetchone()
        if sym_row:
            nse_s, yf_s = str(sym_row[0]), str(sym_row[1])
        else:
            fallback = self._conn.execute(
                """
                SELECT nse_symbol, yahoo_symbol FROM security_symbol_history
                WHERE security_id = ? ORDER BY effective_end DESC LIMIT 1
                """,
                (security_id,),
            ).fetchone()
            nse_s = str(fallback[0]) if fallback else security_id.split("::")[-1]
            yf_s = str(fallback[1]) if fallback else f"{nse_s}.NS"
        return SecurityIdentityRecord(
            security_id=str(sec[0]),
            isin=str(sec[1]),
            nse_symbol=nse_s,
            yahoo_symbol=yf_s,
            company_name=str(sec[2]),
            listing_date=str(sec[3]),
            status=str(sec[4]),
            industry=str(sec[5]),
            verification_status=VerificationStatus(str(sec[6])),
        )

    def get_corporate_actions(
        self,
        security_id: str,
        start_date: str = "2016-01-01",
        end_date: str = RESEARCH_CUTOFF_DATE,
    ) -> list[CorporateActionEvent]:
        """Return chronological corporate actions bounded strictly ``<= RESEARCH_CUTOFF_DATE``."""
        hi_bound = min(end_date, RESEARCH_CUTOFF_DATE)
        rows = self._conn.execute(
            """
            SELECT security_id, nse_symbol, event_type, announcement_ts,
                   ex_date, record_date, effective_date,
                   adjustment_factor, cash_consideration,
                   source_id, verification_status, evidence
            FROM corporate_actions
            WHERE security_id = ?
              AND ((ex_date != '' AND ex_date >= ? AND ex_date <= ?)
                OR (ex_date = '' AND effective_date >= ? AND effective_date <= ?))
            ORDER BY COALESCE(NULLIF(ex_date, ''), effective_date) ASC
            """,
            (security_id, start_date, hi_bound, start_date, hi_bound),
        ).fetchall()
        return [
            CorporateActionEvent(
                security_id=str(r[0]),
                nse_symbol=str(r[1]),
                event_type=CorporateActionType(str(r[2])),
                announcement_ts=str(r[3]),
                ex_date=str(r[4]),
                record_date=str(r[5]),
                effective_date=str(r[6]),
                adjustment_factor=float(r[7]),
                cash_consideration=float(r[8]),
                source_id=str(r[9]),
                verification_status=VerificationStatus(str(r[10])),
                evidence=str(r[11]),
            )
            for r in rows
        ]

    def get_historical_ohlcv(
        self,
        security_id: str,
        start_date: str,
        end_date: str,
        *,
        adjustment: AdjustmentMode = "raw",
        as_of_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return raw, causal split-adjusted, split-full, or total-return bars ``<= cutoff``."""
        if end_date > RESEARCH_CUTOFF_DATE:
            raise ValueError(
                f"Holdout guard: end_date {end_date} > research cutoff {RESEARCH_CUTOFF_DATE}"
            )
        rows = self._conn.execute(
            """
            SELECT security_id, nse_symbol, trade_date,
                   open_raw, high_raw, low_raw, close_raw, adj_close_provider,
                   volume, turnover_inr, num_trades, deliv_qty, deliv_pct,
                   source_id, quality_flag
            FROM ohlcv_raw
            WHERE security_id = ? AND trade_date >= ? AND trade_date <= ?
            ORDER BY trade_date ASC
            """,
            (security_id, start_date, end_date),
        ).fetchall()
        bars = [
            RawOHLCVBar(
                security_id=str(r[0]),
                nse_symbol=str(r[1]),
                trade_date=str(r[2]),
                open_raw=float(r[3]),
                high_raw=float(r[4]),
                low_raw=float(r[5]),
                close_raw=float(r[6]),
                adj_close_provider=float(r[7]) if r[7] is not None else None,
                volume=int(r[8]),
                turnover_inr=float(r[9]) if r[9] is not None else None,
                num_trades=int(r[10]) if r[10] is not None else None,
                deliv_qty=int(r[11]) if r[11] is not None else None,
                deliv_pct=float(r[12]) if r[12] is not None else None,
                source_id=str(r[13]),
                quality_flag=str(r[14]),
            )
            for r in rows
        ]
        if adjustment == "raw":
            return [b.to_dict() for b in bars]
        actions = self.get_corporate_actions(
            security_id, start_date="2016-01-01", end_date=end_date
        )
        return compute_price_series(bars, actions, adjustment=adjustment, as_of_date=as_of_date)

    def validate_universe_snapshot(
        self,
        universe_id: str,
        as_of_date: str,
        *,
        mode: UniverseQueryMode = "strict",
    ) -> dict[str, Any]:
        """Validate integrity of reconstructed membership & OHLCV coverage on ``as_of_date``."""
        members = self.get_universe_on_date(universe_id, as_of_date, mode=mode)
        all_rows = self._conn.execute(
            """
            SELECT verification_status, COUNT(*)
            FROM universe_membership
            WHERE universe_id = ? AND effective_start <= ? AND effective_end > ?
            GROUP BY verification_status
            """,
            (universe_id, as_of_date, as_of_date),
        ).fetchall()
        raw_status = {str(r[0]): int(r[1]) for r in all_rows}

        ohlcv_present = 0
        for m in members:
            has_bar = self._conn.execute(
                "SELECT 1 FROM ohlcv_raw WHERE security_id = ? AND trade_date <= ? LIMIT 1",
                (m.security_id, as_of_date),
            ).fetchone()
            if has_bar is not None:
                ohlcv_present += 1

        is_valid = len(members) > 0 and raw_status.get(str(VerificationStatus.CONFLICTING), 0) == 0
        return sanitize_dict(
            {
                "universe_id": universe_id,
                "snapshot_date": as_of_date,
                "mode": mode,
                "member_count": len(members),
                "ohlcv_backed_count": ohlcv_present,
                "raw_status_breakdown": raw_status,
                "is_valid": is_valid,
            }
        )

    def export_reproducible_snapshot(
        self,
        universe_id: str,
        snapshot_date: str,
        *,
        mode: UniverseQueryMode = "strict",
        output_path: Path | None = None,
    ) -> dict[str, Any]:
        """Create deterministic, manifest-bound universe snapshot with SHA-256 checksum."""
        members = self.get_universe_on_date(universe_id, snapshot_date, mode=mode)
        val = self.validate_universe_snapshot(universe_id, snapshot_date, mode=mode)
        manifest_sha = self.provenance.manifest_sha256()

        core = {
            "schema_version": "phase3_11_snapshot_v1",
            "universe_id": universe_id,
            "snapshot_date": snapshot_date,
            "mode": mode,
            "research_cutoff_utc": PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
            "dataset_version": "phase3_11_v1",
            "manifest_sha256": manifest_sha,
            "validation": val,
            "members": [m.to_dict() for m in members],
        }
        snap_sha = canonical_sha256(core, length=16)
        payload = sanitize_dict(
            {
                **core,
                "snapshot_sha256": snap_sha,
                "created_at_utc": datetime.now(UTC).isoformat(),
            }
        )
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(payload, indent=2, allow_nan=False), encoding="utf-8")
        return payload


def resolve_pit_sector_fallback(nse_symbol: str) -> str:
    """Resolve NSE sector string for unresolved/historical tickers."""
    return resolve_sector(f"{nse_symbol}.NS") or "OTHER"


__all__ = [
    "BHAVCOPY_ANCHOR_DATES",
    "KNOWN_HISTORICAL_ENTITIES",
    "RESEARCH_CUTOFF_DATE",
    "RESEARCH_END_EXCLUSIVE",
    "AdjustmentMode",
    "CorporateActionEvent",
    "CorporateActionType",
    "MembershipRecord",
    "PITUniverseBuilder",
    "RawOHLCVBar",
    "SecurityIdentityRecord",
    "UniverseQueryMode",
    "compute_price_series",
]
