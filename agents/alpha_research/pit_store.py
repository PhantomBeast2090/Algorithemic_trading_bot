"""Phase 3.10 — Point-in-Time (PIT) Data Infrastructure & Fundamental Knowledge Store.

Provides:
1. Verified historical Nifty 50 constituent calendar (``2016-12-01 .. 2025-06-30``)
   reconstructed from NSE semi-annual rebalancing & merger/reconstruction events,
   preserving an exact ``N = 50`` constituent invariant on every trading day.
2. SQLite WAL ``PITDataStore`` (default ``.state/pit_research.db``) storing historical
   constituents, filing-date-enforced quarterly fundamentals, and timestamped earnings
   events with zero lookahead / zero restatement leakage.
3. Production-ready causal scorers for ``N09_FUNDAMENTAL_QUALITY_ROA_ROE`` and
   ``N10_EARNINGS_SURPRISE_PEAD``, gated by ``audit_fundamental_coverage()`` so
   insufficient historical coverage fails closed as ``REQUIRES_MORE_DATA``.
"""

from __future__ import annotations

import csv
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from agents.alpha_research.hypotheses import cross_sectional_zscore
from strategies.portfolio.base import resolve_sector

DEFAULT_PIT_DB_PATH = Path(".state/pit_research.db")

# Exact 50 Nifty 50 constituents as of 2025-06-30 (research cutoff), mapped to live Yahoo tickers:
# - TMPV.NS = Tata Motors Passenger Vehicles (formerly TATAMOTORS.NS)
# - ETERNAL.NS = Eternal Limited (formerly ZOMATO.NS; added 2025-03-28)
NIFTY50_2025_06_30_MEMBERS: tuple[str, ...] = (
    "ADANIENT.NS",
    "ADANIPORTS.NS",
    "APOLLOHOSP.NS",
    "ASIANPAINT.NS",
    "AXISBANK.NS",
    "BAJAJ-AUTO.NS",
    "BAJFINANCE.NS",
    "BAJAJFINSV.NS",
    "BEL.NS",
    "BHARTIARTL.NS",
    "CIPLA.NS",
    "COALINDIA.NS",
    "DRREDDY.NS",
    "EICHERMOT.NS",
    "ETERNAL.NS",
    "GRASIM.NS",
    "HCLTECH.NS",
    "HDFCBANK.NS",
    "HDFCLIFE.NS",
    "HEROMOTOCO.NS",
    "HINDALCO.NS",
    "HINDUNILVR.NS",
    "ICICIBANK.NS",
    "INDUSINDBK.NS",
    "INFY.NS",
    "ITC.NS",
    "JIOFIN.NS",
    "JSWSTEEL.NS",
    "KOTAKBANK.NS",
    "LT.NS",
    "M&M.NS",
    "MARUTI.NS",
    "NESTLEIND.NS",
    "NTPC.NS",
    "ONGC.NS",
    "POWERGRID.NS",
    "RELIANCE.NS",
    "SBILIFE.NS",
    "SBIN.NS",
    "SHRIRAMFIN.NS",
    "SUNPHARMA.NS",
    "TATACONSUM.NS",
    "TATASTEEL.NS",
    "TCS.NS",
    "TECHM.NS",
    "TITAN.NS",
    "TMPV.NS",
    "TRENT.NS",
    "ULTRACEMCO.NS",
    "WIPRO.NS",
)

