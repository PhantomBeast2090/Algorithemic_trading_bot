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


class YahooHistoricalProvider:
    """Implements HistoricalDataProvider using yfinance."""

    def get_candles(
        self,
        symbol: str,
        interval: Interval,
        start: datetime,
        end: datetime,
    ) -> list[Candle]:
        import yfinance as yf  # imported lazily so tests need not install it

        frame = yf.download(
            tickers=symbol,
            interval=_INTERVAL_MAP[interval],
            start=start,
            end=end,
            progress=False,
            auto_adjust=False,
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
