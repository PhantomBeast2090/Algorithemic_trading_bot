"""Deterministic causal quantitative helpers shared across Phase 3 agents."""

from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np

from backend.marketdata.models import Candle
from backtesting.costs import CostModel

_IST = ZoneInfo("Asia/Kolkata")


def pct_change(closes: list[float], lookback: int) -> float:
    if len(closes) <= lookback or closes[-(lookback + 1)] <= 0:
        return 0.0
    return (closes[-1] / closes[-(lookback + 1)] - 1.0) * 100.0


def sma(closes: list[float], period: int) -> float | None:
    if len(closes) < period or period <= 0:
        return None
    return float(sum(closes[-period:]) / period)


def series_with_live(
    candles: list[Candle],
    live_price: float | None,
    *,
    live_ts: datetime | None = None,
) -> list[float]:
    """Return close history updated causally with ``live_price``.

    If ``live_ts`` shares the same IST trading date as the latest bar in
    ``candles``, replaces ``closes[-1]`` in-place rather than shifting daily
    lookbacks by an extra pseudo-day bar.
    """
    closes = [float(c.close) for c in candles if math.isfinite(c.close) and c.close > 0]
    if live_price is None or not math.isfinite(live_price) or live_price <= 0:
        return closes
    if not closes:
        return [float(live_price)]
    if live_ts is not None and candles:
        last_ist = candles[-1].start_time.astimezone(_IST).date()
        live_ist = (
            live_ts.replace(tzinfo=_IST) if live_ts.tzinfo is None else live_ts.astimezone(_IST)
        ).date()
        if live_ist == last_ist:
            closes[-1] = float(live_price)
            return closes
    if abs(live_price - closes[-1]) / closes[-1] > 1e-6:
        closes.append(float(live_price))
    return closes


