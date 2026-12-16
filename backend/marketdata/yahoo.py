"""Historical data provider backed by Yahoo Finance (via yfinance).

Free, no API key, good enough for backtesting and development. Indian equities
use the ``.NS`` (NSE) suffix, e.g. ``RELIANCE.NS``. Note: Yahoo limits
intraday history (1m ~ last 7 days, 5m ~ last 60 days), which is fine for
iterative development; deeper history can later come from Upstox.
"""

from __future__ import annotations

from datetime import datetime

from backend.marketdata.models import Candle, Interval

_INTERVAL_MAP = {
    Interval.ONE_MINUTE: "1m",
    Interval.FIVE_MINUTE: "5m",
    Interval.FIFTEEN_MINUTE: "15m",
    Interval.ONE_DAY: "1d",
}


def sanitize_split_anomalies(
    candles: list[Candle],
    *,
    min_ratio: float = 0.15,
    max_ratio: float = 6.0,
) -> tuple[list[Candle], int]:
    """Causally repair isolated corporate-action split glitches (e.g., 10x/100x bars).

    Scans chronologically. When a bar's close jumps or drops outside
    ``[min_ratio, max_ratio]`` relative to the previous valid close (such as
    Yahoo Finance's unadjusted 100:1 ``GOLDBEES.NS`` split bars on 2019-12-19),
    replaces that bar's OHLC with ``prev_valid_close`` so no artificial gain or
    crash enters indicator state or portfolio equity.
    """
    if len(candles) <= 1:
        return list(candles), 0

    cleaned: list[Candle] = [candles[0]]
    prev_close = candles[0].close
    anomalies = 0

    for c in candles[1:]:
        if prev_close > 0 and c.close > 0:
            ratio = c.close / prev_close
            if ratio < min_ratio or ratio > max_ratio:
                cleaned.append(
                    Candle(
                        instrument_token=c.instrument_token,
                        interval=c.interval,
                        open=prev_close,
                        high=prev_close,
                        low=prev_close,
                        close=prev_close,
                        volume=c.volume,
                        start_time=c.start_time,
                    )
                )
                anomalies += 1
                continue
        cleaned.append(c)
        if c.close > 0:
            prev_close = c.close

    return cleaned, anomalies


class YahooHistoricalProvider:
    """Implements HistoricalDataProvider using yfinance."""

    def __init__(self, *, auto_adjust: bool = False) -> None:
        self._auto_adjust = auto_adjust

    def get_candles(
        self,
        symbol: str,
        interval: Interval,
        start: datetime,
        end: datetime,
        *,
        auto_adjust: bool | None = None,
    ) -> list[Candle]:
        import yfinance as yf  # imported lazily so tests need not install it

        eff_adjust = self._auto_adjust if auto_adjust is None else auto_adjust
        frame = yf.download(
            tickers=symbol,
            interval=_INTERVAL_MAP[interval],
            start=start,
            end=end,
            progress=False,
            auto_adjust=eff_adjust,
        )
        if frame is None or frame.empty:
            return []
        return self._frame_to_candles(symbol, interval, frame)

    @staticmethod
    def _frame_to_candles(symbol: str, interval: Interval, frame: object) -> list[Candle]:
        candles: list[Candle] = []
        # frame is a pandas DataFrame; iterate rows without a hard import.
        for ts, row in frame.iterrows():  # type: ignore[attr-defined]
            candles.append(
                Candle(
                    instrument_token=symbol,
                    interval=interval,
                    open=float(_col(row, "Open")),
                    high=float(_col(row, "High")),
                    low=float(_col(row, "Low")),
                    close=float(_col(row, "Close")),
                    volume=int(_col(row, "Volume")),
                    start_time=ts.to_pydatetime(),
                )
            )
        return candles


def _col(row: object, name: str) -> float:
    """Fetch a column value from a pandas row, handling MultiIndex columns."""
    value = row[name]  # type: ignore[index]
    # For single-ticker downloads with MultiIndex columns, value may be a Series.
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(value.iloc[0])
