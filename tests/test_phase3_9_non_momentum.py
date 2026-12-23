"""Offline regression tests for Phase 3.9 Orthogonal Non-Momentum Alpha Discovery."""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from typer.testing import CliRunner

from agents.alpha_research.contracts import ResearchStatus
from agents.alpha_research.dataset import (
    PHASE37_RESEARCH_CUTOFF_UTC,
    FrozenResearchDataset,
    _bars_to_rows,
    build_aligned_panel,
)
from agents.alpha_research.hypotheses import build_feature_cache
from agents.alpha_research.non_momentum import (
    NON_MOMENTUM_IDS,
    UNAVAILABLE_FUNDAMENTAL_IDS,
    compute_non_momentum_scores,
    run_phase3_9_non_momentum,
)
from backend.cli import app
from backend.dashboard.server import DashboardConfig, create_dashboard_server
from backend.marketdata.models import Candle, Interval
from strategies.portfolio.base import NIFTY75_UNIVERSE


def _make_candles_with_gaps(
    sym: str,
    dates: list[datetime],
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
) -> list[Candle]:
    bars: list[Candle] = []
    for i, dt in enumerate(dates):
        bars.append(
            Candle(
                instrument_token=sym,
                interval=Interval.ONE_DAY,
                start_time=dt,
                open=float(opens[i]),
                high=float(highs[i]),
                low=float(lows[i]),
                close=float(closes[i]),
                volume=int(volumes[i]),
            )
        )
    return bars


