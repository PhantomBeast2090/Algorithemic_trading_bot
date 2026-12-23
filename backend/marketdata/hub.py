"""Unified market-data hub interface with batched quotes and strict freshness validation.

Separates explicit data provenance tiers (``HISTORICAL_RESEARCH``, ``BACKTEST_SNAPSHOT``,
``LIVE_MARKET``, ``BROKER_EXECUTION``, ``DERIVED_ANALYTICS``), batches Upstox LTP
requests via ``get_quotes()``, validates timestamps & prices strictly before marking
any quote executable, and enforces official NSE trading-day / holiday boundaries.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from backend.marketdata.models import Candle, Interval
from backend.marketdata.yahoo import YahooHistoricalProvider, sanitize_split_anomalies
from backtesting.session import IST, NSE_SESSION, is_in_session, is_trading_day
from broker.base import Broker
from broker.errors import BrokerError
from strategies.portfolio.base import (
    DEFAULT_BENCHMARK,
    DEFAULT_SAFE_HAVEN,
    resolve_upstox_token,
)

NSE_SECTOR_INDICES: dict[str, str] = {
    "BANKING": "^NSEBANK",
    "FINANCIAL_SERVICES": "^CNXFIN",
    "IT": "^CNXIT",
    "AUTO": "^CNXAUTO",
    "PHARMA": "^CNXPHARMA",
    "FMCG": "^CNXFMCG",
    "METALS": "^CNXMETAL",
    "ENERGY": "^CNXENERGY",
    "INFRA_CAPITAL_GOODS": "^CNXINFRA",
    "REALTY": "^CNXREALTY",
}


class DataTier(StrEnum):
    """Explicit separation between research, live market, and broker fill data."""

    HISTORICAL_RESEARCH = "historical_research"
    BACKTEST_SNAPSHOT = "backtest_snapshot"
    LIVE_MARKET = "live_market"
    BROKER_EXECUTION = "broker_execution"
    DERIVED_ANALYTICS = "derived_analytics"


@dataclass(slots=True, frozen=True)
class ValidatedQuote:
    """Market quote annotated with provenance, freshness age, and validation verdict."""

    symbol: str
    upstox_token: str | None
    last_price: float
    volume: int
    timestamp: datetime
    source: str
    tier: DataTier
    age_seconds: float
    is_fresh: bool
    rejection_reason: str = ""


@dataclass(slots=True, frozen=True)
class QuoteBatchResult:
    """Outcome of a batched market quote fetch separating valid vs. rejected symbols."""

    quotes: dict[str, ValidatedQuote]
    valid_marks: dict[str, float]
    quote_timestamps: dict[str, datetime]
    volumes: dict[str, int]
    rejected: dict[str, str]
    source: str
    fetched_at: datetime


@dataclass(slots=True, frozen=True)
class DataSourceHealth:
    """Operational quality status for a market-data acquisition pass."""

    provider: str
    status: str  # HEALTHY | DEGRADED | OUTAGE
    fresh_ratio: float
    stale_count: int
    missing_count: int
    last_checked: datetime
    last_error: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class MarketObservationBundle:
    """Unified multi-asset observation passed from Loop A (DataHub) to Loop B."""

    timestamp: datetime
    market_open: bool
    quote_batch: QuoteBatchResult
    benchmark_symbol: str
    benchmark_candles: list[Candle]
    benchmark_live_price: float | None
    safe_haven_symbol: str | None
    safe_haven_candles: list[Candle]
    safe_haven_live_price: float | None
    universe_candles: dict[str, list[Candle]]
    sector_index_candles: dict[str, list[Candle]]
    health: DataSourceHealth


@runtime_checkable
class MarketDataHub(Protocol):
    """Phase 2+ interface boundary for unified market-data acquisition."""

    def fetch_quote_batch(
        self,
        symbols: list[str],
        *,
        max_age_seconds: float = 120.0,
        enforce_freshness: bool = True,
        allow_stale_fallback: bool = False,
        fallback_closes: dict[str, float] | None = None,
        fallback_timestamp: datetime | None = None,
    ) -> QuoteBatchResult:
        """Return validated executable quotes for ``symbols``."""
        ...

    def is_market_open(self, now: datetime | None = None) -> bool:
        """Return True if ``now`` falls inside an active NSE trading session."""
        ...


YFinanceDownloader = Callable[[list[str]], Any]
HistoryFetcher = Callable[[list[str], Interval, int], dict[str, list[Candle]]]


def _as_utc(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _extract_last_bar(
    close_series: Any, vol_series: Any | None
) -> tuple[float, int, datetime] | None:
    ser = close_series.dropna()
    if ser.empty:
        return None
    px = float(ser.iloc[-1])
    if not math.isfinite(px) or px <= 0:
        return None
    idx_ts = ser.index[-1]
    dt_obj = idx_ts.to_pydatetime() if hasattr(idx_ts, "to_pydatetime") else idx_ts
    if not isinstance(dt_obj, datetime):
        return None
    dt_utc = (
        dt_obj.replace(tzinfo=IST).astimezone(UTC)
        if dt_obj.tzinfo is None
        else dt_obj.astimezone(UTC)
    )
    vol = 0
    if vol_series is not None:
        v_ser = vol_series.dropna()
        if not v_ser.empty:
            raw_v = float(v_ser.iloc[-1])
            if math.isfinite(raw_v) and raw_v >= 0:
                vol = int(raw_v)
    return px, vol, dt_utc


class LiveMarketDataHub:
    """Production ``MarketDataHub`` preferring batched Upstox quotes with strict checks."""

    def __init__(
        self,
        *,
        broker: Broker | None = None,
        chunk_size: int = 50,
        yfinance_downloader: YFinanceDownloader | None = None,
        history_fetcher: HistoryFetcher | None = None,
        history_cache_ttl_seconds: float = 300.0,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._broker = broker
        self._chunk_size = max(1, int(chunk_size))
        self._yf_downloader = yfinance_downloader
        self._history_fetcher = history_fetcher
        self._history_cache_ttl = max(0.0, float(history_cache_ttl_seconds))
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._hist_provider = YahooHistoricalProvider(auto_adjust=True)
        self._hist_cache: dict[
            tuple[tuple[str, ...], str, int], tuple[float, dict[str, list[Candle]]]
        ] = {}

    def is_market_open(self, now: datetime | None = None) -> bool:
        ref = _as_utc(now or self._now_fn())
        return is_in_session(ref, NSE_SESSION, is_daily=False)

    def is_trading_day_ist(self, now: datetime | None = None) -> bool:
        ref = _as_utc(now or self._now_fn()).astimezone(IST).date()
        return is_trading_day(ref, NSE_SESSION)

    def _fetch_upstox_batch(
        self, symbols: list[str]
    ) -> tuple[dict[str, tuple[float, int, datetime]], bool]:
        if self._broker is None or not symbols:
            return {}, False

        token_to_sym: dict[str, str] = {}
        tokens: list[str] = []
        for sym in symbols:
            tok = resolve_upstox_token(sym)
            if tok:
                token_to_sym[tok] = sym
                tokens.append(tok)
        if not tokens:
            return {}, False

        raw_results: dict[str, tuple[float, int, datetime]] = {}
        upstox_ok = True
        has_batched = hasattr(self._broker, "get_quotes") and callable(self._broker.get_quotes)

        if has_batched:
            for start in range(0, len(tokens), self._chunk_size):
                chunk = tokens[start : start + self._chunk_size]
                try:
                    quotes = self._broker.get_quotes(chunk)
                except BrokerError:
                    upstox_ok = False
                    break
                for q in quotes:
                    mapped_sym = token_to_sym.get(q.instrument_token)
                    if mapped_sym is not None:
                        raw_results[mapped_sym] = (
                            float(q.last_price),
                            max(0, int(q.volume)),
                            _as_utc(q.timestamp),
                        )
        else:
            for sym in symbols:
                tok = resolve_upstox_token(sym)
                if not tok:
                    continue
                try:
                    q = self._broker.get_quote(tok)
                    raw_results[sym] = (
                        float(q.last_price),
                        max(0, int(q.volume)),
                        _as_utc(q.timestamp),
                    )
                except BrokerError:
                    upstox_ok = False
                    break

        return raw_results, upstox_ok and len(raw_results) > 0

    def _fetch_yfinance_batch(
        self, symbols: list[str]
    ) -> dict[str, tuple[float, int, datetime]]:
        if not symbols:
            return {}
        out: dict[str, tuple[float, int, datetime]] = {}

        if self._yf_downloader is not None:
            raw_obj = self._yf_downloader(symbols)
            if isinstance(raw_obj, dict):
                for sym, tup in raw_obj.items():
                    if isinstance(tup, tuple) and len(tup) >= 3:
                        px, vol, ts = tup[0], tup[1], tup[2]
                        if isinstance(ts, datetime):
                            out[str(sym)] = (float(px), int(vol), _as_utc(ts))
                return out
            frame = raw_obj
        else:
            try:
                import yfinance as yf

                frame = yf.download(
                    tickers=symbols,
                    period="1d",
                    interval=Interval.ONE_MINUTE.value,
                    progress=False,
                    auto_adjust=True,
                )
            except Exception:  # noqa: BLE001 - network fallback best-effort
                return {}

        if frame is None or getattr(frame, "empty", True):
            return out

        close_obj = frame["Close"]
        vol_obj = frame.get("Volume", None)
        if hasattr(close_obj, "columns"):
            for sym in symbols:
                if sym in close_obj.columns:
                    v_col = (
                        vol_obj[sym]
                        if vol_obj is not None and hasattr(vol_obj, "columns") and sym in vol_obj
                        else None
                    )
                    parsed = _extract_last_bar(close_obj[sym], v_col)
                    if parsed is not None:
                        out[sym] = parsed
        elif len(symbols) == 1:
            parsed = _extract_last_bar(close_obj, vol_obj)
            if parsed is not None:
                out[symbols[0]] = parsed
        return out

    def fetch_quote_batch(
        self,
        symbols: list[str],
        *,
        max_age_seconds: float = 120.0,
        enforce_freshness: bool = True,
        allow_stale_fallback: bool = False,
        fallback_closes: dict[str, float] | None = None,
        fallback_timestamp: datetime | None = None,
    ) -> QuoteBatchResult:
        """Fetch and validate live quotes; never silently treat stale/zero prices as valid."""
        unique_syms = list(dict.fromkeys(symbols))
        now_utc = _as_utc(self._now_fn())
        quotes: dict[str, ValidatedQuote] = {}
        valid_marks: dict[str, float] = {}
        quote_timestamps: dict[str, datetime] = {}
        volumes: dict[str, int] = {}
        rejected: dict[str, str] = {}

        if not unique_syms:
            return QuoteBatchResult(
                quotes=quotes,
                valid_marks=valid_marks,
                quote_timestamps=quote_timestamps,
                volumes=volumes,
                rejected=rejected,
                source="cash_only",
                fetched_at=now_utc,
            )

        upx_raw, upx_ok = self._fetch_upstox_batch(unique_syms)
        missing_after_upx = [s for s in unique_syms if s not in upx_raw]
        yf_raw = self._fetch_yfinance_batch(missing_after_upx) if missing_after_upx else {}

        source_parts: list[str] = []
        if upx_ok and upx_raw:
            source_parts.append("upstox_quote_live")
        if yf_raw:
            source_parts.append("yfinance_1m_live")

        def _register(
            sym: str, px: float, vol: int, ts: datetime, src: str, tier: DataTier
        ) -> None:
            tok = resolve_upstox_token(sym)
            if not math.isfinite(px) or px <= 0:
                reason = f"invalid_or_zero_price:{px}"
                rejected[sym] = reason
                quotes[sym] = ValidatedQuote(
                    symbol=sym,
                    upstox_token=tok,
                    last_price=0.0,
                    volume=max(0, vol),
                    timestamp=ts,
                    source=src,
                    tier=tier,
                    age_seconds=max(0.0, (now_utc - ts).total_seconds()),
                    is_fresh=False,
                    rejection_reason=reason,
                )
                return

            age_sec = (now_utc - ts).total_seconds()
            is_fresh = not (
                enforce_freshness and max_age_seconds > 0 and age_sec > max_age_seconds
            )
            reason = "" if is_fresh else f"stale_data:{age_sec:.1f}s>{max_age_seconds:.1f}s"
            quotes[sym] = ValidatedQuote(
                symbol=sym,
                upstox_token=tok,
                last_price=px,
                volume=max(0, vol),
                timestamp=ts,
                source=src,
                tier=tier,
                age_seconds=max(0.0, age_sec),
                is_fresh=is_fresh,
                rejection_reason=reason,
            )
            if is_fresh:
                valid_marks[sym] = px
                quote_timestamps[sym] = ts
                volumes[sym] = max(0, vol)
            else:
                rejected[sym] = reason

        for sym in unique_syms:
            if sym in upx_raw:
                px, vol, ts = upx_raw[sym]
                _register(sym, px, vol, ts, "upstox_quote_live", DataTier.LIVE_MARKET)
                continue
            if sym in yf_raw:
                px, vol, ts = yf_raw[sym]
                _register(sym, px, vol, ts, "yfinance_1m_live", DataTier.LIVE_MARKET)
                continue

            if allow_stale_fallback and fallback_closes and sym in fallback_closes:
                fb_px = float(fallback_closes[sym])
                fb_ts = _as_utc(fallback_timestamp) if fallback_timestamp else now_utc
                if math.isfinite(fb_px) and fb_px > 0:
                    _register(
                        sym,
                        fb_px,
                        0,
                        fb_ts,
                        "explicit_fallback_close",
                        DataTier.HISTORICAL_RESEARCH,
                    )
                    if "explicit_fallback_close" not in source_parts:
                        source_parts.append("explicit_fallback_close")
                    continue

            rejected[sym] = "missing_live_quote"

        source = "+".join(source_parts) if source_parts else "unavailable"
        return QuoteBatchResult(
            quotes=quotes,
            valid_marks=valid_marks,
            quote_timestamps=quote_timestamps,
            volumes=volumes,
            rejected=rejected,
            source=source,
            fetched_at=now_utc,
        )

    def fetch_historical_ohlcv(
        self,
        symbols: list[str],
        *,
        interval: Interval = Interval.ONE_DAY,
        lookback_days: int = 365,
        sanitize_splits: bool = True,
        use_cache: bool = True,
    ) -> dict[str, list[Candle]]:
        """Fetch historical OHLCV candles with causal corporate-action split hygiene."""
        unique_syms = list(dict.fromkeys(s for s in symbols if s))
        if not unique_syms:
            return {}

        cache_key = (tuple(unique_syms), interval.value, int(lookback_days))
        now_mono = time.monotonic()
        if use_cache and self._history_cache_ttl > 0 and cache_key in self._hist_cache:
            ts_cached, cached = self._hist_cache[cache_key]
            if (now_mono - ts_cached) < self._history_cache_ttl:
                return {k: list(v) for k, v in cached.items()}

        if self._history_fetcher is not None:
            raw_map = self._history_fetcher(unique_syms, interval, lookback_days)
        else:
            end = _as_utc(self._now_fn())
            start = end - timedelta(days=max(7, int(lookback_days)))
            raw_map = {}
            for sym in unique_syms:
                try:
                    raw_map[sym] = self._hist_provider.get_candles(sym, interval, start, end)
                except Exception:  # noqa: BLE001 - tolerate missing Yahoo sector symbols cleanly
                    raw_map[sym] = []

        cleaned_map: dict[str, list[Candle]] = {}
        for sym in unique_syms:
            bars = list(raw_map.get(sym, []))
            if sanitize_splits and len(bars) > 1:
                bars, _ = sanitize_split_anomalies(bars)
            cleaned_map[sym] = bars

        if use_cache and self._history_cache_ttl > 0:
            self._hist_cache[cache_key] = (
                time.monotonic(),
                {k: list(v) for k, v in cleaned_map.items()},
            )
        return cleaned_map

    def fetch_live_candles(
        self,
        symbols: list[str],
        *,
        interval: Interval = Interval.FIVE_MINUTE,
        lookback_days: int = 5,
    ) -> dict[str, list[Candle]]:
        """Fetch latest intraday candles (Upstox v3 intraday preferred, Yahoo fallback)."""
        unique_syms = list(dict.fromkeys(s for s in symbols if s))
        out: dict[str, list[Candle]] = {}
        missing: list[str] = []

        intraday_fn = (
            getattr(self._broker, "get_intraday_candles", None)
            if self._broker is not None
            else None
        )
        if callable(intraday_fn):
            for sym in unique_syms:
                tok = resolve_upstox_token(sym)
                if not tok:
                    missing.append(sym)
                    continue
                try:
                    bars = intraday_fn(tok, interval)
                except BrokerError:
                    missing.append(sym)
                    continue
                if isinstance(bars, list) and bars:
                    out[sym] = bars
                else:
                    missing.append(sym)
        else:
            missing = unique_syms

        if missing:
            fb = self.fetch_historical_ohlcv(
                missing,
                interval=interval,
                lookback_days=lookback_days,
                sanitize_splits=True,
                use_cache=False,
            )
            out.update(fb)
        return out

    def fetch_market_observation(
        self,
        universe_symbols: list[str],
        *,
        benchmark_symbol: str = DEFAULT_BENCHMARK,
        safe_haven_symbol: str | None = DEFAULT_SAFE_HAVEN,
        sector_indices: Mapping[str, str] | None = None,
        lookback_days: int = 365,
        max_quote_age_seconds: float = 120.0,
        enforce_freshness: bool = True,
    ) -> MarketObservationBundle:
        """Assemble a complete multi-asset observation bundle with quality & health scoring."""
        now_utc = _as_utc(self._now_fn())
        sector_map = (
            dict(sector_indices) if sector_indices is not None else dict(NSE_SECTOR_INDICES)
        )

        hist_targets = list(universe_symbols)
        if benchmark_symbol and benchmark_symbol not in hist_targets:
            hist_targets.append(benchmark_symbol)
        if safe_haven_symbol and safe_haven_symbol not in hist_targets:
            hist_targets.append(safe_haven_symbol)
        for idx_sym in sector_map.values():
            if idx_sym not in hist_targets:
                hist_targets.append(idx_sym)

        all_hist = self.fetch_historical_ohlcv(
            hist_targets,
            interval=Interval.ONE_DAY,
            lookback_days=lookback_days,
            sanitize_splits=True,
            use_cache=True,
        )

        quote_targets = list(universe_symbols)
        if benchmark_symbol and benchmark_symbol not in quote_targets:
            quote_targets.append(benchmark_symbol)
        if safe_haven_symbol and safe_haven_symbol not in quote_targets:
            quote_targets.append(safe_haven_symbol)

        quote_batch = self.fetch_quote_batch(
            quote_targets,
            max_age_seconds=max_quote_age_seconds,
            enforce_freshness=enforce_freshness,
            allow_stale_fallback=False,
        )

        total_q = max(1, len(quote_targets))
        fresh_ratio = len(quote_batch.valid_marks) / total_q
        stale_count = sum(
            1 for r in quote_batch.rejected.values() if r.startswith("stale_data")
        )
        missing_count = len(quote_batch.rejected) - stale_count

        hist_ok = len(all_hist.get(benchmark_symbol, [])) > 0
        if (fresh_ratio <= 0.0 and not hist_ok) or (enforce_freshness and fresh_ratio == 0.0):
            health_status = "OUTAGE"
        elif fresh_ratio < 0.80 or not hist_ok:
            health_status = "DEGRADED"
        else:
            health_status = "HEALTHY"

        health = DataSourceHealth(
            provider=quote_batch.source,
            status=health_status,
            fresh_ratio=round(fresh_ratio, 4),
            stale_count=stale_count,
            missing_count=missing_count,
            last_checked=now_utc,
            last_error=(
                f"{len(quote_batch.rejected)} rejected quotes"
                if quote_batch.rejected
                else ""
            ),
            details={
                "universe_count": len(universe_symbols),
                "fresh_quotes": len(quote_batch.valid_marks),
                "benchmark_bars": len(all_hist.get(benchmark_symbol, [])),
            },
        )

        univ_candles = {s: all_hist.get(s, []) for s in universe_symbols}
        sec_candles = {
            sector: all_hist.get(idx_sym, [])
            for sector, idx_sym in sector_map.items()
            if all_hist.get(idx_sym)
        }
        return MarketObservationBundle(
            timestamp=now_utc,
            market_open=self.is_market_open(now_utc),
            quote_batch=quote_batch,
            benchmark_symbol=benchmark_symbol,
            benchmark_candles=all_hist.get(benchmark_symbol, []),
            benchmark_live_price=quote_batch.valid_marks.get(benchmark_symbol),
            safe_haven_symbol=safe_haven_symbol,
            safe_haven_candles=(
                all_hist.get(safe_haven_symbol, []) if safe_haven_symbol else []
            ),
            safe_haven_live_price=(
                quote_batch.valid_marks.get(safe_haven_symbol)
                if safe_haven_symbol
                else None
            ),
            universe_candles=univ_candles,
            sector_index_candles=sec_candles,
            health=health,
        )
