"""Phase 3.7 Alpha Research Orchestrator & Hypothesis Classification Gate.

Executes all 12 candidate hypotheses (A–J) alongside 5 Phase 3 baselines
across 4 forward horizons (5, 10, 20, 30 sessions) strictly on frozen data
``<= 2025-06-30`` (zero Holdout leakage), applies Benjamini-Hochberg FDR and
Holm-Bonferroni multiple-testing controls, evaluates realistic CNC portfolio
economics, audits factor independence & cross-hypothesis competition, and
writes `.reports/phase3_7_alpha_research.json`.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from agents.alpha_research.competition import (
    ResearchCompetitionEngine,
    compute_factor_independence,
)
from agents.alpha_research.contracts import (
    AlphaHypothesisSpec,
    HorizonMetrics,
    HypothesisEvidenceRecord,
    Phase37ResearchReport,
    PortfolioSimMetrics,
    ResearchStatus,
    sanitize_json,
)
from agents.alpha_research.dataset import (
    DEFAULT_DATASET_PATH,
    HORIZONS,
    PHASE37_RESEARCH_CUTOFF_UTC,
    AlignedPanel,
    FrozenResearchDataset,
    build_aligned_panel,
    freeze_phase37_dataset,
    load_research_dataset,
)
from agents.alpha_research.hypotheses import (
    HYPOTHESIS_SPECS,
    build_feature_cache,
    compute_all_hypothesis_scores,
)
from agents.alpha_research.statistics import (
    benjamini_hochberg_fdr,
    evaluate_factor_ic,
    holm_bonferroni,
    precompute_daily_ics,
    simulate_cross_sectional_portfolios,
)

DEFAULT_RESEARCH_REPORT_PATH = Path(".reports/phase3_7_alpha_research.json")


def classify_hypothesis(
    *,
    spec: AlphaHypothesisSpec,
    train_hm: HorizonMetrics,
    val_hm: HorizonMetrics,
    val_early_hm: HorizonMetrics,
    val_late_hm: HorizonMetrics,
    train_port: PortfolioSimMetrics,
    val_port: PortfolioSimMetrics,
    all_port: PortfolioSimMetrics,
    orth_info: dict[str, Any] | None,
) -> tuple[ResearchStatus, str]:
    """Pre-committed empirical classification rule (strictly TRAIN + VALIDATION only)."""
    if train_hm.n_non_overlap < 10 or val_hm.n_non_overlap < 8:
        return (
            ResearchStatus.REQUIRES_MORE_DATA,
            "Insufficient non-overlapping steps "
            f"(train={train_hm.n_non_overlap}, val={val_hm.n_non_overlap}).",
        )

    t_ic = train_hm.mean_non_overlap_ic or 0.0
    v_ic = val_hm.mean_non_overlap_ic or 0.0
    ve_ic = val_early_hm.mean_non_overlap_ic or 0.0
    vl_ic = val_late_hm.mean_non_overlap_ic or 0.0
    t_nw = train_hm.newey_west_tstat or 0.0
    v_nw = val_hm.newey_west_tstat or 0.0
    v_med_t = val_hm.median_offset_tstat or 0.0
    q_t = train_hm.bh_q_value if train_hm.bh_q_value is not None else 1.0
    q_v = val_hm.bh_q_value if val_hm.bh_q_value is not None else 1.0
    sec_v = val_hm.sector_neutral_ic if val_hm.sector_neutral_ic is not None else v_ic

    val_ex_eqw = val_port.q5_net_excess_vs_eqw_pct
    val_net_ret = val_port.q5_net_total_return_pct
    train_ex_eqw = train_port.q5_net_excess_vs_eqw_pct
    cost_ann = val_port.cost_drag_annual_pct

    # Check calendar phase-offset consistency (percentage of offsets >= EQW or positive)
    cal_vals = list(val_port.calendar_offset_net_returns.values())
    cal_pos = sum(1 for x in cal_vals if x > 0)

    # Clear economic or statistical failure => REJECTED
    if t_ic <= 0.005 and v_ic <= 0.005:
        return (
            ResearchStatus.REJECTED,
            f"No predictive rank information in either TRAIN (IC={t_ic:+.4f}, q={q_t:.3f}) "
            f"or VALIDATION (IC={v_ic:+.4f}, q={q_v:.3f}).",
        )

    if v_ic > 0.0 and cost_ann > 15.0 and val_ex_eqw < -3.0:
        return (
            ResearchStatus.REJECTED,
            f"Gross predictability (VAL IC={v_ic:+.4f}) is economically untradeable under "
            f"Upstox CNC fees: annual cost drag={cost_ann:.2f}%, net excess={val_ex_eqw:+.2f}%.",
        )

    if v_ic < 0.0 and val_ex_eqw < -1.0:
        return (
            ResearchStatus.REJECTED,
            f"Negative out-of-sample VALIDATION rank IC ({v_ic:+.4f}, t={v_nw:+.2f}) "
            f"and negative net CNC excess vs Equal-Weight ({val_ex_eqw:+.2f}%).",
        )

    if min(q_t, q_v) > 0.25 and abs(t_nw) < 1.25 and abs(v_nw) < 1.25 and val_ex_eqw <= 0.0:
        return (
            ResearchStatus.REJECTED,
            f"Fails statistical significance (TRAIN t={t_nw:+.2f} q={q_t:.3f}, "
            f"VAL t={v_nw:+.2f} q={q_v:.3f}) with zero economic excess ({val_ex_eqw:+.2f}%).",
        )

    # Strict PROMISING gate: multi-period IC stability + FDR + economic viability after CNC costs
    is_sector_macro = spec.category.name == "SECTOR_ROTATION"
    neutral_ok = True if is_sector_macro else (sec_v > 0.005)
    multi_period_ok = (t_ic > 0.015) and (v_ic > 0.015) and ((ve_ic > 0.0) or (vl_ic > 0.0))
    sig_ok = (
        (q_t <= 0.10 or q_v <= 0.10)
        and (v_nw >= 1.50 or t_nw >= 1.65)
        and (v_med_t >= 0.80 or v_nw >= 1.65)
    )
    econ_ok = (val_ex_eqw > 0.0 and val_net_ret > 0.0) or (
        val_port.q5_net_sharpe is not None
        and val_port.q5_net_sharpe > 0.8
        and val_port.q5_net_max_drawdown_pct < 12.0
        and all_port.q5_net_excess_vs_eqw_pct > 0.0
    )

    if (
        multi_period_ok
        and sig_ok
        and neutral_ok
        and econ_ok
        and cal_pos >= max(1, len(cal_vals) // 2)
    ):
        orth_note = ""
        if orth_info is not None:
            r_b = orth_info.get("resid_vs_baseline_val_ic")
            if r_b is not None:
                orth_note = f" Orthogonal VAL IC vs {orth_info['closest_baseline']}={r_b:+.4f}."
        return (
            ResearchStatus.PROMISING,
            f"Reproducible positive IC in TRAIN ({t_ic:+.4f}, t={t_nw:+.2f}, q={q_t:.3f}) and "
            f"VALIDATION ({v_ic:+.4f}, t={v_nw:+.2f}, q={q_v:.3f}; VAL_EARLY={ve_ic:+.4f}, "
            f"VAL_LATE={vl_ic:+.4f}); positive net CNC excess (TRAIN={train_ex_eqw:+.2f}%, "
            f"VAL={val_ex_eqw:+.2f}%, cost drag={cost_ann:.2f}%/yr).{orth_note}",
        )

    # Otherwise INCONCLUSIVE (mixed regime persistence, weak FDR, or cost drag erosion)
    return (
        ResearchStatus.INCONCLUSIVE,
        f"Mixed/regime-fragile evidence: TRAIN IC={t_ic:+.4f} (t={t_nw:+.2f}, q={q_t:.3f}, "
        f"netEx={train_ex_eqw:+.2f}%), VAL IC={v_ic:+.4f} (t={v_nw:+.2f}, q={q_v:.3f}, "
        f"VAL_EARLY={ve_ic:+.4f}, VAL_LATE={vl_ic:+.4f}, SecNeut={sec_v:+.4f}, "
        f"VAL netEx={val_ex_eqw:+.2f}%, cost={cost_ann:.2f}%/yr).",
    )


def _split_summary(panel: AlignedPanel, split_name: str, mask: np.ndarray) -> dict[str, Any]:
    idx = np.where(mask)[0]
    if len(idx) == 0:
        return {"days": 0}
    i0, i1 = int(idx[0]), int(idx[-1])
    b_ret = (float(panel.bench_close[i1] / panel.bench_close[i0] - 1.0)) * 100.0
    # Equal-weight universe buy-and-hold over identical dates
    ratios = panel.close[i1] / np.where(panel.close[i0] > 0, panel.close[i0], np.nan) - 1.0
    fin = ratios[np.isfinite(ratios)]
    eqw_ret = float(np.mean(fin) * 100.0) if len(fin) else 0.0
    reg_counts = Counter(panel.regimes[i] for i in idx)
    return {
        "name": split_name,
        "start_date": panel.date_isos[i0],
        "end_date": panel.date_isos[i1],
        "trading_days": int(len(idx)),
        "nifty50_total_return_pct": round(b_ret, 3),
        "universe_eqw_total_return_pct": round(eqw_ret, 3),
        "regimes": dict(sorted(reg_counts.items())),
    }


def run_phase3_7_research(
    *,
    dataset_path: Path = DEFAULT_DATASET_PATH,
    output_path: Path = DEFAULT_RESEARCH_REPORT_PATH,
    freeze: bool = False,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
    dataset: FrozenResearchDataset | None = None,
) -> dict[str, Any]:
    """Execute the full Phase 3.7 Cross-Sectional Alpha Research Study."""
    if dataset is not None:
        ds = dataset
    elif freeze or not dataset_path.exists():
        ds = freeze_phase37_dataset(output_path=dataset_path)
    else:
        ds = load_research_dataset(dataset_path)

    panel = build_aligned_panel(ds)
    fc = build_feature_cache(panel)
    scores = compute_all_hypothesis_scores(panel, fc)

    train_mask = panel.split_masks["TRAIN"]
    val_mask = panel.split_masks["VALIDATION"]
    val_early_mask = panel.split_masks["VAL_EARLY"]
    val_late_mask = panel.split_masks["VAL_LATE"]
    all_mask = train_mask | val_mask

    eval_splits: dict[str, np.ndarray] = {
        "TRAIN": train_mask,
        "VALIDATION": val_mask,
        "VAL_EARLY": val_early_mask,
        "VAL_LATE": val_late_mask,
        "ALL_RESEARCH": all_mask,
    }

    # Step 1: Evaluate all 17 hypotheses x 5 splits x 4 horizons (precomputing daily ICs once per h)
    raw_hm: dict[str, dict[str, dict[int, HorizonMetrics]]] = {
        hid: {sp_name: {} for sp_name in eval_splits} for hid in scores
    }
    for hid, sc in scores.items():
        for h in HORIZONS:
            pre_ics = precompute_daily_ics(sc, panel, h)
            for sp_name, sp_mask in eval_splits.items():
                raw_hm[hid][sp_name][h] = evaluate_factor_ic(
                    sc, panel, sp_name, sp_mask, h, precomputed_ics=pre_ics
                )

    # Step 2: Apply BH-FDR & Holm-Bonferroni at primary horizon across all 17 hypotheses per split
    for sp_name in eval_splits:
        p_map: dict[str, float] = {}
        for hid, spec in HYPOTHESIS_SPECS.items():
            hm = raw_hm[hid][sp_name][spec.primary_horizon]
            if hm.p_value_two_sided is not None:
                p_map[hid] = hm.p_value_two_sided
        bh_q = benjamini_hochberg_fdr(p_map)
        holm_p = holm_bonferroni(p_map)
        for hid in p_map:
            hm = raw_hm[hid][sp_name][HYPOTHESIS_SPECS[hid].primary_horizon]
            hm.bh_q_value = bh_q.get(hid)
            hm.holm_p_value = holm_p.get(hid)

        # Also compute BH-FDR across every (hid, horizon) cell (17 x 4 = 68 tests) for strict audit
        p_all_h: dict[str, float] = {}
        for hid in HYPOTHESIS_SPECS:
            for h in HORIZONS:
                hm = raw_hm[hid][sp_name][h]
                if hm.p_value_two_sided is not None:
                    p_all_h[f"{hid}:{h}"] = hm.p_value_two_sided
        bh_all = benjamini_hochberg_fdr(p_all_h)
        holm_all = holm_bonferroni(p_all_h)
        for hid, spec in HYPOTHESIS_SPECS.items():
            for h in HORIZONS:
                if h == spec.primary_horizon:
                    continue
                hm = raw_hm[hid][sp_name][h]
                hm.bh_q_value = bh_all.get(f"{hid}:{h}")
                hm.holm_p_value = holm_all.get(f"{hid}:{h}")

    # Step 3: Realistic CNC portfolio simulation (at primary horizon + 20d/30d check)
    port_results: dict[str, dict[str, PortfolioSimMetrics]] = {}
    for hid, spec in HYPOTHESIS_SPECS.items():
        sc = scores[hid]
        prim_h = spec.primary_horizon
        port_results[hid] = {
            f"TRAIN_h{prim_h}": simulate_cross_sectional_portfolios(
                sc,
                panel,
                "TRAIN",
                train_mask,
                prim_h,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            ),
            f"VALIDATION_h{prim_h}": simulate_cross_sectional_portfolios(
                sc,
                panel,
                "VALIDATION",
                val_mask,
                prim_h,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            ),
            f"VAL_LATE_h{prim_h}": simulate_cross_sectional_portfolios(
                sc,
                panel,
                "VAL_LATE",
                val_late_mask,
                prim_h,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            ),
            f"ALL_RESEARCH_h{prim_h}": simulate_cross_sectional_portfolios(
                sc,
                panel,
                "ALL_RESEARCH",
                all_mask,
                prim_h,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            ),
        }
        # Also simulate at 30d if primary_horizon != 30 to compare cost attenuation on slower holds
        if prim_h != 30:
            port_results[hid]["VALIDATION_h30"] = simulate_cross_sectional_portfolios(
                sc,
                panel,
                "VALIDATION",
                val_mask,
                30,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            )

    # Step 4: Factor Independence & Cross-Hypothesis Competition
    factor_indep = compute_factor_independence(scores, panel)
    orth_map = factor_indep.get("orthogonal_incremental_ic", {})
    comp_engine = ResearchCompetitionEngine()
    comp_summary = comp_engine.evaluate_competition_counterfactuals(panel, scores, fc)

    # Step 5: Build formal classified HypothesisEvidenceRecords
    records: dict[str, HypothesisEvidenceRecord] = {}
    status_counts: Counter[str] = Counter()

    for hid, spec in HYPOTHESIS_SPECS.items():
        prim_h = spec.primary_horizon
        t_hm = raw_hm[hid]["TRAIN"][prim_h]
        v_hm = raw_hm[hid]["VALIDATION"][prim_h]
        ve_hm = raw_hm[hid]["VAL_EARLY"][prim_h]
        vl_hm = raw_hm[hid]["VAL_LATE"][prim_h]

        t_port = port_results[hid][f"TRAIN_h{prim_h}"]
        v_port = port_results[hid][f"VALIDATION_h{prim_h}"]
        a_port = port_results[hid][f"ALL_RESEARCH_h{prim_h}"]

        status, rationale = classify_hypothesis(
            spec=spec,
            train_hm=t_hm,
            val_hm=v_hm,
            val_early_hm=ve_hm,
            val_late_hm=vl_hm,
            train_port=t_port,
            val_port=v_port,
            all_port=a_port,
            orth_info=orth_map.get(hid),
        )
        status_counts[str(status)] += 1

        sec_n = v_hm.sector_neutral_ic if v_hm.sector_neutral_ic is not None else 0.0
        mkt_n = v_hm.market_neutral_ic if v_hm.market_neutral_ic is not None else 0.0
        tests_summary = (
            f"Spearman non-overlap IC & Newey-West HAC (lags={prim_h - 1}); "
            f"BH-FDR & Holm across 17 factors; 800x block bootstrap CI; "
            f"SecNeut={sec_n:+.4f}, MktNeut={mkt_n:+.4f}."
        )
        hm_str = {sp: {str(h): m for h, m in hm_map.items()} for sp, hm_map in raw_hm[hid].items()}
        records[hid] = HypothesisEvidenceRecord(
            spec=spec,
            status=status,
            decision_rationale=rationale,
            statistical_tests_summary=tests_summary,
            horizon_metrics=hm_str,
            portfolio_metrics=port_results[hid],
            orthogonal_ic=orth_map.get(hid, {}),
        )

    splits_meta = {
        sp_name: _split_summary(panel, sp_name, sp_mask) for sp_name, sp_mask in eval_splits.items()
    }
    regime_dist = {
        sp_name: dict(sorted(Counter(panel.regimes[i] for i in np.where(sp_mask)[0]).items()))
        for sp_name, sp_mask in eval_splits.items()
    }

    report_obj = Phase37ResearchReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        research_cutoff_utc=PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        holdout_locked_out=True,
        dataset_sha256=panel.dataset_sha256,
        universe_count=len(panel.symbols),
        date_range={
            "first_bar": panel.date_isos[0],
            "last_bar": panel.date_isos[-1],
            "total_bars": str(len(panel.dates)),
        },
        splits=splits_meta,
        regime_distribution=regime_dist,
        survivorship_bias_disclosure=ds.survivorship_bias_disclosure,
        hypotheses=records,
        factor_independence=factor_indep,
        competition_summary=comp_summary,
        status_counts=dict(sorted(status_counts.items())),
        output_sha256="",
    )

    body = report_obj.to_dict()
    # Deterministic hash over core empirical fields (excluding generated_at_utc & output_sha256)
    hash_payload = {k: v for k, v in body.items() if k not in {"generated_at_utc", "output_sha256"}}
    out_sha = hashlib.sha256(
        json.dumps(hash_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    body["output_sha256"] = out_sha

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(sanitize_json(body), indent=2, allow_nan=False),
        encoding="utf-8",
    )
    return body
