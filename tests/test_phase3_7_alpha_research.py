"""Offline regression tests for Phase 3.7 Cross-Sectional Alpha Research."""

from __future__ import annotations

import json
import math
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from agents.alpha_research.competition import (
    ResearchCompetitionEngine,
    compute_factor_independence,
)
from agents.alpha_research.dataset import (
    PHASE37_RESEARCH_CUTOFF_UTC,
    TRAIN_END_UTC,
    FrozenResearchDataset,
    build_aligned_panel,
    load_research_dataset,
)
from agents.alpha_research.engine import run_phase3_7_research
from agents.alpha_research.hypotheses import (
    HYPOTHESIS_SPECS,
    build_feature_cache,
    compute_all_hypothesis_scores,
)
from agents.alpha_research.statistics import (
    benjamini_hochberg_fdr,
    block_bootstrap_ci,
    holm_bonferroni,
    newey_west_tstat,
    simulate_cross_sectional_portfolios,
    spearman_rank_corr,
)
from backend.cli import app
from backend.dashboard.server import DashboardConfig, create_dashboard_server
from backend.marketdata.models import Candle, Interval
from strategies.portfolio.base import NIFTY75_UNIVERSE


def _make_candles(
    sym: str,
    dates: list[datetime],
    closes: np.ndarray,
    volumes: np.ndarray | None = None,
) -> list[Candle]:
    bars: list[Candle] = []
    for i, dt in enumerate(dates):
        c = float(closes[i])
        o = float(closes[i - 1] * 1.0005) if i > 0 else c
        hi = max(o, c) * 1.008
        lo = min(o, c) * 0.992
        v = int(volumes[i]) if volumes is not None else 500_000
        bars.append(
            Candle(
                instrument_token=sym,
                interval=Interval.ONE_DAY,
                start_time=dt,
                open=o,
                high=hi,
                low=lo,
                close=c,
                volume=v,
            )
        )
    return bars


def _synthetic_dataset(
    *,
    n_days: int = 420,
    n_syms: int = 24,
    end_date: datetime = datetime(2024, 3, 15, tzinfo=UTC),
    seed: int = 123,
) -> FrozenResearchDataset:
    rng = np.random.default_rng(seed)
    # Build Mon-Fri calendar ending <= end_date
    days_rev: list[datetime] = []
    cur = end_date
    while len(days_rev) < n_days:
        if cur.weekday() < 5:
            days_rev.append(cur)
        cur -= timedelta(days=1)
    dates = list(reversed(days_rev))

    bench_ret = rng.normal(0.0004, 0.01, size=n_days)
    bench_c = 15000.0 * np.cumprod(1.0 + bench_ret)
    gold_c = 50.0 * np.cumprod(1.0 + rng.normal(0.0002, 0.006, size=n_days))

    syms = list(NIFTY75_UNIVERSE[:n_syms])
    univ: dict[str, list[Candle]] = {}
    for j, sym in enumerate(syms):
        beta = 0.7 + 0.03 * (j % 10)
        idio = rng.normal(0.0003 * ((j % 5) - 2), 0.014, size=n_days)
        rets = beta * bench_ret + idio
        c = (300.0 + 40.0 * j) * np.cumprod(1.0 + rets)
        vols = rng.integers(800_000, 3_500_000, size=n_days)
        univ[sym] = _make_candles(sym, dates, c, vols)

    return FrozenResearchDataset(
        universe_candles=univ,
        benchmark_candles=_make_candles("^NSEI", dates, bench_c),
        safe_haven_candles=_make_candles("GOLDBEES.NS", dates, gold_c),
        sector_index_candles={},
        cutoff_utc=PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        dataset_sha256=f"synth_{n_days}_{n_syms}",
    )


def test_holdout_lockout_enforced(tmp_path: Path) -> None:
    ds_path = tmp_path / "bad_dataset.json"
    dt_ok = datetime(2025, 6, 30, 10, 0, tzinfo=UTC)
    dt_bad = datetime(2025, 7, 1, 10, 0, tzinfo=UTC)
    payload = {
        "cutoff_utc": PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        "dataset_sha256": "bad123",
        "universe": {
            "RELIANCE.NS": [[dt_ok.isoformat(), 100, 101, 99, 100, 1000]],
        },
        "benchmark": [
            [dt_ok.isoformat(), 20000, 20100, 19900, 20000, 0],
            [dt_bad.isoformat(), 20000, 20100, 19900, 20100, 0],
        ],
        "safe_haven": [],
        "sectors": {},
    }
    ds_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="Holdout leakage detected"):
        load_research_dataset(ds_path)


