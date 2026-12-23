"""Offline unit & integration tests for Phase 3.11 PIT Universe Infrastructure."""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agents.alpha_research.contracts import sanitize_dict
from agents.alpha_research.pit_audit import run_phase3_11_pit_audit
from agents.alpha_research.pit_provenance import (
    MissingDataClass,
    SourceManifestEntry,
    SourceType,
    VerificationStatus,
    bytes_sha256,
)
from agents.alpha_research.pit_universe import (
    CorporateActionEvent,
    CorporateActionType,
    MembershipRecord,
    PITUniverseBuilder,
    RawOHLCVBar,
    compute_price_series,
)
from backend.cli import app
from backend.dashboard.server import DashboardConfig, create_dashboard_server


def _seed_synthetic_pit_universe(builder: PITUniverseBuilder) -> None:
    """Populate rich synthetic ISINs, multi-hop renames, splits, divs, mergers & gaps."""
    builder.provenance.record_bytes_and_cache(
        source_id="synth_mcwb",
        cache_rel_path="synth/mcwb.bin",
        raw_bytes=b"NIFTY50,NIFTY_NEXT_50,NIFTY100",
        provider="Synthetic Exchange Test Fixture",
        source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
        endpoint_or_file="fixture://mcwb",
        publication_date="2020-01-01",
        effective_date="2025-06-30",
        transformations="Synthetic fixture setup",
        validation_status=VerificationStatus.VERIFIED,
    )

    # Create 22 verified securities across NIFTY50 & NIFTY_NEXT_50 + 1 delisted + 1 unresolved
    days_rev: list[str] = []
    cur = datetime(2025, 6, 30, tzinfo=UTC)
    while len(days_rev) < 1450:
        if cur.weekday() < 5:
            days_rev.append(cur.date().isoformat())
        cur -= timedelta(days=1)
    cal = list(reversed(days_rev))

    for idx in range(22):
        sec_id = f"INE{idx:03d}A01011"
        sym = f"SYM{idx:02d}"
        uid = "NIFTY50" if idx < 11 else "NIFTY_NEXT_50"
        builder.upsert_security(
            security_id=sec_id,
            isin=sec_id,
            company_name=f"Sample Corp {idx:02d}",
            listing_date="2016-01-01",
            status="ACTIVE",
            industry="BANKING" if idx % 2 == 0 else "IT",
            source_id="synth_mcwb",
            verification_status=VerificationStatus.VERIFIED,
        )
        builder.add_symbol_history(
            security_id=sec_id,
            nse_symbol=sym,
            yahoo_symbol=f"{sym}.NS",
            effective_start="2016-01-01",
            effective_end="9999-12-31",
            change_reason="Fixture",
            source_id="synth_mcwb",
            verification_status=VerificationStatus.VERIFIED,
        )
        builder.add_membership(
            MembershipRecord(
                universe_id=uid,
                security_id=sec_id,
                nse_symbol=sym,
                isin=sec_id,
                effective_start="2016-12-01",
                effective_end="2025-07-01",
                announcement_date="2016-11-15",
                publication_date="2016-12-01",
                source_id="synth_mcwb",
                source_url="fixture://mcwb",
                source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                verification_status=VerificationStatus.VERIFIED,
                confidence="HIGH",
                evidence="Verified fixture span",
            )
        )
        builder.add_membership(
            MembershipRecord(
                universe_id="NIFTY100",
                security_id=sec_id,
                nse_symbol=sym,
                isin=sec_id,
                effective_start="2016-12-01",
                effective_end="2025-07-01",
                announcement_date="2016-11-15",
                publication_date="2016-12-01",
                source_id="synth_mcwb",
                source_url="fixture://mcwb",
                source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                verification_status=VerificationStatus.VERIFIED,
                confidence="HIGH",
                evidence="Verified Nifty100 union",
            )
        )
        px = 500.0 + idx * 25.0
        rows = []
        for t_i, d_iso in enumerate(cal):
            drift = 1.0004 + (0.0001 if idx % 3 == 0 else -0.00005)
            # Trigger a clean 2:1 split for SYM00 on cal[700]
            px = px * (0.5 if idx == 0 and t_i == 700 else drift)
            rows.append(
                (
                    sec_id,
                    sym,
                    d_iso,
                    px * 0.999,
                    px * 1.008,
                    px * 0.992,
                    px,
                    px,
                    900_000 + idx * 10_000,
                    None,
                    None,
                    None,
                    None,
                    "synth_mcwb",
                    "OK",
                )
            )
        with builder._conn:
            builder._conn.executemany(
                "INSERT OR REPLACE INTO ohlcv_raw VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        if idx == 0:
            builder.add_corporate_action(
                CorporateActionEvent(
                    security_id=sec_id,
                    nse_symbol=sym,
                    event_type=CorporateActionType.STOCK_SPLIT,
                    announcement_ts="",
                    ex_date=cal[700],
                    record_date="",
                    effective_date=cal[700],
                    adjustment_factor=2.0,
                    cash_consideration=0.0,
                    source_id="synth_mcwb",
                    verification_status=VerificationStatus.VERIFIED,
                    evidence="2:1 split",
                )
            )

    # Benchmark ^NSEI & GOLDBEES
    for sec_id, sym, base_p in (
        ("INDEX::^NSEI", "^NSEI", 15000.0),
        ("ETF::GOLDBEES", "GOLDBEES.NS", 50.0),
    ):
        px = base_p
        rows = []
        for d_iso in cal:
            px *= 1.0003
            rows.append(
                (
                    sec_id,
                    sym,
                    d_iso,
                    px * 0.999,
                    px * 1.004,
                    px * 0.996,
                    px,
                    px,
                    100_000,
                    None,
                    None,
                    None,
                    None,
                    "synth_mcwb",
                    "OK",
                )
            )
        with builder._conn:
            builder._conn.executemany(
                "INSERT OR REPLACE INTO ohlcv_raw VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )


def test_membership_boundaries_strict_vs_research_and_conflicting(tmp_path: Path) -> None:
    with PITUniverseBuilder(tmp_path / "m.db", tmp_path / "raw") as builder:
        builder.provenance.register_source(
            SourceManifestEntry(
                source_id="nse_a",
                provider="NSE",
                source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
                endpoint_or_file="fixture://a",
                retrieved_at_utc="2026-12-18T00:00:00+00:00",
                publication_date="2020-03-19",
                effective_date="2020-03-19",
                content_sha256="abc",
                byte_size=10,
                parser_version="v1",
                transformations="none",
                validation_status=VerificationStatus.VERIFIED,
            )
        )
        # Half-open [2017-01-01, 2020-03-19) vs [2020-03-19, 2025-07-01)
        builder.add_membership(
            MembershipRecord(
                "NIFTY50",
                "INE528G01035",
                "YESBANK",
                "INE528G01035",
                "2017-01-01",
                "2020-03-19",
                "2020-03-16",
                "2020-03-16",
                "nse_a",
                "fixture",
                SourceType.NSE_OFFICIAL_ARCHIVE,
                VerificationStatus.VERIFIED,
                "HIGH",
                "Removed Mar 19 2020",
            )
        )
        builder.add_membership(
            MembershipRecord(
                "NIFTY50",
                "INE070A01015",
                "SHREECEM",
                "INE070A01015",
                "2020-03-19",
                "2025-07-01",
                "2020-03-16",
                "2020-03-16",
                "nse_a",
                "fixture",
                SourceType.NSE_OFFICIAL_ARCHIVE,
                VerificationStatus.VERIFIED,
                "HIGH",
                "Added Mar 19 2020",
            )
        )
        # Overlapping PARTIALLY_VERIFIED and CONFLICTING and UNRESOLVED records
        builder.add_membership(
            MembershipRecord(
                "NIFTY50",
                "UNRESOLVED::FOOBAR",
                "FOOBAR",
                "",
                "2020-01-01",
                "2021-01-01",
                "",
                "",
                "nse_b",
                "fixture",
                SourceType.SECONDARY_CORROBORATION,
                VerificationStatus.PARTIALLY_VERIFIED,
                "MED",
                "Partial source",
            )
        )
        builder.add_membership(
            MembershipRecord(
                "NIFTY50",
                "UNRESOLVED::BADHDR",
                "BADHDR",
                "",
                "2020-01-01",
                "2021-01-01",
                "",
                "",
                "nse_bad",
                "fixture",
                SourceType.NSE_OFFICIAL_ARCHIVE,
                VerificationStatus.CONFLICTING,
                "LOW",
                "mcwb_jan17 header mismatch",
            )
        )
        builder.add_membership(
            MembershipRecord(
                "NIFTY50",
                "UNRESOLVED::GUESS",
                "GUESS",
                "",
                "2020-01-01",
                "2021-01-01",
                "",
                "",
                "nse_inf",
                "fixture",
                SourceType.SECONDARY_CORROBORATION,
                VerificationStatus.INFERRED,
                "LOW",
                "Inferred must never enter strict mode",
            )
        )

        # Boundary checks
        pre = {
            m.nse_symbol
            for m in builder.get_universe_on_date("NIFTY50", "2020-03-18", mode="strict")
        }
        post = {
            m.nse_symbol
            for m in builder.get_universe_on_date("NIFTY50", "2020-03-19", mode="strict")
        }
        assert pre == {"YESBANK"}
        assert post == {"SHREECEM"}

        # Research mode permits PARTIALLY_VERIFIED, still blocks CONFLICTING & INFERRED
        res_m = {
            m.nse_symbol
            for m in builder.get_universe_on_date("NIFTY50", "2020-03-19", mode="research")
        }
        assert res_m == {"SHREECEM", "FOOBAR"}
        assert "BADHDR" not in res_m and "GUESS" not in res_m

        # Changes query respects dates cleanly
        chg = builder.get_constituent_changes("NIFTY50", "2020-03-01", "2020-04-01")
        assert any(a["nse_symbol"] == "SHREECEM" for a in chg["additions"])
        assert any(r["nse_symbol"] == "YESBANK" for r in chg["removals"])


def test_security_identity_multi_hop_and_no_name_collision(tmp_path: Path) -> None:
    with PITUniverseBuilder(tmp_path / "id.db", tmp_path / "raw") as builder:
        # Mock cached NSE EQUITY_L & symbolchange
        eq_csv = (
            b"SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, "
            b"PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
            b"LTM,LTM Limited,EQ,21-JUL-2016,1,1,INE214T01019,1\n"
            b"BAJAJFINSV,Bajaj Finserv Limited,EQ,26-MAY-2008,1,1,INE918I01026,1\n"
            b"BAJAJHCARE,Bajaj Healthcare Limited,EQ,01-JAN-2017,10,1,INE411U01027,10\n"
        )
        sc_csv = (
            b"NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
            b"LTIMindtree Limited,LTI,LTIM,05-DEC-2022\n"
            b"LTM Limited,LTIM,LTM,27-FEB-2026\n"
        )
        builder.provenance.cache_raw_bytes("nse/EQUITY_L.csv", eq_csv)
        builder.provenance.cache_raw_bytes("nse/symbolchange.csv", sc_csv)
        for u in (
            "nse/ind_nifty50list.csv",
            "nse/ind_nifty100list.csv",
            "nse/ind_nifty200list.csv",
            "nse/ind_nifty500list.csv",
        ):
            builder.provenance.cache_raw_bytes(
                u, b"Company Name,Industry,Symbol,Series,ISIN Code\n"
            )

        builder.ingest_nse_identity_masters(offline_cache_only=True)

        # Multi-hop LTI->LTIM->LTM resolve to INE214T01019; PIT symbol differs by date
        assert builder.resolve_security_id("LTI", "2020-01-01") == "INE214T01019"
        assert builder.resolve_security_id("LTIM", "2024-01-01") == "INE214T01019"
        assert builder.resolve_yahoo_ticker("INE214T01019") == "LTM.NS"
        assert builder.get_security_identity("INE214T01019", "2021-01-01").nse_symbol == "LTI"  # type: ignore[union-attr]
        assert builder.get_security_identity("INE214T01019", "2024-01-01").nse_symbol == "LTIM"  # type: ignore[union-attr]

        # Similar-name entities never merged silently
        assert builder.resolve_security_id("BAJAJFINSV") != builder.resolve_security_id(
            "BAJAJHCARE"
        )
        # HDFC historical merger relationship recorded cleanly
        assert builder.resolve_security_id("HDFC", "2022-01-01") == "INE001A01036"


def test_corporate_actions_and_causal_vs_raw_vs_total_return() -> None:
    bars = [
        RawOHLCVBar(
            "INE001",
            "SYM",
            "2021-05-28",
            1000.0,
            1020.0,
            990.0,
            1000.0,
            None,
            100,
            None,
            None,
            None,
            None,
            "s1",
        ),
        RawOHLCVBar(
            "INE001",
            "SYM",
            "2021-05-31",
            1000.0,
            1010.0,
            995.0,
            1000.0,
            None,
            120,
            None,
            None,
            None,
            None,
            "s1",
        ),
        RawOHLCVBar(
            "INE001",
            "SYM",
            "2021-06-01",
            500.0,
            510.0,
            495.0,
            505.0,
            None,
            250,
            None,
            None,
            None,
            None,
            "s1",
        ),
        RawOHLCVBar(
            "INE001",
            "SYM",
            "2022-01-10",
            510.0,
            515.0,
            500.0,
            500.0,
            None,
            200,
            None,
            None,
            None,
            None,
            "s1",
        ),
        RawOHLCVBar(
            "INE001",
            "SYM",
            "2022-01-11",
            495.0,
            505.0,
            490.0,
            490.0,
            None,
            210,
            None,
            None,
            None,
            None,
            "s1",
        ),
    ]
    actions = [
        CorporateActionEvent(
            "INE001",
            "SYM",
            CorporateActionType.STOCK_SPLIT,
            "",
            "2021-06-01",
            "",
            "2021-06-01",
            2.0,
            0.0,
            "s1",
            VerificationStatus.VERIFIED,
            "2:1 split",
        ),
        CorporateActionEvent(
            "INE001",
            "SYM",
            CorporateActionType.CASH_DIVIDEND,
            "",
            "2022-01-11",
            "",
            "2022-01-11",
            1.0,
            10.0,
            "s1",
            VerificationStatus.VERIFIED,
            "Rs 10 div",
        ),
    ]

    # 1. Raw prices stay completely untouched (executable price = 1000 pre-split, 500 post-split)
    raw = compute_price_series(bars, actions, adjustment="raw")
    assert raw[0]["close"] == pytest.approx(1000.0)
    assert raw[2]["close"] == pytest.approx(505.0)

    # 2. Causal split adjustment on 2021-05-31 MUST NOT apply future 2021-06-01 split!
    causal_pre = compute_price_series(
        bars, actions, adjustment="split_causal", as_of_date="2021-05-31"
    )
    assert len(causal_pre) == 2
    assert causal_pre[0]["close"] == pytest.approx(1000.0)

    # 3. Causal split adjustment on 2021-06-01 backward-adjusts pre-split bar cleanly to 500
    causal_post = compute_price_series(
        bars, actions, adjustment="split_causal", as_of_date="2021-06-01"
    )
    assert causal_post[0]["close"] == pytest.approx(500.0)
    assert causal_post[0]["volume"] == 200  # volume scaled 2x

    # 4. Total return adjusts pre-dividend closes by (1 - 10/500 = 0.98)
    tr = compute_price_series(bars, actions, adjustment="total_return")
    assert tr[0]["close"] == pytest.approx(500.0 * 0.98)
    assert tr[4]["close"] == pytest.approx(490.0)


def test_ohlcv_quality_validation_and_cutoff_enforcement(tmp_path: Path) -> None:
    with PITUniverseBuilder(tmp_path / "q.db", tmp_path / "raw") as builder:
        # Reject post-cutoff OHLCV bar via SQLite CHECK constraint
        with pytest.raises(sqlite3.IntegrityError), builder._conn:
            builder._conn.execute(
                "INSERT INTO ohlcv_raw VALUES "
                "('INE1', 'S1', '2025-07-01', 10, 11, 9, 10, 10, 100, "
                "NULL, NULL, NULL, NULL, 's', 'OK')"
            )

        # Reject post-cutoff snapshot date
        with pytest.raises(ValueError, match="Holdout leakage blocked"):
            builder.get_universe_on_date("NIFTY50", "2025-07-01")
        with pytest.raises(ValueError, match="Holdout guard"):
            builder.get_historical_ohlcv("INE1", "2024-01-01", "2025-07-01")

        # Seed benchmark & test security with invalid OHLC, zero vol, unexplained jump & gaps
        bench = [f"2024-01-{d:02d}" for d in range(1, 21)]
        with builder._conn:
            for d_iso in bench:
                builder._conn.execute(
                    "INSERT INTO ohlcv_raw VALUES ('INDEX::^NSEI', '^NSEI', ?, "
                    "100, 101, 99, 100, 100, 10, NULL, NULL, NULL, NULL, 's', 'OK')",
                    (d_iso,),
                )
        builder.upsert_security(
            security_id="INE9",
            isin="INE9",
            company_name="Gappy Ltd",
            listing_date="2024-01-03",
            status="DELISTED_DISTRESS",
            industry="OTHER",
            source_id="s",
            verification_status=VerificationStatus.VERIFIED,
        )
        builder.add_membership(
            MembershipRecord(
                "NIFTY50",
                "INE9",
                "GAPPY",
                "INE9",
                "2024-01-01",
                "2024-01-21",
                "",
                "",
                "s",
                "fixture",
                SourceType.NSE_OFFICIAL_ARCHIVE,
                VerificationStatus.VERIFIED,
                "HIGH",
                "Test",
            )
        )
        # Missing: 01-02 (pre-listing), 01-04 zero vol, 01-05 invalid OHLC,
        # 01-06..01-11 suspension (6 bars), 01-12 +82% jump, 01-14..01-20 delisted.
        test_bars = [
            ("2024-01-03", 100.0, 102.0, 99.0, 101.0, 5000),
            ("2024-01-04", 101.0, 101.0, 101.0, 101.0, 0),
            ("2024-01-05", 101.0, 95.0, 105.0, 100.0, 5000),  # invalid OHLC: high < low
            ("2024-01-12", 180.0, 185.0, 178.0, 182.0, 9000),  # +82% unexplained jump
            ("2024-01-13", 182.0, 184.0, 180.0, 181.0, 4000),
        ]
        with builder._conn:
            for d_iso, op, hi, lo, cl, vol in test_bars:
                builder._conn.execute(
                    "INSERT INTO ohlcv_raw VALUES ('INE9', 'GAPPY', ?, ?, ?, ?, ?, ?, ?, "
                    "NULL, NULL, NULL, NULL, 's', 'OK')",
                    (d_iso, op, hi, lo, cl, cl, vol),
                )

        qa = builder.validate_ohlcv_quality(universe_ids=("NIFTY50",))
        assert qa["anomalies"]["zero_volume_bars"] == 1
        assert qa["anomalies"]["invalid_ohlc"] == 1
        assert qa["anomalies"]["unexplained_price_jump"] == 1
        assert qa["missing_classes"][str(MissingDataClass.PRE_LISTING)] == 2
        assert qa["missing_classes"][str(MissingDataClass.TRADING_SUSPENSION)] == 6
        assert qa["missing_classes"][str(MissingDataClass.DELISTED_DISTRESS)] == 7


def test_reproducibility_manifest_invalidation_cli_and_dashboard(tmp_path: Path) -> None:
    db_p = tmp_path / "pit_e2e.db"
    raw_d = tmp_path / "raw_cache"
    with PITUniverseBuilder(db_p, raw_d) as builder:
        _seed_synthetic_pit_universe(builder)
        snap1 = builder.export_reproducible_snapshot("NIFTY100", "2023-07-13", mode="strict")
        snap2 = builder.export_reproducible_snapshot("NIFTY100", "2023-07-13", mode="strict")
        assert snap1["snapshot_sha256"] == snap2["snapshot_sha256"]
        assert snap1["validation"]["member_count"] == 22

        # Modifying source manifest bytes MUST invalidate manifest_sha256 & snapshot_sha256
        builder.provenance.record_bytes_and_cache(
            source_id="synth_mcwb",
            cache_rel_path="synth/mcwb_v2.bin",
            raw_bytes=b"UPDATED_ARCHIVE",
            provider="Synthetic Exchange Test Fixture",
            source_type=SourceType.NSE_OFFICIAL_ARCHIVE,
            endpoint_or_file="fixture://mcwb",
            publication_date="2020-01-01",
            effective_date="2025-06-30",
            transformations="Updated fixture",
            validation_status=VerificationStatus.VERIFIED,
        )
        snap3 = builder.export_reproducible_snapshot("NIFTY100", "2023-07-13", mode="strict")
        assert snap3["manifest_sha256"] != snap1["manifest_sha256"]
        assert snap3["snapshot_sha256"] != snap1["snapshot_sha256"]
        assert bytes_sha256(b"UPDATED_ARCHIVE") != bytes_sha256(b"NIFTY50,NIFTY_NEXT_50,NIFTY100")

    ds_p = tmp_path / "p311_ds.json"
    man_p = tmp_path / "p311_man.json"
    rep1_p = tmp_path / "p311_rep1.json"
    rep2_p = tmp_path / "p311_rep2.json"

    r1 = run_phase3_11_pit_audit(
        db_path=db_p,
        raw_cache_dir=raw_d,
        dataset_path=ds_p,
        manifest_path=man_p,
        report_path=rep1_p,
        offline_cache_only=True,
        refresh_ingestion=False,
        persist=True,
    )
    r2 = run_phase3_11_pit_audit(
        db_path=db_p,
        raw_cache_dir=raw_d,
        dataset_path=ds_p,
        manifest_path=man_p,
        report_path=rep2_p,
        offline_cache_only=True,
        refresh_ingestion=False,
        persist=True,
    )
    assert r1["output_sha256"] == r2["output_sha256"]
    assert r1["holdout_locked_out"] is True
    assert r1["fundamental_feasibility"]["paid_data_purchased"] is False

    # Invoke CLI snapshot, validate, coverage, fundamental-audit & audit subcommands
    runner = CliRunner()
    for args in (
        [
            "pit-universe",
            "snapshot",
            "--db",
            str(db_p),
            "--raw-cache",
            str(raw_d),
            "--universe",
            "NIFTY100",
            "--date",
            "2023-07-13",
        ],
        [
            "pit-universe",
            "validate",
            "--db",
            str(db_p),
            "--raw-cache",
            str(raw_d),
            "--universe",
            "NIFTY50",
            "--date",
            "2023-07-13",
        ],
        ["pit-universe", "coverage", "--db", str(db_p), "--raw-cache", str(raw_d)],
        ["pit-universe", "fundamental-audit"],
        [
            "pit-universe",
            "audit",
            "--offline",
            "--db",
            str(db_p),
            "--raw-cache",
            str(raw_d),
            "--dataset",
            str(ds_p),
            "--manifest",
            str(man_p),
            "--report",
            str(rep1_p),
        ],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 0, res.output

    cfg = DashboardConfig(port=0, phase311_report_path=rep1_p)
    server = create_dashboard_server(cfg)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        port = server.server_address[1]
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/research/phase311", timeout=5.0
        ) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["available"] is True
            assert data["report"]["holdout_locked_out"] is True

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as html_resp:
            html = html_resp.read().decode("utf-8")
            assert "phase311Panel" in html
            assert "/api/research/phase311" in html
    finally:
        server.shutdown()
        server.server_close()

    _ = sanitize_dict({"ok": True})
