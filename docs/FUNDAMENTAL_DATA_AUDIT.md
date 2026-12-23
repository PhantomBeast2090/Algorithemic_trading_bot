# Phase 3.9 — Fundamental & Earnings Data Availability Audit (`N09`, `N10`)

**Audit Date:** 2026-12-18 (IST)  
**Machine-Readable Audit Block:** [`fundamental_data_audit`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_9_non_momentum.json)  
**Impacted Hypotheses:** `N09_FUNDAMENTAL_QUALITY_ROA_ROE`, `N10_EARNINGS_SURPRISE_PEAD`  
**Formal Research Classification:** **`REQUIRES_MORE_DATA`** (zero fabrication / zero backward extrapolation)

---

## 1. Objective

Academically, cross-sectional profitability/quality (Novy-Marx 2013; Asness et al. 2019 `QMJ`) and Post-Earnings Announcement Drift (`PEAD` / `SUE`, Ball & Brown 1968; Bernard & Thomas 1989) are the premier alpha families orthogonal to trailing price momentum. Before writing backtest code for `N09` and `N10`, we audited actual historical data availability on our current data infrastructure (`yfinance` + frozen OHLCV store) across representative Nifty 50 names (`RELIANCE.NS`, `TCS.NS`, `HDFCBANK.NS`).

---

## 2. Live Inspection Results (`yfinance`)

Direct live inspection executed against Yahoo Finance endpoints in `.venv/bin/python`:

| Ticker | `quarterly_income_stmt` Dates Returned | `quarterly_balance_sheet` Dates Returned | `earnings_dates` Result | `2018–2024` Research History? |
|---|---|---|---|---|
| `RELIANCE.NS` | 5 quarters: `2026-09-30`, `2026-06-30`, `2026-03-31`, `2025-12-31`, `2025-06-30` | 4 quarters: `2026-09-30`, `2026-03-31`, `2025-09-30`, `2025-03-31` | `ImportError` (`lxml` not installed) | **NO (0 quarters)** |
| `TCS.NS` | 5 quarters: `2026-09-30`, `2026-06-30`, `2026-03-31`, `2025-12-31`, `2025-06-30` | 6 quarters: `2026-09-30`, `2026-06-30`, `2026-03-31`, `2025-12-31`, `2025-06-30`, `2025-03-31` | `ImportError` (`lxml` not installed) | **NO (0 quarters)** |
| `HDFCBANK.NS` | 2 quarters: `2025-06-30`, `2025-03-31` | 4 quarters: `2026-03-31`, `2025-09-30`, `2025-06-30`, `2025-03-31` | `ImportError` (`lxml` not installed) | **NO (0 quarters)** |

### Additional Point-in-Time Hazards Identified
1. **Zero `TRAIN` (`2018–2022`) or Early/Mid `VALIDATION` (`2022–2024`) Coverage:** Yahoo Finance truncates quarterly statements to only the trailing 2–6 quarters (`2025-03` onward). Using 2025–2026 fundamentals to score `2018–2025` trades would inject severe future look-ahead bias.
2. **No As-Reported Filing Timestamps:** Even if historical fiscal period-end dates (`2025-03-31`) were present, Yahoo Finance does not provide exact SEBI/NSE corporate filing publication timestamps (typically 30–60 days after quarter close) nor distinguish restated figures from initial as-reported filings.
3. **Missing NSE Consensus / Surprise Series (`N10`):** Standardised Unexpected Earnings (`SUE`) requires both historical quarterly actual diluted EPS and consensus analyst forecasts or seasonal random-walk EPS series with exact NSE announcement timestamps across 76+ constituents; neither exists in the frozen store or `yfinance` without an external institutional/fundamental feed.
4. **Companion Index Constituent Gap (`N02` Audit Finding):** The frozen dataset also lacks historical Nifty 50 / Nifty Next 50 index constituent membership dates (`2017–2025`), creating survivorship bias when testing size/illiquidity factors across current survivors.

---

## 3. Formal Data Acquisition Requirements Before Testing `N09`, `N10`, or `N02` Expansion

| Hypothesis | Required Historical Schema (`2016–2025+`) | Candidate Institutional / NSE Sources | Integrity Gate |
|---|---|---|---|
| `N09_FUNDAMENTAL_QUALITY_ROA_ROE` | Quarterly P&L & Balance Sheet (Net Income, Operating Profit, Total Assets, Equity, Debt) **+ exact `filing_timestamp_ist`** | CMIE Prowess / Screener.in archive / NSE XBRL corporate filings / Tijori | Strict causal lag: feature available only at `t >= filing_timestamp + 1d`; zero restatement leakage |
| `N10_EARNINGS_SURPRISE_PEAD` | Historical quarterly EPS actuals, consensus estimates (or 4Q seasonal lag), **+ NSE `board_meeting_result_ts`** | Refinitiv / Bloomberg / Trendlyne / NSE Corporate Announcements API | Compare signal on `open[t+1]` *after* result announcement |
| `N02_AMIHUD_ILLIQUIDITY` (extension) | Point-in-time historical constituent lists for Nifty 50 & Nifty Next 50 + delisted equities | NSE Indices Historical Constituent Changes / CMIE | Eliminates ex-post Next-50 survivorship spike (`TRAIN +0.1220 -> VAL +0.0119`) |

---

## 4. Registry Status

Under Engineering Rule 3 (*No fabricated performance*) and Rule 4 (*No data leakage*), `N09_FUNDAMENTAL_QUALITY_ROA_ROE` and `N10_EARNINGS_SURPRISE_PEAD` remain formally logged as **`REQUIRES_MORE_DATA`** in [phase3_9_non_momentum.json](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/.reports/phase3_9_non_momentum.json) and will not be evaluated until historical point-in-time NSE filings are ingested.
