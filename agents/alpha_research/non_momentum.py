"""Phase 3.9 — Orthogonal Non-Momentum Alpha Discovery & Empirical Audit.

Evaluates 8 strictly causal, academically grounded non-momentum OHLCV anomalies
(``N01``–``N08``) on the sealed frozen NSE research dataset (``<= 2025-06-30``),
audits true orthogonality against Phase 3.8 ``R03_NOINT_RESID_MOM_12_1`` and Phase 3.7
``H01`` / ``H12``, tests turnover-regulated CNC portfolio economics (including a
``10 bps/side`` illiquidity stress test for ``N02``), tests a strictly **TRAIN-only
selected** orthogonal composite out-of-sample on ``VALIDATION``, and formally logs the
verified ``yfinance`` fundamental/earnings history gap (``N09``–``N10`` ->
``REQUIRES_MORE_DATA``).

Zero Phase 3.6 Final Holdout bars are loaded. Zero ML libraries are imported.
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
    _compute_rank_corr_matrix,
    _effective_factors_from_corr,
    _orthogonalize_scores,
)
from agents.alpha_research.contracts import (
    HorizonMetrics,
    ResearchStatus,
    sanitize_dict,
)
from agents.alpha_research.dataset import (
    DEFAULT_DATASET_PATH,
    HORIZONS,
    PHASE37_RESEARCH_CUTOFF_UTC,
    AlignedPanel,
    FrozenResearchDataset,
    build_aligned_panel,
    load_research_dataset,
)
from agents.alpha_research.hypotheses import (
    CausalFeatureCache,
    build_feature_cache,
    compute_all_hypothesis_scores,
    cross_sectional_zscore,
)
from agents.alpha_research.refinement import (
    compute_phase38_scores,
    simulate_refined_cnc_portfolio,
)
from agents.alpha_research.statistics import (
    batch_spearman_rows,
    benjamini_hochberg_fdr,
    evaluate_factor_ic,
    holm_bonferroni,
    precompute_daily_ics,
)
from strategies.portfolio.base import NIFTY50_UNIVERSE

DEFAULT_PHASE39_REPORT_PATH = Path(".reports/phase3_9_non_momentum.json")

NON_MOMENTUM_IDS: tuple[str, ...] = (
    "N01_OVN_INTRADAY_DECOMP",
    "N02_AMIHUD_ILLIQUIDITY",
    "N03_SEASONAL_SAME_CAL_MONTH",
    "N04_BETA_LOW_RISK_BAB",
    "N05_RANGE_TAIL_IDIOSYNCRATIC",
    "N06_CLV_VOLUME_FLOW",
    "N07_VOLUME_STABILITY_TURNOVER",
    "N08_IDIO_SKEW_REV",
)

UNAVAILABLE_FUNDAMENTAL_IDS: tuple[str, ...] = (
    "N09_FUNDAMENTAL_QUALITY_ROA_ROE",
    "N10_EARNINGS_SURPRISE_PEAD",
)

CONTROL_FACTOR_IDS: tuple[str, ...] = (
    "R03_NOINT_RESID_MOM_12_1",
    "H01_CS_MOM_12_1",
    "H04_ST_REVERSAL_5D",
    "H12_LOW_VOL_QUALITY_TILT",
)

NON_MOMENTUM_SPECS: dict[str, dict[str, Any]] = {
    "N01_OVN_INTRADAY_DECOMP": {
        "name": "Overnight vs. Intraday Clientele Decomposition",
        "family": "MICROSTRUCTURE_CLIENTELE",
        "academic_basis": "Cooper, Gulen & Schill (2008); Lou, Polk & Skouras (2019)",
        "feature_definition": "z(z(sum_21d(log(O_s/C_{s-1}))) - z(sum_21d(log(C_s/O_s))))",
        "primary_horizon": 20,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "On NSE equities, institutional / global macro order flow settles into the "
            "opening auction (overnight return), whereas intraday open-to-close drift often "
            "reflects retail overreaction that mean-reverts over subsequent sessions."
        ),
        "failure_conditions": (
            "Opening-auction noise, illiquid gaps, or intraday momentum trending regimes."
        ),
    },
    "N02_AMIHUD_ILLIQUIDITY": {
        "name": "Amihud Illiquidity Premium",
        "family": "LIQUIDITY_PREMIUM",
        "academic_basis": "Amihud (2002) Illiquidity & Cross-Sectional Expected Returns",
        "feature_definition": "z(log1p(mean_21d(|r_s| / max(rupee_vol_cr_s, 1e-6))))",
        "primary_horizon": 30,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Less liquid stocks within the NSE large/midcap universe demand a positive "
            "expected return premium as compensation for higher market impact, provided "
            "holding periods are long enough to amortise wider slippage."
        ),
        "failure_conditions": (
            "Higher market-impact slippage (stressed at 10 bps/side) erodes net alpha, "
            "or risk-off flight-to-liquidity episodes crush smaller Nifty-Next-50 names."
        ),
    },
    "N03_SEASONAL_SAME_CAL_MONTH": {
        "name": "Same-Calendar-Month Multi-Year Seasonality",
        "family": "CALENDAR_SEASONALITY",
        "academic_basis": "Heston & Sadka (2008); Keloharju, Linnainmaa & Nyberg (2016)",
        "feature_definition": "z(mean_{y=1..4}(close[t-252y+21]/close[t-252y] - 1))",
        "primary_horizon": 20,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Recurring institutional fiscal-quarter, monsoon, festive, and budget "
            "cash-flow cycles create cross-sectional return persistence at exact annual "
            "calendar-month lags independent of trailing 12-month price momentum."
        ),
        "failure_conditions": (
            "Fiscal-calendar shifts, sector structural regime changes, or only 1-4 years "
            "of history available per evaluation date."
        ),
    },
    "N04_BETA_LOW_RISK_BAB": {
        "name": "Betting Against Beta (Trailing 126d NIFTY Beta)",
        "family": "LOW_RISK_ANOMALY",
        "academic_basis": "Frazzini & Pedersen (2014) Betting Against Beta",
        "feature_definition": "z(-beta_126d vs ^NSEI)",
        "primary_horizon": 30,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Leverage-constrained investors bid up high-beta stocks, lowering their "
            "risk-adjusted forward returns relative to low-beta equities. Tested explicitly "
            "for orthogonality against total-volatility tilt H12_LOW_VOL_QUALITY_TILT."
        ),
        "failure_conditions": (
            "High collinearity with low-volatility factor H12, or sharp high-beta rallies "
            "in post-drawdown bull recoveries (2020-2021, 2023-2024)."
        ),
    },
    "N05_RANGE_TAIL_IDIOSYNCRATIC": {
        "name": "Negative MAX_5 Lottery Demand Effect",
        "family": "LOTTERY_DEMAND",
        "academic_basis": "Bali, Cakici & Whitelaw (2011) Maxing Out",
        "feature_definition": "z(-mean_top5_21d(daily close_ret))",
        "primary_horizon": 30,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Stocks exhibiting extreme single-day positive lottery spikes attract "
            "skewness-seeking retail buyers, causing temporary overvaluation and "
            "subsequent negative drift once speculative attention fades."
        ),
        "failure_conditions": (
            "Strong momentum continuation following earnings breakouts or small/mid-cap "
            "speculative bull markets."
        ),
    },
    "N06_CLV_VOLUME_FLOW": {
        "name": "Volume-Weighted Close Location Value (21d CMF)",
        "family": "VOLUME_ORDER_FLOW",
        "academic_basis": "Chaikin Accumulation / Close-Location Microstructure Proxy",
        "feature_definition": "z(sum_21d(((2C - H - L)/(H - L)) * V) / sum_21d(V))",
        "primary_horizon": 10,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Consistent closes near the upper intraday range on heavy volume capture "
            "unobserved institutional accumulation within daily OHLCV bars without "
            "relying on price change relative to trailing months."
        ),
        "failure_conditions": (
            "High-turnover noise at short horizons or late-session retail pinning."
        ),
    },
    "N07_VOLUME_STABILITY_TURNOVER": {
        "name": "Negated Dollar-Volume Variability",
        "family": "LIQUIDITY_STABILITY",
        "academic_basis": "Chordia, Subrahmanyam & Anshuman (2001) Trading Activity",
        "feature_definition": "z(-std_63d(log(close * volume)))",
        "primary_horizon": 30,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Chordia et al. document that cross-sectional variation in liquidity "
            "uncertainty (std of log rupee volume) carries a negative return relationship "
            "distinct from directional price momentum."
        ),
        "failure_conditions": (
            "Earnings-season spikes distorting rolling 63d volume dispersion or overlap "
            "with market-cap / low-volatility characteristics."
        ),
    },
    "N08_IDIO_SKEW_REV": {
        "name": "Negative Realised Return Skewness",
        "family": "SKEWNESS_PREFERENCE",
        "academic_basis": "Boyer, Mitton & Vorkink (2010); Amaya et al. (2015)",
        "feature_definition": "z(-skewness_63d(daily close_ret))",
        "primary_horizon": 20,
        "testable_on_ohlcv": True,
        "status_override": None,
        "economic_rationale": (
            "Investors with cumulative-prospect-theory preferences overpay for positively "
            "skewed stocks, generating lower subsequent returns compared to negatively "
            "skewed or symmetric return distributions."
        ),
        "failure_conditions": (
            "63-day sample skewness estimation noise or correlation with MAX_5 (N05)."
        ),
    },
    "N09_FUNDAMENTAL_QUALITY_ROA_ROE": {
        "name": "Point-in-Time Fundamental Quality (ROA / ROE / Gross Margin)",
        "family": "FUNDAMENTAL_QUALITY",
        "academic_basis": "Novy-Marx (2013); Asness, Frazzini & Pedersen (2019) QMJ",
        "feature_definition": "Cross-sectional z(ROA, ROE, GrossProfitability) at filing date",
        "primary_horizon": 30,
        "testable_on_ohlcv": False,
        "status_override": ResearchStatus.REQUIRES_MORE_DATA,
        "economic_rationale": (
            "Profitable, low-leverage firms outperform unprofitable peers across cycles "
            "and serve as an orthogonal defensive leg alongside price momentum."
        ),
        "failure_conditions": (
            "UNAVAILABLE ON CURRENT INFRASTRUCTURE: live yfinance audit on RELIANCE.NS, "
            "TCS.NS, and HDFCBANK.NS returned only 2–6 recent quarterly snapshots starting "
            "2025-03/2025-06 with zero 2018–2024 history and no point-in-time filing timestamps."
        ),
    },
    "N10_EARNINGS_SURPRISE_PEAD": {
        "name": "Post-Earnings Announcement Drift (PEAD / SUE)",
        "family": "EVENT_DRIVEN_PEAD",
        "academic_basis": "Ball & Brown (1968); Bernard & Thomas (1989)",
        "feature_definition": "Standardised Unexpected Earnings (SUE) post result date",
        "primary_horizon": 20,
        "testable_on_ohlcv": False,
        "status_override": ResearchStatus.REQUIRES_MORE_DATA,
        "economic_rationale": (
            "Post-earnings drift following unexpected quarterly EPS/revenue surprises is "
            "academically one of the strongest anomalies orthogonal to 12-month price drift."
        ),
        "failure_conditions": (
            "UNAVAILABLE ON CURRENT INFRASTRUCTURE: yfinance Ticker.earnings_dates fails "
            "with ImportError (lxml missing) and lacks multi-year NSE point-in-time EPS "
            "consensus/actual announcement history for 2018–2024."
        ),
    },
}


def _mask_warmup(arr: np.ndarray, warmup_bars: int) -> np.ndarray:
    out = np.array(arr, dtype=float, copy=True)
    if warmup_bars > 0:
        out[: min(warmup_bars, out.shape[0]), :] = np.nan
    return out


def _rolling_nan_stats(
    arr: np.ndarray, window: int, min_valid: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return exact causal rolling (sum, mean, sample_std) over ``window`` ignoring NaNs."""
    t_len, n_sym = arr.shape
    fin = np.isfinite(arr)
    clean = np.where(fin, arr, 0.0)

    c_val = np.vstack([np.zeros((1, n_sym), dtype=float), np.cumsum(clean, axis=0)])
    c_sq = np.vstack([np.zeros((1, n_sym), dtype=float), np.cumsum(clean * clean, axis=0)])
    c_cnt = np.vstack(
        [np.zeros((1, n_sym), dtype=np.int64), np.cumsum(fin.astype(np.int64), axis=0)]
    )

    hi_idx = np.arange(1, t_len + 1, dtype=np.intp)
    lo_idx = np.maximum(0, hi_idx - window)

    s_sum = c_val[hi_idx] - c_val[lo_idx]
    s_sq = c_sq[hi_idx] - c_sq[lo_idx]
    cnt = c_cnt[hi_idx] - c_cnt[lo_idx]

    ok = cnt >= min_valid
    safe_cnt = np.where(ok, cnt, 1)
    mean = np.where(ok, s_sum / safe_cnt, np.nan)
    sum_out = np.where(ok, s_sum, np.nan)

    ok_std = cnt >= max(2, min_valid)
    safe_dof = np.where(ok_std, cnt - 1, 1)
    # E[X^2]*n - n*mean^2 carefully guarded against negative rounding residue
    numer = s_sq - (s_sum * s_sum) / safe_cnt
    var = np.maximum(0.0, numer) / safe_dof
    std = np.where(ok_std, np.sqrt(var), np.nan)
    return sum_out, mean, std


