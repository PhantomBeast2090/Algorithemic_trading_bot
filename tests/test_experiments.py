"""Tests for experiment tracking and holdout contamination protection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend.marketdata.models import Candle, Interval
from backtesting.experiments import (
    ExperimentRecord,
    ExperimentStore,
    HoldoutContaminationError,
    compute_dataset_id,
)


def _sample_record(partition: str = "validation", exp_id: str = "exp1") -> ExperimentRecord:
    return ExperimentRecord(
        experiment_id=exp_id,
        strategy_name="vwap_mean_reversion",
        strategy_version="v1",
        profile="balanced",
        parameters={"deviation_pct": 0.5},
        dataset_id="abc123",
        symbols=["RELIANCE.NS"],
        timeframe="5m",
        train_period="2026-07-01..2026-07-10",
        validation_period="2026-07-11..2026-07-14",
        test_period="2026-07-15..2026-07-18",
        partition=partition,  # type: ignore[arg-type]
        cost_assumptions={"slippage_pct": 0.0005},
        execution_assumptions={"fill_mode": "next_open"},
        performance_metrics={
            "total_return_pct": 1.2,
            "sharpe": 1.1,
            "profit_factor": "1.3",
            "num_trades": 40,
        },
        risk_metrics={"mc_prob_profit": 0.6},
        validation_status="INCONCLUSIVE",
        decision_reason="Sample < 100 trades",
    )


def test_dataset_id_is_deterministic() -> None:
    t0 = datetime(2026, 7, 13, 3, 45, tzinfo=UTC)
    c1 = [Candle("A", Interval.FIVE_MINUTE, 100, 101, 99, 100, 100, t0)]
    c2 = [Candle("A", Interval.FIVE_MINUTE, 100, 101, 99, 101, 100, t0 + timedelta(minutes=5))]
    assert compute_dataset_id({"A": c1}, Interval.FIVE_MINUTE) == compute_dataset_id(
        {"A": c1}, Interval.FIVE_MINUTE
    )
    assert compute_dataset_id({"A": c1}, Interval.FIVE_MINUTE) != compute_dataset_id(
        {"A": c2}, Interval.FIVE_MINUTE
    )


def test_experiment_store_roundtrip_and_holdout_guard(tmp_path: Path) -> None:
    store = ExperimentStore(tmp_path / ".experiments")
    store.record(_sample_record(partition="validation", exp_id="val1"))
    loaded = store.get("val1")
    assert loaded is not None
    assert loaded.strategy_name == "vwap_mean_reversion"
    assert len(store.list_recent()) == 1

    # First holdout evaluation succeeds.
    store.record(_sample_record(partition="holdout", exp_id="hold1"))
    assert store.holdout_access_count("abc123", "vwap_mean_reversion") == 1

    # Second holdout evaluation on same dataset/strategy raises HoldoutContaminationError.
    with pytest.raises(HoldoutContaminationError):
        store.record(_sample_record(partition="holdout", exp_id="hold2"))
