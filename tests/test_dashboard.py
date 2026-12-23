"""Tests for the read-only live Upshot Trade dashboard backend & API endpoints."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from backend.dashboard.server import (
    DashboardConfig,
    DashboardDataService,
    compute_liquidation_metrics,
    create_dashboard_server,
    parse_mtm_log_series,
)
from backend.engine.portfolio import OpenPosition, Portfolio
from backend.engine.state_store import StateStore
from backtesting.costs import CostModel


def test_compute_liquidation_metrics_matches_upstox_delivery_schedule() -> None:
    cm = CostModel.upstox_delivery()
    entry_price = 1000.0
    last_price = 1050.0
    qty = 10
    entry_cost = cm.charges(price=entry_price, quantity=qty, is_buy=True)
    slip = 0.0005

    metrics = compute_liquidation_metrics(
        entry_price=entry_price,
        last_price=last_price,
        quantity=qty,
        entry_cost=entry_cost,
        cost_model=cm,
        slippage_pct=slip,
    )

    expected_exit_px = last_price * (1.0 - slip)
    expected_breakdown = cm.itemized_charges(price=expected_exit_px, quantity=qty, is_buy=False)
    expected_if_sold = (
        (expected_exit_px - entry_price) * qty - entry_cost - expected_breakdown.total
    )

    assert metrics["gross_pnl"] == pytest.approx(500.0)
    assert metrics["net_unrealized_pnl"] == pytest.approx(500.0 - entry_cost)
    assert metrics["est_exit_dp"] == pytest.approx(23.60)
    assert metrics["est_exit_fees"] == pytest.approx(expected_breakdown.total)
    assert metrics["if_sold_now_pnl"] == pytest.approx(expected_if_sold)
    assert metrics["breakeven_price"] > entry_price

    # Selling right at breakeven should yield ~0 if-sold-now PnL (within tiny fee curvature).
    at_be = compute_liquidation_metrics(
        entry_price=entry_price,
        last_price=metrics["breakeven_price"],
        quantity=qty,
        entry_cost=entry_cost,
        cost_model=cm,
        slippage_pct=slip,
    )
    assert abs(at_be["if_sold_now_pnl"]) < 1.0


def test_parse_mtm_log_series(tmp_path: Path) -> None:
    log_path = tmp_path / "portfolio_live_2026-12-17.log"
    log_path.write_text(
        "\n".join(
            [
                "Starting live intraday CNC mark-to-market monitor...",
                (
                    "11:56:39 MTM [yfinance_1m_live] | eq=Rs 99,770.82 | net=-229.18 (-0.23%) "
                    "| unr=-229.18 | real=+0.00 | pos=6 | KOTAKBANK:-44"
                ),
                (
                    "11:57:40 MTM [yfinance_1m_live] | eq=Rs 99,810.50 | net=-189.50 (-0.19%) "
                    "| unr=-189.50 | real=+0.00 | pos=6 | SBIN:+12"
                ),
            ]
        ),
        encoding="utf-8",
    )

    series, tail = parse_mtm_log_series(log_path)
    assert len(series) == 2
    assert len(tail) == 3
    assert series[0]["time"] == "11:56:39"
    assert series[0]["equity"] == pytest.approx(99770.82)
    assert series[0]["net_pnl"] == pytest.approx(-229.18)
    assert series[1]["return_pct"] == pytest.approx(-0.19)
    assert series[1]["open_positions"] == 6


def test_dashboard_http_endpoints_serve_html_and_json(tmp_path: Path) -> None:
    state_path = tmp_path / "portfolio_state.json"
    journal_path = tmp_path / "portfolio_order_journal.json"
    reports_dir = tmp_path / "reports"
    logs_dir = tmp_path / "logs"
    reports_dir.mkdir()
    logs_dir.mkdir()

    portfolio = Portfolio.new(100_000.0)
    portfolio.open(OpenPosition("SBIN.NS", 10, 1000.0, 0.0), cost=35.0)
    StateStore(state_path).save(portfolio)

    journal_path.write_text(
        json.dumps(
            {
                "orders": [
                    {
                        "client_order_id": "ups-test1",
                        "idempotency_key": "cnc-2026-12-17-SBIN.NS-BUY",
                        "instrument_token": "NSE_EQ|INE062A01020",
                        "side": "BUY",
                        "requested_quantity": 10,
                        "filled_quantity": 10,
                        "average_price": 1000.0,
                        "reference_price": 999.5,
                        "estimated_charges": 35.0,
                        "estimated_slippage_amount": 5.0,
                        "status": "COMPLETE",
                        "broker_order_id": "261217000001",
                        "fill_source": "simulated",
                        "is_simulated_fill": True,
                        "product": "D",
                        "updated_at": "2026-12-17T06:26:38+00:00",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (reports_dir / "portfolio_live_2026-12-17.json").write_text(
        json.dumps(
            {
                "strategy": "regime_adaptive_portfolio",
                "profile": "balanced",
                "regime": "TRENDING_BULL",
                "positions": [{"symbol": "SBIN.NS", "last_price": 1015.0}],
            }
        ),
        encoding="utf-8",
    )
    (logs_dir / "portfolio_live_2026-12-17.log").write_text(
        (
            "12:00:00 MTM [yfinance_1m_live] | eq=Rs 100,115.00 | net=+115.00 (+0.12%) "
            "| unr=+115.00 | real=+0.00 | pos=1\n"
        ),
        encoding="utf-8",
    )

    cfg = DashboardConfig(
        host="127.0.0.1",
        port=0,
        state_path=state_path,
        journal_path=journal_path,
        reports_dir=reports_dir,
        logs_dir=logs_dir,
    )
    service = DashboardDataService(
        cfg,
        marks_fetcher=lambda syms, _fb: (dict.fromkeys(syms, 1020.0), "mock_live"),
        ohlcv_fetcher=lambda syms, _iv: {
            s: [
                {
                    "t": 1765953000,
                    "time_ist": "17 Dec 12:00",
                    "o": 1010.0,
                    "h": 1022.0,
                    "l": 1008.0,
                    "c": 1020.0,
                    "v": 1500.0,
                    "vwap": 1016.5,
                }
            ]
            for s in syms
        },
    )

    server = create_dashboard_server(cfg, service=service)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"

        with urllib.request.urlopen(f"{base}/") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "UPSHOT TRADE" in html

        with urllib.request.urlopen(f"{base}/api/health") as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
            assert health["status"] == "ok"

        with urllib.request.urlopen(f"{base}/api/overview") as resp:
            assert resp.status == 200
            ov = json.loads(resp.read().decode("utf-8"))
            assert ov["open_positions"] == 1
            assert ov["equity"] == pytest.approx(100_165.0)
            assert ov["liquidation_realized_pnl"] < ov["net_mtm_pnl"]
            assert len(ov["orders"]) == 1
            assert len(ov["equity_series"]) >= 1

        with urllib.request.urlopen(f"{base}/api/charts?interval=1m") as resp:
            assert resp.status == 200
            ch = json.loads(resp.read().decode("utf-8"))
            syms = [item["symbol"] for item in ch["charts"]]
            assert syms == ["SBIN.NS", "^NSEI"]
            assert len(ch["charts"][0]["bars"]) == 1

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/nonexistent")
        assert exc_info.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
