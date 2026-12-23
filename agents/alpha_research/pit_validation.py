"""Phase 3.10 — Survivorship-Free Point-in-Time (PIT) Validation Engine.

Freezes historical OHLCV (``<= 2025-06-30``) across all 72 Yahoo-available
historical Nifty 50 constituents (2016-12-01 .. 2025-06-30), builds a
strictly masked ``AlignedPanel`` free of future constituent & sector-peer
leakage, and runs head-to-head statistical + CNC portfolio validation comparing
``PIT_NIFTY50`` vs ``STATIC_2025_NIFTY50``.

Zero Phase 3.6 Final Holdout bars are accessed. Zero ML libraries are imported.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from agents.alpha_research.competition import _orthogonalize_scores
from agents.alpha_research.contracts import HorizonMetrics, ResearchStatus, sanitize_dict
from agents.alpha_research.dataset import (
    HORIZONS,
    PHASE37_RESEARCH_CUTOFF_UTC,
    AlignedPanel,
    FrozenResearchDataset,
    _bars_to_rows,
    _download_yf_daily,
    _rows_to_bars,
    _utc_ts,
    build_aligned_panel,
)
from agents.alpha_research.hypotheses import (
    CausalFeatureCache,
    build_feature_cache,
    compute_all_hypothesis_scores,
    cross_sectional_zscore,
)
from agents.alpha_research.non_momentum import (
    _classify_non_momentum,
    _rolling_nan_stats,
    compute_non_momentum_scores,
)
from agents.alpha_research.pit_store import (
    DEFAULT_PIT_DB_PATH,
    NIFTY50_2025_06_30_MEMBERS,
    PITDataStore,
    all_nifty50_pit_symbols,
    build_nifty50_pit_intervals,
    resolve_pit_sector,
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
from backend.marketdata.hub import NSE_SECTOR_INDICES
from backend.marketdata.models import Candle
from backend.marketdata.yahoo import sanitize_split_anomalies

DEFAULT_PIT_DATASET_PATH = Path(".reports/phase3_10_pit_nifty50_dataset.json")
DEFAULT_PHASE310_REPORT_PATH = Path(".reports/phase3_10_pit_validation.json")

PIT_FACTOR_SPECS: dict[str, dict[str, Any]] = {
    "N02_AMIHUD_ILLIQUIDITY": {"primary_horizon": 30, "family": "LIQUIDITY_PREMIUM"},
    "PURE_NEG_RUPEE_VOL": {"primary_horizon": 30, "family": "SIZE_RUPEE_VOLUME"},
    "N02_ORTHO_NEG_RVOL": {"primary_horizon": 30, "family": "RESIDUAL_AMIHUD"},
    "R03_NOINT_RESID_MOM_12_1": {"primary_horizon": 30, "family": "RESIDUAL_MOMENTUM"},
    "H01_CS_MOM_12_1": {"primary_horizon": 30, "family": "PRICE_MOMENTUM"},
    "H04_ST_REVERSAL_5D": {"primary_horizon": 5, "family": "SHORT_TERM_REVERSAL"},
    "H12_LOW_VOL_QUALITY_TILT": {"primary_horizon": 30, "family": "LOW_VOLATILITY"},
    "BLEND_R03_N02_50_50": {"primary_horizon": 30, "family": "PRE_SPEC_ORTHO_BLEND"},
}


def freeze_pit_nifty50_dataset(
    output_path: Path = DEFAULT_PIT_DATASET_PATH,
    *,
    cutoff_utc: datetime = PHASE37_RESEARCH_CUTOFF_UTC,
) -> FrozenResearchDataset:
    """Download, split-sanitize, and freeze OHLCV strictly ``<= 2025-06-30`` for PIT Nifty 50."""
    all_syms = all_nifty50_pit_symbols()
    targets = all_syms + ["^NSEI", "GOLDBEES.NS"] + list(NSE_SECTOR_INDICES.values())
    hist = _download_yf_daily(targets, start_date="2016-12-01", end_date="2025-07-01")

    anomalies: dict[str, int] = {}
    missing_mergers: dict[str, str] = {}

    def _clean(sym: str, min_bars: int) -> list[Candle]:
        bars = [b for b in hist.get(sym, []) if _utc_ts(b.start_time) <= cutoff_utc]
        bars.sort(key=lambda b: b.start_time)
        repaired, cnt = sanitize_split_anomalies(bars)
        if cnt > 0:
            anomalies[sym] = cnt
        return repaired if len(repaired) >= min_bars else []

    univ: dict[str, list[Candle]] = {}
    for sym in all_syms:
        # Keep newer Nifty 50 additions (e.g. JIOFIN.NS 458 bars, ETERNAL.NS 973 bars)
        cleaned = _clean(sym, 50)
        if cleaned:
            univ[sym] = cleaned
        else:
            note = (
                "Merged into HDFCBANK.NS on 2023-07-13; delisted from Yahoo Finance."
                if sym == "HDFC.NS"
                else "No historical OHLCV returned by Yahoo Finance."
            )
            missing_mergers[sym] = note

    bench = _clean("^NSEI", 1500)
    gold = _clean("GOLDBEES.NS", 1500)
    sec: dict[str, list[Candle]] = {}
    for sec_name, idx_sym in NSE_SECTOR_INDICES.items():
        cleaned = _clean(idx_sym, 500)
        if cleaned:
            sec[sec_name] = cleaned

    if not bench or len(univ) < 60:
        raise RuntimeError(
            f"Insufficient PIT history frozen: bench={len(bench)}, univ={len(univ)}"
        )

    intervals = build_nifty50_pit_intervals()
    payload: dict[str, Any] = {
        "schema_version": "phase3_10_pit_v1",
        "cutoff_utc": cutoff_utc.isoformat(),
        "universe": {s: _bars_to_rows(b) for s, b in sorted(univ.items())},
        "benchmark": _bars_to_rows(bench),
        "safe_haven": _bars_to_rows(gold),
        "sectors": {k: _bars_to_rows(b) for k, b in sorted(sec.items())},
        "split_anomalies_repaired": anomalies,
        "missing_merger_symbols": missing_mergers,
        "pit_intervals": [
            {
                "index_name": iv.index_name,
                "symbol": iv.symbol,
                "effective_start": iv.effective_start,
                "effective_end": iv.effective_end,
                "entry_reason": iv.entry_reason,
                "exit_reason": iv.exit_reason,
                "source_ref": iv.source_ref,
            }
            for iv in intervals
        ],
        "survivorship_bias_disclosure": (
            "Point-in-time Nifty 50 membership calendar (2016-12-01..2025-06-30); "
            f"missing post-merger delisted symbols documented: {sorted(missing_mergers.keys())}."
        ),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    payload["dataset_sha256"] = digest

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")

    return FrozenResearchDataset(
        universe_candles=univ,
        benchmark_candles=bench,
        safe_haven_candles=gold,
        sector_index_candles=sec,
        cutoff_utc=payload["cutoff_utc"],
        dataset_sha256=digest,
        split_anomalies_repaired=anomalies,
        survivorship_bias_disclosure=payload["survivorship_bias_disclosure"],
    )


def load_pit_nifty50_dataset(
    path: Path = DEFAULT_PIT_DATASET_PATH,
    *,
    max_allowed_cutoff_utc: datetime = PHASE37_RESEARCH_CUTOFF_UTC,
) -> FrozenResearchDataset:
    """Load frozen Phase 3.10 PIT dataset strictly offline with holdout-cutoff guard."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    univ = {s: _rows_to_bars(s, rows) for s, rows in raw["universe"].items()}
    bench = _rows_to_bars("^NSEI", raw["benchmark"])
    gold = _rows_to_bars("GOLDBEES.NS", raw.get("safe_haven", []))
    sec = {k: _rows_to_bars(k, rows) for k, rows in raw.get("sectors", {}).items()}

    all_series = list(univ.values()) + [bench, gold] + list(sec.values())
    for bars in all_series:
        if bars and _utc_ts(bars[-1].start_time) > max_allowed_cutoff_utc:
            raise ValueError(
                f"Holdout leakage detected in {path}: bar timestamp "
                f"{bars[-1].start_time.isoformat()} > {max_allowed_cutoff_utc.isoformat()}"
            )

    return FrozenResearchDataset(
        universe_candles=univ,
        benchmark_candles=bench,
        safe_haven_candles=gold,
        sector_index_candles=sec,
        cutoff_utc=str(raw["cutoff_utc"]),
        dataset_sha256=str(raw["dataset_sha256"]),
        split_anomalies_repaired={
            str(k): int(v) for k, v in raw.get("split_anomalies_repaired", {}).items()
        },
        survivorship_bias_disclosure=str(raw.get("survivorship_bias_disclosure", "")),
    )