def compute_non_momentum_scores(
    panel: AlignedPanel,
    fc: CausalFeatureCache,
) -> dict[str, np.ndarray]:
    """Compute strictly causal cross-sectional scores for N01–N08.

    All outputs enforce ``panel.valid_mask``, guard against forward-filled zero-volume
    bars (``volume == 0``), and apply cross-sectional z-scoring at each bar ``t``.
    """
    op = panel.open
    hi = panel.high
    lo = panel.low
    cl = panel.close
    vol = panel.volume
    vm = panel.valid_mask
    cret = panel.close_ret
    t_len, n_sym = cl.shape

    def _finalize(raw: np.ndarray, warmup: int) -> np.ndarray:
        masked = np.where(vm, raw, np.nan)
        return cross_sectional_zscore(_mask_warmup(masked, warmup))

    # N01: Overnight vs Intraday Return Decomposition (21d)
    ok_bar = vm & (op > 0.0) & (cl > 0.0) & np.isfinite(op) & np.isfinite(cl)
    ratio_int = np.where(ok_bar, cl / np.where(op > 0.0, op, 1.0), 1.0)
    r_int = np.where(ok_bar, np.log(ratio_int), np.nan)
    prev_cl = np.full_like(cl, np.nan)
    prev_cl[1:] = cl[:-1]
    prev_ok = np.zeros_like(vm)
    prev_ok[1:] = vm[:-1] & (prev_cl[1:] > 0.0) & np.isfinite(prev_cl[1:])
    ok_ovn = ok_bar & prev_ok
    r_ovn = np.where(
        ok_ovn,
        np.log(np.where(ok_ovn, op / np.where(prev_cl > 0.0, prev_cl, 1.0), 1.0)),
        np.nan,
    )
    sum_ovn_21, _, _ = _rolling_nan_stats(r_ovn, window=21, min_valid=15)
    sum_int_21, _, _ = _rolling_nan_stats(r_int, window=21, min_valid=15)
    z_ovn = cross_sectional_zscore(np.where(vm, sum_ovn_21, np.nan))
    z_int = cross_sectional_zscore(np.where(vm, sum_int_21, np.nan))
    n01_raw = np.where(np.isfinite(z_ovn) & np.isfinite(z_int), z_ovn - z_int, np.nan)

    # N02: Amihud Illiquidity (21d mean |r| / rupee_vol_cr), zero-volume strictly masked
    ok_illiq = (
        vm
        & (vol > 0.0)
        & (cl > 0.0)
        & np.isfinite(vol)
        & np.isfinite(cl)
        & np.isfinite(cret)
    )
    rupee_cr = np.where(ok_illiq, np.maximum((cl * vol) / 1e7, 1e-6), np.nan)
    daily_illiq = np.where(ok_illiq, np.abs(cret) / np.where(ok_illiq, rupee_cr, 1.0), np.nan)
    _, mean_illiq_21, _ = _rolling_nan_stats(daily_illiq, window=21, min_valid=15)
    n02_raw = np.where(
        np.isfinite(mean_illiq_21) & (mean_illiq_21 >= 0.0),
        np.log1p(np.maximum(0.0, mean_illiq_21)),
        np.nan,
    )

    # N03: Same-Calendar-Month Multi-Year Seasonality (lags 252*y .. +21, strictly <= t-231)
    n03_raw = np.full((t_len, n_sym), np.nan, dtype=float)
    lags = (252, 504, 756, 1008)
    for t in range(252, t_len):
        acc = np.zeros(n_sym, dtype=float)
        cnt = np.zeros(n_sym, dtype=np.int64)
        for lag in lags:
            s_idx = t - lag
            e_idx = s_idx + 21
            if s_idx < 0 or e_idx >= t:
                continue
            ok_pair = (
                vm[s_idx]
                & vm[e_idx]
                & (cl[s_idx] > 0.0)
                & (cl[e_idx] > 0.0)
                & np.isfinite(cl[s_idx])
                & np.isfinite(cl[e_idx])
            )
            yr_ret = np.where(ok_pair, cl[e_idx] / np.where(ok_pair, cl[s_idx], 1.0) - 1.0, 0.0)
            acc += yr_ret
            cnt += ok_pair.astype(np.int64)
        ok_n03 = cnt >= 1
        n03_raw[t] = np.where(ok_n03, acc / np.where(ok_n03, cnt, 1), np.nan)

    # N04: Betting Against Beta (-trailing 126d NIFTY beta)
    n04_raw = np.where(vm & np.isfinite(panel.beta_126), -panel.beta_126, np.nan)

    # N05: Negative MAX_5 Lottery Demand Effect (-mean of top 5 daily returns over 21d)
    r_clean = np.where(vm & np.isfinite(cret), cret, np.nan)
    n05_raw = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(20, t_len):
        win = r_clean[t - 20 : t + 1]
        vcnt = np.sum(np.isfinite(win), axis=0)
        sorted_w = np.sort(np.where(np.isfinite(win), win, -np.inf), axis=0)
        top5 = sorted_w[-5:, :]
        ok_5 = (vcnt >= 15) & np.all(np.isfinite(top5), axis=0)
        n05_raw[t] = np.where(ok_5, -np.mean(np.where(ok_5, top5, 0.0), axis=0), np.nan)

    # N06: Volume-Weighted Close Location Value (21d CMF)
    hl_rng = hi - lo
    ok_clv = (
        vm
        & (vol > 0.0)
        & (hl_rng > 1e-8)
        & np.isfinite(cl)
        & np.isfinite(hi)
        & np.isfinite(lo)
        & np.isfinite(vol)
    )
    clv = np.where(
        ok_clv,
        ((cl - lo) - (hi - cl)) / np.where(hl_rng > 1e-8, hl_rng, 1.0),
        np.nan,
    )
    clv_vol = np.where(ok_clv, clv * vol, np.nan)
    vol_clean = np.where(ok_clv, vol, np.nan)
    sum_cv, _, _ = _rolling_nan_stats(clv_vol, window=21, min_valid=12)
    sum_v, _, _ = _rolling_nan_stats(vol_clean, window=21, min_valid=12)
    ok_cmf = np.isfinite(sum_cv) & np.isfinite(sum_v) & (sum_v > 0.0)
    n06_raw = np.where(ok_cmf, sum_cv / np.where(ok_cmf, sum_v, 1.0), np.nan)

    # N07: Dollar Volume Variability (-std_63d(log(close * volume)))
    ok_vs = vm & (vol > 0.0) & (cl > 0.0) & np.isfinite(vol) & np.isfinite(cl)
    log_dvol = np.where(
        ok_vs,
        np.log(np.where(ok_vs, cl * vol, 1.0)),
        np.nan,
    )
    _, _, std_dvol = _rolling_nan_stats(log_dvol, window=63, min_valid=40)
    n07_raw = np.where(np.isfinite(std_dvol), -std_dvol, np.nan)

    # N08: Negative Realised Return Skewness (-skewness_63d(close_ret))
    n08_raw = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(62, t_len):
        win = r_clean[t - 62 : t + 1]
        fin = np.isfinite(win)
        vcnt = np.sum(fin, axis=0)
        ok_sk = vcnt >= 40
        safe_n = np.where(ok_sk, vcnt, 1)
        mu = np.sum(np.where(fin, win, 0.0), axis=0) / safe_n
        diff = np.where(fin, win - mu, 0.0)
        var = np.sum(diff * diff, axis=0) / safe_n
        sd = np.sqrt(np.maximum(0.0, var))
        ok_sd = ok_sk & (sd > 1e-8)
        safe_sd = np.where(ok_sd, sd, 1.0)
        m3 = np.sum((diff / safe_sd) ** 3, axis=0) / safe_n
        n08_raw[t] = np.where(ok_sd, -m3, np.nan)

    # fc referenced so signature cleanly aligns with causal feature cache ecosystem
    _ = fc.vol_63d

    return {
        "N01_OVN_INTRADAY_DECOMP": _finalize(n01_raw, 25),
        "N02_AMIHUD_ILLIQUIDITY": _finalize(n02_raw, 25),
        "N03_SEASONAL_SAME_CAL_MONTH": _finalize(n03_raw, 253),
        "N04_BETA_LOW_RISK_BAB": _finalize(n04_raw, 127),
        "N05_RANGE_TAIL_IDIOSYNCRATIC": _finalize(n05_raw, 25),
        "N06_CLV_VOLUME_FLOW": _finalize(n06_raw, 25),
        "N07_VOLUME_STABILITY_TURNOVER": _finalize(n07_raw, 65),
        "N08_IDIO_SKEW_REV": _finalize(n08_raw, 65),
    }


