# Phase 3.11 — Initial Repository & Historical Data Audit

**Audit Date:** 2026-12-18 (IST)  
**Research Cutoff Guard:** `2025-06-30T23:59:59+00:00` (`PHASE37_RESEARCH_CUTOFF_UTC`)  
**Final Holdout Window:** `2025-07-01 .. 2026-12-16` (**Strictly Sealed**)

---

## 1. Existing Research Infrastructure & Frozen Datasets Inspected

| Artefact / Module | Role | Verified State & Limitations |
|---|---|---|
| [dataset.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/dataset.py) & [phase3_7_research_dataset.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_7_research_dataset.json) | Phase 3.7–3.9 aligned OHLCV panel | `76` static 2025 symbols (`NIFTY75_UNIVERSE`), `2,110` bars (`2016-12-15 .. 2025-06-30`), `dataset_sha256 = 6f1a5cb787887fc0`, `split_anomalies_repaired = {'GOLDBEES.NS': 2}`. Static survivor universe; `auto_adjust=True` only (no raw vs adjusted separation). |
| [pit_store.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_store.py) & [pit_validation.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/agents/alpha_research/pit_validation.py) | Phase 3.10 PIT Nifty 50 store & validation | `25` hardcoded 1-for-1 replacement events (`2017-03-31 .. 2025-03-28`), `75` seeded constituent spans, [phase3_10_pit_nifty50_dataset.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_10_pit_nifty50_dataset.json) (`73` Yahoo OHLCV symbols, `458..2,120` bars, `dataset_sha256 = 2906803256778ebe`). Covers Nifty 50 only; lacks authoritative primary NSE monthly files, ISIN identity, `NIFTY_NEXT_50`, and `NIFTY100`. |
| [cli.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/cli.py), [server.py](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/dashboard/server.py), [DEVELOPMENT_LOG.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/DEVELOPMENT_LOG.md) | CLI, read-only dashboard, engineering log | Entries 1–18 consistent; read-only endpoints `/api/research/phase37..310`; `UPSTOX_SANDBOX=True`. |

---

## 2. Verification of Phase 3.10 Nifty 50 Claims vs Official NSE Archives

Direct programmatic cross-check against official NSE archives (`nsearchives.nseindia.com` and `archives.nseindia.com`) identified critical nuances missing from Phase 3.10's hardcoded calendar:

1. **Secondary Provenance & Missing Dual-Class Share (`TATAMTRDVR`):**
   - Phase 3.10 forced exact `N = 50` 1-for-1 membership (`25` replacement tuples, `75` spans) synthesized from secondary articles.
   - Official NSE `mcwb_dec16.zip` (`nifty50_mcwb.csv`) reveals **`n = 51` constituents** (`TATAMOTORS` + `TATAMTRDVR` simultaneously present in Dec 2016!). By `mcwb_mar18.zip` / `mcwb_mar19.zip`, `TATAMTRDVR` had exited. Relying on hardcoded 1-for-1 swaps omitted `TATAMTRDVR` and assigned secondary `VERIFIED` certainty without primary document hashes.
2. **Missing Historical Universes:**
   - Zero historical constituent reconstruction exists today for `NIFTY_NEXT_50`, `NIFTY100`, `NIFTY200`, or `NIFTY500`.
   - `mcwb_<mmm><yy>.zip` officially distributes both `nifty50_mcwb.csv` and `niftynext50_mcwb.csv` monthly from `dec16` through `jun25`, enabling **authoritative official NSE reconstruction of `NIFTY50`, `NIFTY_NEXT_50`, and `NIFTY100` (= union)**.
   - Conversely, official `ind_nifty200list.csv` (`13,020` bytes) and `ind_nifty500list.csv` (`32,711` bytes) expose **current snapshots only**; no official public monthly historical archive was found for `NIFTY200` or `NIFTY500`, so reconstructing them historically without paid NSE archive feeds would introduce silent survivorship bias and must remain marked **`UNRESOLVED`**.
3. **Corrupted / Mislabelled NSE Monthly Header Anomaly:**
   - Direct inspection of official `https://nsearchives.nseindia.com/content/indices/mcwb_jan17.zip` revealed its internal CSV header literally reads `"Annexure II- Nifty Next 50 Index : January 2018"` inside the `jan17` filename! Provenance checks must compare requested archive month/year against internal CSV headers and flag mismatches as `CONFLICTING` / `PARTIALLY_VERIFIED`.
