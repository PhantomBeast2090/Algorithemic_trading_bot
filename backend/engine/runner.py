"""Live session runner: drives ticks from a data provider into the engine.

Pure orchestration over injected collaborators (a ``LiveDataProvider`` and a
``LiveTradingEngine``) so it can be unit-tested with fakes and no network. Supports
periodic order/position reconciliation, optional flatten-on-exit, bounded
sessions, and end-of-session daily performance report generation.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from backend.engine.live_engine import LiveTradingEngine
from backend.engine.monitoring import (
    DailyPerformanceReport,
    ExecutionMonitor,
    TradingEventHandler,
)
from backend.logging_config import get_logger
from backend.marketdata.base import LiveDataProvider

log = get_logger("engine.runner")


@dataclass(slots=True)
class SessionSummary:
    ticks_processed: int
    realized_pnl: float
    cash: float
    equity: float
    open_positions: int
    reconciliations_clean: bool = True
    daily_report: DailyPerformanceReport | None = None
    market_ticks: int = 0
    status_emissions: int = 0
    active_symbols: int = 0
    feed_source: str = "unknown"


async def run_live(
    *,
    engine: LiveTradingEngine,
    provider: LiveDataProvider,
    instrument_tokens: list[str],
    status_every: int = 20,
    duration: float | None = None,
    event_handler: TradingEventHandler | None = None,
    reconcile_every: int = 0,
    flatten_on_exit: bool = False,
    monitor: ExecutionMonitor | None = None,
) -> SessionSummary:
    """Stream ticks into ``engine`` until the feed ends, duration elapses, or cancelled.

    Args:
        status_every: emit a status log/event every N market ticks (<=0 disables).
        duration: optional wall-clock limit in seconds; ``None`` runs indefinitely.
        reconcile_every: sync open orders & reconcile every N market ticks (<=0 disables).
        flatten_on_exit: if True, close all remaining positions cleanly on exit.
        monitor: optional ExecutionMonitor to build end-of-session DailyPerformanceReport.
    """
    last_prices: dict[str, float] = {}
    last_tick_at: dict[str, datetime] = {}
    market_ticks = 0
    status_emissions = 0
    reconciliations_clean = True

    async def _consume() -> None:
        nonlocal market_ticks, status_emissions, reconciliations_clean
        async for tick in provider.stream(instrument_tokens):
            engine.on_tick(
                tick.instrument_token,
                tick.last_price,
                tick.volume,
                tick.timestamp,
                bid_price=tick.bid_price,
                ask_price=tick.ask_price,
                atp=tick.atp,
                exchange_timestamp=tick.exchange_timestamp,
            )
            last_prices[tick.instrument_token] = tick.last_price
            last_tick_at[tick.instrument_token] = datetime.now(UTC)
            market_ticks += 1
            if status_every > 0 and market_ticks % status_every == 0:
                status_emissions += 1
                _emit_status(
                    engine,
                    provider,
                    last_prices,
                    last_tick_at,
                    instrument_tokens,
                    market_ticks,
                    status_emissions,
                    event_handler,
                )
            if reconcile_every > 0 and market_ticks % reconcile_every == 0:
                engine.sync_open_orders()
                rep = engine.reconcile(last_prices)
                if not rep.is_clean:
                    reconciliations_clean = False

    try:
        if duration is not None:
            async with asyncio.timeout(duration):
                await _consume()
        else:
            await _consume()
    except TimeoutError:
        log.info("session_duration_reached", duration=duration)
    except (asyncio.CancelledError, KeyboardInterrupt):
        log.info("session_interrupted")

    if flatten_on_exit and engine.portfolio.positions:
        engine.flatten_all(last_prices, reason="session_exit")

    if reconcile_every > 0:
        engine.sync_open_orders()
        final_rec = engine.reconcile(last_prices)
        if not final_rec.is_clean:
            reconciliations_clean = False

    daily_report: DailyPerformanceReport | None = None
    if monitor is not None:
        daily_report = monitor.build_daily_report(
            engine.portfolio,
            last_prices,
            kill_switch_engaged=bool(
                engine.kill_switch is not None and engine.kill_switch.is_engaged()
            ),
        )

    feed_source = _resolve_feed_source(provider)
    summary = _summarize(
        engine,
        last_prices,
        market_ticks,
        status_emissions=status_emissions,
        active_symbols=len(last_tick_at),
        feed_source=feed_source,
        reconciliations_clean=reconciliations_clean,
        daily_report=daily_report,
    )
    log.info(
        "session_complete",
        ticks=summary.ticks_processed,
        market_ticks=summary.market_ticks,
        status_emissions=summary.status_emissions,
        active_symbols=summary.active_symbols,
        feed_source=summary.feed_source,
        realized_pnl=round(summary.realized_pnl, 2),
        equity=round(summary.equity, 2),
        open_positions=summary.open_positions,
        reconciliations_clean=summary.reconciliations_clean,
    )
    return summary


def _resolve_feed_source(provider: LiveDataProvider) -> str:
    active_src = getattr(provider, "active_source", None)
    if isinstance(active_src, str) and active_src:
        return active_src
    data_src = getattr(provider, "data_source", None)
    if isinstance(data_src, str) and data_src:
        return data_src
    return type(provider).__name__


def _emit_status(
    engine: LiveTradingEngine,
    provider: LiveDataProvider,
    marks: dict[str, float],
    last_tick_at: dict[str, datetime],
    subscribed_tokens: list[str],
    market_ticks: int,
    status_emissions: int,
    event_handler: TradingEventHandler | None,
) -> None:
    pf = engine.portfolio
    now = datetime.now(UTC)
    max_age_s: float | None = None
    if last_tick_at:
        max_age_s = round(max((now - ts).total_seconds() for ts in last_tick_at.values()), 2)
    diag_fn = getattr(provider, "feed_diagnostics", None)
    diag: dict[str, Any] = diag_fn(now) if callable(diag_fn) else {}
    fields: dict[str, Any] = {
        "ticks": market_ticks,
        "market_ticks": market_ticks,
        "status_emissions": status_emissions,
        "active_symbols": len(last_tick_at),
        "subscribed_symbols": len(subscribed_tokens),
        "feed_source": diag.get("data_source") or _resolve_feed_source(provider),
        "max_feed_age_s": max_age_s,
        "reconnects": int(diag.get("reconnects", 0)),
        "cash": round(pf.cash, 2),
        "equity": round(pf.equity(marks), 2),
        "realized_pnl": round(pf.realized_pnl, 2),
        "open_positions": len(pf.positions),
    }
    log.info("status", **fields)
    if event_handler is not None:
        try:
            event_handler("status", fields)
        except Exception:
            log.exception("event_handler_failed", event_name="status")


def _summarize(
    engine: LiveTradingEngine,
    marks: dict[str, float],
    ticks: int,
    *,
    status_emissions: int = 0,
    active_symbols: int = 0,
    feed_source: str = "unknown",
    reconciliations_clean: bool = True,
    daily_report: DailyPerformanceReport | None = None,
) -> SessionSummary:
    pf = engine.portfolio
    return SessionSummary(
        ticks_processed=ticks,
        realized_pnl=pf.realized_pnl,
        cash=pf.cash,
        equity=pf.equity(marks),
        open_positions=len(pf.positions),
        reconciliations_clean=reconciliations_clean,
        daily_report=daily_report,
        market_ticks=ticks,
        status_emissions=status_emissions,
        active_symbols=active_symbols,
        feed_source=feed_source,
    )
