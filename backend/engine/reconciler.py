"""Position and order reconciliation against internal ledger and broker state.

Compares the engine's internal ``Portfolio`` against:
1. Double-entry cash/PnL accounting (``portfolio.reconcile()``)
2. The ``OrderManager``'s filled order ledger (available in both Sandbox and Live)
3. The broker's reported live positions and order book (when supported/enabled)

When ``halt_on_drift=True`` and a ``KillSwitch`` is attached, any detected
discrepancy immediately engages the kill switch so no further entries proceed
with corrupted state.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from backend.engine.order_manager import OrderDiscrepancy, OrderManager
from backend.engine.portfolio import Portfolio, ReconciliationReport
from backend.logging_config import get_logger
from broker.base import Broker
from broker.models import OrderStatus
from risk.kill_switch import KillSwitch

log = get_logger("engine.reconciler")


@dataclass(slots=True, frozen=True)
class PositionDiscrepancy:
    instrument_token: str
    internal_qty: int
    external_qty: int
    internal_avg_price: float
    external_avg_price: float
    kind: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument_token": self.instrument_token,
            "internal_qty": self.internal_qty,
            "external_qty": self.external_qty,
            "internal_avg_price": self.internal_avg_price,
            "external_avg_price": self.external_avg_price,
            "kind": self.kind,
            "message": self.message,
        }


@dataclass(slots=True)
class BrokerReconciliationReport:
    timestamp: datetime
    source: str
    is_clean: bool
    accounting_report: ReconciliationReport
    discrepancies: list[PositionDiscrepancy] = field(default_factory=list)
    order_discrepancies: list[OrderDiscrepancy] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"Reconciliation ({self.source}) @ {self.timestamp.isoformat()}",
            f"Status         : {'CLEAN' if self.is_clean else 'DRIFT DETECTED'}",
            f"Accounting eq  : actual={self.accounting_report.actual_equity:,.2f} "
            f"expected={self.accounting_report.expected_equity:,.2f} "
            f"(diff={self.accounting_report.discrepancy:,.4f})",
            f"Position drifts: {len(self.discrepancies)}",
            f"Order drifts   : {len(self.order_discrepancies)}",
        ]
        for d in self.discrepancies:
            lines.append(f"  - [POS:{d.kind}] {d.message}")
        for od in self.order_discrepancies:
            lines.append(f"  - [ORD:{od.kind}] {od.message}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "source": self.source,
            "is_clean": self.is_clean,
            "accounting_report": {
                "expected_equity": self.accounting_report.expected_equity,
                "actual_equity": self.accounting_report.actual_equity,
                "discrepancy": self.accounting_report.discrepancy,
                "is_reconciled": self.accounting_report.is_reconciled,
            },
            "discrepancies": [d.to_dict() for d in self.discrepancies],
            "order_discrepancies": [
                {
                    "client_order_id": od.client_order_id,
                    "broker_order_id": od.broker_order_id,
                    "instrument_token": od.instrument_token,
                    "kind": od.kind,
                    "message": od.message,
                }
                for od in self.order_discrepancies
            ],
        }


class PositionReconciler:
    """Reconciles internal portfolio state against order ledger and/or broker API."""

    def __init__(
        self,
        *,
        price_tol_pct: float = 1.0,
        halt_on_drift: bool = False,
        kill_switch: KillSwitch | None = None,
    ) -> None:
        self._price_tol_pct = max(0.0, price_tol_pct)
        self._halt_on_drift = halt_on_drift
        self._kill_switch = kill_switch

    def reconcile_with_order_ledger(
        self,
        portfolio: Portfolio,
        order_manager: OrderManager,
        marks: dict[str, float] | None = None,
        *,
        token_normalizer: Callable[[str], str] | None = None,
        now: datetime | None = None,
    ) -> BrokerReconciliationReport:
        """Compare internal Portfolio positions against OrderManager filled ledger."""
        ts = now or datetime.now(UTC)
        norm = token_normalizer or (lambda tok: tok)
        acc = portfolio.reconcile(marks)

        norm_port: dict[str, tuple[int, float]] = {}
        for token, pos in portfolio.positions.items():
            key = norm(token)
            prev_q, prev_px = norm_port.get(key, (0, 0.0))
            signed_q = -pos.quantity if pos.is_short else pos.quantity
            tot_q = prev_q + signed_q
            abs_tot = abs(prev_q) + pos.quantity
            avg_px = (
                ((prev_px * abs(prev_q)) + (pos.entry_price * pos.quantity)) / abs_tot
                if (tot_q != 0 and abs_tot > 0)
                else 0.0
            )
            norm_port[key] = (tot_q, avg_px)

        raw_ledger = order_manager.net_filled_positions()
        ledger: dict[str, int] = {}
        for token, qty in raw_ledger.items():
            key = norm(token)
            ledger[key] = ledger.get(key, 0) + qty

        discrepancies: list[PositionDiscrepancy] = []

        all_tokens = sorted(set(norm_port) | set(ledger))
        for token in all_tokens:
            int_qty, avg_px = norm_port.get(token, (0, 0.0))
            ext_qty = ledger.get(token, 0)
            if int_qty != ext_qty:
                kind = (
                    "missing_in_ledger"
                    if ext_qty == 0
                    else "missing_in_portfolio"
                    if int_qty == 0
                    else "qty_mismatch"
                )
                discrepancies.append(
                    PositionDiscrepancy(
                        instrument_token=token,
                        internal_qty=int_qty,
                        external_qty=ext_qty,
                        internal_avg_price=avg_px,
                        external_avg_price=0.0,
                        kind=kind,
                        message=(
                            f"{token}: portfolio qty={int_qty} vs order ledger net filled={ext_qty}"
                        ),
                    )
                )

        order_discrepancies: list[OrderDiscrepancy] = []
        for managed in order_manager.order_history():
            if (managed.filled_quantity > 0 or managed.status is OrderStatus.COMPLETE) and (
                not math.isfinite(managed.average_price) or managed.average_price <= 0
            ):
                order_discrepancies.append(
                    OrderDiscrepancy(
                        client_order_id=managed.client_order_id,
                        broker_order_id=managed.broker_order_id,
                        instrument_token=managed.instrument_token,
                        kind="invalid_execution_price",
                        message=(
                            f"Order {managed.client_order_id} ({managed.status.value}, "
                            f"filled={managed.filled_quantity}) has invalid "
                            f"average_price={managed.average_price}"
                        ),
                    )
                )

        is_clean = acc.is_reconciled and not discrepancies and not order_discrepancies
        report = BrokerReconciliationReport(
            timestamp=ts,
            source="order_ledger",
            is_clean=is_clean,
            accounting_report=acc,
            discrepancies=discrepancies,
            order_discrepancies=order_discrepancies,
        )
        self._maybe_engage_kill_switch(report, ts)
        return report

    def reconcile_with_broker(
        self,
        portfolio: Portfolio,
        broker: Broker,
        marks: dict[str, float] | None = None,
        *,
        order_manager: OrderManager | None = None,
        token_normalizer: Callable[[str], str] | None = None,
        now: datetime | None = None,
    ) -> BrokerReconciliationReport:
        """Compare internal Portfolio against ``broker.get_positions()`` (and orders)."""
        ts = now or datetime.now(UTC)
        norm = token_normalizer or (lambda tok: tok)
        acc = portfolio.reconcile(marks)
        norm_port = {norm(tok): pos for tok, pos in portfolio.positions.items()}
        broker_positions = {
            norm(p.instrument_token): p for p in broker.get_positions() if p.quantity != 0
        }
        discrepancies: list[PositionDiscrepancy] = []

        all_tokens = sorted(set(norm_port) | set(broker_positions))
        for token in all_tokens:
            pos = norm_port.get(token)
            bp = broker_positions.get(token)
            int_qty = (-pos.quantity if pos.is_short else pos.quantity) if pos is not None else 0
            ext_qty = bp.quantity if bp is not None else 0
            int_px = pos.entry_price if pos is not None else 0.0
            ext_px = bp.average_price if bp is not None else 0.0

            if pos is not None and bp is None:
                discrepancies.append(
                    PositionDiscrepancy(
                        instrument_token=token,
                        internal_qty=int_qty,
                        external_qty=0,
                        internal_avg_price=int_px,
                        external_avg_price=0.0,
                        kind="missing_at_broker",
                        message=f"{token}: internal qty={int_qty} not found at broker",
                    )
                )
            elif pos is None and bp is not None:
                discrepancies.append(
                    PositionDiscrepancy(
                        instrument_token=token,
                        internal_qty=0,
                        external_qty=ext_qty,
                        internal_avg_price=0.0,
                        external_avg_price=ext_px,
                        kind="untracked_at_broker",
                        message=f"{token}: broker holds qty={ext_qty} untracked internally",
                    )
                )
            elif pos is not None and bp is not None:
                if int_qty != ext_qty:
                    discrepancies.append(
                        PositionDiscrepancy(
                            instrument_token=token,
                            internal_qty=int_qty,
                            external_qty=ext_qty,
                            internal_avg_price=int_px,
                            external_avg_price=ext_px,
                            kind="qty_mismatch",
                            message=f"{token}: internal qty={int_qty} vs broker qty={ext_qty}",
                        )
                    )
                elif int_px > 0 and ext_px > 0:
                    diff_pct = abs(int_px - ext_px) / int_px * 100.0
                    if diff_pct > self._price_tol_pct:
                        discrepancies.append(
                            PositionDiscrepancy(
                                instrument_token=token,
                                internal_qty=int_qty,
                                external_qty=ext_qty,
                                internal_avg_price=int_px,
                                external_avg_price=ext_px,
                                kind="avg_price_mismatch",
                                message=(
                                    f"{token}: internal avg={int_px:.2f} vs "
                                    f"broker avg={ext_px:.2f} ({diff_pct:.2f}% > "
                                    f"{self._price_tol_pct:.2f}%)"
                                ),
                            )
                        )

        order_discrepancies = (
            order_manager.reconcile_with_broker_orders()
            if order_manager is not None
            else []
        )
        is_clean = acc.is_reconciled and not discrepancies and not order_discrepancies
        report = BrokerReconciliationReport(
            timestamp=ts,
            source="broker_api",
            is_clean=is_clean,
            accounting_report=acc,
            discrepancies=discrepancies,
            order_discrepancies=order_discrepancies,
        )
        self._maybe_engage_kill_switch(report, ts)
        return report

    def _maybe_engage_kill_switch(
        self, report: BrokerReconciliationReport, ts: datetime
    ) -> None:
        if report.is_clean:
            return
        log.warning(
            "reconciliation_drift_detected",
            source=report.source,
            pos_drifts=len(report.discrepancies),
            order_drifts=len(report.order_discrepancies),
            accounting_reconciled=report.accounting_report.is_reconciled,
        )
        if self._halt_on_drift and self._kill_switch is not None:
            self._kill_switch.engage(
                "reconciliation_drift",
                triggered_by="reconciler",
                flatten_positions=False,
                now=ts,
            )
