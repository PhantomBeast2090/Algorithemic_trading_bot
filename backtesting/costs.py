"""Transaction cost model for Indian intraday equity (NSE).

Approximates the real charges a retail intraday trade incurs so backtest PnL is
realistic rather than gross. Rates are configurable and reflect typical
discount-broker intraday equity charges; verify against your broker's latest
schedule. Charges modeled: brokerage, STT, exchange txn charge, SEBI fee, IPFT,
GST, and stamp duty. Slippage is applied separately by the engine.

All modeled fees and slippage are clearly marked as estimated when broker
contract-note charges are unavailable (e.g., Upstox Sandbox).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(slots=True, frozen=True)
class ChargeBreakdown:
    """Itemized estimated statutory & brokerage fee breakdown for one order leg."""

    turnover: float
    brokerage: float
    exchange_txn: float
    sebi: float
    ipft: float
    gst: float
    stt: float
    stamp_duty: float
    total: float
    is_buy: bool
    schedule_name: str
    is_estimated: bool = True
    dp_charge: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True, frozen=True)
class CostModel:
    # Brokerage: min(flat_per_order, pct * turnover) per executed order.
    brokerage_flat: float = 20.0
    brokerage_pct: float = 0.0003  # 0.03% default; see upstox_intraday() for 0.1% cap ₹20
    stt_pct_sell: float = 0.00025  # 0.025% STT on intraday sell side
    exchange_txn_pct: float = 0.0000297  # NSE 0.00297%
    sebi_pct: float = 0.000001  # ₹10 per crore (0.0001%)
    stamp_duty_pct_buy: float = 0.00003  # 0.003% buy side only
    gst_pct: float = 0.18  # 18% on (brokerage + exchange txn + sebi + ipft + dp)
    ipft_pct: float = 0.0  # NSE IPFT: ₹10 per crore (0.0001%) when enabled
    schedule_name: str = "nse_intraday_estimated"
    stt_pct_buy: float = 0.0  # 0.1% STT on buy side for equity delivery (CNC)
    dp_charge_sell: float = 0.0  # ₹20 flat DP charge on sell side (before GST)

    @classmethod
    def upstox_intraday(cls) -> CostModel:
        """Schedule aligned with Upstox NSE Equity Intraday pricing (0.1% or Rs 20 + IPFT)."""
        return cls(
            brokerage_flat=20.0,
            brokerage_pct=0.001,
            stt_pct_sell=0.00025,
            exchange_txn_pct=0.0000297,
            sebi_pct=0.000001,
            stamp_duty_pct_buy=0.00003,
            gst_pct=0.18,
            ipft_pct=0.000001,
            schedule_name="upstox_nse_intraday_estimated",
        )

    @classmethod
    def upstox_delivery(cls) -> CostModel:
        """Schedule aligned with Upstox NSE Equity Delivery (CNC) pricing + sell DP fee."""
        return cls(
            brokerage_flat=20.0,
            brokerage_pct=0.025,
            stt_pct_sell=0.001,
            exchange_txn_pct=0.0000297,
            sebi_pct=0.000001,
            stamp_duty_pct_buy=0.00015,
            gst_pct=0.18,
            ipft_pct=0.000001,
            schedule_name="upstox_nse_delivery_estimated",
            stt_pct_buy=0.001,
            dp_charge_sell=20.0,
        )

    def brokerage(self, turnover: float) -> float:
        if not math.isfinite(turnover) or turnover < 0:
            raise ValueError(f"turnover must be finite and >= 0, got {turnover}")
        return min(self.brokerage_flat, self.brokerage_pct * turnover)

    def itemized_charges(
        self, *, price: float, quantity: int, is_buy: bool
    ) -> ChargeBreakdown:
        """Return itemized estimated charges for one executed order leg."""
        if not math.isfinite(price) or price < 0:
            raise ValueError(f"price must be finite and >= 0, got {price}")
        if quantity < 0:
            raise ValueError(f"quantity must be >= 0, got {quantity}")
        if price == 0 or quantity == 0:
            return ChargeBreakdown(
                turnover=0.0,
                brokerage=0.0,
                exchange_txn=0.0,
                sebi=0.0,
                ipft=0.0,
                gst=0.0,
                stt=0.0,
                stamp_duty=0.0,
                total=0.0,
                is_buy=is_buy,
                schedule_name=self.schedule_name,
                is_estimated=True,
                dp_charge=0.0,
            )

        turnover = float(price) * int(quantity)
        brokerage = self.brokerage(turnover)
        exchange = self.exchange_txn_pct * turnover
        sebi = self.sebi_pct * turnover
        ipft = self.ipft_pct * turnover
        dp = self.dp_charge_sell if (not is_buy and quantity > 0) else 0.0
        gst = self.gst_pct * (brokerage + exchange + sebi + ipft + dp)
        stt = (self.stt_pct_buy * turnover) if is_buy else (self.stt_pct_sell * turnover)
        stamp = self.stamp_duty_pct_buy * turnover if is_buy else 0.0
        total = brokerage + exchange + sebi + ipft + dp + gst + stt + stamp
        return ChargeBreakdown(
            turnover=turnover,
            brokerage=brokerage,
            exchange_txn=exchange,
            sebi=sebi,
            ipft=ipft,
            gst=gst,
            stt=stt,
            stamp_duty=stamp,
            total=total,
            is_buy=is_buy,
            schedule_name=self.schedule_name,
            is_estimated=True,
            dp_charge=dp,
        )

    def charges(self, *, price: float, quantity: int, is_buy: bool) -> float:
        """Return total charges for one executed order leg."""
        return self.itemized_charges(price=price, quantity=quantity, is_buy=is_buy).total

    def round_trip_cost(
        self,
        *,
        entry_price: float,
        exit_price: float,
        quantity: int,
        is_short: bool = False,
    ) -> float:
        """Return total round-trip charges (long: BUY->SELL, short: SELL->BUY)."""
        entry_leg = self.itemized_charges(
            price=entry_price, quantity=quantity, is_buy=not is_short
        )
        exit_leg = self.itemized_charges(
            price=exit_price, quantity=quantity, is_buy=is_short
        )
        return entry_leg.total + exit_leg.total

    def breakeven_price(
        self,
        *,
        entry_price: float,
        quantity: int,
        is_short: bool = False,
        slippage_pct: float = 0.0,
        spread_bps: float = 0.0,
    ) -> float:
        """Compute fee-, slippage-, and spread-aware breakeven exit price."""
        if entry_price <= 0 or quantity <= 0:
            return entry_price
        extra_pct = max(0.0, slippage_pct) + max(0.0, spread_bps) / 10_000.0
        est_exit = entry_price
        for _ in range(4):
            rt_cost = self.round_trip_cost(
                entry_price=entry_price,
                exit_price=est_exit,
                quantity=quantity,
                is_short=is_short,
            )
            per_share = rt_cost / quantity
            if is_short:
                est_exit = entry_price - per_share - entry_price * extra_pct
            else:
                est_exit = entry_price + per_share + entry_price * extra_pct
        return max(0.0, est_exit)
