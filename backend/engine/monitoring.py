"""Operational monitoring, alerting, audit logging, and daily reports.

Captures real-time execution telemetry across broker API health, market data
quality, order lifecycle/slippage, reconciliation checks, and closed trade PnL,
producing structured JSONL audit logs and daily JSON/Markdown reports.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from backend.engine.portfolio import Portfolio
from backend.engine.reconciler import BrokerReconciliationReport
from backend.logging_config import get_logger
from backtesting.session import session_date

log = get_logger("engine.monitoring")

TradingEventHandler = Callable[[str, dict[str, Any]], None]
AlertCallback = Callable[["Alert"], None]

DEFAULT_REPORTS_DIR = Path(".reports")


def _json_safe_float(value: float) -> float | str | None:
    if math.isnan(value):
        return None
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    return value


def _fmt_ratio(value: float) -> str:
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    if math.isnan(value):
        return "nan"
    return f"{value:.2f}"


class AlertSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(slots=True, frozen=True)
class Alert:
    timestamp: datetime
    severity: AlertSeverity
    category: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "severity": self.severity.value,
            "category": self.category,
            "message": self.message,
            "details": _json_sanitize(self.details),
        }


@dataclass(slots=True)
class ApiHealthSnapshot:
    total_calls: int = 0
    failed_calls: int = 0
    error_rate_pct: float = 0.0
    rate_limit_hits: int = 0
    auth_errors: int = 0
    consecutive_failures: int = 0
    disconnected: bool = False
    avg_latency_ms: float = 0.0
    max_latency_ms: float = 0.0
    last_success_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_calls": self.total_calls,
            "failed_calls": self.failed_calls,
            "error_rate_pct": round(self.error_rate_pct, 2),
            "rate_limit_hits": self.rate_limit_hits,
            "auth_errors": self.auth_errors,
            "consecutive_failures": self.consecutive_failures,
            "disconnected": self.disconnected,
            "avg_latency_ms": round(self.avg_latency_ms, 2),
            "max_latency_ms": round(self.max_latency_ms, 2),
            "last_success_at": (
                self.last_success_at.isoformat() if self.last_success_at else None
            ),
        }


@dataclass(slots=True)
class DataQualitySnapshot:
    ticks_received: int = 0
    invalid_ticks: int = 0
    late_ticks: int = 0
    stale_data_blocks: int = 0
    volume_drops: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticks_received": self.ticks_received,
            "invalid_ticks": self.invalid_ticks,
            "late_ticks": self.late_ticks,
            "stale_data_blocks": self.stale_data_blocks,
            "volume_drops": self.volume_drops,
        }


@dataclass(slots=True)
class ExecutionStats:
    orders_submitted: int = 0
    orders_filled: int = 0
    orders_partially_filled: int = 0
    orders_rejected: int = 0
    orders_cancelled: int = 0
    orders_ambiguous: int = 0
    fill_rate_pct: float = 0.0
    avg_slippage_bps: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "orders_submitted": self.orders_submitted,
            "orders_filled": self.orders_filled,
            "orders_partially_filled": self.orders_partially_filled,
            "orders_rejected": self.orders_rejected,
            "orders_cancelled": self.orders_cancelled,
            "orders_ambiguous": self.orders_ambiguous,
            "fill_rate_pct": round(self.fill_rate_pct, 2),
            "avg_slippage_bps": round(self.avg_slippage_bps, 2),
        }


@dataclass(slots=True)
class DailyPerformanceReport:
    session_date: date
    generated_at: datetime
    starting_capital: float
    ending_cash: float
    ending_equity: float
    realized_pnl: float
    unrealized_pnl: float
    total_return_pct: float
    total_costs: float
    open_positions: int
    closed_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    gross_profit: float
    gross_loss: float
    profit_factor: float
    largest_win: float
    largest_loss: float
    execution: ExecutionStats
    api_health: ApiHealthSnapshot
    data_quality: DataQualitySnapshot
    reconciliations_run: int
    reconciliation_drifts: int
    kill_switch_engaged: bool
    alert_counts: dict[str, int] = field(default_factory=dict)

    def as_text(self) -> str:
        return (
            f"# Daily Execution & Performance Report ({self.session_date.isoformat()})\n"
            f"Generated At      : {self.generated_at.isoformat()}\n"
            f"Starting Capital  : Rs {self.starting_capital:,.2f}\n"
            f"Ending Cash       : Rs {self.ending_cash:,.2f}\n"
            f"Ending Equity     : Rs {self.ending_equity:,.2f}\n"
            f"Realized PnL      : Rs {self.realized_pnl:,.2f}\n"
            f"Unrealized PnL    : Rs {self.unrealized_pnl:,.2f}\n"
            f"Total Return      : {self.total_return_pct:.2f}%\n"
            f"Total Txn Costs   : Rs {self.total_costs:,.2f}\n"
            f"Open Positions    : {self.open_positions}\n"
            f"Closed Trades     : {self.closed_trades} "
            f"(W={self.winning_trades}, L={self.losing_trades}, WR={self.win_rate_pct:.1f}%)\n"
            f"Gross P / L       : Rs {self.gross_profit:,.2f} / Rs {self.gross_loss:,.2f}\n"
            f"Profit Factor     : {_fmt_ratio(self.profit_factor)}\n"
            f"Orders            : filled={self.execution.orders_filled} "
            f"partial={self.execution.orders_partially_filled} "
            f"rejected={self.execution.orders_rejected} "
            f"cancelled={self.execution.orders_cancelled} "
            f"ambiguous={self.execution.orders_ambiguous} "
            f"(avg slip={self.execution.avg_slippage_bps:.1f} bps)\n"
            f"API Health        : calls={self.api_health.total_calls} "
            f"err={self.api_health.error_rate_pct:.1f}% "
            f"429s={self.api_health.rate_limit_hits} "
            f"401s={self.api_health.auth_errors} "
            f"avg_lat={self.api_health.avg_latency_ms:.1f} ms "
            f"disconnected={self.api_health.disconnected}\n"
            f"Data Quality      : ticks={self.data_quality.ticks_received} "
            f"invalid={self.data_quality.invalid_ticks} "
            f"late={self.data_quality.late_ticks} "
            f"stale_blocks={self.data_quality.stale_data_blocks} "
            f"vol_drops={self.data_quality.volume_drops}\n"
            f"Reconciliations   : run={self.reconciliations_run} "
            f"drifts={self.reconciliation_drifts}\n"
            f"Kill Switch       : {'ENGAGED' if self.kill_switch_engaged else 'DISENGAGED'}\n"
            f"Alerts            : INFO={self.alert_counts.get('INFO', 0)} "
            f"WARNING={self.alert_counts.get('WARNING', 0)} "
            f"CRITICAL={self.alert_counts.get('CRITICAL', 0)}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_date": self.session_date.isoformat(),
            "generated_at": self.generated_at.isoformat(),
            "starting_capital": self.starting_capital,
            "ending_cash": self.ending_cash,
            "ending_equity": self.ending_equity,
            "realized_pnl": self.realized_pnl,
            "unrealized_pnl": self.unrealized_pnl,
            "total_return_pct": self.total_return_pct,
            "total_costs": self.total_costs,
            "open_positions": self.open_positions,
            "closed_trades": self.closed_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "win_rate_pct": self.win_rate_pct,
            "gross_profit": self.gross_profit,
            "gross_loss": self.gross_loss,
            "profit_factor": _json_safe_float(self.profit_factor),
            "largest_win": self.largest_win,
            "largest_loss": self.largest_loss,
            "execution": self.execution.to_dict(),
            "api_health": self.api_health.to_dict(),
            "data_quality": self.data_quality.to_dict(),
            "reconciliations_run": self.reconciliations_run,
            "reconciliation_drifts": self.reconciliation_drifts,
            "kill_switch_engaged": self.kill_switch_engaged,
            "alert_counts": dict(self.alert_counts),
        }

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.tmp")
        tmp_path.write_text(json.dumps(self.to_dict(), indent=2, allow_nan=False))
        os.replace(tmp_path, path)

    def save_markdown(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.tmp")
        tmp_path.write_text(self.as_text() + "\n")
        os.replace(tmp_path, path)


def _json_sanitize(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, float):
        return _json_safe_float(obj)
    if isinstance(obj, dict):
        return {str(k): _json_sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_sanitize(v) for v in obj]
    return obj


class ExecutionMonitor:
    """Central telemetry, alert, audit-log, and daily report collector."""

    def __init__(
        self,
        *,
        audit_log_path: Path | None = None,
        alert_callback: AlertCallback | None = None,
        error_rate_alert_pct: float = 20.0,
        disconnect_threshold: int = 3,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._audit_log_path = audit_log_path
        self._alert_callback = alert_callback
        self._error_rate_alert_pct = error_rate_alert_pct
        self._disconnect_threshold = max(1, disconnect_threshold)
        self._now = now or (lambda: datetime.now(UTC))

        self._api = ApiHealthSnapshot()
        self._latencies_ms: list[float] = []
        self._dq = DataQualitySnapshot()
        self._exec = ExecutionStats()
        self._slippages_bps: list[float] = []
        self._trade_pnls: list[float] = []
        self._total_costs: float = 0.0
        self._reconciliations_run: int = 0
        self._reconciliation_drifts: int = 0
        self._alerts: list[Alert] = []
        self._events: list[dict[str, Any]] = []
        self._error_rate_alerted = False

    @property
    def alerts(self) -> list[Alert]:
        return list(self._alerts)

    def api_health(self) -> ApiHealthSnapshot:
        return ApiHealthSnapshot(
            total_calls=self._api.total_calls,
            failed_calls=self._api.failed_calls,
            error_rate_pct=self._api.error_rate_pct,
            rate_limit_hits=self._api.rate_limit_hits,
            auth_errors=self._api.auth_errors,
            consecutive_failures=self._api.consecutive_failures,
            disconnected=self._api.disconnected,
            avg_latency_ms=self._api.avg_latency_ms,
            max_latency_ms=self._api.max_latency_ms,
            last_success_at=self._api.last_success_at,
        )

    def data_quality(self) -> DataQualitySnapshot:
        return DataQualitySnapshot(
            ticks_received=self._dq.ticks_received,
            invalid_ticks=self._dq.invalid_ticks,
            late_ticks=self._dq.late_ticks,
            stale_data_blocks=self._dq.stale_data_blocks,
            volume_drops=self._dq.volume_drops,
        )

    def execution_stats(self) -> ExecutionStats:
        return ExecutionStats(
            orders_submitted=self._exec.orders_submitted,
            orders_filled=self._exec.orders_filled,
            orders_partially_filled=self._exec.orders_partially_filled,
            orders_rejected=self._exec.orders_rejected,
            orders_cancelled=self._exec.orders_cancelled,
            orders_ambiguous=self._exec.orders_ambiguous,
            fill_rate_pct=self._exec.fill_rate_pct,
            avg_slippage_bps=self._exec.avg_slippage_bps,
        )

    def _emit_alert(
        self,
        severity: AlertSeverity,
        category: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> Alert:
        alert = Alert(
            timestamp=self._now(),
            severity=severity,
            category=category,
            message=message,
            details=details or {},
        )
        self._alerts.append(alert)
        log.warning(
            "operational_alert",
            severity=severity.value,
            category=category,
            message=message,
        )
        self._append_audit("alert", alert.to_dict())
        if self._alert_callback is not None:
            self._alert_callback(alert)
        return alert

    def _append_audit(self, event: str, data: dict[str, Any]) -> None:
        record = {
            "timestamp": self._now().isoformat(),
            "event": event,
            "data": _json_sanitize(data),
        }
        self._events.append(record)
        if self._audit_log_path is None:
            return
        self._audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._audit_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, allow_nan=False) + "\n")

    def record_api_call(
        self,
        method: str,
        path: str,
        status_code: int | None,
        latency_ms: float,
        error: str | None,
    ) -> None:
        self._api.total_calls += 1
        self._latencies_ms.append(max(0.0, latency_ms))
        self._api.avg_latency_ms = sum(self._latencies_ms) / len(self._latencies_ms)
        self._api.max_latency_ms = max(self._latencies_ms)

        is_failure = error is not None or status_code is None or status_code >= 400
        if is_failure:
            self._api.failed_calls += 1
            self._api.consecutive_failures += 1
            if status_code == 429:
                self._api.rate_limit_hits += 1
                self._emit_alert(
                    AlertSeverity.WARNING,
                    "api_rate_limit",
                    f"Rate limit (429) on {method} {path}",
                    {"method": method, "path": path},
                )
            elif status_code == 401:
                self._api.auth_errors += 1
                self._emit_alert(
                    AlertSeverity.CRITICAL,
                    "api_auth_error",
                    f"Authentication failure (401) on {method} {path}",
                    {"method": method, "path": path},
                )
            if (
                not self._api.disconnected
                and self._api.consecutive_failures >= self._disconnect_threshold
            ):
                self._api.disconnected = True
                self._emit_alert(
                    AlertSeverity.CRITICAL,
                    "api_disconnected",
                    f"Broker API failed {self._api.consecutive_failures} consecutive times",
                    {"last_path": path, "error": error},
                )
        else:
            if self._api.disconnected:
                self._api.disconnected = False
                self._emit_alert(
                    AlertSeverity.INFO,
                    "api_reconnected",
                    f"Broker API recovered on {method} {path}",
                )
            self._api.consecutive_failures = 0
            self._api.last_success_at = self._now()

        self._api.error_rate_pct = (
            self._api.failed_calls / self._api.total_calls * 100.0
            if self._api.total_calls > 0
            else 0.0
        )
        if (
            self._api.total_calls >= 5
            and self._api.error_rate_pct >= self._error_rate_alert_pct
            and not self._error_rate_alerted
        ):
            self._error_rate_alerted = True
            self._emit_alert(
                AlertSeverity.WARNING,
                "api_error_rate",
                f"Broker API error rate elevated at {self._api.error_rate_pct:.1f}%",
                {"failed": self._api.failed_calls, "total": self._api.total_calls},
            )

    def handle_health_event(self, event: str, data: dict[str, Any]) -> None:
        self._append_audit(event, data)
        if event == "invalid_tick" or event == "invalid_quote":
            self._dq.invalid_ticks += 1
            self._emit_alert(
                AlertSeverity.WARNING,
                "data_quality",
                f"Invalid tick/quote dropped for {data.get('token', '-')}",
                data,
            )
        elif event == "late_tick":
            self._dq.late_ticks += 1
        elif event == "data_quality_volume_drop":
            self._dq.volume_drops += 1
            self._emit_alert(
                AlertSeverity.WARNING,
                "data_quality",
                f"Cumulative volume dropped for {data.get('token', '-')}",
                data,
            )
        elif event == "feed_disconnected":
            self._api.disconnected = True
            self._emit_alert(
                AlertSeverity.CRITICAL,
                "feed_disconnected",
                "Market data feed disconnected",
                data,
            )
        elif event == "feed_reconnected":
            self._api.disconnected = False
            self._emit_alert(
                AlertSeverity.INFO,
                "feed_reconnected",
                "Market data feed reconnected",
                data,
            )

    def handle_event(self, event: str, data: dict[str, Any]) -> None:
        """Consume engine/order/runner events (compatible with ``TradingEventHandler``)."""
        if event not in {"tick", "reconciliation"}:
            self._append_audit(event, data)

        if event == "tick":
            self._dq.ticks_received += 1
        elif event in {
            "invalid_tick",
            "late_tick",
            "data_quality_volume_drop",
            "feed_disconnected",
            "feed_reconnected",
        }:
            self.handle_health_event(event, data)
        elif event == "entry_blocked":
            if str(data.get("reason", "")) == "STALE_DATA":
                self._dq.stale_data_blocks += 1
                self._emit_alert(
                    AlertSeverity.WARNING,
                    "stale_data",
                    f"Blocked entry on stale market data for {data.get('token', '-')}",
                    data,
                )
        elif event == "order_filled":
            self._exec.orders_submitted += 1
            self._exec.orders_filled += 1
            self._recompute_exec_rates()
        elif event == "order_partial_fill":
            self._exec.orders_partially_filled += 1
            self._recompute_exec_rates()
        elif event == "order_rejected":
            self._exec.orders_submitted += 1
            self._exec.orders_rejected += 1
            self._recompute_exec_rates()
            self._emit_alert(
                AlertSeverity.WARNING,
                "order_rejected",
                f"Order rejected for {data.get('token', '-')}: {data.get('reason', '')}",
                data,
            )
        elif event == "order_cancelled":
            self._exec.orders_submitted += 1
            self._exec.orders_cancelled += 1
            self._recompute_exec_rates()
        elif event == "order_ambiguous":
            self._exec.orders_submitted += 1
            self._exec.orders_ambiguous += 1
            self._recompute_exec_rates()
            self._emit_alert(
                AlertSeverity.CRITICAL,
                "order_ambiguous",
                f"Ambiguous order submission for {data.get('token', '-')}",
                data,
            )
        elif event == "position_opened":
            self._total_costs += float(data.get("cost", 0.0) or 0.0)
            self._record_slippage(
                side="BUY",
                fill_price=float(data.get("entry", 0.0) or 0.0),
                ref_price=float(data.get("reference_price", 0.0) or 0.0),
            )
        elif event in {"position_partially_closed", "position_closed"}:
            self._total_costs += float(data.get("cost", 0.0) or 0.0)
            self._trade_pnls.append(float(data.get("pnl", 0.0) or 0.0))
            self._record_slippage(
                side="SELL",
                fill_price=float(data.get("exit", 0.0) or 0.0),
                ref_price=float(data.get("reference_price", 0.0) or 0.0),
            )
        elif event == "kill_switch_engaged":
            self._emit_alert(
                AlertSeverity.CRITICAL,
                "kill_switch",
                f"Kill switch engaged: {data.get('reason', '')}",
                data,
            )

    def _record_slippage(self, *, side: str, fill_price: float, ref_price: float) -> None:
        if fill_price <= 0 or ref_price <= 0:
            return
        if side == "BUY":
            bps = (fill_price - ref_price) / ref_price * 10_000.0
        else:
            bps = (ref_price - fill_price) / ref_price * 10_000.0
        self._slippages_bps.append(bps)
        self._exec.avg_slippage_bps = sum(self._slippages_bps) / len(self._slippages_bps)

    def _recompute_exec_rates(self) -> None:
        denom = self._exec.orders_submitted
        self._exec.fill_rate_pct = (
            self._exec.orders_filled / denom * 100.0 if denom > 0 else 0.0
        )

    def record_reconciliation(self, report: BrokerReconciliationReport) -> None:
        self._reconciliations_run += 1
        self._append_audit("reconciliation", report.to_dict())
        if not report.is_clean:
            self._reconciliation_drifts += 1
            self._emit_alert(
                AlertSeverity.CRITICAL,
                "reconciliation_drift",
                f"Portfolio/broker reconciliation drift ({report.source})",
                report.to_dict(),
            )

    def build_daily_report(
        self,
        portfolio: Portfolio,
        marks: dict[str, float],
        *,
        session_day: date | None = None,
        kill_switch_engaged: bool = False,
    ) -> DailyPerformanceReport:
        now_ts = self._now()
        day = session_day or session_date(now_ts)
        ending_eq = portfolio.equity(marks)
        unrealized = portfolio.unrealized_pnl(marks)
        ret_pct = (
            (ending_eq - portfolio.starting_cash) / portfolio.starting_cash * 100.0
            if portfolio.starting_cash > 0
            else 0.0
        )
        wins = [p for p in self._trade_pnls if p > 0]
        losses = [p for p in self._trade_pnls if p < 0]
        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        if gross_loss > 0:
            pf = gross_profit / gross_loss
        elif gross_profit > 0:
            pf = math.inf
        else:
            pf = 0.0
        n_trades = len(self._trade_pnls)
        wr = (len(wins) / n_trades * 100.0) if n_trades > 0 else 0.0

        counts: dict[str, int] = {sev.value: 0 for sev in AlertSeverity}
        for alert in self._alerts:
            counts[alert.severity.value] = counts.get(alert.severity.value, 0) + 1

        return DailyPerformanceReport(
            session_date=day,
            generated_at=now_ts,
            starting_capital=portfolio.starting_cash,
            ending_cash=portfolio.cash,
            ending_equity=ending_eq,
            realized_pnl=portfolio.realized_pnl,
            unrealized_pnl=unrealized,
            total_return_pct=ret_pct,
            total_costs=self._total_costs,
            open_positions=len(portfolio.positions),
            closed_trades=n_trades,
            winning_trades=len(wins),
            losing_trades=len(losses),
            win_rate_pct=wr,
            gross_profit=gross_profit,
            gross_loss=gross_loss,
            profit_factor=pf,
            largest_win=max(wins) if wins else 0.0,
            largest_loss=min(losses) if losses else 0.0,
            execution=self.execution_stats(),
            api_health=self.api_health(),
            data_quality=self.data_quality(),
            reconciliations_run=self._reconciliations_run,
            reconciliation_drifts=self._reconciliation_drifts,
            kill_switch_engaged=kill_switch_engaged,
            alert_counts=counts,
        )


def chain_event_handlers(
    *handlers: TradingEventHandler | None,
) -> TradingEventHandler | None:
    """Combine multiple optional event handlers into one."""
    active = [h for h in handlers if h is not None]
    if not active:
        return None
    if len(active) == 1:
        return active[0]

    def _combined(event: str, data: dict[str, Any]) -> None:
        for handler in active:
            handler(event, data)

    return _combined