def _synthetic_ds(
    *,
    n_days: int = 1420,
    n_syms: int = 25,
    end_date: datetime = datetime(2025, 6, 30, tzinfo=UTC),
    seed: int = 39,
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
        idio = rng.normal(0.0001 * ((j % 5) - 2), 0.012, size=n_days)
        rets = beta * bench_ret + idio
        c = (300.0 + 25.0 * j) * np.cumprod(1.0 + rets)
        o = np.empty_like(c)
        o[0] = c[0]
        o[1:] = c[:-1] * (1.0 + rng.normal(0.0, 0.002, size=n_days - 1))
        hi = np.maximum(o, c) * (1.0 + rng.uniform(0.002, 0.012, size=n_days))
        lo = np.minimum(o, c) * (1.0 - rng.uniform(0.002, 0.012, size=n_days))
        vols = rng.integers(800_000, 3_500_000, size=n_days)
        univ[sym] = _make_candles_with_gaps(sym, dates, o, hi, lo, c, vols)

    b_candles = _make_candles_with_gaps(
        "^NSEI",
        dates,
        bench_c * 0.999,
        bench_c * 1.005,
        bench_c * 0.995,
        bench_c,
        np.full(n_days, 100),
    )
    g_candles = _make_candles_with_gaps(
        "GOLDBEES.NS",
        dates,
        gold_c * 0.999,
        gold_c * 1.004,
        gold_c * 0.996,
        gold_c,
        np.full(n_days, 500_000),
    )
    return FrozenResearchDataset(
        universe_candles=univ,
        benchmark_candles=b_candles,
        safe_haven_candles=g_candles,
        sector_index_candles={},
        cutoff_utc=PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        dataset_sha256=f"test_p39_{n_days}_{n_syms}",
    )


def _dump_ds(ds: FrozenResearchDataset, path: Path) -> None:
    payload = {
        "cutoff_utc": ds.cutoff_utc,
        "universe": {s: _bars_to_rows(b) for s, b in sorted(ds.universe_candles.items())},
        "benchmark": _bars_to_rows(ds.benchmark_candles),
        "safe_haven": _bars_to_rows(ds.safe_haven_candles),
        "sectors": {},
        "split_anomalies_repaired": {},
        "dataset_sha256": ds.dataset_sha256,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_zero_lookahead_shock_non_momentum() -> None:
    ds_base = _synthetic_ds(n_days=720, n_syms=24, seed=11)
    p_base = build_aligned_panel(ds_base)
    fc_base = build_feature_cache(p_base)
    sc_base = compute_non_momentum_scores(p_base, fc_base)

    # Corrupt all bars strictly after t0 across prices and volumes
    t0 = 400
    univ2: dict[str, list[Candle]] = {}
    for sym, bars in ds_base.universe_candles.items():
        univ2[sym] = [
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open * (3.1 if i > t0 else 1.0),
                high=b.high * (3.4 if i > t0 else 1.0),
                low=b.low * (2.8 if i > t0 else 1.0),
                close=b.close * (3.2 if i > t0 else 1.0),
                volume=b.volume * (10 if i > t0 else 1),
            )
            for i, b in enumerate(bars)
        ]

    b2 = [
        Candle(
            instrument_token=b.instrument_token,
            interval=b.interval,
            start_time=b.start_time,
            open=b.open * (0.4 if i > t0 else 1.0),
            high=b.high * (0.4 if i > t0 else 1.0),
            low=b.low * (0.4 if i > t0 else 1.0),
            close=b.close * (0.4 if i > t0 else 1.0),
            volume=b.volume,
        )
        for i, b in enumerate(ds_base.benchmark_candles)
    ]

    ds_shock = FrozenResearchDataset(
        universe_candles=univ2,
        benchmark_candles=b2,
        safe_haven_candles=ds_base.safe_haven_candles,
        sector_index_candles={},
        cutoff_utc=ds_base.cutoff_utc,
        dataset_sha256="mutated_p39",
    )
    p_shock = build_aligned_panel(ds_shock)
    fc_shock = build_feature_cache(p_shock)
    sc_shock = compute_non_momentum_scores(p_shock, fc_shock)

    for nid in NON_MOMENTUM_IDS:
        a = sc_base[nid][: t0 + 1]
        b = sc_shock[nid][: t0 + 1]
        np.testing.assert_allclose(a, b, atol=1e-12, rtol=1e-12, equal_nan=True)


def test_non_momentum_mathematical_identities_and_zero_volume_guard() -> None:
    ds = _synthetic_ds(n_days=600, n_syms=24, seed=42)
    syms = sorted(ds.universe_candles.keys())

    def _replace(sym: str, fn) -> None:
        bars = ds.universe_candles[sym]
        ds.universe_candles[sym] = [fn(i, b) for i, b in enumerate(bars)]

    n_bars = len(ds.universe_candles[syms[0]])

    # sym[0]: strong positive overnight gaps + negative intraday returns (N01 high)
    _replace(
        syms[0],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.close * 1.015,
                high=b.close * 1.018,
                low=b.close * 0.997,
                close=b.close,
                volume=b.volume,
            )
            if i >= n_bars - 40
            else b
        ),
    )
    # sym[1]: negative overnight gaps + positive intraday returns (N01 low)
    _replace(
        syms[1],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.close * 0.985,
                high=b.close * 1.003,
                low=b.close * 0.982,
                close=b.close,
                volume=b.volume,
            )
            if i >= n_bars - 40
            else b
        ),
    )
    # sym[2]: zero-volume missing stretch in last 4 days (17 >= 15 valid) -> N02/N07 stay finite
    _replace(
        syms[2],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=0,
            )
            if i >= n_bars - 4
            else b
        ),
    )
    # sym[3]: upper-range high-volume closes vs sym[4]: lower-range high-volume closes (N06 CLV)
    _replace(
        syms[3],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open,
                high=max(b.open, b.close) * 1.002,
                low=min(b.open, b.close) * 0.985,
                close=max(b.open, b.close) * 1.0019,
                volume=5_000_000,
            )
            if i >= n_bars - 30
            else b
        ),
    )
    _replace(
        syms[4],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open,
                high=max(b.open, b.close) * 1.018,
                low=min(b.open, b.close) * 0.998,
                close=min(b.open, b.close) * 0.9981,
                volume=5_000_000,
            )
            if i >= n_bars - 30
            else b
        ),
    )
    # sym[5]: sharp seasonal gain in [T-252 .. T-231] vs sym[6] seasonal drop (N03)
    s_idx = n_bars - 1 - 252
    e_idx = s_idx + 21
    base_p5 = ds.universe_candles[syms[5]][s_idx].close
    base_p6 = ds.universe_candles[syms[6]][s_idx].close
    _replace(
        syms[5],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=base_p5 * 1.44,
                high=base_p5 * 1.46,
                low=base_p5 * 1.43,
                close=base_p5 * 1.45,
                volume=b.volume,
            )
            if i == e_idx
            else b
        ),
    )
    _replace(
        syms[6],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=base_p6 * 0.66,
                high=base_p6 * 0.67,
                low=base_p6 * 0.64,
                close=base_p6 * 0.65,
                volume=b.volume,
            )
            if i == e_idx
            else b
        ),
    )
    # sym[7]: huge positive lottery spike -> higher skewness -> LOWER N08 (-skew)
    sp_idx = n_bars - 10
    prev_c7 = ds.universe_candles[syms[7]][sp_idx - 1].close
    _replace(
        syms[7],
        lambda i, b: (
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open,
                high=prev_c7 * 1.40,
                low=b.low,
                close=prev_c7 * 1.38,
                volume=b.volume,
            )
            if i == sp_idx
            else (
                Candle(
                    instrument_token=b.instrument_token,
                    interval=b.interval,
                    start_time=b.start_time,
                    open=b.open,
                    high=b.high,
                    low=prev_c7 * 0.99,
                    close=prev_c7,
                    volume=b.volume,
                )
                if i == sp_idx + 1
                else b
            )
        ),
    )

    panel = build_aligned_panel(ds)
    fc = build_feature_cache(panel)
    scores = compute_non_momentum_scores(panel, fc)
    col = {s: idx for idx, s in enumerate(panel.symbols)}

    for nid in NON_MOMENTUM_IDS:
        mat = scores[nid]
        assert not np.any(np.isinf(mat)), f"{nid} emitted infinite values"

    assert float(scores["N01_OVN_INTRADAY_DECOMP"][-1, col[syms[0]]]) > float(
        scores["N01_OVN_INTRADAY_DECOMP"][-1, col[syms[1]]]
    )
    assert bool(np.isfinite(scores["N02_AMIHUD_ILLIQUIDITY"][-1, col[syms[2]]]))
    assert bool(np.isfinite(scores["N07_VOLUME_STABILITY_TURNOVER"][-1, col[syms[2]]]))
    assert float(scores["N06_CLV_VOLUME_FLOW"][-1, col[syms[3]]]) > float(
        scores["N06_CLV_VOLUME_FLOW"][-1, col[syms[4]]]
    )
    assert float(scores["N03_SEASONAL_SAME_CAL_MONTH"][-1, col[syms[5]]]) > float(
        scores["N03_SEASONAL_SAME_CAL_MONTH"][-1, col[syms[6]]]
    )
    assert float(scores["N08_IDIO_SKEW_REV"][-1, col[syms[7]]]) < 0.0


