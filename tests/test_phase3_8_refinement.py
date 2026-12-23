"""Offline regression tests for Phase 3.8 Alpha Refinement & Venue Economics."""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from typer.testing import CliRunner

from agents.alpha_research.dataset import (
    PHASE37_RESEARCH_CUTOFF_UTC,
    FrozenResearchDataset,
    _bars_to_rows,
    build_aligned_panel,
)
from agents.alpha_research.hypotheses import build_feature_cache, compute_all_hypothesis_scores
from agents.alpha_research.refinement import (
    _cap_inverse_vol_weights,
    _fo_futures_round_trip_bps,
    audit_residual_alignment,
    compute_phase38_scores,
    run_phase3_8_refinement,
    simulate_refined_cnc_portfolio,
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
        v = int(volumes[i]) if volumes is not None else 900_000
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


def _synthetic_ds(
    *,
    n_days: int = 420,
    n_syms: int = 24,
    end_date: datetime = datetime(2024, 3, 15, tzinfo=UTC),
    drift_scale: float = 0.0003,
    seed: int = 21,
) -> FrozenResearchDataset:
    rng = np.random.default_rng(seed)
    days_rev: list[datetime] = []
    cur = end_date
    while len(days_rev) < n_days:
        if cur.weekday() < 5:
            days_rev.append(cur)
        cur -= timedelta(days=1)
    dates = list(reversed(days_rev))

    bench_ret = rng.normal(0.0004, 0.01, size=n_days)
    bench_c = 15000.0 * np.cumprod(1.0 + bench_ret)
    gold_c = 50.0 * np.cumprod(1.0 + rng.normal(0.0002, 0.005, size=n_days))

    syms = list(NIFTY75_UNIVERSE[:n_syms])
    univ: dict[str, list[Candle]] = {}
    for j, sym in enumerate(syms):
        beta = 0.7 + 0.03 * (j % 10)
        # Assign clear monotonic idiosyncratic drift across symbols
        alpha_i = drift_scale * ((j - n_syms / 2.0) / max(1.0, n_syms / 2.0))
        idio = rng.normal(alpha_i, 0.011, size=n_days)
        rets = beta * bench_ret + idio
        c = (400.0 + 30.0 * j) * np.cumprod(1.0 + rets)
        vols = rng.integers(1_000_000, 4_000_000, size=n_days)
        univ[sym] = _make_candles(sym, dates, c, vols)

    return FrozenResearchDataset(
        universe_candles=univ,
        benchmark_candles=_make_candles("^NSEI", dates, bench_c),
        safe_haven_candles=_make_candles("GOLDBEES.NS", dates, gold_c),
        sector_index_candles={},
        cutoff_utc=PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        dataset_sha256=f"synth38_{n_days}_{n_syms}",
    )


def test_phase38_strict_causality() -> None:
    ds1 = _synthetic_ds(n_days=380, n_syms=24, seed=7)
    t_cut = 320

    univ2: dict[str, list[Candle]] = {}
    for sym, bars in ds1.universe_candles.items():
        univ2[sym] = [
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open * (3.2 if i > t_cut else 1.0),
                high=b.high * (3.2 if i > t_cut else 1.0),
                low=b.low * (3.2 if i > t_cut else 1.0),
                close=b.close * (3.2 if i > t_cut else 1.0),
                volume=b.volume * (12 if i > t_cut else 1),
            )
            for i, b in enumerate(bars)
        ]

    ds2 = FrozenResearchDataset(
        universe_candles=univ2,
        benchmark_candles=ds1.benchmark_candles,
        safe_haven_candles=ds1.safe_haven_candles,
        sector_index_candles={},
        cutoff_utc=ds1.cutoff_utc,
        dataset_sha256="mutated",
    )

    p1 = build_aligned_panel(ds1)
    p2 = build_aligned_panel(ds2)
    s1 = compute_phase38_scores(p1)
    s2 = compute_phase38_scores(p2)

    for hid, arr1 in s1.items():
        np.testing.assert_allclose(
            arr1[: t_cut + 1],
            s2[hid][: t_cut + 1],
            rtol=1e-12,
            atol=1e-12,
            equal_nan=True,
            err_msg=f"Lookahead leakage in Phase 3.8 factor {hid}",
        )


def test_intercept_fix_restores_idiosyncratic_drift() -> None:
    # Strong idiosyncratic drift (+0.3%/day top vs -0.3%/day bottom) over 420 bars
    ds = _synthetic_ds(n_days=420, n_syms=24, drift_scale=0.0035, seed=19)
    panel = build_aligned_panel(ds)
    fc = build_feature_cache(panel)
    p37 = compute_all_hypothesis_scores(panel, fc)
    scores = compute_phase38_scores(panel, fc, p37)

    # Evaluate alignment at steady-state bars >= 260
    mask = np.zeros(len(panel.dates), dtype=bool)
    mask[260:] = True
    panel.split_masks["TRAIN"] = mask
    panel.split_masks["VALIDATION"] = np.zeros(len(panel.dates), dtype=bool)
    audit = audit_residual_alignment(panel, fc, scores)

    # Zero-intercept R01/R03 and OOS-beta R02 capture true 6m/12m drift cleanly
    # (negatively correlated with -ret_10d since persistent drift stocks also rose recently)
    assert audit["R01_NOINT_RESID_MOM_6M"]["vs_ret_126d"] > 0.45
    assert audit["R02_OOS_BETA_RESID_MOM_6M"]["vs_ret_126d"] > 0.40
    assert audit["R03_NOINT_RESID_MOM_12_1"]["vs_ret_252_21d"] > 0.45
    assert audit["R01_NOINT_RESID_MOM_6M"]["vs_neg_ret_10d"] < 0.15
    assert audit["R03_NOINT_RESID_MOM_12_1"]["vs_neg_ret_10d"] < 0.15
    # Contrasted with Phase 3.7 intercept OLS H03 which flips to +ret reversal
    assert audit["H03_RESID_MOM_CAPM_SEC"]["vs_neg_ret_10d"] > 0.50


