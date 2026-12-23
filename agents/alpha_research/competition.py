"""Factor independence audit & cross-hypothesis competition engine.

Preserves competing economic explanations without collapsing signals into an
arbitrary composite score, measures eigenvalue-based effective independent factors
(N_eff), evaluates orthogonalized incremental ICs, and tests empirical
counterfactual outcomes whenever hypotheses challenge one another.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from agents.alpha_research.contracts import (
    CompetingExplanation,
    CompetitionPatternStats,
    CrossHypothesisChallenge,
    sanitize_dict,
)
from agents.alpha_research.dataset import AlignedPanel
from agents.alpha_research.hypotheses import HYPOTHESIS_SPECS, CausalFeatureCache
from agents.alpha_research.statistics import (
    batch_spearman_rows,
    evaluate_factor_ic,
    precompute_daily_ics,
)


def _row_percentiles(row: np.ndarray) -> np.ndarray:
    """Return cross-sectional percentile in ``[0, 1]`` for finite entries."""
    out = np.full_like(row, np.nan, dtype=float)
    fin = np.isfinite(row)
    vals = row[fin]
    if len(vals) < 2:
        return out
    order = np.argsort(vals, kind="mergesort")
    ranks = np.empty(len(vals), dtype=float)
    ranks[order] = np.linspace(0.0, 1.0, len(vals))
    out[fin] = ranks
    return out


def _orthogonalize_scores(target: np.ndarray, ctrl: np.ndarray) -> np.ndarray:
    """Return row-wise cross-sectional OLS residual of ``target`` against ``[1, ctrl]``."""
    out = np.full_like(target, np.nan, dtype=float)
    for t in range(target.shape[0]):
        y_row = target[t]
        x_row = ctrl[t]
        fin = np.isfinite(y_row) & np.isfinite(x_row)
        if int(np.sum(fin)) < 15:
            continue
        y = y_row[fin]
        x = x_row[fin]
        xc = x - float(np.mean(x))
        yc = y - float(np.mean(y))
        denom = float(np.dot(xc, xc))
        slope = float(np.dot(xc, yc) / denom) if denom > 1e-12 else 0.0
        out[t, fin] = yc - slope * xc
    return out


def _effective_factors_from_corr(corr_mat: np.ndarray) -> tuple[float, list[float]]:
    if corr_mat.shape[0] == 0:
        return 0.0, []
    sym = 0.5 * (corr_mat + corr_mat.T)
    eigs = np.linalg.eigvalsh(sym)
    eigs = np.maximum(eigs, 0.0)[::-1]
    s1 = float(np.sum(eigs))
    s2 = float(np.sum(eigs**2))
    n_eff = (s1 * s1 / s2) if s2 > 1e-12 else 0.0
    return float(n_eff), [round(float(v), 4) for v in eigs]


def _compute_rank_corr_matrix(
    scores: dict[str, np.ndarray],
    keys: list[str],
    mask: np.ndarray,
    *,
    step: int = 5,
) -> np.ndarray:
    m = len(keys)
    mat = np.eye(m, dtype=float)
    valid_t = [t for t in range(len(mask)) if bool(mask[t])][::step]
    if not valid_t:
        return mat
    idx_arr = np.asarray(valid_t, dtype=np.intp)
    sliced = {k: scores[k][idx_arr] for k in keys}
    for i in range(m):
        si = sliced[keys[i]]
        for j in range(i + 1, m):
            corrs = batch_spearman_rows(si, sliced[keys[j]], min_valid=15)
            fin = corrs[np.isfinite(corrs)]
            mean_c = float(np.mean(fin)) if len(fin) else 0.0
            mat[i, j] = mean_c
            mat[j, i] = mean_c
    return mat


def compute_factor_independence(
    scores: dict[str, np.ndarray],
    panel: AlignedPanel,
) -> dict[str, Any]:
    """Audit rank correlations, N_eff eigenvalues, redundancy & orthogonalized ICs."""
    all_keys = list(HYPOTHESIS_SPECS.keys())
    new_keys = [k for k in all_keys if not HYPOTHESIS_SPECS[k].is_phase3_baseline]
    base_keys = [k for k in all_keys if HYPOTHESIS_SPECS[k].is_phase3_baseline]

    train_m = panel.split_masks["TRAIN"]
    val_m = panel.split_masks["VALIDATION"]

    corr_train = _compute_rank_corr_matrix(scores, all_keys, train_m, step=5)
    corr_val = _compute_rank_corr_matrix(scores, all_keys, val_m, step=5)

    new_idx = [all_keys.index(k) for k in new_keys]
    base_idx = [all_keys.index(k) for k in base_keys]

    n_eff_all_t, eig_all_t = _effective_factors_from_corr(corr_train)
    n_eff_new_t, eig_new_t = _effective_factors_from_corr(corr_train[np.ix_(new_idx, new_idx)])
    n_eff_base_t, eig_base_t = _effective_factors_from_corr(corr_train[np.ix_(base_idx, base_idx)])

    n_eff_all_v, _ = _effective_factors_from_corr(corr_val)
    n_eff_new_v, _ = _effective_factors_from_corr(corr_val[np.ix_(new_idx, new_idx)])

    redundant_pairs: list[dict[str, Any]] = []
    for i in range(len(all_keys)):
        for j in range(i + 1, len(all_keys)):
            rho_t = float(corr_train[i, j])
            rho_v = float(corr_val[i, j])
            if abs(rho_t) >= 0.55 or abs(rho_v) >= 0.55:
                redundant_pairs.append(
                    {
                        "factor_a": all_keys[i],
                        "factor_b": all_keys[j],
                        "train_rank_corr": round(rho_t, 4),
                        "val_rank_corr": round(rho_v, 4),
                    }
                )
    redundant_pairs.sort(key=lambda d: -abs(float(d["train_rank_corr"])))

    # Orthogonalized incremental IC per new hypothesis against best-correlated baseline & sibling
    orthogonal_results: dict[str, dict[str, Any]] = {}
    for k in new_keys:
        i_k = all_keys.index(k)
        prim_h = HYPOTHESIS_SPECS[k].primary_horizon

        # Most-correlated Phase 3 baseline on TRAIN
        best_base = max(base_keys, key=lambda b: abs(float(corr_train[i_k, all_keys.index(b)])))
        rho_base_t = float(corr_train[i_k, all_keys.index(best_base)])
        resid_base = _orthogonalize_scores(scores[k], scores[best_base])

        # Most-correlated sibling among other new hypotheses on TRAIN
        sibs = [s for s in new_keys if s != k]
        best_sib = max(sibs, key=lambda s: abs(float(corr_train[i_k, all_keys.index(s)])))
        rho_sib_t = float(corr_train[i_k, all_keys.index(best_sib)])
        resid_sib = _orthogonalize_scores(scores[k], scores[best_sib])

        hm_base_pre = precompute_daily_ics(resid_base, panel, prim_h)
        hm_base_t = evaluate_factor_ic(
            resid_base, panel, "TRAIN", train_m, prim_h, precomputed_ics=hm_base_pre
        )
        hm_base_v = evaluate_factor_ic(
            resid_base, panel, "VALIDATION", val_m, prim_h, precomputed_ics=hm_base_pre
        )
        hm_sib_pre = precompute_daily_ics(resid_sib, panel, prim_h)
        hm_sib_t = evaluate_factor_ic(
            resid_sib, panel, "TRAIN", train_m, prim_h, precomputed_ics=hm_sib_pre
        )
        hm_sib_v = evaluate_factor_ic(
            resid_sib, panel, "VALIDATION", val_m, prim_h, precomputed_ics=hm_sib_pre
        )

        orthogonal_results[k] = {
            "primary_horizon": prim_h,
            "closest_baseline": best_base,
            "train_corr_with_baseline": round(rho_base_t, 4),
            "resid_vs_baseline_train_ic": hm_base_t.mean_non_overlap_ic,
            "resid_vs_baseline_train_nw_t": hm_base_t.newey_west_tstat,
            "resid_vs_baseline_val_ic": hm_base_v.mean_non_overlap_ic,
            "resid_vs_baseline_val_nw_t": hm_base_v.newey_west_tstat,
            "resid_vs_baseline_val_sec_ic": hm_base_v.sector_neutral_ic,
            "closest_sibling": best_sib,
            "train_corr_with_sibling": round(rho_sib_t, 4),
            "resid_vs_sibling_train_ic": hm_sib_t.mean_non_overlap_ic,
            "resid_vs_sibling_train_nw_t": hm_sib_t.newey_west_tstat,
            "resid_vs_sibling_val_ic": hm_sib_v.mean_non_overlap_ic,
            "resid_vs_sibling_val_nw_t": hm_sib_v.newey_west_tstat,
        }

    # Explicit head-to-head residualization: H03_RESID_MOM vs H01_CS_MOM_12_1 & B02 vs B01
    h03_vs_h01 = _orthogonalize_scores(scores["H03_RESID_MOM_CAPM_SEC"], scores["H01_CS_MOM_12_1"])
    h01_vs_h03 = _orthogonalize_scores(scores["H01_CS_MOM_12_1"], scores["H03_RESID_MOM_CAPM_SEC"])
    b02_vs_b01 = _orthogonalize_scores(
        scores["B02_P3_REL_STRENGTH"], scores["B01_P3_MOMENTUM_CONT"]
    )

    h03_pre = precompute_daily_ics(h03_vs_h01, panel, 20)
    h03_t = evaluate_factor_ic(h03_vs_h01, panel, "TRAIN", train_m, 20, precomputed_ics=h03_pre)
    h03_v = evaluate_factor_ic(h03_vs_h01, panel, "VALIDATION", val_m, 20, precomputed_ics=h03_pre)

    h01_pre = precompute_daily_ics(h01_vs_h03, panel, 20)
    h01_t = evaluate_factor_ic(h01_vs_h03, panel, "TRAIN", train_m, 20, precomputed_ics=h01_pre)
    h01_v = evaluate_factor_ic(h01_vs_h03, panel, "VALIDATION", val_m, 20, precomputed_ics=h01_pre)

    b02_pre = precompute_daily_ics(b02_vs_b01, panel, 20)
    b02_t = evaluate_factor_ic(b02_vs_b01, panel, "TRAIN", train_m, 20, precomputed_ics=b02_pre)
    b02_v = evaluate_factor_ic(b02_vs_b01, panel, "VALIDATION", val_m, 20, precomputed_ics=b02_pre)

    pair_orth = {
        "H03_resid_after_H01": {
            "train_ic": h03_t.mean_non_overlap_ic,
            "train_nw_t": h03_t.newey_west_tstat,
            "val_ic": h03_v.mean_non_overlap_ic,
            "val_nw_t": h03_v.newey_west_tstat,
        },
        "H01_mom_after_H03": {
            "train_ic": h01_t.mean_non_overlap_ic,
            "train_nw_t": h01_t.newey_west_tstat,
            "val_ic": h01_v.mean_non_overlap_ic,
            "val_nw_t": h01_v.newey_west_tstat,
        },
        "P3_B02_rs_after_B01_mom": {
            "train_ic": b02_t.mean_non_overlap_ic,
            "train_nw_t": b02_t.newey_west_tstat,
            "val_ic": b02_v.mean_non_overlap_ic,
            "val_nw_t": b02_v.newey_west_tstat,
        },
    }

    return sanitize_dict(
        {
            "factor_order": all_keys,
            "train_rank_corr_matrix": corr_train.tolist(),
            "val_rank_corr_matrix": corr_val.tolist(),
            "effective_factors": {
                "all_17_train": round(n_eff_all_t, 3),
                "all_17_val": round(n_eff_all_v, 3),
                "new_12_train": round(n_eff_new_t, 3),
                "new_12_val": round(n_eff_new_v, 3),
                "phase3_baselines_5_train": round(n_eff_base_t, 3),
                "train_eigenvalues_all_17": eig_all_t,
                "train_eigenvalues_new_12": eig_new_t,
                "train_eigenvalues_base_5": eig_base_t,
            },
            "redundant_pairs": redundant_pairs,
            "orthogonal_incremental_ic": orthogonal_results,
            "pairwise_orthogonal_tests": pair_orth,
        }
    )


def _perm_p_diff(
    a: np.ndarray, b: np.ndarray, *, n_perm: int = 1000, seed: int = 42
) -> float | None:
    """Two-sided permutation test for difference in means ``mean(a) - mean(b)``."""
    if len(a) < 5 or len(b) < 5:
        return None
    obs = abs(float(np.mean(a) - np.mean(b)))
    pool = np.concatenate([a, b])
    na = len(a)
    rng = np.random.default_rng(seed)
    exceed = 0
    for _ in range(n_perm):
        perm = rng.permutation(pool)
        diff = abs(float(np.mean(perm[:na]) - np.mean(perm[na:])))
        if diff >= obs - 1e-12:
            exceed += 1
    return float((exceed + 1) / (n_perm + 1))


class ResearchCompetitionEngine:
    """Structured competition engine tracking competing explanations & challenges."""

    def explain_date_stock(
        self,
        panel: AlignedPanel,
        scores: dict[str, np.ndarray],
        fc: CausalFeatureCache,
        t: int,
        j: int,
        pcts_cache: dict[str, np.ndarray] | None = None,
    ) -> tuple[list[CompetingExplanation], list[CrossHypothesisChallenge]]:
        """Return structured explanations and inter-hypothesis challenges at ``(t, j)``."""
        key_factors = (
            "H01_CS_MOM_12_1",
            "H03_RESID_MOM_CAPM_SEC",
            "H04_ST_REVERSAL_5D",
            "H05_SECTOR_ROTATION",
            "H06_VOL_COMPRESSION_BREAK",
            "H07_REL_VOL_PARTICIPATION",
            "H08_BREADTH_DIVERGENCE",
            "H09_UPTREND_DISLOCATION_MR",
            "H10_TREND_PERSIST_EXHAUST",
            "H12_LOW_VOL_QUALITY_TILT",
        )
        explanations: list[CompetingExplanation] = []
        pct_at_j: dict[str, float] = {}
        z_at_j: dict[str, float] = {}

        for hid in key_factors:
            z_val = float(scores[hid][t, j])
            if not math.isfinite(z_val):
                continue
            if pcts_cache is not None and hid in pcts_cache:
                p_val = float(pcts_cache[hid][j])
            else:
                p_val = float(_row_percentiles(scores[hid][t])[j])
            if not math.isfinite(p_val):
                continue
            pct_at_j[hid] = p_val
            z_at_j[hid] = z_val
            stance = "BULLISH" if p_val >= 0.70 else ("BEARISH" if p_val <= 0.30 else "NEUTRAL")
            explanations.append(
                CompetingExplanation(
                    hypothesis_id=hid,
                    stance=stance,
                    percentile=p_val,
                    z_score=z_val,
                    rationale=f"Rank {p_val * 100:.0f}th pct (z={z_val:+.2f})",
                )
            )

        challenges: list[CrossHypothesisChallenge] = []
        sym = panel.symbols[j]
        date_iso = panel.date_isos[t]
        fwd20 = panel.fwd_ret[20][t, j]
        fwd_net_pct = float((fwd20 - 0.0061) * 100.0) if math.isfinite(float(fwd20)) else None

        # Pattern 1: Momentum top quintile vs. Residual Momentum weak (sector/beta driven)
        if (
            pct_at_j.get("H01_CS_MOM_12_1", 0.0) >= 0.80
            and pct_at_j.get("H03_RESID_MOM_CAPM_SEC", 1.0) <= 0.50
        ):
            challenges.append(
                CrossHypothesisChallenge(
                    pattern_id="MOM_VS_RESIDUAL",
                    challenger_id="H03_RESID_MOM_CAPM_SEC",
                    target_id="H01_CS_MOM_12_1",
                    symbol=sym,
                    date_iso=date_iso,
                    severity=round(1.0 - pct_at_j["H03_RESID_MOM_CAPM_SEC"], 3),
                    explanation=(
                        f"{sym} top-20% 12-1m mom ({pct_at_j['H01_CS_MOM_12_1'] * 100:.0f}p) "
                        "but bottom-half Residual Mom "
                        f"({pct_at_j['H03_RESID_MOM_CAPM_SEC'] * 100:.0f}p): "
                        "strength is explained by market beta/sector wave rather than stock alpha."
                    ),
                    fwd_20d_net_pct=fwd_net_pct,
                )
            )

        # Pattern 2: Momentum top quintile vs. Parabolic Exhaustion / Overextension
        ext_atr = (
            float((panel.close[t, j] - fc.sma50[t, j]) / max(float(fc.atr14[t, j]), 1e-6))
            if math.isfinite(float(fc.sma50[t, j])) and math.isfinite(float(fc.atr14[t, j]))
            else 0.0
        )
        rsi_v = float(fc.rsi14[t, j])
        if pct_at_j.get("H01_CS_MOM_12_1", 0.0) >= 0.80 and (
            ext_atr > 2.5 or rsi_v > 70.0 or pct_at_j.get("H09_UPTREND_DISLOCATION_MR", 1.0) <= 0.20
        ):
            challenges.append(
                CrossHypothesisChallenge(
                    pattern_id="MOM_VS_EXHAUSTION",
                    challenger_id="H09_UPTREND_DISLOCATION_MR",
                    target_id="H01_CS_MOM_12_1",
                    symbol=sym,
                    date_iso=date_iso,
                    severity=round(min(1.0, max(0.3, ext_atr / 5.0)), 3),
                    explanation=(
                        f"{sym} mom leadership ({pct_at_j['H01_CS_MOM_12_1'] * 100:.0f}p) "
                        f"but is overextended ({ext_atr:.1f}x ATR above SMA50, RSI={rsi_v:.1f})."
                    ),
                    fwd_20d_net_pct=fwd_net_pct,
                )
            )

        # Pattern 3: Momentum top quintile during negative Breadth Divergence
        db20 = float(fc.d_breadth_20d[t]) if math.isfinite(float(fc.d_breadth_20d[t])) else 0.0
        br50 = float(panel.breadth_above_sma50[t])
        if pct_at_j.get("H01_CS_MOM_12_1", 0.0) >= 0.80 and (db20 < -0.08 or br50 < 0.45):
            challenges.append(
                CrossHypothesisChallenge(
                    pattern_id="MOM_VS_BREADTH",
                    challenger_id="H08_BREADTH_DIVERGENCE",
                    target_id="H01_CS_MOM_12_1",
                    symbol=sym,
                    date_iso=date_iso,
                    severity=round(min(1.0, max(0.3, 0.55 - br50)), 3),
                    explanation=(
                        f"Momentum candidate {sym} challenged by deteriorating universe breadth "
                        f"(breadth>SMA50={br50 * 100:.1f}%, 20d d_breadth={db20 * 100:+.1f}%)."
                    ),
                    fwd_20d_net_pct=fwd_net_pct,
                )
            )

        # Pattern 4: Short-term reversal top quintile while below SMA200 / weak residual drift
        below_200 = math.isfinite(float(fc.sma200[t, j])) and panel.close[t, j] < fc.sma200[t, j]
        if pct_at_j.get("H04_ST_REVERSAL_5D", 0.0) >= 0.80 and (
            below_200 or pct_at_j.get("H03_RESID_MOM_CAPM_SEC", 1.0) <= 0.30
        ):
            challenges.append(
                CrossHypothesisChallenge(
                    pattern_id="REVERSAL_VS_TREND",
                    challenger_id="H03_RESID_MOM_CAPM_SEC",
                    target_id="H04_ST_REVERSAL_5D",
                    symbol=sym,
                    date_iso=date_iso,
                    severity=0.75,
                    explanation=(
                        f"Short-term reversal bounce setup on {sym} contradicted by broken trend "
                        f"(C<SMA200={below_200}, "
                        f"ResidMom={pct_at_j.get('H03_RESID_MOM_CAPM_SEC', 0.0) * 100:.0f}p)."
                    ),
                    fwd_20d_net_pct=fwd_net_pct,
                )
            )

        # Pattern 5: Sector Rotation leader contradicted by Heavy Selling Volume / Laggard Price
        if pct_at_j.get("H05_SECTOR_ROTATION", 0.0) >= 0.80 and (
            pct_at_j.get("H07_REL_VOL_PARTICIPATION", 1.0) <= 0.25
            or pct_at_j.get("H03_RESID_MOM_CAPM_SEC", 1.0) <= 0.35
        ):
            challenges.append(
                CrossHypothesisChallenge(
                    pattern_id="SECTOR_VS_STOCK_DISCONFIRM",
                    challenger_id="H07_REL_VOL_PARTICIPATION",
                    target_id="H05_SECTOR_ROTATION",
                    symbol=sym,
                    date_iso=date_iso,
                    severity=0.6,
                    explanation=(
                        f"{sym} boosted by leading {panel.sectors[j]} sector "
                        f"({pct_at_j['H05_SECTOR_ROTATION'] * 100:.0f}p), "
                        "but stock-level participation/residual strength is weak."
                    ),
                    fwd_20d_net_pct=fwd_net_pct,
                )
            )

        return explanations, challenges

    def evaluate_competition_counterfactuals(
        self,
        panel: AlignedPanel,
        scores: dict[str, np.ndarray],
        fc: CausalFeatureCache,
    ) -> dict[str, Any]:
        """Quantify counterfactual net returns of Unchallenged vs. Challenged cohorts."""
        cost_round_trip = 0.0061  # ~61 bps CNC round-trip at ₹25k slot + 5 bps/side slippage

        patterns_meta = {
            "MOM_VS_RESIDUAL": (
                "H01_CS_MOM_12_1 top-20% challenged by weak H03_RESID_MOM (<=50p)",
                20,
                "H01_CS_MOM_12_1",
            ),
            "MOM_VS_EXHAUSTION": (
                "H01_CS_MOM_12_1 top-20% challenged by extension (>2.5 ATR/RSI>70/H09<=20p)",
                20,
                "H01_CS_MOM_12_1",
            ),
            "MOM_VS_BREADTH": (
                "H01_CS_MOM_12_1 top-20% challenged by weak/falling market breadth",
                20,
                "H01_CS_MOM_12_1",
            ),
            "REVERSAL_VS_TREND": (
                "H04_ST_REVERSAL_5D top-20% challenged by C<SMA200 or weak residual mom",
                10,
                "H04_ST_REVERSAL_5D",
            ),
            "SECTOR_VS_STOCK_DISCONFIRM": (
                "H05_SECTOR_ROTATION top-20% challenged by weak stock volume/residual",
                20,
                "H05_SECTOR_ROTATION",
            ),
        }

        stats_list: list[CompetitionPatternStats] = []
        sample_cases: list[dict[str, Any]] = []

        for split_name in ("TRAIN", "VALIDATION"):
            mask = panel.split_masks[split_name]
            t_all = [t for t in range(len(panel.dates)) if bool(mask[t])]
            if not t_all:
                continue

            for pat_id, (desc, horizon, target_id) in patterns_meta.items():
                stepped_t = t_all[0::horizon]
                unchal: list[float] = []
                chal: list[float] = []
                fwd_h = panel.fwd_ret[horizon]

                for t in stepped_t:
                    pcts_cache = {
                        hid: _row_percentiles(scores[hid][t])
                        for hid in (
                            "H01_CS_MOM_12_1",
                            "H03_RESID_MOM_CAPM_SEC",
                            "H04_ST_REVERSAL_5D",
                            "H05_SECTOR_ROTATION",
                            "H06_VOL_COMPRESSION_BREAK",
                            "H07_REL_VOL_PARTICIPATION",
                            "H08_BREADTH_DIVERGENCE",
                            "H09_UPTREND_DISLOCATION_MR",
                            "H10_TREND_PERSIST_EXHAUST",
                            "H12_LOW_VOL_QUALITY_TILT",
                        )
                    }
                    tgt_pct = pcts_cache[target_id]
                    for j in range(len(panel.symbols)):
                        p_tgt = float(tgt_pct[j])
                        f_ret = float(fwd_h[t, j])
                        if not (math.isfinite(p_tgt) and p_tgt >= 0.80 and math.isfinite(f_ret)):
                            continue
                        net_pct = (f_ret - cost_round_trip) * 100.0
                        exps, chs = self.explain_date_stock(panel, scores, fc, t, j, pcts_cache)
                        hit = [c for c in chs if c.pattern_id == pat_id]
                        if hit:
                            chal.append(net_pct)
                            if (
                                split_name == "VALIDATION"
                                and len(sample_cases) < 12
                                and len(hit) > 0
                            ):
                                sample_cases.append(
                                    {
                                        "pattern_id": pat_id,
                                        "symbol": panel.symbols[j],
                                        "sector": panel.sectors[j],
                                        "date": panel.date_isos[t],
                                        "regime": panel.regimes[t],
                                        "challenge": hit[0].to_dict(),
                                        "competing_explanations": [e.to_dict() for e in exps],
                                    }
                                )
                        else:
                            unchal.append(net_pct)

                u_arr = np.asarray(unchal, dtype=float)
                c_arr = np.asarray(chal, dtype=float)
                u_mean = float(np.mean(u_arr)) if len(u_arr) else None
                c_mean = float(np.mean(c_arr)) if len(c_arr) else None
                spread = (u_mean - c_mean) if (u_mean is not None and c_mean is not None) else None
                p_val = _perm_p_diff(u_arr, c_arr, n_perm=800, seed=77 + horizon)
                stats_list.append(
                    CompetitionPatternStats(
                        pattern_id=pat_id,
                        description=desc,
                        split_name=split_name,
                        horizon_days=horizon,
                        n_unchallenged=len(u_arr),
                        unchallenged_mean_net_pct=u_mean,
                        unchallenged_win_rate_pct=float(np.mean(u_arr > 0) * 100.0)
                        if len(u_arr)
                        else None,
                        n_challenged=len(c_arr),
                        challenged_mean_net_pct=c_mean,
                        challenged_win_rate_pct=float(np.mean(c_arr > 0) * 100.0)
                        if len(c_arr)
                        else None,
                        spread_unchallenged_minus_challenged_pct=spread,
                        permutation_p_value=p_val,
                    )
                )

        return sanitize_dict(
            {
                "patterns": [s.to_dict() for s in stats_list],
                "validation_case_studies": sample_cases,
            }
        )
