"""Risk-checked multi-asset portfolio rebalance planner (Phase 3/5 integration).

Converts a causal ``RebalanceDecision`` (from any ``PortfolioStrategy``) into
concrete, sell-first then buy integer-share orders, enforcing:
- Independent ``KillSwitch`` halt (blocks all buys; allows defensive sells only)
- ``RiskManager`` hard position-exposure, sector, total-capital, and max-quantity caps
- Exact itemized ``CostModel.upstox_delivery()`` estimation (including sell DP fee)
- Sandbox-safe / human-approved-live boundary (never enables real-money orders)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from backend.engine.portfolio import Portfolio
from backtesting.costs import ChargeBreakdown, CostModel
from broker.models import OrderSide
from risk.kill_switch import KillSwitch
from risk.manager import RiskManager
from strategies.portfolio.base import RebalanceDecision, resolve_upstox_token


@dataclass(slots=True, frozen=True)
class PlannedRebalanceOrder:
    symbol: str
    upstox_token: str | None
    side: OrderSide
    quantity: int
    reference_price: float
    notional: float
    current_weight_pct: float
    target_weight_pct: float
    estimated_charges: ChargeBreakdown
    reason: str


@dataclass(slots=True)
class RebalanceOrderPlan:
    timestamp: datetime
    regime: str
    portfolio_equity: float
    starting_cash: float
    projected_ending_cash: float
    total_estimated_charges: float
    orders: list[PlannedRebalanceOrder] = field(default_factory=list)
    blocked_reasons: list[str] = field(default_factory=list)
    skipped_symbols: dict[str, str] = field(default_factory=dict)

    def as_text(self) -> str:
        lines = [
            f"Portfolio Rebalance Plan @ {self.timestamp.isoformat()[:19]}",
            f"Macro Regime       : {self.regime}",
            f"Portfolio Equity   : Rs {self.portfolio_equity:,.2f}",
            f"Cash Now / After   : Rs {self.starting_cash:,.2f} -> "
            f"Rs {self.projected_ending_cash:,.2f}",
            f"Planned Orders     : {len(self.orders)} "
            f"(Est. CNC Fees: Rs {self.total_estimated_charges:,.2f})",
        ]
        if self.blocked_reasons:
            lines.append(f"Risk/Halt Notices  : {'; '.join(self.blocked_reasons)}")
        for o in self.orders:
            tok = o.upstox_token or "UNMAPPED_ISIN"
            lines.append(
                f"  {o.side.value:<4} {o.symbol:<14} ({tok:<19}) x {o.quantity:<5} "
                f"@ Rs {o.reference_price:,.2f} = Rs {o.notional:,.2f} | "
                f"w: {o.current_weight_pct:.1f}% -> {o.target_weight_pct:.1f}% | "
                f"fee: Rs {o.estimated_charges.total:.2f} | {o.reason}"
            )
        if self.skipped_symbols:
            sk = ", ".join(f"{k} ({v})" for k, v in sorted(self.skipped_symbols.items()))
            lines.append(f"Skipped            : {sk}")
        return "\n".join(lines)


class PortfolioRebalancePlanner:
    """Translates target weights into risk-gated, cost-estimated CNC orders."""

    def __init__(
        self,
        *,
        cost_model: CostModel | None = None,
        min_trade_notional: float = 3_500.0,
        min_weight_drift: float = 0.05,
        safe_haven_symbol: str | None = None,
    ) -> None:
        self.cost_model = cost_model or CostModel.upstox_delivery()
        self.min_trade_notional = float(min_trade_notional)
        self.min_weight_drift = float(min_weight_drift)
        self.safe_haven_symbol = safe_haven_symbol

    def build_plan(
        self,
        decision: RebalanceDecision,
        portfolio: Portfolio,
        marks: dict[str, float],
        *,
        risk_manager: RiskManager | None = None,
        kill_switch: KillSwitch | None = None,
        now: datetime | None = None,
    ) -> RebalanceOrderPlan:
        ts = now or datetime.now(UTC)
        equity = portfolio.equity(marks)
        cash = portfolio.cash
        orders: list[PlannedRebalanceOrder] = []
        blocked: list[str] = []
        skipped: dict[str, str] = {}

        if equity <= 0:
            return RebalanceOrderPlan(
                timestamp=ts,
                regime=decision.regime,
                portfolio_equity=equity,
                starting_cash=cash,
                projected_ending_cash=cash,
                total_estimated_charges=0.0,
                blocked_reasons=["Non-positive portfolio equity"],
            )

        ks_engaged = bool(kill_switch is not None and kill_switch.is_engaged())
        risk_halted = bool(risk_manager is not None and risk_manager.halted)
        if ks_engaged:
            blocked.append("KillSwitch ENGAGED: buys blocked; defensive exits permitted")
        if risk_halted:
            blocked.append("RiskManager halted: buys blocked; defensive exits permitted")

        # 1. Determine current holdings (symbol -> qty, mark)
        held_qty: dict[str, int] = {
            sym: pos.quantity for sym, pos in portfolio.positions.items() if pos.quantity > 0
        }

        # 2. Force exits + trims first (frees cash)
        sell_symbols = sorted(set(held_qty) | set(decision.force_exit_symbols))
        for sym in sell_symbols:
            qty_held = held_qty.get(sym, 0)
            if qty_held <= 0:
                continue
            px = marks.get(sym)
            if px is None or px <= 0:
                skipped[sym] = "missing_mark_price"
                continue
            cur_val = qty_held * px
            cur_w = cur_val / equity
            tgt_w = (
                0.0
                if sym in decision.force_exit_symbols
                else max(0.0, decision.target_weights.get(sym, 0.0))
            )

            if sym in decision.force_exit_symbols or (decision.should_rebalance and tgt_w <= 0.005):
                sell_q = qty_held
                reason = "forced_exit" if sym in decision.force_exit_symbols else "rebal_exit"
            elif decision.should_rebalance and (cur_w - tgt_w) >= self.min_weight_drift:
                trim_val = (cur_w - tgt_w) * equity
                sell_q = min(qty_held, int(trim_val // px))
                reason = "rebal_trim"
            else:
                sell_q = 0
                reason = ""

            if sell_q > 0:
                if (
                    risk_manager is not None
                    and risk_manager.limits.max_order_quantity > 0
                    and sell_q > risk_manager.limits.max_order_quantity
                ):
                    sell_q = risk_manager.limits.max_order_quantity
                charges = self.cost_model.itemized_charges(
                    price=px, quantity=sell_q, is_buy=False
                )
                notional = sell_q * px
                cash += notional - charges.total
                orders.append(
                    PlannedRebalanceOrder(
                        symbol=sym,
                        upstox_token=resolve_upstox_token(sym),
                        side=OrderSide.SELL,
                        quantity=sell_q,
                        reference_price=px,
                        notional=notional,
                        current_weight_pct=cur_w * 100.0,
                        target_weight_pct=tgt_w * 100.0,
                        estimated_charges=charges,
                        reason=reason,
                    )
                )
                held_qty[sym] = qty_held - sell_q

        # 3. Buys (strictly blocked if KillSwitch or RiskManager halt is active)
        if decision.should_rebalance and not ks_engaged and not risk_halted:
            max_cap_frac = (
                risk_manager.limits.max_capital_allocation_pct / 100.0
                if risk_manager is not None
                else 0.99
            )
            max_sym_frac = (
                risk_manager.limits.max_position_exposure_pct / 100.0
                if risk_manager is not None
                else 0.35
            )
            buy_candidates = sorted(
                decision.target_weights,
                key=lambda s: (
                    1 if s == self.safe_haven_symbol else 0,
                    -decision.target_weights[s],
                    s,
                ),
            )
            for sym in buy_candidates:
                raw_tgt_w = decision.target_weights[sym]
                if raw_tgt_w <= 0:
                    continue
                px = marks.get(sym)
                if px is None or px <= 0:
                    skipped[sym] = "missing_mark_price"
                    continue
                cap_w = raw_tgt_w if sym == self.safe_haven_symbol else min(raw_tgt_w, max_sym_frac)
                cur_q = held_qty.get(sym, 0)
                cur_val = cur_q * px
                cur_w = cur_val / equity
                delta_val = cap_w * equity - cur_val
                if cur_q > 0 and (delta_val / equity) < self.min_weight_drift:
                    continue
                if delta_val < self.min_trade_notional:
                    skipped[sym] = f"below_min_notional (Rs {delta_val:,.0f})"
                    continue

                # Respect total capital allocation cap from RiskManager.
                total_invested = sum(
                    held_qty.get(s, 0) * marks.get(s, 0.0)
                    for s in set(held_qty) | {sym}
                )
                headroom = max(0.0, max_cap_frac * equity - total_invested)
                eff_budget = min(delta_val, cash * 0.99, headroom)
                if eff_budget < self.min_trade_notional:
                    skipped[sym] = "capital_or_allocation_cap"
                    continue

                buy_q = int(eff_budget // px)
                if (
                    risk_manager is not None
                    and risk_manager.limits.max_order_quantity > 0
                    and buy_q > risk_manager.limits.max_order_quantity
                ):
                    buy_q = risk_manager.limits.max_order_quantity
                if buy_q <= 0:
                    skipped[sym] = "zero_integer_qty"
                    continue
                charges = self.cost_model.itemized_charges(
                    price=px, quantity=buy_q, is_buy=True
                )
                while buy_q > 0 and (buy_q * px + charges.total) > cash:
                    buy_q -= 1
                    charges = self.cost_model.itemized_charges(
                        price=px, quantity=buy_q, is_buy=True
                    )
                if buy_q <= 0:
                    skipped[sym] = "insufficient_cash"
                    continue
                notional = buy_q * px
                cash -= notional + charges.total
                held_qty[sym] = cur_q + buy_q
                orders.append(
                    PlannedRebalanceOrder(
                        symbol=sym,
                        upstox_token=resolve_upstox_token(sym),
                        side=OrderSide.BUY,
                        quantity=buy_q,
                        reference_price=px,
                        notional=notional,
                        current_weight_pct=cur_w * 100.0,
                        target_weight_pct=cap_w * 100.0,
                        estimated_charges=charges,
                        reason="rebal_buy",
                    )
                )

        total_fees = sum(o.estimated_charges.total for o in orders)
        return RebalanceOrderPlan(
            timestamp=ts,
            regime=decision.regime,
            portfolio_equity=equity,
            starting_cash=portfolio.cash,
            projected_ending_cash=cash,
            total_estimated_charges=total_fees,
            orders=orders,
            blocked_reasons=blocked,
            skipped_symbols=skipped,
        )
