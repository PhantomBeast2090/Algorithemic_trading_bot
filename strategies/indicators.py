"""Streaming technical indicators.

Each indicator updates incrementally on every candle (O(1) or bounded-window
per update) so the same code is efficient in both backtest replay and live
tick-driven use. They return None until they have enough data to produce a
valid value.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass


class EMA:
    """Exponential moving average."""

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self._alpha = 2.0 / (period + 1)
        self._value: float | None = None

    def update(self, price: float) -> float:
        if self._value is None:
            self._value = price
        else:
            self._value = self._alpha * price + (1 - self._alpha) * self._value
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class SMA:
    """Simple moving average over a rolling window."""

    def __init__(self, period: int) -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self._period = period
        self._window: deque[float] = deque(maxlen=period)
        self._sum = 0.0
        self._value: float | None = None

    def update(self, price: float) -> float | None:
        if len(self._window) == self._period:
            self._sum -= self._window[0]
        self._window.append(price)
        self._sum += price
        if len(self._window) < self._period:
            return None
        self._value = self._sum / self._period
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class RSI:
    """Wilder's Relative Strength Index."""

    def __init__(self, period: int = 14) -> None:
        self._period = period
        self._prev_close: float | None = None
        self._avg_gain = 0.0
        self._avg_loss = 0.0
        self._count = 0
        self._value: float | None = None

    def update(self, close: float) -> float | None:
        if self._prev_close is None:
            self._prev_close = close
            return None
        change = close - self._prev_close
        self._prev_close = close
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        self._count += 1
        if self._count <= self._period:
            self._avg_gain += gain / self._period
            self._avg_loss += loss / self._period
            if self._count < self._period:
                return None
        else:
            self._avg_gain = (self._avg_gain * (self._period - 1) + gain) / self._period
            self._avg_loss = (self._avg_loss * (self._period - 1) + loss) / self._period
        if self._avg_loss == 0 and self._avg_gain == 0:
            self._value = 50.0
        elif self._avg_loss == 0:
            self._value = 100.0
        else:
            rs = self._avg_gain / self._avg_loss
            self._value = 100.0 - (100.0 / (1.0 + rs))
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class ATR:
    """Average True Range (Wilder smoothing)."""

    def __init__(self, period: int = 14) -> None:
        self._period = period
        self._prev_close: float | None = None
        self._trs: deque[float] = deque(maxlen=period)
        self._value: float | None = None

    def update(self, high: float, low: float, close: float) -> float | None:
        if self._prev_close is None:
            tr = high - low
        else:
            tr = max(high - low, abs(high - self._prev_close), abs(low - self._prev_close))
        self._prev_close = close
        if self._value is None:
            self._trs.append(tr)
            if len(self._trs) == self._period:
                self._value = sum(self._trs) / self._period
        else:
            self._value = (self._value * (self._period - 1) + tr) / self._period
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


class SessionVWAP:
    """Volume-weighted average price, reset per session.

    Call reset() at the start of each trading day. Uses typical price
    (H+L+C)/3 weighted by volume.
    """

    def __init__(self) -> None:
        self._pv = 0.0
        self._vol = 0.0
        self._value: float | None = None

    def reset(self) -> None:
        self._pv = 0.0
        self._vol = 0.0
        self._value = None

    def update(self, high: float, low: float, close: float, volume: float) -> float | None:
        typical = (high + low + close) / 3.0
        self._pv += typical * volume
        self._vol += volume
        if self._vol > 0:
            self._value = self._pv / self._vol
        return self._value

    @property
    def value(self) -> float | None:
        return self._value


@dataclass(slots=True, frozen=True)
class ADXValue:
    adx: float
    plus_di: float
    minus_di: float


class ADX:
    """Wilder's Average Directional Index (+DI, -DI, ADX)."""

    def __init__(self, period: int = 14) -> None:
        if period < 2:
            raise ValueError("period must be >= 2")
        self._period = period
        self._prev_high: float | None = None
        self._prev_low: float | None = None
        self._prev_close: float | None = None
        self._tr_sum = 0.0
        self._pdm_sum = 0.0
        self._mdm_sum = 0.0
        self._tr_smooth: float | None = None
        self._pdm_smooth = 0.0
        self._mdm_smooth = 0.0
        self._dx_window: deque[float] = deque(maxlen=period)
        self._adx: float | None = None
        self._count = 0
        self._value: ADXValue | None = None

    def update(self, high: float, low: float, close: float) -> ADXValue | None:
        if self._prev_high is None or self._prev_low is None or self._prev_close is None:
            self._prev_high = high
            self._prev_low = low
            self._prev_close = close
            return None

        tr = max(
            high - low,
            abs(high - self._prev_close),
            abs(low - self._prev_close),
        )
        up_move = high - self._prev_high
        down_move = self._prev_low - low
        pdm = up_move if (up_move > down_move and up_move > 0) else 0.0
        mdm = down_move if (down_move > up_move and down_move > 0) else 0.0

        self._prev_high = high
        self._prev_low = low
        self._prev_close = close
        self._count += 1

        if self._count <= self._period:
            self._tr_sum += tr
            self._pdm_sum += pdm
            self._mdm_sum += mdm
            if self._count < self._period:
                return None
            self._tr_smooth = self._tr_sum
            self._pdm_smooth = self._pdm_sum
            self._mdm_smooth = self._mdm_sum
        else:
            assert self._tr_smooth is not None
            self._tr_smooth = self._tr_smooth - (self._tr_smooth / self._period) + tr
            self._pdm_smooth = self._pdm_smooth - (self._pdm_smooth / self._period) + pdm
            self._mdm_smooth = self._mdm_smooth - (self._mdm_smooth / self._period) + mdm

        if self._tr_smooth <= 0:
            plus_di = 0.0
            minus_di = 0.0
        else:
            plus_di = 100.0 * (self._pdm_smooth / self._tr_smooth)
            minus_di = 100.0 * (self._mdm_smooth / self._tr_smooth)

        di_sum = plus_di + minus_di
        dx = 100.0 * abs(plus_di - minus_di) / di_sum if di_sum > 0 else 0.0

        if self._adx is None:
            self._dx_window.append(dx)
            if len(self._dx_window) < self._period:
                return None
            self._adx = sum(self._dx_window) / self._period
        else:
            self._adx = ((self._adx * (self._period - 1)) + dx) / self._period

        self._value = ADXValue(adx=self._adx, plus_di=plus_di, minus_di=minus_di)
        return self._value

    @property
    def value(self) -> ADXValue | None:
        return self._value


