# Unified DataHub & Upstox v3 Streaming Specification

**Modules:** [`backend/marketdata/hub.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/hub.py), [`backend/marketdata/upstox_live.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_live.py), [`backend/marketdata/upstox_v3_proto.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/marketdata/upstox_v3_proto.py), [`backend/runtime/data_loop.py`](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/backend/runtime/data_loop.py)

---

## 1. Data Provenance Tiers (`DataTier`)

`LiveMarketDataHub` enforces explicit separation so historical closes or unvalidated marks can never silently masquerade as live broker fills or fresh market prices:

| `DataTier` Value | Purpose |
|---|---|
| `historical_research` | Daily/intraday Yahoo Finance research series (`fetch_historical_ohlcv`) and explicit opt-in stale fallbacks |
| `backtest_snapshot` | Causal historical bar replay slices |
| `live_market` | Validated real-time `upstox_quote_live` or timestamped `yfinance_1m_live` bars |
| `broker_execution` | Authenticated broker order/trade fill prices (separated in execution accounting) |
| `derived_analytics` | Aggregated indicators, breadth, volatility, and sector composite series |

---

## 2. `LiveMarketDataHub` Contracts & Methods

### Core Data Containers
- `ValidatedQuote`: `symbol`, `upstox_token`, `last_price`, `volume`, `timestamp`, `source`, `tier`, `age_seconds`, `is_fresh`, `rejection_reason`.
- `QuoteBatchResult`: `quotes`, `valid_marks` (fresh & `> 0` finite prices only), `quote_timestamps`, `volumes`, `rejected` (`symbol -> reason`), `source`, `fetched_at`.
- `DataSourceHealth`: `provider`, `status` (`HEALTHY | DEGRADED | OUTAGE`), `fresh_ratio`, `stale_count`, `missing_count`, `last_checked`, `last_error`, `details`.
- `MarketObservationBundle`: complete multi-asset snapshot bundling `quote_batch`, `benchmark_candles` (`^NSEI`), `safe_haven_candles` (`GOLDBEES.NS`), `universe_candles`, `sector_index_candles`, `market_open`, and `health`.

### Sector Benchmark Coverage (`NSE_SECTOR_INDICES`)
Maps 10 NSE sector groups to index tickers:
`BANKING` (`^NSEBANK`), `FINANCIAL_SERVICES` (`^CNXFIN`), `IT` (`^CNXIT`), `AUTO` (`^CNXAUTO`), `PHARMA` (`^CNXPHARMA`), `FMCG` (`^CNXFMCG`), `METALS` (`^CNXMETAL`), `ENERGY` (`^CNXENERGY`), `INFRA_CAPITAL_GOODS` (`^CNXINFRA`), `REALTY` (`^CNXREALTY`). If an external index series is sparse or absent, Loop B computes equal-weighted constituent fallbacks deterministically.

### Key Methods on `LiveMarketDataHub`
1. `is_market_open(now=None) -> bool`: Delegates to `backtesting.session.is_trading_day()` (NSE weekend/holiday calendar) and `is_in_session()` (`NSE_SESSION` IST hours).
2. `fetch_quote_batch(symbols, *, max_age_seconds=120.0, enforce_freshness=True, allow_stale_fallback=False, ...)`:
   - Batches Upstox `get_quotes()` in chunks of **50** tokens (falls back to `get_quote()` only if a stub/broker lacks `get_quotes`).
   - Fetches missing symbols via batched `yfinance` `1m` bars while extracting each bar's **true UTC timestamp**.
   - Rejects any non-finite or `<= 0` price (`invalid_or_zero_price:...`) and any quote exceeding `max_age_seconds` (`stale_data:<age>s><max>s`) when `enforce_freshness=True`.
   - Never injects `fallback_closes` unless `allow_stale_fallback=True` is explicitly passed (and tags those explicitly as `DataTier.HISTORICAL_RESEARCH`).
3. `fetch_historical_ohlcv(symbols, *, interval=Interval.ONE_DAY, lookback_days=365, sanitize_splits=True, use_cache=True)`:
   - Pulls historical candles via `YahooHistoricalProvider` (or injected `history_fetcher`), applies causal `sanitize_split_anomalies()`, and caches within TTL (`history_cache_ttl_seconds`, default `300s`).
4. `fetch_live_candles(symbols, *, interval=Interval.FIVE_MINUTE, lookback_days=5)`:
   - Prefers broker `get_intraday_candles` when available; falls back cleanly per missing symbol to historical OHLCV.
5. `fetch_market_observation(...) -> MarketObservationBundle`:
   - Combines `fetch_historical_ohlcv()` + `fetch_quote_batch()` across universe, benchmark, safe haven, and sector indices.
   - Health scoring thresholds:
     - `OUTAGE`: `(fresh_ratio <= 0.0 and not hist_ok)` or `(enforce_freshness and fresh_ratio == 0.0)`
     - `DEGRADED`: `fresh_ratio < 0.80` or `not hist_ok`
     - `HEALTHY`: `fresh_ratio >= 0.80` and benchmark history present

---

## 3. Upstox WebSocket v3 & Pure-Python Protobuf Codec

### Wire Codec (`backend/marketdata/upstox_v3_proto.py`)
Implements decoding & test-roundtrip encoding matching Upstox `MarketDataFeedV3.proto` using only `struct` + memoryview varints/zig-zag helpers (no `protoc` compiler or generated runtime needed):
- `FeedResponse`: `type=1 (varint)`, `feeds=2 (map<string, Feed>)`, `currentTs=3 (int64 ms)`
- `Feed`: `ltpc=1`, `fullFeed=2`, `requestMode=4`
- `LTPC`: `ltp=1 (double)`, `ltt=2 (int64 ms)`, `ltq=3 (int64)`, `cp=4 (double)`, `ctsVwap=5 (double)`
- `FullFeed`: `marketFF=1`, `indexFF=2`, `vtt=4 (int64)`
- `MarketFullFeed`: `ltpc=1`, `marketOHLC=4`, `atp=5 (double)`
- `IndexFullFeed`: `ltpc=1`, `marketOHLC=2`
- `MarketOHLC`: `ohlc=1 (repeated OHLC)`
- `OHLC`: `interval=1 (str)`, `open=2`, `high=3`, `low=4`, `close=5`, `vol=6`, `ts=7`

Exposed symbols: `decode_feed_response(payload: bytes) -> DecodedFeedResponse`, `encode_feed_response(...) -> bytes`, `DecodedFeedResponse`, `DecodedFeedTick`, `DecodedOHLC`, `ProtobufDecodeError`.

### Streaming Connector (`UpstoxV3WebSocketConnector` & `UpstoxLiveProvider`)
- Calls `GET https://api.upstox.com/v3/feed/market-data-feed/authorize` using authenticated token from `TokenStore` to obtain a **fresh single-use `wss://...` URL on every connect/reconnect** (never reuses expired WS URLs).
- Sends subscription JSON (`guid`, `method="sub"`, `data={"mode": mode, "instrumentKeys": tokens}`).
- Emits health telemetry events (`feed_authorized`, `feed_subscribed`, `feed_decode_error`, `feed_disconnected`, `feed_reconnected`).
- `UpstoxLiveProvider.stream()` reconnects cleanly with exponential backoff (`initial_backoff_seconds` doubling up to `_MAX_BACKOFF_SECONDS = 30.0`) and drops invalid/non-positive ticks in `_decode()` while preserving broker tick timestamps.

---

## 4. Loop A (`DataAcquisitionLoop`)

`backend/runtime/data_loop.py` executes `poll_once()` inside `asyncio.to_thread()`, stores `DataSourceHealth` via `store.upsert_data_source_health()`, emits `DATA_SOURCE_DEGRADED` / `DATA_SOURCE_RECOVERED` on status transitions, and publishes `MARKET_SNAPSHOT_READY` with the validated `MarketObservationBundle`. When configured with a `LiveDataProvider` and `ws_tokens`, runs a concurrent `_run_ws_stream()` feeding ticks into `CandleAggregator.add_tick(tick)` to emit `MARKET_CANDLE_CLOSED` and `MARKET_TICK_RECEIVED`.