def rsi_wilder(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    deltas = np.diff(np.asarray(closes[-(period * 3 + 1) :], dtype=float))
    gains = np.maximum(deltas, 0.0)
    losses = np.maximum(-deltas, 0.0)
    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    for g, loss in zip(gains[period:], losses[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + float(g)) / period
        avg_loss = (avg_loss * (period - 1) + float(loss)) / period
    if avg_loss <= 1e-12:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return float(100.0 - 100.0 / (1.0 + rs))


def log_trend_r2(closes: list[float], window: int = 63) -> tuple[float, float]:
    """Return ``(R^2, annualized_log_slope_pct)`` over trailing ``window`` closes."""
    if len(closes) < max(15, window):
        return 0.0, 0.0
    sub = np.asarray(closes[-window:], dtype=float)
    if np.any(sub <= 0):
        return 0.0, 0.0
    y = np.log(sub)
    x = np.arange(len(y), dtype=float)
    x_mean = float(np.mean(x))
    y_mean = float(np.mean(y))
    ss_xx = float(np.sum((x - x_mean) ** 2))
    if ss_xx <= 1e-12:
        return 0.0, 0.0
    slope = float(np.sum((x - x_mean) * (y - y_mean)) / ss_xx)
    y_hat = y_mean + slope * (x - x_mean)
    ss_tot = float(np.sum((y - y_mean) ** 2))
    ss_res = float(np.sum((y - y_hat) ** 2))
    r2 = max(0.0, min(1.0, 1.0 - (ss_res / ss_tot))) if ss_tot > 1e-12 else 0.0
    return r2, slope * 252.0 * 100.0


def efficiency_ratio(closes: list[float], window: int = 20) -> float:
    """Kaufman efficiency ratio |net change| / sum(|bar changes|) in [0, 1]."""
    if len(closes) < window + 1:
        return 0.0
    sub = closes[-(window + 1) :]
    net = abs(sub[-1] - sub[0])
    path = sum(abs(sub[i] - sub[i - 1]) for i in range(1, len(sub)))
    return float(net / path) if path > 1e-12 else 0.0


def atr_from_candles(candles: list[Candle], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(candles)):
        prev_c = candles[i - 1].close
        cur = candles[i]
        tr = max(cur.high - cur.low, abs(cur.high - prev_c), abs(cur.low - prev_c))
        if math.isfinite(tr) and tr >= 0:
            trs.append(float(tr))
    if not trs:
        return 0.0
    tail = trs[-period:] if len(trs) >= period else trs
    return float(sum(tail) / len(tail))


def adx_proxy(candles: list[Candle], period: int = 14) -> float:
    """Causal Wilder Directional Index strength in [0, 100]."""
    if len(candles) < period * 2 + 1:
        return 0.0
    sub = candles[-(period * 3 + 1) :]
    tr_list: list[float] = []
    plus_dm: list[float] = []
    minus_dm: list[float] = []
    for i in range(1, len(sub)):
        cur, prev = sub[i], sub[i - 1]
        up_move = cur.high - prev.high
        down_move = prev.low - cur.low
        tr = max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        tr_list.append(max(tr, 1e-9))
        plus_dm.append(up_move if (up_move > down_move and up_move > 0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0) else 0.0)
    if len(tr_list) < period:
        return 0.0
    dx_vals: list[float] = []
    for end in range(period, len(tr_list) + 1):
        tr_sum = sum(tr_list[end - period : end])
        p_sum = sum(plus_dm[end - period : end])
        m_sum = sum(minus_dm[end - period : end])
        if tr_sum <= 1e-9:
            continue
        p_di = 100.0 * p_sum / tr_sum
        m_di = 100.0 * m_sum / tr_sum
        denom = p_di + m_di
        dx_vals.append(100.0 * abs(p_di - m_di) / denom if denom > 1e-9 else 0.0)
    if not dx_vals:
        return 0.0
    tail = dx_vals[-period:] if len(dx_vals) >= period else dx_vals
    return float(sum(tail) / len(tail))


def ann_vol_from_closes(closes: list[float], window: int = 20) -> float:
    if len(closes) < 5:
        return 0.0
    arr = np.asarray(closes[-(window + 1) :], dtype=float)
    arr = arr[arr > 0]
    if len(arr) < 4:
        return 0.0
    rets = np.diff(arr) / arr[:-1]
    rets = rets[np.isfinite(rets)]
    if len(rets) < 3:
        return 0.0
    return float(np.std(rets, ddof=1) * math.sqrt(252.0))


def pearson_corr_and_beta(
    asset_closes: list[float], bench_closes: list[float], window: int = 63
) -> tuple[float, float]:
    """Return ``(correlation, beta)`` over overlapping trailing ``window`` daily returns."""
    n = min(len(asset_closes), len(bench_closes), window + 1)
    if n < 15:
        return 0.0, 1.0
    a = np.asarray(asset_closes[-n:], dtype=float)
    b = np.asarray(bench_closes[-n:], dtype=float)
    if np.any(a <= 0) or np.any(b <= 0):
        return 0.0, 1.0
    ra = np.diff(a) / a[:-1]
    rb = np.diff(b) / b[:-1]
    if len(ra) < 10 or np.std(ra) <= 1e-12 or np.std(rb) <= 1e-12:
        return 0.0, 1.0
    corr = float(np.corrcoef(ra, rb)[0, 1])
    var_b = float(np.var(rb, ddof=1))
    cov_ab = float(np.cov(ra, rb, ddof=1)[0, 1])
    beta = (cov_ab / var_b) if var_b > 1e-12 else 1.0
    return (
        corr if math.isfinite(corr) else 0.0,
        beta if math.isfinite(beta) else 1.0,
    )


def estimate_delivery_round_trip_cost(
    *,
    entry_price: float,
    exit_price: float,
    notional_inr: float = 15_000.0,
    slippage_bps_per_side: float = 5.0,
) -> tuple[float, float, int]:
    """Estimate round-trip Upstox CNC statutory + brokerage + DP + slippage costs.

    Returns ``(total_cost_inr, total_cost_pct_of_entry_notional, share_qty)``.
    """
    if entry_price <= 0 or notional_inr <= 0:
        return 0.0, 0.0, 0
    qty = max(1, int(notional_inr // entry_price))
    eff_exit = exit_price if exit_price > 0 else entry_price
    cost_model = CostModel.upstox_delivery()
    buy_fee = cost_model.charges(price=entry_price, quantity=qty, is_buy=True)
    sell_fee = cost_model.charges(price=eff_exit, quantity=qty, is_buy=False)
    entry_val = entry_price * qty
    exit_val = eff_exit * qty
    slip_inr = (slippage_bps_per_side / 10_000.0) * (entry_val + exit_val)
    total_inr = buy_fee + sell_fee + slip_inr
    cost_pct = (total_inr / entry_val * 100.0) if entry_val > 0 else 0.0
    return float(total_inr), float(cost_pct), qty
