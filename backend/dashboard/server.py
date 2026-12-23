"""Read-only HTTP server and live data service for the Upshot Trade dashboard."""

from __future__ import annotations

import contextlib
import json
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from datetime import time as dtime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from agents.shadow_evaluator import summarize_shadow_outcomes
from backend.engine.portfolio import Portfolio
from backend.engine.portfolio_runner import (
    DEFAULT_PORTFOLIO_JOURNAL_PATH,
    DEFAULT_PORTFOLIO_STATE_PATH,
    fetch_live_marks,
)
from backend.engine.state_store import StateStore
from backtesting.costs import CostModel
from database.store import DEFAULT_KNOWLEDGE_DB_PATH, SQLiteKnowledgeStore
from strategies.portfolio.base import resolve_upstox_token

_IST = ZoneInfo("Asia/Kolkata")
_MARKET_OPEN_IST = dtime(9, 15)
_MARKET_CLOSE_IST = dtime(15, 30)
_STATIC_DIR = Path(__file__).resolve().parent / "static"

_INTERVAL_PERIOD_MAP: dict[str, str] = {
    "1m": "1d",
    "5m": "5d",
    "15m": "5d",
    "1d": "3mo",
}

_MTM_LINE_RE = re.compile(
    r"^(?P<time>\d{2}:\d{2}:\d{2})\s+MTM\s+\[(?P<source>[^\]]+)\]\s+\|\s+"
    r"eq=Rs\s+(?P<eq>[-\d,]+\.\d+)\s+\|\s+"
    r"net=(?P<net>[+\-\d,]+\.\d+)\s+\((?P<ret>[+\-\d.]+)%\)\s+\|\s+"
    r"unr=(?P<unr>[+\-\d,]+\.\d+)\s+\|\s+"
    r"real=(?P<real>[+\-\d,]+\.\d+)\s+\|\s+"
    r"pos=(?P<pos>\d+)"
)

MarksFetcher = Callable[[list[str], dict[str, float]], tuple[dict[str, float], str]]
OhlcvFetcher = Callable[[list[str], str], dict[str, list[dict[str, Any]]]]


@dataclass(slots=True, frozen=True)
class DashboardConfig:
    """Configuration for the read-only live dashboard HTTP server."""

    host: str = "127.0.0.1"
    port: int = 8050
    state_path: Path = DEFAULT_PORTFOLIO_STATE_PATH
    journal_path: Path = DEFAULT_PORTFOLIO_JOURNAL_PATH
    reports_dir: Path = Path(".reports")
    logs_dir: Path = Path("logs")
    slippage_pct: float = 0.0005
    marks_ttl_seconds: float = 10.0
    charts_ttl_seconds: float = 20.0
    knowledge_db_path: Path = DEFAULT_KNOWLEDGE_DB_PATH
    validation_report_path: Path = Path(".reports/phase3_5_validation.json")
    phase36_report_path: Path = Path(".reports/phase3_6_validation.json")
    phase37_report_path: Path = Path(".reports/phase3_7_alpha_research.json")
    phase38_report_path: Path = Path(".reports/phase3_8_alpha_refinement.json")
    phase39_report_path: Path = Path(".reports/phase3_9_non_momentum.json")
    phase310_report_path: Path = Path(".reports/phase3_10_pit_validation.json")
    phase311_report_path: Path = Path(".reports/phase3_11_pit_audit.json")
    static_dir: Path = field(default=_STATIC_DIR)


def _parse_num(raw: str) -> float:
    return float(raw.replace(",", ""))