def _evaluate_horizon_split(
    scores: np.ndarray,
    panel: AlignedPanel,
    precomp: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    eval_splits: dict[str, np.ndarray],
) -> dict[str, dict[int, HorizonMetrics]]:
    out: dict[str, dict[int, HorizonMetrics]] = {}
    for sp, mask in eval_splits.items():
        out[sp] = {
            h: evaluate_factor_ic(scores, panel, sp, mask, h, precomputed_ics=precomp[h])
            for h in HORIZONS
        }
    return out


def audit_non_momentum_orthogonality(
    nonmom_scores: dict[str, np.ndarray],
    ctrl_scores: dict[str, np.ndarray],
    panel: AlignedPanel,
    eval_splits: dict[str, np.ndarray],
) -> tuple[dict[str, Any], dict[str, dict[str, dict[int, HorizonMetrics]]]]:
    """Audit rank correlations, N_eff eigenvalues & residual ICs after regressing R03 + H12."""
    all_keys = [*NON_MOMENTUM_IDS, *CONTROL_FACTOR_IDS]
    combined: dict[str, np.ndarray] = {**nonmom_scores, **ctrl_scores}

    train_m = panel.split_masks["TRAIN"]
    val_m = panel.split_masks["VALIDATION"]

    corr_train = _compute_rank_corr_matrix(combined, all_keys, train_m, step=5)
    corr_val = _compute_rank_corr_matrix(combined, all_keys, val_m, step=5)

    nm_idx = [all_keys.index(k) for k in NON_MOMENTUM_IDS]
    n_eff_nm_tr, eig_nm_tr = _effective_factors_from_corr(corr_train[np.ix_(nm_idx, nm_idx)])
    n_eff_nm_va, eig_nm_va = _effective_factors_from_corr(corr_val[np.ix_(nm_idx, nm_idx)])
    n_eff_all_tr, eig_all_tr = _effective_factors_from_corr(corr_train)
    n_eff_all_va, eig_all_va = _effective_factors_from_corr(corr_val)

    r03_mat = ctrl_scores["R03_NOINT_RESID_MOM_12_1"]
    h12_mat = ctrl_scores["H12_LOW_VOL_QUALITY_TILT"]

    corr_table: dict[str, dict[str, Any]] = {}
    ortho_hm: dict[str, dict[str, dict[int, HorizonMetrics]]] = {}
    ortho_scores_map: dict[str, np.ndarray] = {}

    for nid in NON_MOMENTUM_IDS:
        i = all_keys.index(nid)
        row: dict[str, Any] = {}
        for ck in CONTROL_FACTOR_IDS:
            j = all_keys.index(ck)
            row[f"train_vs_{ck}"] = round(float(corr_train[i, j]), 4)
            row[f"val_vs_{ck}"] = round(float(corr_val[i, j]), 4)
        row["max_abs_train_vs_mom"] = round(
            max(
                abs(row["train_vs_R03_NOINT_RESID_MOM_12_1"]),
                abs(row["train_vs_H01_CS_MOM_12_1"]),
            ),
            4,
        )
        row["max_abs_val_vs_mom"] = round(
            max(abs(row["val_vs_R03_NOINT_RESID_MOM_12_1"]), abs(row["val_vs_H01_CS_MOM_12_1"])),
            4,
        )
        row["abs_val_vs_H12_lowvol"] = round(abs(row["val_vs_H12_LOW_VOL_QUALITY_TILT"]), 4)

        # Two-stage orthogonalization: remove R03 (residual mom), then H12 (low-vol)
        s_ortho_r03 = _orthogonalize_scores(nonmom_scores[nid], r03_mat)
        s_ortho_both = _orthogonalize_scores(s_ortho_r03, h12_mat)
        ortho_scores_map[nid] = s_ortho_both

        pre = {h: precompute_daily_ics(s_ortho_both, panel, h) for h in HORIZONS}
        hm_ortho = _evaluate_horizon_split(s_ortho_both, panel, pre, eval_splits)
        ortho_hm[nid] = hm_ortho

        ph = int(NON_MOMENTUM_SPECS[nid]["primary_horizon"])
        row["ortho_train_ic_ph"] = hm_ortho["TRAIN"][ph].mean_non_overlap_ic
        row["ortho_val_ic_ph"] = hm_ortho["VALIDATION"][ph].mean_non_overlap_ic
        row["ortho_val_t_ph"] = hm_ortho["VALIDATION"][ph].newey_west_tstat
        row["ortho_train_ic_30d"] = hm_ortho["TRAIN"][30].mean_non_overlap_ic
        row["ortho_val_ic_30d"] = hm_ortho["VALIDATION"][30].mean_non_overlap_ic
        row["ortho_val_t_30d"] = hm_ortho["VALIDATION"][30].newey_west_tstat
        corr_table[nid] = row

    summary = sanitize_dict(
        {
            "keys": all_keys,
            "train_corr_matrix": [[round(float(x), 4) for x in r] for r in corr_train],
            "val_corr_matrix": [[round(float(x), 4) for x in r] for r in corr_val],
            "effective_factors": {
                "non_momentum_8_train": round(n_eff_nm_tr, 3),
                "non_momentum_8_val": round(n_eff_nm_va, 3),
                "all_12_with_controls_train": round(n_eff_all_tr, 3),
                "all_12_with_controls_val": round(n_eff_all_va, 3),
                "eigenvalues_nm_val": eig_nm_va,
                "eigenvalues_all_12_val": eig_all_va,
                "eigenvalues_nm_train": eig_nm_tr,
                "eigenvalues_all_12_train": eig_all_tr,
            },
            "vs_controls": corr_table,
        }
    )
    return summary, ortho_hm


