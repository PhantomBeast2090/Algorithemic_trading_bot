"""Phase 3.8 Alpha Refinement & Execution-Venue Separation Research Engine.

Built strictly on Phase 3.7's frozen dataset (``<= 2025-06-30``, Holdout locked out)
to evaluate three targeted hypotheses before any Holdout unlock or Phase 4 work:

1. **Track 1 (True Residual Momentum):** Eliminates Phase 3.7's in-sample OLS intercept
   identity via zero-intercept (``R01``, ``R03``) and out-of-sample beta (``R02``) models,
   plus slow momentum paired with 5d pullback timing (``R04``, ``R05``).
2. **Track 2 (Turnover-Regulated CNC Overlays):** Evaluates rank-hysteresis banding
   (``R06``), causal inverse-volatility weighting (``R07``), and breadth-gated
   ``GOLDBEES.NS`` defensive allocation (``R08``) under exact Upstox CNC fees.
3. **Track 3 (SEBI-Compliant Venue Economics & Break-Even):** Compares CNC delivery
   (``₹25k`` / ``₹100k`` statutory floor), genuine 1-day intraday MIS (``O[t+1] -> C[t+1]``),
   and NSE Single-Stock F&O proxy, plus empirical break-even friction curves.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from agents.alpha_research.contracts import (
    HorizonMetrics,
    ResearchStatus,
    sanitize_dict,
)
from agents.alpha_research.dataset import (
    DEFAULT_DATASET_PATH,
    HORIZONS,
    PHASE37_RESEARCH_CUTOFF_UTC,
    TRAIN_END_UTC,
    AlignedPanel,
    FrozenResearchDataset,
    _align_series_to_calendar,
    build_aligned_panel,
    load_research_dataset,
)
from agents.alpha_research.hypotheses import (
    CausalFeatureCache,
    build_feature_cache,
    compute_all_hypothesis_scores,
    cross_sectional_zscore,
)
from agents.alpha_research.statistics import (
    _compute_profit_factor,
    _leg_cost_frac,
    _max_drawdown_pct,
    batch_spearman_rows,
    benjamini_hochberg_fdr,
    block_bootstrap_ci,
    evaluate_factor_ic,
    holm_bonferroni,
    newey_west_tstat,
    precompute_daily_ics,
)
from backtesting.costs import CostModel

DEFAULT_REFINEMENT_REPORT_PATH = Path(".reports/phase3_8_alpha_refinement.json")

REFINEMENT_FACTOR_META: dict[str, dict[str, Any]] = {
    "R01_NOINT_RESID_MOM_6M": {
        "name": "Zero-Intercept 6-0.5m Market+Sector Residual Momentum",
        "track": "TRACK_1_RESID_MOM",
        "primary_horizon": 20,
        "definition": (
            "sum(e[t-125..t-10]) / (std*sqrt(116)) from zero-intercept 126d OLS on [Mkt, SecLOO]"
        ),
    },
    "R02_OOS_BETA_RESID_MOM_6M": {
        "name": "Prior-Window Beta 6-0.5m Idiosyncratic Drift",
        "track": "TRACK_1_RESID_MOM",
        "primary_horizon": 20,
        "definition": (
            "Betas [mkt, sec] estimated on [t-251..t-126]; excess alpha over [t-125..t-10] "
            "without alpha subtraction"
        ),
    },
    "R03_NOINT_RESID_MOM_12_1": {
        "name": "Zero-Intercept 12-1m Market+Sector Residual Momentum",
        "track": "TRACK_1_RESID_MOM",
        "primary_horizon": 30,
        "definition": (
            "sum(e[t-251..t-21]) / (std*sqrt(231)) from zero-intercept 252d OLS on [Mkt, SecLOO]"
        ),
    },
    "R04_RESID_MOM_PLUS_REV_TIMING": {
        "name": "Slow Residual Mom (12-1m) + 5d Pullback Timing",
        "track": "TRACK_2_TIMING",
        "primary_horizon": 30,
        "definition": "z(R03_NOINT_RESID_MOM_12_1 + 0.25 * H04_ST_REVERSAL_5D)",
    },
    "R05_CS_MOM_12_1_PLUS_REV_TIMING": {
        "name": "Vol-Scaled 12-1m Mom + 5d Pullback Timing",
        "track": "TRACK_2_TIMING",
        "primary_horizon": 30,
        "definition": "z(H01_CS_MOM_12_1 + 0.25 * H04_ST_REVERSAL_5D)",
    },
    "R09_PRIOR_1D_REV_INTRADAY": {
        "name": "Prior-1d Liquidity-Screened Reversal (Intraday Control)",
        "track": "TRACK_3_VENUE",
        "primary_horizon": 5,
        "definition": "-(C[t]/C[t-1]-1) / max(vol_20d, 0.08) gated >= ₹20Cr",
    },
    # Phase 3.7 controls
    "H01_CS_MOM_12_1": {
        "name": "[Ctrl] Phase 3.7 Vol-Scaled 12-1m Momentum",
        "track": "P37_CONTROL",
        "primary_horizon": 20,
        "definition": "Phase 3.7 H01_CS_MOM_12_1",
    },
    "H03_RESID_MOM_CAPM_SEC": {
        "name": "[Ctrl] Phase 3.7 Intercept-OLS Residual (=10d Resid Reversal)",
        "track": "P37_CONTROL",
        "primary_horizon": 20,
        "definition": "Phase 3.7 H03_RESID_MOM_CAPM_SEC",
    },
    "H04_ST_REVERSAL_5D": {
        "name": "[Ctrl] Phase 3.7 5d Liquidity-Screened Reversal",
        "track": "P37_CONTROL",
        "primary_horizon": 5,
        "definition": "Phase 3.7 H04_ST_REVERSAL_5D",
    },
}


def compute_phase38_scores(
    panel: AlignedPanel,
    fc: CausalFeatureCache | None = None,
    p37_scores: dict[str, np.ndarray] | None = None,
) -> dict[str, np.ndarray]:
    """Compute strictly causal ``(T, N)`` scores for all Track 1/2/3 signals & controls."""
    cache = fc or build_feature_cache(panel)
    ctrl_all = p37_scores or compute_all_hypothesis_scores(panel, cache)
    cret = panel.close_ret
    t_len, n_sym = cret.shape
    eye2 = 1e-7 * np.eye(2, dtype=float)
    eye3 = 1e-7 * np.eye(3, dtype=float)

    # 1. R01: 126d zero-intercept OLS on [bench_ret, sector_loo_ret], skip 10d (116 bars)
    r01_raw = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(127, t_len):
        rb = panel.bench_ret[t - 125 : t + 1]
        if np.any(~np.isfinite(rb)):
            continue
        rs = panel.sector_loo_ret[t - 125 : t + 1, :]
        ry = cret[t - 125 : t + 1, :]
        ok = np.all(np.isfinite(ry), axis=0) & np.all(np.isfinite(rs), axis=0)
        if not np.any(ok):
            continue
        idx = np.where(ok)[0]
        k_n = len(idx)
        X = np.empty((k_n, 126, 2), dtype=float)
        X[:, :, 0] = rb[None, :]
        X[:, :, 1] = rs[:, idx].T
        Y = ry[:, idx].T
        XtX = np.einsum("nki,nkj->nij", X, X) + eye2[None, :, :]
        Xty = np.einsum("nki,nk->ni", X, Y)
        betas = np.linalg.solve(XtX, Xty[:, :, None])[:, :, 0]
        res = Y - np.einsum("nki,ni->nk", X, betas)
        core = res[:, :-10]
        sd = np.std(core, axis=1, ddof=1)
        r01_raw[t, idx] = np.sum(core, axis=1) / (sd * math.sqrt(core.shape[1]) + 1e-8)

    # 2. R02: Fit [1, mkt, sec] strictly on prior [t-251..t-126], apply (b_m, b_s) to [t-125..t-10]
    r02_raw = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(253, t_len):
        rb_est = panel.bench_ret[t - 251 : t - 125]  # length 126
        rb_oos = panel.bench_ret[t - 125 : t - 9]  # length 116: [t-125 .. t-10]
        if np.any(~np.isfinite(rb_est)) or np.any(~np.isfinite(rb_oos)):
            continue
        rs_est = panel.sector_loo_ret[t - 251 : t - 125, :]
        ry_est = cret[t - 251 : t - 125, :]
        rs_oos = panel.sector_loo_ret[t - 125 : t - 9, :]
        ry_oos = cret[t - 125 : t - 9, :]
        ok = (
            np.all(np.isfinite(ry_est), axis=0)
            & np.all(np.isfinite(rs_est), axis=0)
            & np.all(np.isfinite(ry_oos), axis=0)
            & np.all(np.isfinite(rs_oos), axis=0)
        )
        if not np.any(ok):
            continue
        idx = np.where(ok)[0]
        k_n = len(idx)
        X_est = np.ones((k_n, 126, 3), dtype=float)
        X_est[:, :, 1] = rb_est[None, :]
        X_est[:, :, 2] = rs_est[:, idx].T
        Y_est = ry_est[:, idx].T
        XtX = np.einsum("nki,nkj->nij", X_est, X_est) + eye3[None, :, :]
        Xty = np.einsum("nki,nk->ni", X_est, Y_est)
        betas_est = np.linalg.solve(XtX, Xty[:, :, None])[:, :, 0]  # (k_n, 3)

        # Evaluate residual drift out-of-sample WITHOUT subtracting sample intercept a_i
        b_mkt = np.clip(betas_est[:, 1], -0.5, 3.0)[:, None]
        b_sec = np.clip(betas_est[:, 2], -1.0, 2.0)[:, None]
        res_oos = ry_oos[:, idx].T - (b_mkt * rb_oos[None, :] + b_sec * rs_oos[:, idx].T)
        sd = np.std(res_oos, axis=1, ddof=1)
        r02_raw[t, idx] = np.sum(res_oos, axis=1) / (sd * math.sqrt(res_oos.shape[1]) + 1e-8)

    # 3. R03: 252d zero-intercept OLS on [bench_ret, sector_loo_ret], skip 21d (231 bars)
    r03_raw = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(253, t_len):
        rb = panel.bench_ret[t - 251 : t + 1]  # length 252
        if np.any(~np.isfinite(rb)):
            continue
        rs = panel.sector_loo_ret[t - 251 : t + 1, :]
        ry = cret[t - 251 : t + 1, :]
        ok = np.all(np.isfinite(ry), axis=0) & np.all(np.isfinite(rs), axis=0)
        if not np.any(ok):
            continue
        idx = np.where(ok)[0]
        k_n = len(idx)
        X = np.empty((k_n, 252, 2), dtype=float)
        X[:, :, 0] = rb[None, :]
        X[:, :, 1] = rs[:, idx].T
        Y = ry[:, idx].T
        XtX = np.einsum("nki,nkj->nij", X, X) + eye2[None, :, :]
        Xty = np.einsum("nki,nk->ni", X, Y)
        betas = np.linalg.solve(XtX, Xty[:, :, None])[:, :, 0]
        res = Y - np.einsum("nki,ni->nk", X, betas)
        core = res[:, :-21]  # length 231
        sd = np.std(core, axis=1, ddof=1)
        r03_raw[t, idx] = np.sum(core, axis=1) / (sd * math.sqrt(core.shape[1]) + 1e-8)

    r01 = cross_sectional_zscore(r01_raw)
    r02 = cross_sectional_zscore(r02_raw)
    r03 = cross_sectional_zscore(r03_raw)

    h01 = ctrl_all["H01_CS_MOM_12_1"]
    h03 = ctrl_all["H03_RESID_MOM_CAPM_SEC"]
    h04 = ctrl_all["H04_ST_REVERSAL_5D"]

    # 4 & 5: Slow 12-1m drift + bounded 5d pullback entry timing
    both_r04 = np.isfinite(r03) & np.isfinite(h04)
    r04 = cross_sectional_zscore(np.where(both_r04, r03 + 0.25 * h04, np.nan))
    both_r05 = np.isfinite(h01) & np.isfinite(h04)
    r05 = cross_sectional_zscore(np.where(both_r05, h01 + 0.25 * h04, np.nan))

    # 6. R09: Prior 1-day reversal for MIS intraday comparison
    ret_1d = cret
    liq_ok = cache.median_rupee_vol_20d >= 2e8
    r09_raw = np.where(liq_ok, -ret_1d / np.maximum(cache.vol_20d, 0.08), np.nan)
    r09_raw[:25, :] = np.nan
    r09 = cross_sectional_zscore(r09_raw)

    return {
        "R01_NOINT_RESID_MOM_6M": r01,
        "R02_OOS_BETA_RESID_MOM_6M": r02,
        "R03_NOINT_RESID_MOM_12_1": r03,
        "R04_RESID_MOM_PLUS_REV_TIMING": r04,
        "R05_CS_MOM_12_1_PLUS_REV_TIMING": r05,
        "R09_PRIOR_1D_REV_INTRADAY": r09,
        "H01_CS_MOM_12_1": h01,
        "H03_RESID_MOM_CAPM_SEC": h03,
        "H04_ST_REVERSAL_5D": h04,
    }


def audit_residual_alignment(
    panel: AlignedPanel,
    fc: CausalFeatureCache,
    scores: dict[str, np.ndarray],
) -> dict[str, dict[str, float]]:
    """Verify mathematically that R01/R02/R03 track medium-term drift, not -ret_10d."""
    targets = {
        "vs_ret_126d": fc.ret_126d,
        "vs_ret_252_21d": fc.ret_252_21d,
        "vs_neg_ret_10d": -fc.ret_10d,
        "vs_neg_ret_5d": -fc.ret_5d,
        "vs_H01_cs_mom_12_1": scores["H01_CS_MOM_12_1"],
    }
    mask = panel.split_masks["TRAIN"] | panel.split_masks["VALIDATION"]
    idx = np.where(mask)[0][::5]
    out: dict[str, dict[str, float]] = {}
    for hid in (
        "H03_RESID_MOM_CAPM_SEC",
        "R01_NOINT_RESID_MOM_6M",
        "R02_OOS_BETA_RESID_MOM_6M",
        "R03_NOINT_RESID_MOM_12_1",
        "R04_RESID_MOM_PLUS_REV_TIMING",
    ):
        row_map: dict[str, float] = {}
        sc = scores[hid][idx]
        for tname, tmat in targets.items():
            corrs = batch_spearman_rows(sc, tmat[idx], min_valid=15)
            fin = corrs[np.isfinite(corrs)]
            row_map[tname] = round(float(np.mean(fin)), 4) if len(fin) else 0.0
        out[hid] = row_map
    return out


def _cap_inverse_vol_weights(vols: np.ndarray, *, floor_v: float = 0.12) -> np.ndarray:
    """Compute inverse-volatility weights capped at ``[0.03, 0.12]`` where feasible."""
    n = len(vols)
    if n == 0:
        return np.empty(0, dtype=float)
    raw = np.array(
        [1.0 / max(float(v) if math.isfinite(float(v)) else 0.25, floor_v) for v in vols]
    )
    w = raw / max(1e-12, float(np.sum(raw)))
    lo = min(0.03, 0.80 / n)
    hi = max(0.12, 1.50 / n)
    for _ in range(10):
        w = np.clip(w, lo, hi)
        s = float(np.sum(w))
        if abs(s - 1.0) <= 1e-9:
            break
        free = (w > lo + 1e-9) & (w < hi - 1e-9)
        if not np.any(free):
            w = w / s
            break
        locked = float(np.sum(w[~free]))
        target_free = max(0.0, 1.0 - locked)
        cur_free = float(np.sum(w[free]))
        if cur_free > 1e-12:
            w[free] = w[free] * (target_free / cur_free)
    return w / max(1e-12, float(np.sum(w)))


def _gold_forward_returns(
    dataset: FrozenResearchDataset | None,
    panel: AlignedPanel,
    horizon: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute strictly split-masked next-open forward returns and entry opens for GOLDBEES.NS."""
    t_len = len(panel.dates)
    if dataset is not None and dataset.safe_haven_candles:
        cal = [d.date() for d in panel.dates]
        g_open, _, _, g_close, _, _ = _align_series_to_calendar(dataset.safe_haven_candles, cal)
        g_open = np.where((g_open > 0) & np.isfinite(g_open), g_open, g_close)
    else:
        g_open = panel.gold_close

    last_train_idx = -1
    for idx, d in enumerate(panel.dates):
        if d <= TRAIN_END_UTC:
            last_train_idx = idx

    g_fwd = np.full(t_len, np.nan, dtype=float)
    for t in range(0, t_len - horizon - 1):
        if last_train_idx >= 0 and t <= last_train_idx and (t + 1 + horizon) > last_train_idx:
            continue
        p0, p1 = float(g_open[t + 1]), float(g_open[t + 1 + horizon])
        if math.isfinite(p0) and math.isfinite(p1) and p0 > 0 and p1 > 0:
            g_fwd[t] = p1 / p0 - 1.0
    return g_fwd, g_open


