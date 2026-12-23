"""Risk-checked multi-asset portfolio rebalance planner (Phase 1/3/5 integration).

Converts a causal ``RebalanceDecision`` (from any ``PortfolioStrategy``) into
concrete, sell-first then buy integer-share orders while emitting full 25-field
``TradeDecisionRecord`` entries and enforcing:
- Mandatory ``RiskManager.validate_order()`` on EVERY BUY and SELL leg
- Sector exposure limits via ``NSE_SYMBOL_TO_SECTOR`` and single-position / capital caps
- Independent ``KillSwitch`` halt (blocks all buys; allows defensive exits only)
- Risk-compliant cash reallocation when high-priced stocks fail ``zero_integer_qty``
- Exact itemized ``CostModel.upstox_delivery()`` estimation (including sell DP fee)
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from agents.contracts import DecisionAction, TradeDecisionRecord
from backend.engine.portfolio import Portfolio
from backtesting.costs import ChargeBreakdown, CostModel
from broker.models import OrderSide
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.manager import RiskManager
from strategies.portfolio.base import (
    NSE_SYMBOL_TO_SECTOR,
    RebalanceDecision,
    resolve_sector,
    resolve_upstox_token,
)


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
    plan_id: str = field(default_factory=lambda: uuid4().hex[:10])
    orders: list[PlannedRebalanceOrder] = field(default_factory=list)
    blocked_reasons: list[str] = field(default_factory=list)
    skipped_symbols: dict[str, str] = field(default_factory=dict)
    decisions: list[TradeDecisionRecord] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"Portfolio Rebalance Plan [{self.plan_id}] @ {self.timestamp.isoformat()[:19]}",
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
    """Translates target weights into risk-validated, cost-estimated CNC orders."""

    def __init__(
        self,
        *,
        cost_model: CostModel | None = None,
        min_trade_notional: float = 3_500.0,
        min_weight_drift: float = 0.05,
        safe_haven_symbol: str | None = None,
        reallocate_unspent_cash: bool = True,
        sector_map: Mapping[str, str] | None = None,
        expected_swing_gross_return_pct: float = 2.5,
    ) -> None:
        self.cost_model = cost_model or CostModel.upstox_delivery()
        self.min_trade_notional = float(min_trade_notional)
        self.min_weight_drift = float(min_weight_drift)
        self.safe_haven_symbol = safe_haven_symbol
        self.reallocate_unspent_cash = bool(reallocate_unspent_cash)
        self._sector_map: dict[str, str] = dict(sector_map or NSE_SYMBOL_TO_SECTOR)
        self._expected_swing_gross_return_pct = float(expected_swing_gross_return_pct)

    def _build_decision_record(
        self,
        *,
        ts: datetime,
        symbol: str,
        direction: str,
        strategy_name: str,
        regime: str,
        opportunity_explanation: str,
        qty: int,
        notional: float,
        charges_inr: float,
        cur_w_pct: float,
        tgt_w_pct: float,
        risk_approved: bool,
        risk_rejection_reason: str,
        action: DecisionAction,
        rationale: str,
        extra_evidence: dict[str, object] | None = None,
    ) -> TradeDecisionRecord:
        sector = self._sector_map.get(symbol) or resolve_sector(symbol) or "UNCLASSIFIED"
        est_cost_pct = (charges_inr / notional * 100.0) if notional > 0 else 0.0
        gross_ret = self._expected_swing_gross_return_pct if direction == "LONG" else 0.0
        net_ret = gross_ret - est_cost_pct if direction == "LONG" else 0.0
        return TradeDecisionRecord(
            timestamp=ts,
            instrument=symbol,
            direction=direction,
            horizon="cnc_swing_21d",
            market_regime=regime,
            sector_context=sector,
            opportunity_explanation=opportunity_explanation,
            strategy_selected=strategy_name,
            alternative_strategies=["vol_scaled_momentum", "portfolio_breakout"],
            model_predictions={"source": "rule_based_phase1", "ml_ensemble_active": False},
            expected_gross_return_pct=round(gross_ret, 4),
            probability_positive=None,
            uncertainty_pct=None,
            expected_volatility_pct=None,
            entry_conditions="21d rebalance + macro non-bear + fresh live quote",
            execution_method="MARKET_CNC",
            stop_and_invalidation="8% protective stop / 30d low breakout / CONFIRMED_BEAR exit",
            profit_taking_conditions="Rank drop > exit_rank / 21d rebalance trim",
            expected_holding_period="21 trading days",
            estimated_transaction_costs_inr=round(charges_inr, 2),
            estimated_cost_pct=round(est_cost_pct, 4),
            expected_net_return_pct=round(net_ret, 4),
            risk_reward_ratio=None,
            portfolio_impact=f"weight {cur_w_pct:.1f}% -> {tgt_w_pct:.1f}% (sector={sector})",
            position_size_qty=qty,
            position_notional_inr=round(notional, 2),
            risk_approved=risk_approved,
            risk_rejection_reason=risk_rejection_reason,
            final_decision=action,
            decision_rationale=rationale,
            evidence=dict(extra_evidence or {}),
        )

    def build_plan(
        self,
        decision: RebalanceDecision,
        portfolio: Portfolio,
        marks: dict[str, float],
        *,
        risk_manager: RiskManager | None = None,
        kill_switch: KillSwitch | None = None,
        quote_timestamps: Mapping[str, datetime] | None = None,
        volumes: Mapping[str, int] | None = None,
        strategy_name: str = "regime_adaptive_portfolio",
        now: datetime | None = None,
    ) -> RebalanceOrderPlan:
        ts = now or datetime.now(UTC)
        plan_id = uuid4().hex[:10]
        equity = portfolio.equity(marks)
        cash = portfolio.cash
        orders: list[PlannedRebalanceOrder] = []
        blocked: list[str] = []
        skipped: dict[str, str] = {}
        decisions: list[TradeDecisionRecord] = []

        if not math.isfinite(equity) or equity <= 0:
            return RebalanceOrderPlan(
                timestamp=ts,
                regime=decision.regime,
                portfolio_equity=equity,
                starting_cash=cash,
                projected_ending_cash=cash,
                total_estimated_charges=0.0,
                plan_id=plan_id,
                blocked_reasons=["Non-positive portfolio equity"],
            )

        eff_rm = risk_manager or RiskManager(
            starting_equity=equity,
            limits=RiskLimits(
                max_position_exposure_pct=35.0,
                max_sector_exposure_pct=40.0,
                max_capital_allocation_pct=98.0,
                max_open_positions=25,
            ),
            kill_switch=kill_switch,
            sector_map=self._sector_map,
        )
        eff_ks = kill_switch or eff_rm.kill_switch
        ks_engaged = bool(eff_ks is not None and eff_ks.is_engaged())
        risk_halted = bool(eff_rm.halted)
        if ks_engaged:
            blocked.append("KillSwitch ENGAGED: buys blocked; defensive exits permitted")
        if risk_halted:
            blocked.append(
                f"RiskManager halted ({eff_rm.halt_reason.value}): buys blocked; "
                "defensive exits permitted"
            )

        # Projected holdings updated live across sells -> buys -> cash reallocation so
        # RiskManager.validate_order() enforces exact cumulative sector/allocation/slot caps.
        projected_positions: dict[str, dict[str, float | int]] = {
            sym: {"quantity": pos.quantity, "entry_price": pos.entry_price}
            for sym, pos in portfolio.positions.items()
            if pos.quantity > 0
        }
        held_qty: dict[str, int] = {
            sym: int(data["quantity"]) for sym, data in projected_positions.items()
        }

        # 1. Force exits + trims first (frees cash & headroom before new entries).
        sell_symbols = sorted(set(held_qty) | set(decision.force_exit_symbols))
        for sym in sell_symbols:
            qty_held = held_qty.get(sym, 0)
            if qty_held <= 0:
                continue
            px = marks.get(sym)
            if px is None or not math.isfinite(px) or px <= 0:
                skipped[sym] = "invalid_or_missing_mark"
                decisions.append(
                    self._build_decision_record(
                        ts=ts,
                        symbol=sym,
                        direction="EXIT",
                        strategy_name=strategy_name,
                        regime=decision.regime,
                        opportunity_explanation=decision.rationale or "exit_check",
                        qty=0,
                        notional=0.0,
                        charges_inr=0.0,
                        cur_w_pct=0.0,
                        tgt_w_pct=0.0,
                        risk_approved=False,
                        risk_rejection_reason="invalid_or_missing_mark",
                        action=DecisionAction.REJECT,
                        rationale="Missing, zero, or non-finite mark price blocks SELL pricing.",
                    )
                )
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

            if sell_q <= 0:
                continue

            q_ts = quote_timestamps.get(sym) if quote_timestamps is not None else None
            q_vol = volumes.get(sym) if volumes is not None else None
            check = eff_rm.validate_order(
                instrument_token=sym,
                side="SELL",
                quantity=sell_q,
                price=px,
                equity=equity,
                open_positions=projected_positions,
                marks=marks,
                now=ts,
                data_timestamp=q_ts,
                wall_clock_now=ts,
                candle_volume=q_vol,
            )
            if not check.approved or check.approved_quantity <= 0:
                skipped[sym] = f"risk_rejected:{check.reason}"
                decisions.append(
                    self._build_decision_record(
                        ts=ts,
                        symbol=sym,
                        direction="EXIT",
                        strategy_name=strategy_name,
                        regime=decision.regime,
                        opportunity_explanation=decision.rationale or reason,
                        qty=0,
                        notional=0.0,
                        charges_inr=0.0,
                        cur_w_pct=cur_w * 100.0,
                        tgt_w_pct=tgt_w * 100.0,
                        risk_approved=False,
                        risk_rejection_reason=check.reason,
                        action=DecisionAction.REJECT,
                        rationale=f"SELL rejected by RiskManager: {check.reason}",
                    )
                )
                continue

            final_sell_q = check.approved_quantity
            charges = self.cost_model.itemized_charges(
                price=px, quantity=final_sell_q, is_buy=False
            )
            notional = final_sell_q * px
            cash += notional - charges.total
            orders.append(
                PlannedRebalanceOrder(
                    symbol=sym,
                    upstox_token=resolve_upstox_token(sym),
                    side=OrderSide.SELL,
                    quantity=final_sell_q,
                    reference_price=px,
                    notional=notional,
                    current_weight_pct=cur_w * 100.0,
                    target_weight_pct=tgt_w * 100.0,
                    estimated_charges=charges,
                    reason=reason,
                )
            )
            rem_q = qty_held - final_sell_q
            held_qty[sym] = rem_q
            if rem_q > 0:
                projected_positions[sym]["quantity"] = rem_q
            else:
                projected_positions.pop(sym, None)

            decisions.append(
                self._build_decision_record(
                    ts=ts,
                    symbol=sym,
                    direction="EXIT",
                    strategy_name=strategy_name,
                    regime=decision.regime,
                    opportunity_explanation=decision.rationale or reason,
                    qty=final_sell_q,
                    notional=notional,
                    charges_inr=charges.total,
                    cur_w_pct=cur_w * 100.0,
                    tgt_w_pct=tgt_w * 100.0,
                    risk_approved=True,
                    risk_rejection_reason="",
                    action=(
                        DecisionAction.SELL if rem_q == 0 else DecisionAction.REDUCE
                    ),
                    rationale=f"Approved {reason} ({final_sell_q} shares).",
                )
            )

        # 2. Buys (strictly gated by KillSwitch, RiskManager halt, and validate_order).
        unspent_budget = 0.0
        buy_order_indices: dict[str, int] = {}

        if decision.should_rebalance:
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
                if px is None or not math.isfinite(px) or px <= 0:
                    skipped[sym] = "invalid_or_missing_mark"
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="LONG",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=0,
                            notional=0.0,
                            charges_inr=0.0,
                            cur_w_pct=0.0,
                            tgt_w_pct=raw_tgt_w * 100.0,
                            risk_approved=False,
                            risk_rejection_reason="invalid_or_missing_mark",
                            action=DecisionAction.REJECT,
                            rationale="Quote missing, zero, or stale; never substituted silently.",
                        )
                    )
                    continue

                cur_q = held_qty.get(sym, 0)
                cur_val = cur_q * px
                cur_w = cur_val / equity
                max_sym_frac = eff_rm.limits.max_position_exposure_pct / 100.0
                cap_w = (
                    raw_tgt_w
                    if (sym == self.safe_haven_symbol or max_sym_frac <= 0)
                    else min(raw_tgt_w, max_sym_frac)
                )
                delta_val = cap_w * equity - cur_val

                if cur_q > 0 and (delta_val / equity) < self.min_weight_drift:
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="HOLD",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=cur_q,
                            notional=cur_val,
                            charges_inr=0.0,
                            cur_w_pct=cur_w * 100.0,
                            tgt_w_pct=cap_w * 100.0,
                            risk_approved=True,
                            risk_rejection_reason="",
                            action=DecisionAction.HOLD,
                            rationale="Position drift below minimum rebalance threshold.",
                        )
                    )
                    continue

                if delta_val < self.min_trade_notional:
                    skipped[sym] = f"below_min_notional (Rs {delta_val:,.0f})"
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="LONG",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=0,
                            notional=0.0,
                            charges_inr=0.0,
                            cur_w_pct=cur_w * 100.0,
                            tgt_w_pct=cap_w * 100.0,
                            risk_approved=False,
                            risk_rejection_reason="below_min_notional",
                            action=DecisionAction.WAIT,
                            rationale=(
                                f"Target delta Rs {delta_val:,.0f} below min notional hurdle."
                            ),
                        )
                    )
                    continue

                if ks_engaged or risk_halted:
                    halt_code = (
                        "KILL_SWITCH" if ks_engaged else eff_rm.halt_reason.value
                    )
                    skipped[sym] = f"risk_rejected:{halt_code}"
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="LONG",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=0,
                            notional=0.0,
                            charges_inr=0.0,
                            cur_w_pct=cur_w * 100.0,
                            tgt_w_pct=cap_w * 100.0,
                            risk_approved=False,
                            risk_rejection_reason=halt_code,
                            action=DecisionAction.REJECT,
                            rationale=f"BUY blocked due to {halt_code}.",
                        )
                    )
                    continue

                eff_budget = min(delta_val, cash * 0.99)
                raw_buy_q = int(eff_budget // px)
                if raw_buy_q <= 0:
                    skipped[sym] = "zero_integer_qty"
                    unspent_budget += delta_val
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="LONG",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=0,
                            notional=0.0,
                            charges_inr=0.0,
                            cur_w_pct=cur_w * 100.0,
                            tgt_w_pct=cap_w * 100.0,
                            risk_approved=False,
                            risk_rejection_reason="zero_integer_qty",
                            action=DecisionAction.WAIT,
                            rationale=(
                                f"Share price Rs {px:,.2f} exceeds Rs {eff_budget:,.0f} budget; "
                                "queued for compliant reallocation."
                            ),
                        )
                    )
                    continue

                q_ts = quote_timestamps.get(sym) if quote_timestamps is not None else None
                q_vol = volumes.get(sym) if volumes is not None else None
                check = eff_rm.validate_order(
                    instrument_token=sym,
                    side="BUY",
                    quantity=raw_buy_q,
                    price=px,
                    equity=equity,
                    open_positions=projected_positions,
                    marks=marks,
                    now=ts,
                    data_timestamp=q_ts,
                    wall_clock_now=ts,
                    candle_volume=q_vol,
                )
                if not check.approved or check.approved_quantity <= 0:
                    skipped[sym] = f"risk_rejected:{check.reason}"
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="LONG",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=0,
                            notional=0.0,
                            charges_inr=0.0,
                            cur_w_pct=cur_w * 100.0,
                            tgt_w_pct=cap_w * 100.0,
                            risk_approved=False,
                            risk_rejection_reason=check.reason,
                            action=DecisionAction.REJECT,
                            rationale=f"Rejected by RiskManager.validate_order: {check.reason}",
                        )
                    )
                    continue

                buy_q = min(raw_buy_q, check.approved_quantity)
                charges = self.cost_model.itemized_charges(
                    price=px, quantity=buy_q, is_buy=True
                )
                while buy_q > 0 and (buy_q * px + charges.total) > cash:
                    buy_q -= 1
                    charges = self.cost_model.itemized_charges(
                        price=px, quantity=buy_q, is_buy=True
                    )
                if buy_q <= 0 or (buy_q * px < self.min_trade_notional):
                    reason_skip = (
                        "insufficient_cash"
                        if buy_q <= 0
                        else "below_min_notional_after_risk"
                    )
                    skipped[sym] = reason_skip
                    if buy_q <= 0:
                        unspent_budget += delta_val
                    decisions.append(
                        self._build_decision_record(
                            ts=ts,
                            symbol=sym,
                            direction="LONG",
                            strategy_name=strategy_name,
                            regime=decision.regime,
                            opportunity_explanation=decision.rationale,
                            qty=0,
                            notional=0.0,
                            charges_inr=0.0,
                            cur_w_pct=cur_w * 100.0,
                            tgt_w_pct=cap_w * 100.0,
                            risk_approved=False,
                            risk_rejection_reason=reason_skip,
                            action=DecisionAction.REJECT,
                            rationale=f"Skipped BUY after risk/cash clamping ({reason_skip}).",
                        )
                    )
                    continue

                notional = buy_q * px
                cash -= notional + charges.total
                held_qty[sym] = cur_q + buy_q
                projected_positions[sym] = {
                    "quantity": held_qty[sym],
                    "entry_price": px,
                }
                reason_tag = "rebal_buy"
                if check.warnings:
                    reason_tag = f"rebal_buy({','.join(check.warnings)})"
                buy_order_indices[sym] = len(orders)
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
                        reason=reason_tag,
                    )
                )
                decisions.append(
                    self._build_decision_record(
                        ts=ts,
                        symbol=sym,
                        direction="LONG",
                        strategy_name=strategy_name,
                        regime=decision.regime,
                        opportunity_explanation=decision.rationale,
                        qty=buy_q,
                        notional=notional,
                        charges_inr=charges.total,
                        cur_w_pct=cur_w * 100.0,
                        tgt_w_pct=cap_w * 100.0,
                        risk_approved=True,
                        risk_rejection_reason="",
                        action=DecisionAction.BUY,
                        rationale=f"Risk-approved BUY ({buy_q} sh @ Rs {px:,.2f}).",
                        extra_evidence={"warnings": list(check.warnings)},
                    )
                )

        # 3. Compliant Cash Reallocation Pass (CRIT-010): redeploy stranded
        #    zero_integer_qty budget strictly inside RiskManager limits.
        if (
            self.reallocate_unspent_cash
            and unspent_budget > 0
            and orders
            and not ks_engaged
            and not risk_halted
        ):
            decision_by_sym = {
                rec.instrument: idx
                for idx, rec in enumerate(decisions)
                if rec.final_decision is DecisionAction.BUY
            }
            realloc_syms = sorted(
                buy_order_indices,
                key=lambda s: (
                    1 if s == self.safe_haven_symbol else 0,
                    -orders[buy_order_indices[s]].target_weight_pct,
                    s,
                ),
            )
            for sym in realloc_syms:
                if unspent_budget <= 0 or cash <= 0:
                    break
                ord_idx = buy_order_indices[sym]
                existing_ord = orders[ord_idx]
                px = existing_ord.reference_price
                raw_extra_q = int(min(unspent_budget, cash * 0.98) // px)
                if raw_extra_q <= 0:
                    continue

                q_ts = quote_timestamps.get(sym) if quote_timestamps is not None else None
                q_vol = volumes.get(sym) if volumes is not None else None
                recheck = eff_rm.validate_order(
                    instrument_token=sym,
                    side="BUY",
                    quantity=raw_extra_q,
                    price=px,
                    equity=equity,
                    open_positions=projected_positions,
                    marks=marks,
                    now=ts,
                    data_timestamp=q_ts,
                    wall_clock_now=ts,
                    candle_volume=q_vol,
                )
                if not recheck.approved or recheck.approved_quantity <= 0:
                    continue

                extra_q = min(raw_extra_q, recheck.approved_quantity)
                old_charges = existing_ord.estimated_charges
                new_q = existing_ord.quantity + extra_q
                new_charges = self.cost_model.itemized_charges(
                    price=px, quantity=new_q, is_buy=True
                )
                while extra_q > 0:
                    delta_cash = extra_q * px + (new_charges.total - old_charges.total)
                    if delta_cash <= cash:
                        break
                    extra_q -= 1
                    new_q = existing_ord.quantity + extra_q
                    new_charges = self.cost_model.itemized_charges(
                        price=px, quantity=new_q, is_buy=True
                    )
                if extra_q <= 0:
                    continue

                delta_cash = extra_q * px + (new_charges.total - old_charges.total)
                cash -= delta_cash
                unspent_budget = max(0.0, unspent_budget - extra_q * px)
                held_qty[sym] = held_qty.get(sym, 0) + extra_q
                projected_positions[sym]["quantity"] = held_qty[sym]
                new_notional = new_q * px
                orders[ord_idx] = PlannedRebalanceOrder(
                    symbol=sym,
                    upstox_token=existing_ord.upstox_token,
                    side=OrderSide.BUY,
                    quantity=new_q,
                    reference_price=px,
                    notional=new_notional,
                    current_weight_pct=existing_ord.current_weight_pct,
                    target_weight_pct=round(new_notional / equity * 100.0, 2),
                    estimated_charges=new_charges,
                    reason=f"{existing_ord.reason}+cash_realloc",
                )
                if sym in decision_by_sym:
                    d_rec = decisions[decision_by_sym[sym]]
                    d_rec.position_size_qty = new_q
                    d_rec.position_notional_inr = round(new_notional, 2)
                    d_rec.estimated_transaction_costs_inr = round(new_charges.total, 2)
                    d_rec.estimated_cost_pct = round(new_charges.total / new_notional * 100.0, 4)
                    d_rec.decision_rationale += f" (+{extra_q} sh reallocated within caps)"

        total_fees = sum(o.estimated_charges.total for o in orders)
        return RebalanceOrderPlan(
            timestamp=ts,
            regime=decision.regime,
            portfolio_equity=equity,
            starting_cash=portfolio.cash,
            projected_ending_cash=cash,
            total_estimated_charges=total_fees,
            plan_id=plan_id,
            orders=orders,
            blocked_reasons=blocked,
            skipped_symbols=skipped,
            decisions=decisions,
        )
