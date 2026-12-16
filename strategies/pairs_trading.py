"""Statistical Arbitrage / Pairs Trading strategy.

Hypothesis:
  Economically linked NSE peers (e.g., same-sector banks, IT majors, or PSU
  utilities) share common risk factors so their log-price spread is mean-reverting
  (cointegrated). Extreme z-score deviations of the spread revert toward equilibrium.

Mathematical Logic:
  - Rolling OLS regression over the past ``lookback`` bars:
    ``log(P_A) = alpha + beta * log(P_B) + spread``
  - Stationarity / cointegration check (Engle-Granger residual ADF t-stat proxy):
    ``Delta(spread_t) = phi * spread_{t-1} + c + eps_t``, ``t = phi / SE(phi)``
  - Ornstein-Uhlenbeck half-life: ``half_life = -ln(2) / phi`` (when ``phi < 0``)
  - Spread z-score: ``z = (spread_t - mean(spread)) / std(spread)``

Entry Rules:
  1. Lookback window full (``len >= lookback``).
  2. Correlation of log-returns >= ``min_correlation``, ADF t-stat <= ``max_adf_tstat``,
     and ``min_half_life <= half_life <= max_half_life``.
  3. If ``z <= -entry_z``: ``ENTER_LONG_SPREAD`` (long A, short beta*B; or long A).
  4. If ``z >= entry_z`` and not ``long_only``: ``ENTER_SHORT_SPREAD`` (short A, long beta*B).

Exit Rules:
  - Mean reversion: ``|z| <= exit_z`` -> ``EXIT_SPREAD``.
  - Statistical stop-loss: ``|z| >= stop_z`` (structural spread breakdown) -> ``EXIT_SPREAD``.
  - Time stop: ``holding_bars >= max_holding_bars`` -> ``EXIT_SPREAD``.

Position Sizing & Risk Management:
  - Dollar-neutral allocation capped by available capital inside ``PairBacktestEngine``,
    with transaction costs and slippage applied on BOTH legs.
  - Note: Shorting equity cash intraday requires MIS / F&O / SLB; ``long_only=True``
    supports cash-equity delivery/swing accounts.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
from numpy.typing import NDArray

from backend.marketdata.models import Candle


class PairSignalType(StrEnum):
    HOLD = "HOLD"
    ENTER_LONG_SPREAD = "ENTER_LONG_SPREAD"
    ENTER_SHORT_SPREAD = "ENTER_SHORT_SPREAD"
    EXIT_SPREAD = "EXIT_SPREAD"


@dataclass(slots=True)
class PairSignal:
    type: PairSignalType
    symbol_a: str
    symbol_b: str
    hedge_ratio: float
    zscore: float
    half_life: float
    adf_tstat: float
    reason: str = ""


@dataclass(slots=True, frozen=True)
class CointegrationStats:
    alpha: float
    beta: float
    correlation: float
    adf_tstat: float
    half_life: float
    spread_mean: float
    spread_std: float
    last_spread: float
    zscore: float


def estimate_cointegration(
    log_a: NDArray[np.float64], log_b: NDArray[np.float64]
) -> CointegrationStats:
    """Compute OLS hedge ratio, log-return correlation, ADF t-stat, and OU half-life."""
    n = len(log_a)
    if n < 10 or len(log_b) != n:
        raise ValueError("log_a and log_b must have identical length >= 10")

    da = np.diff(log_a)
    db = np.diff(log_b)
    std_da = float(np.std(da))
    std_db = float(np.std(db))
    corr = (
        float(np.corrcoef(da, db)[0, 1]) if std_da > 0 and std_db > 0 else 0.0
    )

    design = np.column_stack((log_b, np.ones(n, dtype=np.float64)))
    coeffs, _, _, _ = np.linalg.lstsq(design, log_a, rcond=None)
    beta = float(coeffs[0])
    alpha = float(coeffs[1])

    spread = log_a - (alpha + beta * log_b)
    s_mean = float(np.mean(spread))
    s_std = float(np.std(spread, ddof=1))
    last_s = float(spread[-1])
    z = (last_s - s_mean) / s_std if s_std > 1e-12 else 0.0

    # Lag-1 AR(1) ADF proxy: ds = phi * s_{t-1} + c + eps
    ds = np.diff(spread)
    s_lag = spread[:-1]
    adf_design = np.column_stack((s_lag, np.ones(len(s_lag), dtype=np.float64)))
    adf_coef, _, _, _ = np.linalg.lstsq(adf_design, ds, rcond=None)
    phi = float(adf_coef[0])
    resid = ds - adf_design @ adf_coef
    dof = max(1, len(ds) - 2)
    sigma2 = float(np.sum(resid**2)) / dof
    xtx = adf_design.T @ adf_design
    try:
        cov_phi = sigma2 * float(np.linalg.pinv(xtx)[0, 0])
        se_phi = math.sqrt(max(0.0, cov_phi))
    except np.linalg.LinAlgError:
        se_phi = 0.0
    adf_t = (phi / se_phi) if se_phi > 1e-12 else 0.0
    half_life = (-math.log(2.0) / phi) if phi < -1e-9 else math.inf

    return CointegrationStats(
        alpha=alpha,
        beta=beta,
        correlation=corr,
        adf_tstat=adf_t,
        half_life=half_life,
        spread_mean=s_mean,
        spread_std=s_std,
        last_spread=last_s,
        zscore=z,
    )


class PairsTradingStrategy:
    """Rolling cointegration & spread z-score pairs strategy."""

    name = "pairs_trading"

    def __init__(
        self,
        *,
        lookback: int = 60,
        entry_z: float = 2.0,
        exit_z: float = 0.25,
        stop_z: float = 3.5,
        min_correlation: float = 0.45,
        max_adf_tstat: float = -2.0,
        min_half_life: float = 2.0,
        max_half_life: float = 40.0,
        max_holding_bars: int = 30,
        long_only: bool = False,
    ) -> None:
        if lookback < 20:
            raise ValueError("lookback must be >= 20")
        if not (0.0 <= exit_z < entry_z < stop_z):
            raise ValueError("require 0 <= exit_z < entry_z < stop_z")
        self._lookback = lookback
        self._entry_z = entry_z
        self._exit_z = exit_z
        self._stop_z = stop_z
        self._min_corr = min_correlation
        self._max_adf_tstat = max_adf_tstat
        self._min_hl = min_half_life
        self._max_hl = max_half_life
        self._max_holding_bars = max_holding_bars
        self._long_only = long_only
        self.reset()

    def reset(self) -> None:
        self._log_a: deque[float] = deque(maxlen=self._lookback)
        self._log_b: deque[float] = deque(maxlen=self._lookback)
        self._position_side: int = 0  # +1 long spread, -1 short spread, 0 flat
        self._bars_held: int = 0

    def on_position_closed(self, *, was_rejected: bool = False) -> None:
        _ = was_rejected
        self._position_side = 0
        self._bars_held = 0

    def on_pair_candles(self, candle_a: Candle, candle_b: Candle) -> PairSignal:
        if candle_a.close <= 0 or candle_b.close <= 0:
            return PairSignal(
                PairSignalType.HOLD,
                candle_a.instrument_token,
                candle_b.instrument_token,
                1.0,
                0.0,
                math.inf,
                0.0,
                reason="invalid_price",
            )

        self._log_a.append(math.log(candle_a.close))
        self._log_b.append(math.log(candle_b.close))
        if len(self._log_a) < self._lookback:
            return PairSignal(
                PairSignalType.HOLD,
                candle_a.instrument_token,
                candle_b.instrument_token,
                1.0,
                0.0,
                math.inf,
                0.0,
                reason="warming_up",
            )

        arr_a = np.asarray(self._log_a, dtype=np.float64)
        arr_b = np.asarray(self._log_b, dtype=np.float64)
        stats = estimate_cointegration(arr_a, arr_b)

        if self._position_side != 0:
            self._bars_held += 1
            reverted = (
                (self._position_side == 1 and stats.zscore >= -self._exit_z)
                or (self._position_side == -1 and stats.zscore <= self._exit_z)
            )
            stop_hit = abs(stats.zscore) >= self._stop_z
            time_stop = self._bars_held >= self._max_holding_bars
            if reverted or stop_hit or time_stop:
                reason = (
                    f"stop_z={stats.zscore:.2f}"
                    if stop_hit
                    else ("time_stop" if time_stop else f"reverted z={stats.zscore:.2f}")
                )
                self._position_side = 0
                self._bars_held = 0
                return PairSignal(
                    PairSignalType.EXIT_SPREAD,
                    candle_a.instrument_token,
                    candle_b.instrument_token,
                    stats.beta,
                    stats.zscore,
                    stats.half_life,
                    stats.adf_tstat,
                    reason=reason,
                )
            return PairSignal(
                PairSignalType.HOLD,
                candle_a.instrument_token,
                candle_b.instrument_token,
                stats.beta,
                stats.zscore,
                stats.half_life,
                stats.adf_tstat,
            )

        cointegrated = (
            stats.beta > 0.1
            and stats.correlation >= self._min_corr
            and stats.adf_tstat <= self._max_adf_tstat
            and self._min_hl <= stats.half_life <= self._max_hl
        )
        if not cointegrated:
            return PairSignal(
                PairSignalType.HOLD,
                candle_a.instrument_token,
                candle_b.instrument_token,
                stats.beta,
                stats.zscore,
                stats.half_life,
                stats.adf_tstat,
                reason="cointegration_filter",
            )

        if stats.zscore <= -self._entry_z:
            self._position_side = 1
            self._bars_held = 0
            return PairSignal(
                PairSignalType.ENTER_LONG_SPREAD,
                candle_a.instrument_token,
                candle_b.instrument_token,
                stats.beta,
                stats.zscore,
                stats.half_life,
                stats.adf_tstat,
                reason=f"z={stats.zscore:.2f} <= -{self._entry_z:.2f}, hl={stats.half_life:.1f}",
            )

        if not self._long_only and stats.zscore >= self._entry_z:
            self._position_side = -1
            self._bars_held = 0
            return PairSignal(
                PairSignalType.ENTER_SHORT_SPREAD,
                candle_a.instrument_token,
                candle_b.instrument_token,
                stats.beta,
                stats.zscore,
                stats.half_life,
                stats.adf_tstat,
                reason=f"z={stats.zscore:.2f} >= +{self._entry_z:.2f}, hl={stats.half_life:.1f}",
            )

        return PairSignal(
            PairSignalType.HOLD,
            candle_a.instrument_token,
            candle_b.instrument_token,
            stats.beta,
            stats.zscore,
            stats.half_life,
            stats.adf_tstat,
        )
