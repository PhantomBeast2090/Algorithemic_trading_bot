# Point-in-Time Data Infrastructure Specification (`PITDataStore`)

**Module:** [pit_store.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_store.py) & [pit_validation.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_validation.py)  
**Default SQLite WAL Database:** `.state/pit_research.db`  
**Regression Tests:** [test_phase3_10_pit.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/tests/test_phase3_10_pit.py)

---

## 1. Architecture & Storage Schema (SQLite WAL)

`PITDataStore` runs purely in Python stdlib `sqlite3` (`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`) with zero external database daemons:

1. **`pit_constituents`**
   - Columns: `(index_name, symbol, effective_start, effective_end, entry_reason, exit_reason, source_ref)`
   - Semantics: Half-open date intervals `[effective_start, effective_end)`. A symbol is an active index constituent on date `d` iff `effective_start <= d < effective_end`.
   - Invariant Check: `build_nifty50_pit_intervals()` rewinds `NIFTY50_2025_06_30_MEMBERS` across all `25` 1-for-1 replacements (`2017-03-31 .. 2025-03-28`, `75` seeded rows including `GRASIM.NS` demerger/re-entry) and enforces `N = 50` at every rebalance boundary (`49` OHLCV-active during `HDFC.NS` span prior to `2023-07-13`, `50` thereafter).
2. **`pit_fundamentals`**
   - Columns: `(symbol, fiscal_period_end, filing_date_utc, metric_name, metric_value, is_restated, source_name)`
   - Hard Constraint: `CHECK (filing_date_utc >= fiscal_period_end)` in SQLite plus Python `ValueError` guard on ingestion (`ingest_fundamentals`, `ingest_fundamentals_csv`).
   - Leakage Protection: `get_fundamentals_as_of(..., exclude_restated=True)` strictly filters `filing_date_utc <= as_of_utc` and `is_restated = 0`, returning only the most recent non-restated as-reported disclosure.
3. **`pit_earnings_events`**
   - Columns: `(symbol, fiscal_quarter, announcement_ts_utc, eps_actual, eps_estimate, revenue_actual, revenue_estimate, source_name)`
   - Leakage Protection: `get_latest_sue_as_of(..., max_staleness_days=45)` strictly filters `announcement_ts_utc < as_of_utc`.

---

## 2. Production-Ready Causal Scorers & Coverage Gate (`N09`, `N10`)

- **Coverage Gate (`audit_fundamental_coverage`):** Requires `>= 30` unique symbols across `>= 5` distinct calendar years inside `2018-01-01 .. 2025-06-30`. With `0` verified historical filing-dated records ingested today, `sufficient_for_backtest = False`, automatically classifying `N09` and `N10` as `REQUIRES_MORE_DATA`.
- **`compute_pit_quality_scores()` (`N09`):** Equal-weight cross-sectional z-score composite of `roa`, `roe`, and `gross_margin` strictly `<= f"{date_iso}T10:00:00+00:00"` (`15:30 IST` NSE close) across `member_mask`.
- **`compute_pit_pead_scores()` (`N10`):** Cross-sectional z-score of `(eps_actual - eps_estimate) / max(|eps_estimate|, 1.0)` strictly `< f"{date_iso}T10:00:00+00:00"` within a 45-day post-announcement window.

---

## 3. CSV Ingestion Contracts (For Future Fundamental Data Feeds)

- **`ingest_fundamentals_csv(csv_path)` required columns:** `symbol,fiscal_period_end,filing_date_utc,metric_name,metric_value` (optional: `is_restated`, `source_name`).
- **`ingest_earnings_csv(csv_path)` required columns:** `symbol,fiscal_quarter,announcement_ts_utc,eps_actual,eps_estimate` (optional: `revenue_actual`, `revenue_estimate`, `source_name`).
- **Operational Commands:**
  - Freeze / refresh PIT Nifty 50 OHLCV (`<= 2025-06-30`): `.venv/bin/python -m backend.cli alpha-pit --refresh-data`
  - Offline validation replay: `.venv/bin/python -m backend.cli alpha-pit`
  - Read-only Dashboard API: `GET /api/research/phase310`
