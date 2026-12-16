# Risk Management

The risk engine enforces deterministic capital-preservation rules, pre-trade exposure limits, data-freshness checks, and an independent kill switch. Strategy logic and future AI agents cannot override risk rejections or sizing caps.

## Position sizing (`risk/sizing.py`)

- **Fixed-fractional (default):** risk a fixed % of equity per trade (`(equity * risk%) / (entry - stop)`), clamped by `max_risk_per_trade_pct_hard` (`5.0%`) and optional `max_risk_per_trade_amount`.
- **Volatility targeting:** when `target_atr_pct > 0` and ATR% exceeds target, risk scales down proportionally.
- **ATR stop:** volatility-based stop at `entry -/+ (atr_multiple * ATR)`.
- **Fractional Kelly:** `f* = W - (1 - W)/R`, scaled (default half-Kelly) and clamped to `[0, 1]`.

## Limits & circuit breakers (`risk/limits.py`, `risk/manager.py`)

- **Max daily loss %:** evaluated against current IST trading day starting equity; auto-resets next IST session.
- **Max drawdown %:** from cumulative peak equity; hard halt across sessions (never auto-cleared).
- **Consecutive-loss circuit breaker:** timed cooldown (`cooldown_minutes`), auto-resumes after cooldown or next session.
- **Max open positions:** blocks new entries at concurrency cap.
- **Exposure & allocation caps (`validate_order`):**
  - `max_position_exposure_pct` (single symbol % of equity, default `25%`)
  - `max_sector_exposure_pct` (watchlist sector % of equity, default `40%`)
  - `max_capital_allocation_pct` (total invested % of equity, default `80%`)
  - `max_order_quantity` (hard per-order share cap)
- **Liquidity & stale-data protection:** `min_candle_volume`, `min_avg_turnover`, and `max_data_age_seconds` (`STALE_DATA` halt reason).
- **Risk-reducing exits (`SELL`):** always permitted even when halted or kill-switch engaged so open positions are never trapped.

## Independent Kill Switch (`risk/kill_switch.py`)

Persists to `.state/kill_switch.json` atomically (`os.replace`) and fails safe closed (`engaged=True`) if the control file is corrupted:

```bash
upshot kill-switch status
upshot kill-switch engage --reason "abnormal_spreads" --flatten
upshot kill-switch reset --reason "verified_clean"
```

Configuration defaults are typed in `RiskSettings` / `ExecutionSettings` (`backend/config.py`, overridable via `RISK_*` / `EXECUTION_*` env vars or CLI flags) and documented in `configs/default.yaml`.
