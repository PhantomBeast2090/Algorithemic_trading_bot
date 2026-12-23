"""Intelligent Intraday Capital Allocation Engine (Phase I-5).

Strictly intraday-only (zero CNC swing ledger coupling):
- Evaluates eligible ``IntradayTradeProposal`` batches **collectively**
- Maximises uncertainty-shrunk expected net INR contribution net of
  ``CostModel.upstox_intraday()`` and live spread, penalising correlation & sector crowding
- Redistributes unused ``zero_integer_qty`` allocation only within independent
  ``RiskManager`` caps (never increasing risk limits!)
- Accounts for 100% of intraday capital across explicit buckets with rationale
- Keeps Kelly sizing DISABLED by default (gated behind OOS calibration proof)
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from backend.engine.intraday_competition import IntradayTradeProposal
from risk.manager import RiskManager


@dataclass(slots=True, frozen=True)
class IntradayCapitalState:
    starting_capital: float
    cash: float
    open_long_notional: float
    open_short_notional: float
    pending_buy_notional: float
    pending_short_notional: float
    realized_pnl: float
    unrealized_pnl: float
    risk_buffer_inr: float = 0.0

    @property
    def deployed_notional(self) -> float:
        return self.open_long_notional + self.open_short_notional

    @property
    def reserved_pending(self) -> float:
        return self.pending_buy_notional + self.pending_short_notional

    @property
    def total_equity(self) -> float:
        return self.cash + self.deployed_notional

    @property
    def available_capital(self) -> float:
        return max(0.0, self.cash - self.reserved_pending - self.risk_buffer_inr)

    @property
    def utilisation_pct(self) -> float:
        return (
            (self.deployed_notional / self.total_equity * 100.0) if self.total_equity > 0 else 0.0
        )


@dataclass(slots=True, frozen=True)
class AllocatorConfig:
    risk_per_trade_pct: float = 1.0
    uncertainty_shrink_kappa: float = 1.0
    correlation_penalty_lambda: float = 0.35
    sector_overlap_penalty: float = 0.15
    risk_buffer_pct: float = 2.0
    min_ticket_notional_inr: float = 5_000.0
    redistribute_rounding_residual: bool = True
    # Kelly remains DISABLED until OOS sample + calibration gates pass.
    enable_kelly: bool = False
    kelly_fraction_cap: float = 0.25
    kelly_min_oos_trades: int = 100
    kelly_max_brier: float = 0.22


@dataclass(slots=True, frozen=True)
class AllocatedIntradayOrder:
    proposal: IntradayTradeProposal
    original_qty: int
    allocator_qty: int
    risk_approved_qty: int
    final_qty: int
    notional_inr: float
    expected_net_inr: float
    risk_amount_inr: float
    binding_constraints: tuple[str, ...]
    redistributed_extra_qty: int = 0


@dataclass(slots=True)
class IntradayAllocationResult:
    timestamp: datetime
    equity: float
    orders: list[AllocatedIntradayOrder] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)
    cash_deployed_inr: float = 0.0
    cash_reserved_pending_inr: float = 0.0
    cash_risk_buffer_inr: float = 0.0
    cash_blocked_by_risk_inr: float = 0.0
    cash_blocked_by_rounding_inr: float = 0.0
    cash_intentional_idle_inr: float = 0.0
    cash_available_after_inr: float = 0.0
    total_expected_net_inr: float = 0.0
    rationale: list[str] = field(default_factory=list)


class IntradayCapitalAllocator:
    """Collective batch allocator sitting strictly upstream of independent ``RiskManager``."""

    def __init__(self, *, config: AllocatorConfig | None = None) -> None:
        self._config = config or AllocatorConfig()

    def allocate_batch(
        self,
        *,
        proposals: Sequence[IntradayTradeProposal],
        capital_state: IntradayCapitalState,
        risk_manager: RiskManager,
        open_positions: Mapping[str, object] | None = None,
        marks: Mapping[str, float] | None = None,
        correlations: Mapping[tuple[str, str], float] | None = None,
        oos_calibration_trades: int = 0,
        oos_brier_score: float = 1.0,
        now: datetime | None = None,
    ) -> IntradayAllocationResult:
        ts = now or datetime.now(UTC)
        cfg = self._config
        equity = capital_state.total_equity
        risk_buffer = max(capital_state.risk_buffer_inr, equity * cfg.risk_buffer_pct / 100.0)
        rem_cash = max(0.0, capital_state.cash - capital_state.reserved_pending - risk_buffer)
        projected_positions: dict[str, dict[str, object]] = {
            tok: {
                "quantity": int(
                    getattr(p, "quantity", 0)
                    if not isinstance(p, Mapping)
                    else p.get("quantity", 0)
                ),
                "entry_price": float(
                    getattr(p, "entry_price", 0.0)
                    if not isinstance(p, Mapping)
                    else p.get("entry_price", 0.0)
                ),
                "side": str(
                    getattr(p, "side", "LONG")
                    if not isinstance(p, Mapping)
                    else p.get("side", "LONG")
                ),
            }
            for tok, p in (open_positions or {}).items()
        }
        mark_map = dict(marks or {})
        corr_map = dict(correlations or {})

        res = IntradayAllocationResult(
            timestamp=ts,
            equity=round(equity, 2),
            cash_deployed_inr=round(capital_state.deployed_notional, 2),
            cash_reserved_pending_inr=round(capital_state.reserved_pending, 2),
            cash_risk_buffer_inr=round(risk_buffer, 2),
        )
        if not proposals:
            res.cash_intentional_idle_inr = round(rem_cash, 2)
            res.cash_available_after_inr = round(rem_cash, 2)
            res.rationale.append(
                "No qualifying intraday proposals; 100% free cash intentionally retained."
            )
            return res

        # 1. Rank batch collectively by uncertainty-shrunk, correlation-penalized net INR utility.
        def _corr_penalty(token: str, selected_tokens: list[str]) -> float:
            if not selected_tokens:
                return 0.0
            vals: list[float] = []
            for other in selected_tokens:
                c = corr_map.get((token, other), corr_map.get((other, token), 0.0))
                if math.isfinite(c):
                    vals.append(max(0.0, c))
            return (sum(vals) / len(vals)) if vals else 0.0

        kelly_allowed = (
            cfg.enable_kelly
            and oos_calibration_trades >= cfg.kelly_min_oos_trades
            and oos_brier_score <= cfg.kelly_max_brier
        )
        if cfg.enable_kelly and not kelly_allowed:
            res.rationale.append(
                f"Kelly disabled by calibration gate (trades={oos_calibration_trades},"
                f" brier={oos_brier_score:.3f})."
            )

        selected_tokens: list[str] = list(projected_positions.keys())
        sector_counts: dict[str, int] = {}
        ranked = sorted(
            [p for p in proposals if p.accepted and p.expected_net_inr > 0],
            key=lambda p: -p.expected_net_inr,
        )
        rounding_pool = 0.0
        blocked_by_risk = 0.0
        open_slots = max(0, risk_manager.limits.max_open_positions - len(projected_positions))

        # 2. Allocate sequentially inside batch with live projected exposures & RiskManager veto.
        for prop in ranked:
            if len(res.orders) >= open_slots:
                res.rejected[prop.instrument_token] = "no_open_slots"
                blocked_by_risk += prop.reference_notional_inr
                continue
            px = prop.entry_price
            stop_dist = abs(px - prop.stop_price)
            if px <= 0 or stop_dist <= 0:
                res.rejected[prop.instrument_token] = "invalid_entry_or_stop"
                continue

            # Quality / uncertainty / correlation scaling (never scales due to idle cash).
            corr_p = _corr_penalty(prop.instrument_token, selected_tokens)
            sec_p = cfg.sector_overlap_penalty * sector_counts.get(prop.sector, 0)
            edge_mult = max(0.35, min(1.0, 1.0 - cfg.correlation_penalty_lambda * corr_p - sec_p))
            risk_budget = equity * (cfg.risk_per_trade_pct / 100.0) * edge_mult
            orig_qty = max(0, int(risk_budget // stop_dist))

            if orig_qty <= 0:
                res.rejected[prop.instrument_token] = "zero_risk_qty"
                rounding_pool += min(rem_cash, prop.reference_notional_inr)
                continue

            # Apply allocator cash budget share before deterministic RiskManager check.
            max_slot_cash = (
                rem_cash
                if open_slots <= 1
                else min(rem_cash, rem_cash / max(1, open_slots - len(res.orders)))
            )
            alloc_qty = min(orig_qty, int(max_slot_cash // px))
            constraints: list[str] = []
            if alloc_qty < orig_qty:
                constraints.append("clamped:allocator_cash_budget")
            if alloc_qty <= 0:
                res.rejected[prop.instrument_token] = "zero_integer_qty"
                rounding_pool += prop.reference_notional_inr
                continue

            side_str = "SELL" if prop.direction == "SHORT" else "BUY"
            verdict = risk_manager.validate_order(
                instrument_token=prop.instrument_token,
                side=side_str,
                quantity=alloc_qty,
                price=px,
                stop_price=prop.stop_price,
                equity=equity,
                open_positions=projected_positions,
                marks=mark_map,
                now=ts,
                unrealized_pnl=capital_state.unrealized_pnl,
                pending_order_notional=capital_state.reserved_pending,
                is_opening=True,
            )
            constraints.extend(verdict.warnings)
            if not verdict.approved or verdict.approved_quantity <= 0:
                res.rejected[prop.instrument_token] = f"risk_rejected:{verdict.reason}"
                blocked_by_risk += alloc_qty * px
                continue

            final_qty = min(alloc_qty, verdict.approved_quantity)
            notional = final_qty * px
            if notional < cfg.min_ticket_notional_inr:
                res.rejected[prop.instrument_token] = f"below_min_ticket:Rs{notional:.0f}"
                rounding_pool += notional
                continue

            if verdict.approved_quantity < orig_qty:
                blocked_by_risk += max(0.0, (orig_qty - final_qty) * px)

            rem_cash -= notional
            selected_tokens.append(prop.instrument_token)
            sector_counts[prop.sector] = sector_counts.get(prop.sector, 0) + 1
            projected_positions[prop.instrument_token] = {
                "quantity": final_qty,
                "entry_price": px,
                "side": prop.direction,
            }
            scaled_ev_inr = prop.expected_net_inr * (
                notional / prop.reference_notional_inr if prop.reference_notional_inr > 0 else 1.0
            )
            res.orders.append(
                AllocatedIntradayOrder(
                    proposal=prop,
                    original_qty=orig_qty,
                    allocator_qty=alloc_qty,
                    risk_approved_qty=verdict.approved_quantity,
                    final_qty=final_qty,
                    notional_inr=round(notional, 2),
                    expected_net_inr=round(scaled_ev_inr, 2),
                    risk_amount_inr=round(final_qty * stop_dist, 2),
                    binding_constraints=tuple(constraints),
                )
            )

        # 3. Optional redistribution of rounding residual strictly inside RiskManager limits.
        if cfg.redistribute_rounding_residual and rounding_pool > 0 and res.orders:
            for idx, ord_item in enumerate(res.orders):
                if rem_cash <= 0 or rounding_pool <= 0:
                    break
                px = ord_item.proposal.entry_price
                extra_raw = int(min(rem_cash, rounding_pool) // px)
                if extra_raw <= 0:
                    continue
                side_str = "SELL" if ord_item.proposal.direction == "SHORT" else "BUY"
                recheck = risk_manager.validate_order(
                    instrument_token=ord_item.proposal.instrument_token,
                    side=side_str,
                    quantity=extra_raw,
                    price=px,
                    stop_price=ord_item.proposal.stop_price,
                    equity=equity,
                    open_positions=projected_positions,
                    marks=mark_map,
                    now=ts,
                    unrealized_pnl=capital_state.unrealized_pnl,
                    pending_order_notional=capital_state.reserved_pending,
                )
                if not recheck.approved or recheck.approved_quantity <= 0:
                    continue
                extra = min(extra_raw, recheck.approved_quantity)
                rem_cash -= extra * px
                rounding_pool = max(0.0, rounding_pool - extra * px)
                projected_positions[ord_item.proposal.instrument_token]["quantity"] = (
                    ord_item.final_qty + extra
                )
                new_qty = ord_item.final_qty + extra
                new_notional = new_qty * px
                res.orders[idx] = AllocatedIntradayOrder(
                    proposal=ord_item.proposal,
                    original_qty=ord_item.original_qty,
                    allocator_qty=ord_item.allocator_qty,
                    risk_approved_qty=ord_item.risk_approved_qty + extra,
                    final_qty=new_qty,
                    notional_inr=round(new_notional, 2),
                    expected_net_inr=round(
                        ord_item.proposal.expected_net_inr
                        * (new_notional / max(1.0, ord_item.proposal.reference_notional_inr)),
                        2,
                    ),
                    risk_amount_inr=round(new_qty * abs(px - ord_item.proposal.stop_price), 2),
                    binding_constraints=ord_item.binding_constraints + ("redistributed_rounding",),
                    redistributed_extra_qty=extra,
                )

        res.cash_blocked_by_risk_inr = round(blocked_by_risk, 2)
        res.cash_blocked_by_rounding_inr = round(rounding_pool, 2)
        res.cash_available_after_inr = round(rem_cash, 2)
        res.cash_intentional_idle_inr = round(max(0.0, rem_cash - rounding_pool), 2)
        res.total_expected_net_inr = round(sum(o.expected_net_inr for o in res.orders), 2)
        res.rationale.append(
            f"Allocated {len(res.orders)} order(s), est_net=Rs {res.total_expected_net_inr:+.2f}, "
            f"risk_blocked=Rs {res.cash_blocked_by_risk_inr:,.0f}, "
            f"rounding_residual=Rs {res.cash_blocked_by_rounding_inr:,.0f}, "
            f"free_cash=Rs {res.cash_available_after_inr:,.0f}."
        )
        return res
