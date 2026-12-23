"""Overlap-controlled statistical inference and realistic Upstox CNC portfolio simulator.

Implements pure-NumPy statistical methods (zero external ML/stats libraries):
- Tie-aware Spearman rank correlation & rank autocorrelation
- Non-overlapping multi-offset stepped IC + Newey-West HAC t-statistics
- Benjamini-Hochberg FDR (q-values) & Holm-Bonferroni family-wise control
- Moving-block bootstrap 95% confidence intervals
- Incremental-turnover CNC portfolio simulator using exact ``CostModel.upstox_delivery()``
  (including ₹20+GST DP fee strictly on exited legs) + sector/market-neutral & L/S views.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from agents.alpha_research.contracts import (
    HorizonMetrics,
    PortfolioSimMetrics,
    RegimeSliceMetrics,
)
from agents.alpha_research.dataset import AlignedPanel
from backtesting.costs import CostModel


def _average_ranks(arr: np.ndarray) -> np.ndarray:
    """Compute average fractional ranks (1..N) for a finite 1-D vector."""
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    sorted_vals = arr[order]
    ranks = np.empty(n, dtype=float)
    if n <= 1 or bool(np.all(sorted_vals[1:] != sorted_vals[:-1])):
        ranks[order] = np.arange(1.0, n + 1.0, dtype=float)
        return ranks
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_vals[j] == sorted_vals[i]:
            j += 1
        avg_r = 0.5 * (i + j - 1) + 1.0
        for k in range(i, j):
            ranks[order[k]] = avg_r
        i = j
    return ranks


def spearman_rank_corr(x: np.ndarray, y: np.ndarray, *, min_valid: int = 10) -> float | None:
    """Tie-aware Spearman rank correlation ignoring NaN/Inf pairs."""
    fin = np.isfinite(x) & np.isfinite(y)
    if int(np.sum(fin)) < min_valid:
        return None
    xf = x[fin]
    yf = y[fin]
    rx = _average_ranks(xf)
    ry = _average_ranks(yf)
    rx_c = rx - np.mean(rx)
    ry_c = ry - np.mean(ry)
    denom = float(math.sqrt(float(np.sum(rx_c**2) * np.sum(ry_c**2))))
    if denom <= 1e-12:
        return None
    corr = float(np.sum(rx_c * ry_c) / denom)
    return corr if math.isfinite(corr) else None


def newey_west_tstat(series: np.ndarray, max_lag: int) -> tuple[float | None, float | None]:
    """Return ``(newey_west_tstat, two_sided_normal_p_value)`` with Bartlett weights."""
    vals = series[np.isfinite(series)]
    n = len(vals)
    if n < max(6, max_lag + 2):
        return None, None
    mean_v = float(np.mean(vals))
    xc = vals - mean_v
    gamma_0 = float(np.dot(xc, xc) / n)
    if gamma_0 <= 1e-18:
        return None, None
    eff_lag = max(0, min(int(max_lag), n - 3))
    var_lr = gamma_0
    for lag in range(1, eff_lag + 1):
        w = 1.0 - lag / (eff_lag + 1.0)
        gamma_k = float(np.dot(xc[lag:], xc[:-lag]) / n)
        var_lr += 2.0 * w * gamma_k
    # Finite-sample PSD variance floor prevents artificial SE collapse from negative lag covariances
    var_lr = max(var_lr, 0.25 * gamma_0, 1e-18)
    se = math.sqrt(var_lr / n)
    t_val = mean_v / se if se > 1e-18 else 0.0
    p_val = math.erfc(abs(t_val) / math.sqrt(2.0))
    return float(t_val), float(max(0.0, min(1.0, p_val)))


def benjamini_hochberg_fdr(p_values: dict[str, float]) -> dict[str, float]:
    """Exact Benjamini-Hochberg step-up adjusted FDR q-values in ``[0, 1]``."""
    valid = [(k, max(0.0, min(1.0, float(p)))) for k, p in p_values.items() if math.isfinite(p)]
    if not valid:
        return {}
    valid.sort(key=lambda item: item[1])
    m = len(valid)
    raw_q = [min(1.0, m * p / (rank + 1)) for rank, (_, p) in enumerate(valid)]
    adj_q = [0.0] * m
    running = 1.0
    for idx in range(m - 1, -1, -1):
        running = min(running, raw_q[idx])
        adj_q[idx] = running
    return {valid[idx][0]: float(adj_q[idx]) for idx in range(m)}


def holm_bonferroni(p_values: dict[str, float]) -> dict[str, float]:
    """Exact Holm-Bonferroni step-down family-wise adjusted p-values in ``[0, 1]``."""
    valid = [(k, max(0.0, min(1.0, float(p)))) for k, p in p_values.items() if math.isfinite(p)]
    if not valid:
        return {}
    valid.sort(key=lambda item: item[1])
    m = len(valid)
    adj: dict[str, float] = {}
    running = 0.0
    for idx, (k, p) in enumerate(valid):
        val = min(1.0, (m - idx) * p)
        running = max(running, val)
        adj[k] = float(running)
    return adj


def block_bootstrap_ci(
    series: np.ndarray,
    *,
    block_len: int = 10,
    n_boot: int = 1000,
    seed: int = 42,
) -> tuple[float | None, float | None]:
    """Deterministic circular moving-block bootstrap 95% CI for sample mean."""
    vals = series[np.isfinite(series)]
    n = len(vals)
    if n < 6:
        return None, None
    b_len = max(1, min(int(block_len), n))
    n_blocks = max(1, math.ceil(n / b_len))
    rng = np.random.default_rng(seed)
    ext = np.concatenate([vals, vals[: b_len - 1]]) if b_len > 1 else vals
    starts = rng.integers(0, n, size=(n_boot, n_blocks))
    offsets = np.arange(b_len, dtype=np.intp)
    idx = (starts[:, :, None] + offsets[None, None, :]).reshape(n_boot, n_blocks * b_len)[:, :n]
    means = np.mean(ext[idx], axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return float(lo), float(hi)


def _compute_profit_factor(returns: np.ndarray) -> float | None:
    vals = returns[np.isfinite(returns)]
    if len(vals) == 0:
        return None
    gross_win = float(np.sum(vals[vals > 0]))
    gross_loss = float(-np.sum(vals[vals < 0]))
    if gross_loss <= 1e-12:
        return None if gross_win <= 1e-12 else 999.0
    return float(gross_win / gross_loss)


def _max_drawdown_pct(period_returns: np.ndarray) -> float:
    vals = period_returns[np.isfinite(period_returns)]
    if len(vals) == 0:
        return 0.0
    eq = np.cumprod(1.0 + vals)
    peaks = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dds = (peaks - eq) / np.maximum(peaks, 1e-12)
    return float(np.max(dds) * 100.0) if len(dds) else 0.0


def batch_spearman_rows(
    x_mat: np.ndarray,
    y_mat: np.ndarray,
    *,
    min_valid: int = 10,
) -> np.ndarray:
    """Vectorized tie-aware row-wise Spearman rank correlation across ``(T, N)`` arrays."""
    t_len = x_mat.shape[0]
    valid = np.isfinite(x_mat) & np.isfinite(y_mat)
    counts = np.sum(valid, axis=1)
    out = np.full(t_len, np.nan, dtype=float)
    row_ok = counts >= min_valid
    if not np.any(row_ok):
        return out

    x_sub = np.where(valid[row_ok], x_mat[row_ok], np.nan)
    y_sub = np.where(valid[row_ok], y_mat[row_ok], np.nan)
    rx = pd.DataFrame(x_sub).rank(axis=1, method="average").to_numpy(dtype=float)
    ry = pd.DataFrame(y_sub).rank(axis=1, method="average").to_numpy(dtype=float)

    sub_counts = counts[row_ok].astype(float)
    rx_mean = np.nansum(rx, axis=1, keepdims=True) / sub_counts[:, None]
    ry_mean = np.nansum(ry, axis=1, keepdims=True) / sub_counts[:, None]
    rx_c = np.where(np.isfinite(rx), rx - rx_mean, 0.0)
    ry_c = np.where(np.isfinite(ry), ry - ry_mean, 0.0)

    num = np.sum(rx_c * ry_c, axis=1)
    denom = np.sqrt(np.sum(rx_c**2, axis=1) * np.sum(ry_c**2, axis=1))
    sub_corr = np.where(denom > 1e-12, num / np.maximum(denom, 1e-12), np.nan)
    out[row_ok] = sub_corr
    return out


def precompute_daily_ics(
    scores: np.ndarray,
    panel: AlignedPanel,
    horizon: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Precompute ``(raw_ic, mkt_neut_ic, sec_neut_ic, valid_cnt)`` across all ``T`` dates once."""
    fwd_raw = panel.fwd_ret[horizon]
    fwd_mkt = panel.fwd_mkt_neutral[horizon]
    fwd_sec = panel.fwd_sec_neutral[horizon]
    counts = np.sum(np.isfinite(scores) & np.isfinite(fwd_raw), axis=1)
    raw_ic = batch_spearman_rows(scores, fwd_raw, min_valid=10)
    mkt_ic = batch_spearman_rows(scores, fwd_mkt, min_valid=10)
    sec_ic = batch_spearman_rows(scores, fwd_sec, min_valid=10)
    return raw_ic, mkt_ic, sec_ic, counts


