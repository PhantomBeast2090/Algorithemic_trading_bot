# Market Data Provider Comparison

We evaluated common providers for Indian intraday trading. The goal: a free,
reliable **historical** source for backtesting/development, and a low-latency
**live** source for paper trading. Ratings are qualitative and reflect retail
API access as of project start; verify current limits/pricing before relying on
any provider.

| Provider | Live latency | Reliability | API limits (free) | Historical intraday | Cost | India (NSE) |
|----------|--------------|-------------|--------------------|---------------------|------|-------------|
| **Upstox** | Low (WebSocket) | High | Generous for account holders | Intraday + daily | Free w/ account | Native |
| **Yahoo Finance** (`yfinance`) | Delayed | Medium | Unofficial, rate-limited | 1m ~7d, 5m ~60d, daily deep | Free | Via `.NS` |
| NSE (official site) | Delayed | Low (scraping, blocks) | Fragile | Limited | Free | Native |
| Alpha Vantage | Delayed | Medium | 5 req/min, 500/day | Intraday (US-centric) | Free/paid | Weak |
| Twelve Data | Delayed | Medium-High | 8 req/min free | Intraday | Free/paid | Partial |
| Polygon.io | Low | High | Limited free | Deep (US-centric) | Paid | Weak |
| Finnhub | Delayed | Medium | 60 req/min free | Intraday | Free/paid | Weak |
| Tiingo | Delayed | Medium-High | Limited free | Daily strong, intraday paid | Free/paid | Weak |

## Decision

- **Historical (backtesting/dev):** **Yahoo Finance** via `yfinance`. Free, no
  key, and `.NS` symbols cover NSE equities. Intraday history is short but
  sufficient for iterating on strategies. Deeper history can later be pulled
  from Upstox once authenticated.
- **Live (paper trading):** **Upstox WebSocket** feed. Native NSE coverage,
  low latency, and it pairs naturally with the Upstox sandbox we use for order
  placement.

Most non-Indian providers (Polygon, Tiingo, Alpha Vantage, Finnhub) have weak
or no NSE intraday coverage on free tiers, so they are not used in Phase 1.

## Notes on quality & handling

- Yahoo intraday timestamps are exchange-local; we normalize when building
  candles. Gaps/holidays produce empty ranges (handled: empty list returned).
- The live provider reconnects with exponential backoff and skips malformed
  messages, so a dropped tick or brief disconnect does not crash the engine.
