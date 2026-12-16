"""Tests for ExecutionMonitor, operational alerts, and DailyPerformanceReport."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime
from pathlib import Path

from backend.engine.monitoring import (
    Alert,
    AlertSeverity,
    ExecutionMonitor,
    chain_event_handlers,
)
from backend.engine.portfolio import Portfolio
from backend.engine.reconciler import BrokerReconciliationReport


def test_api_health_alerts_and_recovery() -> None:
    alerts: list[Alert] = []
    mon = ExecutionMonitor(
        alert_callback=alerts.append,
        error_rate_alert_pct=20.0,
        disconnect_threshold=2,
    )
    mon.record_api_call("GET", "/market-quote/ltp", 200, 12.0, None)
    mon.record_api_call("GET", "/market-quote/ltp", 429, 25.0, "rate limit")
    mon.record_api_call("GET", "/portfolio", 401, 15.0, "unauthorized")
    snap = mon.api_health()
    assert snap.total_calls == 3
    assert snap.failed_calls == 2
    assert snap.rate_limit_hits == 1
    assert snap.auth_errors == 1
    assert snap.disconnected is True
    assert any(
        a.severity is AlertSeverity.CRITICAL and a.category == "api_auth_error"
        for a in alerts
    )
    assert any(a.category == "api_disconnected" for a in alerts)

    mon.record_api_call("GET", "/market-quote/ltp", 200, 10.0, None)
    assert mon.api_health().disconnected is False
    assert any(a.category == "api_reconnected" for a in alerts)


def test_monitor_daily_report_and_persistence(tmp_path: Path) -> None:
    audit_path = tmp_path / "audit.jsonl"
    seen_other: list[str] = []
    mon = ExecutionMonitor(audit_log_path=audit_path)
    chained = chain_event_handlers(mon.handle_event, lambda e, _d: seen_other.append(e))
    assert chained is not None

    chained("tick", {"token": "T1", "price": 100.0})
    chained("late_tick", {"token": "T1"})
    chained("invalid_tick", {"token": "T1", "price": 0.0})
    chained("entry_blocked", {"token": "T1", "reason": "STALE_DATA"})
    chained("order_filled", {"token": "T1", "side": "BUY"})
    chained(
        "position_opened",
        {"token": "T1", "entry": 100.5, "reference_price": 100.0, "cost": 15.0},
    )
    chained("order_rejected", {"token": "T2", "reason": "RMS"})
    chained(
        "position_closed",
        {"token": "T1", "exit": 104.5, "reference_price": 105.0, "pnl": 370.0, "cost": 15.0},
    )

    pf = Portfolio.new(100_000.0)
    pf.realized_pnl = 370.0
    pf.cash = 100_370.0
    reconcile_rep = BrokerReconciliationReport(
        timestamp=datetime.now(UTC),
        source="order_ledger",
        is_clean=True,
        accounting_report=pf.reconcile(),
    )
    mon.record_reconciliation(reconcile_rep)

    rep = mon.build_daily_report(
        pf,
        {},
        session_day=date(2026, 7, 17),
        kill_switch_engaged=False,
    )
    assert math.isinf(rep.profit_factor)
    assert rep.closed_trades == 1
    assert rep.total_costs == 30.0
    assert rep.execution.orders_filled == 1
    assert rep.execution.orders_rejected == 1
    assert rep.execution.avg_slippage_bps > 40.0
    assert rep.data_quality.ticks_received == 1
    assert rep.data_quality.late_ticks == 1
    assert rep.data_quality.invalid_ticks == 1
    assert rep.data_quality.stale_data_blocks == 1
    assert rep.reconciliations_run == 1
    assert rep.reconciliation_drifts == 0

    json_path = tmp_path / "daily.json"
    md_path = tmp_path / "daily.md"
    rep.save_json(json_path)
    rep.save_markdown(md_path)
    parsed = json.loads(json_path.read_text())
    assert parsed["profit_factor"] == "inf"
    assert "Profit Factor     : inf" in md_path.read_text()
    assert audit_path.exists()
    # Ticks should not flood JSONL audit log, while other events do.
    lines = audit_path.read_text().strip().splitlines()
    assert len(lines) >= 6
    assert seen_other[0] == "tick"
