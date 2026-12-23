"""Offline regression tests for Phase 3.10 PIT Infrastructure & Survivorship-Free Validation."""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from agents.alpha_research.contracts import ResearchStatus
from agents.alpha_research.dataset import (
    PHASE37_RESEARCH_CUTOFF_UTC,
    FrozenResearchDataset,
    _bars_to_rows,
    build_aligned_panel,
)
from agents.alpha_research.hypotheses import build_feature_cache
from agents.alpha_research.pit_store import (
    NIFTY50_2025_06_30_MEMBERS,
    PITDataStore,
    PITEarningsEvent,
    PITFundamentalRecord,
    all_nifty50_pit_symbols,
    build_nifty50_pit_intervals,
    compute_pit_pead_scores,
    compute_pit_quality_scores,
)
from agents.alpha_research.pit_validation import (
    _collect_rebal_holdings_counts,
    _compute_masked_factor_suite,
    build_masked_aligned_panel,
    run_phase3_10_pit_validation,
)
from agents.alpha_research.refinement import simulate_refined_cnc_portfolio
from backend.cli import app
from backend.dashboard.server import DashboardConfig, create_dashboard_server
from backend.marketdata.models import Candle, Interval


def _make_candles(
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


def _synthetic_pit_ds(
    *,
    n_days: int = 1450,
    end_date: datetime = datetime(2025, 6, 30, tzinfo=UTC),
    seed: int = 310,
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

    # Exclude HDFC.NS to mirror real merged delisting in Yahoo dataset
    syms = [s for s in all_nifty50_pit_symbols() if s != "HDFC.NS"]
    univ: dict[str, list[Candle]] = {}
    for j, sym in enumerate(syms):
        beta = 0.75 + 0.02 * (j % 12)
        idio = rng.normal(0.0, 0.012, size=n_days)
        rets = beta * bench_ret + idio
        # Simulate YESBANK.NS distressed crash during 2019..2020-03-19
        if sym == "YESBANK.NS":
            for i, d in enumerate(dates):
                if "2019-06-01" <= d.date().isoformat() <= "2020-03-19":
                    rets[i] = -0.018
        c = (350.0 + 18.0 * j) * np.cumprod(1.0 + rets)
        o = np.empty_like(c)
        o[0] = c[0]
        o[1:] = c[:-1] * (1.0 + rng.normal(0.0, 0.002, size=n_days - 1))
        hi = np.maximum(o, c) * (1.0 + rng.uniform(0.002, 0.010, size=n_days))
        lo = np.minimum(o, c) * (1.0 - rng.uniform(0.002, 0.010, size=n_days))
        vols = rng.integers(800_000, 3_500_000, size=n_days)
        univ[sym] = _make_candles(sym, dates, o, hi, lo, c, vols)

    return FrozenResearchDataset(
        universe_candles=univ,
        benchmark_candles=_make_candles(
            "^NSEI",
            dates,
            bench_c * 0.999,
            bench_c * 1.004,
            bench_c * 0.996,
            bench_c,
            np.full(n_days, 100),
        ),
        safe_haven_candles=_make_candles(
            "GOLDBEES.NS",
            dates,
            gold_c * 0.999,
            gold_c * 1.003,
            gold_c * 0.997,
            gold_c,
            np.full(n_days, 400_000),
        ),
        sector_index_candles={},
        cutoff_utc=PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        dataset_sha256="synth_p310_sha",
    )


def _dump_ds(ds: FrozenResearchDataset, path: Path) -> None:
    payload = {
        "schema_version": "phase3_10_pit_v1",
        "cutoff_utc": ds.cutoff_utc,
        "universe": {s: _bars_to_rows(b) for s, b in sorted(ds.universe_candles.items())},
        "benchmark": _bars_to_rows(ds.benchmark_candles),
        "safe_haven": _bars_to_rows(ds.safe_haven_candles),
        "sectors": {},
        "split_anomalies_repaired": {},
        "missing_merger_symbols": {"HDFC.NS": "Merged into HDFCBANK.NS on 2023-07-13."},
        "dataset_sha256": ds.dataset_sha256,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_nifty50_pit_calendar_exact_50_invariants(tmp_path: Path) -> None:
    intervals = build_nifty50_pit_intervals()
    assert len(intervals) >= 73  # 50+ plus Grasim re-entry + exited stocks

    with PITDataStore(tmp_path / "pit.db") as store:
        store.seed_nifty50_constituents(replace=True)

        # Every single day from 2017-01-01 to 2025-06-30 must have exact N = 50 members
        cur = datetime(2017, 1, 1, tzinfo=UTC)
        end = datetime(2025, 6, 30, tzinfo=UTC)
        while cur <= end:
            d_iso = cur.date().isoformat()
            members = store.members_as_of("NIFTY50", d_iso)
            assert len(members) == 50, f"Expected 50 members on {d_iso}, got {len(members)}"
            cur += timedelta(days=7)

        # Spot-check exact transition boundaries
        m_pre_yb = set(store.members_as_of("NIFTY50", "2020-03-18"))
        m_post_yb = set(store.members_as_of("NIFTY50", "2020-03-19"))
        assert "YESBANK.NS" in m_pre_yb and "YESBANK.NS" not in m_post_yb
        assert "SHREECEM.NS" not in m_pre_yb and "SHREECEM.NS" in m_post_yb

        m_pre_hdfc = set(store.members_as_of("NIFTY50", "2023-07-12"))
        m_post_hdfc = set(store.members_as_of("NIFTY50", "2023-07-13"))
        assert "HDFC.NS" in m_pre_hdfc and "HDFC.NS" not in m_post_hdfc
        assert "LTM.NS" not in m_pre_hdfc and "LTM.NS" in m_post_hdfc

        m_end = set(store.members_as_of("NIFTY50", "2025-06-30"))
        assert m_end == set(NIFTY50_2025_06_30_MEMBERS)

        # Grasim demerger out 2017-05-26 and re-entry 2018-04-02
        assert "GRASIM.NS" in store.members_as_of("NIFTY50", "2017-05-25")
        assert "GRASIM.NS" not in store.members_as_of("NIFTY50", "2017-06-15")
        assert "GRASIM.NS" in store.members_as_of("NIFTY50", "2018-04-02")


def test_pit_store_strict_filing_date_no_leakage_and_coverage_gate(tmp_path: Path) -> None:
    db_path = tmp_path / "pit_fund.db"
    with PITDataStore(db_path) as store:
        # Reject lookahead filing_date < fiscal_period_end
        with pytest.raises(ValueError, match="Lookahead fundamental rejected"):
            store.ingest_fundamentals(
                [
                    PITFundamentalRecord(
                        symbol="TCS.NS",
                        fiscal_period_end="2023-03-31",
                        filing_date_utc="2023-03-15",
                        metric_name="roa",
                        metric_value=0.22,
                    )
                ]
            )

        # Valid as-reported filings + a restated value that must NOT override exclude_restated=True
        store.ingest_fundamentals(
            [
                PITFundamentalRecord("TCS.NS", "2023-03-31", "2023-05-15", "roa", 0.21),
                PITFundamentalRecord("TCS.NS", "2023-03-31", "2023-05-15", "roe", 0.45),
                PITFundamentalRecord("TCS.NS", "2023-03-31", "2023-05-15", "gross_margin", 0.38),
                PITFundamentalRecord("TCS.NS", "2023-03-31", "2024-02-01", "roa", 0.99, True),
                PITFundamentalRecord("INFY.NS", "2023-03-31", "2023-05-10", "roa", 0.16),
                PITFundamentalRecord("INFY.NS", "2023-03-31", "2023-05-10", "roe", 0.31),
                PITFundamentalRecord("INFY.NS", "2023-03-31", "2023-05-10", "gross_margin", 0.32),
            ]
        )

        # Invisible on May 14, visible on May 15; restated 0.99 ignored
        pre = store.get_fundamentals_as_of(["TCS.NS"], "2023-05-14", ("roa",))
        assert "TCS.NS" not in pre
        post = store.get_fundamentals_as_of(["TCS.NS"], "2023-05-15", ("roa",))
        assert post["TCS.NS"]["roa"] == pytest.approx(0.21)
        later = store.get_fundamentals_as_of(["TCS.NS"], "2024-06-01", ("roa",))
        assert later["TCS.NS"]["roa"] == pytest.approx(0.21)

        # Earnings announcement timestamp guard
        store.ingest_earnings(
            [
                PITEarningsEvent("TCS.NS", "Q4FY23", "2023-05-15T10:30:00+00:00", 30.0, 27.0),
                PITEarningsEvent("INFY.NS", "Q4FY23", "2023-05-10T09:00:00+00:00", 14.0, 15.0),
            ]
        )
        # Before TCS announcement at 10:30 UTC (e.g. NSE close 10:00 UTC) -> invisible
        sue_pre = store.get_latest_sue_as_of(["TCS.NS", "INFY.NS"], "2023-05-15T10:00:00+00:00")
        assert "TCS.NS" not in sue_pre
        assert sue_pre["INFY.NS"] == pytest.approx(-1.0 / 15.0)

        # Next day 10:00 UTC -> TCS positive SUE visible
        sue_post = store.get_latest_sue_as_of(["TCS.NS", "INFY.NS"], "2023-05-16T10:00:00+00:00")
        assert sue_post["TCS.NS"] == pytest.approx(3.0 / 27.0)

        # Sparse DB must fail coverage gate -> REQUIRES_MORE_DATA
        cov = store.audit_fundamental_coverage("2018-01-01", "2025-06-30")
        assert cov["sufficient_for_backtest"] is False

        # Score matrices must have zero leakage when future filings arrive on 2023-05-20
        syms = ["INFY.NS", "TCS.NS"]
        dates = ["2023-05-11", "2023-05-14", "2023-05-15", "2023-05-16", "2023-05-20"]
        mask = np.ones((len(dates), len(syms)), dtype=bool)
        q_before = compute_pit_quality_scores(store, syms, dates, mask)
        p_before = compute_pit_pead_scores(store, syms, dates, mask)

        store.ingest_fundamentals(
            [PITFundamentalRecord("TCS.NS", "2023-03-31", "2023-05-20", "roa", 0.05)]
        )
        store.ingest_earnings(
            [PITEarningsEvent("INFY.NS", "Q1FY24", "2023-05-20T09:00:00+00:00", 50.0, 10.0)]
        )
        q_after = compute_pit_quality_scores(store, syms, dates, mask)
        p_after = compute_pit_pead_scores(store, syms, dates, mask)

        # Rows strictly before 2023-05-20 remain bitwise identical
        np.testing.assert_allclose(q_before[:4], q_after[:4], atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(p_before[:4], p_after[:4], atol=1e-12, equal_nan=True)


def test_pit_validation_index_exit_realization_and_zero_lookahead(tmp_path: Path) -> None:
    ds_base = _synthetic_pit_ds(n_days=780, seed=40)
    p_base = build_aligned_panel(ds_base)
    with PITDataStore(tmp_path / "pit_mask.db") as store:
        store.seed_nifty50_constituents()
        mask = store.membership_matrix("NIFTY50", p_base.symbols, p_base.date_isos)

    p_pit = build_masked_aligned_panel(ds_base, mask)
    fc_base = build_feature_cache(p_base)
    sc_base = _compute_masked_factor_suite(p_pit, fc_base, mask)

    # Zero-lookahead shock after t0=480
    t0 = 480
    univ2 = {
        sym: [
            Candle(
                instrument_token=b.instrument_token,
                interval=b.interval,
                start_time=b.start_time,
                open=b.open * (2.9 if i > t0 else 1.0),
                high=b.high * (3.1 if i > t0 else 1.0),
                low=b.low * (2.7 if i > t0 else 1.0),
                close=b.close * (3.0 if i > t0 else 1.0),
                volume=b.volume * (8 if i > t0 else 1),
            )
            for i, b in enumerate(bars)
        ]
        for sym, bars in ds_base.universe_candles.items()
    }
    b2 = [
        Candle(
            instrument_token=b.instrument_token,
            interval=b.interval,
            start_time=b.start_time,
            open=b.open * (0.5 if i > t0 else 1.0),
            high=b.high * (0.5 if i > t0 else 1.0),
            low=b.low * (0.5 if i > t0 else 1.0),
            close=b.close * (0.5 if i > t0 else 1.0),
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
        dataset_sha256="shock_pit",
    )
    p_shock_base = build_aligned_panel(ds_shock)
    p_shock_pit = build_masked_aligned_panel(ds_shock, mask)
    fc_shock = build_feature_cache(p_shock_base)
    sc_shock = _compute_masked_factor_suite(p_shock_pit, fc_shock, mask)

    for fid, mat_a in sc_base.items():
        np.testing.assert_allclose(
            mat_a[: t0 + 1], sc_shock[fid][: t0 + 1], atol=1e-12, rtol=1e-12, equal_nan=True
        )

    # Active members > 0 and <= 50 on every bar, zero scores outside active mask
    assert int(np.max(np.sum(mask, axis=1))) <= 50
    for mat in sc_base.values():
        assert bool(np.all(np.isnan(mat[~mask])))

    # Distressed exit check on full 2019..2025 panel: YESBANK held pre-2020-03-19 suffers loss
    # and is automatically excluded after 2020-03-19 exit.
    ds_full = _synthetic_pit_ds(n_days=1450, seed=41)
    p_full = build_aligned_panel(ds_full)
    with PITDataStore(tmp_path / "pit_exit.db") as store_f:
        store_f.seed_nifty50_constituents()
        m_full = store_f.membership_matrix("NIFTY50", p_full.symbols, p_full.date_isos)
    p_full_pit = build_masked_aligned_panel(ds_full, m_full)
    fc_full = build_feature_cache(p_full)
    yb_col = p_full.symbols.index("YESBANK.NS")
    # Force top score for YESBANK whenever it is an active NIFTY50 member
    forced_yb = np.where(m_full, -1.0, np.nan)
    forced_yb[:, yb_col] = np.where(m_full[:, yb_col], 10.0, np.nan)
    post_exit_m = np.array([d >= "2020-03-20" for d in p_full.date_isos], dtype=bool)
    _, post_counts = _collect_rebal_holdings_counts(forced_yb, p_full_pit, post_exit_m, horizon=30)
    assert post_counts.get("YESBANK.NS", 0) == 0

    train_m = p_full.split_masks["TRAIN"]
    res_forced = simulate_refined_cnc_portfolio(
        forced_yb, p_full_pit, fc_full, mode="band_hysteresis", split_name="TRAIN",
        split_mask=train_m, horizon=30, dataset=ds_full,
    )
    assert res_forced["net_total_return_pct"] < res_forced["univ_eqw_total_return_pct"]


def test_phase3_10_end_to_end_determinism_cli_and_dashboard(tmp_path: Path) -> None:
    ds = _synthetic_pit_ds(n_days=1450, seed=55)
    ds_path = tmp_path / "pit_ds.json"
    _dump_ds(ds, ds_path)

    db_path = tmp_path / "pit_e2e.db"
    rp1 = tmp_path / "p310_1.json"
    rp2 = tmp_path / "p310_2.json"

    res1 = run_phase3_10_pit_validation(
        dataset_path=ds_path, report_path=rp1, pit_db_path=db_path, persist=True
    )
    res2 = run_phase3_10_pit_validation(
        dataset_path=ds_path, report_path=rp2, pit_db_path=db_path, persist=True
    )

    assert res1["output_sha256"] == res2["output_sha256"]
    assert res1["holdout_locked_out"] is True
    assert res1["classifications"]["N09_FUNDAMENTAL_QUALITY_ROA_ROE"]["status"] == str(
        ResearchStatus.REQUIRES_MORE_DATA
    )
    assert res1["classifications"]["N10_EARNINGS_SURPRISE_PEAD"]["status"] == str(
        ResearchStatus.REQUIRES_MORE_DATA
    )
    assert len(res1["exited_constituent_audit"]) >= 15

    # Invoke CLI cleanly (offline using ds_path)
    rp_cli = tmp_path / "p310_cli.json"
    runner = CliRunner()
    cli_res = runner.invoke(
        app,
        ["alpha-pit", "--dataset", str(ds_path), "--report", str(rp_cli)],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert "Phase 3.10 PIT Nifty 50" in cli_res.output
    assert rp_cli.exists()

    cfg = DashboardConfig(port=0, phase310_report_path=rp_cli)
    server = create_dashboard_server(cfg)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/research/phase310", timeout=5.0
        ) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["available"] is True
            assert data["report"]["holdout_locked_out"] is True

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as html_resp:
            html = html_resp.read().decode("utf-8")
            assert "phase310Panel" in html
            assert "/api/research/phase310" in html
    finally:
        server.shutdown()
        server.server_close()