def parse_mtm_log_series(log_path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Extract live intraday equity points and recent log lines from a portfolio log."""
    if not log_path.exists():
        return [], []
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    series: list[dict[str, Any]] = []
    for line in lines:
        m = _MTM_LINE_RE.match(line.strip())
        if not m:
            continue
        series.append(
            {
                "time": m.group("time"),
                "source": m.group("source"),
                "equity": _parse_num(m.group("eq")),
                "net_pnl": _parse_num(m.group("net")),
                "return_pct": _parse_num(m.group("ret")),
                "unrealized_pnl": _parse_num(m.group("unr")),
                "realized_pnl": _parse_num(m.group("real")),
                "open_positions": int(m.group("pos")),
            }
        )
    return series, lines[-60:]


def compute_liquidation_metrics(
    *,
    entry_price: float,
    last_price: float,
    quantity: int,
    entry_cost: float,
    cost_model: CostModel,
    slippage_pct: float,
) -> dict[str, float]:
    """Compute live MTM and exact 'if-sold-now' realised P&L after CNC fees & DP charge."""
    qty = max(0, int(quantity))
    gross_pnl = (last_price - entry_price) * qty
    net_unrealized_pnl = gross_pnl - entry_cost

    if qty <= 0 or last_price <= 0:
        return {
            "gross_pnl": gross_pnl,
            "net_unrealized_pnl": net_unrealized_pnl,
            "exit_fill_price": 0.0,
            "exit_slippage": 0.0,
            "est_exit_fees": 0.0,
            "est_exit_dp": 0.0,
            "est_exit_stt": 0.0,
            "if_sold_now_pnl": -entry_cost,
            "breakeven_price": entry_price,
        }

    slip = max(0.0, min(0.25, float(slippage_pct)))
    exit_fill_price = last_price * (1.0 - slip)
    exit_slippage = (last_price - exit_fill_price) * qty
    breakdown = cost_model.itemized_charges(
        price=exit_fill_price,
        quantity=qty,
        is_buy=False,
    )
    est_exit_fees = breakdown.total
    if_sold_now_pnl = (exit_fill_price - entry_price) * qty - entry_cost - est_exit_fees
    denom = qty * max(1e-9, 1.0 - slip)
    breakeven_price = (entry_price * qty + entry_cost + est_exit_fees) / denom

    return {
        "gross_pnl": gross_pnl,
        "net_unrealized_pnl": net_unrealized_pnl,
        "exit_fill_price": exit_fill_price,
        "exit_slippage": exit_slippage,
        "est_exit_fees": est_exit_fees,
        "est_exit_dp": breakdown.dp_charge * (1.0 + cost_model.gst_pct),
        "est_exit_stt": breakdown.stt,
        "if_sold_now_pnl": if_sold_now_pnl,
        "breakeven_price": breakeven_price,
    }


def _bars_from_ohlcv_df(df: Any, *, interval: str) -> list[dict[str, Any]]:
    """Convert a single-symbol OHLCV DataFrame into IST JSON bars with cumulative VWAP."""
    if df is None or getattr(df, "empty", True):
        return []

    bars: list[dict[str, Any]] = []
    cum_pv = 0.0
    cum_vol = 0.0
    prev_session_date: str | None = None

    for ts, row in df.iterrows():
        try:
            o = float(row["Open"])
            h = float(row["High"])
            low = float(row["Low"])
            c = float(row["Close"])
            vol_raw = row.get("Volume", 0.0)
            v = float(vol_raw) if vol_raw is not None and math.isfinite(float(vol_raw)) else 0.0
        except (KeyError, TypeError, ValueError):
            continue

        if not (
            math.isfinite(o)
            and math.isfinite(h)
            and math.isfinite(low)
            and math.isfinite(c)
            and o > 0
            and h > 0
            and low > 0
            and c > 0
        ):
            continue

        dt_obj = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
        if isinstance(dt_obj, datetime):
            if dt_obj.tzinfo is None:
                dt_ist = dt_obj.replace(tzinfo=_IST)
            else:
                dt_ist = dt_obj.astimezone(_IST)
        else:
            continue

        session_date = dt_ist.date().isoformat()
        if interval != "1d" and session_date != prev_session_date:
            cum_pv = 0.0
            cum_vol = 0.0
            prev_session_date = session_date

        typical = (h + low + c) / 3.0
        if v > 0:
            cum_pv += typical * v
            cum_vol += v
        vwap = (cum_pv / cum_vol) if cum_vol > 0 else c

        bars.append(
            {
                "t": int(dt_ist.timestamp()),
                "time_ist": (
                    dt_ist.strftime("%Y-%m-%d")
                    if interval == "1d"
                    else dt_ist.strftime("%d %b %H:%M")
                ),
                "o": round(o, 2),
                "h": round(h, 2),
                "l": round(low, 2),
                "c": round(c, 2),
                "v": max(0.0, round(v, 2)),
                "vwap": round(vwap, 2),
            }
        )
    return bars


def fetch_intraday_ohlcv(
    symbols: list[str],
    *,
    interval: str = "1m",
    period: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Batch-fetch OHLCV + cumulative VWAP bars for multiple NSE symbols via yfinance."""
    unique_syms = list(dict.fromkeys(s for s in symbols if s))
    if not unique_syms:
        return {}

    eff_interval = interval if interval in _INTERVAL_PERIOD_MAP else "1m"
    eff_period = period or _INTERVAL_PERIOD_MAP[eff_interval]

    import yfinance as yf

    frame = yf.download(
        tickers=unique_syms,
        period=eff_period,
        interval=eff_interval,
        progress=False,
        auto_adjust=True,
        group_by="ticker",
    )
    if frame is None or frame.empty:
        return {sym: [] for sym in unique_syms}

    out: dict[str, list[dict[str, Any]]] = {}
    cols = frame.columns
    is_multi = hasattr(cols, "nlevels") and int(cols.nlevels) > 1

    if not is_multi:
        # Single-ticker flat columns: Open, High, Low, Close, Volume
        target_sym = unique_syms[0]
        out[target_sym] = _bars_from_ohlcv_df(frame, interval=eff_interval)
        for sym in unique_syms[1:]:
            out[sym] = []
        return out

    level0 = set(cols.get_level_values(0))
    for sym in unique_syms:
        if sym in level0:
            sub = frame[sym].dropna(how="all")
            out[sym] = _bars_from_ohlcv_df(sub, interval=eff_interval)
        else:
            out[sym] = []
    return out


def _is_nse_market_open(now_ist: datetime) -> bool:
    if now_ist.weekday() >= 5:
        return False
    t = now_ist.time()
    return _MARKET_OPEN_IST <= t <= _MARKET_CLOSE_IST


def _format_ist_ts(raw_ts: str | None) -> str:
    if not raw_ts:
        return ""
    try:
        dt = datetime.fromisoformat(raw_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(_IST).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return raw_ts


class DashboardDataService:
    """Thread-safe read-only aggregator for live state, P&L, logs, and charts."""

    def __init__(
        self,
        config: DashboardConfig,
        *,
        marks_fetcher: MarksFetcher | None = None,
        ohlcv_fetcher: OhlcvFetcher | None = None,
    ) -> None:
        self._config = config
        self._cost_model = CostModel.upstox_delivery()
        self._marks_fetcher = marks_fetcher or self._default_marks_fetcher
        self._ohlcv_fetcher = ohlcv_fetcher or (
            lambda syms, iv: fetch_intraday_ohlcv(syms, interval=iv)
        )
        self._lock = threading.Lock()
        self._marks_cache: tuple[float, tuple[str, ...], dict[str, float], str] | None = None
        self._charts_cache: dict[
            str, tuple[float, tuple[str, ...], dict[str, list[dict[str, Any]]]]
        ] = {}

    @staticmethod
    def _default_marks_fetcher(
        symbols: list[str], fallback: dict[str, float]
    ) -> tuple[dict[str, float], str]:
        return fetch_live_marks(symbols, broker=None, fallback_closes=fallback)

    def _find_latest_report(self) -> dict[str, Any]:
        today_ist = datetime.now(_IST).date().isoformat()
        today_file = self._config.reports_dir / f"portfolio_live_{today_ist}.json"
        candidate: Path | None = today_file if today_file.exists() else None
        if candidate is None and self._config.reports_dir.exists():
            matches = sorted(self._config.reports_dir.glob("portfolio_live_*.json"))
            if matches:
                candidate = matches[-1]
        if candidate is None:
            return {}
        try:
            loaded = json.loads(candidate.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _find_latest_log(self) -> Path | None:
        today_ist = datetime.now(_IST).date().isoformat()
        today_file = self._config.logs_dir / f"portfolio_live_{today_ist}.log"
        if today_file.exists():
            return today_file
        if self._config.logs_dir.exists():
            matches = sorted(self._config.logs_dir.glob("portfolio_live_*.log"))
            if matches:
                return matches[-1]
        return None

    def _load_portfolio(self) -> Portfolio:
        store = StateStore(self._config.state_path)
        try:
            loaded = store.load()
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            loaded = None
        if loaded is not None:
            return loaded
        return Portfolio.new(100_000.0)

    def _load_orders(self) -> list[dict[str, Any]]:
        if not self._config.journal_path.exists():
            return []
        try:
            raw = json.loads(self._config.journal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        rows = raw.get("orders", []) if isinstance(raw, dict) else []
        if not isinstance(rows, list):
            return []

        formatted: list[dict[str, Any]] = []
        for entry in reversed(rows):
            if not isinstance(entry, dict):
                continue
            formatted.append(
                {
                    "client_order_id": entry.get("client_order_id", ""),
                    "idempotency_key": entry.get("idempotency_key", ""),
                    "instrument_token": entry.get("instrument_token", ""),
                    "side": entry.get("side", ""),
                    "requested_quantity": int(entry.get("requested_quantity", 0) or 0),
                    "filled_quantity": int(entry.get("filled_quantity", 0) or 0),
                    "average_price": float(entry.get("average_price", 0.0) or 0.0),
                    "reference_price": float(entry.get("reference_price", 0.0) or 0.0),
                    "estimated_charges": float(entry.get("estimated_charges", 0.0) or 0.0),
                    "estimated_slippage_amount": float(
                        entry.get("estimated_slippage_amount", 0.0) or 0.0
                    ),
                    "status": entry.get("status", ""),
                    "broker_order_id": entry.get("broker_order_id", ""),
                    "fill_source": entry.get("fill_source", ""),
                    "is_simulated_fill": bool(entry.get("is_simulated_fill", False)),
                    "product": entry.get("product", "D"),
                    "updated_at_ist": _format_ist_ts(entry.get("updated_at")),
                }
            )
        return formatted

    def _get_live_marks(
        self, symbols: list[str], fallback: dict[str, float]
    ) -> tuple[dict[str, float], str]:
        if not symbols:
            return {}, "cash_only"
        key = tuple(sorted(symbols))
        now_mono = time.monotonic()
        with self._lock:
            cached = self._marks_cache
            if (
                cached is not None
                and (now_mono - cached[0]) < self._config.marks_ttl_seconds
                and cached[1] == key
            ):
                return dict(cached[2]), cached[3]

        marks, source = self._marks_fetcher(list(key), fallback)
        merged = dict(fallback)
        merged.update(marks)
        with self._lock:
            self._marks_cache = (time.monotonic(), key, dict(merged), source)
        return merged, source

    def _get_ohlcv_cached(
        self, symbols: list[str], interval: str
    ) -> dict[str, list[dict[str, Any]]]:
        eff_interval = interval if interval in _INTERVAL_PERIOD_MAP else "1m"
        key = tuple(dict.fromkeys(symbols))
        now_mono = time.monotonic()
        with self._lock:
            cached = self._charts_cache.get(eff_interval)
            if (
                cached is not None
                and (now_mono - cached[0]) < self._config.charts_ttl_seconds
                and cached[1] == key
            ):
                return cached[2]

        fetched = self._ohlcv_fetcher(list(key), eff_interval)
        with self._lock:
            self._charts_cache[eff_interval] = (time.monotonic(), key, fetched)
        return fetched

    def get_overview(self) -> dict[str, Any]:
        """Build complete real-time portfolio overview, liquidation P&L, logs, and orders."""
        now_ist = datetime.now(_IST)
        portfolio = self._load_portfolio()
        report = self._find_latest_report()

        fallback_marks: dict[str, float] = {}
        report_positions = report.get("positions", [])
        pos_iter = report_positions if isinstance(report_positions, list) else []
        for row in pos_iter:
            if isinstance(row, dict) and "symbol" in row and "last_price" in row:
                with contextlib.suppress(TypeError, ValueError):
                    fallback_marks[str(row["symbol"])] = float(row["last_price"])
        for sym, pos in portfolio.positions.items():
            fallback_marks.setdefault(sym, pos.entry_price)

        symbols = sorted(portfolio.positions.keys())
        marks, quote_source = self._get_live_marks(symbols, fallback_marks)

        equity = portfolio.equity(marks)
        invested_value = max(0.0, equity - portfolio.cash)
        gross_unrealized_pnl = portfolio.gross_unrealized_pnl(marks)
        net_unrealized_pnl = portfolio.unrealized_pnl(marks)
        net_mtm_pnl = equity - portfolio.starting_cash
        net_return_pct = (
            (net_mtm_pnl / portfolio.starting_cash) * 100.0 if portfolio.starting_cash > 0 else 0.0
        )

        position_rows: list[dict[str, Any]] = []
        entry_fees_total = 0.0
        est_exit_fees_total = 0.0
        est_exit_slippage_total = 0.0
        total_if_sold_now = 0.0

        for sym, pos in portfolio.positions.items():
            ltp = float(marks.get(sym, pos.entry_price))
            mkt_val = ltp * pos.quantity
            liq = compute_liquidation_metrics(
                entry_price=pos.entry_price,
                last_price=ltp,
                quantity=pos.quantity,
                entry_cost=pos.entry_cost,
                cost_model=self._cost_model,
                slippage_pct=self._config.slippage_pct,
            )
            entry_fees_total += pos.entry_cost
            est_exit_fees_total += liq["est_exit_fees"]
            est_exit_slippage_total += liq["exit_slippage"]
            total_if_sold_now += liq["if_sold_now_pnl"]

            pnl_pct = (
                ((ltp - pos.entry_price) / pos.entry_price) * 100.0 if pos.entry_price > 0 else 0.0
            )
            position_rows.append(
                {
                    "symbol": sym,
                    "short_symbol": sym.replace(".NS", ""),
                    "upstox_token": resolve_upstox_token(sym) or "",
                    "quantity": pos.quantity,
                    "entry_price": round(pos.entry_price, 2),
                    "last_price": round(ltp, 2),
                    "market_value": round(mkt_val, 2),
                    "weight_pct": round((mkt_val / equity) * 100.0, 2) if equity > 0 else 0.0,
                    "price_change_pct": round(pnl_pct, 2),
                    "gross_pnl": round(liq["gross_pnl"], 2),
                    "entry_cost": round(pos.entry_cost, 2),
                    "net_unrealized_pnl": round(liq["net_unrealized_pnl"], 2),
                    "est_exit_fees": round(liq["est_exit_fees"], 2),
                    "est_exit_dp": round(liq["est_exit_dp"], 2),
                    "est_exit_slippage": round(liq["exit_slippage"], 2),
                    "breakeven_price": round(liq["breakeven_price"], 2),
                    "if_sold_now_pnl": round(liq["if_sold_now_pnl"], 2),
                }
            )

        position_rows.sort(key=lambda r: float(r["market_value"]), reverse=True)

        liquidation_realized_pnl = portfolio.realized_pnl + total_if_sold_now
        liquidation_equity = portfolio.starting_cash + liquidation_realized_pnl
        liquidation_return_pct = (
            (liquidation_realized_pnl / portfolio.starting_cash) * 100.0
            if portfolio.starting_cash > 0
            else 0.0
        )

        log_path = self._find_latest_log()
        equity_series, log_tail = (
            parse_mtm_log_series(log_path) if log_path is not None else ([], [])
        )
        # Append freshest live snapshot point if log tick hasn't emitted this minute yet
        if symbols:
            now_hms = now_ist.strftime("%H:%M:%S")
            if not equity_series or equity_series[-1]["time"] != now_hms:
                equity_series.append(
                    {
                        "time": now_hms,
                        "source": quote_source,
                        "equity": round(equity, 2),
                        "net_pnl": round(net_mtm_pnl, 2),
                        "return_pct": round(net_return_pct, 2),
                        "unrealized_pnl": round(net_unrealized_pnl, 2),
                        "realized_pnl": round(portfolio.realized_pnl, 2),
                        "open_positions": len(position_rows),
                    }
                )

        return {
            "server_time_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
            "market_open": _is_nse_market_open(now_ist),
            "strategy": report.get("strategy", "regime_adaptive_portfolio"),
            "profile": report.get("profile", "balanced"),
            "regime": report.get("regime", "UNKNOWN"),
            "quote_source": quote_source,
            "slippage_pct": self._config.slippage_pct,
            "starting_cash": round(portfolio.starting_cash, 2),
            "cash": round(portfolio.cash, 2),
            "invested_value": round(invested_value, 2),
            "deployed_pct": round((invested_value / equity) * 100.0, 2) if equity > 0 else 0.0,
            "equity": round(equity, 2),
            "realized_pnl": round(portfolio.realized_pnl, 2),
            "gross_unrealized_pnl": round(gross_unrealized_pnl, 2),
            "entry_fees_total": round(entry_fees_total, 2),
            "net_unrealized_pnl": round(net_unrealized_pnl, 2),
            "net_mtm_pnl": round(net_mtm_pnl, 2),
            "net_return_pct": round(net_return_pct, 4),
            "estimated_exit_fees_total": round(est_exit_fees_total, 2),
            "estimated_exit_slippage_total": round(est_exit_slippage_total, 2),
            "liquidation_realized_pnl": round(liquidation_realized_pnl, 2),
            "liquidation_equity": round(liquidation_equity, 2),
            "liquidation_return_pct": round(liquidation_return_pct, 4),
            "open_positions": len(position_rows),
            "positions": position_rows,
            "equity_series": equity_series,
            "orders": self._load_orders(),
            "log_file": str(log_path) if log_path is not None else "",
            "log_tail": log_tail,
        }

    def get_charts(
        self,
        *,
        interval: str = "1m",
        include_benchmark: bool = True,
    ) -> dict[str, Any]:
        """Return live OHLCV candlestick series and position overlays for held stocks."""
        eff_interval = interval if interval in _INTERVAL_PERIOD_MAP else "1m"
        overview = self.get_overview()
        pos_by_sym = {str(p["symbol"]): p for p in overview["positions"]}
        ordered_syms = [str(p["symbol"]) for p in overview["positions"]]
        if include_benchmark and "^NSEI" not in ordered_syms:
            ordered_syms.append("^NSEI")

        raw_ohlcv = self._get_ohlcv_cached(ordered_syms, eff_interval)
        charts: list[dict[str, Any]] = []
        for sym in ordered_syms:
            bars = raw_ohlcv.get(sym, [])
            pos_info = pos_by_sym.get(sym)
            last_close = (
                float(bars[-1]["c"])
                if bars
                else (float(pos_info["last_price"]) if pos_info else 0.0)
            )
            first_open = float(bars[0]["o"]) if bars else last_close
            day_change_pct = (
                ((last_close - first_open) / first_open) * 100.0 if first_open > 0 else 0.0
            )
            charts.append(
                {
                    "symbol": sym,
                    "short_symbol": ("NIFTY 50" if sym == "^NSEI" else sym.replace(".NS", "")),
                    "is_benchmark": sym == "^NSEI",
                    "interval": eff_interval,
                    "last_price": round(
                        float(pos_info["last_price"]) if pos_info else last_close, 2
                    ),
                    "day_change_pct": round(day_change_pct, 2),
                    "entry_price": float(pos_info["entry_price"]) if pos_info else None,
                    "breakeven_price": float(pos_info["breakeven_price"]) if pos_info else None,
                    "quantity": int(pos_info["quantity"]) if pos_info else 0,
                    "net_unrealized_pnl": (
                        float(pos_info["net_unrealized_pnl"]) if pos_info else None
                    ),
                    "if_sold_now_pnl": float(pos_info["if_sold_now_pnl"]) if pos_info else None,
                    "bars": bars,
                }
            )

        return {
            "updated_at_ist": overview["server_time_ist"],
            "interval": eff_interval,
            "charts": charts,
        }

    def get_opportunities(self) -> dict[str, Any]:
        """Return read-only Phase 3 discovery, research, competition & shadow telemetry."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        db_path = self._config.knowledge_db_path
        if not db_path.exists():
            return {
                "updated_at_ist": now_ist,
                "available": False,
                "candidates": [],
                "research_dossiers": [],
                "strategy_competitions": [],
                "trade_decisions": [],
                "shadow_outcomes": [],
                "shadow_summary": {},
            }

        store = SQLiteKnowledgeStore(db_path)
        cands = [c.to_dict() for c in store.recent_opportunity_candidates(limit=40)]
        dossiers = [d.to_dict() for d in store.recent_research_dossiers(limit=30)]
        comps = [c.to_dict() for c in store.recent_strategy_competitions(limit=30)]
        decs = [d.to_dict() for d in store.recent_trade_decisions(limit=30)]
        shadows = [s.to_dict() for s in store.list_shadow_outcomes(limit=50)]
        summary = summarize_shadow_outcomes(store)
        return {
            "updated_at_ist": now_ist,
            "available": bool(cands or dossiers or comps or decs),
            "candidates": cands,
            "research_dossiers": dossiers,
            "strategy_competitions": comps,
            "trade_decisions": decs,
            "shadow_outcomes": shadows,
            "shadow_summary": summary,
        }

    def get_intelligence(self) -> dict[str, Any]:
        """Return read-only MarketState, regime probabilities, events, health & Phase 3 state."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        db_path = self._config.knowledge_db_path
        if not db_path.exists():
            return {
                "updated_at_ist": now_ist,
                "available": False,
                "market_state": None,
                "recent_events": [],
                "data_source_health": [],
                "agent_health": [],
                "candidates": [],
                "research_dossiers": [],
                "strategy_competitions": [],
                "trade_decisions": [],
                "shadow_outcomes": [],
                "shadow_summary": {},
            }

        store = SQLiteKnowledgeStore(db_path)
        ms = store.load_latest_market_state()
        opps = self.get_opportunities()
        return {
            "updated_at_ist": now_ist,
            "available": ms is not None or opps["available"],
            "market_state": ms.to_dict() if ms is not None else None,
            "recent_events": store.recent_events(limit=35),
            "data_source_health": store.list_data_source_health(),
            "agent_health": store.list_agent_health(),
            "candidates": opps["candidates"],
            "research_dossiers": opps["research_dossiers"],
            "strategy_competitions": opps["strategy_competitions"],
            "trade_decisions": opps["trade_decisions"],
            "shadow_outcomes": opps["shadow_outcomes"],
            "shadow_summary": opps["shadow_summary"],
        }

    def get_validation(self) -> dict[str, Any]:
        """Return read-only Phase 3.5 empirical validation & calibration report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.validation_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}

    def get_phase36_validation(self) -> dict[str, Any]:
        """Return read-only Phase 3.6 structural ablation & OOS validation report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.phase36_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}

    def get_phase37_research(self) -> dict[str, Any]:
        """Return read-only Phase 3.7 cross-sectional alpha research report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.phase37_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}

    def get_phase38_refinement(self) -> dict[str, Any]:
        """Return read-only Phase 3.8 alpha refinement & venue economics report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.phase38_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}

    def get_phase39_non_momentum(self) -> dict[str, Any]:
        """Return read-only Phase 3.9 orthogonal non-momentum alpha discovery report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.phase39_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}

    def get_phase310_pit_validation(self) -> dict[str, Any]:
        """Return read-only Phase 3.10 survivorship-free PIT Nifty 50 report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.phase310_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}

    def get_phase311_pit_universe(self) -> dict[str, Any]:
        """Return read-only Phase 3.11 historical PIT universe & coverage audit report."""
        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M:%S IST")
        rp = self._config.phase311_report_path
        if not rp.exists():
            return {"updated_at_ist": now_ist, "available": False, "report": None}
        raw = json.loads(rp.read_text(encoding="utf-8"))
        return {"updated_at_ist": now_ist, "available": True, "report": raw}


def create_dashboard_server(
    config: DashboardConfig | None = None,
    *,
    service: DashboardDataService | None = None,
) -> ThreadingHTTPServer:
    """Create a read-only ``ThreadingHTTPServer`` serving the live dashboard & JSON API."""
    cfg = config or DashboardConfig()
    data_service = service or DashboardDataService(cfg)
    index_path = cfg.static_dir / "index.html"

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # Silence verbose per-request stderr access logs for daemon cleanliness.
            return

        def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_bytes: bytes, status: HTTPStatus = HTTPStatus.OK) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path in {"/", "/index.html"}:
                if not index_path.exists():
                    self._send_json(
                        {"error": "Dashboard frontend index.html missing"},
                        status=HTTPStatus.NOT_FOUND,
                    )
                    return
                self._send_html(index_path.read_bytes())
                return

            if path == "/api/health":
                now_ist = datetime.now(_IST)
                self._send_json(
                    {
                        "status": "ok",
                        "time_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S IST"),
                        "market_open": _is_nse_market_open(now_ist),
                    }
                )
                return

            if path == "/api/overview":
                try:
                    self._send_json(data_service.get_overview())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to build overview: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/charts":
                qs = parse_qs(parsed.query)
                interval = qs.get("interval", ["1m"])[0]
                try:
                    self._send_json(data_service.get_charts(interval=interval))
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to fetch charts: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/intelligence":
                try:
                    self._send_json(data_service.get_intelligence())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load intelligence state: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/opportunities":
                try:
                    self._send_json(data_service.get_opportunities())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3 opportunity data: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/validation":
                try:
                    self._send_json(data_service.get_validation())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.5 validation report: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/validation/phase36":
                try:
                    self._send_json(data_service.get_phase36_validation())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.6 validation report: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/research/phase37":
                try:
                    self._send_json(data_service.get_phase37_research())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.7 research report: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/research/phase38":
                try:
                    self._send_json(data_service.get_phase38_refinement())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.8 refinement report: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/research/phase39":
                try:
                    self._send_json(data_service.get_phase39_non_momentum())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.9 non-momentum report: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/research/phase310":
                try:
                    self._send_json(data_service.get_phase310_pit_validation())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.10 PIT report: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            if path == "/api/research/phase311":
                try:
                    self._send_json(data_service.get_phase311_pit_universe())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        {"error": f"Failed to load Phase 3.11 PIT universe audit: {exc}"},
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                    )
                return

            self._send_json({"error": f"Not found: {path}"}, status=HTTPStatus.NOT_FOUND)

    return ThreadingHTTPServer((cfg.host, cfg.port), DashboardHandler)
