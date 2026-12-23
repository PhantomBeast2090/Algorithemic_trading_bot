"""Immutable Phase 3.7 NSE research dataset & causal aligned OHLCV panel.

Physically excludes the Phase 3.6 Final Holdout (``> 2025-06-30 23:59:59 UTC``)
so neither hypothesis discovery, statistical tests, nor portfolio inspection can
ever access Holdout bars. Builds vectorized ``(T, N)`` aligned panels with:

- Strictly causal forward-fill (max 2 bars, zero ``bfill``, ``volume=0`` on fill)
- Corporate-action split anomaly sanitization
- Strictly causal leave-one-out (LOO) peer sector returns
- Strictly causal 126-day rolling market beta
- Strictly causal 4-state market regime classification
- Split-boundary-masked next-open-to-next-open executable forward returns
  (raw, market-neutral, and sector-neutral) for ``h in (5, 10, 20, 30)``.
"""

from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from backend.marketdata.hub import NSE_SECTOR_INDICES
from backend.marketdata.models import Candle, Interval
from backend.marketdata.yahoo import sanitize_split_anomalies
from strategies.portfolio.base import NIFTY75_UNIVERSE, resolve_sector

PHASE37_RESEARCH_CUTOFF_UTC = datetime(2025, 6, 30, 23, 59, 59, tzinfo=UTC)
WARMUP_END_UTC = datetime(2017, 12, 31, 23, 59, 59, tzinfo=UTC)
TRAIN_END_UTC = datetime(2022, 6, 30, 23, 59, 59, tzinfo=UTC)
VAL_EARLY_END_UTC = datetime(2024, 6, 30, 23, 59, 59, tzinfo=UTC)
VAL_END_UTC = PHASE37_RESEARCH_CUTOFF_UTC

HORIZONS: tuple[int, ...] = (5, 10, 20, 30)

DEFAULT_DATASET_PATH = Path(".reports/phase3_7_research_dataset.json")

SURVIVORSHIP_BIAS_DISCLOSURE = (
    "Universe comprises 76 liquid current NSE Nifty 50 + Nifty Next 50 constituents "
    "(NIFTY75_UNIVERSE) with >= 1,800 adjusted daily bars from 2016-12 to 2025-06. "
    "Point-in-time historical index membership and delisted NSE tickers are unavailable "
    "in free Yahoo Finance feeds; survivorship bias therefore overstates absolute long-only "
    "returns and is explicitly mitigated by cross-sectional ranking, sector/market-neutral "
    "alpha evaluation, and equal-weight universe benchmarking."
)