def build_masked_aligned_panel(
    ds: FrozenResearchDataset,
    member_mask: np.ndarray,
) -> AlignedPanel:
    """Build causal ``AlignedPanel`` whose peer-sector context is strictly ``member_mask``-scoped.

    Trailing individual OHLCV series keep ``valid_mask`` intact so newly entered index
    constituents preserve causal lookback windows, while ``sectors``, ``sector_loo_ret``,
    ``breadth_above_sma50``, and ``fwd_sec_neutral`` only observe active members on date ``t``.
    """
    base = build_aligned_panel(ds)
    t_len, n_sym = base.close.shape
    sectors = [resolve_pit_sector(sym) for sym in base.symbols]

    sec_to_indices: dict[str, list[int]] = {}
    for j, sec_name in enumerate(sectors):
        sec_to_indices.setdefault(sec_name, []).append(j)

    active = member_mask & base.valid_mask
    # Recompute leave-one-out peer daily sector return strictly among active members
    sec_loo = np.full((t_len, n_sym), np.nan, dtype=float)
    r_act = np.where(active & np.isfinite(base.close_ret), base.close_ret, np.nan)
    for j, sec_name in enumerate(sectors):
        peers = [p for p in sec_to_indices.get(sec_name, []) if p != j]
        if len(peers) >= 2:
            pr = r_act[:, peers]
            p_fin = np.isfinite(pr)
            p_cnt = np.sum(p_fin, axis=1)
            p_sum = np.sum(np.where(p_fin, pr, 0.0), axis=1)
            sec_loo[:, j] = np.where(p_cnt > 0, p_sum / np.maximum(p_cnt, 1), base.bench_ret)
        else:
            sec_loo[:, j] = base.bench_ret

    # Recompute market breadth among active members
    sma50 = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(49, t_len):
        win = base.close[t - 49 : t + 1]
        vcnt = np.sum(np.isfinite(win), axis=0)
        sma50[t] = np.where(
            vcnt >= 30,
            np.sum(np.where(np.isfinite(win), win, 0.0), axis=0) / np.maximum(vcnt, 1),
            np.nan,
        )
    above = active & np.isfinite(sma50) & (base.close > sma50)
    act_cnt = np.sum(active & np.isfinite(sma50), axis=1)
    breadth = np.where(act_cnt > 0, np.sum(above, axis=1) / np.maximum(act_cnt, 1), 0.5)

    # Recompute forward sector-neutral returns strictly among active members on signal date t
    fwd_sec_neutral: dict[int, np.ndarray] = {}
    for h in HORIZONS:
        fr = base.fwd_ret[h]
        fr_act = np.where(member_mask & np.isfinite(fr), fr, np.nan)
        fsn = np.full((t_len, n_sym), np.nan, dtype=float)
        fbr = base.fwd_bench_ret[h]
        for j, sec_name in enumerate(sectors):
            peers = [p for p in sec_to_indices.get(sec_name, []) if p != j]
            if len(peers) >= 2:
                pf = fr_act[:, peers]
                pc = np.sum(np.isfinite(pf), axis=1)
                ps = np.sum(np.where(np.isfinite(pf), pf, 0.0), axis=1)
                peer_f = np.where(pc > 0, ps / np.maximum(pc, 1), fbr)
                fsn[:, j] = fr[:, j] - peer_f
            else:
                fsn[:, j] = fr[:, j] - fbr
        fwd_sec_neutral[h] = fsn

    return replace(
        base,
        sectors=sectors,
        sector_loo_ret=sec_loo,
        breadth_above_sma50=breadth,
        fwd_sec_neutral=fwd_sec_neutral,
    )