@dataclass(slots=True, frozen=True)
class DonchianValue:
    upper: float
    lower: float
    mid: float


class DonchianChannel:
    """Strictly causal Donchian channel over the PRIOR ``period`` bars.

    ``update(high, low)`` returns the channel computed strictly from the prior
    ``period`` completed bars BEFORE folding in the current bar, preventing
    same-bar self-inclusion bias on breakout checks.
    """

    def __init__(self, period: int = 20) -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self._period = period
        self._highs: deque[float] = deque(maxlen=period)
        self._lows: deque[float] = deque(maxlen=period)
        self._prior_value: DonchianValue | None = None

    def update(self, high: float, low: float) -> DonchianValue | None:
        prior: DonchianValue | None = None
        if len(self._highs) == self._period:
            hi = max(self._highs)
            lo = min(self._lows)
            prior = DonchianValue(upper=hi, lower=lo, mid=(hi + lo) / 2.0)
        self._prior_value = prior
        self._highs.append(high)
        self._lows.append(low)
        return prior

    @property
    def prior_value(self) -> DonchianValue | None:
        return self._prior_value

    @property
    def current_value(self) -> DonchianValue | None:
        if len(self._highs) < self._period:
            return None
        hi = max(self._highs)
        lo = min(self._lows)
        return DonchianValue(upper=hi, lower=lo, mid=(hi + lo) / 2.0)


class RollingStats:
    """Streaming rolling mean, sample std, and z-score over ``period`` values."""

    def __init__(self, period: int = 20) -> None:
        if period < 2:
            raise ValueError("period must be >= 2")
        self._period = period
        self._window: deque[float] = deque(maxlen=period)
        self._value: tuple[float, float, float] | None = None

    def update(self, val: float) -> tuple[float, float, float] | None:
        self._window.append(val)
        if len(self._window) < self._period:
            return None
        n = len(self._window)
        mean = sum(self._window) / n
        var = sum((x - mean) ** 2 for x in self._window) / (n - 1)
        std = math.sqrt(var)
        z = (val - mean) / std if std > 0 else 0.0
        self._value = (mean, std, z)
        return self._value

    @property
    def value(self) -> tuple[float, float, float] | None:
        return self._value


@dataclass(slots=True, frozen=True)
class VolatilitySnapshot:
    short_vol: float
    long_vol: float
    vol_ratio: float
    last_return_zscore: float


class RealizedVolatility:
    """Streaming annualized log-return volatility and short/long vol ratio."""

    def __init__(
        self,
        short_period: int = 10,
        long_period: int = 30,
        periods_per_year: float = 252.0,
    ) -> None:
        if short_period < 2 or long_period < short_period:
            raise ValueError("require 2 <= short_period <= long_period")
        self._short_period = short_period
        self._long_period = long_period
        self._ann_factor = math.sqrt(periods_per_year)
        self._prev_close: float | None = None
        self._returns: deque[float] = deque(maxlen=long_period)
        self._value: VolatilitySnapshot | None = None

    def update(self, close: float) -> VolatilitySnapshot | None:
        if close <= 0:
            return self._value
        if self._prev_close is None or self._prev_close <= 0:
            self._prev_close = close
            return None
        log_ret = math.log(close / self._prev_close)
        self._prev_close = close
        self._returns.append(log_ret)
        if len(self._returns) < self._long_period:
            return None

        long_list = list(self._returns)
        short_list = long_list[-self._short_period :]
        long_mean = sum(long_list) / len(long_list)
        long_var = sum((r - long_mean) ** 2 for r in long_list) / (len(long_list) - 1)
        long_std = math.sqrt(long_var)

        short_mean = sum(short_list) / len(short_list)
        short_var = sum((r - short_mean) ** 2 for r in short_list) / (len(short_list) - 1)
        short_std = math.sqrt(short_var)

        short_ann = short_std * self._ann_factor
        long_ann = long_std * self._ann_factor
        vol_ratio = (short_std / long_std) if long_std > 0 else 1.0
        z = ((log_ret - long_mean) / long_std) if long_std > 0 else 0.0

        self._value = VolatilitySnapshot(
            short_vol=short_ann,
            long_vol=long_ann,
            vol_ratio=vol_ratio,
            last_return_zscore=z,
        )
        return self._value

    @property
    def value(self) -> VolatilitySnapshot | None:
        return self._value