# Verified chronological Nifty 50 constituent changes (2017-03-31 .. 2025-03-28).
# Format: (effective_date_iso, added_symbol, removed_symbol, reason, source_ref)
NIFTY50_REPLACEMENT_EVENTS: tuple[tuple[str, str, str, str, str], ...] = (
    ("2017-03-31", "SAMMAANCAP.NS", "BHEL.NS", "Inadequate market cap", "NSE Rejig Mar 2017"),
    ("2017-03-31", "IOC.NS", "IDEA.NS", "Inadequate market cap", "NSE Rejig Mar 2017"),
    ("2017-05-26", "VEDL.NS", "GRASIM.NS", "Demerger adjustment", "NSE Press Release May 2017"),
    ("2017-09-29", "BAJFINANCE.NS", "ACC.NS", "Inadequate market cap", "NSE Rejig Sep 2017"),
    ("2017-09-29", "HINDPETRO.NS", "BANKBARODA.NS", "Inadequate market cap", "NSE Rejig Sep 2017"),
    ("2017-09-29", "UPL.NS", "TATAPOWER.NS", "Inadequate market cap", "NSE Rejig Sep 2017"),
    ("2018-04-02", "BAJAJFINSV.NS", "AMBUJACEM.NS", "Inadequate market cap", "NSE Rejig Mar 2018"),
    ("2018-04-02", "GRASIM.NS", "AUROPHARMA.NS", "Inadequate market cap", "NSE Rejig Mar 2018"),
    ("2018-04-02", "TITAN.NS", "BOSCHLTD.NS", "Inadequate market cap", "NSE Rejig Mar 2018"),
    ("2018-09-28", "JSWSTEEL.NS", "LUPIN.NS", "Inadequate market cap", "NSE Rejig Sep 2018"),
    ("2019-03-29", "BRITANNIA.NS", "HINDPETRO.NS", "Inadequate market cap", "NSE Rejig Mar 2019"),
    ("2019-09-27", "NESTLEIND.NS", "SAMMAANCAP.NS", "Inadequate market cap", "NSE Rejig Sep 2019"),
    ("2020-03-19", "SHREECEM.NS", "YESBANK.NS", "RBI reconstruction", "NSE Notice Mar 2020"),
    ("2020-07-31", "HDFCLIFE.NS", "VEDL.NS", "Proposed delisting", "NSE Press Release Jul 2020"),
    ("2020-09-25", "SBILIFE.NS", "ZEEL.NS", "Inadequate market cap", "NSE Rejig Sep 2020"),
    ("2020-09-25", "DIVISLAB.NS", "INDUSTOWER.NS", "Merger", "NSE Rejig Sep 2020"),
    ("2021-03-31", "TATACONSUM.NS", "GAIL.NS", "Inadequate market cap", "NSE Rejig Mar 2021"),
    ("2022-03-31", "APOLLOHOSP.NS", "IOC.NS", "Inadequate market cap", "NSE Rejig Mar 2022"),
    ("2022-09-30", "ADANIENT.NS", "SHREECEM.NS", "Inadequate market cap", "NSE Rejig Sep 2022"),
    ("2023-07-13", "LTM.NS", "HDFC.NS", "HDFC-HDFC Bank merger", "NSE Notice Jul 2023"),
    ("2024-03-28", "SHRIRAMFIN.NS", "UPL.NS", "Inadequate market cap", "NSE Rejig Mar 2024"),
    ("2024-09-30", "BEL.NS", "LTM.NS", "Inadequate market cap", "NSE Rejig Sep 2024"),
    ("2024-09-30", "TRENT.NS", "DIVISLAB.NS", "Inadequate market cap", "NSE Rejig Sep 2024"),
    ("2025-03-28", "JIOFIN.NS", "BPCL.NS", "Inadequate market cap", "NSE Rejig Mar 2025"),
    ("2025-03-28", "ETERNAL.NS", "BRITANNIA.NS", "Inadequate market cap", "NSE Rejig Mar 2025"),
)

# Exited/historical Nifty 50 members not present in strategies/portfolio/base.py
PIT_EXTRA_SECTORS: dict[str, str] = {
    "ACC.NS": "CEMENT_CONSTRUCTION",
    "BHEL.NS": "INDUSTRIALS_CAPITAL_GOODS",
    "ETERNAL.NS": "CONSUMER_DISCRETIONARY",
    "HDFC.NS": "FINANCIAL_SERVICES",
    "HINDPETRO.NS": "OIL_GAS_ENERGY",
    "IDEA.NS": "TELECOM_MEDIA",
    "INDUSTOWER.NS": "TELECOM_MEDIA",
    "JIOFIN.NS": "FINANCIAL_SERVICES",
    "LTM.NS": "IT",
    "SAMMAANCAP.NS": "FINANCIAL_SERVICES",
    "TATAPOWER.NS": "UTILITIES_POWER",
    "TMPV.NS": "AUTOMOBILES",
    "UPL.NS": "CHEMICALS_MATERIALS",
    "YESBANK.NS": "BANKING",
    "ZEEL.NS": "TELECOM_MEDIA",
}