def simulate_refined_cnc_portfolio(
    scores: np.ndarray,
    panel: AlignedPanel,
    fc: CausalFeatureCache,
    *,
    mode: str,
    split_name: str,
    split_mask: np.ndarray,
    horizon: int,
    dataset: FrozenResearchDataset | None = None,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
    keep_band_frac: float = 0.40,
    offset: int = 0,
) -> dict[str, Any]:
    """Simulate turnover-regulated CNC overlays with exact incremental weight-delta costs.

    Modes:
    - ``raw_eqw``: Standard top 20% equal-weight (baseline replication).
    - ``band_hysteresis``: Retain held names in top ``keep_band_frac`` (40%); fill exits
      from top-ranked non-held names up to target slot count.
    - ``band_inv_vol``: ``band_hysteresis`` holdings weighted by causal 63d inverse vol
      capped at ``[3%, 12%]``.
    - ``band_inv_vol_breadth_gold``: ``band_inv_vol`` equity sleeve scaled to 50% + 50%
      ``GOLDBEES.NS`` during breadth deterioration (``breadth<45%`` or ``d_breadth<-8%``)
      or ``HIGH_VOL_STRESS``, charging full CNC fees on equity<->gold allocation shifts.
    """
    valid_modes = {"raw_eqw", "band_hysteresis", "band_inv_vol", "band_inv_vol_breadth_gold"}
    if mode not in valid_modes:
        raise ValueError(f"Unsupported refinement mode {mode!r}; expected one of {valid_modes}")

    fwd_raw = panel.fwd_ret[horizon]
    g_fwd, g_open = _gold_forward_returns(dataset, panel, horizon)
    cost_model = CostModel.upstox_delivery()

    valid_t = [
        t
        for t in range(len(panel.dates))
        if bool(split_mask[t])
        and int(np.sum(np.isfinite(scores[t]) & np.isfinite(fwd_raw[t]))) >= 20
    ]
    rebal_idx = valid_t[offset::horizon]

    prev_weights: dict[int, float] = {}
    prev_gold_w = 0.0
    gross_rets: list[float] = []
    net_rets: list[float] = []
    eqw_rets: list[float] = []
    nif_rets: list[float] = []
    mn_nets: list[float] = []
    turnovers: list[float] = []
    cost_drags: list[float] = []
    gold_active_count = 0

    n_reb = len(rebal_idx)
    for k, t in enumerate(rebal_idx):
        sc = scores[t]
        fr = fwd_raw[t]
        ok = np.where(np.isfinite(sc) & np.isfinite(fr))[0]
        if len(ok) < 20:
            continue
        ok_set = set(ok.tolist())
        k_q = max(3, math.ceil(0.20 * len(ok)))
        ordered = sorted(ok.tolist(), key=lambda j: (-float(sc[j]), panel.symbols[j]))

        if mode == "raw_eqw" or k == 0:
            selected = ordered[:k_q]
        else:
            band_cutoff = max(k_q, math.ceil(keep_band_frac * len(ok)))
            band_set = set(ordered[:band_cutoff])
            kept = [j for j in ordered if (j in prev_weights and j in ok_set and j in band_set)]
            needed = max(0, k_q - len(kept))
            additions = [j for j in ordered if j not in kept][:needed]
            selected = kept + additions

        # Determine equity sleeve normalized weights
        if mode in {"band_inv_vol", "band_inv_vol_breadth_gold"}:
            vols = np.asarray([fc.vol_63d[t, j] for j in selected], dtype=float)
            eq_sleeve_w = _cap_inverse_vol_weights(vols)
        else:
            eq_sleeve_w = np.full(len(selected), 1.0 / max(1, len(selected)), dtype=float)

        # Breadth/Stress -> 50% GOLDBEES defensive shift
        gold_w = 0.0
        if mode == "band_inv_vol_breadth_gold":
            db20 = float(fc.d_breadth_20d[t]) if math.isfinite(float(fc.d_breadth_20d[t])) else 0.0
            br50 = float(panel.breadth_above_sma50[t])
            g_ret_t = float(g_fwd[t])
            if (
                br50 < 0.45 or db20 < -0.08 or panel.regimes[t] == "HIGH_VOL_STRESS"
            ) and math.isfinite(g_ret_t):
                gold_w = 0.50
                gold_active_count += 1

        eq_scale = 1.0 - gold_w
        new_weights = {j: float(eq_scale * eq_sleeve_w[idx]) for idx, j in enumerate(selected)}

        # Compute exact incremental one-way turnover & traded CNC cost
        all_syms = set(prev_weights.keys()) | set(new_weights.keys())
        pos_delta_sum = 0.0
        neg_delta_sum = 0.0
        cost_frac = 0.0
        tot_cap = slot_notional_inr * max(1, k_q)

        for j in all_syms:
            w_old = prev_weights.get(j, 0.0)
            w_new = new_weights.get(j, 0.0)
            dw = w_new - w_old
            if abs(dw) <= 1e-8:
                continue
            px = float(panel.open[t + 1, j])
            if dw > 0:
                pos_delta_sum += dw
                cost_frac += dw * _leg_cost_frac(
                    px,
                    is_buy=True,
                    slot_notional_inr=max(slot_notional_inr, dw * tot_cap),
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                )
            else:
                neg_delta_sum += -dw
                cost_frac += (-dw) * _leg_cost_frac(
                    px,
                    is_buy=False,
                    slot_notional_inr=max(slot_notional_inr, (-dw) * tot_cap),
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                )

        # Gold ETF shift costs
        dg = gold_w - prev_gold_w
        if abs(dg) > 1e-8:
            g_px = float(g_open[t + 1])
            g_leg_inr = abs(dg) * tot_cap
            if dg > 0:
                pos_delta_sum += dg
                cost_frac += dg * _leg_cost_frac(
                    g_px,
                    is_buy=True,
                    slot_notional_inr=max(slot_notional_inr, g_leg_inr),
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                )
            else:
                neg_delta_sum += -dg
                cost_frac += (-dg) * _leg_cost_frac(
                    g_px,
                    is_buy=False,
                    slot_notional_inr=max(slot_notional_inr, g_leg_inr),
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                )

        one_way_to = 1.0 if k == 0 else 0.5 * (pos_delta_sum + neg_delta_sum)
        turnovers.append(one_way_to)

        # Final terminal liquidation cost on remaining holdings
        if k == n_reb - 1:
            for j, w_end in new_weights.items():
                px_exit = float(panel.open[t + 1 + horizon, j])
                cost_frac += w_end * _leg_cost_frac(
                    px_exit,
                    is_buy=False,
                    slot_notional_inr=max(slot_notional_inr, w_end * tot_cap),
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                )
            if gold_w > 1e-8:
                g_exit = float(g_open[t + 1 + horizon])
                cost_frac += gold_w * _leg_cost_frac(
                    g_exit,
                    is_buy=False,
                    slot_notional_inr=max(slot_notional_inr, gold_w * tot_cap),
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                )

        g_ret = sum(w * float(fr[j]) for j, w in new_weights.items())
        if gold_w > 1e-8 and math.isfinite(float(g_fwd[t])):
            g_ret += gold_w * float(g_fwd[t])
        n_ret = g_ret - cost_frac

        eqw = float(np.mean(fr[ok]))
        b_ret = float(panel.fwd_bench_ret[horizon][t])
        port_beta = sum(w * float(panel.beta_126[t, j]) for j, w in new_weights.items())

        gross_rets.append(g_ret)
        net_rets.append(n_ret)
        eqw_rets.append(eqw)
        nif_rets.append(b_ret)
        cost_drags.append(cost_frac)
        mn_nets.append(n_ret - port_beta * b_ret)
        prev_weights = new_weights
        prev_gold_w = gold_w

    g_arr = np.asarray(gross_rets, dtype=float)
    n_arr = np.asarray(net_rets, dtype=float)
    eqw_arr = np.asarray(eqw_rets, dtype=float)
    nif_arr = np.asarray(nif_rets, dtype=float)
    mn_arr = np.asarray(mn_nets, dtype=float)
    n_cnt = len(n_arr)
    ppy = 252.0 / max(1, horizon)
    ann_years = max(1e-6, n_cnt / ppy)

    g_tot = float((np.prod(1.0 + g_arr) - 1.0) * 100.0) if n_cnt else 0.0
    n_tot = float((np.prod(1.0 + n_arr) - 1.0) * 100.0) if n_cnt else 0.0
    eqw_tot = float((np.prod(1.0 + eqw_arr) - 1.0) * 100.0) if n_cnt else 0.0
    nif_tot = float((np.prod(1.0 + nif_arr) - 1.0) * 100.0) if n_cnt else 0.0
    n_cagr = (
        float((max(float(np.prod(1.0 + n_arr)), 1e-6) ** (1.0 / ann_years) - 1.0) * 100.0)
        if n_cnt
        else 0.0
    )

    n_sd = float(np.std(n_arr, ddof=1)) if n_cnt >= 3 else 0.0
    sharpe = float((np.mean(n_arr) / n_sd) * math.sqrt(ppy)) if n_sd > 1e-12 else None
    neg_n = n_arr[n_arr < 0]
    down_sd = float(np.sqrt(np.mean(neg_n**2))) if len(neg_n) >= 2 else 0.0
    sortino = float((np.mean(n_arr) / down_sd) * math.sqrt(ppy)) if down_sd > 1e-12 else None

    ex_arr = (n_arr - eqw_arr) * 100.0
    ci_lo, ci_hi = block_bootstrap_ci(ex_arr, block_len=3, n_boot=600, seed=111 + horizon)
    ex_t, _ = newey_west_tstat(ex_arr, max_lag=1)
    mn_t, _ = newey_west_tstat(mn_arr, max_lag=1)

    avg_to = float(np.mean(turnovers)) * 100.0 if turnovers else 0.0
    avg_c = float(np.mean(cost_drags)) if cost_drags else 0.0

    # Calendar offset stability only when caller requests canonical offset 0
    cal_offsets: dict[str, float] = {}
    if offset == 0:
        for alt_off in range(min(horizon, 5)):
            if alt_off == 0:
                cal_offsets["offset_0"] = round(n_tot, 4)
                continue
            alt_res = simulate_refined_cnc_portfolio(
                scores,
                panel,
                fc,
                mode=mode,
                split_name=split_name,
                split_mask=split_mask,
                horizon=horizon,
                dataset=dataset,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
                keep_band_frac=keep_band_frac,
                offset=alt_off,
            )
            cal_offsets[f"offset_{alt_off}"] = round(float(alt_res["net_total_return_pct"]), 4)

    return sanitize_dict(
        {
            "mode": mode,
            "split_name": split_name,
            "horizon_days": horizon,
            "slot_notional_inr": slot_notional_inr,
            "n_rebalances": n_cnt,
            "avg_turnover_pct": avg_to,
            "annualized_turnover_pct": avg_to * ppy,
            "cost_drag_annual_pct": avg_c * ppy * 100.0,
            "cost_per_rebal_bps": avg_c * 10_000.0,
            "gross_total_return_pct": g_tot,
            "net_total_return_pct": n_tot,
            "net_cagr_pct": n_cagr,
            "univ_eqw_total_return_pct": eqw_tot,
            "nifty_total_return_pct": nif_tot,
            "net_excess_vs_eqw_pct": n_tot - eqw_tot,
            "net_excess_vs_nifty_pct": n_tot - nif_tot,
            "net_sharpe": sharpe,
            "net_sortino": sortino,
            "net_max_drawdown_pct": _max_drawdown_pct(n_arr),
            "net_profit_factor": _compute_profit_factor(n_arr),
            "win_rate_pct": float(np.mean(n_arr > 0) * 100.0) if n_cnt else 0.0,
            "excess_per_rebal_mean_pct": float(np.mean(ex_arr)) if n_cnt else None,
            "excess_ci_low_pct": ci_lo,
            "excess_ci_high_pct": ci_hi,
            "excess_nw_tstat": ex_t,
            "mkt_neutral_net_mean_pct": float(np.mean(mn_arr) * 100.0) if n_cnt else None,
            "mkt_neutral_nw_tstat": mn_t,
            "gold_active_rebalances": gold_active_count,
            "calendar_offset_net_returns": cal_offsets,
        }
    )


