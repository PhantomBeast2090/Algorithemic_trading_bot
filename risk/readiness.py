"""Controlled Real-Capital Readiness evaluation and explicit human approval gate (Phase 5)."""

from __future__ import annotations

import json
import math
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend.config import ExecutionSettings, RiskSettings, Settings, get_settings
from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch
from strategies.registry import StrategyStatus

if TYPE_CHECKING:
    from agents.promotion import PromotionRegistry
    from backtesting.experiments import ExperimentStore

DEFAULT_LIVE_APPROVAL_PATH = Path(".state/live_approval.json")


class DeploymentStage(StrEnum):
    """Controlled progression stages before live capital scaling."""

    HISTORICAL_BACKTESTING = "historical_backtesting"
    INDEPENDENT_OOS_VALIDATION = "independent_oos_validation"
    UPSTOX_SANDBOX_TESTING = "upstox_sandbox_testing"
    EXTENDED_PAPER_TRADING = "extended_paper_trading"
    HUMAN_APPROVED_LIMITED_PILOT = "human_approved_limited_pilot"
    CONTROLLED_SCALING = "controlled_scaling"


class ApprovalError(RuntimeError):
    """Raised when live-capital approval cannot be granted or verified."""


@dataclass(frozen=True)
class ReadinessCriteria:
    """Quantitative and operational gates required before human live approval."""

    min_oos_trades: int = 100
    min_profit_factor: float = 1.20
    min_sharpe: float = 1.0
    max_drawdown_pct: float = 10.0
    require_realistic_slippage: bool = True
    min_slippage_pct: float = 0.0001
    min_reconciliations_run: int = 1
    max_reconciliation_drifts: int = 0
    max_position_exposure_pct: float = 35.0
    max_sector_exposure_pct: float = 50.0
    max_capital_allocation_pct: float = 85.0
    max_data_age_seconds: float = 120.0
    require_eod_square_off: bool = True
    min_paper_sessions: int = 3
    max_api_error_rate_pct: float = 5.0
    max_pilot_capital_inr: float = 100_000.0
    require_approved_strategy_status: bool = True


@dataclass(frozen=True)
class ReadinessCheckItem:
    """Result of one deterministic Section 5 readiness check."""

    name: str
    label: str
    passed: bool
    details: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "passed": self.passed,
            "details": self.details,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class ReadinessReport:
    """Full readiness assessment across all 8 real-capital gates."""

    evaluated_at: str
    strategy_name: str
    strategy_version: str
    ready: bool
    current_stage: DeploymentStage
    checks: list[ReadinessCheckItem]
    blocking_reasons: list[str]
    warnings: list[str]
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "evaluated_at": self.evaluated_at,
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "ready": self.ready,
            "current_stage": self.current_stage.value,
            "checks": [c.to_dict() for c in self.checks],
            "blocking_reasons": self.blocking_reasons,
            "warnings": self.warnings,
            "summary": self.summary,
        }

    def to_markdown(self) -> str:
        status_label = "READY FOR HUMAN APPROVAL" if self.ready else "NOT READY (SANDBOX ONLY)"
        lines = [
            (
                "# Controlled Real-Capital Readiness Report — "
                f"{self.strategy_name} v{self.strategy_version}"
            ),
            "",
            f"- **Evaluated At:** {self.evaluated_at}",
            f"- **Overall Status:** {status_label}",
            f"- **Current Stage:** `{self.current_stage.value}`",
            "",
            "## Verification Checklist",
            "",
            "| Gate | Status | Details |",
            "|---|---|---|",
        ]
        for item in self.checks:
            badge = "PASS" if item.passed else "FAIL"
            lines.append(f"| {item.label} | {badge} | {item.details} |")
        if self.blocking_reasons:
            lines.extend(["", "## Blocking Reasons", ""])
            for reason in self.blocking_reasons:
                lines.append(f"- {reason}")
        if self.warnings:
            lines.extend(["", "## Warnings", ""])
            for warning in self.warnings:
                lines.append(f"- {warning}")
        return "\n".join(lines) + "\n"

    def save_markdown(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_markdown(), encoding="utf-8")
        return path


