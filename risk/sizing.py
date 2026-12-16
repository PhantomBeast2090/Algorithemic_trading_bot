"""Position sizing algorithms.

Each function returns an integer share quantity given account and trade inputs.
Sizing is deliberately separate from strategy logic so any strategy can use any
sizing method (composition over inheritance).
"""

from __future__ import annotations


def fixed_fractional_quantity(
    *,
    equity: float,
    risk_per_trade_pct: float,
    entry_price: float,
    stop_price: float,
) -> int:
    """Risk a fixed fraction of equity per trade.

    Quantity = (equity * risk%) / per-share risk, where per-share risk is the
    distance between entry and stop. This is the standard, robust default.
    """
    if entry_price <= 0 or risk_per_trade_pct <= 0:
        return 0
    per_share_risk = abs(entry_price - stop_price)
    if per_share_risk <= 0:
        return 0
    risk_budget = equity * (risk_per_trade_pct / 100.0)
    return max(0, int(risk_budget // per_share_risk))


def atr_stop_price(
    *,
    entry_price: float,
    atr: float,
    atr_multiple: float,
    is_long: bool,
) -> float:
    """Volatility-based stop: entry -/+ (atr_multiple * ATR)."""
    offset = atr_multiple * atr
    return entry_price - offset if is_long else entry_price + offset


def fractional_kelly_fraction(
    *,
    win_rate: float,
    win_loss_ratio: float,
    kelly_fraction: float = 0.5,
) -> float:
    """Return the fraction of equity to risk using fractional Kelly.

    Full Kelly f* = W - (1 - W) / R, where W = win rate (0..1) and R = avg
    win / avg loss. Full Kelly is too aggressive in practice, so we scale it
    (default half-Kelly) and clamp to [0, 1]. Returns 0 for a non-positive edge.
    """
    if win_loss_ratio <= 0:
        return 0.0
    full_kelly = win_rate - (1.0 - win_rate) / win_loss_ratio
    if full_kelly <= 0:
        return 0.0
    return max(0.0, min(1.0, full_kelly * kelly_fraction))