def _fo_futures_round_trip_bps(
    *, notional_inr: float = 600_000.0, slippage_bps: float = 5.0
) -> float:
    """NSE Equity Futures estimated round-trip friction in bps (₹20 flat brok + 0.02% sell STT)."""
    turnover = notional_inr
    buy_fee = min(20.0, 0.0005 * turnover) + 0.0000173 * turnover + 0.000001 * turnover
    buy_gst = 0.18 * buy_fee
    buy_stamp = 0.00002 * turnover
    sell_fee = min(20.0, 0.0005 * turnover) + 0.0000173 * turnover + 0.000001 * turnover
    sell_gst = 0.18 * sell_fee
    sell_stt = 0.0002 * turnover  # post-2024 NSE futures STT 0.02%
    total_fee = buy_fee + buy_gst + buy_stamp + sell_fee + sell_gst + sell_stt
    slip_inr = (slippage_bps / 10_000.0) * 2.0 * turnover
    return float((total_fee + slip_inr) / turnover * 10_000.0)


def _simulate_fixed_bps_sweep(
    scores: np.ndarray,
    panel: AlignedPanel,
    split_mask: np.ndarray,
    horizon: int,
    bps_grid: tuple[float, ...] = (0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 65.0),
) -> dict[str, Any]:
    """Evaluate exact Q5 and L/S net returns across synthetic round-trip cost levels (bps)."""
    fwd_raw = panel.fwd_ret[horizon]
    valid_t = [
        t
        for t in range(len(panel.dates))
        if bool(split_mask[t])
        and int(np.sum(np.isfinite(scores[t]) & np.isfinite(fwd_raw[t]))) >= 20
    ]
    rebal = valid_t[0::horizon]

    prev_held: set[int] = set()
    q5_g: list[float] = []
    q1_g: list[float] = []
    eqw_r: list[float] = []
    turnovers: list[float] = []

    for k, t in enumerate(rebal):
        sc = scores[t]
        fr = fwd_raw[t]
        ok = np.where(np.isfinite(sc) & np.isfinite(fr))[0]
        if len(ok) < 20:
            continue
        k_q = max(3, math.ceil(0.20 * len(ok)))
        ordered = sorted(ok.tolist(), key=lambda j: (-float(sc[j]), panel.symbols[j]))
        top_idx = ordered[:k_q]
        bot_idx = ordered[-k_q:]
        top_set = set(top_idx)
        to = (
            1.0
            if k == 0
            else (len(prev_held - top_set) + len(top_set - prev_held)) / (2.0 * len(top_set))
        )
        turnovers.append(to)
        q5_g.append(float(np.mean(fr[top_idx])))
        q1_g.append(float(np.mean(fr[bot_idx])))
        eqw_r.append(float(np.mean(fr[ok])))
        prev_held = top_set

    g_arr = np.asarray(q5_g, dtype=float)
    q1_arr = np.asarray(q1_g, dtype=float)
    e_arr = np.asarray(eqw_r, dtype=float)
    to_arr = np.asarray(turnovers, dtype=float)
    avg_to = float(np.mean(to_arr)) if len(to_arr) else 0.0
    ppy = 252.0 / max(1, horizon)

    eqw_tot = float((np.prod(1.0 + e_arr) - 1.0) * 100.0) if len(e_arr) else 0.0
    gross_ex_per_rebal_bps = float(np.mean(g_arr - e_arr) * 10_000.0) if len(g_arr) else 0.0
    ls_gross_bps = float(np.mean(g_arr - q1_arr) * 10_000.0) if len(g_arr) else 0.0

    # Break-even round-trip bps solving mean(n_arr - e_arr) = 0 and mean(ls_net) = 0
    be_q5_bps = (gross_ex_per_rebal_bps / avg_to) if avg_to > 1e-6 else None
    be_ls_bps = (ls_gross_bps / (2.0 * avg_to)) if avg_to > 1e-6 else None

    sweep_rows: list[dict[str, float]] = []
    for rt_bps in bps_grid:
        rt_frac = rt_bps / 10_000.0
        q5_net = g_arr - to_arr * rt_frac
        ls_net = (g_arr - q1_arr) - 2.0 * to_arr * rt_frac
        q5_tot = float((np.prod(1.0 + q5_net) - 1.0) * 100.0) if len(q5_net) else 0.0
        sweep_rows.append(
            {
                "round_trip_bps": rt_bps,
                "cost_drag_annual_pct": round(avg_to * rt_frac * ppy * 100.0, 2),
                "q5_net_total_pct": round(q5_tot, 2),
                "q5_net_excess_vs_eqw_pct": round(q5_tot - eqw_tot, 2),
                "ls_net_mean_period_bps": round(float(np.mean(ls_net) * 10_000.0), 2),
                "ls_net_annual_pct": round(float(np.mean(ls_net) * ppy * 100.0), 2),
            }
        )

    return sanitize_dict(
        {
            "n_rebalances": len(g_arr),
            "avg_turnover_pct": avg_to * 100.0,
            "gross_q5_excess_per_rebal_bps": gross_ex_per_rebal_bps,
            "gross_ls_per_rebal_bps": ls_gross_bps,
            "breakeven_q5_vs_eqw_rt_bps": be_q5_bps,
            "breakeven_ls_rt_bps": be_ls_bps,
            "eqw_total_pct": eqw_tot,
            "sweep": sweep_rows,
        }
    )