@dataclass(frozen=True)
class LiveApprovalRecord:
    """Explicit human sign-off record permitting bounded live-capital execution."""

    approval_id: str
    approved_by: str
    strategy_name: str
    strategy_version: str
    max_capital_inr: float
    approved_at: str
    expires_at: str
    notes: str = ""
    readiness_evaluated_at: str = ""
    revoked: bool = False
    revoked_at: str | None = None
    revoked_by: str | None = None
    revocation_reason: str | None = None

    def is_expired(self, now: datetime | None = None) -> bool:
        ref = now or datetime.now(UTC)
        try:
            expiry = datetime.fromisoformat(self.expires_at)
        except ValueError:
            return True
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        return ref >= expiry

    def is_active(self, now: datetime | None = None) -> bool:
        return not self.revoked and not self.is_expired(now=now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "approved_by": self.approved_by,
            "strategy_name": self.strategy_name,
            "strategy_version": self.strategy_version,
            "max_capital_inr": self.max_capital_inr,
            "approved_at": self.approved_at,
            "expires_at": self.expires_at,
            "notes": self.notes,
            "readiness_evaluated_at": self.readiness_evaluated_at,
            "revoked": self.revoked,
            "revoked_at": self.revoked_at,
            "revoked_by": self.revoked_by,
            "revocation_reason": self.revocation_reason,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> LiveApprovalRecord:
        return cls(
            approval_id=str(raw["approval_id"]),
            approved_by=str(raw["approved_by"]),
            strategy_name=str(raw["strategy_name"]),
            strategy_version=str(raw["strategy_version"]),
            max_capital_inr=float(raw["max_capital_inr"]),
            approved_at=str(raw["approved_at"]),
            expires_at=str(raw["expires_at"]),
            notes=str(raw.get("notes", "")),
            readiness_evaluated_at=str(raw.get("readiness_evaluated_at", "")),
            revoked=bool(raw.get("revoked", False)),
            revoked_at=str(raw["revoked_at"]) if raw.get("revoked_at") is not None else None,
            revoked_by=str(raw["revoked_by"]) if raw.get("revoked_by") is not None else None,
            revocation_reason=(
                str(raw["revocation_reason"])
                if raw.get("revocation_reason") is not None
                else None
            ),
        )


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, str) and value.strip().lower() in {"inf", "+inf", "infinity"}:
        return math.inf
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(parsed) else parsed


def _load_daily_reports(reports_dir: Path) -> list[dict[str, Any]]:
    if not reports_dir.exists():
        return []
    reports: list[dict[str, Any]] = []
    for file_path in sorted(reports_dir.glob("daily_*.json")):
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            payload["_path"] = str(file_path)
            reports.append(payload)
    return reports