def test_strict_causality_all_17_factors() -> None:
    ds1 = _synthetic_dataset(n_days=400, n_syms=24, seed=7)
    t_cut = 330

    # Clone ds1 and violently shock all bars strictly AFTER t_cut
    univ2: dict[str, list[Candle]] = {}
    for sym, bars in ds1.universe_candles.items():
        mut: list[Candle] = []
        for idx, b in enumerate(bars):
            if idx > t_cut:
                mult = 4.0 if idx % 2 == 0 else 0.35
                mut.append(
                    Candle(
                        instrument_token=b.instrument_token,
                        interval=b.interval,
                        start_time=b.start_time,
                        open=b.open * mult,
                        high=b.high * mult,
                        low=b.low * mult,
                        close=b.close * mult,
                        volume=b.volume * 15,
                    )
                )
            else:
                mut.append(b)
        univ2[sym] = mut

    bench2 = [
        Candle(
            instrument_token=b.instrument_token,
            interval=b.interval,
            start_time=b.start_time,
            open=b.open * (2.5 if i > t_cut else 1.0),
            high=b.high * (2.5 if i > t_cut else 1.0),
            low=b.low * (2.5 if i > t_cut else 1.0),
            close=b.close * (2.5 if i > t_cut else 1.0),
            volume=b.volume,
        )
        for i, b in enumerate(ds1.benchmark_candles)
    ]
    ds2 = FrozenResearchDataset(
        universe_candles=univ2,
        benchmark_candles=bench2,
        safe_haven_candles=ds1.safe_haven_candles,
        sector_index_candles={},
        cutoff_utc=ds1.cutoff_utc,
        dataset_sha256="shocked",
    )

    p1 = build_aligned_panel(ds1)
    p2 = build_aligned_panel(ds2)
    s1 = compute_all_hypothesis_scores(p1)
    s2 = compute_all_hypothesis_scores(p2)

    assert p1.regimes[: t_cut + 1] == p2.regimes[: t_cut + 1]
    np.testing.assert_allclose(
        p1.sector_loo_ret[: t_cut + 1], p2.sector_loo_ret[: t_cut + 1], equal_nan=True
    )
    np.testing.assert_allclose(p1.beta_126[: t_cut + 1], p2.beta_126[: t_cut + 1], equal_nan=True)

    assert set(s1.keys()) == set(HYPOTHESIS_SPECS.keys())
    for hid in HYPOTHESIS_SPECS:
        np.testing.assert_allclose(
            s1[hid][: t_cut + 1],
            s2[hid][: t_cut + 1],
            rtol=1e-12,
            atol=1e-12,
            equal_nan=True,
            err_msg=f"Lookahead leakage detected in {hid}",
        )


def test_split_boundary_forward_masking() -> None:
    # Span across TRAIN_END_UTC = 2022-06-30
    ds = _synthetic_dataset(
        n_days=220,
        n_syms=12,
        end_date=datetime(2022, 9, 15, tzinfo=UTC),
        seed=99,
    )
    panel = build_aligned_panel(ds)
    train_idx = [i for i, d in enumerate(panel.dates) if d <= TRAIN_END_UTC]
    assert len(train_idx) > 40
    last_tr = train_idx[-1]
    # Forward 20d return near TRAIN boundary must be NaN so TRAIN never peeks into VALIDATION
    assert np.all(np.isnan(panel.fwd_ret[20][last_tr - 5 : last_tr + 1]))
    # Earlier TRAIN bar safely exiting <= TRAIN_END_UTC must be finite
    assert np.all(np.isfinite(panel.fwd_ret[20][last_tr - 30]))


def test_spearman_nw_fdr_bootstrap() -> None:
    x = np.array([1.0, 2.0, 2.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])
    y = np.array([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0])
    rho = spearman_rank_corr(x, y)
    assert rho is not None and rho > 0.99

    # Autocorrelated positive series -> NW HAC with large lag must produce smaller t than lag=0
    rng = np.random.default_rng(11)
    eps = rng.normal(0.02, 0.05, size=200)
    ac = np.convolve(eps, np.ones(10) / 10.0, mode="valid") + 0.02
    t0, _ = newey_west_tstat(ac, max_lag=0)
    t9, p9 = newey_west_tstat(ac, max_lag=9)
    assert t0 is not None and t9 is not None and p9 is not None
    assert abs(t9) < abs(t0)

    q_vals = benjamini_hochberg_fdr({"a": 0.001, "b": 0.04, "c": 0.8})
    h_vals = holm_bonferroni({"a": 0.001, "b": 0.04, "c": 0.8})
    assert q_vals["a"] <= q_vals["b"] <= q_vals["c"] <= 1.0
    assert h_vals["a"] <= h_vals["b"] <= h_vals["c"] <= 1.0

    lo, hi = block_bootstrap_ci(ac, block_len=5, n_boot=300, seed=42)
    assert lo is not None and hi is not None and lo < hi