def evaluate_factor_ic(
    scores: np.ndarray,
    panel: AlignedPanel,
    split_name: str,
    split_mask: np.ndarray,
    horizon: int,
    *,
    precomputed_ics: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> HorizonMetrics:
    """Evaluate cross-sectional Spearman IC, non-overlap offsets, sector & regime stability."""
    fwd_raw = panel.fwd_ret[horizon]
    if precomputed_ics is None:
        raw_ic_all, mkt_ic_all, sec_ic_all, _ = precompute_daily_ics(scores, panel, horizon)
    else:
        raw_ic_all, mkt_ic_all, sec_ic_all, _ = precomputed_ics

    valid_t_used = [
        t
        for t in range(len(panel.dates))
        if bool(split_mask[t]) and math.isfinite(float(raw_ic_all[t]))
    ]

    if len(valid_t_used) < max(8, horizon):
        return HorizonMetrics(
            split_name=split_name,
            horizon_days=horizon,
            n_daily_dates=len(valid_t_used),
            n_non_overlap=0,
            mean_daily_ic=None,
            mean_non_overlap_ic=None,
            canonical_offset_ic=None,
            median_offset_tstat=None,
            newey_west_tstat=None,
            p_value_two_sided=None,
        )

    idx_arr = np.asarray(valid_t_used, dtype=np.intp)
    ic_arr = raw_ic_all[idx_arr]
    mkt_arr = mkt_ic_all[idx_arr]
    sec_arr = sec_ic_all[idx_arr]
    n_d = len(ic_arr)

    # Non-overlapping stepped IC across ALL horizon phase offsets
    offset_means: list[float] = []
    offset_tstats: list[float] = []
    for off in range(horizon):
        sub = ic_arr[off::horizon]
        if len(sub) >= 3:
            m = float(np.mean(sub))
            sd = float(np.std(sub, ddof=1))
            offset_means.append(m)
            t_s = m / (sd / math.sqrt(len(sub))) if sd > 1e-12 else 0.0
            offset_tstats.append(t_s)

    n_no = len(ic_arr[0::horizon])
    nw_t, p_val = newey_west_tstat(ic_arr, max_lag=max(1, horizon - 1))
    mkt_nw_t, _ = newey_west_tstat(mkt_arr, max_lag=max(1, horizon - 1))
    sec_nw_t, _ = newey_west_tstat(sec_arr, max_lag=max(1, horizon - 1))
    ci_lo, ci_hi = block_bootstrap_ci(ic_arr, block_len=horizon, n_boot=800, seed=42 + horizon)

    ic_std = float(np.std(ic_arr, ddof=1))
    ic_ir_daily = float(np.mean(ic_arr) / ic_std) if ic_std > 1e-12 else None

    # Rank autocorrelation at lag = horizon (non-overlapping stepped pairs)
    rank_ac_vals: np.ndarray
    t_stepped = valid_t_used[0::horizon]
    if len(t_stepped) >= 2:
        t_cur = np.asarray(t_stepped[:-1], dtype=np.intp)
        t_nxt = np.asarray(t_stepped[1:], dtype=np.intp)
        rc_arr = batch_spearman_rows(scores[t_cur], scores[t_nxt], min_valid=10)
        rank_ac_vals = rc_arr[np.isfinite(rc_arr)]
    else:
        rank_ac_vals = np.empty(0, dtype=float)

    # Sector-level IC stability (major sectors >= 4 stocks)
    sec_groups: dict[str, list[int]] = {}
    for j, sec_name in enumerate(panel.sectors):
        sec_groups.setdefault(sec_name, []).append(j)

    t_sec = np.asarray(valid_t_used[0 :: max(1, horizon // 2)], dtype=np.intp)
    sector_ics: dict[str, float] = {}
    if len(t_sec) >= 5:
        for sec_name, col_idx in sorted(sec_groups.items()):
            if len(col_idx) < 4:
                continue
            col_arr = np.asarray(col_idx, dtype=np.intp)
            sc_sec = scores[np.ix_(t_sec, col_arr)]
            fr_sec = fwd_raw[np.ix_(t_sec, col_arr)]
            rc_sec = batch_spearman_rows(sc_sec, fr_sec, min_valid=4)
            fin_s = rc_sec[np.isfinite(rc_sec)]
            if len(fin_s) >= 5:
                sector_ics[sec_name] = float(np.mean(fin_s))
    pct_pos_sec = (
        float(sum(1 for v in sector_ics.values() if v > 0) / len(sector_ics) * 100.0)
        if sector_ics
        else None
    )

    # Regime-sliced IC
    regime_slices: dict[str, RegimeSliceMetrics] = {}
    for reg_name in ("BULL_TREND", "CHOPPY_SIDEWAYS", "HIGH_VOL_STRESS", "BEAR_DOWNTREND"):
        reg_pos = [idx for idx, t in enumerate(valid_t_used) if panel.regimes[t] == reg_name]
        if len(reg_pos) < 5:
            regime_slices[reg_name] = RegimeSliceMetrics(
                regime=reg_name,
                n_non_overlap=0,
                n_daily=len(reg_pos),
                mean_ic=None,
                newey_west_tstat=None,
                hit_rate=None,
                sector_neutral_ic=None,
            )
            continue
        r_ic = ic_arr[reg_pos]
        r_sec = sec_arr[reg_pos]
        r_nw_t, _ = newey_west_tstat(r_ic, max_lag=max(1, horizon - 1))
        no_cnt = max(1, len(reg_pos) // horizon)
        fin_sec = r_sec[np.isfinite(r_sec)]
        regime_slices[reg_name] = RegimeSliceMetrics(
            regime=reg_name,
            n_non_overlap=no_cnt,
            n_daily=len(reg_pos),
            mean_ic=float(np.mean(r_ic)),
            newey_west_tstat=r_nw_t,
            hit_rate=float(np.mean(r_ic > 0) * 100.0),
            sector_neutral_ic=float(np.mean(fin_sec)) if len(fin_sec) else None,
        )

    fin_mkt = mkt_arr[np.isfinite(mkt_arr)]
    fin_sec = sec_arr[np.isfinite(sec_arr)]
    return HorizonMetrics(
        split_name=split_name,
        horizon_days=horizon,
        n_daily_dates=n_d,
        n_non_overlap=n_no,
        mean_daily_ic=float(np.mean(ic_arr)),
        mean_non_overlap_ic=float(np.mean(offset_means)) if offset_means else None,
        canonical_offset_ic=float(offset_means[0]) if offset_means else None,
        median_offset_tstat=float(np.median(offset_tstats)) if offset_tstats else None,
        newey_west_tstat=nw_t,
        p_value_two_sided=p_val,
        bootstrap_ci_low=ci_lo,
        bootstrap_ci_high=ci_hi,
        ic_hit_rate=float(np.mean(ic_arr > 0) * 100.0),
        ic_ir_daily=ic_ir_daily,
        market_neutral_ic=float(np.mean(fin_mkt)) if len(fin_mkt) else None,
        market_neutral_tstat=mkt_nw_t,
        sector_neutral_ic=float(np.mean(fin_sec)) if len(fin_sec) else None,
        sector_neutral_tstat=sec_nw_t,
        rank_autocorr=float(np.mean(rank_ac_vals)) if len(rank_ac_vals) else None,
        pct_positive_sectors=pct_pos_sec,
        sector_ics=sector_ics,
        regime_slices=regime_slices,
    )


def _leg_cost_frac(
    price: float,
    *,
    is_buy: bool,
    slot_notional_inr: float,
    cost_model: CostModel,
    slippage_bps: float,
) -> float:
    if price <= 0 or not math.isfinite(price) or slot_notional_inr <= 0:
        return 0.0
    qty = max(1, int(slot_notional_inr // price))
    notional = price * qty
    fee = cost_model.charges(price=price, quantity=qty, is_buy=is_buy)
    slip = notional * (slippage_bps / 10_000.0)
    return float((fee + slip) / max(notional, 1e-9))


def _simulate_q5_details(
    scores: np.ndarray,
    panel: AlignedPanel,
    rebal_indices: list[int],
    horizon: int,
    slot_notional_inr: float,
    cost_model: CostModel,
    slippage_bps: float,
) -> tuple[
    np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float, float, float
]:
    """Same simulation returning turnover, cost_drag_mean, and avg_positions cleanly."""
    fwd_raw = panel.fwd_ret[horizon]
    prev_held: set[int] = set()
    q5_gross: list[float] = []
    q5_net: list[float] = []
    q1_gross: list[float] = []
    eqw_rets: list[float] = []
    nifty_rets: list[float] = []
    mkt_neut_nets: list[float] = []
    turnovers: list[float] = []
    cost_drags: list[float] = []
    held_counts: list[int] = []

    n_rebal = len(rebal_indices)
    for k, t in enumerate(rebal_indices):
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

        exits = prev_held - top_set
        entries = top_set - prev_held
        one_way_to = 1.0 if k == 0 else (len(exits) + len(entries)) / (2.0 * max(1, len(top_set)))
        turnovers.append(one_way_to)

        total_cost_frac = 0.0
        for j in entries:
            px = float(panel.open[t + 1, j])
            total_cost_frac += _leg_cost_frac(
                px,
                is_buy=True,
                slot_notional_inr=slot_notional_inr,
                cost_model=cost_model,
                slippage_bps=slippage_bps,
            ) / max(1, len(top_set))
        for j in exits:
            px = float(panel.open[t + 1, j])
            total_cost_frac += _leg_cost_frac(
                px,
                is_buy=False,
                slot_notional_inr=slot_notional_inr,
                cost_model=cost_model,
                slippage_bps=slippage_bps,
            ) / max(1, len(prev_held) if prev_held else len(top_set))
        if k == n_rebal - 1:
            for j in top_set:
                px_exit = float(panel.open[t + 1 + horizon, j])
                total_cost_frac += _leg_cost_frac(
                    px_exit,
                    is_buy=False,
                    slot_notional_inr=slot_notional_inr,
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                ) / max(1, len(top_set))

        g_q5 = float(np.mean(fr[top_idx]))
        g_q1 = float(np.mean(fr[bot_idx]))
        eqw = float(np.mean(fr[ok]))
        b_ret = float(panel.fwd_bench_ret[horizon][t])
        port_beta = float(np.mean(panel.beta_126[t, top_idx]))

        n_q5 = g_q5 - total_cost_frac
        q5_gross.append(g_q5)
        q5_net.append(n_q5)
        q1_gross.append(g_q1)
        eqw_rets.append(eqw)
        nifty_rets.append(b_ret)
        cost_drags.append(total_cost_frac)
        mkt_neut_nets.append(n_q5 - port_beta * b_ret)
        held_counts.append(len(top_set))
        prev_held = top_set

    return (
        np.asarray(q5_gross, dtype=float),
        np.asarray(q5_net, dtype=float),
        np.asarray(q1_gross, dtype=float),
        np.asarray(eqw_rets, dtype=float),
        np.asarray(nifty_rets, dtype=float),
        np.asarray(mkt_neut_nets, dtype=float),
        float(np.mean(turnovers)) if turnovers else 0.0,
        float(np.mean(cost_drags)) if cost_drags else 0.0,
        float(np.mean(held_counts)) if held_counts else 0.0,
    )


def simulate_cross_sectional_portfolios(
    scores: np.ndarray,
    panel: AlignedPanel,
    split_name: str,
    split_mask: np.ndarray,
    horizon: int,
    *,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
) -> PortfolioSimMetrics:
    """Simulate realistic CNC Q5 long-only, sector-neutral, market-neutral, & L/S spread."""
    fwd_raw = panel.fwd_ret[horizon]
    cost_model = CostModel.upstox_delivery()
    valid_t = [
        t
        for t in range(len(panel.dates))
        if bool(split_mask[t])
        and int(np.sum(np.isfinite(scores[t]) & np.isfinite(fwd_raw[t]))) >= 20
    ]
    rebal_0 = valid_t[0::horizon]

    (
        q5_g,
        q5_n,
        q1_g,
        eqw_r,
        nif_r,
        mn_n,
        avg_to,
        avg_cost_frac,
        avg_pos,
    ) = _simulate_q5_details(
        scores, panel, rebal_0, horizon, slot_notional_inr, cost_model, slippage_bps
    )

    n_reb = len(q5_n)
    periods_per_year = 252.0 / max(1, horizon)
    ann_years = max(1e-6, n_reb / periods_per_year)

    def _comp_total_pct(r: np.ndarray) -> float:
        return float((np.prod(1.0 + r) - 1.0) * 100.0) if len(r) else 0.0

    def _cagr_pct(r: np.ndarray) -> float:
        if len(r) == 0:
            return 0.0
        eq = float(np.prod(1.0 + r))
        return float((max(eq, 1e-6) ** (1.0 / ann_years) - 1.0) * 100.0)

    g_tot = _comp_total_pct(q5_g)
    g_cagr = _cagr_pct(q5_g)
    n_tot = _comp_total_pct(q5_n)
    n_cagr = _cagr_pct(q5_n)
    eqw_tot = _comp_total_pct(eqw_r)
    nif_tot = _comp_total_pct(nif_r)

    n_std = float(np.std(q5_n, ddof=1)) if n_reb >= 3 else 0.0
    sharpe = float((np.mean(q5_n) / n_std) * math.sqrt(periods_per_year)) if n_std > 1e-12 else None
    neg_n = q5_n[q5_n < 0]
    down_sd = float(np.sqrt(np.mean(neg_n**2))) if len(neg_n) >= 2 else 0.0
    sortino = (
        float((np.mean(q5_n) / down_sd) * math.sqrt(periods_per_year)) if down_sd > 1e-12 else None
    )

    excess_arr = (q5_n - eqw_r) * 100.0
    ex_ci_lo, ex_ci_hi = block_bootstrap_ci(excess_arr, block_len=3, n_boot=800, seed=101 + horizon)
    ex_t, _ = newey_west_tstat(excess_arr, max_lag=1)

    # Calendar phase-offset net total returns to detect rebalance-day luck
    cal_offsets: dict[str, float] = {}
    for off in range(min(horizon, 5)):
        reb_off = valid_t[off::horizon]
        if len(reb_off) < 3:
            continue
        _, q5_off_n, *_ = _simulate_q5_details(
            scores, panel, reb_off, horizon, slot_notional_inr, cost_model, slippage_bps
        )
        cal_offsets[f"offset_{off}"] = _comp_total_pct(q5_off_n)

    # Theoretical Long-Short Q5 - Q1 (non-executable research benchmark)
    ls_g = q5_g - q1_g
    ls_g_mean = float(np.mean(ls_g) * 100.0) if len(ls_g) else None
    ls_g_ann = float(np.mean(ls_g) * periods_per_year * 100.0) if len(ls_g) else None
    ls_sd = float(np.std(ls_g, ddof=1)) if len(ls_g) >= 3 else 0.0
    ls_sharpe = (
        float((np.mean(ls_g) / ls_sd) * math.sqrt(periods_per_year)) if ls_sd > 1e-12 else None
    )
    ls_t, _ = newey_west_tstat(ls_g, max_lag=1)
    ls_dd = _max_drawdown_pct(ls_g) if len(ls_g) else None
    ls_synth_net_ann = (
        float((np.mean(ls_g) - 2.0 * avg_cost_frac) * periods_per_year * 100.0)
        if len(ls_g)
        else None
    )

    # Sector-Neutral Long-Only SN_Q5 & Spread SN_Q5 - SN_Q1 (major sectors >= 4 stocks)
    sec_cols: dict[str, list[int]] = {}
    for j, sec_name in enumerate(panel.sectors):
        sec_cols.setdefault(sec_name, []).append(j)
    major_secs = {k: v for k, v in sec_cols.items() if len(v) >= 4}

    sn_prev: set[int] = set()
    sn_nets: list[float] = []
    sn_spreads: list[float] = []
    for k, t in enumerate(rebal_0):
        sc = scores[t]
        fr = fwd_raw[t]
        sn_top: list[int] = []
        sn_bot: list[int] = []
        for _sec_name, cols in major_secs.items():
            avail = [j for j in cols if math.isfinite(float(sc[j])) and math.isfinite(float(fr[j]))]
            if len(avail) < 3:
                continue
            ord_s = sorted(avail, key=lambda j: (-float(sc[j]), panel.symbols[j]))
            take = max(1, math.ceil(0.20 * len(avail)))
            sn_top.extend(ord_s[:take])
            sn_bot.extend(ord_s[-take:])
        if len(sn_top) < 5:
            continue
        sn_set = set(sn_top)
        exits = sn_prev - sn_set
        entries = sn_set - sn_prev
        c_frac = 0.0
        for j in entries:
            c_frac += _leg_cost_frac(
                float(panel.open[t + 1, j]),
                is_buy=True,
                slot_notional_inr=slot_notional_inr,
                cost_model=cost_model,
                slippage_bps=slippage_bps,
            ) / len(sn_set)
        for j in exits:
            c_frac += _leg_cost_frac(
                float(panel.open[t + 1, j]),
                is_buy=False,
                slot_notional_inr=slot_notional_inr,
                cost_model=cost_model,
                slippage_bps=slippage_bps,
            ) / max(1, len(sn_prev))
        if k == len(rebal_0) - 1:
            for j in sn_set:
                c_frac += _leg_cost_frac(
                    float(panel.open[t + 1 + horizon, j]),
                    is_buy=False,
                    slot_notional_inr=slot_notional_inr,
                    cost_model=cost_model,
                    slippage_bps=slippage_bps,
                ) / len(sn_set)
        sn_nets.append(float(np.mean(fr[sn_top])) - c_frac)
        sn_spreads.append(float(np.mean(fr[sn_top]) - np.mean(fr[sn_bot])))
        sn_prev = sn_set

    sn_arr = np.asarray(sn_nets, dtype=float)
    sn_sp_arr = np.asarray(sn_spreads, dtype=float)
    sn_tot = _comp_total_pct(sn_arr) if len(sn_arr) else None
    sn_sp_mean = float(np.mean(sn_sp_arr) * 100.0) if len(sn_sp_arr) else None
    sn_sp_t, _ = newey_west_tstat(sn_sp_arr, max_lag=1)

    mn_mean = float(np.mean(mn_n) * 100.0) if len(mn_n) else None
    mn_t, _ = newey_west_tstat(mn_n, max_lag=1)

    # Cost sensitivity across ₹15k and ₹50k slot sizes
    sens: dict[str, dict[str, float]] = {}
    for alt_slot in (15_000.0, 50_000.0):
        _, alt_n, _, _, _, _, _, alt_c, _ = _simulate_q5_details(
            scores, panel, rebal_0, horizon, alt_slot, cost_model, slippage_bps
        )
        sens[f"slot_{int(alt_slot)}"] = {
            "net_total_return_pct": round(_comp_total_pct(alt_n), 4),
            "cost_drag_annual_pct": round(alt_c * periods_per_year * 100.0, 4),
            "cost_per_rebal_bps": round(alt_c * 10_000.0, 2),
        }

    return PortfolioSimMetrics(
        split_name=split_name,
        horizon_days=horizon,
        slot_notional_inr=slot_notional_inr,
        n_rebalances=n_reb,
        avg_positions=avg_pos,
        avg_turnover_pct=avg_to * 100.0,
        annualized_turnover_pct=avg_to * periods_per_year * 100.0,
        cost_drag_annual_pct=avg_cost_frac * periods_per_year * 100.0,
        cost_drag_per_rebal_bps=avg_cost_frac * 10_000.0,
        q5_gross_total_return_pct=g_tot,
        q5_gross_cagr_pct=g_cagr,
        q5_net_total_return_pct=n_tot,
        q5_net_cagr_pct=n_cagr,
        q5_net_sharpe=sharpe,
        q5_net_sortino=sortino,
        q5_net_max_drawdown_pct=_max_drawdown_pct(q5_n),
        q5_net_profit_factor=_compute_profit_factor(q5_n),
        q5_win_rate_pct=float(np.mean(q5_n > 0) * 100.0) if n_reb else 0.0,
        univ_eqw_total_return_pct=eqw_tot,
        nifty_total_return_pct=nif_tot,
        q5_net_excess_vs_eqw_pct=n_tot - eqw_tot,
        q5_net_excess_vs_nifty_pct=n_tot - nif_tot,
        q5_excess_per_rebal_mean_pct=float(np.mean(excess_arr)) if n_reb else None,
        q5_excess_ci_low_pct=ex_ci_lo,
        q5_excess_ci_high_pct=ex_ci_hi,
        q5_excess_nw_tstat=ex_t,
        calendar_offset_net_returns=cal_offsets,
        ls_gross_mean_period_pct=ls_g_mean,
        ls_gross_annual_pct=ls_g_ann,
        ls_gross_sharpe=ls_sharpe,
        ls_gross_tstat=ls_t,
        ls_gross_max_dd_pct=ls_dd,
        ls_synth_net_annual_pct=ls_synth_net_ann,
        sn_q5_net_total_return_pct=sn_tot,
        sn_q5_net_excess_vs_eqw_pct=(sn_tot - eqw_tot) if sn_tot is not None else None,
        sn_spread_gross_mean_pct=sn_sp_mean,
        sn_spread_gross_tstat=sn_sp_t,
        mkt_neutral_q5_net_mean_pct=mn_mean,
        mkt_neutral_q5_net_tstat=mn_t,
        cost_sensitivity=sens,
    )