def test_track2_overlays_turnover_weights_gold() -> None:
    ds = _synthetic_ds(n_days=360, n_syms=25, drift_scale=0.0005, seed=31)
    panel = build_aligned_panel(ds)
    fc = build_feature_cache(panel)
    scores = compute_phase38_scores(panel, fc)

    # Force HIGH_VOL_STRESS on middle dates so breadth/stress gold overlay activates cleanly
    for t in range(210, 290):
        panel.regimes[t] = "HIGH_VOL_STRESS"
    mask = np.zeros(len(panel.dates), dtype=bool)
    mask[205 : len(panel.dates) - 25] = True

    res_raw = simulate_refined_cnc_portfolio(
        scores["R01_NOINT_RESID_MOM_6M"],
        panel,
        fc,
        mode="raw_eqw",
        split_name="TEST",
        split_mask=mask,
        horizon=20,
        dataset=ds,
    )
    res_band = simulate_refined_cnc_portfolio(
        scores["R01_NOINT_RESID_MOM_6M"],
        panel,
        fc,
        mode="band_hysteresis",
        split_name="TEST",
        split_mask=mask,
        horizon=20,
        dataset=ds,
    )
    res_gold = simulate_refined_cnc_portfolio(
        scores["R01_NOINT_RESID_MOM_6M"],
        panel,
        fc,
        mode="band_inv_vol_breadth_gold",
        split_name="TEST",
        split_mask=mask,
        horizon=20,
        dataset=ds,
    )

    assert res_band["avg_turnover_pct"] <= res_raw["avg_turnover_pct"]
    assert res_gold["gold_active_rebalances"] >= 1

    w = _cap_inverse_vol_weights(np.array([0.05] * 2 + [0.60] * 13))
    assert abs(float(np.sum(w)) - 1.0) < 1e-6
    assert float(np.max(w)) <= 0.120001
    assert float(np.min(w)) >= 0.029999


def test_fo_cost_and_end_to_end_cli_dashboard(tmp_path: Path) -> None:
    fo_bps = _fo_futures_round_trip_bps(notional_inr=600_000.0, slippage_bps=5.0)
    assert 11.0 < fo_bps < 16.0  # ~0.02% sell STT + 10bps slip + ₹40+GST + NSE txn

    ds = _synthetic_ds(
        n_days=1420,
        n_syms=25,
        end_date=datetime(2025, 6, 30, tzinfo=UTC),
        drift_scale=0.0004,
        seed=88,
    )
    ds_path = tmp_path / "ds38.json"
    ds_payload = {
        "cutoff_utc": PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        "universe": {s: _bars_to_rows(b) for s, b in sorted(ds.universe_candles.items())},
        "benchmark": _bars_to_rows(ds.benchmark_candles),
        "safe_haven": _bars_to_rows(ds.safe_haven_candles),
        "sectors": {},
        "split_anomalies_repaired": {},
        "dataset_sha256": "synth1420",
    }
    ds_path.write_text(json.dumps(ds_payload), encoding="utf-8")

    out1 = tmp_path / "r38_1.json"
    out2 = tmp_path / "r38_2.json"
    res1 = run_phase3_8_refinement(dataset_path=ds_path, output_path=out1)
    res2 = run_phase3_8_refinement(dataset_path=ds_path, output_path=out2)

    assert res1["output_sha256"] == res2["output_sha256"]
    assert res1["holdout_locked_out"] is True
    assert "H04_ST_REVERSAL_5D_h5" in res1["venue_economics"]["breakeven_analysis"]
    assert "H04_ST_REVERSAL_5D" in res1["venue_economics"]["mis_intraday_1d"]["factors"]

    runner = CliRunner()
    cli_out = tmp_path / "r38_cli.json"
    cli_res = runner.invoke(
        app,
        [
            "alpha-refine",
            "--dataset",
            str(ds_path),
            "--output",
            str(cli_out),
            "--json-summary",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert json.loads(cli_res.output)["output_sha256"] == res1["output_sha256"]

    cfg = DashboardConfig(port=0, phase38_report_path=out1)
    srv = create_dashboard_server(cfg)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/research/phase38", timeout=5
        ) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["available"] is True
            assert data["report"]["output_sha256"] == res1["output_sha256"]
    finally:
        srv.shutdown()
        srv.server_close()