def test_phase3_9_end_to_end_determinism_holdout_lock_and_data_gap(tmp_path: Path) -> None:
    ds = _synthetic_ds(n_days=1420, n_syms=25, seed=77)
    ds_path = tmp_path / "frozen_ds.json"
    _dump_ds(ds, ds_path)

    rp1 = tmp_path / "p39_r1.json"
    rp2 = tmp_path / "p39_r2.json"

    res1 = run_phase3_9_non_momentum(dataset_path=ds_path, report_path=rp1, persist=True)
    res2 = run_phase3_9_non_momentum(dataset_path=ds_path, report_path=rp2, persist=True)

    assert res1["output_sha256"] == res2["output_sha256"]
    assert res1["holdout_locked_out"] is True
    assert datetime.fromisoformat(res1["cutoff_utc"]) <= PHASE37_RESEARCH_CUTOFF_UTC

    for uid in UNAVAILABLE_FUNDAMENTAL_IDS:
        assert res1["classifications"][uid]["status"] == str(ResearchStatus.REQUIRES_MORE_DATA)

    assert "raw_eqw" in res1["n02_stress_10bps"]
    assert "band_hysteresis" in res1["n02_stress_10bps"]
    assert "effective_factors" in res1["orthogonality_audit"]
    assert "corr_vs_neg_log_rupee_vol" in res1["n02_size_survivorship_audit"]
    assert "q5_next50_share_pct" in res1["n02_size_survivorship_audit"]
    assert "sub_universe_ic_30d" in res1["n02_size_survivorship_audit"]

    parsed = json.loads(rp1.read_text(encoding="utf-8"))
    assert parsed["output_sha256"] == res1["output_sha256"]


def test_phase3_9_cli_and_dashboard_read_only(tmp_path: Path) -> None:
    ds = _synthetic_ds(n_days=1420, n_syms=24, seed=91)
    ds_path = tmp_path / "frozen_ds.json"
    _dump_ds(ds, ds_path)
    rp_path = tmp_path / "phase3_9_non_momentum.json"

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["alpha-nonmom", "--dataset", str(ds_path), "--report", str(rp_path)],
    )
    assert result.exit_code == 0, result.output
    assert "Phase 3.9 Orthogonal Non-Momentum" in result.output
    assert rp_path.exists()

    cfg = DashboardConfig(port=0, phase39_report_path=rp_path)
    server = create_dashboard_server(cfg)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/research/phase39", timeout=5.0
        ) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["available"] is True
            assert data["report"]["holdout_locked_out"] is True

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as html_resp:
            html = html_resp.read().decode("utf-8")
            assert "phase39Panel" in html
            assert "/api/research/phase39" in html
    finally:
        server.shutdown()
        server.server_close()