def _compute_masked_factor_suite(
    panel: AlignedPanel,
    fc: CausalFeatureCache,
    member_mask: np.ndarray,
) -> dict[str, np.ndarray]:
    """Compute the 8 core factors strictly restricted to active ``member_mask`` rows."""
    nm = compute_non_momentum_scores(panel, fc)
    h_all = compute_all_hypothesis_scores(panel, fc)
    p38 = compute_phase38_scores(panel, fc)

    # Pure negated 21d log rupee volume
    ok_rv = (
        panel.valid_mask
        & (panel.volume > 0.0)
        & (panel.close > 0.0)
        & np.isfinite(panel.volume)
        & np.isfinite(panel.close)
    )
    log_rv = np.where(ok_rv, np.log(np.where(ok_rv, panel.close * panel.volume, 1.0)), np.nan)
    _, mean_log_rv, _ = _rolling_nan_stats(log_rv, window=21, min_valid=15)
    raw_neg_rv = np.where(panel.valid_mask, -mean_log_rv, np.nan)
    raw_neg_rv[:25, :] = np.nan

    def _mask_z(raw_mat: np.ndarray) -> np.ndarray:
        return cross_sectional_zscore(np.where(member_mask & panel.valid_mask, raw_mat, np.nan))

    n02_m = _mask_z(nm["N02_AMIHUD_ILLIQUIDITY"])
    neg_rv_m = _mask_z(raw_neg_rv)
    n02_ortho_m = _mask_z(_orthogonalize_scores(n02_m, neg_rv_m))
    r03_m = _mask_z(p38["R03_NOINT_RESID_MOM_12_1"])
    h01_m = _mask_z(h_all["H01_CS_MOM_12_1"])
    h04_m = _mask_z(h_all["H04_ST_REVERSAL_5D"])
    h12_m = _mask_z(h_all["H12_LOW_VOL_QUALITY_TILT"])
    blend_m = _mask_z(np.where(np.isfinite(r03_m) & np.isfinite(n02_m), r03_m + n02_m, np.nan))

    return {
        "N02_AMIHUD_ILLIQUIDITY": n02_m,
        "PURE_NEG_RUPEE_VOL": neg_rv_m,
        "N02_ORTHO_NEG_RVOL": n02_ortho_m,
        "R03_NOINT_RESID_MOM_12_1": r03_m,
        "H01_CS_MOM_12_1": h01_m,
        "H04_ST_REVERSAL_5D": h04_m,
        "H12_LOW_VOL_QUALITY_TILT": h12_m,
        "BLEND_R03_N02_50_50": blend_m,
    }


