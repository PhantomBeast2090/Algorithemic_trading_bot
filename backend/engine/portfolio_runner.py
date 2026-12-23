"""Live / Upstox Sandbox CNC Delivery Portfolio Runner & Protective MTM Monitor.

Executes a risk-checked ``RebalanceOrderPlan`` (from ``PortfolioRebalancePlanner``)
using ``ProductType.DELIVERY`` (``D``) orders through ``OrderManager``, preserving
full Dec 16 & Phase 1 safeguards:
- Batched ``LiveMarketDataHub`` quote retrieval with strict freshness/price validation
- Mandatory ``RiskManager.validate_order()`` at both planning AND execution time
- Decision-scoped idempotency keys (``cnc-{date}-{plan_id}-{symbol}-{side}``)
- Rebalance schedule/stop/peak-equity persistence (``.state/portfolio_meta.json``)
- Intraday ``KillSwitch``, protective trailing stops, crash-regime exits & reconciliation
- Honest separation of ``FillSource.SIMULATED`` vs ``FillSource.ACTUAL_BROKER`` fills
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from agents.contracts import DecisionAction
from backend.engine.order_manager import OrderManager, OrderManagerConfig
from backend.engine.portfolio import Portfolio
from backend.engine.rebalance_planner import (
    PlannedRebalanceOrder,
    PortfolioRebalancePlanner,
    RebalanceOrderPlan,
)
from backend.engine.reconciler import BrokerReconciliationReport, PositionReconciler
from backend.engine.state_store import StateStore
from backend.marketdata.hub import LiveMarketDataHub, QuoteBatchResult
from backtesting.costs import CostModel
from backtesting.session import is_trading_day
from broker.base import Broker
from broker.models import (
    FillSource,
    OrderSide,
    OrderStatus,
    OrderType,
    ProductType,
)
from database.store import SQLiteKnowledgeStore
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.manager import RiskManager
from strategies.portfolio.base import (
    DEFAULT_SAFE_HAVEN,
    NSE_SYMBOL_TO_SECTOR,
    RebalanceDecision,
    resolve_nse_symbol,
    resolve_upstox_token,
)

DEFAULT_PORTFOLIO_STATE_PATH = Path(".state/portfolio_state.json")
DEFAULT_PORTFOLIO_JOURNAL_PATH = Path(".state/portfolio_order_journal.json")
DEFAULT_PORTFOLIO_META_PATH = Path(".state/portfolio_meta.json")
_IST = ZoneInfo("Asia/Kolkata")
_MARKET_CLOSE_IST = dtime(15, 30)


@dataclass(slots=True)
class PortfolioRunnerMetadata:
    """Persistent CNC rebalance schedule, peak equity, and protective stops."""

    last_rebalance_date: str | None = None
    rebalance_days: int = 21
    peak_equity: float = 0.0
    position_stops: dict[str, float] = field(default_factory=dict)
    position_peaks: dict[str, float] = field(default_factory=dict)
    last_regime: str = ""
    last_plan_id: str = ""
    updated_at_ist: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PortfolioRunnerMetadata:
        return cls(
            last_rebalance_date=(
                str(raw["last_rebalance_date"])
                if raw.get("last_rebalance_date")
                else None
            ),
            rebalance_days=int(raw.get("rebalance_days", 21) or 21),
            peak_equity=float(raw.get("peak_equity", 0.0) or 0.0),
            position_stops={
                str(k): float(v) for k, v in dict(raw.get("position_stops", {})).items()
            },
            position_peaks={
                str(k): float(v) for k, v in dict(raw.get("position_peaks", {})).items()
            },
            last_regime=str(raw.get("last_regime", "")),
            last_plan_id=str(raw.get("last_plan_id", "")),
            updated_at_ist=str(raw.get("updated_at_ist", "")),
        )


class PortfolioMetadataStore:
    """Atomic JSON store for ``PortfolioRunnerMetadata``."""

    def __init__(self, path: Path = DEFAULT_PORTFOLIO_META_PATH) -> None:
        self._path = path

    def load(self) -> PortfolioRunnerMetadata | None:
        if not self._path.exists():
            return None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return PortfolioRunnerMetadata.from_dict(raw) if isinstance(raw, dict) else None

    def save(self, meta: PortfolioRunnerMetadata) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        tmp.write_text(json.dumps(meta.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


def compute_effective_eval_bar_index(
    meta: PortfolioRunnerMetadata | None,
    today_ist: date,
    rebalance_days: int = 21,
) -> int:
    """Return 0 only when a rebalance is newly due; otherwise return elapsed trading days.

    Fixes CRIT-003 so restarting the runner mid-cycle does not reset ``eval_bar_index=0``
    and cause an unintended full portfolio rebalance.
    """
    if meta is None or not meta.last_rebalance_date:
        return 0
    try:
        last_date = date.fromisoformat(meta.last_rebalance_date)
    except ValueError:
        return 0

    if today_ist <= last_date:
        return 1

    elapsed_trading = 0
    cur = last_date + timedelta(days=1)
    while cur <= today_ist:
        if is_trading_day(cur):
            elapsed_trading += 1
        cur += timedelta(days=1)

    eff_cadence = max(1, int(rebalance_days))
    if elapsed_trading >= eff_cadence:
        return 0
    return max(1, elapsed_trading)


@dataclass(slots=True, frozen=True)
class ExecutedPortfolioOrder:
    symbol: str
    upstox_token: str
    side: OrderSide
    requested_quantity: int
    filled_quantity: int
    fill_price: float
    estimated_charges: float
    status: OrderStatus
    fill_source: FillSource
    broker_order_id: str | None
    client_order_id: str
    error: str = ""


@dataclass(slots=True)
class PortfolioExecutionSummary:
    timestamp: datetime
    regime: str
    plan_id: str = ""
    submitted: int = 0
    filled: int = 0
    failed: int = 0
    total_estimated_charges: float = 0.0
    starting_equity: float = 0.0
    ending_equity: float = 0.0
    ending_cash: float = 0.0
    realized_pnl: float = 0.0
    reconciliation_clean: bool = True
    reconciliation_report: BrokerReconciliationReport | None = None
    orders: list[ExecutedPortfolioOrder] = field(default_factory=list)


def fetch_validated_live_quotes(
    symbols: list[str],
    *,
    broker: Broker | None = None,
    max_age_seconds: float = 120.0,
    enforce_freshness: bool = True,
    allow_stale_fallback: bool = False,
    fallback_closes: dict[str, float] | None = None,
    now: datetime | None = None,
) -> QuoteBatchResult:
    """Fetch batched NSE quotes via ``LiveMarketDataHub`` with strict freshness validation."""
    hub = LiveMarketDataHub(
        broker=broker,
        now_fn=(lambda: now) if now is not None else None,
    )
    return hub.fetch_quote_batch(
        symbols,
        max_age_seconds=max_age_seconds,
        enforce_freshness=enforce_freshness,
        allow_stale_fallback=allow_stale_fallback,
        fallback_closes=fallback_closes,
    )


def fetch_live_marks(
    symbols: list[str],
    *,
    broker: Broker | None = None,
    fallback_closes: dict[str, float] | None = None,
    max_age_seconds: float = 120.0,
    enforce_freshness: bool = False,
    allow_stale_fallback: bool = True,
) -> tuple[dict[str, float], str]:
    """Compatibility helper returning ``(marks_dict, source_label)`` using batched hub."""
    batch = fetch_validated_live_quotes(
        symbols,
        broker=broker,
        max_age_seconds=max_age_seconds,
        enforce_freshness=enforce_freshness,
        allow_stale_fallback=allow_stale_fallback,
        fallback_closes=fallback_closes,
    )
    return dict(batch.valid_marks), batch.source


def _submit_one_cnc_order(
    order: PlannedRebalanceOrder,
    *,
    plan_id: str,
    order_manager: OrderManager,
    portfolio: Portfolio,
    cost_model: CostModel,
    slippage_pct: float,
    date_tag: str,
    risk_manager: RiskManager,
    marks: dict[str, float],
    quote_timestamps: Mapping[str, datetime] | None,
    volumes: Mapping[str, int] | None,
    wall_clock_now: datetime,
) -> tuple[ExecutedPortfolioOrder, bool, bool]:
    """Return ``(order_result, was_submitted_to_broker, was_idempotent_replay)``."""
    token = order.upstox_token or resolve_upstox_token(order.symbol)
    if not token:
        return (
            ExecutedPortfolioOrder(
                symbol=order.symbol,
                upstox_token="UNMAPPED",
                side=order.side,
                requested_quantity=order.quantity,
                filled_quantity=0,
                fill_price=0.0,
                estimated_charges=0.0,
                status=OrderStatus.REJECTED,
                fill_source=FillSource.UNAVAILABLE,
                broker_order_id=None,
                client_order_id="",
                error=f"No Upstox NSE_EQ ISIN mapping for {order.symbol}",
            ),
            False,
            False,
        )

    exec_mark = marks.get(order.symbol, order.reference_price)
    if not math.isfinite(exec_mark) or exec_mark <= 0:
        return (
            ExecutedPortfolioOrder(
                symbol=order.symbol,
                upstox_token=token,
                side=order.side,
                requested_quantity=order.quantity,
                filled_quantity=0,
                fill_price=0.0,
                estimated_charges=0.0,
                status=OrderStatus.REJECTED,
                fill_source=FillSource.UNAVAILABLE,
                broker_order_id=None,
                client_order_id="",
                error="invalid_or_missing_execution_mark",
            ),
            False,
            False,
        )

    q_ts = quote_timestamps.get(order.symbol) if quote_timestamps is not None else None
    q_vol = volumes.get(order.symbol) if volumes is not None else None
    check = risk_manager.validate_order(
        instrument_token=order.symbol,
        side=order.side.value,
        quantity=order.quantity,
        price=exec_mark,
        equity=portfolio.equity(marks),
        open_positions=portfolio.positions,
        marks=marks,
        now=wall_clock_now,
        data_timestamp=q_ts,
        wall_clock_now=wall_clock_now,
        candle_volume=q_vol,
    )
    if not check.approved or check.approved_quantity <= 0:
        err_prefix = (
            "Blocked by KillSwitch / RiskManager.validate_order"
            if check.reason == "KILL_SWITCH"
            else "Blocked by RiskManager.validate_order"
        )
        return (
            ExecutedPortfolioOrder(
                symbol=order.symbol,
                upstox_token=token,
                side=order.side,
                requested_quantity=order.quantity,
                filled_quantity=0,
                fill_price=0.0,
                estimated_charges=0.0,
                status=OrderStatus.REJECTED,
                fill_source=FillSource.UNAVAILABLE,
                broker_order_id=None,
                client_order_id="",
                error=f"{err_prefix}: {check.reason}",
            ),
            False,
            False,
        )

    submit_qty = min(order.quantity, check.approved_quantity)
    idem_key = f"cnc-{date_tag}-{plan_id}-{order.symbol}-{order.side.value}"
    prior = order_manager.get_by_idempotency_key(idem_key)
    if prior is not None and prior.status in {
        OrderStatus.COMPLETE,
        OrderStatus.PARTIALLY_FILLED,
    }:
        # Already booked in portfolio; do not re-submit or double-apply fill!
        return (
            ExecutedPortfolioOrder(
                symbol=order.symbol,
                upstox_token=token,
                side=order.side,
                requested_quantity=prior.requested_quantity,
                filled_quantity=prior.filled_quantity,
                fill_price=prior.average_price,
                estimated_charges=prior.estimated_charges,
                status=prior.status,
                fill_source=prior.fill_source,
                broker_order_id=prior.broker_order_id,
                client_order_id=prior.client_order_id,
            ),
            False,
            True,
        )

    try:
        managed = order_manager.submit_order(
            token,
            submit_qty,
            order.side,
            idempotency_key=idem_key,
            order_type=OrderType.MARKET,
            product=ProductType.DELIVERY,
            reason=f"portfolio:{order.reason}",
            reference_price=exec_mark,
            simulated_slippage_pct=slippage_pct,
            estimated_charges_fn=lambda px, qty, is_buy: cost_model.charges(
                price=px, quantity=qty, is_buy=is_buy
            ),
        )
    except Exception as exc:  # noqa: BLE001 - capture per-order failure cleanly
        return (
            ExecutedPortfolioOrder(
                symbol=order.symbol,
                upstox_token=token,
                side=order.side,
                requested_quantity=submit_qty,
                filled_quantity=0,
                fill_price=0.0,
                estimated_charges=0.0,
                status=OrderStatus.REJECTED,
                fill_source=FillSource.UNAVAILABLE,
                broker_order_id=None,
                client_order_id="",
                error=str(exc),
            ),
            True,
            False,
        )

    if (
        managed.status in {OrderStatus.COMPLETE, OrderStatus.PARTIALLY_FILLED}
        and managed.filled_quantity > 0
        and math.isfinite(managed.average_price)
        and managed.average_price > 0
    ):
        qty = managed.filled_quantity
        px = managed.average_price
        fee = (
            managed.estimated_charges
            if managed.estimated_charges > 0
            else cost_model.charges(
                price=px, quantity=qty, is_buy=(order.side is OrderSide.BUY)
            )
        )
        if order.side is OrderSide.BUY:
            was_new = order.symbol not in portfolio.positions
            portfolio.add_to_position(order.symbol, qty, px, cost=fee)
            if was_new:
                risk_manager.open_registered()
        else:
            if order.symbol in portfolio.positions:
                close_qty = min(qty, portfolio.positions[order.symbol].quantity)
                if close_qty > 0:
                    fully_closed = close_qty == portfolio.positions[order.symbol].quantity
                    realized = portfolio.close_partial(order.symbol, close_qty, px, cost=fee)
                    risk_manager.record_trade(
                        realized, now=wall_clock_now, position_closed=fully_closed
                    )

        return (
            ExecutedPortfolioOrder(
                symbol=order.symbol,
                upstox_token=token,
                side=order.side,
                requested_quantity=submit_qty,
                filled_quantity=qty,
                fill_price=px,
                estimated_charges=fee,
                status=managed.status,
                fill_source=managed.fill_source,
                broker_order_id=managed.broker_order_id,
                client_order_id=managed.client_order_id,
            ),
            True,
            False,
        )

    return (
        ExecutedPortfolioOrder(
            symbol=order.symbol,
            upstox_token=token,
            side=order.side,
            requested_quantity=submit_qty,
            filled_quantity=managed.filled_quantity,
            fill_price=managed.average_price,
            estimated_charges=managed.estimated_charges,
            status=managed.status,
            fill_source=managed.fill_source,
            broker_order_id=managed.broker_order_id,
            client_order_id=managed.client_order_id,
            error=managed.status_message or f"Order ended in status {managed.status.value}",
        ),
        True,
        False,
    )


def execute_rebalance_plan(
    plan: RebalanceOrderPlan,
    *,
    broker: Broker,
    portfolio: Portfolio,
    marks: dict[str, float],
    state_path: Path = DEFAULT_PORTFOLIO_STATE_PATH,
    journal_path: Path = DEFAULT_PORTFOLIO_JOURNAL_PATH,
    cost_model: CostModel | None = None,
    slippage_pct: float = 0.0005,
    allow_simulated_fills: bool = False,
    risk_manager: RiskManager | None = None,
    kill_switch: KillSwitch | None = None,
    reconciler: PositionReconciler | None = None,
    meta_store: PortfolioMetadataStore | None = None,
    decision_store: SQLiteKnowledgeStore | None = None,
    quote_timestamps: Mapping[str, datetime] | None = None,
    volumes: Mapping[str, int] | None = None,
    default_stop_loss_pct: float = 0.08,
    rebalance_days: int = 21,
    event_handler: Callable[[str, dict[str, Any]], None] | None = None,
    now: datetime | None = None,
) -> PortfolioExecutionSummary:
    """Execute planned CNC orders sell-first through ``OrderManager`` with risk & audit gates."""
    eff_now = now or datetime.now(UTC)
    now_ist = eff_now.astimezone(_IST)
    date_tag = now_ist.date().isoformat()
    plan_id = plan.plan_id or uuid4().hex[:10]
    cm = cost_model or CostModel.upstox_delivery()
    start_eq = portfolio.equity(marks)
    store = StateStore(state_path)

    eff_rm = risk_manager or RiskManager(
        starting_equity=start_eq,
        limits=RiskLimits(
            max_position_exposure_pct=40.0,
            max_sector_exposure_pct=45.0,
            max_capital_allocation_pct=98.0,
            max_open_positions=25,
        ),
        kill_switch=kill_switch,
        sector_map=NSE_SYMBOL_TO_SECTOR,
    )
    if kill_switch is not None and eff_rm.kill_switch is None:
        eff_rm.kill_switch = kill_switch

    order_manager = OrderManager(
        broker,
        config=OrderManagerConfig(
            tag="upshot_cnc",
            poll_attempts=2,
            poll_interval_seconds=0.2,
            journal_path=journal_path,
            allow_simulated_fills=allow_simulated_fills,
        ),
        event_handler=event_handler,
    )

    if decision_store is not None:
        for dec in plan.decisions:
            decision_store.record_trade_decision(dec)

    ordered_legs = sorted(
        plan.orders, key=lambda o: 0 if o.side is OrderSide.SELL else 1
    )

    results: list[ExecutedPortfolioOrder] = []
    submitted = 0
    filled = 0
    failed = 0
    total_fees = 0.0

    for leg in ordered_legs:
        res, was_submitted, was_replay = _submit_one_cnc_order(
            leg,
            plan_id=plan_id,
            order_manager=order_manager,
            portfolio=portfolio,
            cost_model=cm,
            slippage_pct=slippage_pct,
            date_tag=date_tag,
            risk_manager=eff_rm,
            marks=marks,
            quote_timestamps=quote_timestamps,
            volumes=volumes,
            wall_clock_now=eff_now,
        )
        results.append(res)
        if was_submitted:
            submitted += 1
        if res.filled_quantity > 0 and res.status in {
            OrderStatus.COMPLETE,
            OrderStatus.PARTIALLY_FILLED,
        }:
            if not was_replay:
                filled += 1
                total_fees += res.estimated_charges
                store.save(portfolio)
        else:
            failed += 1

    store.save(portfolio)

    eff_rec = reconciler or PositionReconciler(halt_on_drift=False)
    rec_report = eff_rec.reconcile_with_order_ledger(
        portfolio,
        order_manager,
        marks=marks,
        token_normalizer=resolve_nse_symbol,
        now=eff_now,
    )

    if meta_store is not None:
        meta = meta_store.load() or PortfolioRunnerMetadata(rebalance_days=rebalance_days)
        end_eq = portfolio.equity(marks)
        meta.peak_equity = max(meta.peak_equity, start_eq, end_eq)
        meta.last_regime = plan.regime
        meta.last_plan_id = plan_id
        meta.rebalance_days = rebalance_days
        meta.updated_at_ist = now_ist.isoformat()
        if any(o.side is OrderSide.BUY and o.filled_quantity > 0 for o in results):
            meta.last_rebalance_date = date_tag
        # Prune closed stops/peaks and initialize protective stops for new holdings.
        for sym in list(meta.position_stops):
            if sym not in portfolio.positions:
                meta.position_stops.pop(sym, None)
        for sym in list(meta.position_peaks):
            if sym not in portfolio.positions:
                meta.position_peaks.pop(sym, None)
        if default_stop_loss_pct > 0:
            for sym, pos in portfolio.positions.items():
                px_ref = marks.get(sym, pos.entry_price)
                meta.position_peaks.setdefault(sym, max(pos.entry_price, px_ref))
                if sym not in meta.position_stops:
                    meta.position_stops[sym] = round(
                        pos.entry_price * (1.0 - default_stop_loss_pct), 4
                    )
        meta_store.save(meta)

    return PortfolioExecutionSummary(
        timestamp=eff_now,
        regime=plan.regime,
        plan_id=plan_id,
        submitted=submitted,
        filled=filled,
        failed=failed,
        total_estimated_charges=total_fees,
        starting_equity=start_eq,
        ending_equity=portfolio.equity(marks),
        ending_cash=portfolio.cash,
        realized_pnl=portfolio.realized_pnl,
        reconciliation_clean=rec_report.is_clean,
        reconciliation_report=rec_report,
        orders=results,
    )


def save_portfolio_live_snapshot(
    *,
    report_path: Path,
    strategy_name: str,
    profile: str,
    portfolio: Portfolio,
    marks: dict[str, float],
    source: str,
    regime: str,
    now_ist: datetime,
) -> None:
    """Atomically save a live mark-to-market snapshot report under ``.reports/``."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    equity = portfolio.equity(marks)
    net_pnl = equity - portfolio.starting_cash
    ret_pct = (net_pnl / portfolio.starting_cash * 100.0) if portfolio.starting_cash > 0 else 0.0
    pos_rows = []
    for sym, pos in sorted(portfolio.positions.items()):
        ltp = marks.get(sym, pos.entry_price)
        gross_pnl = (ltp - pos.entry_price) * pos.quantity
        net_pos_pnl = gross_pnl - pos.entry_cost
        pos_rows.append(
            {
                "symbol": sym,
                "upstox_token": resolve_upstox_token(sym),
                "quantity": pos.quantity,
                "entry_price": round(pos.entry_price, 4),
                "last_price": round(ltp, 4),
                "entry_cost": round(pos.entry_cost, 2),
                "net_unrealized_pnl": round(net_pos_pnl, 2),
            }
        )

    payload = {
        "updated_at_ist": now_ist.isoformat(),
        "strategy": strategy_name,
        "profile": profile,
        "quote_source": source,
        "regime": regime,
        "starting_cash": round(portfolio.starting_cash, 2),
        "cash": round(portfolio.cash, 2),
        "equity": round(equity, 2),
        "realized_pnl": round(portfolio.realized_pnl, 2),
        "net_unrealized_pnl": round(portfolio.unrealized_pnl(marks), 2),
        "net_total_pnl": round(net_pnl, 2),
        "net_return_pct": round(ret_pct, 4),
        "open_positions": len(pos_rows),
        "positions": pos_rows,
    }
    tmp = report_path.with_name(f".{report_path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, report_path)


def _execute_defensive_exits(
    *,
    exit_symbols: set[str],
    reason: str,
    regime: str,
    broker: Broker | None,
    portfolio: Portfolio,
    marks: dict[str, float],
    quote_timestamps: Mapping[str, datetime] | None,
    volumes: Mapping[str, int] | None,
    risk_manager: RiskManager | None,
    kill_switch: KillSwitch | None,
    reconciler: PositionReconciler | None,
    state_path: Path,
    journal_path: Path,
    meta_store: PortfolioMetadataStore | None,
    decision_store: SQLiteKnowledgeStore | None,
    allow_simulated_fills: bool,
    slippage_pct: float,
    now_utc: datetime,
    emit: Callable[[str], None],
) -> PortfolioExecutionSummary | None:
    targets = {s: marks[s] for s in sorted(exit_symbols) if s in portfolio.positions and s in marks}
    if not targets or broker is None:
        return None
    decision = RebalanceDecision(
        target_weights={},
        should_rebalance=False,
        force_exit_symbols=set(targets),
        regime=regime,
        rationale=f"Defensive exit trigger: {reason}",
    )
    plan = PortfolioRebalancePlanner(
        cost_model=CostModel.upstox_delivery(),
        safe_haven_symbol=DEFAULT_SAFE_HAVEN,
    ).build_plan(
        decision,
        portfolio,
        marks,
        risk_manager=risk_manager,
        kill_switch=kill_switch,
        quote_timestamps=quote_timestamps,
        volumes=volumes,
        strategy_name="defensive_guard",
        now=now_utc,
    )
    if not plan.orders:
        return None
    # Mark defensive decision records explicitly as SELL exits.
    for rec in plan.decisions:
        if rec.final_decision is DecisionAction.SELL:
            rec.decision_rationale = f"{reason}: {rec.decision_rationale}"
    summary = execute_rebalance_plan(
        plan,
        broker=broker,
        portfolio=portfolio,
        marks=marks,
        state_path=state_path,
        journal_path=journal_path,
        slippage_pct=slippage_pct,
        allow_simulated_fills=allow_simulated_fills,
        risk_manager=risk_manager,
        kill_switch=kill_switch,
        reconciler=reconciler,
        meta_store=meta_store,
        decision_store=decision_store,
        quote_timestamps=quote_timestamps,
        volumes=volumes,
        now=now_utc,
    )
    emit(
        f"DEFENSIVE_EXIT [{reason}] | submitted={summary.submitted}, filled={summary.filled}, "
        f"real={summary.realized_pnl:+,.2f}, reconciled={summary.reconciliation_clean}"
    )
    return summary


def monitor_portfolio_session(
    *,
    portfolio: Portfolio,
    broker: Broker | None,
    strategy_name: str,
    profile: str,
    regime: str,
    initial_marks: dict[str, float],
    poll_seconds: float = 60.0,
    duration_seconds: float | None = None,
    until_close: bool = True,
    reports_dir: Path = Path(".reports"),
    emit: Callable[[str], None] = print,
    kill_switch: KillSwitch | None = None,
    risk_manager: RiskManager | None = None,
    reconciler: PositionReconciler | None = None,
    state_path: Path = DEFAULT_PORTFOLIO_STATE_PATH,
    journal_path: Path = DEFAULT_PORTFOLIO_JOURNAL_PATH,
    meta_store: PortfolioMetadataStore | None = None,
    decision_store: SQLiteKnowledgeStore | None = None,
    stop_loss_pct: float = 0.08,
    trailing_stop: bool = True,
    max_drawdown_exit_pct: float = 15.0,
    crash_check_fn: Callable[[], bool] | None = None,
    allow_simulated_fills: bool = True,
    slippage_pct: float = 0.0005,
    reconcile_every_ticks: int = 5,
    max_quote_age_seconds: float = 120.0,
    quote_fetcher: Callable[[list[str]], QuoteBatchResult] | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Track live CNC MTM while enforcing kill-switch, protective stops, crash exits & recon."""
    start_mono = time.monotonic()
    last_marks = dict(initial_marks)
    clock = now_fn or (lambda: datetime.now(UTC))
    today_ist = clock().astimezone(_IST).date()
    report_path = reports_dir / f"portfolio_live_{today_ist.isoformat()}.json"

    meta = (
        meta_store.load()
        if meta_store is not None
        else None
    ) or PortfolioRunnerMetadata(peak_equity=portfolio.equity(last_marks))
    meta.peak_equity = max(meta.peak_equity, portfolio.equity(last_marks))

    eff_rec = reconciler or PositionReconciler(kill_switch=kill_switch, halt_on_drift=True)

    ticks = 0
    exits_triggered = 0
    last_recon_clean = True

    while True:
        now_utc = clock()
        now_ist = now_utc.astimezone(_IST)
        if until_close and now_ist.time() >= _MARKET_CLOSE_IST and ticks > 0:
            emit(
                f"{now_ist.strftime('%H:%M:%S')} IST | Market close 15:30 reached; "
                "holding CNC positions (no EOD square-off)."
            )
            break

        syms = sorted(portfolio.positions)
        batch: QuoteBatchResult | None = None
        if syms:
            if quote_fetcher is not None:
                batch = quote_fetcher(syms)
            else:
                batch = fetch_validated_live_quotes(
                    syms,
                    broker=broker,
                    max_age_seconds=max_quote_age_seconds,
                    enforce_freshness=True,
                    allow_stale_fallback=False,
                    now=now_utc,
                )
            src = batch.source
            if batch.rejected:
                rej_str = ", ".join(f"{k}:{v}" for k, v in sorted(batch.rejected.items()))
                emit(f"{now_ist.strftime('%H:%M:%S')} QUOTE_WARNING | {rej_str}")
            last_marks.update(batch.valid_marks)
            exec_marks = dict(batch.valid_marks)
            q_ts_map = batch.quote_timestamps
            q_vol_map = batch.volumes
        else:
            src = "cash_only"
            exec_marks = {}
            q_ts_map = {}
            q_vol_map = {}

        # Update peaks & trailing stops strictly on fresh validated marks.
        cur_eq = portfolio.equity(last_marks)
        meta.peak_equity = max(meta.peak_equity, cur_eq)
        for sym, pos in list(portfolio.positions.items()):
            px = exec_marks.get(sym)
            if px is None or px <= 0:
                continue
            prev_peak = meta.position_peaks.get(sym, pos.entry_price)
            new_peak = max(prev_peak, px)
            meta.position_peaks[sym] = new_peak
            base_stop = pos.entry_price * (1.0 - stop_loss_pct)
            if trailing_stop:
                trail_stop = new_peak * (1.0 - stop_loss_pct)
                meta.position_stops[sym] = round(
                    max(meta.position_stops.get(sym, base_stop), trail_stop), 4
                )
            elif sym not in meta.position_stops:
                meta.position_stops[sym] = round(base_stop, 4)

        # 1. KillSwitch emergency flatten check (blocks new buys automatically; exits open pos).
        if (
            kill_switch is not None
            and kill_switch.is_engaged()
            and kill_switch.status().flatten_positions
            and portfolio.positions
            and exec_marks
        ):
            summary = _execute_defensive_exits(
                exit_symbols=set(portfolio.positions),
                reason="kill_switch_flatten",
                regime=regime,
                broker=broker,
                portfolio=portfolio,
                marks=exec_marks,
                quote_timestamps=q_ts_map,
                volumes=q_vol_map,
                risk_manager=risk_manager,
                kill_switch=kill_switch,
                reconciler=eff_rec,
                state_path=state_path,
                journal_path=journal_path,
                meta_store=meta_store,
                decision_store=decision_store,
                allow_simulated_fills=allow_simulated_fills,
                slippage_pct=slippage_pct,
                now_utc=now_utc,
                emit=emit,
            )
            if summary is not None:
                exits_triggered += summary.filled
                last_recon_clean = summary.reconciliation_clean

        # 2. Portfolio drawdown & confirmed crash-regime defensive exits.
        dd_pct = (
            ((meta.peak_equity - cur_eq) / meta.peak_equity * 100.0)
            if meta.peak_equity > 0
            else 0.0
        )
        if portfolio.positions and exec_marks and (
            (max_drawdown_exit_pct > 0 and dd_pct >= max_drawdown_exit_pct)
            or (crash_check_fn is not None and crash_check_fn())
        ):
            is_dd = max_drawdown_exit_pct > 0 and dd_pct >= max_drawdown_exit_pct
            exit_set = (
                set(portfolio.positions)
                if is_dd
                else {s for s in portfolio.positions if s != DEFAULT_SAFE_HAVEN}
            )
            reason = f"drawdown_guard_{dd_pct:.1f}pct" if is_dd else "crash_regime_exit"
            summary = _execute_defensive_exits(
                exit_symbols=exit_set,
                reason=reason,
                regime="CONFIRMED_BEAR",
                broker=broker,
                portfolio=portfolio,
                marks=exec_marks,
                quote_timestamps=q_ts_map,
                volumes=q_vol_map,
                risk_manager=risk_manager,
                kill_switch=kill_switch,
                reconciler=eff_rec,
                state_path=state_path,
                journal_path=journal_path,
                meta_store=meta_store,
                decision_store=decision_store,
                allow_simulated_fills=allow_simulated_fills,
                slippage_pct=slippage_pct,
                now_utc=now_utc,
                emit=emit,
            )
            if summary is not None:
                exits_triggered += summary.filled
                last_recon_clean = summary.reconciliation_clean

        # 3. Per-position protective stops (only on valid fresh quotes).
        if portfolio.positions and stop_loss_pct > 0 and exec_marks:
            stopped = {
                sym
                for sym in portfolio.positions
                if sym in exec_marks
                and sym in meta.position_stops
                and exec_marks[sym] <= meta.position_stops[sym]
            }
            if stopped:
                summary = _execute_defensive_exits(
                    exit_symbols=stopped,
                    reason="protective_stop",
                    regime=regime,
                    broker=broker,
                    portfolio=portfolio,
                    marks=exec_marks,
                    quote_timestamps=q_ts_map,
                    volumes=q_vol_map,
                    risk_manager=risk_manager,
                    kill_switch=kill_switch,
                    reconciler=eff_rec,
                    state_path=state_path,
                    journal_path=journal_path,
                    meta_store=meta_store,
                    decision_store=decision_store,
                    allow_simulated_fills=allow_simulated_fills,
                    slippage_pct=slippage_pct,
                    now_utc=now_utc,
                    emit=emit,
                )
                if summary is not None:
                    exits_triggered += summary.filled
                    last_recon_clean = summary.reconciliation_clean

        # 4. Periodic order-ledger reconciliation even when no trade triggered.
        if (
            broker is not None
            and journal_path.exists()
            and reconcile_every_ticks > 0
            and (ticks % reconcile_every_ticks == 0)
        ):
            om = OrderManager(
                broker,
                config=OrderManagerConfig(
                    tag="upshot_cnc",
                    journal_path=journal_path,
                    allow_simulated_fills=allow_simulated_fills,
                ),
            )
            rec_rep = eff_rec.reconcile_with_order_ledger(
                portfolio,
                om,
                marks=last_marks,
                token_normalizer=resolve_nse_symbol,
                now=now_utc,
            )
            last_recon_clean = rec_rep.is_clean
            if not rec_rep.is_clean:
                emit(f"{now_ist.strftime('%H:%M:%S')} RECON_DRIFT | {rec_rep.as_text()}")

        eq = portfolio.equity(last_marks)
        unr = portfolio.unrealized_pnl(last_marks)
        net = eq - portfolio.starting_cash
        ret_pct = (net / portfolio.starting_cash * 100.0) if portfolio.starting_cash > 0 else 0.0

        movers: list[tuple[float, str]] = []
        for sym, pos in portfolio.positions.items():
            px = last_marks.get(sym, pos.entry_price)
            p_pnl = (px - pos.entry_price) * pos.quantity - pos.entry_cost
            movers.append((abs(p_pnl), f"{sym.replace('.NS', '')}:{p_pnl:+.0f}"))
        movers.sort(reverse=True)
        top_str = " ".join(lbl for _, lbl in movers[:4])

        emit(
            f"{now_ist.strftime('%H:%M:%S')} MTM [{src}] | eq=Rs {eq:,.2f} | "
            f"net={net:+,.2f} ({ret_pct:+.2f}%) | unr={unr:+,.2f} | "
            f"real={portfolio.realized_pnl:+,.2f} | pos={len(portfolio.positions)}"
            + (f" | {top_str}" if top_str else "")
        )
        save_portfolio_live_snapshot(
            report_path=report_path,
            strategy_name=strategy_name,
            profile=profile,
            portfolio=portfolio,
            marks=last_marks,
            source=src,
            regime=regime,
            now_ist=now_ist,
        )
        if meta_store is not None:
            meta.updated_at_ist = now_ist.isoformat()
            meta_store.save(meta)
        ticks += 1

        if duration_seconds is not None and (time.monotonic() - start_mono) >= duration_seconds:
            break
        if until_close and clock().astimezone(_IST).time() >= _MARKET_CLOSE_IST:
            break
        time.sleep(max(0.05, poll_seconds))

    final_eq = portfolio.equity(last_marks)
    return {
        "ticks": ticks,
        "equity": final_eq,
        "cash": portfolio.cash,
        "net_pnl": final_eq - portfolio.starting_cash,
        "realized_pnl": portfolio.realized_pnl,
        "unrealized_pnl": portfolio.unrealized_pnl(last_marks),
        "exits_triggered": exits_triggered,
        "reconciliation_clean": last_recon_clean,
        "report_path": str(report_path),
    }
