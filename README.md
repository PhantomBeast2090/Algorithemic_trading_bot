# Upshot Trade

AI-assisted **intraday paper-trading platform** built on the **Upstox Sandbox API**.
Starts with a disciplined rule-based bot, then adds an ML research pipeline and a
premium web dashboard.

> Paper trading only. Initial virtual capital: **₹10,000**. No real money, no guaranteed returns.
> The goal is risk-adjusted, consistent, disciplined execution.

## Status

Phases 1–3 are implemented and verified:
- **Phase 1 — Quantitative Foundation:** Leak-free `next_open` backtesting with NSE `15:15 IST` square-off (`backtesting/engine.py`, `session.py`), cost-accurate `Portfolio` accounting + atomic `StateStore`, IST daily-loss resets (`risk/limits.py`), research gates, and SQLite+JSON `ExperimentStore` (`backtesting/experiments.py`).
- **Phase 2 — Strategy Intelligence:** Gross-vs-net diagnostics (`backtesting/diagnostics.py`), 6-state `MarketRegimeClassifier` (`strategies/regime.py`), expanded strategy library + cointegration `pairs_trading` (`backtesting/pairs.py`), versioned registry (`strategies/registry.py`), and `NO_TRADE`-capable `StrategySelector` (`strategies/selector.py`).
- **Phase 3 — Execution Reliability:** Idempotent lifecycle `OrderManager` with JSON journal (`backend/engine/order_manager.py`), hardened `UpstoxClient` (`broker/upstox/client.py`), `PositionReconciler` (`backend/engine/reconciler.py`), independent file-backed `KillSwitch` (`risk/kill_switch.py`), exposure/sector/liquidity/stale-data gates (`risk/manager.py`), live trailing stops + `15:15 IST` EOD square-off (`backend/engine/live_engine.py`), late-tick / volume-delta fixes (`aggregator.py`, `quote_poller.py`), and `ExecutionMonitor` daily reports (`backend/engine/monitoring.py`).

## Tech (Phase 1)

- Python 3.11+, pydantic-settings, httpx, websockets, pandas/numpy
- PostgreSQL + Redis
- structlog (JSON logs), Typer CLI
- Docker + docker compose, GitLab CI (ruff, mypy, pytest)

## Project structure

```
backend/        # core app: config, logging, CLI, engine (grows over Phase 1)
broker/         # broker integrations (Upstox sandbox)
strategies/     # trading strategies
risk/           # risk engine
backtesting/    # backtesting framework
ml/             # ML pipeline (Phase 2)
database/       # schema & migrations
dashboard/      # web dashboard (Phase 3)
configs/        # non-secret runtime config
logs/           # log output
tests/          # unit/integration tests
```

## Quick start (local)

```bash
# 1. Python env
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure
cp .env.example .env   # fill in values as needed

# 3. Verify the skeleton
make check             # ruff + mypy + pytest
upshot version
upshot check           # loads config and logs a structured line
```

### With Docker

```bash
cp .env.example .env
docker compose up --build   # starts app + postgres + redis
```

## Development

```bash
make lint   # ruff
make type   # mypy
make test   # pytest + coverage
make check  # all of the above
```

## Live Paper Trading

```bash
upshot live -s "NSE_EQ|INE002A01018" --profile balanced --interval 5m --trailing-stop --eod-square-off
upshot kill-switch status
upshot kill-switch engage --reason "manual_halt" --flatten
upshot reconcile
```

The `live` command runs the 8-layer Upstox Sandbox execution pipeline with
trailing stops, `15:15 IST` EOD square-off, exposure/stale-data risk checks,
idempotent order journaling (`.state/order_journal.json`), periodic ledger
reconciliation, and daily performance reports under `.reports/`. Use `--show-ticks`
to also print raw quote polls.

## Roadmap

- **Phase 1 (Done):** Quantitative backtesting, metrics, portfolio accounting, and experiment tracking.
- **Phase 2 (Done):** Strategy diagnostics, regime classifier, expanded strategy library, pairs trading, and strategy selector.
- **Phase 3 (Done):** Upstox Sandbox execution reliability, order lifecycle/idempotency, reconciliation, kill switch, and operational monitoring.
- **Phase 4 (Next):** Multi-agent autonomous research, diagnosis, hypothesis generation, and gated promotion.
- **Phase 5:** Controlled real-capital readiness with explicit human approval gates.

## Disclaimer

For research and education. Paper trading only. Not investment advice.
