# Dashboard

The active read-only real-time web dashboard lives in [`backend/dashboard/`](../backend/dashboard/server.py) and is launched via:

```bash
upshot dashboard --host 127.0.0.1 --port 8050
```

It serves live portfolio equity, net MTM P&L, real-time "If-Sold-Now" CNC liquidation P&L, intraday equity curves, order journal, live logs, and interactive `1m`/`5m`/`15m`/`1D` OHLCV candlestick charts.