def audit_n02_size_survivorship(
    n02_scores: np.ndarray,
    panel: AlignedPanel,
) -> dict[str, Any]:
    """Decompose N02 Amihud into dollar-volume size vs Nifty-50/Next-50 survivorship."""
    ok = (
        panel.valid_mask
        & (panel.volume > 0.0)
        & (panel.close > 0.0)
        & np.isfinite(panel.volume)
        & np.isfinite(panel.close)
    )
    log_rv = np.where(
        ok,
        np.log(np.where(ok, panel.close * panel.volume, 1.0)),
        np.nan,
    )
    _, mean_log_rv, _ = _rolling_nan_stats(log_rv, window=21, min_valid=15)
    neg_rv_z = cross_sectional_zscore(
        _mask_warmup(np.where(panel.valid_mask, -mean_log_rv, np.nan), 25)
    )

    corr_rv: dict[str, float] = {}
    for sp in ("TRAIN", "VALIDATION"):
        idx = np.where(panel.split_masks[sp])[0][::5]
        if len(idx):
            cs = batch_spearman_rows(n02_scores[idx], neg_rv_z[idx], min_valid=15)
            fin = cs[np.isfinite(cs)]
            corr_rv[sp] = round(float(np.mean(fin)), 4) if len(fin) else 0.0
        else:
            corr_rv[sp] = 0.0

    n50_set = set(NIFTY50_UNIVERSE)
    is_n50 = np.asarray([s in n50_set for s in panel.symbols], dtype=bool)
    q5_share: dict[str, float] = {}
    top_holdings: dict[str, list[dict[str, Any]]] = {}
    for sp in ("TRAIN", "VAL_EARLY", "VAL_LATE", "VALIDATION"):
        idxs = np.where(panel.split_masks[sp])[0][::30]
        fracs: list[float] = []
        counts: Counter[str] = Counter()
        for t in idxs:
            sc = n02_scores[t]
            fin_idx = np.where(np.isfinite(sc))[0]
            if len(fin_idx) < 10:
                continue
            k_top = min(15, max(3, int(round(0.20 * len(fin_idx)))))
            top_j = sorted(fin_idx.tolist(), key=lambda j: (-float(sc[j]), panel.symbols[j]))[
                :k_top
            ]
            fracs.append(sum(1 for j in top_j if not is_n50[j]) / len(top_j) * 100.0)
            for j in top_j:
                counts[panel.symbols[j]] += 1
        q5_share[sp] = round(float(np.mean(fracs)), 2) if fracs else 0.0
        if sp in ("TRAIN", "VALIDATION"):
            top_holdings[sp] = [
                {"symbol": sym, "rebalance_count": int(cnt)}
                for sym, cnt in counts.most_common(10)
            ]

    n02_n50 = np.where(is_n50[None, :], n02_scores, np.nan)
    n02_nxt = np.where((~is_n50)[None, :], n02_scores, np.nan)
    n02_ortho_rvol = _orthogonalize_scores(n02_scores, neg_rv_z)

    sub_universe: dict[str, dict[str, Any]] = {}
    variants = (
        ("N02_NIFTY50_ONLY", n02_n50),
        ("N02_NEXT50_ONLY", n02_nxt),
        ("PURE_NEG_RUPEE_VOL", neg_rv_z),
        ("N02_ORTHO_NEG_RVOL", n02_ortho_rvol),
    )
    for label, mat in variants:
        pre30 = precompute_daily_ics(mat, panel, 30)
        sub_universe[label] = {}
        for sp in ("TRAIN", "VALIDATION", "VAL_EARLY", "VAL_LATE"):
            hm = evaluate_factor_ic(
                mat, panel, sp, panel.split_masks[sp], 30, precomputed_ics=pre30
            )
            sub_universe[label][sp] = {
                "mean_non_overlap_ic": hm.mean_non_overlap_ic,
                "newey_west_tstat": hm.newey_west_tstat,
                "n_non_overlap": hm.n_non_overlap,
            }

    return sanitize_dict(
        {
            "nifty50_count": int(np.sum(is_n50)),
            "next50_count": int(np.sum(~is_n50)),
            "next50_base_rate_pct": round(float(np.mean(~is_n50) * 100.0), 2),
            "corr_vs_neg_log_rupee_vol": corr_rv,
            "q5_next50_share_pct": q5_share,
            "top_holdings": top_holdings,
            "sub_universe_ic_30d": sub_universe,
        }
    )