def _utc_ts(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _bars_to_rows(bars: list[Candle]) -> list[list[Any]]:
    return [
        [
            _utc_ts(b.start_time).isoformat(),
            round(float(b.open), 4),
            round(float(b.high), 4),
            round(float(b.low), 4),
            round(float(b.close), 4),
            int(b.volume),
        ]
        for b in bars
    ]


def _rows_to_bars(sym: str, rows: list[list[Any]]) -> list[Candle]:
    return [
        Candle(
            instrument_token=sym,
            interval=Interval.ONE_DAY,
            start_time=_utc_ts(datetime.fromisoformat(str(r[0]))),
            open=float(r[1]),
            high=float(r[2]),
            low=float(r[3]),
            close=float(r[4]),
            volume=int(r[5]),
        )
        for r in rows
    ]


@dataclass(slots=True)
class FrozenResearchDataset:
    """Immutable historical NSE OHLCV snapshot strictly locked <= 2025-06-30 UTC."""

    universe_candles: dict[str, list[Candle]]
    benchmark_candles: list[Candle]
    safe_haven_candles: list[Candle]
    sector_index_candles: dict[str, list[Candle]]
    cutoff_utc: str
    dataset_sha256: str
    split_anomalies_repaired: dict[str, int] = field(default_factory=dict)
    survivorship_bias_disclosure: str = SURVIVORSHIP_BIAS_DISCLOSURE


@dataclass(slots=True)
class AlignedPanel:
    """Causal date-aligned ``(T, N)`` research panel strictly ``<= 2025-06-30``."""

    dates: list[datetime]
    date_isos: list[str]
    symbols: list[str]
    sectors: list[str]
    open: np.ndarray  # (T, N)
    high: np.ndarray  # (T, N)
    low: np.ndarray  # (T, N)
    close: np.ndarray  # (T, N)
    volume: np.ndarray  # (T, N)
    valid_mask: np.ndarray  # (T, N) bool (original non-missing bar vs forward-fill)
    close_ret: np.ndarray  # (T, N)
    bench_open: np.ndarray  # (T,)
    bench_close: np.ndarray  # (T,)
    bench_ret: np.ndarray  # (T,)
    gold_close: np.ndarray  # (T,)
    sector_loo_ret: np.ndarray  # (T, N) causal leave-one-out peer sector return
    beta_126: np.ndarray  # (T, N) causal 126d rolling beta vs ^NSEI
    regimes: list[str]  # length T: BULL_TREND|CHOPPY_SIDEWAYS|HIGH_VOL_STRESS|BEAR_DOWNTREND
    breadth_above_sma50: np.ndarray  # (T,) fraction in [0, 1]
    split_masks: dict[str, np.ndarray]  # WARMUP, TRAIN, VALIDATION, VAL_EARLY, VAL_LATE
    fwd_ret: dict[int, np.ndarray]  # h -> (T, N) O[t+1+h]/O[t+1] - 1
    fwd_bench_ret: dict[int, np.ndarray]  # h -> (T,)
    fwd_mkt_neutral: dict[int, np.ndarray]  # h -> (T, N)
    fwd_sec_neutral: dict[int, np.ndarray]  # h -> (T, N)
    dataset_sha256: str


def _download_yf_daily(
    symbols: list[str],
    *,
    start_date: str = "2016-12-15",
    end_date: str = "2025-07-01",
) -> dict[str, list[Candle]]:
    import yfinance as yf  # lazy import consistent with YahooHistoricalProvider

    raw = yf.download(
        tickers=symbols,
        start=start_date,
        end=end_date,
        interval="1d",
        auto_adjust=True,
        progress=False,
        group_by="ticker",
    )
    out: dict[str, list[Candle]] = {}
    if raw is None or raw.empty:
        return out

    top_cols = set(raw.columns.get_level_values(0)) if hasattr(raw.columns, "levels") else set()
    for sym in symbols:
        sub = raw[sym] if sym in top_cols else (raw if len(symbols) == 1 else None)
        if sub is None or sub.empty:
            continue
        sub_clean = sub.dropna(subset=["Close"])
        bars: list[Candle] = []
        for ts, row in sub_clean.iterrows():
            c_val = float(row["Close"])
            o_val = float(row["Open"]) if math.isfinite(float(row["Open"])) else c_val
            h_val = float(row["High"]) if math.isfinite(float(row["High"])) else max(o_val, c_val)
            l_val = float(row["Low"]) if math.isfinite(float(row["Low"])) else min(o_val, c_val)
            v_raw = row["Volume"]
            v_val = int(v_raw) if math.isfinite(float(v_raw)) and float(v_raw) >= 0 else 0
            if not (math.isfinite(c_val) and c_val > 0 and o_val > 0):
                continue
            dt = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
            bars.append(
                Candle(
                    instrument_token=sym,
                    interval=Interval.ONE_DAY,
                    start_time=_utc_ts(dt),
                    open=o_val,
                    high=max(h_val, o_val, c_val),
                    low=max(1e-4, min(l_val, o_val, c_val)),
                    close=c_val,
                    volume=v_val,
                )
            )
        bars.sort(key=lambda b: b.start_time)
        out[sym] = bars
    return out


def freeze_phase37_dataset(
    output_path: Path = DEFAULT_DATASET_PATH,
    *,
    universe_symbols: tuple[str, ...] = NIFTY75_UNIVERSE,
    cutoff_utc: datetime = PHASE37_RESEARCH_CUTOFF_UTC,
) -> FrozenResearchDataset:
    """Download, sanitize, and freeze NSE daily OHLCV strictly ``<= 2025-06-30``."""
    syms = list(universe_symbols)
    targets = syms + ["^NSEI", "GOLDBEES.NS"] + list(NSE_SECTOR_INDICES.values())
    hist = _download_yf_daily(targets, start_date="2016-12-15", end_date="2025-07-01")

    anomalies: dict[str, int] = {}

    def _clean(sym: str, min_bars: int) -> list[Candle]:
        bars = [b for b in hist.get(sym, []) if _utc_ts(b.start_time) <= cutoff_utc]
        bars.sort(key=lambda b: b.start_time)
        repaired, cnt = sanitize_split_anomalies(bars)
        if cnt > 0:
            anomalies[sym] = cnt
        return repaired if len(repaired) >= min_bars else []

    univ: dict[str, list[Candle]] = {}
    for sym in syms:
        cleaned = _clean(sym, 1500)
        if cleaned:
            univ[sym] = cleaned

    bench = _clean("^NSEI", 1500)
    gold = _clean("GOLDBEES.NS", 1500)
    sec: dict[str, list[Candle]] = {}
    for sec_name, idx_sym in NSE_SECTOR_INDICES.items():
        cleaned = _clean(idx_sym, 500)
        if cleaned:
            sec[sec_name] = cleaned

    if not bench or len(univ) < 50:
        raise RuntimeError(
            f"Insufficient history frozen for Phase 3.7: bench={len(bench)}, univ={len(univ)}"
        )

    payload: dict[str, Any] = {
        "cutoff_utc": cutoff_utc.isoformat(),
        "universe": {s: _bars_to_rows(b) for s, b in sorted(univ.items())},
        "benchmark": _bars_to_rows(bench),
        "safe_haven": _bars_to_rows(gold),
        "sectors": {k: _bars_to_rows(b) for k, b in sorted(sec.items())},
        "split_anomalies_repaired": anomalies,
        "survivorship_bias_disclosure": SURVIVORSHIP_BIAS_DISCLOSURE,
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
    )


def load_research_dataset(
    path: Path = DEFAULT_DATASET_PATH,
    *,
    max_allowed_cutoff_utc: datetime = PHASE37_RESEARCH_CUTOFF_UTC,
) -> FrozenResearchDataset:
    """Load frozen research dataset and enforce Holdout lockout (``<= 2025-06-30``)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    univ = {s: _rows_to_bars(s, rows) for s, rows in raw["universe"].items()}
    bench = _rows_to_bars("^NSEI", raw["benchmark"])
    gold = _rows_to_bars("GOLDBEES.NS", raw.get("safe_haven", []))
    sec = {k: _rows_to_bars(k, rows) for k, rows in raw.get("sectors", {}).items()}

    # Programmatic Holdout Lockout Guard: fail loudly if any timestamp > cutoff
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
        survivorship_bias_disclosure=str(
            raw.get("survivorship_bias_disclosure", SURVIVORSHIP_BIAS_DISCLOSURE)
        ),
    )


def _align_series_to_calendar(
    bars: list[Candle],
    calendar_dates: list[Any],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Align one bar series onto ``calendar_dates`` with strictly causal <=2d forward-fill."""
    t_len = len(calendar_dates)
    op = np.full(t_len, np.nan, dtype=float)
    hi = np.full(t_len, np.nan, dtype=float)
    lo = np.full(t_len, np.nan, dtype=float)
    cl = np.full(t_len, np.nan, dtype=float)
    vol = np.zeros(t_len, dtype=float)
    orig = np.zeros(t_len, dtype=bool)

    by_day = {_utc_ts(b.start_time).date(): b for b in bars}
    fill_streak = 0
    for idx, d in enumerate(calendar_dates):
        bar = by_day.get(d)
        if bar is not None and bar.close > 0 and bar.open > 0:
            op[idx] = float(bar.open)
            hi[idx] = float(bar.high)
            lo[idx] = float(bar.low)
            cl[idx] = float(bar.close)
            vol[idx] = float(max(0, bar.volume))
            orig[idx] = True
            fill_streak = 0
        elif idx > 0 and fill_streak < 2 and math.isfinite(cl[idx - 1]):
            prev_c = float(cl[idx - 1])
            op[idx] = prev_c
            hi[idx] = prev_c
            lo[idx] = prev_c
            cl[idx] = prev_c
            vol[idx] = 0.0
            orig[idx] = False
            fill_streak += 1
        else:
            fill_streak = 99
    return op, hi, lo, cl, vol, orig


def build_aligned_panel(dataset: FrozenResearchDataset) -> AlignedPanel:
    """Construct date-aligned causal research arrays from ``FrozenResearchDataset``."""
    bench_bars = sorted(dataset.benchmark_candles, key=lambda b: b.start_time)
    dates = [_utc_ts(b.start_time) for b in bench_bars]
    cal_days = [d.date() for d in dates]
    date_isos = [d.date().isoformat() for d in dates]
    t_len = len(dates)

    symbols = sorted(dataset.universe_candles.keys())
    n_sym = len(symbols)
    sectors = [resolve_sector(s) or "OTHER" for s in symbols]

    op = np.full((t_len, n_sym), np.nan, dtype=float)
    hi = np.full((t_len, n_sym), np.nan, dtype=float)
    lo = np.full((t_len, n_sym), np.nan, dtype=float)
    cl = np.full((t_len, n_sym), np.nan, dtype=float)
    vol = np.zeros((t_len, n_sym), dtype=float)
    valid_mask = np.zeros((t_len, n_sym), dtype=bool)

    for j, sym in enumerate(symbols):
        s_op, s_hi, s_lo, s_cl, s_vol, s_orig = _align_series_to_calendar(
            dataset.universe_candles[sym], cal_days
        )
        op[:, j] = s_op
        hi[:, j] = s_hi
        lo[:, j] = s_lo
        cl[:, j] = s_cl
        vol[:, j] = s_vol
        valid_mask[:, j] = s_orig

    bench_open = np.array(
        [float(b.open) if b.open > 0 else float(b.close) for b in bench_bars], dtype=float
    )
    bench_close = np.array([float(b.close) for b in bench_bars], dtype=float)
    bench_ret = np.full(t_len, np.nan, dtype=float)
    bench_ret[1:] = bench_close[1:] / bench_close[:-1] - 1.0

    if dataset.safe_haven_candles:
        _, _, _, gold_close, _, _ = _align_series_to_calendar(dataset.safe_haven_candles, cal_days)
    else:
        gold_close = np.full(t_len, np.nan, dtype=float)

    close_ret = np.full((t_len, n_sym), np.nan, dtype=float)
    valid_pair = (cl[1:] > 0) & (cl[:-1] > 0) & np.isfinite(cl[1:]) & np.isfinite(cl[:-1])
    close_ret[1:] = np.where(valid_pair, cl[1:] / np.where(cl[:-1] > 0, cl[:-1], 1.0) - 1.0, np.nan)

    # Align sector index returns as fallback for singletons / tiny sectors
    sec_idx_rets: dict[str, np.ndarray] = {}
    for sec_name, sec_bars in dataset.sector_index_candles.items():
        _, _, _, s_cl, _, _ = _align_series_to_calendar(sec_bars, cal_days)
        sr = np.full(t_len, np.nan, dtype=float)
        vp = (s_cl[1:] > 0) & (s_cl[:-1] > 0) & np.isfinite(s_cl[1:]) & np.isfinite(s_cl[:-1])
        sr[1:] = np.where(vp, s_cl[1:] / np.where(s_cl[:-1] > 0, s_cl[:-1], 1.0) - 1.0, np.nan)
        sec_idx_rets[sec_name] = sr

    # Causal leave-one-out peer sector daily return
    sec_to_indices: dict[str, list[int]] = {}
    for j, sec_name in enumerate(sectors):
        sec_to_indices.setdefault(sec_name, []).append(j)

    univ_mean_ret = np.full(t_len, np.nan, dtype=float)
    for t in range(t_len):
        row = close_ret[t]
        fin = np.isfinite(row)
        if np.any(fin):
            univ_mean_ret[t] = float(np.mean(row[fin]))

    sector_loo_ret = np.full((t_len, n_sym), np.nan, dtype=float)
    for j, sec_name in enumerate(sectors):
        peers = [p for p in sec_to_indices.get(sec_name, []) if p != j]
        if len(peers) >= 2:
            peer_mat = close_ret[:, peers]
            cnt = np.sum(np.isfinite(peer_mat), axis=1)
            s_sum = np.sum(np.where(np.isfinite(peer_mat), peer_mat, 0.0), axis=1)
            sector_loo_ret[:, j] = np.where(cnt > 0, s_sum / np.maximum(cnt, 1), np.nan)
        elif sec_name in sec_idx_rets:
            sector_loo_ret[:, j] = sec_idx_rets[sec_name]
        elif sec_name == "HEALTHCARE" and "PHARMA" in sec_idx_rets:
            sector_loo_ret[:, j] = sec_idx_rets["PHARMA"]
        else:
            all_other = [p for p in range(n_sym) if p != j]
            oth_mat = close_ret[:, all_other]
            cnt = np.sum(np.isfinite(oth_mat), axis=1)
            s_sum = np.sum(np.where(np.isfinite(oth_mat), oth_mat, 0.0), axis=1)
            sector_loo_ret[:, j] = np.where(cnt > 0, s_sum / np.maximum(cnt, 1), np.nan)
        # Fallback if index bar missing on isolated date
        miss = ~np.isfinite(sector_loo_ret[:, j]) & np.isfinite(univ_mean_ret)
        sector_loo_ret[miss, j] = univ_mean_ret[miss]

    # Strictly causal 126d rolling market beta
    beta_126 = np.full((t_len, n_sym), 1.0, dtype=float)
    for t in range(126, t_len):
        rb = bench_ret[t - 125 : t + 1]
        if np.any(~np.isfinite(rb)):
            continue
        vb = float(np.var(rb, ddof=1))
        if vb <= 1e-12:
            continue
        rb_c = rb - np.mean(rb)
        ra = close_ret[t - 125 : t + 1, :]
        # Vectorized covariance across stocks with finite window
        fin = np.all(np.isfinite(ra), axis=0)
        if np.any(fin):
            ra_f = ra[:, fin]
            ra_c = ra_f - np.mean(ra_f, axis=0, keepdims=True)
            covs = np.sum(ra_c * rb_c[:, None], axis=0) / max(1, len(rb) - 1)
            betas = np.clip(covs / vb, 0.1, 2.5)
            beta_126[t, fin] = betas

    # Causal SMA50 breadth + 4-state market regime
    sma50 = np.full((t_len, n_sym), np.nan, dtype=float)
    for t in range(49, t_len):
        win = cl[t - 49 : t + 1, :]
        fin = np.all(np.isfinite(win), axis=0)
        sma50[t, fin] = np.mean(win[:, fin], axis=0)
    above_50 = (cl > sma50) & np.isfinite(sma50) & np.isfinite(cl)
    valid_sma = np.sum(np.isfinite(sma50), axis=1)
    breadth = np.where(valid_sma > 0, np.sum(above_50, axis=1) / np.maximum(1, valid_sma), 0.5)

    regimes: list[str] = ["CHOPPY_SIDEWAYS"] * t_len
    for t in range(200, t_len):
        b_sma200 = float(np.mean(bench_close[t - 199 : t + 1]))
        b_vol20 = float(np.std(bench_ret[t - 19 : t + 1], ddof=1) * math.sqrt(252.0))
        b_ret20 = float(bench_close[t] / bench_close[t - 20] - 1.0)
        if b_vol20 >= 0.22 or b_ret20 <= -0.06:
            regimes[t] = "HIGH_VOL_STRESS"
        elif bench_close[t] < b_sma200:
            regimes[t] = "BEAR_DOWNTREND"
        elif b_vol20 < 0.18 and float(breadth[t]) >= 0.50:
            regimes[t] = "BULL_TREND"
        else:
            regimes[t] = "CHOPPY_SIDEWAYS"

    # Split masks (strictly non-overlapping chronological ranges)
    warmup_m = np.array([d <= WARMUP_END_UTC for d in dates], dtype=bool)
    train_m = np.array([(WARMUP_END_UTC < d <= TRAIN_END_UTC) for d in dates], dtype=bool)
    val_early_m = np.array([(TRAIN_END_UTC < d <= VAL_EARLY_END_UTC) for d in dates], dtype=bool)
    val_late_m = np.array([(VAL_EARLY_END_UTC < d <= VAL_END_UTC) for d in dates], dtype=bool)
    val_m = val_early_m | val_late_m
    split_masks = {
        "WARMUP": warmup_m,
        "TRAIN": train_m,
        "VAL_EARLY": val_early_m,
        "VAL_LATE": val_late_m,
        "VALIDATION": val_m,
    }

    # Precompute boundary-masked executable forward returns: entry O[t+1], exit O[t+1+h]
    train_end_idx = bisect_left(dates, TRAIN_END_UTC)  # first idx > TRAIN_END_UTC if equal
    # Careful: include exact <= TRAIN_END_UTC in TRAIN
    last_train_idx = -1
    for idx, d in enumerate(dates):
        if d <= TRAIN_END_UTC:
            last_train_idx = idx
    _ = train_end_idx

    fwd_ret: dict[int, np.ndarray] = {}
    fwd_bench_ret: dict[int, np.ndarray] = {}
    fwd_mkt_neutral: dict[int, np.ndarray] = {}
    fwd_sec_neutral: dict[int, np.ndarray] = {}

    for h in HORIZONS:
        fr = np.full((t_len, n_sym), np.nan, dtype=float)
        fbr = np.full(t_len, np.nan, dtype=float)
        for t in range(0, t_len - h - 1):
            # Boundary guard: TRAIN decision at t cannot exit inside VALIDATION
            if last_train_idx >= 0 and t <= last_train_idx and (t + 1 + h) > last_train_idx:
                continue
            entry_o = op[t + 1, :]
            exit_o = op[t + 1 + h, :]
            ok = (entry_o > 0) & (exit_o > 0) & np.isfinite(entry_o) & np.isfinite(exit_o)
            fr[t, ok] = exit_o[ok] / entry_o[ok] - 1.0
            if bench_open[t + 1] > 0 and bench_open[t + 1 + h] > 0:
                fbr[t] = float(bench_open[t + 1 + h] / bench_open[t + 1] - 1.0)
            else:
                fbr[t] = float(bench_close[t + 1 + h] / bench_close[t + 1] - 1.0)

        fmn = fr - beta_126 * fbr[:, None]

        fsn = np.full((t_len, n_sym), np.nan, dtype=float)
        for j, sec_name in enumerate(sectors):
            peers = [p for p in sec_to_indices.get(sec_name, []) if p != j]
            if len(peers) >= 2:
                peer_fwd_mat = fr[:, peers]
                p_cnt = np.sum(np.isfinite(peer_fwd_mat), axis=1)
                p_sum = np.sum(np.where(np.isfinite(peer_fwd_mat), peer_fwd_mat, 0.0), axis=1)
                peer_fwd = np.where(p_cnt > 0, p_sum / np.maximum(p_cnt, 1), np.nan)
                fsn[:, j] = fr[:, j] - peer_fwd
            else:
                fsn[:, j] = fr[:, j] - fbr

        fwd_ret[h] = fr
        fwd_bench_ret[h] = fbr
        fwd_mkt_neutral[h] = fmn
        fwd_sec_neutral[h] = fsn

    return AlignedPanel(
        dates=dates,
        date_isos=date_isos,
        symbols=symbols,
        sectors=sectors,
        open=op,
        high=hi,
        low=lo,
        close=cl,
        volume=vol,
        valid_mask=valid_mask,
        close_ret=close_ret,
        bench_open=bench_open,
        bench_close=bench_close,
        bench_ret=bench_ret,
        gold_close=gold_close,
        sector_loo_ret=sector_loo_ret,
        beta_126=beta_126,
        regimes=regimes,
        breadth_above_sma50=breadth,
        split_masks=split_masks,
        fwd_ret=fwd_ret,
        fwd_bench_ret=fwd_bench_ret,
        fwd_mkt_neutral=fwd_mkt_neutral,
        fwd_sec_neutral=fwd_sec_neutral,
        dataset_sha256=dataset.dataset_sha256,
    )