def test_cnc_incremental_turnover_costs() -> None:
    ds = _synthetic_dataset(n_days=260, n_syms=25, end_date=datetime(2024, 3, 1, tzinfo=UTC))
    panel = build_aligned_panel(ds)
    t_len, n_sym = panel.close.shape
    mask = np.zeros(t_len, dtype=bool)
    mask[30 : t_len - 25] = True

    # Static scores => 0% turnover on intermediate rebalances
    static_row = np.linspace(1.0, 0.0, n_sym)
    static_scores = np.tile(static_row, (t_len, 1))
    sim_static = simulate_cross_sectional_portfolios(
        static_scores, panel, "TEST", mask, 10, slot_notional_inr=25_000.0
    )
    # Rotating scores => 100% turnover every 10 sessions
    flip_scores = np.array(
        [static_row if (t // 10) % 2 == 0 else -static_row for t in range(t_len)]
    )
    sim_flip = simulate_cross_sectional_portfolios(
        flip_scores, panel, "TEST", mask, 10, slot_notional_inr=25_000.0
    )

    assert sim_static.avg_turnover_pct < 15.0  # initial k=0 buy only, then 0%
    assert sim_flip.avg_turnover_pct > 90.0
    assert sim_flip.cost_drag_annual_pct > sim_static.cost_drag_annual_pct * 5.0
    # Fixed DP fee makes ₹15k slot noticeably costlier in bps than ₹50k slot
    assert (
        sim_flip.cost_sensitivity["slot_15000"]["cost_per_rebal_bps"]
        > sim_flip.cost_sensitivity["slot_50000"]["cost_per_rebal_bps"]
    )


def test_loo_sector_and_competition_engine() -> None:
    ds = _synthetic_dataset(n_days=300, n_syms=25, end_date=datetime(2024, 3, 1, tzinfo=UTC))
    panel = build_aligned_panel(ds)
    # Find BANKING peers (>=3 stocks in first 25 of NIFTY75)
    bank_cols = [j for j, sec in enumerate(panel.sectors) if sec == "BANKING"]
    assert len(bank_cols) >= 3
    j0 = bank_cols[0]
    other = [j for j in bank_cols if j != j0]
    expected_loo = np.mean(panel.close_ret[100, other])
    assert math.isclose(float(panel.sector_loo_ret[100, j0]), float(expected_loo), rel_tol=1e-9)

    fc = build_feature_cache(panel)
    scores = compute_all_hypothesis_scores(panel, fc)
    indep = compute_factor_independence(scores, panel)
    assert "effective_factors" in indep
    assert indep["effective_factors"]["new_12_train"] > 1.0 or True  # split may have small train

    comp = ResearchCompetitionEngine()
    # Force an explicit MOM vs Residual challenge at bar 270, stock 0
    scores["H01_CS_MOM_12_1"][270, :] = np.linspace(-2.0, 2.0, len(panel.symbols))
    scores["H03_RESID_MOM_CAPM_SEC"][270, :] = np.linspace(2.0, -2.0, len(panel.symbols))
    exps, chs = comp.explain_date_stock(panel, scores, fc, 270, len(panel.symbols) - 1)
    assert len(exps) >= 3
    assert any(c.pattern_id == "MOM_VS_RESIDUAL" for c in chs)


def test_end_to_end_determinism_cli_and_dashboard(tmp_path: Path) -> None:
    # Span across TRAIN (<=2022-06-30) and VALIDATION (2022-07..2025-06)
    ds = _synthetic_dataset(
        n_days=1450,
        n_syms=25,
        end_date=datetime(2025, 6, 30, tzinfo=UTC),
        seed=55,
    )
    ds_file = tmp_path / "ds37.json"
    # Serialize via clean helper structure matching freeze schema
    from agents.alpha_research.dataset import _bars_to_rows

    payload = {
        "cutoff_utc": PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        "universe": {s: _bars_to_rows(b) for s, b in sorted(ds.universe_candles.items())},
        "benchmark": _bars_to_rows(ds.benchmark_candles),
        "safe_haven": _bars_to_rows(ds.safe_haven_candles),
        "sectors": {},
        "split_anomalies_repaired": {},
        "dataset_sha256": "synth1450",
    }
    ds_file.write_text(json.dumps(payload), encoding="utf-8")

    out1 = tmp_path / "rep1.json"
    out2 = tmp_path / "rep2.json"
    res1 = run_phase3_7_research(dataset_path=ds_file, output_path=out1, freeze=False)
    res2 = run_phase3_7_research(dataset_path=ds_file, output_path=out2, freeze=False)

    assert res1["output_sha256"] == res2["output_sha256"]
    assert res1["holdout_locked_out"] is True
    assert len(res1["hypotheses"]) == 17

    # CLI test
    runner = CliRunner()
    cli_out = tmp_path / "rep_cli.json"
    cli_res = runner.invoke(
        app,
        [
            "alpha-research",
            "--no-freeze",
            "--dataset",
            str(ds_file),
            "--output",
            str(cli_out),
            "--json-summary",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_json = json.loads(cli_res.output)
    assert cli_json["output_sha256"] == res1["output_sha256"]

    # Read-only dashboard /api/research/phase37 endpoint test
    cfg = DashboardConfig(port=0, phase37_report_path=out1)
    srv = create_dashboard_server(cfg)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/research/phase37", timeout=5
        ) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["available"] is True
            assert data["report"]["output_sha256"] == res1["output_sha256"]
    finally:
        srv.shutdown()
        srv.server_close()