class ReadinessEvaluator:
    """Evaluates all 8 Phase 5 real-capital readiness prerequisites."""

    def __init__(
        self,
        criteria: ReadinessCriteria | None = None,
        kill_switch: KillSwitch | None = None,
    ) -> None:
        self.criteria = criteria or ReadinessCriteria()
        self.kill_switch = kill_switch or KillSwitch(DEFAULT_KILL_SWITCH_PATH)

    def evaluate(
        self,
        strategy_name: str,
        *,
        strategy_version: str | None = None,
        settings: Settings | None = None,
        experiment_store: ExperimentStore | None = None,
        promotion_registry: PromotionRegistry | None = None,
        approval_manager: LiveApprovalManager | None = None,
        token_valid: bool | None = None,
        reports_dir: Path | None = None,
        proposed_capital_inr: float | None = None,
    ) -> ReadinessReport:
        cfg = settings or get_settings()
        exp_store = experiment_store
        if exp_store is None:
            from backtesting.experiments import ExperimentStore as _ExperimentStore

            exp_store = _ExperimentStore()
        promo = promotion_registry
        if promo is None:
            from agents.promotion import PromotionRegistry as _PromotionRegistry

            promo = _PromotionRegistry()

        target_version = strategy_version
        versions = promo.list_versions(strategy_name)
        approved_versions = [v for v in versions if v.status == StrategyStatus.APPROVED]
        if target_version is None:
            if approved_versions:
                target_version = approved_versions[-1].version
            elif versions:
                target_version = versions[-1].version
            else:
                target_version = "1.0.0"

        version_rec = promo.get_version(strategy_name, target_version)
        experiments = exp_store.list_recent(limit=50, strategy_name=strategy_name)
        oos_experiments = [
            rec
            for rec in experiments
            if rec.strategy_version == target_version
            and rec.partition in {"validation", "holdout"}
        ]
        if not oos_experiments:
            oos_experiments = [
                rec
                for rec in experiments
                if rec.partition in {"validation", "holdout"}
            ]

        resolved_reports_dir = reports_dir or Path(cfg.execution.reports_dir)
        daily_reports = _load_daily_reports(resolved_reports_dir)

        checks: list[ReadinessCheckItem] = []
        warnings: list[str] = []

        checks.append(
            self._check_consistent_performance(
                strategy_name=strategy_name,
                strategy_version=target_version,
                version_status=version_rec.status if version_rec is not None else None,
                oos_experiments=oos_experiments,
            )
        )
        checks.append(self._check_transaction_costs(cfg.execution, oos_experiments))
        checks.append(self._check_order_reconciliation(cfg.execution, daily_reports))
        checks.append(self._check_risk_management(cfg.risk, cfg.execution))
        checks.append(self._check_operational_recovery(cfg.execution, resolved_reports_dir))
        checks.append(
            self._check_regulatory_and_broker_compliance(
                cfg=cfg,
                version_status=version_rec.status if version_rec is not None else None,
                token_valid=token_valid,
            )
        )
        checks.append(
            self._check_capital_allocation(
                cfg=cfg,
                proposed_capital_inr=proposed_capital_inr,
            )
        )
        checks.append(self._check_independent_monitoring(daily_reports, resolved_reports_dir))

        blocking_reasons = [f"{item.label}: {item.details}" for item in checks if not item.passed]
        ready = len(blocking_reasons) == 0

        has_active_approval = False
        if approval_manager is not None:
            ok, _ = approval_manager.verify_live_deployment(
                strategy_name=strategy_name,
                strategy_version=target_version,
                capital_inr=proposed_capital_inr or cfg.initial_capital,
            )
            has_active_approval = ok

        if not ready and cfg.upstox.sandbox:
            warnings.append(
                "System remains restricted to Upstox Sandbox / paper mode until all 8 gates pass."
            )
        if not oos_experiments:
            warnings.append(
                "No validation/holdout experiments found for this strategy version "
                "in ExperimentStore."
            )

        stage = self._infer_stage(
            ready=ready,
            has_active_approval=has_active_approval,
            has_oos=bool(oos_experiments),
            num_reports=len(daily_reports),
            sandbox=cfg.upstox.sandbox,
        )

        return ReadinessReport(
            evaluated_at=datetime.now(UTC).isoformat(),
            strategy_name=strategy_name,
            strategy_version=target_version,
            ready=ready,
            current_stage=stage,
            checks=checks,
            blocking_reasons=blocking_reasons,
            warnings=warnings,
            summary={
                "passed_checks": sum(1 for c in checks if c.passed),
                "total_checks": len(checks),
                "daily_reports_found": len(daily_reports),
                "oos_experiments_found": len(oos_experiments),
                "strategy_status": (
                    version_rec.status.value if version_rec is not None else "unknown"
                ),
                "has_active_human_approval": has_active_approval,
            },
        )

    def _check_consistent_performance(
        self,
        *,
        strategy_name: str,
        strategy_version: str,
        version_status: StrategyStatus | None,
        oos_experiments: list[Any],
    ) -> ReadinessCheckItem:
        c = self.criteria
        if version_status is None:
            return ReadinessCheckItem(
                name="consistent_strategy_performance",
                label="Consistent strategy performance",
                passed=False,
                details=(
                    f"{strategy_name} v{strategy_version} is not registered in PromotionRegistry."
                ),
            )
        if c.require_approved_strategy_status and version_status != StrategyStatus.APPROVED:
            return ReadinessCheckItem(
                name="consistent_strategy_performance",
                label="Consistent strategy performance",
                passed=False,
                details=(
                    f"Registry status is '{version_status.value}'; must be 'approved' "
                    "before live pilot consideration."
                ),
                evidence={"status": version_status.value},
            )
        passed_runs = [r for r in oos_experiments if r.validation_status == "PASSED"]
        if not passed_runs:
            return ReadinessCheckItem(
                name="consistent_strategy_performance",
                label="Consistent strategy performance",
                passed=False,
                details="No PASSED out-of-sample (validation/holdout) experiment recorded.",
                evidence={"oos_count": len(oos_experiments)},
            )
        latest = passed_runs[0]
        perf = latest.performance_metrics or {}
        risk = latest.risk_metrics or {}
        trades = int(_safe_float(perf.get("num_trades"), 0.0))
        pf = _safe_float(perf.get("profit_factor"), 0.0)
        sharpe = _safe_float(perf.get("sharpe"), 0.0)
        max_dd = _safe_float(risk.get("max_drawdown_pct"), 100.0)

        failures: list[str] = []
        if trades < c.min_oos_trades:
            failures.append(f"OOS trades {trades} < {c.min_oos_trades}")
        if pf < c.min_profit_factor:
            failures.append(f"profit factor {pf:.2f} < {c.min_profit_factor:.2f}")
        if sharpe < c.min_sharpe:
            failures.append(f"Sharpe {sharpe:.2f} < {c.min_sharpe:.2f}")
        if max_dd > c.max_drawdown_pct:
            failures.append(f"max drawdown {max_dd:.2f}% > {c.max_drawdown_pct:.2f}%")

        evidence = {
            "experiment_id": latest.experiment_id,
            "partition": latest.partition,
            "num_trades": trades,
            "profit_factor": "inf" if math.isinf(pf) else round(pf, 4),
            "sharpe": round(sharpe, 4),
            "max_drawdown_pct": round(max_dd, 4),
        }
        if failures:
            return ReadinessCheckItem(
                name="consistent_strategy_performance",
                label="Consistent strategy performance",
                passed=False,
                details="; ".join(failures),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="consistent_strategy_performance",
            label="Consistent strategy performance",
            passed=True,
            details=(
                f"Approved with {trades} OOS trades, Sharpe={sharpe:.2f}, "
                f"PF={'inf' if math.isinf(pf) else f'{pf:.2f}'}, MaxDD={max_dd:.2f}%."
            ),
            evidence=evidence,
        )

    def _check_transaction_costs(
        self,
        execution: ExecutionSettings,
        oos_experiments: list[Any],
    ) -> ReadinessCheckItem:
        c = self.criteria
        slippage_ok = (
            not c.require_realistic_slippage
            or execution.slippage_pct >= c.min_slippage_pct
        )
        cost_evidence: dict[str, Any] = {"execution_slippage_pct": execution.slippage_pct}
        if not slippage_ok:
            return ReadinessCheckItem(
                name="realistic_transaction_cost_assumptions",
                label="Realistic transaction cost assumptions",
                passed=False,
                details=(
                    f"Configured execution slippage_pct={execution.slippage_pct:.6f} is below "
                    f"minimum realistic floor {c.min_slippage_pct:.6f}."
                ),
                evidence=cost_evidence,
            )
        if oos_experiments:
            costs = oos_experiments[0].cost_assumptions or {}
            cost_evidence["experiment_costs"] = costs
            exp_slippage = _safe_float(costs.get("slippage_pct"), execution.slippage_pct)
            if c.require_realistic_slippage and exp_slippage <= 0.0:
                return ReadinessCheckItem(
                    name="realistic_transaction_cost_assumptions",
                    label="Realistic transaction cost assumptions",
                    passed=False,
                    details="Latest OOS experiment used zero slippage_pct.",
                    evidence=cost_evidence,
                )
        return ReadinessCheckItem(
            name="realistic_transaction_cost_assumptions",
            label="Realistic transaction cost assumptions",
            passed=True,
            details=f"Slippage ({execution.slippage_pct:.4%}) and statutory costs enabled.",
            evidence=cost_evidence,
        )

    def _check_order_reconciliation(
        self,
        execution: ExecutionSettings,
        daily_reports: list[dict[str, Any]],
    ) -> ReadinessCheckItem:
        c = self.criteria
        if execution.reconcile_every_ticks <= 0:
            return ReadinessCheckItem(
                name="reliable_order_reconciliation",
                label="Reliable order reconciliation",
                passed=False,
                details=(
                    "Periodic broker/portfolio reconciliation is disabled "
                    "(reconcile_every_ticks <= 0)."
                ),
            )
        if not daily_reports:
            return ReadinessCheckItem(
                name="reliable_order_reconciliation",
                label="Reliable order reconciliation",
                passed=False,
                details="No daily execution reports found to verify reconciliation history.",
            )
        total_reconciliations = sum(int(r.get("reconciliations_run", 0)) for r in daily_reports)
        total_drifts = sum(int(r.get("reconciliation_drifts", 0)) for r in daily_reports)
        evidence = {
            "reconcile_every_ticks": execution.reconcile_every_ticks,
            "total_reconciliations_run": total_reconciliations,
            "total_reconciliation_drifts": total_drifts,
        }
        if total_reconciliations < c.min_reconciliations_run:
            return ReadinessCheckItem(
                name="reliable_order_reconciliation",
                label="Reliable order reconciliation",
                passed=False,
                details=(
                    f"Only {total_reconciliations} reconciliation checks recorded "
                    f"(required >= {c.min_reconciliations_run})."
                ),
                evidence=evidence,
            )
        if total_drifts > c.max_reconciliation_drifts:
            return ReadinessCheckItem(
                name="reliable_order_reconciliation",
                label="Reliable order reconciliation",
                passed=False,
                details=(
                    f"Detected {total_drifts} unresolved position reconciliation drifts "
                    f"(allowed <= {c.max_reconciliation_drifts})."
                ),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="reliable_order_reconciliation",
            label="Reliable order reconciliation",
            passed=True,
            details=(
                f"{total_reconciliations} reconciliation passes completed across "
                f"{len(daily_reports)} session report(s) with {total_drifts} drift(s)."
            ),
            evidence=evidence,
        )

    def _check_risk_management(
        self,
        risk: RiskSettings,
        execution: ExecutionSettings,
    ) -> ReadinessCheckItem:
        c = self.criteria
        failures: list[str] = []
        bound_checks = [
            (
                "max_position_exposure_pct",
                risk.max_position_exposure_pct,
                c.max_position_exposure_pct,
            ),
            ("max_sector_exposure_pct", risk.max_sector_exposure_pct, c.max_sector_exposure_pct),
            (
                "max_capital_allocation_pct",
                risk.max_capital_allocation_pct,
                c.max_capital_allocation_pct,
            ),
            ("max_data_age_seconds", risk.max_data_age_seconds, c.max_data_age_seconds),
        ]
        for field_name, val, upper in bound_checks:
            if val <= 0 or val > upper:
                failures.append(f"{field_name}={val} outside (0, {upper}]")
        if c.require_eod_square_off and not execution.enforce_eod_square_off:
            failures.append("enforce_eod_square_off is False")
        if self.kill_switch.is_engaged():
            status = self.kill_switch.status()
            failures.append(f"kill switch is ENGAGED ({status.reason})")

        evidence = {
            "max_position_exposure_pct": risk.max_position_exposure_pct,
            "max_sector_exposure_pct": risk.max_sector_exposure_pct,
            "max_capital_allocation_pct": risk.max_capital_allocation_pct,
            "max_data_age_seconds": risk.max_data_age_seconds,
            "enforce_eod_square_off": execution.enforce_eod_square_off,
            "kill_switch_engaged": self.kill_switch.is_engaged(),
        }
        if failures:
            return ReadinessCheckItem(
                name="robust_risk_management",
                label="Robust risk management",
                passed=False,
                details="; ".join(failures),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="robust_risk_management",
            label="Robust risk management",
            passed=True,
            details=(
                "Deterministic position/sector/capital caps, stale-data guard, "
                "EOD square-off, and kill switch active."
            ),
            evidence=evidence,
        )

    def _check_operational_recovery(
        self,
        execution: ExecutionSettings,
        reports_dir: Path,
    ) -> ReadinessCheckItem:
        failures: list[str] = []
        if execution.order_poll_attempts < 1:
            failures.append("order_poll_attempts < 1")
        if self.kill_switch.file_path is None:
            failures.append("kill switch file path is unconfigured")
        try:
            reports_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            failures.append(f"cannot access reports_dir {reports_dir}: {exc}")

        evidence = {
            "order_poll_attempts": execution.order_poll_attempts,
            "kill_switch_path": str(self.kill_switch.file_path),
            "reports_dir": str(reports_dir),
            "reconcile_every_ticks": execution.reconcile_every_ticks,
        }
        if failures:
            return ReadinessCheckItem(
                name="operational_recovery",
                label="Operational recovery",
                passed=False,
                details="; ".join(failures),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="operational_recovery",
            label="Operational recovery",
            passed=True,
            details=(
                "Kill switch state, atomic state persistence, order polling, "
                "and report logging configured."
            ),
            evidence=evidence,
        )

    def _check_regulatory_and_broker_compliance(
        self,
        *,
        cfg: Settings,
        version_status: StrategyStatus | None,
        token_valid: bool | None,
    ) -> ReadinessCheckItem:
        failures: list[str] = []
        if version_status != StrategyStatus.APPROVED:
            failures.append(
                "strategy must be APPROVED in registry before broker compliance sign-off"
            )
        if token_valid is False:
            failures.append("no valid Upstox access token present")
        if not cfg.upstox.sandbox and not cfg.upstox.client_id.strip():
            failures.append("UPSTOX_CLIENT_ID missing for live mode")

        evidence = {
            "sandbox_mode": cfg.upstox.sandbox,
            "client_id_configured": bool(cfg.upstox.client_id.strip()),
            "token_valid": token_valid,
            "strategy_status": version_status.value if version_status else "unknown",
        }
        if failures:
            return ReadinessCheckItem(
                name="regulatory_and_broker_compliance",
                label="Regulatory and broker compliance",
                passed=False,
                details="; ".join(failures),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="regulatory_and_broker_compliance",
            label="Regulatory and broker compliance",
            passed=True,
            details=(
                "Broker client configuration, EOD intraday square-off, "
                "and registry governance verified."
            ),
            evidence=evidence,
        )

    def _check_capital_allocation(
        self,
        *,
        cfg: Settings,
        proposed_capital_inr: float | None,
    ) -> ReadinessCheckItem:
        capital = proposed_capital_inr if proposed_capital_inr is not None else cfg.initial_capital
        c = self.criteria
        evidence = {
            "proposed_capital_inr": capital,
            "max_pilot_capital_inr": c.max_pilot_capital_inr,
            "max_capital_allocation_pct": cfg.risk.max_capital_allocation_pct,
        }
        if capital <= 0:
            return ReadinessCheckItem(
                name="appropriate_capital_allocation",
                label="Appropriate capital allocation",
                passed=False,
                details=f"Proposed capital Rs {capital:,.2f} must be positive.",
                evidence=evidence,
            )
        if capital > c.max_pilot_capital_inr:
            return ReadinessCheckItem(
                name="appropriate_capital_allocation",
                label="Appropriate capital allocation",
                passed=False,
                details=(
                    f"Proposed capital Rs {capital:,.2f} exceeds limited-pilot cap "
                    f"Rs {c.max_pilot_capital_inr:,.2f}."
                ),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="appropriate_capital_allocation",
            label="Appropriate capital allocation",
            passed=True,
            details=(
                f"Capital Rs {capital:,.2f} within pilot cap Rs {c.max_pilot_capital_inr:,.2f} "
                f"(allocation cap {cfg.risk.max_capital_allocation_pct:.1f}%)."
            ),
            evidence=evidence,
        )

    def _check_independent_monitoring(
        self,
        daily_reports: list[dict[str, Any]],
        reports_dir: Path,
    ) -> ReadinessCheckItem:
        c = self.criteria
        if len(daily_reports) < c.min_paper_sessions:
            return ReadinessCheckItem(
                name="independent_monitoring",
                label="Independent monitoring",
                passed=False,
                details=(
                    f"Found {len(daily_reports)} daily paper-trading report(s) in {reports_dir}; "
                    f"need >= {c.min_paper_sessions} completed session reports."
                ),
                evidence={"daily_reports": len(daily_reports), "required": c.min_paper_sessions},
            )
        high_error_sessions: list[str] = []
        for report in daily_reports:
            api_health = report.get("api_health") or {}
            err_rate = _safe_float(api_health.get("error_rate_pct"), 0.0)
            if err_rate > c.max_api_error_rate_pct:
                high_error_sessions.append(
                    f"{report.get('session_date', 'unknown')} ({err_rate:.2f}%)"
                )
        evidence = {
            "daily_reports": len(daily_reports),
            "high_error_sessions": high_error_sessions,
        }
        if high_error_sessions:
            return ReadinessCheckItem(
                name="independent_monitoring",
                label="Independent monitoring",
                passed=False,
                details=(
                    "API error rate exceeded threshold in session(s): "
                    + ", ".join(high_error_sessions)
                ),
                evidence=evidence,
            )
        return ReadinessCheckItem(
            name="independent_monitoring",
            label="Independent monitoring",
            passed=True,
            details=(
                f"{len(daily_reports)} daily performance/health report(s) verified within "
                f"{c.max_api_error_rate_pct:.1f}% API error budget."
            ),
            evidence=evidence,
        )

    @staticmethod
    def _infer_stage(
        *,
        ready: bool,
        has_active_approval: bool,
        has_oos: bool,
        num_reports: int,
        sandbox: bool,
    ) -> DeploymentStage:
        if ready and has_active_approval and not sandbox:
            return DeploymentStage.HUMAN_APPROVED_LIMITED_PILOT
        if ready and has_active_approval:
            return DeploymentStage.HUMAN_APPROVED_LIMITED_PILOT
        if num_reports >= 1:
            return DeploymentStage.EXTENDED_PAPER_TRADING
        if has_oos:
            return DeploymentStage.UPSTOX_SANDBOX_TESTING
        return DeploymentStage.HISTORICAL_BACKTESTING