def _evaluate_universe(
    universe_label: str,
    ds: FrozenResearchDataset,
    panel: AlignedPanel,
    fc: CausalFeatureCache,
    member_mask: np.ndarray,
    *,
    slot_notional_inr: float,
    slippage_bps: float,
) -> dict[str, Any]:
    """Run IC + FDR + CNC portfolio evaluation across all 8 factors for one universe mode."""
    scores = _compute_masked_factor_suite(panel, fc, member_mask)
    eval_splits: dict[str, np.ndarray] = {
        "TRAIN": panel.split_masks["TRAIN"],
        "VALIDATION": panel.split_masks["VALIDATION"],
        "VAL_EARLY": panel.split_masks["VAL_EARLY"],
        "VAL_LATE": panel.split_masks["VAL_LATE"],
    }

    hms: dict[str, dict[str, dict[int, HorizonMetrics]]] = {}
    for fid, mat in scores.items():
        pre = {h: precompute_daily_ics(mat, panel, h) for h in HORIZONS}
        hms[fid] = {
            sp: {
                h: evaluate_factor_ic(mat, panel, sp, mask, h, precomputed_ics=pre[h])
                for h in HORIZONS
            }
            for sp, mask in eval_splits.items()
        }

    # BH-FDR and Holm across the 8x4 factor-horizon family per split
    for sp in eval_splits:
        p_map: dict[str, float] = {}
        lookup: dict[str, tuple[str, int]] = {}
        for fid in PIT_FACTOR_SPECS:
            for h in HORIZONS:
                pv = hms[fid][sp][h].p_value_two_sided
                key = f"{fid}__h{h}"
                p_map[key] = float(pv) if pv is not None else 1.0
                lookup[key] = (fid, h)
        q_vals = benjamini_hochberg_fdr(p_map)
        h_vals = holm_bonferroni(p_map)
        for key, (fid, h) in lookup.items():
            hms[fid][sp][h].bh_q_value = q_vals.get(key, 1.0)
            hms[fid][sp][h].holm_p_value = h_vals.get(key, 1.0)

    cnc_modes = ("raw_eqw", "band_hysteresis", "band_inv_vol")
    cnc: dict[str, dict[str, Any]] = {}
    for fid, meta in PIT_FACTOR_SPECS.items():
        ph = int(meta["primary_horizon"])
        cnc[fid] = {}
        for mode in cnc_modes:
            cnc[fid][mode] = {
                sp: simulate_refined_cnc_portfolio(
                    scores[fid],
                    panel,
                    fc,
                    mode=mode,
                    split_name=sp,
                    split_mask=eval_splits[sp],
                    horizon=ph,
                    dataset=ds,
                    slot_notional_inr=slot_notional_inr,
                    slippage_bps=slippage_bps,
                )
                for sp in ("TRAIN", "VALIDATION", "VAL_LATE")
            }

    stress_10bps: dict[str, dict[str, Any]] = {}
    for fid in ("N02_AMIHUD_ILLIQUIDITY", "BLEND_R03_N02_50_50"):
        stress_10bps[fid] = {
            mode: simulate_refined_cnc_portfolio(
                scores[fid],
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

    # Check rank corr between R03 and N02 inside this universe
    idx_va = np.where(eval_splits["VALIDATION"])[0][::5]
    c_r03_n02 = batch_spearman_rows(
        scores["R03_NOINT_RESID_MOM_12_1"][idx_va],
        scores["N02_AMIHUD_ILLIQUIDITY"][idx_va],
        min_valid=15,
    )
    fin_c = c_r03_n02[np.isfinite(c_r03_n02)]

    return {
        "universe_label": universe_label,
        "scores": scores,
        "horizon_metrics": hms,
        "cnc": cnc,
        "stress_10bps": stress_10bps,
        "val_corr_r03_vs_n02": round(float(np.mean(fin_c)), 4) if len(fin_c) else 0.0,
    }


def _collect_rebal_holdings_counts(
    scores: np.ndarray,
    panel: AlignedPanel,
    split_mask: np.ndarray,
    *,
    horizon: int = 30,
    keep_band_frac: float = 0.40,
) -> tuple[int, Counter[str]]:
    """Trace exact symbols held across ``band_hysteresis`` rebalances."""
    fwd_raw = panel.fwd_ret[horizon]
    valid_t = [
        t
        for t in range(len(panel.dates))
        if bool(split_mask[t])
        and int(np.sum(np.isfinite(scores[t]) & np.isfinite(fwd_raw[t]))) >= 20
    ]
    rebal_idx = valid_t[0::horizon]
    prev_held: set[int] = set()
    counts: Counter[str] = Counter()

    for k, t in enumerate(rebal_idx):
        sc = scores[t]
        fr = fwd_raw[t]
        ok = np.where(np.isfinite(sc) & np.isfinite(fr))[0]
        if len(ok) < 20:
            continue
        ok_set = set(ok.tolist())
        k_q = max(3, math.ceil(0.20 * len(ok)))
        ordered = sorted(ok.tolist(), key=lambda j: (-float(sc[j]), panel.symbols[j]))
        if k == 0:
            selected = ordered[:k_q]
        else:
            band_cutoff = max(k_q, math.ceil(keep_band_frac * len(ok)))
            band_set = set(ordered[:band_cutoff])
            kept = [j for j in ordered if (j in prev_held and j in ok_set and j in band_set)]
            needed = max(0, k_q - len(kept))
            additions = [j for j in ordered if j not in kept][:needed]
            selected = kept + additions
        prev_held = set(selected)
        for j in selected:
            counts[panel.symbols[j]] += 1
    return len(rebal_idx), counts


def _audit_exited_constituents(
    pit_eval: dict[str, Any],
    panel_pit: AlignedPanel,
    pit_mask: np.ndarray,
) -> list[dict[str, Any]]:
    """Quantify holding incidence & in-index price performance of exited Nifty 50 names."""
    intervals = build_nifty50_pit_intervals()
    all_mask = panel_pit.split_masks["TRAIN"] | panel_pit.split_masks["VALIDATION"]
    n_reb_n02, h_n02 = _collect_rebal_holdings_counts(
        pit_eval["scores"]["N02_AMIHUD_ILLIQUIDITY"], panel_pit, all_mask
    )
    _, h_r03 = _collect_rebal_holdings_counts(
        pit_eval["scores"]["R03_NOINT_RESID_MOM_12_1"], panel_pit, all_mask
    )
    _, h_blend = _collect_rebal_holdings_counts(
        pit_eval["scores"]["BLEND_R03_N02_50_50"], panel_pit, all_mask
    )
    sym_to_col = {s: j for j, s in enumerate(panel_pit.symbols)}

    exited_rows: list[dict[str, Any]] = []
    for iv in intervals:
        if iv.effective_end >= "2025-07-01":
            continue
        sym = iv.symbol
        col = sym_to_col.get(sym)
        ret_in_idx: float | None = None
        pre_exit_60d_ret: float | None = None
        active_bars = 0
        if col is not None:
            idx_act = np.where(pit_mask[:, col] & panel_pit.valid_mask[:, col])[0]
            active_bars = int(len(idx_act))
            if active_bars >= 2:
                p0 = float(panel_pit.close[idx_act[0], col])
                p1 = float(panel_pit.close[idx_act[-1], col])
                if p0 > 0 and p1 > 0:
                    ret_in_idx = (p1 / p0 - 1.0) * 100.0
                if active_bars >= 61:
                    p_pre = float(panel_pit.close[idx_act[-61], col])
                    if p_pre > 0 and p1 > 0:
                        pre_exit_60d_ret = (p1 / p_pre - 1.0) * 100.0
        exited_rows.append(
            {
                "symbol": sym,
                "effective_start": iv.effective_start,
                "effective_end": iv.effective_end,
                "exit_reason": iv.exit_reason,
                "active_bars": active_bars,
                "in_index_return_pct": round(ret_in_idx, 2) if ret_in_idx is not None else None,
                "pre_exit_60d_return_pct": (
                    round(pre_exit_60d_ret, 2) if pre_exit_60d_ret is not None else None
                ),
                "pit_rebalances_total": n_reb_n02,
                "held_by_n02_count": int(h_n02.get(sym, 0)),
                "held_by_r03_count": int(h_r03.get(sym, 0)),
                "held_by_blend_count": int(h_blend.get(sym, 0)),
            }
        )
    exited_rows.sort(key=lambda r: (r["effective_end"], r["symbol"]))
    return exited_rows


def run_phase3_10_pit_validation(
    dataset_path: Path = DEFAULT_PIT_DATASET_PATH,
    report_path: Path = DEFAULT_PHASE310_REPORT_PATH,
    *,
    pit_db_path: Path = DEFAULT_PIT_DB_PATH,
    refresh_data: bool = False,
    slot_notional_inr: float = 25_000.0,
    slippage_bps: float = 5.0,
    persist: bool = True,
) -> dict[str, Any]:
    """Execute full Phase 3.10 survivorship-free PIT Nifty 50 validation study."""
    if refresh_data or not Path(dataset_path).exists():
        freeze_pit_nifty50_dataset(output_path=Path(dataset_path))
    ds = load_pit_nifty50_dataset(Path(dataset_path))

    raw_ds_meta = json.loads(Path(dataset_path).read_text(encoding="utf-8"))
    missing_mergers = raw_ds_meta.get("missing_merger_symbols", {})

    base_panel = build_aligned_panel(ds)
    fc = build_feature_cache(base_panel)

    with PITDataStore(pit_db_path) as store:
        n_seeded = store.seed_nifty50_constituents(replace=True)
        pit_member_mask = store.membership_matrix(
            "NIFTY50", base_panel.symbols, base_panel.date_isos
        )
        fund_audit = store.audit_fundamental_coverage("2018-01-01", "2025-06-30")

    static_set = set(NIFTY50_2025_06_30_MEMBERS)
    static_cols = np.asarray([s in static_set for s in base_panel.symbols], dtype=bool)
    static_member_mask = np.broadcast_to(static_cols[None, :], base_panel.close.shape).copy()

    # Enforce strict active-member scoping per universe mode
    panel_pit = build_masked_aligned_panel(ds, pit_member_mask)
    panel_static = build_masked_aligned_panel(ds, static_member_mask)

    pit_eval = _evaluate_universe(
        "PIT_NIFTY50",
        ds,
        panel_pit,
        fc,
        pit_member_mask,
        slot_notional_inr=slot_notional_inr,
        slippage_bps=slippage_bps,
    )
    static_eval = _evaluate_universe(
        "STATIC_2025_NIFTY50",
        ds,
        panel_static,
        fc,
        static_member_mask,
        slot_notional_inr=slot_notional_inr,
        slippage_bps=slippage_bps,
    )

    # Survivorship-bias delta table (STATIC minus PIT)
    survivorship_deltas: dict[str, dict[str, Any]] = {}
    for fid, meta in PIT_FACTOR_SPECS.items():
        ph = int(meta["primary_horizon"])
        p_tr_hm = pit_eval["horizon_metrics"][fid]["TRAIN"][ph]
        s_tr_hm = static_eval["horizon_metrics"][fid]["TRAIN"][ph]
        p_va_hm = pit_eval["horizon_metrics"][fid]["VALIDATION"][ph]
        s_va_hm = static_eval["horizon_metrics"][fid]["VALIDATION"][ph]

        p_cnc = pit_eval["cnc"][fid]["band_hysteresis"]["VALIDATION"]
        s_cnc = static_eval["cnc"][fid]["band_hysteresis"]["VALIDATION"]
        p_cnc_tr = pit_eval["cnc"][fid]["band_hysteresis"]["TRAIN"]
        s_cnc_tr = static_eval["cnc"][fid]["band_hysteresis"]["TRAIN"]

        p_tic = p_tr_hm.mean_non_overlap_ic or 0.0
        s_tic = s_tr_hm.mean_non_overlap_ic or 0.0
        p_vic = p_va_hm.mean_non_overlap_ic or 0.0
        s_vic = s_va_hm.mean_non_overlap_ic or 0.0

        survivorship_deltas[fid] = {
            "primary_horizon": ph,
            "pit_train_ic": round(p_tic, 4),
            "static_train_ic": round(s_tic, 4),
            "delta_ic_train_static_minus_pit": round(s_tic - p_tic, 4),
            "pit_val_ic": round(p_vic, 4),
            "static_val_ic": round(s_vic, 4),
            "delta_ic_val_static_minus_pit": round(s_vic - p_vic, 4),
            "pit_train_eqw_ret_pct": round(float(p_cnc_tr["univ_eqw_total_return_pct"]), 2),
            "static_train_eqw_ret_pct": round(float(s_cnc_tr["univ_eqw_total_return_pct"]), 2),
            "pit_val_eqw_ret_pct": round(float(p_cnc["univ_eqw_total_return_pct"]), 2),
            "static_val_eqw_ret_pct": round(float(s_cnc["univ_eqw_total_return_pct"]), 2),
            "pit_val_net_pct": round(float(p_cnc["net_total_return_pct"]), 2),
            "static_val_net_pct": round(float(s_cnc["net_total_return_pct"]), 2),
            "delta_net_val_static_minus_pit_pct": round(
                float(s_cnc["net_total_return_pct"]) - float(p_cnc["net_total_return_pct"]), 2
            ),
            "pit_val_ex_eqw_pct": round(float(p_cnc["net_excess_vs_eqw_pct"]), 2),
            "static_val_ex_eqw_pct": round(float(s_cnc["net_excess_vs_eqw_pct"]), 2),
            "delta_ex_eqw_static_minus_pit_pct": round(
                float(s_cnc["net_excess_vs_eqw_pct"]) - float(p_cnc["net_excess_vs_eqw_pct"]), 2
            ),
            "pit_val_sharpe": p_cnc.get("net_sharpe"),
            "static_val_sharpe": s_cnc.get("net_sharpe"),
        }

    exited_audit = _audit_exited_constituents(pit_eval, panel_pit, pit_member_mask)

    # Strict tightened Phase 3.9 classification rules applied to survivorship-free PIT results
    classifications: dict[str, Any] = {}
    status_counts: Counter[str] = Counter()
    cnc_modes = ("raw_eqw", "band_hysteresis", "band_inv_vol")

    for fid, meta in PIT_FACTOR_SPECS.items():
        ph = int(meta["primary_horizon"])
        best_ex = -999.0
        best_mode = "raw_eqw"
        best_sh: float | None = None
        best_ex_t: float | None = None
        for mode in cnc_modes:
            vr = pit_eval["cnc"][fid][mode]["VALIDATION"]
            ex = float(vr["net_excess_vs_eqw_pct"])
            if ex > best_ex:
                best_ex = ex
                best_mode = mode
                best_sh = vr.get("net_sharpe")
                best_ex_t = vr.get("excess_nw_tstat")
        stress_ex: float | None = None
        if fid in pit_eval["stress_10bps"]:
            stress_ex = float(pit_eval["stress_10bps"][fid][best_mode]["net_excess_vs_eqw_pct"])

        st, rat = _classify_non_momentum(
            train_hm=pit_eval["horizon_metrics"][fid]["TRAIN"][ph],
            val_hm=pit_eval["horizon_metrics"][fid]["VALIDATION"][ph],
            val_early_hm=pit_eval["horizon_metrics"][fid]["VAL_EARLY"][ph],
            val_late_hm=pit_eval["horizon_metrics"][fid]["VAL_LATE"][ph],
            best_val_net_ex_eqw=best_ex,
            val_sharpe=best_sh,
            best_val_excess_tstat=best_ex_t,
            stress_10bps_ex_eqw=stress_ex,
        )
        status_counts[str(st)] += 1
        classifications[fid] = {
            "status": str(st),
            "rationale": rat,
            "family": meta["family"],
            "primary_horizon": ph,
            "best_cnc_mode": best_mode,
            "best_pit_val_net_excess_vs_eqw_pct": round(best_ex, 3),
            "best_pit_val_net_sharpe": round(float(best_sh), 3) if best_sh is not None else None,
            "best_pit_val_excess_tstat": (
                round(float(best_ex_t), 3) if best_ex_t is not None else None
            ),
            "stress_10bps_ex_eqw_pct": round(stress_ex, 3) if stress_ex is not None else None,
        }

    # N09 and N10 automatically evaluated via PITDataStore coverage audit
    n09_ok = bool(fund_audit["n09_sufficient_for_backtest"])
    n10_ok = bool(fund_audit["n10_sufficient_for_backtest"])
    for fid_f, ok_f, fam_f, ph_f in (
        ("N09_FUNDAMENTAL_QUALITY_ROA_ROE", n09_ok, "FUNDAMENTAL_QUALITY", 30),
        ("N10_EARNINGS_SURPRISE_PEAD", n10_ok, "EVENT_DRIVEN_PEAD", 20),
    ):
        st_f = ResearchStatus.INCONCLUSIVE if ok_f else ResearchStatus.REQUIRES_MORE_DATA
        status_counts[str(st_f)] += 1
        classifications[fid_f] = {
            "status": str(st_f),
            "rationale": (
                f"PITDataStore audit: fundamentals_syms={fund_audit['fundamentals_symbols']}, "
                f"earnings_syms={fund_audit['earnings_symbols']} (need >=30 syms across >=5 yrs). "
                "Zero fabrication / no backward extrapolation of 2025-2026 Yahoo statements."
            ),
            "family": fam_f,
            "primary_horizon": ph_f,
            "best_cnc_mode": "N/A_PIT_DATA_NEEDED",
            "best_pit_val_net_excess_vs_eqw_pct": None,
            "best_pit_val_net_sharpe": None,
            "best_pit_val_excess_tstat": None,
            "stress_10bps_ex_eqw_pct": None,
        }

    n_promising = status_counts.get(str(ResearchStatus.PROMISING), 0)
    holdout_decision = (
        "CANDIDATE_READY_AWAITING_USER_HOLDOUT_APPROVAL"
        if n_promising > 0
        else "KEEP_HOLDOUT_LOCKED_NO_PROMISING_PIT_EDGE"
    )

    pit_daily_counts = np.sum(pit_member_mask, axis=1)
    pit_active_counts = np.sum(pit_member_mask & base_panel.valid_mask, axis=1)

    payload: dict[str, Any] = {
        "schema_version": "phase3_10_v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "dataset_sha256": ds.dataset_sha256,
        "cutoff_utc": ds.cutoff_utc,
        "holdout_locked_out": True,
        "holdout_unlock_decision": holdout_decision,
        "slot_notional_inr": slot_notional_inr,
        "slippage_bps": slippage_bps,
        "pit_calendar_summary": {
            "historical_symbols_frozen": len(base_panel.symbols),
            "pit_intervals_seeded": n_seeded,
            "logical_member_count_min": int(np.min(pit_daily_counts)),
            "logical_member_count_max": int(np.max(pit_daily_counts)),
            "ohlcv_active_count_min": int(np.min(pit_active_counts)),
            "ohlcv_active_count_max": int(np.max(pit_active_counts)),
            "missing_merger_symbols": missing_mergers,
            "pit_val_corr_r03_vs_n02": pit_eval["val_corr_r03_vs_n02"],
            "static_val_corr_r03_vs_n02": static_eval["val_corr_r03_vs_n02"],
        },
        "fundamental_coverage_audit": fund_audit,
        "pit_horizon_metrics": {
            fid: {
                sp: {str(h): pit_eval["horizon_metrics"][fid][sp][h].to_dict() for h in HORIZONS}
                for sp in ("TRAIN", "VALIDATION", "VAL_EARLY", "VAL_LATE")
            }
            for fid in PIT_FACTOR_SPECS
        },
        "static_horizon_metrics": {
            fid: {
                sp: {str(h): static_eval["horizon_metrics"][fid][sp][h].to_dict() for h in HORIZONS}
                for sp in ("TRAIN", "VALIDATION", "VAL_EARLY", "VAL_LATE")
            }
            for fid in PIT_FACTOR_SPECS
        },
        "pit_cnc_portfolios": pit_eval["cnc"],
        "static_cnc_portfolios": static_eval["cnc"],
        "pit_stress_10bps": pit_eval["stress_10bps"],
        "survivorship_bias_deltas": survivorship_deltas,
        "exited_constituent_audit": exited_audit,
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
    "DEFAULT_PHASE310_REPORT_PATH",
    "DEFAULT_PIT_DATASET_PATH",
    "PIT_FACTOR_SPECS",
    "build_masked_aligned_panel",
    "freeze_pit_nifty50_dataset",
    "load_pit_nifty50_dataset",
    "run_phase3_10_pit_validation",
]
