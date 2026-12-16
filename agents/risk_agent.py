"""Agent 4: Risk Agent — deterministic-aligned portfolio & order risk auditor.

Works alongside ``RiskManager`` and ``KillSwitch``. This agent NEVER weakens,
bypasses, or overrides deterministic risk limits; it only adds conservative
portfolio/regime/anomaly checks on top of hard controls.
"""

from __future__ import annotations

from datetime import UTC, datetime

from agents.memory import MemoryAgent
from agents.schemas import (
    AgentPermission,
    AgentRole,
    MarketIntelligenceBrief,
    RiskAuditReport,
    make_decision,
    require_permission,
)
from backend.engine.portfolio import Portfolio
from risk.kill_switch import KillSwitch
from risk.manager import OrderCheckResult, RiskManager
from strategies.regime import MarketRegime


class RiskAgent:
    """Evaluates portfolio health and blocks unsafe conditions or entries."""

    role = AgentRole.RISK

    def audit_portfolio(
        self,
        portfolio: Portfolio,
        risk_manager: RiskManager,
        marks: dict[str, float],
        *,
        kill_switch: KillSwitch | None = None,
        market_brief: MarketIntelligenceBrief | None = None,
        recent_critical_alerts: int = 0,
        memory: MemoryAgent | None = None,
        now: datetime | None = None,
    ) -> RiskAuditReport:
        require_permission(self.role, AgentPermission.AUDIT_RISK)
        ts = now or datetime.now(UTC)
        ks = kill_switch or risk_manager.kill_switch
        ks_engaged = bool(ks is not None and ks.is_engaged())

        equity = portfolio.equity(marks)
        peak = max(risk_manager.state.peak_equity, equity)
        dd_pct = ((peak - equity) / peak * 100.0) if peak > 0 else 0.0
        daily_denom = risk_manager.state.daily_starting_equity or portfolio.starting_cash
        daily_loss_pct = (
            max(0.0, -risk_manager.state.daily_realized_pnl / daily_denom * 100.0)
            if daily_denom > 0
            else 0.0
        )

        position_notionals = {
            tok: pos.quantity * marks.get(tok, pos.entry_price)
            for tok, pos in portfolio.positions.items()
        }
        gross_notional = sum(position_notionals.values())
        gross_exposure_pct = (gross_notional / equity * 100.0) if equity > 0 else 0.0
        max_sym_exposure_pct = (
            max(position_notionals.values(), default=0.0) / equity * 100.0
            if equity > 0
            else 0.0
        )

        abnormal_market = False
        if market_brief is not None:
            abnormal_market = (
                market_brief.dominant_regime is MarketRegime.ABNORMAL
                or market_brief.tradable_fraction < 0.30
            )

        warnings: list[str] = []
        blocking: list[str] = []

        if ks_engaged:
            blocking.append("kill_switch_engaged")
        if risk_manager.halted:
            blocking.append(f"risk_manager_halted:{risk_manager.halt_reason.value}")
        if abnormal_market:
            blocking.append("abnormal_market_conditions")
        if recent_critical_alerts > 0:
            blocking.append(f"unresolved_critical_alerts:{recent_critical_alerts}")

        limits = risk_manager.limits
        if dd_pct >= limits.max_drawdown_pct * 0.8:
            warnings.append(f"drawdown_approaching_limit:{dd_pct:.2f}%")
        if (
            0 < limits.max_capital_allocation_pct < 100.0
            and gross_exposure_pct > limits.max_capital_allocation_pct
        ):
            warnings.append(f"gross_exposure_high:{gross_exposure_pct:.1f}%")

        approved = not blocking
        report = RiskAuditReport(
            timestamp=ts,
            approved=approved,
            warnings=warnings,
            blocking_reasons=blocking,
            portfolio_drawdown_pct=dd_pct,
            daily_loss_pct=daily_loss_pct,
            gross_exposure_pct=gross_exposure_pct,
            max_symbol_exposure_pct=max_sym_exposure_pct,
            kill_switch_engaged=ks_engaged,
            abnormal_market=abnormal_market,
        )

        if memory is not None:
            memory.record_decision(
                make_decision(
                    self.role,
                    "audit_portfolio",
                    f"approved={approved}, dd={dd_pct:.2f}%, exposure={gross_exposure_pct:.1f}%",
                    evidence=report.to_dict(),
                    outcome="APPROVED" if approved else "BLOCKED",
                    now=ts,
                )
            )
        return report

    def evaluate_order_proposal(
        self,
        risk_manager: RiskManager,
        *,
        instrument_token: str,
        side: str,
        quantity: int,
        price: float,
        stop_price: float = 0.0,
        portfolio: Portfolio | None = None,
        marks: dict[str, float] | None = None,
        market_brief: MarketIntelligenceBrief | None = None,
        now: datetime | None = None,
        data_timestamp: datetime | None = None,
        candle_volume: int | None = None,
    ) -> OrderCheckResult:
        require_permission(self.role, AgentPermission.AUDIT_RISK)
        # Always delegate first to deterministic RiskManager; never bypass or relax it.
        det_result = risk_manager.validate_order(
            instrument_token=instrument_token,
            side=side,
            quantity=quantity,
            price=price,
            stop_price=stop_price,
            equity=portfolio.equity(marks or {}) if portfolio is not None else None,
            open_positions=portfolio.positions if portfolio is not None else None,
            marks=marks,
            now=now,
            data_timestamp=data_timestamp,
            candle_volume=candle_volume,
        )
        if not det_result.approved or side.upper() == "SELL":
            return det_result

        if (
            market_brief is not None
            and instrument_token in market_brief.abnormal_symbols
        ):
            return OrderCheckResult(
                approved=False,
                approved_quantity=0,
                reason="AGENT_ABNORMAL_SYMBOL_BLOCK",
                warnings=det_result.warnings,
            )
        return det_result
