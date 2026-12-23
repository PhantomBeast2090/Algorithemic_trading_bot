"""Formal Alpha Hypothesis Registry (A–J) + Phase 3 Baseline Scorers.

Every hypothesis scorer takes a causal ``AlignedPanel`` and outputs a ``(T, N)``
float64 score matrix where row ``t`` uses strictly information at or before bar ``t``.
No future rows ``> t`` are ever accessed anywhere in this module.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from agents.alpha_research.contracts import AlphaHypothesisSpec, HypothesisCategory
from agents.alpha_research.dataset import HORIZONS, AlignedPanel


def cross_sectional_zscore(
    scores: np.ndarray, *, clip: float = 3.0, min_valid: int = 10
) -> np.ndarray:
    """Row-wise causal cross-sectional z-score with winsorization at ``[-clip, clip]``."""
    out = np.full_like(scores, np.nan, dtype=float)
    for t in range(scores.shape[0]):
        row = scores[t]
        fin = np.isfinite(row)
        if int(np.sum(fin)) < min_valid:
            continue
        vals = row[fin]
        med = float(np.median(vals))
        mad = float(np.median(np.abs(vals - med)))
        # Robust scale blended with std so flat distributions don't blow up
        std = float(np.std(vals, ddof=1))
        scale = max(1e-9, 0.5 * std + 0.5 * (1.4826 * mad if mad > 1e-9 else std))
        z = np.clip((vals - float(np.mean(vals))) / scale, -clip, clip)
        out[t, fin] = z
    return out


@dataclass(slots=True)
class CausalFeatureCache:
    """Precomputed strictly causal ``(T, N)`` feature matrices derived from ``AlignedPanel``."""

    ret_5d: np.ndarray
    ret_10d: np.ndarray
    ret_21d: np.ndarray
    ret_63d: np.ndarray
    ret_126d: np.ndarray
    ret_252_21d: np.ndarray
    ret_126_10d: np.ndarray
    vol_20d: np.ndarray
    vol_63d: np.ndarray
    downside_semidev_63d: np.ndarray
    sma20: np.ndarray
    ema20: np.ndarray
    sma50: np.ndarray
    sma200: np.ndarray
    atr14: np.ndarray
    atr63: np.ndarray
    rsi14: np.ndarray
    adx14: np.ndarray
    er20: np.ndarray
    r2_63: np.ndarray
    slope_63_ann: np.ndarray
    fip_126_10: np.ndarray
    sec_ret_21d: np.ndarray
    sec_ret_63d: np.ndarray
    sec_vol_63d: np.ndarray
    bench_ret_20d: np.ndarray
    bench_ret_21d: np.ndarray
    bench_ret_63d: np.ndarray
    d_breadth_20d: np.ndarray
    high_20d: np.ndarray
    low_20d: np.ndarray
    high_5d: np.ndarray
    low_5d: np.ndarray
    vol_ratio_5_63: np.ndarray
    vol_ratio_5_20: np.ndarray
    median_rupee_vol_20d: np.ndarray
    bar_dir_5d: np.ndarray
    resid_mom_126_10: np.ndarray


def _rolling_mean(arr: np.ndarray, window: int) -> np.ndarray:
    t_len, n_sym = arr.shape
    out = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len < window:
        return out
    win = sliding_window_view(arr, window, axis=0)  # (T - W + 1, N, W)
    fin = np.all(np.isfinite(win), axis=2)
    means = np.mean(np.where(fin[:, :, None], win, 0.0), axis=2)
    out[window - 1 :] = np.where(fin, means, np.nan)
    return out


def _rolling_std(arr: np.ndarray, window: int) -> np.ndarray:
    t_len, n_sym = arr.shape
    out = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len < window:
        return out
    win = sliding_window_view(arr, window, axis=0)
    fin = np.all(np.isfinite(win), axis=2)
    stds = np.std(np.where(fin[:, :, None], win, 0.0), axis=2, ddof=1)
    out[window - 1 :] = np.where(fin, stds, np.nan)
    return out


def _rolling_max(arr: np.ndarray, window: int) -> np.ndarray:
    t_len, n_sym = arr.shape
    out = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len < window:
        return out
    win = sliding_window_view(arr, window, axis=0)
    fin = np.all(np.isfinite(win), axis=2)
    vals = np.max(np.where(fin[:, :, None], win, -1e12), axis=2)
    out[window - 1 :] = np.where(fin, vals, np.nan)
    return out


def _rolling_min(arr: np.ndarray, window: int) -> np.ndarray:
    t_len, n_sym = arr.shape
    out = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len < window:
        return out
    win = sliding_window_view(arr, window, axis=0)
    fin = np.all(np.isfinite(win), axis=2)
    vals = np.min(np.where(fin[:, :, None], win, 1e12), axis=2)
    out[window - 1 :] = np.where(fin, vals, np.nan)
    return out


def _pct_return(cl: np.ndarray, lookback: int, skip: int = 0) -> np.ndarray:
    t_len, n_sym = cl.shape
    out = np.full((t_len, n_sym), np.nan, dtype=float)
    total = lookback + skip
    if t_len <= total:
        return out
    num = cl[total - skip : t_len - skip] if skip > 0 else cl[total:]
    den = cl[: t_len - total]
    ok = (den > 0) & (num > 0) & np.isfinite(den) & np.isfinite(num)
    out[total:] = np.where(ok, num / np.where(den > 0, den, 1.0) - 1.0, np.nan)
    return out


def build_feature_cache(panel: AlignedPanel) -> CausalFeatureCache:
    """Compute all causal features across ``(T, N)`` in vectorized NumPy."""
    cl = panel.close
    op = panel.open
    hi = panel.high
    lo = panel.low
    vol = panel.volume
    cret = panel.close_ret
    t_len, n_sym = cl.shape

    ret_5d = _pct_return(cl, 5)
    ret_10d = _pct_return(cl, 10)
    ret_21d = _pct_return(cl, 21)
    ret_63d = _pct_return(cl, 63)
    ret_126d = _pct_return(cl, 126)
    ret_252_21d = _pct_return(cl, 231, skip=21)  # 12-1m: C[t-21]/C[t-252] - 1
    ret_126_10d = _pct_return(cl, 116, skip=10)  # 6-0.5m: C[t-10]/C[t-126] - 1

    vol_20d = _rolling_std(cret, 20) * math.sqrt(252.0)
    vol_63d = _rolling_std(cret, 63) * math.sqrt(252.0)

    # Causal downside semideviation (63d negative returns RMS annualized)
    neg_sq = np.where(np.isfinite(cret) & (cret < 0.0), cret**2, 0.0)
    downside_semidev_63d = np.sqrt(np.maximum(0.0, _rolling_mean(neg_sq, 63))) * math.sqrt(252.0)

    sma20 = _rolling_mean(cl, 20)
    sma50 = _rolling_mean(cl, 50)
    sma200 = _rolling_mean(cl, 200)

    # Causal EMA20 initialized cleanly once finite
    alpha_20 = 2.0 / 21.0
    ema20 = np.full_like(cl, np.nan)
    for j in range(n_sym):
        cur = float("nan")
        for t in range(t_len):
            val = float(cl[t, j])
            if not math.isfinite(val):
                continue
            cur = val if not math.isfinite(cur) else (alpha_20 * val + (1.0 - alpha_20) * cur)
            ema20[t, j] = cur

    # True range & ATR14 / ATR63
    tr = np.full((t_len, n_sym), np.nan, dtype=float)
    tr[0] = hi[0] - lo[0]
    prev_c = cl[:-1]
    tr_tail = np.maximum(
        hi[1:] - lo[1:],
        np.maximum(np.abs(hi[1:] - prev_c), np.abs(lo[1:] - prev_c)),
    )
    tr[1:] = tr_tail
    atr14 = _rolling_mean(tr, 14)
    atr63 = _rolling_mean(tr, 63)

    # Causal Wilder RSI14
    rsi14 = np.full((t_len, n_sym), 50.0, dtype=float)
    deltas = np.diff(cl, axis=0)
    gains = np.where(np.isfinite(deltas) & (deltas > 0), deltas, 0.0)
    losses = np.where(np.isfinite(deltas) & (deltas < 0), -deltas, 0.0)
    if t_len > 15:
        avg_g = np.mean(gains[:14], axis=0)
        avg_l = np.mean(losses[:14], axis=0)
        for t in range(15, t_len):
            avg_g = (avg_g * 13.0 + gains[t - 1]) / 14.0
            avg_l = (avg_l * 13.0 + losses[t - 1]) / 14.0
            rs = np.where(avg_l > 1e-12, avg_g / np.maximum(avg_l, 1e-12), 100.0)
            rsi14[t] = np.where(avg_l > 1e-12, 100.0 - 100.0 / (1.0 + rs), 100.0)

    # Causal ADX14 proxy (rolling 14d DX average)
    adx14 = np.full((t_len, n_sym), 0.0, dtype=float)
    if t_len > 30:
        up_m = np.zeros((t_len, n_sym), dtype=float)
        dn_m = np.zeros((t_len, n_sym), dtype=float)
        up_diff = hi[1:] - hi[:-1]
        dn_diff = lo[:-1] - lo[1:]
        up_m[1:] = np.where((up_diff > dn_diff) & (up_diff > 0), up_diff, 0.0)
        dn_m[1:] = np.where((dn_diff > up_diff) & (dn_diff > 0), dn_diff, 0.0)
        tr_14 = _rolling_mean(tr, 14) * 14.0
        p_14 = _rolling_mean(up_m, 14) * 14.0
        m_14 = _rolling_mean(dn_m, 14) * 14.0
        p_di = np.where(tr_14 > 1e-9, 100.0 * p_14 / np.maximum(tr_14, 1e-9), 0.0)
        m_di = np.where(tr_14 > 1e-9, 100.0 * m_14 / np.maximum(tr_14, 1e-9), 0.0)
        denom = p_di + m_di
        dx = np.where(denom > 1e-9, 100.0 * np.abs(p_di - m_di) / np.maximum(denom, 1e-9), 0.0)
        adx14 = np.nan_to_num(_rolling_mean(dx, 14), nan=0.0)

    # Kaufman efficiency ratio (20d)
    er20 = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len > 21:
        abs_step = np.abs(np.diff(cl, axis=0))
        path20 = np.zeros((t_len, n_sym), dtype=float)
        path20[1:] = abs_step
        path_sum = _rolling_mean(path20, 20) * 20.0
        net20 = np.abs(cl[20:] - cl[:-20])
        p_tail = path_sum[20:]
        er20[20:] = np.where(p_tail > 1e-9, net20 / np.maximum(p_tail, 1e-9), 0.0)

    # Vectorized log_R2_63 and annualized log slope
    r2_63 = np.full((t_len, n_sym), np.nan, dtype=float)
    slope_63_ann = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len >= 63:
        x = np.arange(63, dtype=float) - 31.0
        ss_xx = float(np.sum(x**2))
        log_c = np.log(np.where(cl > 0, cl, 1.0))
        win_lc = sliding_window_view(log_c, 63, axis=0)  # (T-62, N, 63)
        win_ok = np.all(sliding_window_view((cl > 0) & np.isfinite(cl), 63, axis=0), axis=2)
        y_mean = np.mean(win_lc, axis=2, keepdims=True)
        yc = win_lc - y_mean
        slope = np.einsum("tnk,k->tn", yc, x) / ss_xx
        y_hat_c = slope[:, :, None] * x[None, None, :]
        ss_tot = np.sum(yc**2, axis=2)
        ss_res = np.sum((yc - y_hat_c) ** 2, axis=2)
        r2_raw = np.where(ss_tot > 1e-12, 1.0 - ss_res / np.maximum(ss_tot, 1e-12), 0.0)
        r2_63[62:] = np.where(win_ok, np.clip(r2_raw, 0.0, 1.0), np.nan)
        slope_63_ann[62:] = np.where(win_ok, slope * 252.0 * 100.0, np.nan)

    # Frog-in-the-Pan path smoothness over [t-125..t-10] (116 bars)
    fip_126_10 = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len >= 127:
        pos_ind = np.where(np.isfinite(cret), (cret > 0).astype(float), np.nan)
        neg_ind = np.where(np.isfinite(cret), (cret < 0).astype(float), np.nan)
        pos_mean = _rolling_mean(pos_ind, 116)
        neg_mean = _rolling_mean(neg_ind, 116)
        fip_126_10[126:] = pos_mean[116 : t_len - 10] - neg_mean[116 : t_len - 10]

    # Causal LOO sector cumulative returns & vol (compounded from panel.sector_loo_ret)
    sec_log1p = np.log1p(np.clip(np.nan_to_num(panel.sector_loo_ret, nan=0.0), -0.5, 0.5))
    sec_ret_21d = np.expm1(_rolling_mean(sec_log1p, 21) * 21.0)
    sec_ret_63d = np.expm1(_rolling_mean(sec_log1p, 63) * 63.0)
    sec_vol_63d = _rolling_std(panel.sector_loo_ret, 63) * math.sqrt(252.0)

    # Benchmark 20d / 21d / 63d returns & 20d breadth change
    bc = panel.bench_close
    bench_ret_20d = np.full(t_len, np.nan, dtype=float)
    bench_ret_21d = np.full(t_len, np.nan, dtype=float)
    bench_ret_63d = np.full(t_len, np.nan, dtype=float)
    if t_len > 20:
        bench_ret_20d[20:] = bc[20:] / bc[:-20] - 1.0
    if t_len > 21:
        bench_ret_21d[21:] = bc[21:] / bc[:-21] - 1.0
    if t_len > 63:
        bench_ret_63d[63:] = bc[63:] / bc[:-63] - 1.0

    d_breadth_20d = np.full(t_len, np.nan, dtype=float)
    if t_len > 20:
        d_breadth_20d[20:] = panel.breadth_above_sma50[20:] - panel.breadth_above_sma50[:-20]

    high_20d = _rolling_max(hi, 20)
    low_20d = _rolling_min(lo, 20)
    high_5d = _rolling_max(hi, 5)
    low_5d = _rolling_min(lo, 5)

    vol_5d = _rolling_mean(vol, 5)
    vol_20m = _rolling_mean(vol, 20)
    vol_63m = _rolling_mean(vol, 63)
    vol_ratio_5_63 = np.log((np.maximum(vol_5d, 0.0) + 1.0) / (np.maximum(vol_63m, 0.0) + 1.0))
    vol_ratio_5_20 = (vol_5d + 1.0) / (vol_20m + 1.0)

    rupee_vol = cl * vol
    median_rupee_vol_20d = np.full((t_len, n_sym), np.nan, dtype=float)
    if t_len >= 20:
        win_rv = sliding_window_view(rupee_vol, 20, axis=0)
        median_rupee_vol_20d[19:] = np.median(win_rv, axis=2)

    rng = np.maximum(hi - lo, 1e-6)
    clv_day = (cl - op) / rng
    bar_dir_5d = _rolling_mean(clv_day, 5)

    # Vectorized 126d rolling 2-factor OLS [1, bench_ret, sec_loo_ret] residual momentum
    # Skips last 10 trading days ([t-125..t-10], 116 observations) to eliminate ST reversal drag.
    resid_mom_126_10 = np.full((t_len, n_sym), np.nan, dtype=float)
    eye3 = 1e-7 * np.eye(3, dtype=float)
    for t in range(126, t_len):
        rb = panel.bench_ret[t - 125 : t + 1]
        if np.any(~np.isfinite(rb)):
            continue
        rs = panel.sector_loo_ret[t - 125 : t + 1, :]
        ry = cret[t - 125 : t + 1, :]
        ok_stocks = np.all(np.isfinite(ry), axis=0) & np.all(np.isfinite(rs), axis=0)
        if not np.any(ok_stocks):
            continue
        idx_ok = np.where(ok_stocks)[0]
        k_n = len(idx_ok)
        X = np.ones((k_n, 126, 3), dtype=float)
        X[:, :, 1] = rb[None, :]
        X[:, :, 2] = rs[:, idx_ok].T
        Y = ry[:, idx_ok].T  # (k_n, 126)
        XtX = np.einsum("nki,nkj->nij", X, X) + eye3[None, :, :]
        Xty = np.einsum("nki,nk->ni", X, Y)
        betas = np.linalg.solve(XtX, Xty[:, :, None])[:, :, 0]
        res = Y - np.einsum("nki,ni->nk", X, betas)
        res_core = res[:, :-10]  # length 116
        r_std = np.std(res_core, axis=1, ddof=1)
        r_sharpe = np.sum(res_core, axis=1) / (r_std * math.sqrt(res_core.shape[1]) + 1e-8)
        resid_mom_126_10[t, idx_ok] = r_sharpe

    return CausalFeatureCache(
        ret_5d=ret_5d,
        ret_10d=ret_10d,
        ret_21d=ret_21d,
        ret_63d=ret_63d,
        ret_126d=ret_126d,
        ret_252_21d=ret_252_21d,
        ret_126_10d=ret_126_10d,
        vol_20d=vol_20d,
        vol_63d=vol_63d,
        downside_semidev_63d=downside_semidev_63d,
        sma20=sma20,
        ema20=ema20,
        sma50=sma50,
        sma200=sma200,
        atr14=atr14,
        atr63=atr63,
        rsi14=rsi14,
        adx14=adx14,
        er20=er20,
        r2_63=r2_63,
        slope_63_ann=slope_63_ann,
        fip_126_10=fip_126_10,
        sec_ret_21d=sec_ret_21d,
        sec_ret_63d=sec_ret_63d,
        sec_vol_63d=sec_vol_63d,
        bench_ret_20d=bench_ret_20d,
        bench_ret_21d=bench_ret_21d,
        bench_ret_63d=bench_ret_63d,
        d_breadth_20d=d_breadth_20d,
        high_20d=high_20d,
        low_20d=low_20d,
        high_5d=high_5d,
        low_5d=low_5d,
        vol_ratio_5_63=vol_ratio_5_63,
        vol_ratio_5_20=vol_ratio_5_20,
        median_rupee_vol_20d=median_rupee_vol_20d,
        bar_dir_5d=bar_dir_5d,
        resid_mom_126_10=resid_mom_126_10,
    )


# ---------------------------------------------------------------------------
# Hypothesis Specifications (A–J + 5 Phase 3 Baselines)
# ---------------------------------------------------------------------------

HYPOTHESIS_SPECS: dict[str, AlphaHypothesisSpec] = {
    "H01_CS_MOM_12_1": AlphaHypothesisSpec(
        hypothesis_id="H01_CS_MOM_12_1",
        name="Vol-Scaled 12-1m Cross-Sectional Momentum",
        category=HypothesisCategory.CROSS_SECTIONAL_MOMENTUM,
        economic_rationale=(
            "Underreaction to medium-term fundamental cash-flow news and institutional "
            "herding create persistence over 3–12 months once the 1-month short-term "
            "microstructure reversal month is skipped (Jegadeesh & Titman 1993; Barroso 2015)."
        ),
        feature_definition="z((C[t-21]/C[t-252] - 1) / max(vol_63d[t], 0.08))",
        data_requirements=">= 253 daily adjusted closes per stock",
        expected_direction="POSITIVE (Higher past vol-scaled 12-1m winners outperform losers)",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "Momentum crashes at sharp bear-to-bull inflection rebounds (e.g. Q2 2020) "
            "or prolonged sideways/rotational NSE markets."
        ),
        indian_market_suitability=(
            "High institutional ownership in Nifty 75 supports trend drift, but ~0.60% CNC "
            "round-trip costs require monthly (20-30d) holding horizons."
        ),
    ),
    "H02_CS_MOM_6_1_FIP": AlphaHypothesisSpec(
        hypothesis_id="H02_CS_MOM_6_1_FIP",
        name="Frog-in-the-Pan Smooth 6m Momentum",
        category=HypothesisCategory.CROSS_SECTIONAL_MOMENTUM,
        economic_rationale=(
            "Limited investor attention causes gradual, high-hit-rate upward trends to "
            "underreact more severely than lumpy jump-driven winners (Da, Gurun & Warachka 2014)."
        ),
        feature_definition=(
            "z((C[t-10]/C[t-126] - 1) / max(vol_63d[t], 0.08)) adjusted by "
            "0.5 * z(sign(ret) * (%pos_days - %neg_days)_[t-125..t-10])"
        ),
        data_requirements=">= 127 daily closes per stock",
        expected_direction="POSITIVE (Smooth high-frequency winners outperform choppy jump stocks)",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "Sharp macro regime shifts or earnings-gap rallies where discrete jumps persist."
        ),
        indian_market_suitability=(
            "Moderate turnover; reduces noise chasing relative to raw 21d/63d winners."
        ),
    ),
    "H03_RESID_MOM_CAPM_SEC": AlphaHypothesisSpec(
        hypothesis_id="H03_RESID_MOM_CAPM_SEC",
        name="Market + Sector Residual Momentum (126d-10d)",
        category=HypothesisCategory.RESIDUAL_MOMENTUM,
        economic_rationale=(
            "Standard price momentum inherits time-varying market beta and sector factor "
            "crowding. Isolating idiosyncratic return drift orthogonal to ^NSEI and causal "
            "LOO sector peers removes beta crash risk (Blitz, Huij & Martens 2011)."
        ),
        feature_definition=(
            "sum(e[t-125..t-10]) / (std(e) * sqrt(116)) from causal 126d OLS on [1, Mkt, SecLOO]"
        ),
        data_requirements=">= 127 daily stock, ^NSEI, and LOO peer sector returns",
        expected_direction="POSITIVE (High idiosyncratic residual drift outperforms)",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "When stock alpha is dominated entirely by macro liquidity waves or very small sectors."
        ),
        indian_market_suitability=(
            "Especially relevant in NSE where Banking/IT/Energy dominate index beta."
        ),
    ),
    "H04_ST_REVERSAL_5D": AlphaHypothesisSpec(
        hypothesis_id="H04_ST_REVERSAL_5D",
        name="5-Day Liquidity-Screened Short-Term Reversal",
        category=HypothesisCategory.SHORT_TERM_REVERSAL,
        economic_rationale=(
            "Temporary liquidity imbalances and panic selling over 1–5 sessions push prices "
            "below value, reverting once dealer inventory absorbs flow (Jegadeesh 1990)."
        ),
        feature_definition=(
            "-(C[t]/C[t-5] - 1) / max(vol_20d[t], 0.08) gated to 20d median rupee vol >= ₹20Cr; "
            "strictly next-open O[t+1] execution"
        ),
        data_requirements=">= 25 daily OHLCV bars; rupee liquidity >= ₹20 Cr",
        expected_direction="POSITIVE (Recent 5d laggards rebound relative to recent 5d winners)",
        evaluation_horizons=HORIZONS,
        primary_horizon=5,
        failure_conditions=(
            "Earnings downgrades or structural breakdowns; ~0.60% CNC fee + DP charge + next-open "
            "gap slippage frequently consumes 5-day mean reversion gross spread."
        ),
        indian_market_suitability=(
            "Economically fragile under Upstox CNC fees (~60 bps/round-trip) + next-open lag."
        ),
    ),
    "H05_SECTOR_ROTATION": AlphaHypothesisSpec(
        hypothesis_id="H05_SECTOR_ROTATION",
        name="Causal LOO Sector Leadership & Acceleration",
        category=HypothesisCategory.SECTOR_ROTATION,
        economic_rationale=(
            "Macro and credit cycles in India rotate institutional flows across sectors "
            "(PSUs/Infra -> IT/Pharma -> Banking). Peer sector strength predicts continuation "
            "(Moskowitz & Grinblatt 1999)."
        ),
        feature_definition=(
            "0.65 * z(sec_ret_63d / max(sec_vol_63d, 0.08)) "
            "+ 0.35 * z(sec_ret_21d - sec_ret_63d/3)"
        ),
        data_requirements=">= 64 daily LOO peer sector returns",
        expected_direction=(
            "POSITIVE (Stocks in leading, accelerating sectors outperform lagging sectors)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "By construction cannot rank within sectors (sector-neutral IC ~ 0); vulnerable "
            "to abrupt macro policy/rate pivots."
        ),
        indian_market_suitability=(
            "Captures Indian sector rotations well with low turnover; weak short-horizon alpha."
        ),
    ),
    "H06_VOL_COMPRESSION_BREAK": AlphaHypothesisSpec(
        hypothesis_id="H06_VOL_COMPRESSION_BREAK",
        name="Volatility Compression + Bullish Release",
        category=HypothesisCategory.VOLATILITY_COMPRESSION,
        economic_rationale=(
            "Periods of narrow ATR compression (ATR14 << ATR63) reflect equilibrium accumulation; "
            "expansion paired with close near 5d high signals directional release."
        ),
        feature_definition=(
            "0.55 * z(-(ATR14/ATR63)) + 0.45 * z(((C - L5)/max(H5-L5, eps) - 0.5) * (C > SMA50))"
        ),
        data_requirements=">= 64 daily OHLC bars",
        expected_direction=(
            "POSITIVE (Compressed coils breaking upward above SMA50 expand positively)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=10,
        failure_conditions=(
            "Low-volatility value traps or false breakouts in range-bound indices."
        ),
        indian_market_suitability=(
            "Moderate turnover; requires directional filter to avoid dead sideways stocks."
        ),
    ),
    "H07_REL_VOL_PARTICIPATION": AlphaHypothesisSpec(
        hypothesis_id="H07_REL_VOL_PARTICIPATION",
        name="Signed Abnormal Volume Participation",
        category=HypothesisCategory.RELATIVE_VOLUME,
        economic_rationale=(
            "Institutional accumulation vs. distribution reveals conviction via abnormal 5d/63d "
            "volume surges weighted by close location (C-O)/(H-L) (Lee & Swaminathan 2000)."
        ),
        feature_definition="log((vol_5d + 1)/(vol_63d + 1)) * mean_5d((C - O) / max(H - L, eps))",
        data_requirements=">= 64 daily OHLCV bars",
        expected_direction=(
            "POSITIVE (High-volume accumulation candles continue; distribution lags)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=10,
        failure_conditions=(
            "Index-rebalance or expiry spikes unrelated to flow; rapid decay after 5–10d."
        ),
        indian_market_suitability=(
            "NSE F&O expiry weeks create noisy volume spikes without delivery follow-through."
        ),
    ),
    "H08_BREADTH_DIVERGENCE": AlphaHypothesisSpec(
        hypothesis_id="H08_BREADTH_DIVERGENCE",
        name="Breadth-Divergence Conditional Quality & Reclaim",
        category=HypothesisCategory.BREADTH_DIVERGENCE,
        economic_rationale=(
            "When index returns diverge from universe breadth (% > SMA50), fragile narrow "
            "rallies favor resilient low-beta quality leaders, whereas positive breadth thrusts "
            "favor early breadth reclaimers."
        ),
        feature_definition=(
            "Regime-conditional blend based on 20d breadth change vs ^NSEI return: "
            "div < 0 => resilient quality (SMA50+low vol); div >= 0 => RS reclaimers"
        ),
        data_requirements="Universe SMA50 breadth + ^NSEI 20d return + stock 21d RS & vol",
        expected_direction=(
            "POSITIVE (Adaptive alignment with breadth participation beats unconditioned chase)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "Prolonged narrow mega-cap melt-ups where the biggest index weights carry Nifty."
        ),
        indian_market_suitability=(
            "2019 & late-2024 India showed severe breadth divergences between Nifty 50 and NSE."
        ),
    ),
    "H09_UPTREND_DISLOCATION_MR": AlphaHypothesisSpec(
        hypothesis_id="H09_UPTREND_DISLOCATION_MR",
        name="Structural Uptrend Pullback Dislocation",
        category=HypothesisCategory.MEAN_REVERSION,
        economic_rationale=(
            "Temporary pullbacks below EMA20 inside confirmed secular uptrends (C > SMA200, "
            "non-extreme vol) offer favorable entry asymmetry without catching falling knives."
        ),
        feature_definition="-((C - EMA20) / ATR14) gated to (C > SMA200 & vol_20d < p90)",
        data_requirements=">= 200 daily OHLC bars",
        expected_direction=(
            "POSITIVE (Moderately oversold healthy uptrend stocks bounce toward mean)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=10,
        failure_conditions=(
            "Bear market transitions where C > SMA200 breaks down right after entry."
        ),
        indian_market_suitability=(
            "Lower crash risk than unconditioned reversal, though 10d CNC faces ~60 bps hurdle."
        ),
    ),
    "H10_TREND_PERSIST_EXHAUST": AlphaHypothesisSpec(
        hypothesis_id="H10_TREND_PERSIST_EXHAUST",
        name="Orderly Trend Persistence Minus Parabolic Exhaustion",
        category=HypothesisCategory.TREND_PERSISTENCE_EXHAUSTION,
        economic_rationale=(
            "Combines path efficiency (Kaufman ER20 * R^2_63) with a penalty for parabolic "
            "ATR extension above SMA50 and overbought RSI > 72, directly testing Phase 3.6's "
            "finding that chased momentum entries lose."
        ),
        feature_definition=(
            "z(ER20*R2_63*sign(slope_63)) - "
            "0.75*z(max(0, (C-SMA50)/ATR14 - 2.5) + max(0, RSI14-72)/20)"
        ),
        data_requirements=">= 64 daily OHLC bars",
        expected_direction=(
            "POSITIVE (Smooth unextended trends outperform parabolic exhausted spikes)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "High-momentum mania rallies where extended stocks continue accelerating."
        ),
        indian_market_suitability=(
            "Directly counters retail/momentum chasing common in Indian mid/large-caps."
        ),
    ),
    "H11_INTERACT_REGIME_RESID_VOL": AlphaHypothesisSpec(
        hypothesis_id="H11_INTERACT_REGIME_RESID_VOL",
        name="Regime-Conditioned Residual Mom x Sector x Low-Vol",
        category=HypothesisCategory.MULTI_FACTOR_INTERACTION,
        economic_rationale=(
            "Explicit non-linear interaction: deploy residual momentum + sector leadership with "
            "a low-vol penalty in constructive regimes; rotate into low-vol + pullback defense "
            "during HIGH_VOL_STRESS or BEAR_DOWNTREND."
        ),
        feature_definition=(
            "BULL/CHOPPY: 0.5*z(resid_mom) + 0.3*z(sector_rot) - 0.2*z(vol_63d); "
            "STRESS/BEAR: -0.6*z(vol_63d) + 0.4*z(uptrend_mr)"
        ),
        data_requirements="Panel regime, residual mom, LOO sector rotation, 63d vol, EMA20/SMA200",
        expected_direction=(
            "POSITIVE (Adaptive regime tilt stabilizes drawdown across bull and bear cycles)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "Lagging regime transitions or V-shaped crash recoveries (April 2020)."
        ),
        indian_market_suitability=(
            "Fits CNC delivery turnover constraints well via 20-30d holding periods."
        ),
    ),
    "H12_LOW_VOL_QUALITY_TILT": AlphaHypothesisSpec(
        hypothesis_id="H12_LOW_VOL_QUALITY_TILT",
        name="Defensive Low-Volatility & Low-Downside Tilt",
        category=HypothesisCategory.MULTI_FACTOR_INTERACTION,
        economic_rationale=(
            "Leverage aversion and lottery-ticket chasing in retail-heavy equities cause "
            "low-volatility, low-downside-risk stocks to earn superior risk-adjusted returns "
            "(Baker, Bradley & Wurgler 2011; Betting Against Beta)."
        ),
        feature_definition="-0.6 * z(vol_63d) - 0.4 * z(downside_semidev_63d)",
        data_requirements=">= 64 daily close returns",
        expected_direction=(
            "POSITIVE (Lower-risk, lower-semideviation stocks beat on Sharpe & choppy regimes)"
        ),
        evaluation_horizons=HORIZONS,
        primary_horizon=30,
        failure_conditions=("High-beta junk rallies coming out of major bear bottoms."),
        indian_market_suitability=(
            "Very low portfolio turnover => minimal Upstox CNC fee drag (~100-150 bps/year)."
        ),
    ),
    # --- Existing Phase 3 Baseline Proxies (for Section 7 direct comparison) ---
    "B01_P3_MOMENTUM_CONT": AlphaHypothesisSpec(
        hypothesis_id="B01_P3_MOMENTUM_CONT",
        name="[Baseline] Phase 3 Momentum Continuation",
        category=HypothesisCategory.PHASE3_BASELINE,
        economic_rationale=(
            "Phase 3 momentum continuation scoring proxy "
            "(R^2_63 + slope_63 + ret_21d + SMA stack)."
        ),
        feature_definition=(
            "z(0.5*slope_63*R2_63 + 0.3*ret_21d + 0.2*ret_63d) + SMA stack alignment"
        ),
        data_requirements=">= 200 daily closes",
        expected_direction="POSITIVE",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions=(
            "Late-cycle extended entries & sideways churn (observed in Phase 3.5/3.6)."
        ),
        indian_market_suitability="Benchmark Phase 3 baseline.",
        is_phase3_baseline=True,
    ),
    "B02_P3_REL_STRENGTH": AlphaHypothesisSpec(
        hypothesis_id="B02_P3_REL_STRENGTH",
        name="[Baseline] Phase 3 Relative Strength Rotation",
        category=HypothesisCategory.PHASE3_BASELINE,
        economic_rationale=(
            "Phase 3 RS rotation proxy (21d/63d excess vs Nifty + 21d excess vs LOO sector)."
        ),
        feature_definition=(
            "z(0.5*(ret_21d-bench_21d) + 0.3*(ret_63d-bench_63d) + 0.2*(ret_21d-sec_21d))"
        ),
        data_requirements=">= 64 daily closes",
        expected_direction="POSITIVE",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions="High 0.716 overlap with B01_P3_MOMENTUM_CONT in Phase 3.6 audit.",
        indian_market_suitability="Benchmark Phase 3 baseline.",
        is_phase3_baseline=True,
    ),
    "B03_P3_BREAKOUT": AlphaHypothesisSpec(
        hypothesis_id="B03_P3_BREAKOUT",
        name="[Baseline] Phase 3 20d Breakout Confirmation",
        category=HypothesisCategory.PHASE3_BASELINE,
        economic_rationale=(
            "Phase 3 breakout proxy (20d range position + 5d/20d volume surge above SMA50)."
        ),
        feature_definition=(
            "z((C-low_20d)/max(high_20d-low_20d,eps) + 0.4*log(vol_5_20)) gated C>SMA50"
        ),
        data_requirements=">= 50 daily OHLCV bars",
        expected_direction="POSITIVE",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions="False breakouts in choppy regimes & high turnover.",
        indian_market_suitability="Benchmark Phase 3 baseline.",
        is_phase3_baseline=True,
    ),
    "B04_P3_MEAN_REVERSION": AlphaHypothesisSpec(
        hypothesis_id="B04_P3_MEAN_REVERSION",
        name="[Baseline] Phase 3 RSI Pullback Mean Reversion",
        category=HypothesisCategory.PHASE3_BASELINE,
        economic_rationale=(
            "Phase 3 mean-reversion proxy (Wilder RSI14 oversold pullbacks when C > SMA200)."
        ),
        feature_definition="z((50 - RSI14) * (C > SMA200) - 10*(C <= SMA200))",
        data_requirements=">= 200 daily OHLC bars",
        expected_direction="POSITIVE",
        evaluation_horizons=HORIZONS,
        primary_horizon=10,
        failure_conditions="Small trade counts & weak short-horizon CNC fee coverage.",
        indian_market_suitability="Benchmark Phase 3 baseline.",
        is_phase3_baseline=True,
    ),
    "B05_P3_VOL_ADJ_TREND": AlphaHypothesisSpec(
        hypothesis_id="B05_P3_VOL_ADJ_TREND",
        name="[Baseline] Phase 3 Vol-Adjusted ADX Trend",
        category=HypothesisCategory.PHASE3_BASELINE,
        economic_rationale="Phase 3 vol-adjusted trend proxy (63d Sharpe * ADX14 trend strength).",
        feature_definition="z((ret_63d / max(vol_63d, 0.08)) * min(adx14 / 25.0, 2.0))",
        data_requirements=">= 64 daily OHLC bars",
        expected_direction="POSITIVE",
        evaluation_horizons=HORIZONS,
        primary_horizon=20,
        failure_conditions="Lags turning points.",
        indian_market_suitability="Benchmark Phase 3 baseline.",
        is_phase3_baseline=True,
    ),
}


def compute_all_hypothesis_scores(
    panel: AlignedPanel,
    cache: CausalFeatureCache | None = None,
) -> dict[str, np.ndarray]:
    """Compute strictly causal ``(T, N)`` cross-sectional scores for all 17 factors."""
    fc = cache or build_feature_cache(panel)
    cl = panel.close
    t_len, n_sym = cl.shape

    def _mask_warmup(raw: np.ndarray, min_t: int) -> np.ndarray:
        arr = raw.copy()
        arr[:min_t, :] = np.nan
        return cross_sectional_zscore(arr)

    scores: dict[str, np.ndarray] = {}

    # A. Cross-Sectional Momentum
    mom_12_1 = fc.ret_252_21d / np.maximum(fc.vol_63d, 0.08)
    scores["H01_CS_MOM_12_1"] = _mask_warmup(mom_12_1, 253)

    mom_6_1 = cross_sectional_zscore(
        np.where(
            np.arange(t_len)[:, None] >= 127, fc.ret_126_10d / np.maximum(fc.vol_63d, 0.08), np.nan
        )
    )
    fip_quality = cross_sectional_zscore(
        np.where(
            np.arange(t_len)[:, None] >= 127,
            np.sign(fc.ret_126_10d) * fc.fip_126_10,
            np.nan,
        )
    )
    scores["H02_CS_MOM_6_1_FIP"] = _mask_warmup(
        mom_6_1 + 0.5 * np.nan_to_num(fip_quality, nan=0.0), 127
    )

    # B. Residual Momentum
    scores["H03_RESID_MOM_CAPM_SEC"] = _mask_warmup(fc.resid_mom_126_10, 127)

    # C. Short-Term Reversal (strictly liquidity screened >= ₹20Cr)
    liq_ok = fc.median_rupee_vol_20d >= 2e8
    st_rev = np.where(liq_ok, -fc.ret_5d / np.maximum(fc.vol_20d, 0.08), np.nan)
    scores["H04_ST_REVERSAL_5D"] = _mask_warmup(st_rev, 25)

    # D. Sector Rotation & Leadership Persistence
    sec_sharpe = cross_sectional_zscore(fc.sec_ret_63d / np.maximum(fc.sec_vol_63d, 0.08))
    sec_accel = cross_sectional_zscore(fc.sec_ret_21d - fc.sec_ret_63d / 3.0)
    sec_raw = 0.65 * sec_sharpe + 0.35 * sec_accel
    scores["H05_SECTOR_ROTATION"] = _mask_warmup(sec_raw, 64)

    # E. Volatility Compression + Bullish Release
    atr_ratio = np.where(fc.atr63 > 1e-9, fc.atr14 / np.maximum(fc.atr63, 1e-9), np.nan)
    squeeze = cross_sectional_zscore(-atr_ratio)
    rng5 = np.maximum(fc.high_5d - fc.low_5d, 1e-6)
    clv5 = ((cl - fc.low_5d) / rng5 - 0.5) * np.where(cl > fc.sma50, 1.0, -0.5)
    rel_dir = cross_sectional_zscore(clv5 + np.clip(fc.ret_5d * 10.0, -1.0, 1.0))
    scores["H06_VOL_COMPRESSION_BREAK"] = _mask_warmup(0.55 * squeeze + 0.45 * rel_dir, 64)

    # F. Relative Volume & Unusual Participation
    vol_part = fc.vol_ratio_5_63 * fc.bar_dir_5d
    scores["H07_REL_VOL_PARTICIPATION"] = _mask_warmup(vol_part, 64)

    # G. Market Breadth Divergence (regime-conditioned stock quality vs reclaim)
    z_quality = cross_sectional_zscore(
        np.where(cl > fc.sma50, 1.0, -1.0)
        - 0.6 * np.nan_to_num(cross_sectional_zscore(fc.vol_63d), nan=0.0)
    )
    rs_reclaim = cross_sectional_zscore(
        (fc.ret_21d - fc.bench_ret_21d[:, None])
        + 0.5 * ((cl > fc.sma50) & (fc.ret_5d > 0)).astype(float)
    )
    breadth_out = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(64, t_len):
        db = float(fc.d_breadth_20d[t]) if math.isfinite(float(fc.d_breadth_20d[t])) else 0.0
        br_ret = float(fc.bench_ret_20d[t]) if math.isfinite(float(fc.bench_ret_20d[t])) else 0.0
        # Narrow rally or breadth deterioration: shift weight toward defensive resilient quality
        div = db - 2.0 * br_ret
        w_qual = 0.75 if div < -0.05 else (0.25 if db > 0.08 else 0.5)
        breadth_out[t] = w_qual * z_quality[t] + (1.0 - w_qual) * rs_reclaim[t]
    scores["H08_BREADTH_DIVERGENCE"] = _mask_warmup(breadth_out, 64)

    # H. Structural Uptrend Pullback Dislocation MR
    vol_p90 = np.full((t_len, 1), np.inf, dtype=float)
    for t in range(200, t_len):
        vrow = fc.vol_20d[t]
        vfin = vrow[np.isfinite(vrow)]
        if len(vfin) > 0:
            vol_p90[t, 0] = float(np.percentile(vfin, 90))
    above200 = (cl > fc.sma200) & np.isfinite(fc.sma200) & (fc.vol_20d <= vol_p90)
    disloc = -(cl - fc.ema20) / np.maximum(fc.atr14, 1e-6)
    mr_raw = np.where(above200, np.clip(disloc, -3.0, 4.0), -2.5)
    scores["H09_UPTREND_DISLOCATION_MR"] = _mask_warmup(mr_raw, 200)

    # I. Trend Persistence vs. Parabolic Exhaustion
    persist_raw = cross_sectional_zscore(
        fc.er20 * fc.r2_63 * np.sign(np.nan_to_num(fc.slope_63_ann, nan=0.0))
    )
    atr_ext = np.maximum(0.0, (cl - fc.sma50) / np.maximum(fc.atr14, 1e-6) - 2.5)
    rsi_ext = np.maximum(0.0, fc.rsi14 - 72.0) / 20.0
    exhaust_pen = cross_sectional_zscore(atr_ext + rsi_ext)
    scores["H10_TREND_PERSIST_EXHAUST"] = _mask_warmup(
        persist_raw - 0.75 * np.nan_to_num(exhaust_pen, nan=0.0), 64
    )

    # J1. Multi-Factor Regime-Conditioned Interaction (Resid Mom x Sector x LowVol / Defensive)
    z_resid = scores["H03_RESID_MOM_CAPM_SEC"]
    z_sec = scores["H05_SECTOR_ROTATION"]
    z_vol63 = cross_sectional_zscore(fc.vol_63d)
    z_mr = scores["H09_UPTREND_DISLOCATION_MR"]
    interact = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(200, t_len):
        reg = panel.regimes[t]
        if reg in ("BULL_TREND", "CHOPPY_SIDEWAYS"):
            # Sector leadership multiplier interaction when stock & sector both positive
            sec_boost = np.where((z_sec[t] > 0.0) & (z_resid[t] > 0.0), 0.25, 0.0)
            interact[t] = (
                0.50 * np.nan_to_num(z_resid[t], nan=0.0)
                + 0.30 * np.nan_to_num(z_sec[t], nan=0.0)
                - 0.20 * np.nan_to_num(z_vol63[t], nan=0.0)
                + sec_boost
            )
        else:
            interact[t] = -0.60 * np.nan_to_num(z_vol63[t], nan=0.0) + 0.40 * np.nan_to_num(
                z_mr[t], nan=0.0
            )
    scores["H11_INTERACT_REGIME_RESID_VOL"] = _mask_warmup(interact, 200)

    # J2. Defensive Low-Volatility & Low-Downside Tilt
    z_dsem = cross_sectional_zscore(fc.downside_semidev_63d)
    scores["H12_LOW_VOL_QUALITY_TILT"] = _mask_warmup(
        -0.60 * z_vol63 - 0.40 * np.nan_to_num(z_dsem, nan=0.0), 64
    )

    # --- Phase 3 Baselines ---
    stack_ok = (cl > fc.sma50) & (fc.sma50 > fc.sma200) & np.isfinite(fc.sma200)
    below_200 = (cl < fc.sma200) & np.isfinite(fc.sma200)
    b01_raw = (
        cross_sectional_zscore(
            0.5 * (fc.slope_63_ann / 100.0) * fc.r2_63 + 0.3 * fc.ret_21d + 0.2 * fc.ret_63d
        )
        + np.where(stack_ok, 0.5, 0.0)
        - np.where(below_200, 0.75, 0.0)
    )
    scores["B01_P3_MOMENTUM_CONT"] = _mask_warmup(b01_raw, 200)

    rs_raw = (
        0.5 * (fc.ret_21d - fc.bench_ret_21d[:, None])
        + 0.3 * (fc.ret_63d - fc.bench_ret_63d[:, None])
        + 0.2 * (fc.ret_21d - fc.sec_ret_21d)
    )
    scores["B02_P3_REL_STRENGTH"] = _mask_warmup(rs_raw, 64)

    rng20 = np.maximum(fc.high_20d - fc.low_20d, 1e-6)
    pos20 = (cl - fc.low_20d) / rng20
    brk_raw = np.where(
        cl > fc.sma50,
        pos20 + 0.35 * np.log(np.maximum(fc.vol_ratio_5_20, 0.1)),
        -1.0,
    )
    scores["B03_P3_BREAKOUT"] = _mask_warmup(brk_raw, 50)

    p3_mr = np.where(
        (cl > fc.sma200) & np.isfinite(fc.sma200),
        50.0 - fc.rsi14,
        -30.0,
    )
    scores["B04_P3_MEAN_REVERSION"] = _mask_warmup(p3_mr, 200)

    vat_raw = (fc.ret_63d / np.maximum(fc.vol_63d, 0.08)) * np.minimum(fc.adx14 / 25.0, 2.0)
    scores["B05_P3_VOL_ADJ_TREND"] = _mask_warmup(vat_raw, 64)

    return scores


ScorerHook = Callable[[AlignedPanel], dict[str, np.ndarray]]