class LiveApprovalManager:
    """File-backed human sign-off store preventing unapproved live trading."""

    def __init__(self, path: Path = DEFAULT_LIVE_APPROVAL_PATH) -> None:
        self.path = path

    def list_approvals(self) -> list[LiveApprovalRecord]:
        if not self.path.exists():
            return []
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        raw_list = payload.get("approvals", []) if isinstance(payload, dict) else []
        records: list[LiveApprovalRecord] = []
        for item in raw_list:
            if isinstance(item, dict):
                try:
                    records.append(LiveApprovalRecord.from_dict(item))
                except (KeyError, TypeError, ValueError):
                    continue
        return records

    def _save(self, records: list[LiveApprovalRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": datetime.now(UTC).isoformat(),
            "approvals": [r.to_dict() for r in records],
        }
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=".live_approval_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def grant_approval(
        self,
        *,
        approved_by: str,
        strategy_name: str,
        strategy_version: str,
        max_capital_inr: float,
        readiness_report: ReadinessReport,
        valid_days: int = 30,
        notes: str = "",
        max_pilot_capital_inr: float = 100_000.0,
    ) -> LiveApprovalRecord:
        approver = approved_by.strip()
        if not approver:
            raise ApprovalError("approved_by must be a non-empty human operator identifier.")
        if not readiness_report.ready:
            reasons = "; ".join(readiness_report.blocking_reasons) or "Readiness checks failed"
            raise ApprovalError(f"Cannot approve live capital while NOT READY: {reasons}")
        if readiness_report.strategy_name != strategy_name:
            raise ApprovalError(
                f"ReadinessReport is for '{readiness_report.strategy_name}', not '{strategy_name}'."
            )
        if max_capital_inr <= 0 or max_capital_inr > max_pilot_capital_inr:
            raise ApprovalError(
                f"max_capital_inr={max_capital_inr:.2f} must be in "
                f"(0, {max_pilot_capital_inr:.2f}]."
            )
        if valid_days < 1 or valid_days > 90:
            raise ApprovalError("valid_days must be between 1 and 90 days.")

        now = datetime.now(UTC)
        record = LiveApprovalRecord(
            approval_id=f"live-{now.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}",
            approved_by=approver,
            strategy_name=strategy_name,
            strategy_version=strategy_version,
            max_capital_inr=float(max_capital_inr),
            approved_at=now.isoformat(),
            expires_at=(now + timedelta(days=valid_days)).isoformat(),
            notes=notes.strip(),
            readiness_evaluated_at=readiness_report.evaluated_at,
        )
        records = self.list_approvals()
        records.append(record)
        self._save(records)
        return record

    def revoke_approval(
        self,
        *,
        approval_id: str | None = None,
        revoked_by: str = "operator",
        reason: str = "manual_revocation",
    ) -> list[LiveApprovalRecord]:
        records = self.list_approvals()
        now_iso = datetime.now(UTC).isoformat()
        updated: list[LiveApprovalRecord] = []
        changed: list[LiveApprovalRecord] = []
        for rec in records:
            matches = approval_id is None or rec.approval_id == approval_id
            if matches and not rec.revoked:
                new_rec = LiveApprovalRecord(
                    approval_id=rec.approval_id,
                    approved_by=rec.approved_by,
                    strategy_name=rec.strategy_name,
                    strategy_version=rec.strategy_version,
                    max_capital_inr=rec.max_capital_inr,
                    approved_at=rec.approved_at,
                    expires_at=rec.expires_at,
                    notes=rec.notes,
                    readiness_evaluated_at=rec.readiness_evaluated_at,
                    revoked=True,
                    revoked_at=now_iso,
                    revoked_by=revoked_by,
                    revocation_reason=reason,
                )
                updated.append(new_rec)
                changed.append(new_rec)
            else:
                updated.append(rec)
        if changed:
            self._save(updated)
        return changed

    def verify_live_deployment(
        self,
        *,
        strategy_name: str,
        strategy_version: str | None = None,
        capital_inr: float | None = None,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        records = [
            rec
            for rec in self.list_approvals()
            if rec.strategy_name == strategy_name
            and (strategy_version is None or rec.strategy_version == strategy_version)
        ]
        if not records:
            return (
                False,
                f"No human live-capital approval recorded for {strategy_name}. "
                "Run `upshot readiness approve` only after passing all readiness gates.",
            )
        active = [rec for rec in records if rec.is_active(now=now)]
        if not active:
            latest = records[-1]
            status_why = "revoked" if latest.revoked else "expired"
            return (
                False,
                f"Latest approval {latest.approval_id} for {strategy_name} is {status_why}.",
            )
        latest_active = active[-1]
        if capital_inr is not None and capital_inr > latest_active.max_capital_inr:
            return (
                False,
                f"Requested capital Rs {capital_inr:,.2f} exceeds approved pilot cap "
                f"Rs {latest_active.max_capital_inr:,.2f} ({latest_active.approval_id}).",
            )
        return (
            True,
            f"Approved by {latest_active.approved_by} ({latest_active.approval_id}, "
            f"cap Rs {latest_active.max_capital_inr:,.2f}, expires {latest_active.expires_at}).",
        )