def _evaluate_mis_1d_intraday(
    scores_map: dict[str, np.ndarray],
    panel: AlignedPanel,
    *,
    slot_notional_inr: float = 50_000.0,
) -> dict[str, Any]:
    """Evaluate strictly SEBI-compliant 1-day intraday MIS (entry O[t+1] -> exit C[t+1])."""
    t_len, n_sym = panel.close.shape
    last_train_idx = max((i for i, d in enumerate(panel.dates) if d <= TRAIN_END_UTC), default=-1)

    # Next-session intraday return O[t+1] -> C[t+1]; mask split boundary t == last_train_idx
    intra_fwd = np.full((t_len, n_sym), np.nan, dtype=float)
    intra_eqw = np.full(t_len, np.nan, dtype=float)
    for t in range(0, t_len - 1):
        if last_train_idx >= 0 and t == last_train_idx:
            continue
        o_nxt = panel.open[t + 1]
        c_nxt = panel.close[t + 1]
        ok = (o_nxt > 0) & (c_nxt > 0) & np.isfinite(o_nxt) & np.isfinite(c_nxt)
        if int(np.sum(ok)) >= 20:
            intra_fwd[t, ok] = c_nxt[ok] / o_nxt[ok] - 1.0
            intra_eqw[t] = float(np.mean(intra_fwd[t, ok]))

    mis_model = CostModel.upstox_intraday()
    # Representative 1-day intraday round-trip fee on ₹50k slot (all non-DP intraday charges)
    sample_buy = mis_model.charges(
        price=1000.0, quantity=max(1, int(slot_notional_inr // 1000.0)), is_buy=True
    )
    sample_sell = mis_model.charges(
        price=1000.0, quantity=max(1, int(slot_notional_inr // 1000.0)), is_buy=False
    )
    rep_stat_bps = ((sample_buy + sample_sell) / slot_notional_inr) * 10_000.0

    results: dict[str, Any] = {
        "venue": "MIS_INTRADAY_1D_OPEN_TO_CLOSE",
        "compliance_note": (
            "SEBI-compliant intraday equity MIS: entry at next-day open O[t+1], mandatory same-day "
            "close exit C[t+1]; L/S intraday shorting permitted."
        ),
        "slot_notional_inr": slot_notional_inr,
        "statutory_plus_brok_bps": round(rep_stat_bps, 2),
        "factors": {},
    }

    for hid in ("H04_ST_REVERSAL_5D", "H03_RESID_MOM_CAPM_SEC", "R09_PRIOR_1D_REV_INTRADAY"):
        sc = scores_map[hid]
        daily_ic = batch_spearman_rows(sc, intra_fwd, min_valid=20)
        per_split: dict[str, Any] = {}
        for sp_name in ("TRAIN", "VALIDATION"):
            mask = panel.split_masks[sp_name]
            idx_list = [
                t
                for t in range(t_len - 1)
                if bool(mask[t])
                and math.isfinite(float(daily_ic[t]))
                and math.isfinite(float(intra_eqw[t]))
            ]
            if len(idx_list) < 20:
                continue
            ic_s = daily_ic[idx_list]
            nw_t, p_val = newey_west_tstat(ic_s, max_lag=5)
            q5_g: list[float] = []
            q1_g: list[float] = []
            eqw_s: list[float] = []
            stat_cost_frac_list: list[float] = []
            for t in idx_list:
                row_s = sc[t]
                row_r = intra_fwd[t]
                ok = np.where(np.isfinite(row_s) & np.isfinite(row_r))[0]
                k_q = max(3, math.ceil(0.20 * len(ok)))
                ordered = sorted(ok.tolist(), key=lambda j: (-float(row_s[j]), panel.symbols[j]))
                top_i, bot_i = ordered[:k_q], ordered[-k_q:]
                q5_g.append(float(np.mean(row_r[top_i])))
                q1_g.append(float(np.mean(row_r[bot_i])))
                eqw_s.append(float(np.mean(row_r[ok])))
                day_c = 0.0
                for j in top_i:
                    px_o = float(panel.open[t + 1, j])
                    px_c = float(panel.close[t + 1, j])
                    day_c += (
                        _leg_cost_frac(
                            px_o,
                            is_buy=True,
                            slot_notional_inr=slot_notional_inr,
                            cost_model=mis_model,
                            slippage_bps=0.0,
                        )
                        + _leg_cost_frac(
                            px_c,
                            is_buy=False,
                            slot_notional_inr=slot_notional_inr,
                            cost_model=mis_model,
                            slippage_bps=0.0,
                        )
                    ) / len(top_i)
                stat_cost_frac_list.append(day_c)

            g_arr = np.asarray(q5_g, dtype=float)
            ls_arr = g_arr - np.asarray(q1_g, dtype=float)
            e_arr = np.asarray(eqw_s, dtype=float)
            stat_c = np.asarray(stat_cost_frac_list, dtype=float)
            # Every-day square-off turnover = 100% round-trip
            net_5bps = g_arr - (stat_c + 0.0010)
            net_2bps = g_arr - (stat_c + 0.0004)
            ls_net_5bps = ls_arr - 2.0 * (stat_c + 0.0010)
            ls_net_2bps = ls_arr - 2.0 * (stat_c + 0.0004)
            ls_t, _ = newey_west_tstat(ls_arr, max_lag=3)

            per_split[sp_name] = {
                "n_sessions": len(idx_list),
                "mean_daily_ic": float(np.mean(ic_s)),
                "newey_west_tstat": nw_t,
                "p_value": p_val,
                "q5_gross_mean_bps": float(np.mean(g_arr) * 10_000.0),
                "eqw_intraday_mean_bps": float(np.mean(e_arr) * 10_000.0),
                "q5_gross_excess_bps": float(np.mean(g_arr - e_arr) * 10_000.0),
                "q5_net_5bps_slip_total_pct": float((np.prod(1.0 + net_5bps) - 1.0) * 100.0),
                "q5_net_2bps_slip_total_pct": float((np.prod(1.0 + net_2bps) - 1.0) * 100.0),
                "ls_gross_mean_bps": float(np.mean(ls_arr) * 10_000.0),
                "ls_gross_tstat": ls_t,
                "ls_net_5bps_slip_mean_bps": float(np.mean(ls_net_5bps) * 10_000.0),
                "ls_net_2bps_slip_mean_bps": float(np.mean(ls_net_2bps) * 10_000.0),
                "ls_net_2bps_total_pct": float((np.prod(1.0 + ls_net_2bps) - 1.0) * 100.0),
            }
        results["factors"][hid] = per_split
    return sanitize_dict(results)


def evaluate_venue_economics(
    scores_map: dict[str, np.ndarray],
    panel: AlignedPanel,
) -> dict[str, Any]:
    """Run Track 3 break-even sweeps + 4-venue SEBI comparison."""
    # Exact round-trip bps for CNC ₹25k, CNC ₹100k statutory floor, and NSE F&O
    cnc25_buy = _leg_cost_frac(
        1000.0,
        is_buy=True,
        slot_notional_inr=25_000.0,
        cost_model=CostModel.upstox_delivery(),
        slippage_bps=5.0,
    )
    cnc25_sell = _leg_cost_frac(
        1000.0,
        is_buy=False,
        slot_notional_inr=25_000.0,
        cost_model=CostModel.upstox_delivery(),
        slippage_bps=5.0,
    )
    cnc25_bps = (cnc25_buy + cnc25_sell) * 10_000.0

    # Zero-brokerage ₹100k statutory floor + ₹20+GST DP + 5 bps/side slippage
    cnc_floor_model = CostModel(
        brokerage_flat=0.0,
        brokerage_pct=0.0,
        stt_pct_buy=0.001,
        stt_pct_sell=0.001,
        exchange_txn_pct=0.0000297,
        sebi_pct=0.000001,
        ipft_pct=0.000001,
        stamp_duty_pct_buy=0.00015,
        gst_pct=0.18,
        dp_charge_sell=20.0,
        schedule_name="nse_cnc_statutory_floor_100k",
    )
    cnc100_bps = (
        _leg_cost_frac(
            1000.0,
            is_buy=True,
            slot_notional_inr=100_000.0,
            cost_model=cnc_floor_model,
            slippage_bps=5.0,
        )
        + _leg_cost_frac(
            1000.0,
            is_buy=False,
            slot_notional_inr=100_000.0,
            cost_model=cnc_floor_model,
            slippage_bps=5.0,
        )
    ) * 10_000.0

    fo_bps = _fo_futures_round_trip_bps(notional_inr=600_000.0, slippage_bps=5.0)

    all_mask = panel.split_masks["TRAIN"] | panel.split_masks["VALIDATION"]
    split_lookup = {
        "TRAIN": panel.split_masks["TRAIN"],
        "VALIDATION": panel.split_masks["VALIDATION"],
        "ALL_RESEARCH": all_mask,
    }
    breakeven: dict[str, Any] = {}
    for hid, horizon in (
        ("H04_ST_REVERSAL_5D", 5),
        ("H04_ST_REVERSAL_5D", 10),
        ("H03_RESID_MOM_CAPM_SEC", 5),
        ("H03_RESID_MOM_CAPM_SEC", 10),
        ("H03_RESID_MOM_CAPM_SEC", 20),
    ):
        key = f"{hid}_h{horizon}"
        breakeven[key] = {
            sp: _simulate_fixed_bps_sweep(scores_map[hid], panel, sp_m, horizon)
            for sp, sp_m in split_lookup.items()
        }

    mis_1d = _evaluate_mis_1d_intraday(scores_map, panel, slot_notional_inr=50_000.0)

    venue_table = [
        {
            "venue": "CNC_DELIVERY_25K",
            "sebi_compliance": "Equity Delivery Long-Only (T+1 onward)",
            "round_trip_bps_est": round(cnc25_bps, 2),
            "notes": "0.1% STT buy+sell + ₹20 flat brok + ₹23.60 DP/sell + stamp + 10bps slip",
        },
        {
            "venue": "CNC_STATUTORY_FLOOR_100K",
            "sebi_compliance": "Zero-Brokerage Equity Delivery Long-Only (₹100k/slot)",
            "round_trip_bps_est": round(cnc100_bps, 2),
            "notes": "Irreducible 0.20% round-trip STT + 0.015% stamp + DP + 10bps slip (~34 bps)",
        },
        {
            "venue": "MIS_INTRADAY_1D_50K",
            "sebi_compliance": "Intraday MIS Same-Day Exit ONLY (L/S & Long permitted)",
            "round_trip_bps_est": round(float(mis_1d["statutory_plus_brok_bps"]) + 10.0, 2),
            "notes": (
                "0.025% sell-only STT + ₹20/leg cap + 0 DP + 10bps slip (requires 1d O->C alpha)"
            ),
        },
        {
            "venue": "NSE_FO_FUTURES_600K",
            "sebi_compliance": "NSE Equity Futures Multi-Day L/S (Margin ~₹5-10L/lot WARNING)",
            "round_trip_bps_est": round(fo_bps, 2),
            "notes": "0.02% sell-only STT + 0 DP + 10bps slip; exceeds current ₹1L sandbox capital",
        },
    ]

    return sanitize_dict(
        {
            "venue_cost_schedule": venue_table,
            "breakeven_analysis": breakeven,
            "mis_intraday_1d": mis_1d,
            "capital_gap_warning": (
                "Current paper/sandbox portfolio equity is ₹100,000. Single-Stock NSE Futures "
                "require ~₹500,000-₹1,000,000 minimum contract value and ₹125,000-₹250,000 span "
                "margin per lot — making multi-stock F&O infeasible without capital expansion."
            ),
        }
    )


def _classify_refined(
    *,
    train_hm: HorizonMetrics,
    val_hm: HorizonMetrics,
    val_early_hm: HorizonMetrics,
    val_late_hm: HorizonMetrics,
    best_val_net_ex_eqw: float,
    val_raw_ex_eqw: float,
    val_sharpe: float | None,
) -> tuple[ResearchStatus, str]:
    t_ic = train_hm.mean_non_overlap_ic or 0.0
    v_ic = val_hm.mean_non_overlap_ic or 0.0
    ve_ic = val_early_hm.mean_non_overlap_ic or 0.0
    vl_ic = val_late_hm.mean_non_overlap_ic or 0.0
    t_t = train_hm.newey_west_tstat or 0.0
    v_t = val_hm.newey_west_tstat or 0.0
    q_t = train_hm.bh_q_value if train_hm.bh_q_value is not None else 1.0
    q_v = val_hm.bh_q_value if val_hm.bh_q_value is not None else 1.0
    sec_v = val_hm.sector_neutral_ic if val_hm.sector_neutral_ic is not None else v_ic

    if train_hm.n_non_overlap < 8 or val_hm.n_non_overlap < 6:
        return ResearchStatus.REQUIRES_MORE_DATA, "Insufficient non-overlapping steps."

    if t_ic <= 0.005 and v_ic <= 0.005:
        return (
            ResearchStatus.REJECTED,
            f"No predictive rank IC in TRAIN ({t_ic:+.4f}) or VALIDATION ({v_ic:+.4f}).",
        )

    if v_ic < 0.0 and best_val_net_ex_eqw < -1.0:
        return (
            ResearchStatus.REJECTED,
            f"Negative out-of-sample VAL IC ({v_ic:+.4f}, t={v_t:+.2f}) and negative best CNC "
            f"excess ({best_val_net_ex_eqw:+.2f}%).",
        )

    promising = (
        t_ic > 0.015
        and v_ic > 0.015
        and (ve_ic > 0.0 or vl_ic > 0.0)
        and sec_v > 0.005
        and (q_t <= 0.15 or q_v <= 0.15 or (t_t >= 1.50 and v_t >= 1.50))
        and best_val_net_ex_eqw > 0.0
    )
    if promising:
        return (
            ResearchStatus.PROMISING,
            f"Positive reproducible IC in TRAIN ({t_ic:+.4f}, t={t_t:+.2f}, q={q_t:.3f}) & "
            f"VALIDATION ({v_ic:+.4f}, t={v_t:+.2f}, q={q_v:.3f}, SecNeut={sec_v:+.4f}) "
            f"with positive net CNC excess after costs "
            f"({best_val_net_ex_eqw:+.2f}%, raw {val_raw_ex_eqw:+.2f}%).",
        )

    return (
        ResearchStatus.INCONCLUSIVE,
        f"TRAIN IC={t_ic:+.4f} (t={t_t:+.2f}, q={q_t:.3f}), VAL IC={v_ic:+.4f} "
        f"(t={v_t:+.2f}, q={q_v:.3f}, VAL_E={ve_ic:+.4f}, VAL_L={vl_ic:+.4f}, SecN={sec_v:+.4f}), "
        f"VAL raw ExEQW={val_raw_ex_eqw:+.2f}%, best overlay ExEQW={best_val_net_ex_eqw:+.2f}%, "
        f"Sharpe={val_sharpe if val_sharpe is not None else 0.0:.2f}.",
    )


def run_phase3_8_refinement(
    *,
    dataset_path: Path = DEFAULT_DATASET_PATH,
    output_path: Path = DEFAULT_REFINEMENT_REPORT_PATH,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
    dataset: FrozenResearchDataset | None = None,
) -> dict[str, Any]:
    """Execute Phase 3.8 Alpha Refinement & Execution-Venue Study strictly <= 2025-06-30."""
    ds = dataset if dataset is not None else load_research_dataset(dataset_path)
    panel = build_aligned_panel(ds)
    fc = build_feature_cache(panel)
    p37 = compute_all_hypothesis_scores(panel, fc)
    scores = compute_phase38_scores(panel, fc, p37)

    # 1. Verify mathematical intercept fix on R01/R02/R03 vs H03
    alignment_audit = audit_residual_alignment(panel, fc, scores)

    eval_splits: dict[str, np.ndarray] = {
        "TRAIN": panel.split_masks["TRAIN"],
        "VALIDATION": panel.split_masks["VALIDATION"],
        "VAL_EARLY": panel.split_masks["VAL_EARLY"],
        "VAL_LATE": panel.split_masks["VAL_LATE"],
        "ALL_RESEARCH": panel.split_masks["TRAIN"] | panel.split_masks["VALIDATION"],
    }

    # 2. Predictive IC evaluation across all 4 horizons + BH-FDR across the 9 signals
    raw_hm: dict[str, dict[str, dict[int, HorizonMetrics]]] = {
        hid: {sp: {} for sp in eval_splits} for hid in scores
    }
    for hid, sc in scores.items():
        for h in HORIZONS:
            pre = precompute_daily_ics(sc, panel, h)
            for sp_name, sp_mask in eval_splits.items():
                raw_hm[hid][sp_name][h] = evaluate_factor_ic(
                    sc, panel, sp_name, sp_mask, h, precomputed_ics=pre
                )

    for sp_name in eval_splits:
        p_map: dict[str, float] = {}
        for hid, meta in REFINEMENT_FACTOR_META.items():
            hm = raw_hm[hid][sp_name][int(meta["primary_horizon"])]
            if hm.p_value_two_sided is not None:
                p_map[hid] = hm.p_value_two_sided
        bh_q = benjamini_hochberg_fdr(p_map)
        holm_p = holm_bonferroni(p_map)
        for hid in p_map:
            hm = raw_hm[hid][sp_name][int(REFINEMENT_FACTOR_META[hid]["primary_horizon"])]
            hm.bh_q_value = bh_q.get(hid)
            hm.holm_p_value = holm_p.get(hid)

    # 3. Track 2 CNC Overlay Simulations across core candidates (H=20d & H=30d)
    overlay_targets = (
        "R01_NOINT_RESID_MOM_6M",
        "R02_OOS_BETA_RESID_MOM_6M",
        "R03_NOINT_RESID_MOM_12_1",
        "R04_RESID_MOM_PLUS_REV_TIMING",
        "R05_CS_MOM_12_1_PLUS_REV_TIMING",
        "H01_CS_MOM_12_1",
    )
    overlay_modes = (
        "raw_eqw",
        "band_hysteresis",
        "band_inv_vol",
        "band_inv_vol_breadth_gold",
    )
    overlay_matrix: dict[str, dict[str, dict[str, Any]]] = {}
    for hid in overlay_targets:
        overlay_matrix[hid] = {}
        for h in (20, 30):
            h_key = f"h{h}"
            overlay_matrix[hid][h_key] = {}
            for mode in overlay_modes:
                overlay_matrix[hid][h_key][mode] = {
                    sp: simulate_refined_cnc_portfolio(
                        scores[hid],
                        panel,
                        fc,
                        mode=mode,
                        split_name=sp,
                        split_mask=eval_splits[sp],
                        horizon=h,
                        dataset=ds,
                        slot_notional_inr=slot_notional_inr,
                        slippage_bps=slippage_bps,
                    )
                    for sp in ("TRAIN", "VALIDATION", "VAL_LATE", "ALL_RESEARCH")
                }

    # Cost sensitivity (₹15k & ₹50k) on key 30d variants
    cnc_sensitivity: dict[str, dict[str, Any]] = {}
    for hid in ("R03_NOINT_RESID_MOM_12_1", "R04_RESID_MOM_PLUS_REV_TIMING", "H01_CS_MOM_12_1"):
        cnc_sensitivity[hid] = {}
        for alt_slot in (15_000.0, 25_000.0, 50_000.0):
            cnc_sensitivity[hid][f"slot_{int(alt_slot)}"] = simulate_refined_cnc_portfolio(
                scores[hid],
                panel,
                fc,
                mode="band_hysteresis",
                split_name="VALIDATION",
                split_mask=eval_splits["VALIDATION"],
                horizon=30,
                dataset=ds,
                slot_notional_inr=alt_slot,
                slippage_bps=slippage_bps,
            )

    # 4. Track 3 SEBI-Compliant Execution Venue & Break-Even Analysis
    venue_economics = evaluate_venue_economics(scores, panel)

    # 5. Classify Track 1/2 refined factors + Track 3 venue candidates
    classifications: dict[str, Any] = {}
    status_counts: Counter[str] = Counter()
    for hid, meta in REFINEMENT_FACTOR_META.items():
        if meta["track"] == "P37_CONTROL":
            continue
        ph = int(meta["primary_horizon"])
        t_hm = raw_hm[hid]["TRAIN"][ph]
        v_hm = raw_hm[hid]["VALIDATION"][ph]
        ve_hm = raw_hm[hid]["VAL_EARLY"][ph]
        vl_hm = raw_hm[hid]["VAL_LATE"][ph]

        if hid in overlay_matrix:
            best_ex = -999.0
            best_mode = "raw_eqw"
            best_sh: float | None = None
            raw_ex = float(
                overlay_matrix[hid][f"h{ph}"]["raw_eqw"]["VALIDATION"]["net_excess_vs_eqw_pct"]
            )
            for mode in overlay_modes:
                v_res = overlay_matrix[hid][f"h{ph}"][mode]["VALIDATION"]
                ex = float(v_res["net_excess_vs_eqw_pct"])
                if ex > best_ex:
                    best_ex = ex
                    best_mode = mode
                    best_sh = v_res.get("net_sharpe")
            st, rat = _classify_refined(
                train_hm=t_hm,
                val_hm=v_hm,
                val_early_hm=ve_hm,
                val_late_hm=vl_hm,
                best_val_net_ex_eqw=best_ex,
                val_raw_ex_eqw=raw_ex,
                val_sharpe=best_sh,
            )
        else:
            # R09 MIS intraday reversal
            mis_f = venue_economics["mis_intraday_1d"]["factors"].get(hid, {})
            val_m = mis_f.get("VALIDATION", {})
            tr_m = mis_f.get("TRAIN", {})
            val_ls_net = float(val_m.get("ls_net_5bps_slip_mean_bps", -99.0))
            tr_ls_net = float(tr_m.get("ls_net_5bps_slip_mean_bps", -99.0))
            if val_ls_net > 0 and tr_ls_net > 0:
                st = ResearchStatus.INCONCLUSIVE
            else:
                st = ResearchStatus.REJECTED
            best_mode = "MIS_INTRADAY_1D"
            rat = (
                f"MIS 1d open-to-close TRAIN L/S net={tr_ls_net:+.2f} bps, "
                f"VAL L/S net={val_ls_net:+.2f} bps (IC={val_m.get('mean_daily_ic', 0.0):+.4f})."
            )

        status_counts[str(st)] += 1
        classifications[hid] = {
            "name": meta["name"],
            "track": meta["track"],
            "primary_horizon": ph,
            "best_cnc_mode": best_mode,
            "status": str(st),
            "rationale": rat,
        }

    # Explicit Track 3 MIS/FO classification for H04_ST_REVERSAL_5D
    mis_h04 = venue_economics["mis_intraday_1d"]["factors"]["H04_ST_REVERSAL_5D"]
    fo_be_val = venue_economics["breakeven_analysis"]["H04_ST_REVERSAL_5D_h5"]["VALIDATION"]
    fo_rt = 13.5
    fo_ls_net = (
        float(fo_be_val["gross_ls_per_rebal_bps"])
        - 2.0 * (float(fo_be_val["avg_turnover_pct"]) / 100.0) * fo_rt
    )
    venue_verdicts = {
        "H04_MIS_INTRADAY_1D": {
            "status": (
                str(ResearchStatus.PROMISING)
                if (
                    float(mis_h04["TRAIN"].get("ls_net_5bps_slip_mean_bps", -99)) > 1.0
                    and float(mis_h04["VALIDATION"].get("ls_net_5bps_slip_mean_bps", -99)) > 1.0
                )
                else str(ResearchStatus.REJECTED)
            ),
            "train_ls_net_5bps": mis_h04["TRAIN"].get("ls_net_5bps_slip_mean_bps"),
            "val_ls_net_5bps": mis_h04["VALIDATION"].get("ls_net_5bps_slip_mean_bps"),
            "val_q5_net_5bps_total_pct": mis_h04["VALIDATION"].get("q5_net_5bps_slip_total_pct"),
        },
        "H04_FO_5D_PROXY": {
            "status": (
                str(ResearchStatus.INCONCLUSIVE) if fo_ls_net > 0 else str(ResearchStatus.REJECTED)
            ),
            "val_ls_net_bps_at_13_5_rt": round(fo_ls_net, 2),
            "capital_blocked_note": venue_economics["capital_gap_warning"],
        },
    }

    # Holdout Unlock Decision Gate
    promising_ids = [
        k for k, v in classifications.items() if v["status"] == str(ResearchStatus.PROMISING)
    ]
    holdout_ready = len(promising_ids) > 0

    horizon_json = {
        hid: {sp: {str(h): hm.to_dict() for h, hm in hmap.items()} for sp, hmap in smap.items()}
        for hid, smap in raw_hm.items()
    }

    payload: dict[str, Any] = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "research_cutoff_utc": PHASE37_RESEARCH_CUTOFF_UTC.isoformat(),
        "holdout_locked_out": True,
        "dataset_sha256": panel.dataset_sha256,
        "universe_count": len(panel.symbols),
        "alignment_audit": alignment_audit,
        "horizon_metrics": horizon_json,
        "overlay_matrix": overlay_matrix,
        "cnc_cost_sensitivity": cnc_sensitivity,
        "venue_economics": venue_economics,
        "classifications": classifications,
        "venue_verdicts": venue_verdicts,
        "status_counts": dict(sorted(status_counts.items())),
        "holdout_unlock_decision": {
            "ready_to_unfreeze_holdout": holdout_ready,
            "promising_candidates": promising_ids,
            "verdict": (
                "UNFREEZE_APPROVED_CANDIDATES"
                if holdout_ready
                else "KEEP_HOLDOUT_LOCKED_NO_PROMISING_CNC_EDGE"
            ),
        },
        "output_sha256": "",
    }
    clean = sanitize_dict(payload)
    hash_src = {k: v for k, v in clean.items() if k not in {"generated_at_utc", "output_sha256"}}
    clean["output_sha256"] = hashlib.sha256(
        json.dumps(hash_src, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(clean, indent=2, allow_nan=False), encoding="utf-8")
    return clean
