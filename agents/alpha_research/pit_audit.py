"""Phase 3.11 — Historical Coverage, Corporate-Action, Survivorship & Fundamental Audit.

Freezes an authoritative corporate-action-aware ``NIFTY100`` research dataset
strictly bounded to ``<= 2025-06-30``, exports source manifests & reproducible
snapshots, quantifies matched survivorship & universe-size biases across
``NIFTY50``, ``NIFTY_NEXT_50``, and ``NIFTY100``, and compiles the fundamental
data feasibility assessment without installing ML libraries or modifying trading.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from agents.alpha_research.contracts import sanitize_dict
from agents.alpha_research.dataset import (
    PHASE37_RESEARCH_CUTOFF_UTC,
    AlignedPanel,
    FrozenResearchDataset,
    _bars_to_rows,
    build_aligned_panel,
)
from agents.alpha_research.hypotheses import (
    CausalFeatureCache,
    build_feature_cache,
    compute_all_hypothesis_scores,
    cross_sectional_zscore,
)
from agents.alpha_research.non_momentum import compute_non_momentum_scores
from agents.alpha_research.pit_provenance import (
    DEFAULT_PIT_RAW_CACHE_DIR,
    DEFAULT_PIT_V2_DB_PATH,
    VerificationStatus,
    canonical_sha256,
)
from agents.alpha_research.pit_universe import (
    RESEARCH_CUTOFF_DATE,
    PITUniverseBuilder,
    RawOHLCVBar,
    compute_price_series,
)
from agents.alpha_research.pit_validation import (
    build_masked_aligned_panel,
    load_pit_nifty50_dataset,
)
from agents.alpha_research.refinement import (
    compute_phase38_scores,
    simulate_refined_cnc_portfolio,
)
from agents.alpha_research.statistics import evaluate_factor_ic
from backend.marketdata.models import Candle, Interval

DEFAULT_PHASE311_DATASET_PATH = Path(".reports/phase3_11_pit_nifty100_dataset.json")
DEFAULT_PHASE311_MANIFEST_PATH = Path(".reports/phase3_11_source_manifest.json")
DEFAULT_PHASE311_REPORT_PATH = Path(".reports/phase3_11_pit_audit.json")


def _security_candles_from_store(
    builder: PITUniverseBuilder,
    security_id: str,
    symbol_label: str,
) -> list[Candle]:
    raw_rows = builder._conn.execute(
        """
        SELECT security_id, nse_symbol, trade_date,
               open_raw, high_raw, low_raw, close_raw, adj_close_provider,
               volume, turnover_inr, num_trades, deliv_qty, deliv_pct,
               source_id, quality_flag
        FROM ohlcv_raw
        WHERE security_id = ? AND trade_date <= ?
        ORDER BY trade_date ASC
        """,
        (security_id, RESEARCH_CUTOFF_DATE),
    ).fetchall()
    if not raw_rows:
        return []
    bars = [
        RawOHLCVBar(
            security_id=str(r[0]),
            nse_symbol=str(r[1]),
            trade_date=str(r[2]),
            open_raw=float(r[3]),
            high_raw=float(r[4]),
            low_raw=float(r[5]),
            close_raw=float(r[6]),
            adj_close_provider=float(r[7]) if r[7] is not None else None,
            volume=int(r[8]),
            turnover_inr=float(r[9]) if r[9] is not None else None,
            num_trades=int(r[10]) if r[10] is not None else None,
            deliv_qty=int(r[11]) if r[11] is not None else None,
            deliv_pct=float(r[12]) if r[12] is not None else None,
            source_id=str(r[13]),
            quality_flag=str(r[14]),
        )
        for r in raw_rows
    ]
    actions = builder.get_corporate_actions(
        security_id, start_date="2016-01-01", end_date=RESEARCH_CUTOFF_DATE
    )
    adj_series = compute_price_series(bars, actions, adjustment="total_return")
    out: list[Candle] = []
    for row in adj_series:
        op = float(row["open"])
        hi = float(row["high"])
        lo = float(row["low"])
        cl = float(row["close"])
        if not (math.isfinite(op) and math.isfinite(cl) and op > 0.0 and cl > 0.0):
            continue
        dt = datetime.strptime(str(row["trade_date"]), "%Y-%m-%d").replace(tzinfo=UTC)
        out.append(
            Candle(
                instrument_token=symbol_label,
                interval=Interval.ONE_DAY,
                start_time=dt,
                open=op,
                high=max(hi, op, cl),
                low=max(1e-4, min(lo, op, cl)),
                close=cl,
                volume=max(0, int(row["volume"])),
            )
        )
    return out


def freeze_nifty100_research_dataset(
    builder: PITUniverseBuilder,
    output_path: Path = DEFAULT_PHASE311_DATASET_PATH,
) -> FrozenResearchDataset:
    """Freeze total-return corporate-action-adjusted PIT Nifty 100 OHLCV ``<= 2025-06-30``."""
    mem_secs = builder._conn.execute(
        """
        SELECT DISTINCT security_id
        FROM universe_membership
        WHERE universe_id IN ('NIFTY50', 'NIFTY_NEXT_50', 'NIFTY100')
        ORDER BY security_id
        """
    ).fetchall()
    univ_candles: dict[str, list[Candle]] = {}
    unpriced_securities: list[str] = []

    for (sec_raw,) in mem_secs:
        sec_id = str(sec_raw)
        bars = _security_candles_from_store(builder, sec_id, sec_id)
        if len(bars) >= 30:
            univ_candles[sec_id] = bars
        else:
            unpriced_securities.append(sec_id)

    bench = _security_candles_from_store(builder, "INDEX::^NSEI", "^NSEI")
    gold = _security_candles_from_store(builder, "ETF::GOLDBEES", "GOLDBEES.NS")
    manifest_sha = builder.provenance.manifest_sha256()

    core_payload: dict[str, Any] = {
        "schema_version": "phase3_11_pit_nifty100_v1",
        "cutoff_utc": PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        "manifest_sha256": manifest_sha,
        "universe": {s: _bars_to_rows(b) for s, b in sorted(univ_candles.items())},
        "benchmark": _bars_to_rows(bench),
        "safe_haven": _bars_to_rows(gold),
        "sectors": {},
        "split_anomalies_repaired": {},
        "unpriced_historical_securities": unpriced_securities,
        "survivorship_bias_disclosure": (
            "Official NSE mcwb monthly constituent reconstruction (2016-12..2025-06) with "
            "explicit unpriced/merged delistings and conflicting-month disclosures."
        ),
    }
    digest = canonical_sha256(core_payload, length=16)
    core_payload["dataset_sha256"] = digest
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(core_payload, allow_nan=False), encoding="utf-8")

    return FrozenResearchDataset(
        universe_candles=univ_candles,
        benchmark_candles=bench,
        safe_haven_candles=gold,
        sector_index_candles={},
        cutoff_utc=core_payload["cutoff_utc"],
        dataset_sha256=digest,
        split_anomalies_repaired={},
        survivorship_bias_disclosure=core_payload["survivorship_bias_disclosure"],
    )


def compute_universe_coverage_audit(builder: PITUniverseBuilder) -> dict[str, Any]:
    """Build detailed historical coverage, identity, CA & missing-data metrics per universe."""
    bench_dates = [
        str(r[0])
        for r in builder._conn.execute(
            "SELECT trade_date FROM ohlcv_raw "
            "WHERE security_id = 'INDEX::^NSEI' ORDER BY trade_date"
        ).fetchall()
    ]
    years = [str(y) for y in range(2017, 2026)]
    universes: dict[str, Any] = {}

    for uid in ("NIFTY50", "NIFTY_NEXT_50", "NIFTY100"):
        mem_rows = builder._conn.execute(
            """
            SELECT security_id, nse_symbol, effective_start, effective_end, verification_status
            FROM universe_membership
            WHERE universe_id = ?
            """,
            (uid,),
        ).fetchall()
        unique_secs = {str(r[0]) for r in mem_rows}

        # Active constituent counts at July 1 anchor (June 30 cutoff for 2025)
        by_year: dict[str, int] = {}
        for yr in years:
            anchor = f"{yr}-06-30"
            m_list = builder.get_universe_on_date(uid, anchor, mode="research")
            by_year[yr] = len(m_list)

        status_counts: dict[str, int] = {}
        for _, _, _, _, st in mem_rows:
            status_counts[str(st)] = status_counts.get(str(st), 0) + 1

        # Unique membership changes across 2017-01-01 .. 2025-06-30
        changes = builder.get_constituent_changes(uid, "2017-01-01", RESEARCH_CUTOFF_DATE)
        verified_rows = status_counts.get(str(VerificationStatus.VERIFIED), 0)
        tot_rows = max(1, len(mem_rows))

        # Historical OHLCV coverage over active constituent-days
        delisted_secs = 0
        merged_secs = 0
        unresolved_isin_secs = 0
        if unique_secs:
            ph = ",".join("?" for _ in unique_secs)
            sec_statuses = builder._conn.execute(
                f"SELECT security_id, isin, status FROM securities WHERE security_id IN ({ph})",
                list(unique_secs),
            ).fetchall()
            for _sid, isin, st_s in sec_statuses:
                if str(st_s) == "DELISTED_MERGER":
                    merged_secs += 1
                elif str(st_s) == "DELISTED_DISTRESS":
                    delisted_secs += 1
                if not str(isin):
                    unresolved_isin_secs += 1

        expected_bars = 0
        present_bars = 0
        bar_dates_by_sec: dict[str, set[str]] = {}
        if unique_secs:
            ph = ",".join("?" for _ in unique_secs)
            for s_raw, td_raw in builder._conn.execute(
                f"SELECT security_id, trade_date FROM ohlcv_raw WHERE security_id IN ({ph})",
                list(unique_secs),
            ).fetchall():
                bar_dates_by_sec.setdefault(str(s_raw), set()).add(str(td_raw))

        # Active intervals merged per security
        spans_by_sec: dict[str, list[tuple[str, str]]] = {}
        for s_raw, _, es, ee, _ in mem_rows:
            spans_by_sec.setdefault(str(s_raw), []).append((str(es), str(ee)))

        for s_id, spans in spans_by_sec.items():
            bset = bar_dates_by_sec.get(s_id, set())
            for d_iso in bench_dates:
                if any(s0 <= d_iso < s1 for s0, s1 in spans):
                    expected_bars += 1
                    if d_iso in bset:
                        present_bars += 1

        # Missing-data audit aggregated across members of uid
        missing_cls: dict[str, int] = {}
        if unique_secs:
            ph = ",".join("?" for _ in unique_secs)
            for mc_raw, cnt_raw in builder._conn.execute(
                f"""
                SELECT missing_class, SUM(bars_missing)
                FROM missing_data_audit
                WHERE security_id IN ({ph})
                GROUP BY missing_class
                """,
                list(unique_secs),
            ).fetchall():
                missing_cls[str(mc_raw)] = int(cnt_raw or 0)

        universes[uid] = {
            "unique_historical_securities": len(unique_secs),
            "active_by_year": by_year,
            "additions_2017_2025": len(changes["additions"]),
            "removals_2017_2025": len(changes["removals"]),
            "merged_securities": merged_secs,
            "distress_delisted_securities": delisted_secs,
            "unresolved_isin_securities": unresolved_isin_secs,
            "membership_interval_counts": status_counts,
            "verified_membership_interval_pct": round(verified_rows / tot_rows * 100.0, 2),
            "expected_constituent_bars": expected_bars,
            "present_constituent_bars": present_bars,
            "ohlcv_coverage_pct": (
                round(present_bars / expected_bars * 100.0, 2) if expected_bars else 0.0
            ),
            "missing_data_breakdown": missing_cls,
        }

    universes["NIFTY200"] = {
        "unique_historical_securities": 0,
        "verification_status": str(VerificationStatus.UNRESOLVED),
        "reason": (
            "Official NSE static mcwb archives only cover NIFTY50 & NIFTY_NEXT_50 (NIFTY100)."
        ),
    }
    universes["NIFTY500"] = {
        "unique_historical_securities": 0,
        "verification_status": str(VerificationStatus.UNRESOLVED),
        "reason": (
            "Official NSE static mcwb archives only cover NIFTY50 & NIFTY_NEXT_50 (NIFTY100)."
        ),
    }

    ca_counts = {
        str(r[0]): int(r[1])
        for r in builder._conn.execute(
            "SELECT event_type, COUNT(*) FROM corporate_actions GROUP BY event_type"
        ).fetchall()
    }
    sec_total = int(builder._conn.execute("SELECT COUNT(*) FROM securities").fetchone()[0])
    rel_total = int(
        builder._conn.execute("SELECT COUNT(*) FROM identity_relationships").fetchone()[0]
    )

    return sanitize_dict(
        {
            "benchmark_sessions": len(bench_dates),
            "universes": universes,
            "corporate_action_counts": ca_counts,
            "securities_registered": sec_total,
            "identity_relationships": rel_total,
        }
    )


def _universe_mask_matrix(
    builder: PITUniverseBuilder,
    universe_id: str,
    security_ids: list[str],
    date_isos: list[str],
    *,
    static_anchor_date: str | None = None,
) -> np.ndarray:
    """Build boolean ``(T, N)`` mask for active members (or fixed static anchor date)."""
    sym_idx = {s: j for j, s in enumerate(security_ids)}
    t_len, n_sym = len(date_isos), len(security_ids)
    mat = np.zeros((t_len, n_sym), dtype=bool)
    if static_anchor_date is not None:
        mems = builder.get_universe_on_date(universe_id, static_anchor_date, mode="research")
        for m in mems:
            j = sym_idx.get(m.security_id)
            if j is not None:
                mat[:, j] = True
        return mat

    rows = builder._conn.execute(
        """
        SELECT security_id, effective_start, effective_end
        FROM universe_membership
        WHERE universe_id = ?
          AND verification_status IN ('VERIFIED', 'PARTIALLY_VERIFIED')
        """,
        (universe_id,),
    ).fetchall()
    spans: list[tuple[int, str, str]] = []
    for sec_raw, es, ee in rows:
        j = sym_idx.get(str(sec_raw))
        if j is not None:
            spans.append((j, str(es), str(ee)))
    for t, d_iso in enumerate(date_isos):
        for j, es, ee in spans:
            if es <= d_iso < ee:
                mat[t, j] = True
    return mat


def _override_panel_industries(builder: PITUniverseBuilder, panel: AlignedPanel) -> dict[str, str]:
    """Build canonical ``security_id -> industry`` lookup from normalized master."""
    out: dict[str, str] = {}
    for sec_id in panel.symbols:
        row = builder._conn.execute(
            "SELECT industry FROM securities WHERE security_id = ?", (sec_id,)
        ).fetchone()
        out[sec_id] = str(row[0]) if row and row[0] else "OTHER"
    return out


def compute_matched_survivorship_comparison(
    builder: PITUniverseBuilder,
    dataset: FrozenResearchDataset,
    *,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
) -> dict[str, Any]:
    """Compare Static 2025 vs PIT Nifty 50 / Next 50 / 100 using identical rules & costs."""
    base_panel = build_aligned_panel(dataset)
    ind_map = _override_panel_industries(builder, base_panel)
    fc: CausalFeatureCache = build_feature_cache(base_panel)

    # Precompute raw unmasked factor matrices once across full 100+ historical securities
    nm_raw = compute_non_momentum_scores(base_panel, fc)
    h_raw = compute_all_hypothesis_scores(base_panel, fc)
    p38_raw = compute_phase38_scores(base_panel, fc)

    factor_specs = (
        ("R03_NOINT_RESID_MOM_12_1", 30, p38_raw["R03_NOINT_RESID_MOM_12_1"]),
        ("H01_CS_MOM_12_1", 30, h_raw["H01_CS_MOM_12_1"]),
        ("N02_AMIHUD_ILLIQUIDITY", 30, nm_raw["N02_AMIHUD_ILLIQUIDITY"]),
        ("H04_ST_REVERSAL_5D", 5, h_raw["H04_ST_REVERSAL_5D"]),
        ("H12_LOW_VOL_QUALITY_TILT", 30, h_raw["H12_LOW_VOL_QUALITY_TILT"]),
    )

    configs = (
        ("STATIC_NIFTY50", "NIFTY50", "2025-06-15"),
        ("PIT_NIFTY50", "NIFTY50", None),
        ("STATIC_NIFTY_NEXT_50", "NIFTY_NEXT_50", "2025-06-15"),
        ("PIT_NIFTY_NEXT_50", "NIFTY_NEXT_50", None),
        ("STATIC_NIFTY100", "NIFTY100", "2025-06-15"),
        ("PIT_NIFTY100", "NIFTY100", None),
    )

    results: dict[str, Any] = {}
    for label, uid, anchor in configs:
        mask = _universe_mask_matrix(
            builder, uid, base_panel.symbols, base_panel.date_isos, static_anchor_date=anchor
        )
        m_panel = build_masked_aligned_panel(dataset, mask)
        # Re-apply canonical industries so sector-neutral ICs respect securities.industry
        secs = [ind_map.get(s, "OTHER") for s in m_panel.symbols]
        m_panel = replace(m_panel, sectors=secs)

        p38_u = compute_phase38_scores(m_panel, fc)
        factor_map: dict[str, tuple[int, np.ndarray]] = {}
        for fid, ph, raw_mat in factor_specs:
            src_mat = p38_u["R03_NOINT_RESID_MOM_12_1"] if fid.startswith("R03") else raw_mat
            masked_z = cross_sectional_zscore(
                np.where(mask & base_panel.valid_mask, src_mat, np.nan)
            )
            factor_map[fid] = (ph, masked_z)

        eval_out: dict[str, Any] = {}
        for fid, (ph, sc_mat) in factor_map.items():
            hm_tr = evaluate_factor_ic(sc_mat, m_panel, "TRAIN", m_panel.split_masks["TRAIN"], ph)
            hm_va = evaluate_factor_ic(
                sc_mat, m_panel, "VALIDATION", m_panel.split_masks["VALIDATION"], ph
            )
            cnc_tr = simulate_refined_cnc_portfolio(
                sc_mat,
                m_panel,
                fc,
                mode="band_hysteresis",
                split_name="TRAIN",
                split_mask=m_panel.split_masks["TRAIN"],
                horizon=ph,
                dataset=dataset,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            )
            cnc_va = simulate_refined_cnc_portfolio(
                sc_mat,
                m_panel,
                fc,
                mode="band_hysteresis",
                split_name="VALIDATION",
                split_mask=m_panel.split_masks["VALIDATION"],
                horizon=ph,
                dataset=dataset,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            )
            eval_out[fid] = {
                "horizon": ph,
                "train_ic": hm_tr.mean_non_overlap_ic,
                "train_nw_t": hm_tr.newey_west_tstat,
                "val_ic": hm_va.mean_non_overlap_ic,
                "val_nw_t": hm_va.newey_west_tstat,
                "train_eqw_ret_pct": cnc_tr["univ_eqw_total_return_pct"],
                "val_eqw_ret_pct": cnc_va["univ_eqw_total_return_pct"],
                "train_net_ret_pct": cnc_tr["net_total_return_pct"],
                "train_ex_eqw_pct": cnc_tr["net_excess_vs_eqw_pct"],
                "val_net_ret_pct": cnc_va["net_total_return_pct"],
                "val_ex_eqw_pct": cnc_va["net_excess_vs_eqw_pct"],
                "val_sharpe": cnc_va["net_sharpe"],
                "val_max_dd_pct": cnc_va["net_max_drawdown_pct"],
                "val_turnover_pct": cnc_va["avg_turnover_pct"],
            }
        results[label] = {
            "active_mean_count": round(float(np.mean(np.sum(mask, axis=1))), 2),
            "factors": eval_out,
        }

    # Explicit bias decomposition summaries (Static - PIT)
    pair_deltas: dict[str, Any] = {}
    for base_name in ("NIFTY50", "NIFTY_NEXT_50", "NIFTY100"):
        sta = results[f"STATIC_{base_name}"]["factors"]
        pit = results[f"PIT_{base_name}"]["factors"]
        deltas_u: dict[str, Any] = {}
        for fid in sta:
            s_r = sta[fid]
            p_r = pit[fid]
            deltas_u[fid] = {
                "delta_ic_val": round(float(s_r["val_ic"] or 0.0) - float(p_r["val_ic"] or 0.0), 4),
                "delta_ic_train": round(
                    float(s_r["train_ic"] or 0.0) - float(p_r["train_ic"] or 0.0), 4
                ),
                "delta_eqw_train_pct": round(
                    float(s_r["train_eqw_ret_pct"]) - float(p_r["train_eqw_ret_pct"]), 2
                ),
                "delta_eqw_val_pct": round(
                    float(s_r["val_eqw_ret_pct"]) - float(p_r["val_eqw_ret_pct"]), 2
                ),
                "delta_net_val_pct": round(
                    float(s_r["val_net_ret_pct"]) - float(p_r["val_net_ret_pct"]), 2
                ),
                "delta_ex_eqw_val_pct": round(
                    float(s_r["val_ex_eqw_pct"]) - float(p_r["val_ex_eqw_pct"]), 2
                ),
            }
        pair_deltas[base_name] = deltas_u

    return sanitize_dict({"configs": results, "pair_deltas": pair_deltas})


def build_fundamental_feasibility_summary() -> dict[str, Any]:
    """Document empirical feasibility of NSE/BSE point-in-time fundamental & earnings feeds."""
    providers = [
        {
            "provider": "NSE / BSE Official Corporate Filings (XBRL / PDF)",
            "historical_depth": "2016–Present via BSE Archive & NSE Corporate Filings",
            "nse_coverage": "All listed NSE/BSE equities (2,600+)",
            "quarterly_coverage": "Complete revenue, PAT, EBITDA, assets, equity, debt, EPS",
            "announcement_ts_coverage": "Exact exchange dissemination timestamp",
            "filing_date_reliability": "AUTHORITATIVE (Primary regulatory disclosure)",
            "revision_restatement": (
                "As-reported initial filings preserved if archived chronologically"
            ),
            "api_access": (
                "Scraping / BSE filing tables (NSE protected by WAF; no bulk PIT API)"
            ),
            "cost_and_licensing": (
                "Free public regulatory disclosures; heavy parser engineering required"
            ),
            "pit_ready_now": False,
        },
        {
            "provider": "Yahoo Finance (yfinance)",
            "historical_depth": "Trailing 2–6 quarters only (2025–2026 verified live)",
            "nse_coverage": "Large/midcap .NS equities (~1,800 active; delisted fail)",
            "quarterly_coverage": "Zero 2018–2024 quarterly statements",
            "announcement_ts_coverage": (
                "Missing / fails without lxml; no true PIT filing timestamps"
            ),
            "filing_date_reliability": (
                "UNACCEPTABLE for PIT (period-end dates only; restatements overwrite)"
            ),
            "revision_restatement": "Overwritten with latest restated figures",
            "api_access": "Unofficial open-source Python wrapper",
            "cost_and_licensing": "Free (personal non-commercial terms; rate-limited)",
            "pit_ready_now": False,
        },
        {
            "provider": "CMIE Prowess / Prowessdx / Economy API",
            "historical_depth": "25+ years",
            "nse_coverage": "Full listed & delisted Indian universe (30,000+ companies)",
            "quarterly_coverage": "Comprehensive standalone & consolidated schedules",
            "announcement_ts_coverage": "High (supports event/filing date tracking)",
            "filing_date_reliability": "INSTITUTIONAL_GOLD_STANDARD",
            "revision_restatement": "Explicit point-in-time revision history",
            "api_access": "Desktop GUI, delimited Prowessdx bulk exports, CMIE Economy API",
            "cost_and_licensing": "Paid institutional license (~Rs 2.5L+/yr); requires approval",
            "pit_ready_now": False,
        },
        {
            "provider": "Capitaline (Capital Market Publishers)",
            "historical_depth": "15–20 years",
            "nse_coverage": "35,000+ listed & unlisted Indian companies",
            "quarterly_coverage": "Up to 1,500 standardized fields per company",
            "announcement_ts_coverage": "Moderate-to-High (quarterly result dates archived)",
            "filing_date_reliability": (
                "HIGH (subject to contract verification on initial vs restated)"
            ),
            "revision_restatement": "Tracked in corporate/API modules",
            "api_access": "Capitaline AWS / Enterprise DB feed",
            "cost_and_licensing": "Paid subscription (~Rs 25k–60k+/user/yr; API custom quote)",
            "pit_ready_now": False,
        },
        {
            "provider": "LSEG Refinitiv / Datastream / IBES",
            "historical_depth": "20+ years (including IBES analyst consensus & surprises)",
            "nse_coverage": "Full NSE/BSE liquid & historical constituents",
            "quarterly_coverage": "Complete PIT fundamentals + consensus EPS estimates",
            "announcement_ts_coverage": "Exact UTC timestamped announcements & surprises",
            "filing_date_reliability": "INSTITUTIONAL_GOLD_STANDARD",
            "revision_restatement": "Full as-reported vs restated versioning",
            "api_access": "RDP APIs / SFTP",
            "cost_and_licensing": "Paid enterprise contract (~$30k–$100k+/yr); requires approval",
            "pit_ready_now": False,
        },
        {
            "provider": "Screener.in / Trendlyne / FinEdge",
            "historical_depth": "10 years on web (Screener via CMOTS)",
            "nse_coverage": "All active NSE/BSE equities (poor delisted coverage)",
            "quarterly_coverage": "Normalized 10y P&L/BS/CF ratios",
            "announcement_ts_coverage": "Limited/missing exact PIT filing timestamps on Screener",
            "filing_date_reliability": "MEDIUM-LOW (look-ahead risk from restated history)",
            "revision_restatement": "Generally overwrites historical quarters on restatement",
            "api_access": "No official bulk PIT API on Screener; commercial tiers on FinEdge",
            "cost_and_licensing": "Freemium / custom commercial; ToS prohibits unapproved scraping",
            "pit_ready_now": False,
        },
    ]
    return sanitize_dict(
        {
            "recommendation": (
                "Do NOT evaluate fundamental (N09) or PEAD (N10) alphas using yfinance or "
                "period-end-dated web tables. Acquire either (a) institutional PIT feed "
                "(CMIE Prowess / Capitaline with written approval) or (b) build an audited "
                "BSE/NSE XBRL filing-date ingestion pipeline into `.state/pit_research.db`."
            ),
            "paid_data_purchased": False,
            "providers": providers,
        }
    )


def run_phase3_11_pit_audit(
    *,
    db_path: Path = DEFAULT_PIT_V2_DB_PATH,
    raw_cache_dir: Path = DEFAULT_PIT_RAW_CACHE_DIR,
    dataset_path: Path = DEFAULT_PHASE311_DATASET_PATH,
    manifest_path: Path = DEFAULT_PHASE311_MANIFEST_PATH,
    report_path: Path = DEFAULT_PHASE311_REPORT_PATH,
    offline_cache_only: bool = False,
    refresh_ingestion: bool = True,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
    persist: bool = True,
) -> dict[str, Any]:
    """Run full Phase 3.11 PIT reconstruction, provenance export & survivorship audit."""
    with PITUniverseBuilder(db_path=db_path, raw_cache_dir=raw_cache_dir) as builder:
        ingestion_summary: dict[str, Any] = {}
        if refresh_ingestion:
            id_stats = builder.ingest_nse_identity_masters(offline_cache_only=offline_cache_only)
            mcwb_stats = builder.ingest_nse_mcwb_history(
                start_ym=(2016, 12),
                end_ym=(2025, 6),
                offline_cache_only=offline_cache_only,
            )
            ohlcv_stats = builder.ingest_raw_ohlcv_and_actions(
                universe_ids=("NIFTY50", "NIFTY_NEXT_50", "NIFTY100"),
                offline_cache_only=offline_cache_only,
            )
            ingestion_summary = {
                "identity_masters": id_stats,
                "mcwb_history": mcwb_stats,
                "ohlcv_and_actions": ohlcv_stats,
            }
        else:
            ingestion_summary = {
                "quality_audit": builder.validate_ohlcv_quality(
                    universe_ids=("NIFTY50", "NIFTY_NEXT_50", "NIFTY100")
                )
            }

        manifest = builder.provenance.export_manifest(manifest_path if persist else None)
        freeze_nifty100_research_dataset(builder, output_path=dataset_path)
        ds_loaded = load_pit_nifty50_dataset(dataset_path)

        coverage_audit = compute_universe_coverage_audit(builder)
        surv_comp = compute_matched_survivorship_comparison(
            builder,
            ds_loaded,
            slot_notional_inr=slot_notional_inr,
            slippage_bps=slippage_bps,
        )
        fund_feasibility = build_fundamental_feasibility_summary()

        # Reproducible snapshots on key regime / merger anchor dates
        snapshots: dict[str, Any] = {}
        for uid in ("NIFTY50", "NIFTY_NEXT_50", "NIFTY100"):
            snapshots[uid] = {}
            for s_dt in ("2020-03-19", "2023-07-13", "2025-06-30"):
                snap = builder.export_reproducible_snapshot(uid, s_dt, mode="strict")
                snapshots[uid][s_dt] = {
                    "snapshot_sha256": snap["snapshot_sha256"],
                    "member_count": snap["validation"]["member_count"],
                    "ohlcv_backed_count": snap["validation"]["ohlcv_backed_count"],
                    "is_valid": snap["validation"]["is_valid"],
                }

    core: dict[str, Any] = {
        "schema_version": "phase3_11_audit_v1",
        "dataset_sha256": ds_loaded.dataset_sha256,
        "manifest_sha256": manifest["manifest_sha256"],
        "cutoff_utc": ds_loaded.cutoff_utc,
        "holdout_locked_out": True,
        "holdout_window_sealed": "2025-07-01 .. 2026-12-16",
        "slot_notional_inr": slot_notional_inr,
        "slippage_bps": slippage_bps,
        "ingestion_summary": ingestion_summary,
        "manifest_summary": {
            "total_sources": manifest["total_sources"],
            "status_counts": manifest["status_counts"],
            "source_type_counts": manifest["source_type_counts"],
        },
        "coverage_audit": coverage_audit,
        "reproducible_snapshots": snapshots,
        "survivorship_comparison": surv_comp,
        "fundamental_feasibility": fund_feasibility,
    }
    clean = sanitize_dict(core)
    out_sha = canonical_sha256(clean, length=16)
    clean["output_sha256"] = out_sha
    clean["generated_at_utc"] = datetime.now(UTC).isoformat()

    if persist:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(clean, indent=2, allow_nan=False), encoding="utf-8")

    return clean


__all__ = [
    "DEFAULT_PHASE311_DATASET_PATH",
    "DEFAULT_PHASE311_MANIFEST_PATH",
    "DEFAULT_PHASE311_REPORT_PATH",
    "build_fundamental_feasibility_summary",
    "compute_matched_survivorship_comparison",
    "compute_universe_coverage_audit",
    "freeze_nifty100_research_dataset",
    "run_phase3_11_pit_audit",
]
