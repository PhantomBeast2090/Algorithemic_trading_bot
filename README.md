# Upshot Trade

AI-assisted **intraday paper-trading platform** built on the **Upstox Sandbox API**.
Starts with a disciplined rule-based bot, then adds an ML research pipeline and a
premium web dashboard.

> Paper trading only. Initial virtual capital: **₹10,000**. No real money, no guaranteed returns.
> The goal is risk-adjusted, consistent, disciplined execution.

## Status

Phases 1–5 are implemented and verified (trading remains strictly in Upstox Sandbox until all 8 readiness gates pass and a human explicitly grants live pilot approval):
- **Phase 1 — Quantitative Foundation:** Leak-free `next_open` backtesting with NSE `15:15 IST` square-off (`backtesting/engine.py`, `session.py`), cost-accurate `Portfolio` accounting + atomic `StateStore`, IST daily-loss resets (`risk/limits.py`), research gates, and SQLite+JSON `ExperimentStore` (`backtesting/experiments.py`).
- **Phase 2 — Strategy Intelligence:** Gross-vs-net diagnostics (`backtesting/diagnostics.py`), 6-state `MarketRegimeClassifier` (`strategies/regime.py`), expanded strategy library + cointegration `pairs_trading` (`backtesting/pairs.py`), versioned registry (`strategies/registry.py`), and `NO_TRADE`-capable `StrategySelector` (`strategies/selector.py`).
- **Phase 3 — Execution Reliability:** Idempotent lifecycle `OrderManager` with JSON journal (`backend/engine/order_manager.py`), hardened `UpstoxClient` (`broker/upstox/client.py`), `PositionReconciler` (`backend/engine/reconciler.py`), independent file-backed `KillSwitch` (`risk/kill_switch.py`), exposure/sector/liquidity/stale-data gates (`risk/manager.py`), live trailing stops + `15:15 IST` EOD square-off (`backend/engine/live_engine.py`), late-tick / volume-delta fixes (`aggregator.py`, `quote_poller.py`), and `ExecutionMonitor` daily reports (`backend/engine/monitoring.py`).
- **Phase 4 — Autonomous AI Intelligence:** 7-agent research & adaptation system (`agents/`: `Orchestrator`, `Research`, `Market Intelligence`, `Risk`, `Evaluation`, `Repair`, `Memory`), 11-step adaptive feedback loop, SQLite memory & duplicate-hypothesis guard, parameter schema bounds, `PromotionRegistry` with human-approved `PAPER_TRADING` -> `APPROVED` & rollback, and optional offline-safe LLM adapter (`upshot agents`).
- **Phase 5 — Controlled Real-Capital Readiness:** 8-gate `ReadinessEvaluator`, explicit human-signed `LiveApprovalManager` (`.state/live_approval.json`) with expiry/capital-cap/revocation enforcement, and hard runtime guard blocking `UPSTOX_SANDBOX=false` without valid human sign-off (`upshot readiness`).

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

## Shared-Capital Portfolio Alpha Engine (CNC Delivery)

Multi-asset daily portfolio strategies (`vol_scaled_momentum`, `portfolio_breakout`,
`regime_adaptive_portfolio`) combine shared-capital NSE equity factor selection with
`GOLDBEES.NS` risk parity under exact `CostModel.upstox_delivery()` (including `0.1%`
buy+sell STT and `₹23.60` sell-side DP fees):

```bash
upshot backtest-portfolio --strategy regime_adaptive_portfolio --profile balanced --partition validation
upshot agents run-portfolio-cycle --strategy vol_scaled_momentum --universe nifty50
upshot portfolio-plan --strategy regime_adaptive_portfolio --profile conservative --capital 100000
```

See [ALPHA_RESEARCH_AND_PORTFOLIO_REPORT.md](file:///Users/rakshanadithyaa/Documents/upshot_trade-main/docs/ALPHA_RESEARCH_AND_PORTFOLIO_REPORT.md) for strict chronological `Train / Validation / Single-Shot Holdout` results and survivorship-bias disclosures.

## Roadmap

- **Phase 1 (Done):** Quantitative backtesting, metrics, portfolio accounting, and experiment tracking.
- **Phase 2 (Done):** Strategy diagnostics, regime classifier, expanded strategy library, pairs trading, and strategy selector.
- **Phase 3 (Done):** Upstox Sandbox execution reliability, order lifecycle/idempotency, reconciliation, kill switch, and operational monitoring.
- **Phase 4 (Done):** Multi-agent autonomous research, diagnosis, hypothesis generation, persistent memory, and gated promotion/rollback (`upshot agents`).
- **Phase 5 (Done):** Controlled real-capital readiness evaluator (`risk/readiness.py`), explicit bounded human approval gate (`upshot readiness approve/status/revoke`), and runtime live-trading block (`UPSTOX_SANDBOX=false`).

## Disclaimer

For research and education. Paper trading only. Not investment advice.