def _classify_non_momentum(
    *,
    train_hm: HorizonMetrics,
    val_hm: HorizonMetrics,
    val_early_hm: HorizonMetrics,
    val_late_hm: HorizonMetrics,
    best_val_net_ex_eqw: float,
    val_sharpe: float | None,
    best_val_excess_tstat: float | None = None,
    stress_10bps_ex_eqw: float | None = None,
) -> tuple[ResearchStatus, str]:
    t_ic = train_hm.mean_non_overlap_ic or 0.0
    v_ic = val_hm.mean_non_overlap_ic or 0.0
    ve_ic = val_early_hm.mean_non_overlap_ic or 0.0
    vl_ic = val_late_hm.mean_non_overlap_ic or 0.0
    v_t = val_hm.newey_west_tstat or 0.0
    v_q = val_hm.bh_q_value if val_hm.bh_q_value is not None else 1.0
    sh = val_sharpe if val_sharpe is not None else -99.0
    ex_t = best_val_excess_tstat if best_val_excess_tstat is not None else -99.0

    sub_consistent = (t_ic > 0.0) and (ve_ic > 0.005) and (vl_ic > 0.010)
    ic_pass = (v_ic > 0.015) and (v_q <= 0.10) and sub_consistent
    econ_pass = (best_val_net_ex_eqw > 0.0) and (sh > 0.0) and (ex_t >= 1.5)
    if stress_10bps_ex_eqw is not None and stress_10bps_ex_eqw <= 0.0:
        econ_pass = False

    if ic_pass and econ_pass:
        return (
            ResearchStatus.PROMISING,
            f"VAL IC={v_ic:+.4f} (t={v_t:+.2f}, q={v_q:.3f}), sub-splits consistent, "
            f"net ExEQW={best_val_net_ex_eqw:+.2f}% (Sh={sh:.2f}, ExT={ex_t:+.2f}).",
        )
    if (v_ic > 0.015) and (v_t >= 1.5) and (t_ic > 0.0):
        return (
            ResearchStatus.INCONCLUSIVE,
            f"Partial signal (VAL IC={v_ic:+.4f}, t={v_t:+.2f}, q={v_q:.3f}, "
            f"ExEQW={best_val_net_ex_eqw:+.2f}%, ExT={ex_t:+.2f}, VE={ve_ic:+.4f}, "
            f"VL={vl_ic:+.4f}); fails BH q<=0.10, sub-split durability, or excess t>=1.5.",
        )
    return (
        ResearchStatus.REJECTED,
        f"No reliable out-of-sample alpha (VAL IC={v_ic:+.4f}, t={v_t:+.2f}, "
        f"q={v_q:.3f}, ExEQW={best_val_net_ex_eqw:+.2f}%).",
    )