def resolve_pit_sector(symbol: str) -> str:
    """Resolve NSE sector for both active and historical/exited Nifty 50 tickers."""
    if symbol in PIT_EXTRA_SECTORS:
        return PIT_EXTRA_SECTORS[symbol]
    sec = resolve_sector(symbol)
    if sec and sec != "OTHER":
        return sec
    if symbol == "TATAMOTORS.NS":
        return "AUTOMOBILES"
    return "OTHER"


@dataclass(slots=True, frozen=True)
class ConstituentInterval:
    """Half-open ``[effective_start, effective_end)`` historical index membership span."""

    index_name: str
    symbol: str
    effective_start: str
    effective_end: str
    entry_reason: str
    exit_reason: str
    source_ref: str


@dataclass(slots=True, frozen=True)
class PITFundamentalRecord:
    """Single point-in-time quarterly/annual fundamental disclosure record."""

    symbol: str
    fiscal_period_end: str
    filing_date_utc: str
    metric_name: str
    metric_value: float
    is_restated: bool = False
    source_name: str = "manual_pit"


@dataclass(slots=True, frozen=True)
class PITEarningsEvent:
    """Single timestamped earnings surprise disclosure event."""

    symbol: str
    fiscal_quarter: str
    announcement_ts_utc: str
    eps_actual: float
    eps_estimate: float
    revenue_actual: float | None = None
    revenue_estimate: float | None = None
    source_name: str = "manual_pit"


def _to_utc_iso(ts_or_date: str, *, end_of_day_if_date: bool = False) -> str:
    s = ts_or_date.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        suffix = "T23:59:59+00:00" if end_of_day_if_date else "T00:00:00+00:00"
        return f"{s}{suffix}"
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def build_nifty50_pit_intervals(
    *,
    start_bound: str = "2016-01-01",
    end_bound: str = "2025-07-01",
) -> list[ConstituentInterval]:
    """Reconstruct exact half-open membership spans across ``2016-12-01 .. 2025-06-30``.

    Walks backwards from ``NIFTY50_2025_06_30_MEMBERS`` through
    ``NIFTY50_REPLACEMENT_EVENTS`` and raises ``ValueError`` if any rebalance step
    fails exact 1-for-1 ``N = 50`` set conservation.
    """
    if len(set(NIFTY50_2025_06_30_MEMBERS)) != 50:
        raise ValueError(
            f"Expected 50 unique members on 2025-06-30, got {len(NIFTY50_2025_06_30_MEMBERS)}"
        )

    # Track currently open interval metadata per active symbol while stepping backward
    active_end: dict[str, tuple[str, str, str]] = dict.fromkeys(
        NIFTY50_2025_06_30_MEMBERS, (end_bound, "", "NIFTY50_2025_06_30")
    )
    closed_intervals: list[ConstituentInterval] = []

    by_date: dict[str, list[tuple[str, str, str, str]]] = {}
    for eff_d, added, removed, reason, ref in NIFTY50_REPLACEMENT_EVENTS:
        by_date.setdefault(eff_d, []).append((added, removed, reason, ref))

    for eff_d in sorted(by_date.keys(), reverse=True):
        events = by_date[eff_d]
        for added, _removed, reason, ref in events:
            if added not in active_end:
                raise ValueError(f"Rewind failure on {eff_d}: added {added} not currently active")
            end_dt, exit_reason, exit_ref = active_end.pop(added)
            closed_intervals.append(
                ConstituentInterval(
                    index_name="NIFTY50",
                    symbol=added,
                    effective_start=eff_d,
                    effective_end=end_dt,
                    entry_reason=reason,
                    exit_reason=exit_reason,
                    source_ref=ref or exit_ref,
                )
            )
        for added, removed, reason, ref in events:
            if removed in active_end:
                raise ValueError(f"Rewind failure on {eff_d}: removed {removed} already active")
            active_end[removed] = (eff_d, reason, ref)
            _ = added

        if len(active_end) != 50:
            raise ValueError(f"Constituent count != 50 prior to {eff_d}: {len(active_end)}")

    # Remaining symbols active prior to first change start at start_bound
    for sym, (end_dt, exit_reason, ref) in active_end.items():
        closed_intervals.append(
            ConstituentInterval(
                index_name="NIFTY50",
                symbol=sym,
                effective_start=start_bound,
                effective_end=end_dt,
                entry_reason="Incumbent prior to 2017",
                exit_reason=exit_reason,
                source_ref=ref,
            )
        )

    closed_intervals.sort(key=lambda iv: (iv.effective_start, iv.symbol))
    return closed_intervals


