"""Transaction cost model for Indian intraday equity (NSE).

Approximates the real charges a retail intraday trade incurs so backtest PnL is
realistic rather than gross. Rates are configurable and reflect typical
discount-broker intraday equity charges; verify against your broker's latest
schedule. Charges modeled: brokerage, STT, exchange txn charge, SEBI fee, GST,
and stamp duty. Slippage is applied separately by the engine.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True, frozen=True)
class CostModel:
    # Brokerage: min(flat_per_order, pct * turnover) per executed order.
    brokerage_flat: float = 20.0
    brokerage_pct: float = 0.0003  # 0.03%
    stt_pct_sell: float = 0.00025  # STT on intraday sell side
    exchange_txn_pct: float = 0.0000297  # NSE
    sebi_pct: float = 0.000001
    stamp_duty_pct_buy: float = 0.00003  # buy side only
    gst_pct: float = 0.18  # on (brokerage + exchange txn + sebi)

    def brokerage(self, turnover: float) -> float:
        return min(self.brokerage_flat, self.brokerage_pct * turnover)

    def charges(self, *, price: float, quantity: int, is_buy: bool) -> float:
        """Return total charges for one executed order leg."""
        turnover = price * quantity
        brokerage = self.brokerage(turnover)
        exchange = self.exchange_txn_pct * turnover
        sebi = self.sebi_pct * turnover
        gst = self.gst_pct * (brokerage + exchange + sebi)
        stt = self.stt_pct_sell * turnover if not is_buy else 0.0
        stamp = self.stamp_duty_pct_buy * turnover if is_buy else 0.0
        return brokerage + exchange + sebi + gst + stt + stamp