def _apply_fdr_across_nonmom(
    raw_hm: dict[str, dict[str, dict[int, HorizonMetrics]]],
    splits: tuple[str, ...],
) -> None:
    """Apply Benjamini-Hochberg & Holm corrections across the 8x4 N01–N08 family tests."""
    for sp in splits:
        p_map: dict[str, float] = {}
        key_lookup: dict[str, tuple[str, int]] = {}
        for nid in NON_MOMENTUM_IDS:
            for h in HORIZONS:
                pv = raw_hm[nid][sp][h].p_value_two_sided
                k = f"{nid}__h{h}"
                p_map[k] = float(pv) if pv is not None else 1.0
                key_lookup[k] = (nid, h)
        q_vals = benjamini_hochberg_fdr(p_map)
        h_vals = holm_bonferroni(p_map)
        for k, (nid, h) in key_lookup.items():
            raw_hm[nid][sp][h].bh_q_value = q_vals.get(k, 1.0)
            raw_hm[nid][sp][h].holm_p_value = h_vals.get(k, 1.0)


def _build_train_only_orthogonal_blend(
    nonmom_scores: dict[str, np.ndarray],
    ctrl_scores: dict[str, np.ndarray],
    ortho_hm: dict[str, dict[str, dict[int, HorizonMetrics]]],
    corr_table: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Select orthogonal non-momentum factors using TRAIN-only metrics (zero VAL leakage)."""
    r03 = ctrl_scores["R03_NOINT_RESID_MOM_12_1"]
    h12 = ctrl_scores["H12_LOW_VOL_QUALITY_TILT"]

    eligible: list[tuple[str, float]] = []
    fallback_candidates: list[tuple[str, float]] = []
    for nid in NON_MOMENTUM_IDS:
        tr_ortho_ic = ortho_hm[nid]["TRAIN"][30].mean_non_overlap_ic
        ic_val = float(tr_ortho_ic) if tr_ortho_ic is not None else -999.0
        tr_mom_corr = abs(float(corr_table[nid]["train_vs_R03_NOINT_RESID_MOM_12_1"]))
        tr_h12_corr = abs(float(corr_table[nid]["train_vs_H12_LOW_VOL_QUALITY_TILT"]))
        if ic_val > 0.005 and tr_mom_corr < 0.35 and tr_h12_corr < 0.50:
            eligible.append((nid, ic_val))
        if ic_val > 0.0 and tr_mom_corr < 0.50:
            fallback_candidates.append((nid, ic_val))

    if eligible:
        eligible.sort(key=lambda x: (-x[1], x[0]))
        chosen = [x[0] for x in eligible[:3]]
        rule_used = "TRAIN_ORTHO_IC_GT_0.005_AND_LOW_CORR"
    elif fallback_candidates:
        fallback_candidates.sort(key=lambda x: (-x[1], x[0]))
        chosen = [x[0] for x in fallback_candidates[:2]]
        rule_used = "FALLBACK_TOP2_POSITIVE_TRAIN_ORTHO_IC"
    else:
        chosen = []
        rule_used = "NONE_POSITIVE_IN_TRAIN"

    shape = r03.shape
    blend_only = np.full(shape, np.nan, dtype=float)
    r03_plus_blend = np.full(shape, np.nan, dtype=float)
    blend_weights_desc = "none"

    if chosen:
        # Orthogonalize blend sleeve wrt R03 & H12? Use raw z-scored factors directly as specified
        # (non-momentum signals verified to have low TRAIN corr with R03 & H12)
        acc = np.zeros(shape, dtype=float)
        cnt = np.zeros(shape, dtype=np.int64)
        for nid in chosen:
            sc = nonmom_scores[nid]
            fin = np.isfinite(sc)
            acc += np.where(fin, sc, 0.0)
            cnt += fin.astype(np.int64)
        raw_avg = np.where(cnt >= 1, acc / np.where(cnt >= 1, cnt, 1), np.nan)
        blend_only = cross_sectional_zscore(raw_avg)

        # Combine 1.0 * z(R03) + 0.35 * z(ORTHO_NONMOM_BLEND)
        z_r03 = cross_sectional_zscore(r03)
        ok_comb = np.isfinite(z_r03) & np.isfinite(blend_only)
        comb_raw = np.where(ok_comb, z_r03 + 0.35 * blend_only, z_r03)
        r03_plus_blend = cross_sectional_zscore(comb_raw)
        blend_weights_desc = f"EQW({', '.join(chosen)}) & R03 + 0.35*Blend"

    _ = h12
    return {
        "selection_rule": rule_used,
        "selected_factors": chosen,
        "weights_description": blend_weights_desc,
        "blend_only_scores": blend_only,
        "r03_plus_blend_scores": r03_plus_blend,
    }


def run_phase3_9_non_momentum(
    dataset_path: Path = DEFAULT_DATASET_PATH,
    report_path: Path = DEFAULT_PHASE39_REPORT_PATH,
    *,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
    persist: bool = True,
) -> dict[str, Any]:
    """Execute the full Phase 3.9 orthogonal non-momentum alpha discovery study."""
    ds: FrozenResearchDataset = load_research_dataset(dataset_path)
    panel: AlignedPanel = build_aligned_panel(ds)
    fc: CausalFeatureCache = build_feature_cache(panel)

    # Hard guard: Phase 3.6 Final Holdout remains 100% locked
    if datetime.fromisoformat(ds.cutoff_utc) > PHASE37_RESEARCH_CUTOFF_UTC:
        raise ValueError(
            f"Holdout leakage detected: dataset cutoff {ds.cutoff_utc} exceeds sealed boundary."
        )

    eval_splits: dict[str, np.ndarray] = {
        "TRAIN": panel.split_masks["TRAIN"],
        "VALIDATION": panel.split_masks["VALIDATION"],
        "VAL_EARLY": panel.split_masks["VAL_EARLY"],
        "VAL_LATE": panel.split_masks["VAL_LATE"],
        "ALL_RESEARCH": panel.split_masks["TRAIN"] | panel.split_masks["VALIDATION"],
    }

    # 1. Compute causal non-momentum scores (N01-N08) and control factors (R03, H01, H04, H12)
    nonmom_scores = compute_non_momentum_scores(panel, fc)
    ctrl_all = compute_all_hypothesis_scores(panel, fc)
    p38_scores = compute_phase38_scores(panel, fc)
    ctrl_scores: dict[str, np.ndarray] = {
        "R03_NOINT_RESID_MOM_12_1": p38_scores["R03_NOINT_RESID_MOM_12_1"],
        "H01_CS_MOM_12_1": ctrl_all["H01_CS_MOM_12_1"],
        "H04_ST_REVERSAL_5D": ctrl_all["H04_ST_REVERSAL_5D"],
        "H12_LOW_VOL_QUALITY_TILT": ctrl_all["H12_LOW_VOL_QUALITY_TILT"],
    }

    # 2. Precompute daily ICs across horizons 5, 10, 20, 30 & evaluate splits + FDR
    raw_hm: dict[str, dict[str, dict[int, HorizonMetrics]]] = {}
    for nid in NON_MOMENTUM_IDS:
        pre = {h: precompute_daily_ics(nonmom_scores[nid], panel, h) for h in HORIZONS}
        raw_hm[nid] = _evaluate_horizon_split(nonmom_scores[nid], panel, pre, eval_splits)
    _apply_fdr_across_nonmom(
        raw_hm, ("TRAIN", "VALIDATION", "VAL_EARLY", "VAL_LATE", "ALL_RESEARCH")
    )

    # Also evaluate R03 control at 20d/30d for exact side-by-side comparison
    r03_mat = ctrl_scores["R03_NOINT_RESID_MOM_12_1"]
    r03_pre = {h: precompute_daily_ics(r03_mat, panel, h) for h in HORIZONS}
    r03_hm = _evaluate_horizon_split(
        ctrl_scores["R03_NOINT_RESID_MOM_12_1"], panel, r03_pre, eval_splits
    )

    # 3. Orthogonality & residual IC audit against R03 and H12 + N02 size/survivorship audit
    ortho_summary, ortho_hm = audit_non_momentum_orthogonality(
        nonmom_scores, ctrl_scores, panel, eval_splits
    )
    n02_size_audit = audit_n02_size_survivorship(nonmom_scores["N02_AMIHUD_ILLIQUIDITY"], panel)

    # 4. Evaluate CNC portfolio economics (raw_eqw, band_hysteresis, band_inv_vol)
    cnc_modes = ("raw_eqw", "band_hysteresis", "band_inv_vol")
    cnc_matrix: dict[str, dict[str, dict[str, Any]]] = {}
    for nid in NON_MOMENTUM_IDS:
        cnc_matrix[nid] = {}
        ph_n = int(NON_MOMENTUM_SPECS[nid]["primary_horizon"])
        for h in sorted({ph_n, 20, 30}):
            h_key = f"h{h}"
            cnc_matrix[nid][h_key] = {}
            for mode in cnc_modes:
                cnc_matrix[nid][h_key][mode] = {
                    sp: simulate_refined_cnc_portfolio(
                        nonmom_scores[nid],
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
                    for sp in ("TRAIN", "VALIDATION", "VAL_LATE")
                }

    # Add R03 control 30d CNC baseline for direct comparison
    r03_cnc_30d = {
        mode: {
            sp: simulate_refined_cnc_portfolio(
                ctrl_scores["R03_NOINT_RESID_MOM_12_1"],
                panel,
                fc,
                mode=mode,
                split_name=sp,
                split_mask=eval_splits[sp],
                horizon=30,
                dataset=ds,
                slot_notional_inr=slot_notional_inr,
                slippage_bps=slippage_bps,
            )
            for sp in ("TRAIN", "VALIDATION", "VAL_LATE")
        }
        for mode in cnc_modes
    }

    # 5. Illiquidity slippage stress test (10 bps/side) & slot-size sensitivity for N02 & top peers
    n02_stress_10bps = {
        mode: simulate_refined_cnc_portfolio(
            nonmom_scores["N02_AMIHUD_ILLIQUIDITY"],
            panel,
            fc,
            mode=mode,
            split_name="VALIDATION",
            split_mask=eval_splits["VALIDATION"],
            horizon=30,
            dataset=ds,
            slot_notional_inr=slot_notional_inr,
            slippage_bps=10.0,
        )
        for mode in cnc_modes
    }
    slot_sensitivity: dict[str, dict[str, Any]] = {}
    sens_targets = (
        "N01_OVN_INTRADAY_DECOMP",
        "N02_AMIHUD_ILLIQUIDITY",
        "N05_RANGE_TAIL_IDIOSYNCRATIC",
    )
    for nid in sens_targets:
        slot_sensitivity[nid] = {
            f"slot_{int(alt_s)}": simulate_refined_cnc_portfolio(
                nonmom_scores[nid],
                panel,
                fc,
                mode="band_hysteresis",
                split_name="VALIDATION",
                split_mask=eval_splits["VALIDATION"],
                horizon=30,
                dataset=ds,
                slot_notional_inr=alt_s,
                slippage_bps=slippage_bps,
            )
            for alt_s in (15_000.0, 25_000.0, 50_000.0)
        }

    # 6. Strictly TRAIN-only selected orthogonal blend tested out-of-sample on VALIDATION
    blend_info = _build_train_only_orthogonal_blend(
        nonmom_scores,
        ctrl_scores,
        ortho_hm,
        ortho_summary["vs_controls"],
    )
    blend_eval: dict[str, Any] = {
        "selection_rule": blend_info["selection_rule"],
        "selected_factors": blend_info["selected_factors"],
        "weights_description": blend_info["weights_description"],
        "blend_only": {},
        "r03_plus_blend": {},
    }
    if blend_info["selected_factors"]:
        for key, mat in (
            ("blend_only", blend_info["blend_only_scores"]),
            ("r03_plus_blend", blend_info["r03_plus_blend_scores"]),
        ):
            pre_b = {h: precompute_daily_ics(mat, panel, h) for h in HORIZONS}
            hm_b = _evaluate_horizon_split(mat, panel, pre_b, eval_splits)
            cnc_b = {
                mode: {
                    sp: simulate_refined_cnc_portfolio(
                        mat,
                        panel,
                        fc,
                        mode=mode,
                        split_name=sp,
                        split_mask=eval_splits[sp],
                        horizon=30,
                        dataset=ds,
                        slot_notional_inr=slot_notional_inr,
                        slippage_bps=slippage_bps,
                    )
                    for sp in ("TRAIN", "VALIDATION", "VAL_LATE")
                }
                for mode in cnc_modes
            }
            # Compute correlation of blend vs R03 & H12
            c_idx = np.where(eval_splits["VALIDATION"])[0][::5]
            c_r03 = batch_spearman_rows(
                mat[c_idx], ctrl_scores["R03_NOINT_RESID_MOM_12_1"][c_idx], min_valid=15
            )
            c_h12 = batch_spearman_rows(
                mat[c_idx], ctrl_scores["H12_LOW_VOL_QUALITY_TILT"][c_idx], min_valid=15
            )
            blend_eval[key] = sanitize_dict(
                {
                    "horizon_metrics": {
                        sp: {str(h): hm_b[sp][h].to_dict() for h in HORIZONS}
                        for sp in eval_splits
                    },
                    "cnc_30d": cnc_b,
                    "val_corr_vs_r03": (
                        float(np.mean(c_r03[np.isfinite(c_r03)]))
                        if np.any(np.isfinite(c_r03))
                        else 0.0
                    ),
                    "val_corr_vs_h12": (
                        float(np.mean(c_h12[np.isfinite(c_h12)]))
                        if np.any(np.isfinite(c_h12))
                        else 0.0
                    ),
                }
            )

    # 7. Formal classification of all 10 non-momentum candidates
    classifications: dict[str, Any] = {}
    status_counts: Counter[str] = Counter()

    for nid in NON_MOMENTUM_IDS:
        meta = NON_MOMENTUM_SPECS[nid]
        ph = int(meta["primary_horizon"])
        h_key = f"h{ph}"
        best_ex = -999.0
        best_mode = "raw_eqw"
        best_sh: float | None = None
        best_ex_t: float | None = None
        for mode in cnc_modes:
            v_res = cnc_matrix[nid][h_key][mode]["VALIDATION"]
            ex = float(v_res["net_excess_vs_eqw_pct"])
            if ex > best_ex:
                best_ex = ex
                best_mode = mode
                best_sh = v_res.get("net_sharpe")
                best_ex_t = v_res.get("excess_nw_tstat")
        stress_ex: float | None = None
        if nid == "N02_AMIHUD_ILLIQUIDITY":
            stress_ex = float(n02_stress_10bps[best_mode]["net_excess_vs_eqw_pct"])

        st, rat = _classify_non_momentum(
            train_hm=raw_hm[nid]["TRAIN"][ph],
            val_hm=raw_hm[nid]["VALIDATION"][ph],
            val_early_hm=raw_hm[nid]["VAL_EARLY"][ph],
            val_late_hm=raw_hm[nid]["VAL_LATE"][ph],
            best_val_net_ex_eqw=best_ex,
            val_sharpe=best_sh,
            best_val_excess_tstat=best_ex_t,
            stress_10bps_ex_eqw=stress_ex,
        )
        if nid == "N02_AMIHUD_ILLIQUIDITY":
            c_rv = n02_size_audit["corr_vs_neg_log_rupee_vol"]["VALIDATION"]
            n50_sh = n02_size_audit["q5_next50_share_pct"]["VALIDATION"]
            rat += (
                f" [Size/Survivorship Audit: Corr(N02,-log_rvol)={c_rv:+.3f}, "
                f"Q5 Next50 share={n50_sh:.1f}% in VAL]."
            )
        status_counts[str(st)] += 1
        classifications[nid] = {
            "status": str(st),
            "rationale": rat,
            "family": meta["family"],
            "primary_horizon": ph,
            "best_cnc_mode": best_mode,
            "best_val_net_excess_vs_eqw_pct": round(best_ex, 3),
            "best_val_net_sharpe": round(float(best_sh), 3) if best_sh is not None else None,
            "best_val_excess_tstat": round(float(best_ex_t), 3)
            if best_ex_t is not None
            else None,
        }

    for uid in UNAVAILABLE_FUNDAMENTAL_IDS:
        meta = NON_MOMENTUM_SPECS[uid]
        st_u = ResearchStatus.REQUIRES_MORE_DATA
        status_counts[str(st_u)] += 1
        classifications[uid] = {
            "status": str(st_u),
            "rationale": meta["failure_conditions"],
            "family": meta["family"],
            "primary_horizon": int(meta["primary_horizon"]),
            "best_cnc_mode": "N/A_DATA_GAP",
            "best_val_net_excess_vs_eqw_pct": None,
            "best_val_net_sharpe": None,
        }

    # Audit fundamental yfinance data availability record (observed live prior to frozen study)
    fundamental_data_audit = {
        "audit_date_ist": "2026-12-18",
        "source_inspected": "yfinance (Yahoo Finance quarterly statements & earnings calendar)",
        "sample_tickers_inspected": ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"],
        "observed_coverage": {
            "RELIANCE.NS": {
                "quarterly_income_stmt_periods": [
                    "2026-09-30",
                    "2026-06-30",
                    "2026-03-31",
                    "2025-12-31",
                    "2025-06-30",
                ],
                "quarterly_balance_sheet_periods": [
                    "2026-09-30",
                    "2026-03-31",
                    "2025-09-30",
                    "2025-03-31",
                ],
                "earnings_dates_status": "ImportError (lxml not installed)",
            },
            "TCS.NS": {
                "quarterly_income_stmt_periods": [
                    "2026-09-30",
                    "2026-06-30",
                    "2026-03-31",
                    "2025-12-31",
                    "2025-06-30",
                ],
                "quarterly_balance_sheet_periods": [
                    "2026-09-30",
                    "2026-06-30",
                    "2026-03-31",
                    "2025-12-31",
                    "2025-06-30",
                    "2025-03-31",
                ],
                "earnings_dates_status": "ImportError (lxml not installed)",
            },
            "HDFCBANK.NS": {
                "quarterly_income_stmt_periods": ["2025-06-30", "2025-03-31"],
                "quarterly_balance_sheet_periods": [
                    "2026-03-31",
                    "2025-09-30",
                    "2025-06-30",
                    "2025-03-31",
                ],
                "earnings_dates_status": "ImportError (lxml not installed)",
            },
        },
        "historical_2018_2024_available": False,
        "point_in_time_filing_dates_available": False,
        "decision": (
            "Classify N09 & N10 as REQUIRES_MORE_DATA without extrapolating 2025-2026 values."
        ),
    }

    n_promising = status_counts.get(str(ResearchStatus.PROMISING), 0)
    holdout_decision = (
        "KEEP_HOLDOUT_LOCKED_PENDING_REVIEW"
        if n_promising > 0
        else "KEEP_HOLDOUT_LOCKED_NO_PROMISING_NONMOM_EDGE"
    )

    payload: dict[str, Any] = {
        "schema_version": "phase3_9_v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "dataset_sha256": ds.dataset_sha256,
        "cutoff_utc": ds.cutoff_utc,
        "holdout_locked_out": True,
        "holdout_unlock_decision": holdout_decision,
        "universe_size": len(panel.symbols),
        "n_bars": len(panel.dates),
        "slot_notional_inr": slot_notional_inr,
        "slippage_bps": slippage_bps,
        "specs": NON_MOMENTUM_SPECS,
        "horizon_metrics": {
            nid: {
                sp: {str(h): raw_hm[nid][sp][h].to_dict() for h in HORIZONS}
                for sp in eval_splits
            }
            for nid in NON_MOMENTUM_IDS
        },
        "r03_control_metrics": {
            sp: {str(h): r03_hm[sp][h].to_dict() for h in HORIZONS}
            for sp in eval_splits
        },
        "orthogonality_audit": ortho_summary,
        "orthogonalized_horizon_metrics": {
            nid: {
                sp: {str(h): ortho_hm[nid][sp][h].to_dict() for h in HORIZONS}
                for sp in ("TRAIN", "VALIDATION", "VAL_EARLY", "VAL_LATE")
            }
            for nid in NON_MOMENTUM_IDS
        },
        "cnc_portfolios": cnc_matrix,
        "r03_cnc_30d": r03_cnc_30d,
        "n02_stress_10bps": n02_stress_10bps,
        "n02_size_survivorship_audit": n02_size_audit,
        "slot_sensitivity": slot_sensitivity,
        "train_selected_blend": blend_eval,
        "fundamental_data_audit": fundamental_data_audit,
        "classifications": classifications,
        "status_counts": dict(status_counts),
    }

    clean = sanitize_dict(payload)
    hash_input = {k: v for k, v in clean.items() if k != "generated_at_utc"}
    canonical = json.dumps(hash_input, sort_keys=True, separators=(",", ":"), allow_nan=False)
    clean["output_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    if persist:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(clean, indent=2, allow_nan=False), encoding="utf-8")

    return clean


__all__ = [
    "CONTROL_FACTOR_IDS",
    "DEFAULT_PHASE39_REPORT_PATH",
    "NON_MOMENTUM_IDS",
    "NON_MOMENTUM_SPECS",
    "UNAVAILABLE_FUNDAMENTAL_IDS",
    "audit_n02_size_survivorship",
    "audit_non_momentum_orthogonality",
    "compute_non_momentum_scores",
    "run_phase3_9_non_momentum",
]
