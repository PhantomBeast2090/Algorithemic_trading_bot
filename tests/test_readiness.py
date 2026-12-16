"""Tests for Phase 5 Controlled Real-Capital Readiness and human approval gates."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agents.promotion import PromotionRegistry
from backend.config import ExecutionSettings, RiskSettings, Settings, UpstoxSettings
from backtesting.experiments import ExperimentRecord, ExperimentStore
from risk.kill_switch import KillSwitch
from risk.readiness import (
    ApprovalError,
    DeploymentStage,
    LiveApprovalManager,
    ReadinessCriteria,
    ReadinessEvaluator,
)
from strategies.registry import StrategyStatus


def _seed_passed_experiment(
    store: ExperimentStore,
    *,
    strategy_name: str = "donchian_breakout",
    strategy_version: str = "1.0.0",
    partition: str = "validation",
    num_trades: int = 120,
    profit_factor: float | str = 1.45,
    sharpe: float = 1.35,
    max_drawdown_pct: float = 6.5,
    slippage_pct: float = 0.0005,
) -> ExperimentRecord:
    rec = ExperimentRecord(
        strategy_name=strategy_name,
        strategy_version=strategy_version,
        profile="balanced",
        parameters={"entry_period": 20, "exit_period": 10},
        dataset_id="ds-phase5-test",
        symbols=["NSE_EQ|INE002A01018"],
        timeframe="5m",
        train_period="2026-01-01..2026-01-31",
        validation_period="2026-02-01..2026-02-28",
        test_period="2026-02-01..2026-02-28",
        partition=partition,  # type: ignore[arg-type]
        cost_assumptions={"slippage_pct": slippage_pct, "brokerage": "upstox"},
        execution_assumptions={"eod_square_off": True},
        performance_metrics={
            "total_return_pct": 8.4,
            "sharpe": sharpe,
            "profit_factor": profit_factor,
            "num_trades": num_trades,
        },
        risk_metrics={"max_drawdown_pct": max_drawdown_pct},
        validation_status="PASSED",
        decision_reason="Meets all validation gates",
    )
    store.record(rec)
    return rec


def _write_daily_reports(
    reports_dir: Path,
    count: int = 3,
    *,
    reconciliations_run: int = 2,
    reconciliation_drifts: int = 0,
    error_rate_pct: float = 0.5,
) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(count):
        day = f"2026-12-{10 + idx:02d}"
        payload = {
            "session_date": day,
            "closed_trades": 3,
            "reconciliations_run": reconciliations_run,
            "reconciliation_drifts": reconciliation_drifts,
            "api_health": {"error_rate_pct": error_rate_pct, "total_calls": 100},
            "alert_counts": {"INFO": 5, "WARNING": 0, "CRITICAL": 0},
        }
        (reports_dir / f"daily_{day}.json").write_text(json.dumps(payload), encoding="utf-8")


def _ready_settings(tmp_path: Path, *, sandbox: bool = True) -> Settings:
    return Settings(
        initial_capital=50_000.0,
        upstox=UpstoxSettings(
            client_id="client-123",
            client_secret="secret-123",
            sandbox=sandbox,
            sandbox_access_token="sbx-tok" if sandbox else "",
        ),
        risk=RiskSettings(
            max_position_exposure_pct=20.0,
            max_sector_exposure_pct=40.0,
            max_capital_allocation_pct=80.0,
            max_data_age_seconds=60.0,
        ),
        execution=ExecutionSettings(
            slippage_pct=0.0005,
            enforce_eod_square_off=True,
            reconcile_every_ticks=25,
            order_poll_attempts=3,
            reports_dir=str(tmp_path / ".reports"),
        ),
    )


def test_readiness_evaluator_blocks_when_prerequisites_missing(tmp_path: Path) -> None:
    store = ExperimentStore(tmp_path / ".experiments")
    promo = PromotionRegistry(tmp_path / "promotion_registry.json")
    ks = KillSwitch(tmp_path / "kill_switch.json")
    evaluator = ReadinessEvaluator(kill_switch=ks)
    cfg = _ready_settings(tmp_path)

    report = evaluator.evaluate(
        "donchian_breakout",
        strategy_version="1.0.0",
        settings=cfg,
        experiment_store=store,
        promotion_registry=promo,
        token_valid=True,
        reports_dir=tmp_path / ".reports",
    )

    assert report.ready is False
    assert report.current_stage == DeploymentStage.HISTORICAL_BACKTESTING
    assert len(report.blocking_reasons) >= 3
    by_name = {c.name: c for c in report.checks}
    assert by_name["consistent_strategy_performance"].passed is False
    assert by_name["reliable_order_reconciliation"].passed is False
    assert by_name["independent_monitoring"].passed is False


def test_readiness_passes_all_8_checks_and_enforces_human_approval(tmp_path: Path) -> None:
    store = ExperimentStore(tmp_path / ".experiments")
    _seed_passed_experiment(
        store, profit_factor="inf", num_trades=140, sharpe=1.5, max_drawdown_pct=5.2
    )
    promo = PromotionRegistry(tmp_path / "promotion_registry.json")
    promo._records["donchian_breakout"]["1.0.0"] = replace(
        promo._records["donchian_breakout"]["1.0.0"],
        status=StrategyStatus.APPROVED,
    )
    reports_dir = tmp_path / ".reports"
    _write_daily_reports(reports_dir, count=3, reconciliations_run=4, reconciliation_drifts=0)

    ks = KillSwitch(tmp_path / "kill_switch.json")
    approval_mgr = LiveApprovalManager(tmp_path / "live_approval.json")
    evaluator = ReadinessEvaluator(
        criteria=ReadinessCriteria(min_paper_sessions=3, max_pilot_capital_inr=100_000.0),
        kill_switch=ks,
    )
    cfg = _ready_settings(tmp_path, sandbox=False)

    report = evaluator.evaluate(
        "donchian_breakout",
        strategy_version="1.0.0",
        settings=cfg,
        experiment_store=store,
        promotion_registry=promo,
        approval_manager=approval_mgr,
        token_valid=True,
        reports_dir=reports_dir,
        proposed_capital_inr=25_000.0,
    )

    assert report.ready is True
    assert report.blocking_reasons == []
    assert all(item.passed for item in report.checks)
    assert len(report.checks) == 8

    # Before approval, live deployment must remain blocked.
    ok_before, reason_before = approval_mgr.verify_live_deployment(
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        capital_inr=25_000.0,
    )
    assert ok_before is False
    assert "No human live-capital approval" in reason_before

    # Grant explicit human approval within cap.
    rec = approval_mgr.grant_approval(
        approved_by="rakshan",
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        max_capital_inr=25_000.0,
        readiness_report=report,
        valid_days=14,
        notes="Passed 3 paper sessions and 140 OOS trades",
    )
    assert rec.is_active() is True

    ok_after, reason_after = approval_mgr.verify_live_deployment(
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        capital_inr=25_000.0,
    )
    assert ok_after is True
    assert "rakshan" in reason_after

    # Capital exceeding approved cap must still be blocked.
    ok_overcap, reason_overcap = approval_mgr.verify_live_deployment(
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        capital_inr=50_000.0,
    )
    assert ok_overcap is False
    assert "exceeds approved pilot cap" in reason_overcap

    # Stage advances once approval exists, and Markdown report saves cleanly.
    report_with_approval = evaluator.evaluate(
        "donchian_breakout",
        strategy_version="1.0.0",
        settings=cfg,
        experiment_store=store,
        promotion_registry=promo,
        approval_manager=approval_mgr,
        token_valid=True,
        reports_dir=reports_dir,
        proposed_capital_inr=25_000.0,
    )
    assert report_with_approval.current_stage == DeploymentStage.HUMAN_APPROVED_LIMITED_PILOT
    md_path = report_with_approval.save_markdown(tmp_path / "readiness.md")
    assert "READY FOR HUMAN APPROVAL" in md_path.read_text(encoding="utf-8")

    # Revoking approval immediately blocks live deployment again.
    revoked = approval_mgr.revoke_approval(approval_id=rec.approval_id, revoked_by="rakshan")
    assert len(revoked) == 1
    ok_revoked, reason_revoked = approval_mgr.verify_live_deployment(
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        capital_inr=25_000.0,
    )
    assert ok_revoked is False
    assert "revoked" in reason_revoked


def test_readiness_blocks_engaged_kill_switch_drifts_and_expired_approval(tmp_path: Path) -> None:
    store = ExperimentStore(tmp_path / ".experiments")
    _seed_passed_experiment(
        store, num_trades=120, profit_factor=1.5, sharpe=1.4, max_drawdown_pct=4.0
    )
    promo = PromotionRegistry(tmp_path / "promotion_registry.json")
    promo._records["donchian_breakout"]["1.0.0"] = replace(
        promo._records["donchian_breakout"]["1.0.0"],
        status=StrategyStatus.APPROVED,
    )
    reports_dir = tmp_path / ".reports"
    _write_daily_reports(reports_dir, count=3, reconciliations_run=3, reconciliation_drifts=2)

    ks = KillSwitch(tmp_path / "kill_switch.json")
    ks.engage("loss_limit_breach", triggered_by="test")
    evaluator = ReadinessEvaluator(kill_switch=ks)
    cfg = _ready_settings(tmp_path)

    report = evaluator.evaluate(
        "donchian_breakout",
        strategy_version="1.0.0",
        settings=cfg,
        experiment_store=store,
        promotion_registry=promo,
        token_valid=True,
        reports_dir=reports_dir,
    )
    assert report.ready is False
    by_name = {c.name: c for c in report.checks}
    assert by_name["reliable_order_reconciliation"].passed is False
    assert by_name["robust_risk_management"].passed is False

    mgr = LiveApprovalManager(tmp_path / "live_approval.json")
    with pytest.raises(ApprovalError, match="NOT READY"):
        mgr.grant_approval(
            approved_by="rakshan",
            strategy_name="donchian_breakout",
            strategy_version="1.0.0",
            max_capital_inr=10_000.0,
            readiness_report=report,
        )

    # Disengage kill switch and fix drifts, then verify expiration enforcement.
    ks.disengage(authorized_by="test")
    _write_daily_reports(reports_dir, count=3, reconciliations_run=3, reconciliation_drifts=0)
    ready_report = evaluator.evaluate(
        "donchian_breakout",
        strategy_version="1.0.0",
        settings=cfg,
        experiment_store=store,
        promotion_registry=promo,
        token_valid=True,
        reports_dir=reports_dir,
    )
    assert ready_report.ready is True
    rec = mgr.grant_approval(
        approved_by="rakshan",
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        max_capital_inr=10_000.0,
        readiness_report=ready_report,
        valid_days=5,
    )
    future = datetime.fromisoformat(rec.expires_at) + timedelta(minutes=1)
    if future.tzinfo is None:
        future = future.replace(tzinfo=UTC)
    ok_expired, reason_expired = mgr.verify_live_deployment(
        strategy_name="donchian_breakout",
        strategy_version="1.0.0",
        capital_inr=10_000.0,
        now=future,
    )
    assert ok_expired is False
    assert "expired" in reason_expired