4. **Legacy `IndexInclExcl.xls` Archive:**
   - `https://archives.nseindia.com/content/indices/IndexInclExcl.xls` (`820,736` bytes, binary `.xls`) stops updating around July 2020 and lacks `xlrd` parsing in the current `.venv`, making `mcwb_<mmm><yy>.zip` the clean primary NSE constituent timeline across the full `2016-12 .. 2025-06` window.

---

## 3. Security Identity, Symbol Changes, Mergers & Delisting Gaps

1. **Missing Canonical ISIN Identity:** Phase 3.10 keyed stocks solely by current Yahoo tickers (`.NS`), conflating ticker identity with legal corporate identity:
   - Official NSE `symbolchange.csv` (`1,093` rows) documents post-period and historical renames already affecting backtests: `ZOMATO -> ETERNAL` (`09-APR-2025`), `TATAMOTORS -> TMPV` (`24-OCT-2025`, post-cutoff ticker rename of pre-existing company), `LTI -> LTIM` (`05-DEC-2022`) `-> LTM` (`27-FEB-2026`), `IBULHSGFIN -> SAMMAANCAP` (`26-JUL-2024`), `INFRATEL -> INDUSTOWER` (`18-DEC-2020`), `SRTRANSFIN -> SHRIRAMFIN` (`20-DEC-2022`), `CADILAHC -> ZYDUSLIFE` (`07-MAR-2022`), `MOTHERSUMI -> MOTHERSON` (`09-JUN-2022`), `ADANITRANS -> ADANIENSOL` (`24-AUG-2023`).
   - Official NSE `EQUITY_L.csv` (`2,658` active listed series) provides authoritative `(SYMBOL, NAME OF COMPANY, SERIES, DATE OF LISTING, ISIN NUMBER, FACE VALUE)`.
2. **Delisted & Merged Securities (`HDFC.NS`, `LTI`/`MINDTREE`, `GSKCONS`, Distress Exits):**
   - `yfinance` returns HTTP 404 / `possibly delisted` for merged `HDFC.NS`, `LTI.NS`, `MINDTREE.NS`, and old tickers (`TATAMOTORS.NS`, `ZOMATO.NS`).
   - Official NSE Bhavcopy (`sec_bhavdata_full_11072023.csv`) confirms `HDFC` (`EQ` & `W3`) actively traded up to its July 2023 merger (`Close = 2747.35`, `Volume = 8,570,071`, `Deliv% = 70.84%`) — proving Yahoo's absence does **not** imply historical non-existence.

---

## 4. Historical OHLCV, Corporate-Action & Fundamental Data Gaps

1. **Conflated Price Series:** Existing frozen datasets stored only backward `auto_adjust=True` prices (`_bars_to_rows`), discarding raw exchange execution prices, stock-split adjustment ratios, cash dividends, and total-return separation. Live probe confirms `yfinance` `history(auto_adjust=False, actions=True)` cleanly exposes `Open, High, Low, Close, Adj Close, Volume, Dividends, Stock Splits` (e.g., `RELIANCE.NS` splits `2017-09-07` & `2024-10-28`; `YESBANK.NS` `5:1` split `2017-09-21` + dividends).
2. **Exchange Turnover & Delivery Data:** `yfinance` lacks turnover, trade count, and delivery %; official `sec_bhavdata_full_<ddmmyyyy>.csv` (`2019..2025` verified; 2018-01-02 returned `404` under this URL format) provides `OPEN_PRICE, HIGH_PRICE, LOW_PRICE, CLOSE_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER` for cross-provider raw-price verification.
3. **Missing-Data Semantics:** Phase 3.7–3.10 forward-filled <=2-day gaps with `volume=0` and had no taxonomy distinguishing holidays, zero-trade/illiquid days, suspensions, merger delistings, distress delistings, pre-listing dates, and provider gaps.
4. **Fundamental & Earnings Data:** `yfinance` lacks `2018–2024` quarterly history and all filing/announcement timestamps; institutional feeds (CMIE Prowess ~₹2.5L+/yr, LSEG Refinitiv \$30k–\$100k+/yr, Capitaline ₹25k–60k+/yr) vs free BSE/NSE filings archive require formal feasibility evaluation without purchasing paid data.