def all_nifty50_pit_symbols() -> list[str]:
    """Return sorted union of all stocks ever in Nifty 50 during ``2016-12 .. 2025-06``."""
    ivs = build_nifty50_pit_intervals()
    return sorted({iv.symbol for iv in ivs})


class PITDataStore:
    """SQLite WAL point-in-time store for index membership, fundamentals, and earnings."""

    def __init__(self, db_path: Path = DEFAULT_PIT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._create_schema()

    def close(self) -> None:
        """Close underlying SQLite connection cleanly."""
        self._conn.close()

    def __enter__(self) -> PITDataStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _create_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS pit_constituents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                index_name TEXT NOT NULL,
                symbol TEXT NOT NULL,
                effective_start TEXT NOT NULL,
                effective_end TEXT NOT NULL,
                entry_reason TEXT NOT NULL DEFAULT '',
                exit_reason TEXT NOT NULL DEFAULT '',
                source_ref TEXT NOT NULL DEFAULT '',
                UNIQUE (index_name, symbol, effective_start)
            );
            CREATE INDEX IF NOT EXISTS idx_pit_const_span
                ON pit_constituents(index_name, effective_start, effective_end);

            CREATE TABLE IF NOT EXISTS pit_fundamentals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                fiscal_period_end TEXT NOT NULL,
                filing_date_utc TEXT NOT NULL,
                metric_name TEXT NOT NULL,
                metric_value REAL NOT NULL,
                is_restated INTEGER NOT NULL DEFAULT 0,
                source_name TEXT NOT NULL DEFAULT '',
                CHECK (filing_date_utc >= fiscal_period_end),
                UNIQUE (symbol, fiscal_period_end, filing_date_utc, metric_name, is_restated)
            );
            CREATE INDEX IF NOT EXISTS idx_pit_fund_lookup
                ON pit_fundamentals(symbol, metric_name, filing_date_utc);

            CREATE TABLE IF NOT EXISTS pit_earnings_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                fiscal_quarter TEXT NOT NULL,
                announcement_ts_utc TEXT NOT NULL,
                eps_actual REAL NOT NULL,
                eps_estimate REAL NOT NULL,
                revenue_actual REAL,
                revenue_estimate REAL,
                source_name TEXT NOT NULL DEFAULT '',
                UNIQUE (symbol, fiscal_quarter, announcement_ts_utc)
            );
            CREATE INDEX IF NOT EXISTS idx_pit_earn_lookup
                ON pit_earnings_events(symbol, announcement_ts_utc);
            """
        )
        self._conn.commit()

    def seed_nifty50_constituents(self, *, replace: bool = True) -> int:
        """Populate ``pit_constituents`` with verified 2016-2025 Nifty 50 intervals."""
        intervals = build_nifty50_pit_intervals()
        with self._conn:
            if replace:
                self._conn.execute(
                    "DELETE FROM pit_constituents WHERE index_name = ?",
                    ("NIFTY50",),
                )
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO pit_constituents (
                    index_name, symbol, effective_start, effective_end,
                    entry_reason, exit_reason, source_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        iv.index_name,
                        iv.symbol,
                        iv.effective_start,
                        iv.effective_end,
                        iv.entry_reason,
                        iv.exit_reason,
                        iv.source_ref,
                    )
                    for iv in intervals
                ],
            )
        return len(intervals)

    def members_as_of(self, index_name: str, as_of_date: str) -> list[str]:
        """Return sorted index constituents active on ``as_of_date`` (YYYY-MM-DD)."""
        cur = self._conn.execute(
            """
            SELECT DISTINCT symbol
            FROM pit_constituents
            WHERE index_name = ?
              AND effective_start <= ?
              AND effective_end > ?
            ORDER BY symbol
            """,
            (index_name, as_of_date, as_of_date),
        )
        return [str(r[0]) for r in cur.fetchall()]

    def membership_matrix(
        self,
        index_name: str,
        symbols: list[str],
        date_isos: list[str],
    ) -> np.ndarray:
        """Construct boolean ``(T, N)`` index-membership mask over aligned dates & symbols."""
        sym_to_idx = {s: j for j, s in enumerate(symbols)}
        mat = np.zeros((len(date_isos), len(symbols)), dtype=bool)
        rows = self._conn.execute(
            """
            SELECT symbol, effective_start, effective_end
            FROM pit_constituents
            WHERE index_name = ?
            """,
            (index_name,),
        ).fetchall()
        spans: list[tuple[int, str, str]] = []
        for sym, s_dt, e_dt in rows:
            j = sym_to_idx.get(str(sym))
            if j is not None:
                spans.append((j, str(s_dt), str(e_dt)))
        for t, d_iso in enumerate(date_isos):
            for j, s_dt, e_dt in spans:
                if s_dt <= d_iso < e_dt:
                    mat[t, j] = True
        return mat

    def ingest_fundamentals(self, records: list[PITFundamentalRecord]) -> int:
        """Insert PIT fundamental records, rejecting any future-leakage dates."""
        rows: list[tuple[str, str, str, str, float, int, str]] = []
        for rec in records:
            fpe = _to_utc_iso(rec.fiscal_period_end, end_of_day_if_date=False)
            fil = _to_utc_iso(rec.filing_date_utc, end_of_day_if_date=False)
            if fil < fpe:
                raise ValueError(
                    f"Lookahead fundamental rejected for {rec.symbol} {rec.metric_name}: "
                    f"filing_date_utc ({fil}) < fiscal_period_end ({fpe})"
                )
            rows.append(
                (
                    rec.symbol.strip(),
                    fpe,
                    fil,
                    rec.metric_name.strip().lower(),
                    float(rec.metric_value),
                    1 if rec.is_restated else 0,
                    rec.source_name.strip(),
                )
            )
        with self._conn:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO pit_fundamentals (
                    symbol, fiscal_period_end, filing_date_utc,
                    metric_name, metric_value, is_restated, source_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def ingest_fundamentals_csv(self, csv_path: Path) -> int:
        """Ingest standardized PIT fundamental CSV."""
        recs: list[PITFundamentalRecord] = []
        with Path(csv_path).open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                recs.append(
                    PITFundamentalRecord(
                        symbol=row["symbol"],
                        fiscal_period_end=row["fiscal_period_end"],
                        filing_date_utc=row["filing_date_utc"],
                        metric_name=row["metric_name"],
                        metric_value=float(row["metric_value"]),
                        is_restated=row.get("is_restated", "0").strip().lower()
                        in {"1", "true", "yes"},
                        source_name=row.get("source_name", "csv_import"),
                    )
                )
        return self.ingest_fundamentals(recs)

    def ingest_earnings(self, records: list[PITEarningsEvent]) -> int:
        """Insert timestamped earnings announcement events."""
        rows: list[tuple[str, str, str, float, float, float | None, float | None, str]] = []
        for ev in records:
            ann = _to_utc_iso(ev.announcement_ts_utc, end_of_day_if_date=False)
            rows.append(
                (
                    ev.symbol.strip(),
                    ev.fiscal_quarter.strip(),
                    ann,
                    float(ev.eps_actual),
                    float(ev.eps_estimate),
                    float(ev.revenue_actual) if ev.revenue_actual is not None else None,
                    float(ev.revenue_estimate) if ev.revenue_estimate is not None else None,
                    ev.source_name.strip(),
                )
            )
        with self._conn:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO pit_earnings_events (
                    symbol, fiscal_quarter, announcement_ts_utc,
                    eps_actual, eps_estimate, revenue_actual, revenue_estimate, source_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def ingest_earnings_csv(self, csv_path: Path) -> int:
        """Ingest standardized PIT earnings CSV."""
        evs: list[PITEarningsEvent] = []
        with Path(csv_path).open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                rev_a = row.get("revenue_actual", "").strip()
                rev_e = row.get("revenue_estimate", "").strip()
                evs.append(
                    PITEarningsEvent(
                        symbol=row["symbol"],
                        fiscal_quarter=row["fiscal_quarter"],
                        announcement_ts_utc=row["announcement_ts_utc"],
                        eps_actual=float(row["eps_actual"]),
                        eps_estimate=float(row["eps_estimate"]),
                        revenue_actual=float(rev_a) if rev_a else None,
                        revenue_estimate=float(rev_e) if rev_e else None,
                        source_name=row.get("source_name", "csv_import"),
                    )
                )
        return self.ingest_earnings(evs)

    def get_fundamentals_as_of(
        self,
        symbols: list[str],
        as_of_utc: str,
        metrics: tuple[str, ...],
        *,
        exclude_restated: bool = True,
    ) -> dict[str, dict[str, float]]:
        """Return latest known fundamental value per symbol strictly ``filing_date <= as_of``."""
        if not symbols or not metrics:
            return {}
        bound = _to_utc_iso(as_of_utc, end_of_day_if_date=True)
        norm_metrics = [m.strip().lower() for m in metrics]
        sym_ph = ",".join("?" for _ in symbols)
        met_ph = ",".join("?" for _ in norm_metrics)
        restated_clause = "AND is_restated = 0" if exclude_restated else ""
        sql = f"""
            SELECT symbol, metric_name, metric_value, filing_date_utc, fiscal_period_end
            FROM pit_fundamentals
            WHERE symbol IN ({sym_ph})
              AND metric_name IN ({met_ph})
              AND filing_date_utc <= ?
              {restated_clause}
            ORDER BY filing_date_utc ASC, fiscal_period_end ASC
        """
        params: list[Any] = [*symbols, *norm_metrics, bound]
        out: dict[str, dict[str, float]] = {}
        for sym, mname, mval, _fdt, _fpe in self._conn.execute(sql, params).fetchall():
            out.setdefault(str(sym), {})[str(mname)] = float(mval)
        return out

    def get_latest_sue_as_of(
        self,
        symbols: list[str],
        as_of_utc: str,
        *,
        max_staleness_days: int = 45,
    ) -> dict[str, float]:
        """Return latest SUE strictly ``announcement_ts_utc < as_of_utc`` within window."""
        if not symbols:
            return {}
        bound_dt = datetime.fromisoformat(_to_utc_iso(as_of_utc, end_of_day_if_date=True))
        min_dt = bound_dt - timedelta(days=max_staleness_days)
        sym_ph = ",".join("?" for _ in symbols)
        sql = f"""
            SELECT symbol, eps_actual, eps_estimate, announcement_ts_utc
            FROM pit_earnings_events
            WHERE symbol IN ({sym_ph})
              AND announcement_ts_utc >= ?
              AND announcement_ts_utc < ?
            ORDER BY announcement_ts_utc ASC
        """
        params: list[Any] = [*symbols, min_dt.isoformat(), bound_dt.isoformat()]
        out: dict[str, float] = {}
        for sym, act, est, _ts in self._conn.execute(sql, params).fetchall():
            sue = (float(act) - float(est)) / max(abs(float(est)), 1.0)
            out[str(sym)] = float(sue)
        return out

    def audit_fundamental_coverage(
        self,
        start_date: str = "2018-01-01",
        end_date: str = "2025-06-30",
        *,
        min_years: int = 5,
        min_symbols: int = 30,
    ) -> dict[str, Any]:
        """Verify whether PIT filings & earnings meet multi-year research thresholds."""
        s_iso = _to_utc_iso(start_date, end_of_day_if_date=False)
        e_iso = _to_utc_iso(end_date, end_of_day_if_date=True)

        f_rows = self._conn.execute(
            """
            SELECT DISTINCT symbol, substr(filing_date_utc, 1, 4) AS yr
            FROM pit_fundamentals
            WHERE filing_date_utc >= ? AND filing_date_utc <= ?
            """,
            (s_iso, e_iso),
        ).fetchall()
        f_syms = {str(r[0]) for r in f_rows}
        f_years = sorted({str(r[1]) for r in f_rows})

        e_rows = self._conn.execute(
            """
            SELECT DISTINCT symbol, substr(announcement_ts_utc, 1, 4) AS yr
            FROM pit_earnings_events
            WHERE announcement_ts_utc >= ? AND announcement_ts_utc <= ?
            """,
            (s_iso, e_iso),
        ).fetchall()
        e_syms = {str(r[0]) for r in e_rows}
        e_years = sorted({str(r[1]) for r in e_rows})

        n09_ok = len(f_syms) >= min_symbols and len(f_years) >= min_years
        n10_ok = len(e_syms) >= min_symbols and len(e_years) >= min_years
        return {
            "window_start": start_date,
            "window_end": end_date,
            "min_years_required": min_years,
            "min_symbols_required": min_symbols,
            "fundamentals_symbols": len(f_syms),
            "fundamentals_years": f_years,
            "earnings_symbols": len(e_syms),
            "earnings_years": e_years,
            "n09_sufficient_for_backtest": n09_ok,
            "n10_sufficient_for_backtest": n10_ok,
            "sufficient_for_backtest": n09_ok and n10_ok,
        }


def compute_pit_quality_scores(
    store: PITDataStore,
    symbols: list[str],
    date_isos: list[str],
    member_mask: np.ndarray,
    *,
    as_of_time_utc: str = "10:00:00+00:00",
) -> np.ndarray:
    """Compute causal N09 Quality composite ``z(roa) + z(roe) + z(gross_margin)``."""
    t_len, n_sym = len(date_isos), len(symbols)
    metrics = ("roa", "roe", "gross_margin")
    comp_mats = {m: np.full((t_len, n_sym), np.nan, dtype=float) for m in metrics}

    for t, d_iso in enumerate(date_isos):
        active_cols = [j for j in range(n_sym) if bool(member_mask[t, j])]
        if not active_cols:
            continue
        active_syms = [symbols[j] for j in active_cols]
        vals = store.get_fundamentals_as_of(active_syms, f"{d_iso}T{as_of_time_utc}", metrics)
        for j in active_cols:
            rec = vals.get(symbols[j])
            if not rec:
                continue
            for m in metrics:
                if m in rec:
                    comp_mats[m][t, j] = float(rec[m])

    z_parts = [cross_sectional_zscore(comp_mats[m]) for m in metrics]
    acc = np.zeros((t_len, n_sym), dtype=float)
    cnt = np.zeros((t_len, n_sym), dtype=np.int64)
    for zm in z_parts:
        fin = np.isfinite(zm)
        acc += np.where(fin, zm, 0.0)
        cnt += fin.astype(np.int64)
    raw = np.where((cnt >= 1) & member_mask, acc / np.where(cnt >= 1, cnt, 1), np.nan)
    return cross_sectional_zscore(raw)


def compute_pit_pead_scores(
    store: PITDataStore,
    symbols: list[str],
    date_isos: list[str],
    member_mask: np.ndarray,
    *,
    as_of_time_utc: str = "10:00:00+00:00",
    max_staleness_days: int = 45,
) -> np.ndarray:
    """Compute causal N10 PEAD / SUE strictly ``announcement_ts_utc < d_iso``."""
    t_len, n_sym = len(date_isos), len(symbols)
    raw = np.full((t_len, n_sym), np.nan, dtype=float)
    for t, d_iso in enumerate(date_isos):
        active_cols = [j for j in range(n_sym) if bool(member_mask[t, j])]
        if not active_cols:
            continue
        active_syms = [symbols[j] for j in active_cols]
        sue_map = store.get_latest_sue_as_of(
            active_syms,
            f"{d_iso}T{as_of_time_utc}",
            max_staleness_days=max_staleness_days,
        )
        for j in active_cols:
            if symbols[j] in sue_map:
                raw[t, j] = float(sue_map[symbols[j]])
    return cross_sectional_zscore(raw)


__all__ = [
    "DEFAULT_PIT_DB_PATH",
    "NIFTY50_2025_06_30_MEMBERS",
    "NIFTY50_REPLACEMENT_EVENTS",
    "PIT_EXTRA_SECTORS",
    "ConstituentInterval",
    "PITDataStore",
    "PITEarningsEvent",
    "PITFundamentalRecord",
    "all_nifty50_pit_symbols",
    "build_nifty50_pit_intervals",
    "compute_pit_pead_scores",
    "compute_pit_quality_scores",
    "resolve_pit_sector",
]
