"""Phase 1 regression tests covering CRIT-001 through CRIT-010 and new contracts."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from agents.contracts import DecisionAction, EventEnvelope, TradeDecisionRecord
from backend.engine.order_manager import OrderManager, OrderManagerConfig
from backend.engine.portfolio import Portfolio
from backend.engine.portfolio_runner import (
    PortfolioMetadataStore,
    PortfolioRunnerMetadata,
    compute_effective_eval_bar_index,
    execute_rebalance_plan,
    monitor_portfolio_session,
)
from backend.engine.rebalance_planner import (
    PlannedRebalanceOrder,
    PortfolioRebalancePlanner,
    RebalanceOrderPlan,
)
from backend.engine.reconciler import PositionReconciler
from backend.marketdata.hub import DataTier, LiveMarketDataHub, QuoteBatchResult, ValidatedQuote
from backtesting.costs import CostModel
from broker.models import (
    FillSource,
    Order,
    OrderRequest,
    OrderSide,
    OrderStatus,
    Quote,
)
from database.store import SQLiteKnowledgeStore
from ml.registry import ModelRegistry, ModelSpec, ModelStatus
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits
from risk.manager import RiskManager
from strategies.portfolio import (
    NIFTY50_UNIVERSE,
    NIFTY75_UNIVERSE,
    NSE_SYMBOL_TO_SECTOR,
    RebalanceDecision,
    get_universe_metadata,
    resolve_nse_symbol,
    resolve_sector,
    resolve_upstox_token,
)


class _BatchBrokerStub:
    """Offline Broker stub recording batched get_quotes() calls and sandbox orders."""

    def __init__(self, *, quotes_by_token: dict[str, Quote] | None = None) -> None:
        self.is_sandbox = True
        self.quotes_by_token = quotes_by_token or {}
        self.batched_calls: list[list[str]] = []
        self.placed: list[OrderRequest] = []
        self._orders: dict[str, Order] = {}

    def get_quotes(self, tokens: list[str]) -> list[Quote]:
        self.batched_calls.append(list(tokens))
        return [self.quotes_by_token[t] for t in tokens if t in self.quotes_by_token]

    def get_quote(self, token: str) -> Quote:
        raise AssertionError("Sequential get_quote should not be used when get_quotes exists")

    def place_order(self, request: OrderRequest) -> Order:
        self.placed.append(request)
        oid = f"SBX-{len(self.placed):04d}"
        order = Order(
            order_id=oid,
            instrument_token=request.instrument_token,
            side=request.side,
            quantity=request.quantity,
            filled_quantity=0,
            status=OrderStatus.PENDING,
            average_price=0.0,
            order_type=request.order_type,
            product=request.product,
            tag=request.tag,
            placed_at=datetime.now(UTC),
            client_order_id=request.client_order_id,
            fill_source=FillSource.SIMULATED,
            broker_status_raw="open pending",
        )
        self._orders[oid] = order
        return order

    def get_order(self, order_id: str) -> Order:
        return self._orders[order_id]

    def get_orders(self) -> list[Order]:
        return list(self._orders.values())


def test_sector_concentration_clamped_and_rejected_via_validate_order() -> None:
    """CRIT-001: Multiple BANKING stocks must never breach max_sector_exposure_pct=40%."""
    now = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
    port = Portfolio.new(100_000.0)
    marks = {
        "HDFCBANK.NS": 1_000.0,
        "ICICIBANK.NS": 1_000.0,
        "SBIN.NS": 1_000.0,
        "INFY.NS": 1_000.0,
    }
    ts_map = dict.fromkeys(marks, now)
    decision = RebalanceDecision(
        target_weights={
            "HDFCBANK.NS": 0.25,
            "ICICIBANK.NS": 0.20,
            "SBIN.NS": 0.20,
            "INFY.NS": 0.20,
        },
        should_rebalance=True,
        regime="TRENDING_BULL",
        rationale="sector concentration stress test",
    )
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(
            max_position_exposure_pct=30.0,
            max_sector_exposure_pct=40.0,
            max_capital_allocation_pct=98.0,
            max_open_positions=10,
        ),
        sector_map=NSE_SYMBOL_TO_SECTOR,
    )
    plan = PortfolioRebalancePlanner(
        cost_model=CostModel.upstox_delivery(),
        sector_map=NSE_SYMBOL_TO_SECTOR,
        reallocate_unspent_cash=False,
    ).build_plan(decision, port, marks, risk_manager=rm, quote_timestamps=ts_map, now=now)

    bank_notional = sum(
        o.notional
        for o in plan.orders
        if o.side is OrderSide.BUY and resolve_sector(o.symbol) == "BANKING"
    )
    assert 0.0 < bank_notional <= 40_000.0
    assert any(
        d.risk_approved is False and "max_sector_exposure" in d.risk_rejection_reason
        for d in plan.decisions
        if resolve_sector(d.instrument) == "BANKING"
    )


def test_mandatory_validate_order_on_buy_and_sell_and_invalid_prices(tmp_path: Path) -> None:
    """CRIT-001: RiskManager.validate_order gates both BUY and SELL cleanly."""
    now = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
    ks = KillSwitch(tmp_path / "ks.json")
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(max_position_exposure_pct=30.0, max_order_quantity=15),
        kill_switch=ks,
        sector_map=NSE_SYMBOL_TO_SECTOR,
    )
    assert rm.validate_order(
        instrument_token="SBIN.NS", side="SELL", quantity=5, price=math.nan
    ).approved is False
    assert rm.validate_order(
        instrument_token="SBIN.NS", side="SELL", quantity=5, price=0.0
    ).approved is False

    # Under KillSwitch halt, BUY is blocked while defensive SELL remains approved (and clamped).
    ks.engage("emergency", triggered_by="pytest")
    buy_chk = rm.validate_order(
        instrument_token="SBIN.NS", side="BUY", quantity=10, price=1_000.0, now=now
    )
    sell_chk = rm.validate_order(
        instrument_token="SBIN.NS", side="SELL", quantity=25, price=1_000.0, now=now
    )
    assert buy_chk.approved is False
    assert buy_chk.reason == "KILL_SWITCH"
    assert sell_chk.approved is True
    assert sell_chk.approved_quantity == 15

    # execute_rebalance_plan also refuses execution if BUY order bypasses planner limits.
    port = Portfolio.new(50_000.0)
    plan = RebalanceOrderPlan(
        timestamp=now,
        regime="TRENDING_BULL",
        portfolio_equity=50_000.0,
        starting_cash=50_000.0,
        projected_ending_cash=50_000.0,
        total_estimated_charges=0.0,
        orders=[
            PlannedRebalanceOrder(
                symbol="SBIN.NS",
                upstox_token=resolve_upstox_token("SBIN.NS"),
                side=OrderSide.BUY,
                quantity=10,
                reference_price=1_000.0,
                notional=10_000.0,
                current_weight_pct=0.0,
                target_weight_pct=20.0,
                estimated_charges=CostModel.upstox_delivery().itemized_charges(
                    price=1_000.0, quantity=10, is_buy=True
                ),
                reason="direct_bypass_attempt",
            )
        ],
    )
    broker = _BatchBrokerStub()
    res = execute_rebalance_plan(
        plan,
        broker=broker,  # type: ignore[arg-type]
        portfolio=port,
        marks={"SBIN.NS": 1_000.0},
        state_path=tmp_path / "p_state.json",
        journal_path=tmp_path / "p_journal.json",
        allow_simulated_fills=True,
        risk_manager=rm,
        kill_switch=ks,
        now=now,
    )
    assert res.filled == 0
    assert res.failed == 1
    assert "RiskManager.validate_order" in res.orders[0].error
    assert len(broker.placed) == 0


def test_rebalance_persistence_prevents_restart_rebalance_until_due(tmp_path: Path) -> None:
    """CRIT-003: Restarting mid-cycle must not reset eval_bar_index to 0."""
    meta_store = PortfolioMetadataStore(tmp_path / "portfolio_meta.json")
    assert compute_effective_eval_bar_index(meta_store.load(), date(2026, 12, 17), 21) == 0

    meta = PortfolioRunnerMetadata(
        last_rebalance_date="2026-12-17",
        rebalance_days=21,
        peak_equity=100_000.0,
        position_stops={"SBIN.NS": 920.0},
        position_peaks={"SBIN.NS": 1_000.0},
        last_regime="TRENDING_BULL",
        last_plan_id="plan001",
    )
    meta_store.save(meta)
    reloaded = meta_store.load()
    assert reloaded is not None
    assert reloaded.position_stops["SBIN.NS"] == pytest.approx(920.0)

    # Same-day or next-day restart returns non-zero index (< 21 trading days).
    assert compute_effective_eval_bar_index(reloaded, date(2026, 12, 17), 21) > 0
    assert compute_effective_eval_bar_index(reloaded, date(2026, 12, 24), 21) % 21 != 0
    # After 21+ NSE trading days (~Jan 18 2027), index returns 0 so rebalance triggers.
    assert compute_effective_eval_bar_index(reloaded, date(2027, 1, 20), 21) == 0


def test_decision_scoped_idempotency_allows_second_same_day_order_and_dedups_retry(
    tmp_path: Path,
) -> None:
    """CRIT-004: Second distinct plan_id executes on same day; same plan_id retries dedup."""
    now = datetime(2026, 12, 17, 7, 0, tzinfo=UTC)
    port = Portfolio.new(100_000.0)
    marks = {"SBIN.NS": 1_000.0}
    broker = _BatchBrokerStub()
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(max_position_exposure_pct=50.0, max_capital_allocation_pct=98.0),
        sector_map=NSE_SYMBOL_TO_SECTOR,
    )
    chg = CostModel.upstox_delivery().itemized_charges(price=1_000.0, quantity=10, is_buy=True)
    order_leg = PlannedRebalanceOrder(
        symbol="SBIN.NS",
        upstox_token=resolve_upstox_token("SBIN.NS"),
        side=OrderSide.BUY,
        quantity=10,
        reference_price=1_000.0,
        notional=10_000.0,
        current_weight_pct=0.0,
        target_weight_pct=10.0,
        estimated_charges=chg,
        reason="rebal_buy",
    )

    plan_a = RebalanceOrderPlan(
        timestamp=now,
        regime="TRENDING_BULL",
        portfolio_equity=100_000.0,
        starting_cash=100_000.0,
        projected_ending_cash=89_900.0,
        total_estimated_charges=chg.total,
        plan_id="planA001",
        orders=[order_leg],
    )
    plan_b = RebalanceOrderPlan(
        timestamp=now,
        regime="TRENDING_BULL",
        portfolio_equity=100_000.0,
        starting_cash=89_900.0,
        projected_ending_cash=79_800.0,
        total_estimated_charges=chg.total,
        plan_id="planB002",
        orders=[order_leg],
    )
    journal_path = tmp_path / "journal.json"
    state_path = tmp_path / "state.json"

    res1 = execute_rebalance_plan(
        plan_a,
        broker=broker,  # type: ignore[arg-type]
        portfolio=port,
        marks=marks,
        state_path=state_path,
        journal_path=journal_path,
        allow_simulated_fills=True,
        risk_manager=rm,
        now=now,
    )
    # Replaying plan_a is deduplicated (0 new broker orders placed).
    execute_rebalance_plan(
        plan_a,
        broker=broker,  # type: ignore[arg-type]
        portfolio=port,
        marks=marks,
        state_path=state_path,
        journal_path=journal_path,
        allow_simulated_fills=True,
        risk_manager=rm,
        now=now,
    )
    assert len(broker.placed) == 1
    assert res1.filled == 1

    # New distinct plan_b on the exact same UTC/IST day submits cleanly!
    res2 = execute_rebalance_plan(
        plan_b,
        broker=broker,  # type: ignore[arg-type]
        portfolio=port,
        marks=marks,
        state_path=state_path,
        journal_path=journal_path,
        allow_simulated_fills=True,
        risk_manager=rm,
        now=now,
    )
    assert res2.filled == 1
    assert len(broker.placed) == 2
    assert port.positions["SBIN.NS"].quantity == 20


def test_batched_get_quotes_chunks_universe_and_rejects_stale_or_zero_quotes() -> None:
    """CRIT-005 & CRIT-006: Uses batched get_quotes chunks & rejects stale/zero/NaN prices."""
    now = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
    syms = list(NIFTY75_UNIVERSE[:60])  # 60 symbols -> 2 chunks (50 + 10)
    quotes_by_tok: dict[str, Quote] = {}
    for idx, sym in enumerate(syms):
        tok = resolve_upstox_token(sym)
        assert tok is not None
        if idx == 0:
            # Stale quote (5 minutes old > 60s limit)
            quotes_by_tok[tok] = Quote(tok, 1_500.0, 5000, now - timedelta(seconds=300))
        elif idx == 1:
            # Zero price quote
            quotes_by_tok[tok] = Quote(tok, 0.0, 5000, now - timedelta(seconds=5))
        elif idx == 2:
            # NaN price quote
            quotes_by_tok[tok] = Quote(tok, math.nan, 5000, now - timedelta(seconds=5))
        else:
            quotes_by_tok[tok] = Quote(tok, 1_000.0 + idx, 5000, now - timedelta(seconds=5))

    broker = _BatchBrokerStub(quotes_by_token=quotes_by_tok)
    hub = LiveMarketDataHub(
        broker=broker,  # type: ignore[arg-type]
        chunk_size=50,
        yfinance_downloader=lambda _missing: {},
        now_fn=lambda: now,
    )
    batch = hub.fetch_quote_batch(
        syms,
        max_age_seconds=60.0,
        enforce_freshness=True,
        allow_stale_fallback=False,
        fallback_closes={syms[0]: 1_490.0},
    )

    assert [len(c) for c in broker.batched_calls] == [50, 10]
    assert syms[0] not in batch.valid_marks
    assert "stale_data" in batch.rejected[syms[0]]
    assert syms[1] not in batch.valid_marks
    assert "invalid_or_zero_price" in batch.rejected[syms[1]]
    assert syms[2] not in batch.valid_marks
    assert "invalid_or_zero_price" in batch.rejected[syms[2]]
    assert len(batch.valid_marks) == 57


def test_idle_cash_reallocation_respects_position_and_sector_caps() -> None:
    """CRIT-010: Unspent zero_integer_qty budget reallocates safely within risk limits."""
    now = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
    port = Portfolio.new(100_000.0)
    marks = {
        "APOLLOHOSP.NS": 15_000.0,  # 10% target = Rs 10,000 -> 0 integer shares!
        "SBIN.NS": 1_000.0,         # BANKING
        "TCS.NS": 1_000.0,          # IT
        "ITC.NS": 500.0,            # FMCG
    }
    ts_map = dict.fromkeys(marks, now)
    decision = RebalanceDecision(
        target_weights={
            "APOLLOHOSP.NS": 0.10,
            "SBIN.NS": 0.20,
            "TCS.NS": 0.20,
            "ITC.NS": 0.20,
        },
        should_rebalance=True,
        regime="TRENDING_BULL",
        rationale="reallocation test",
    )
    rm = RiskManager(
        starting_equity=100_000.0,
        limits=RiskLimits(
            max_position_exposure_pct=25.0,
            max_sector_exposure_pct=35.0,
            max_capital_allocation_pct=98.0,
            max_open_positions=10,
        ),
        sector_map=NSE_SYMBOL_TO_SECTOR,
    )
    plan = PortfolioRebalancePlanner(
        cost_model=CostModel.upstox_delivery(),
        sector_map=NSE_SYMBOL_TO_SECTOR,
        reallocate_unspent_cash=True,
    ).build_plan(decision, port, marks, risk_manager=rm, quote_timestamps=ts_map, now=now)

    assert "APOLLOHOSP.NS" in plan.skipped_symbols
    assert plan.skipped_symbols["APOLLOHOSP.NS"] == "zero_integer_qty"
    # Total invested exceeds initial 60% because stranded Rs 10k was reallocated cleanly.
    total_buy_notional = sum(o.notional for o in plan.orders if o.side is OrderSide.BUY)
    assert total_buy_notional > 60_000.0
    for o in plan.orders:
        assert o.notional <= 25_000.0  # Strict <= 25% position exposure


def test_live_monitor_handles_kill_switch_protective_stop_crash_and_reconciliation(
    tmp_path: Path,
) -> None:
    """CRIT-002 & CRIT-008: Live CNC monitor executes KillSwitch/stop/crash exits & reconciles."""
    t0 = datetime(2026, 12, 17, 6, 30, tzinfo=UTC)
    cm = CostModel.upstox_delivery()

    def _fresh_batch(prices: dict[str, float], ts: datetime) -> QuoteBatchResult:
        q_map: dict[str, ValidatedQuote] = {}
        for sym, px in prices.items():
            q_map[sym] = ValidatedQuote(
                symbol=sym,
                upstox_token=resolve_upstox_token(sym),
                last_price=px,
                volume=5000,
                timestamp=ts,
                source="mock_live",
                tier=DataTier.LIVE_MARKET,
                age_seconds=0.0,
                is_fresh=True,
            )
        return QuoteBatchResult(
            quotes=q_map,
            valid_marks=dict(prices),
            quote_timestamps=dict.fromkeys(prices, ts),
            volumes=dict.fromkeys(prices, 5000),
            rejected={},
            source="mock_live",
            fetched_at=ts,
        )

    # Scenario A: KillSwitch flatten exits open CNC positions & reconciles Yahoo<->Upstox ledger.
    port_ks = Portfolio.new(100_000.0)
    broker_ks = _BatchBrokerStub()
    ks = KillSwitch(tmp_path / "ks.json")
    rm_ks = RiskManager(starting_equity=100_000.0, kill_switch=ks, sector_map=NSE_SYMBOL_TO_SECTOR)
    entry_plan = PortfolioRebalancePlanner(cost_model=cm).build_plan(
        RebalanceDecision(
            target_weights={"SBIN.NS": 0.25},
            should_rebalance=True,
            regime="TRENDING_BULL",
        ),
        port_ks,
        {"SBIN.NS": 1_000.0},
        risk_manager=rm_ks,
        now=t0,
    )
    execute_rebalance_plan(
        entry_plan,
        broker=broker_ks,  # type: ignore[arg-type]
        portfolio=port_ks,
        marks={"SBIN.NS": 1_000.0},
        state_path=tmp_path / "ks_state.json",
        journal_path=tmp_path / "ks_journal.json",
        allow_simulated_fills=True,
        risk_manager=rm_ks,
        reconciler=PositionReconciler(kill_switch=ks, halt_on_drift=True),
        now=t0,
    )
    assert "SBIN.NS" in port_ks.positions
    ks.engage("operator_abort", triggered_by="pytest", flatten_positions=True)

    res_ks = monitor_portfolio_session(
        portfolio=port_ks,
        broker=broker_ks,  # type: ignore[arg-type]
        strategy_name="regime_adaptive_portfolio",
        profile="balanced",
        regime="TRENDING_BULL",
        initial_marks={"SBIN.NS": 1_000.0},
        poll_seconds=0.05,
        duration_seconds=0.01,
        until_close=False,
        reports_dir=tmp_path / "reports",
        emit=lambda _msg: None,
        kill_switch=ks,
        risk_manager=rm_ks,
        reconciler=PositionReconciler(kill_switch=ks, halt_on_drift=True),
        state_path=tmp_path / "ks_state.json",
        journal_path=tmp_path / "ks_journal.json",
        meta_store=PortfolioMetadataStore(tmp_path / "ks_meta.json"),
        decision_store=SQLiteKnowledgeStore(tmp_path / "ks_dec.db"),
        quote_fetcher=lambda syms: _fresh_batch(dict.fromkeys(syms, 995.0), t0),
        now_fn=lambda: t0,
    )
    assert len(port_ks.positions) == 0
    assert res_ks["exits_triggered"] == 1
    assert res_ks["reconciliation_clean"] is True

    # Scenario B: Protective trailing stop triggers clean exit when LTP drops <= stop_price.
    port_st = Portfolio.new(100_000.0)
    broker_st = _BatchBrokerStub()
    rm_st = RiskManager(starting_equity=100_000.0, sector_map=NSE_SYMBOL_TO_SECTOR)
    entry_st = PortfolioRebalancePlanner(cost_model=cm).build_plan(
        RebalanceDecision(
            target_weights={"TCS.NS": 0.25},
            should_rebalance=True,
            regime="TRENDING_BULL",
        ),
        port_st,
        {"TCS.NS": 1_000.0},
        risk_manager=rm_st,
        now=t0,
    )
    execute_rebalance_plan(
        entry_st,
        broker=broker_st,  # type: ignore[arg-type]
        portfolio=port_st,
        marks={"TCS.NS": 1_000.0},
        state_path=tmp_path / "st_state.json",
        journal_path=tmp_path / "st_journal.json",
        allow_simulated_fills=True,
        risk_manager=rm_st,
        now=t0,
    )
    res_st = monitor_portfolio_session(
        portfolio=port_st,
        broker=broker_st,  # type: ignore[arg-type]
        strategy_name="regime_adaptive_portfolio",
        profile="balanced",
        regime="TRENDING_BULL",
        initial_marks={"TCS.NS": 1_000.0},
        poll_seconds=0.05,
        duration_seconds=0.01,
        until_close=False,
        reports_dir=tmp_path / "reports",
        emit=lambda _msg: None,
        risk_manager=rm_st,
        state_path=tmp_path / "st_state.json",
        journal_path=tmp_path / "st_journal.json",
        stop_loss_pct=0.05,  # stop @ 950 -> trigger @ 910
        quote_fetcher=lambda syms: _fresh_batch(dict.fromkeys(syms, 910.0), t0),
        now_fn=lambda: t0,
    )
    assert "TCS.NS" not in port_st.positions
    assert res_st["exits_triggered"] == 1
    assert port_st.realized_pnl < 0

    # Scenario C: Crash-regime callback exits equity while keeping GOLDBEES.NS safe haven!
    port_cr = Portfolio.new(100_000.0)
    port_cr.add_to_position("INFY.NS", 10, 1_000.0, cost=20.0)
    port_cr.add_to_position("GOLDBEES.NS", 100, 100.0, cost=20.0)
    om_cr = OrderManager(
        _BatchBrokerStub(),  # type: ignore[arg-type]
        config=OrderManagerConfig(journal_path=tmp_path / "cr_drift_journal.json"),
    )
    ks_drift = KillSwitch(tmp_path / "ks_drift.json")
    rec_drift = PositionReconciler(kill_switch=ks_drift, halt_on_drift=True)
    drift_rep = rec_drift.reconcile_with_order_ledger(
        port_cr, om_cr, token_normalizer=resolve_nse_symbol, now=t0
    )
    assert drift_rep.is_clean is False
    assert ks_drift.is_engaged() is True  # Drift engages kill switch

    res_cr = monitor_portfolio_session(
        portfolio=port_cr,
        broker=_BatchBrokerStub(),  # type: ignore[arg-type]
        strategy_name="regime_adaptive_portfolio",
        profile="balanced",
        regime="TRENDING_BULL",
        initial_marks={"INFY.NS": 990.0, "GOLDBEES.NS": 102.0},
        poll_seconds=0.05,
        duration_seconds=0.01,
        until_close=False,
        reports_dir=tmp_path / "reports",
        emit=lambda _msg: None,
        state_path=tmp_path / "cr_state.json",
        journal_path=tmp_path / "cr_journal.json",
        crash_check_fn=lambda: True,
        quote_fetcher=lambda syms: _fresh_batch(
            {s: (990.0 if s == "INFY.NS" else 102.0) for s in syms}, t0
        ),
        now_fn=lambda: t0,
    )
    assert "INFY.NS" not in port_cr.positions
    assert "GOLDBEES.NS" in port_cr.positions
    assert res_cr["exits_triggered"] == 1


def test_trade_decision_record_and_sqlite_knowledge_store_round_trip(tmp_path: Path) -> None:
    """Verify 25-field TradeDecisionRecord, KnowledgeStore, ModelRegistry & Universe."""
    store = SQLiteKnowledgeStore(tmp_path / "knowledge.db")
    rec = TradeDecisionRecord(
        instrument="SBIN.NS",
        direction="LONG",
        horizon="cnc_swing_21d",
        market_regime="TRENDING_BULL",
        sector_context="BANKING",
        opportunity_explanation="Top-3 vol-scaled 6M/12M leader above SMA150",
        strategy_selected="regime_adaptive_portfolio",
        alternative_strategies=["portfolio_breakout", "vol_scaled_momentum"],
        model_predictions={"p_up": None},
        expected_gross_return_pct=2.5,
        probability_positive=0.61,
        uncertainty_pct=1.8,
        expected_volatility_pct=18.2,
        entry_conditions="21d rebalance + non-bear + fresh LTP",
        execution_method="MARKET_CNC",
        stop_and_invalidation="8% protective stop or CONFIRMED_BEAR",
        profit_taking_conditions="rank > 20 exit",
        expected_holding_period="21 trading days",
        estimated_transaction_costs_inr=35.25,
        estimated_cost_pct=0.35,
        expected_net_return_pct=2.15,
        risk_reward_ratio=2.1,
        portfolio_impact="weight 0.0% -> 10.5% (sector=BANKING)",
        position_size_qty=9,
        position_notional_inr=9_810.0,
        risk_approved=True,
        risk_rejection_reason="",
        final_decision=DecisionAction.BUY,
        decision_rationale="Expected net return +2.15% clears CNC hurdle within 40% sector cap.",
        evidence={"score": 1.42},
    )
    store.record_trade_decision(rec)
    store.record_event(
        EventEnvelope(
            event_type="DecisionRecorded",
            source_agent="rebalance_planner",
            instrument="SBIN.NS",
            dedup_key=rec.decision_id,
            payload={"decision": rec.final_decision.value},
        )
    )
    fetched = store.recent_trade_decisions(limit=10, instrument="SBIN.NS")
    assert len(fetched) == 1
    assert fetched[0].decision_id == rec.decision_id
    assert fetched[0].final_decision is DecisionAction.BUY
    assert fetched[0].expected_net_return_pct == pytest.approx(2.15)
    assert len(store.recent_events(limit=10)) == 1

    # ModelRegistry contract round-trip
    reg = ModelRegistry(tmp_path / "model_registry.json")
    reg.register(
        ModelSpec(
            model_id="ridge_cs_alpha",
            version="0.1.0",
            family="linear_baseline",
            target="fwd_21d_excess_ret",
            status=ModelStatus.EXPERIMENTAL,
            estimated_ram_mb=45.0,
        )
    )
    reg.set_status("ridge_cs_alpha", "0.1.0", ModelStatus.ACTIVE, metrics={"ic": 0.04})
    assert len(reg.get_active("fwd_21d_excess_ret")) == 1

    # Reverse symbol resolution & accurate universe survivorship disclosure
    assert resolve_nse_symbol("NSE_EQ|INE062A01020") == "SBIN.NS"
    u50 = get_universe_metadata("nifty50")
    assert u50.actual_count == len(NIFTY50_UNIVERSE) == 47
    assert u50.nominal_index_count == 50
    assert u50.survivorship_bias_disclosed is True
