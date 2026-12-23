"""Command-line entry point for the Upshot Trade platform."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import typer

from backend import __version__
from backend.config import get_settings
from backend.logging_config import configure_logging, get_logger
from broker.token_store import TokenStore
from broker.upstox.auth import UpstoxAuth

app = typer.Typer(help="Upshot Trade — AI intraday paper-trading platform.")

_CODE_HELP = "The ?code=... value from the redirect URL"
_PROFILES = ("conservative", "balanced", "aggressive")
_RISK_PROFILE_DEFAULTS: dict[str, dict[str, float | int]] = {
    "conservative": {
        "risk_per_trade_pct": 0.75,
        "atr_multiple": 2.5,
        "max_daily_loss_pct": 2.0,
        "max_open_positions": 2,
        "max_consecutive_losses": 3,
    },
    "balanced": {
        "risk_per_trade_pct": 1.0,
        "atr_multiple": 2.0,
        "max_daily_loss_pct": 3.0,
        "max_open_positions": 3,
        "max_consecutive_losses": 4,
    },
    "aggressive": {
        "risk_per_trade_pct": 2.0,
        "max_daily_loss_pct": 5.0,
        "atr_multiple": 1.25,
        "max_open_positions": 10,
        "max_consecutive_losses": 8,
    },
}
_ATR_PERIOD_BY_PROFILE = {
    "conservative": 14,
    "balanced": 14,
    "aggressive": 3,
}

# Named symbol watchlists -> Upstox instrument tokens (NSE_EQ|<ISIN>).
_WATCHLISTS: dict[str, dict[str, str]] = {
    # Volatile small/mid caps that move enough intraday for scalping strategies.
    "smallcap-volatile": {
        "PTC": "NSE_EQ|INE877F01012",  # PTC India Ltd
        "MSTCLTD": "NSE_EQ|INE255X01014",  # MSTC Ltd
        "JAGRAN": "NSE_EQ|INE199G01027",  # Jagran Prakashan Ltd
        "BLIL": "NSE_EQ|INE525F01025",  # Balmer Lawrie Investments Ltd
        "BALMLAWRIE": "NSE_EQ|INE164A01016",  # Balmer Lawrie & Co Ltd
        "SUZLON": "NSE_EQ|INE040H01021",  # Suzlon Energy Ltd
        "RVNL": "NSE_EQ|INE415G01027",  # Rail Vikas Nigam Ltd
        "HUDCO": "NSE_EQ|INE031A01017",  # Housing & Urban Dev Corp
        "NBCC": "NSE_EQ|INE095N01031",  # NBCC (India) Ltd
        "IEX": "NSE_EQ|INE022Q01020",  # Indian Energy Exchange
        "TRIDENT": "NSE_EQ|INE064C01022",  # Trident Ltd
        "SJVN": "NSE_EQ|INE002L01015",  # SJVN Ltd
    },
    # Liquid large caps (Reliance + Tata group).
    "largecap": {
        "RELIANCE": "NSE_EQ|INE002A01018",  # Reliance Industries
        "TMCV": "NSE_EQ|INE1TAE01010",  # Tata Motors (CV)
        "TMPV": "NSE_EQ|INE155A01022",  # Tata Motors Passenger Vehicles
        "TATASTEEL": "NSE_EQ|INE081A01020",  # Tata Steel
        "TATAPOWER": "NSE_EQ|INE245A01021",  # Tata Power
    },
    # PSU / energy / infra: high-volume state-owned movers.
    "psu-energy": {
        "NTPC": "NSE_EQ|INE733E01010",  # NTPC Ltd
        "POWERGRID": "NSE_EQ|INE752E01010",  # Power Grid Corp
        "ONGC": "NSE_EQ|INE213A01029",  # Oil & Natural Gas Corp
        "COALINDIA": "NSE_EQ|INE522F01014",  # Coal India Ltd
        "IOC": "NSE_EQ|INE242A01010",  # Indian Oil Corp
        "GAIL": "NSE_EQ|INE129A01019",  # GAIL (India) Ltd
        "BEL": "NSE_EQ|INE263A01024",  # Bharat Electronics
        "BHEL": "NSE_EQ|INE257A01026",  # Bharat Heavy Electricals
        "SAIL": "NSE_EQ|INE114A01011",  # Steel Authority of India
        "NHPC": "NSE_EQ|INE848E01016",  # NHPC Ltd
        "IRFC": "NSE_EQ|INE053F01010",  # Indian Railway Finance Corp
        "IREDA": "NSE_EQ|INE202E01016",  # Indian Renewable Energy Dev
    },
    # Banks: liquid, trend cleanly intraday.
    "banks": {
        "SBIN": "NSE_EQ|INE062A01020",  # State Bank of India
        "HDFCBANK": "NSE_EQ|INE040A01034",  # HDFC Bank
        "ICICIBANK": "NSE_EQ|INE090A01021",  # ICICI Bank
        "AXISBANK": "NSE_EQ|INE238A01034",  # Axis Bank
        "KOTAKBANK": "NSE_EQ|INE237A01036",  # Kotak Mahindra Bank (updated ISIN)
        "PNB": "NSE_EQ|INE160A01022",  # Punjab National Bank
        "BANKBARODA": "NSE_EQ|INE028A01039",  # Bank of Baroda
        "CANBK": "NSE_EQ|INE476A01022",  # Canara Bank
        "IDFCFIRSTB": "NSE_EQ|INE092T01019",  # IDFC First Bank
        "FEDERALBNK": "NSE_EQ|INE171A01029",  # Federal Bank
        "YESBANK": "NSE_EQ|INE528G01035",  # Yes Bank
    },
    # IT services majors.
    "it": {
        "INFY": "NSE_EQ|INE009A01021",  # Infosys
        "TCS": "NSE_EQ|INE467B01029",  # Tata Consultancy Services
        "WIPRO": "NSE_EQ|INE075A01022",  # Wipro
        "HCLTECH": "NSE_EQ|INE860A01027",  # HCL Technologies
        "TECHM": "NSE_EQ|INE669C01036",  # Tech Mahindra
    },
    # High-beta / news-driven names that move hard intraday.
    "highbeta": {
        "ETERNAL": "NSE_EQ|INE758T01015",  # Eternal (Zomato)
        "PAYTM": "NSE_EQ|INE982J01020",  # One97 Communications
        "IDEA": "NSE_EQ|INE669E01016",  # Vodafone Idea
        "JIOFIN": "NSE_EQ|INE758E01017",  # Jio Financial Services
        "ITC": "NSE_EQ|INE154A01025",  # ITC Ltd
        "HINDALCO": "NSE_EQ|INE038A01020",  # Hindalco Industries
        "VEDL": "NSE_EQ|INE205A01025",  # Vedanta Ltd
        "DLF": "NSE_EQ|INE271C01023",  # DLF Ltd
        "ADANIENT": "NSE_EQ|INE423A01024",  # Adani Enterprises
        "ADANIPORTS": "NSE_EQ|INE742F01042",  # Adani Ports & SEZ
    },
}
# Everything combined: all sector lists merged (duplicates collapse by token).
_WATCHLISTS["all"] = {
    name: token
    for group in (
        "smallcap-volatile",
        "largecap",
        "psu-energy",
        "banks",
        "it",
        "highbeta",
    )
    for name, token in _WATCHLISTS[group].items()
}


def _sector_map_from_watchlists() -> dict[str, str]:
    """Map instrument tokens to sector/group labels from built-in watchlists."""
    mapping: dict[str, str] = {}
    for group, entries in _WATCHLISTS.items():
        if group == "all":
            continue
        for token in entries.values():
            mapping.setdefault(token, group)
    return mapping


def _normalize_profile(profile: str) -> str:
    normalized = profile.strip().lower()
    if normalized not in _PROFILES:
        typer.echo(f"Unknown profile '{profile}'. Choose: {', '.join(_PROFILES)}.")
        raise typer.Exit(code=1)
    return normalized


def _positive_float(value: float | None, name: str) -> float | None:
    if value is not None and value <= 0:
        typer.echo(f"{name} must be > 0.")
        raise typer.Exit(code=1)
    return value


def _positive_int(value: int | None, name: str) -> int | None:
    if value is not None and value <= 0:
        typer.echo(f"{name} must be > 0.")
        raise typer.Exit(code=1)
    return value


def _fmt_price(value: object) -> str:
    if isinstance(value, (int, float)):
        return f"{value:,.2f}"
    return "-"


def _fmt_money(value: object) -> str:
    if isinstance(value, (int, float)):
        return f"Rs {value:,.2f}"
    return "Rs -"


def _fmt_ts(value: object) -> str:
    if isinstance(value, datetime):
        return value.strftime("%H:%M:%S")
    return "--:--:--"


def _fmt_reason(data: dict[str, Any]) -> str:
    reason = data.get("reason") or data.get("signal_reason")
    return f" | {reason}" if reason else ""


def _make_terminal_event_handler(
    *,
    show_ticks: bool,
) -> Callable[[str, dict[str, Any]], None]:
    def _handler(event: str, data: dict[str, Any]) -> None:
        line = _format_live_event(event, data, show_ticks=show_ticks)
        if line:
            typer.echo(line)

    return _handler


def _format_live_event(
    event: str,
    data: dict[str, Any],
    *,
    show_ticks: bool,
) -> str | None:
    token = str(data.get("token", "-"))
    if event == "engine_started":
        return (
            f"ENGINE started strategy={data.get('strategy')} "
            f"cash={_fmt_money(data.get('starting_cash'))} atr_period={data.get('atr_period')}"
        )
    if event == "state_restored":
        return (
            f"ENGINE restored cash={_fmt_money(data.get('cash'))} "
            f"equity={_fmt_money(data.get('equity'))} open={data.get('open_positions')}"
        )
    if event == "warmup":
        return f"WARMUP {token} candles={data.get('candles')} ATR={_fmt_price(data.get('atr'))}"
    if event == "tick":
        if not show_ticks:
            return None
        return (
            f"{_fmt_ts(data.get('timestamp'))} TICK {token} "
            f"ltp={_fmt_price(data.get('price'))} vol={data.get('volume')}"
        )
    if event == "status":
        return (
            f"STATUS ticks={data.get('ticks')} equity={_fmt_money(data.get('equity'))} "
            f"cash={_fmt_money(data.get('cash'))} realized={_fmt_money(data.get('realized_pnl'))} "
            f"open={data.get('open_positions')}"
        )
    if event == "candle":
        return (
            f"{_fmt_ts(data.get('start_time'))} CANDLE {token} "
            f"O={_fmt_price(data.get('open'))} H={_fmt_price(data.get('high'))} "
            f"L={_fmt_price(data.get('low'))} C={_fmt_price(data.get('close'))} "
            f"ATR={_fmt_price(data.get('atr'))} signal={data.get('signal')}"
            f"{_fmt_reason(data)}"
        )
    if event == "entry_signal":
        return f"SIGNAL BUY {token} price={_fmt_price(data.get('price'))}{_fmt_reason(data)}"
    if event == "exit_signal":
        return f"SIGNAL SELL {token} price={_fmt_price(data.get('price'))}{_fmt_reason(data)}"
    if event == "position_plan":
        return (
            f"PLAN {token} approved={data.get('approved')} qty={data.get('quantity')} "
            f"stop={_fmt_price(data.get('stop'))}{_fmt_reason(data)}"
        )
    if event == "position_opened":
        return (
            f"BUY {token} qty={data.get('quantity')} entry={_fmt_price(data.get('entry'))} "
            f"stop={_fmt_price(data.get('stop'))} order={data.get('order_id')} "
            f"equity={_fmt_money(data.get('equity'))}"
        )
    if event == "position_closed":
        return (
            f"SELL {token} qty={data.get('quantity')} exit={_fmt_price(data.get('exit'))} "
            f"pnl={_fmt_money(data.get('pnl'))} reason={data.get('reason')} "
            f"equity={_fmt_money(data.get('equity'))}"
        )
    if event == "position_partially_closed":
        return (
            f"PARTIAL SELL {token} qty={data.get('quantity')} exit={_fmt_price(data.get('exit'))} "
            f"pnl={_fmt_money(data.get('pnl'))} reason={data.get('reason')} "
            f"equity={_fmt_money(data.get('equity'))}"
        )
    if event == "stop_triggered":
        return (
            f"STOP {token} last={_fmt_price(data.get('last_price'))} "
            f"stop={_fmt_price(data.get('stop'))}"
        )
    if event == "trailing_stop_updated":
        return f"TRAIL {token} stop={_fmt_price(data.get('stop'))}"
    if event in {"order_rejected", "order_ambiguous", "exit_failed"}:
        return f"{event.upper()} {token} reason={data.get('reason') or data.get('error')}"
    if event == "order_partial_fill":
        return (
            f"PARTIAL FILL {token} side={data.get('side')} "
            f"filled={data.get('filled_quantity')}/{data.get('requested_quantity')}"
        )
    if event == "eod_square_off":
        return f"EOD SQUARE-OFF open={data.get('open_positions')} @ {data.get('timestamp')}"
    if event == "kill_switch_engaged":
        return f"KILL SWITCH ENGAGED reason={data.get('reason')} flatten={data.get('flatten')}"
    if event == "reconciliation":
        return (
            f"RECONCILE source={data.get('source')} clean={data.get('is_clean')} "
            f"pos_drifts={len(data.get('discrepancies', []))} "
            f"ord_drifts={len(data.get('order_discrepancies', []))}"
        )
    if event in {"entry_skipped", "entry_blocked", "exit_skipped"}:
        return f"{event.upper()} {token} reason={data.get('reason')}"
    if event == "error":
        return f"ERROR stage={data.get('stage')} token={token}"
    return None


@app.command()
def version() -> None:
    """Print the application version."""
    typer.echo(__version__)


@app.command()
def check() -> None:
    """Load configuration and confirm the environment is wired correctly."""
    settings = get_settings()
    configure_logging(settings.log_level)
    log = get_logger("cli")
    log.info(
        "config_loaded",
        app_env=settings.app_env,
        initial_capital=settings.initial_capital,
        upstox_sandbox=settings.upstox.sandbox,
        postgres_host=settings.postgres.host,
        redis_host=settings.redis.host,
    )
    typer.echo("OK: configuration loaded successfully.")


@app.command(name="auth-url")
def auth_url() -> None:
    """Print the Upstox authorization URL to open in your browser."""
    settings = get_settings()
    if not settings.upstox.client_id:
        typer.echo("UPSTOX_CLIENT_ID is not set. Fill in .env first.")
        raise typer.Exit(code=1)
    auth = UpstoxAuth(settings.upstox)
    typer.echo("Open this URL, log in, and approve. You'll be redirected with a ?code=...")
    typer.echo(auth.build_authorization_url())


@app.command(name="auth-token")
def auth_token(code: str = typer.Argument(..., help=_CODE_HELP)) -> None:
    """Exchange an authorization code for an access token and store it."""
    settings = get_settings()
    auth = UpstoxAuth(settings.upstox)
    token = auth.exchange_code_for_token(code)
    typer.echo(f"OK: access token stored, valid until {token.expires_at} (UTC).")


@app.command(name="auth-status")
def auth_status() -> None:
    """Report whether a valid Upstox access token is currently stored."""
    token = TokenStore().load()
    if token and token.is_valid():
        typer.echo(f"Valid token, expires {token.expires_at} (UTC).")
    else:
        typer.echo("No valid token. Run `upshot auth-url` then `upshot auth-token <code>`.")


@app.command()
def strategies() -> None:
    """List available strategies, versions, families, and status."""
    from strategies.registry import list_strategy_specs

    for spec in list_strategy_specs():
        profs = ", ".join(spec.profiles)
        typer.echo(
            f"{spec.name:<28} v{spec.version} | {spec.family:<14} | "
            f"{spec.status.value:<13} | profiles: {profs}"
        )


@app.command()
def watchlists() -> None:
    """List named symbol watchlists usable with `live --watchlist`."""
    for name, symbols in _WATCHLISTS.items():
        typer.echo(f"{name}:")
        for symbol, token in symbols.items():
            typer.echo(f"  {symbol:<12} {token}")


@app.command()
def backtest(
    symbol: str = typer.Option("RELIANCE.NS", help="Yahoo symbol, e.g. RELIANCE.NS"),
    interval: str = typer.Option("5m", help="Candle interval: 1m, 5m, 15m, 1d"),
    days: int = typer.Option(30, help="Lookback window in days"),
    strategy: str = typer.Option("opening_range_breakout", help="Strategy name"),
    profile: str = typer.Option(
        "balanced",
        help="Strategy profile: conservative, balanced, aggressive",
    ),
    use_risk: bool = typer.Option(False, help="Size via RiskManager (ATR stop + risk%)"),
    regime_filter: bool = typer.Option(
        False, "--regime-filter/--no-regime-filter", help="Gate entries by market regime"
    ),
) -> None:
    """Run a backtest of the selected strategy on Yahoo historical data."""
    from datetime import UTC, datetime, timedelta

    from backend.marketdata.models import Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from backtesting.engine import BacktestEngine
    from strategies.registry import create_strategy

    settings = get_settings()
    profile = _normalize_profile(profile)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    provider = YahooHistoricalProvider()
    candles = provider.get_candles(symbol, Interval(interval), start, end)
    if not candles:
        typer.echo(f"No candles returned for {symbol} ({interval}, {days}d).")
        raise typer.Exit(code=1)

    risk_manager = None
    if use_risk:
        from risk.manager import RiskManager

        risk_manager = RiskManager(starting_equity=settings.initial_capital)

    engine = BacktestEngine(
        create_strategy(strategy, profile=profile, regime_filter=regime_filter),
        initial_capital=settings.initial_capital,
        risk_manager=risk_manager,
        atr_period=_ATR_PERIOD_BY_PROFILE[profile],
    )
    result = engine.run(candles)
    sized = "risk-sized" if use_risk else "fixed 1-unit"
    typer.echo(
        f"Backtest: {strategy} ({profile}) on {symbol} {interval} "
        f"over {len(candles)} candles ({sized})"
    )
    typer.echo(result.report.as_text())


@app.command(name="backtest-multi")
def backtest_multi(
    symbols: str = typer.Option(
        "RELIANCE.NS,TCS.NS,INFY.NS,HDFCBANK.NS",
        help="Comma-separated Yahoo symbols",
    ),
    interval: str = typer.Option("5m", help="Candle interval: 1m, 5m, 15m, 1d"),
    days: int = typer.Option(30, help="Lookback window in days"),
    strategy: str = typer.Option("vwap_mean_reversion", help="Strategy name"),
    profile: str = typer.Option(
        "balanced",
        help="Strategy profile: conservative, balanced, aggressive",
    ),
) -> None:
    """Run a strategy across multiple symbols and print a combined report."""
    from datetime import UTC, datetime, timedelta

    from backend.marketdata.models import Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from backtesting.multi_symbol import run_multi_symbol
    from strategies.registry import create_strategy as _factory

    settings = get_settings()
    profile = _normalize_profile(profile)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    symbol_list = [s.strip() for s in symbols.split(",") if s.strip()]
    capital_each = settings.initial_capital / max(1, len(symbol_list))

    result = run_multi_symbol(
        provider=YahooHistoricalProvider(),
        symbols=symbol_list,
        interval=Interval(interval),
        start=start,
        end=end,
        strategy_factory=lambda: _factory(strategy, profile=profile),
        capital_per_symbol=capital_each,
    )

    typer.echo(f"Multi-symbol backtest: {strategy} ({profile}) {interval} over {days}d")
    typer.echo(f"Symbols: {', '.join(symbol_list)}")
    typer.echo(f"Total trades (combined): {result.total_trades}")
    typer.echo("")
    typer.echo("== Combined ==")
    typer.echo(result.combined.as_text())
    typer.echo("")
    for sym, report in result.per_symbol.items():
        typer.echo(
            f"-- {sym}: return {report.total_return_pct:.2f}% "
            f"trades {report.num_trades} PF {report.profit_factor:.2f}"
        )


@app.command()
def validate(
    symbols: str = typer.Option(
        "RELIANCE.NS,TCS.NS,INFY.NS,HDFCBANK.NS,SBIN.NS,ITC.NS,TATASTEEL.NS,SUZLON.NS",
        help="Comma-separated Yahoo symbols to validate across",
    ),
    interval: str = typer.Option("5m", help="Candle interval: 1m, 5m, 15m, 1d"),
    days: int = typer.Option(30, help="Lookback window in days"),
    strategy: str = typer.Option("momentum_scalper", help="Strategy name"),
    profile: str = typer.Option(
        "aggressive", help="Strategy profile: conservative, balanced, aggressive"
    ),
    use_risk: bool = typer.Option(
        True, help="Size via RiskManager (ATR stop + risk%) — matches live behaviour"
    ),
    windows: int = typer.Option(5, help="Walk-forward out-of-sample windows per symbol"),
    sims: int = typer.Option(2000, help="Monte Carlo resampling simulations"),
    dd_threshold: float = typer.Option(
        20.0, help="Drawdown threshold (%) for Monte Carlo breach probability"
    ),
    fill_mode: str = typer.Option(
        "next_open", help="Fill mode: next_open (leak-free default) or same_close"
    ),
    square_off: bool = typer.Option(
        True, "--square-off/--no-square-off", help="Enforce NSE 15:15 IST EOD square-off"
    ),
    cost_sensitivity: bool = typer.Option(
        False, help="Run 0.5x–2.0x transaction cost & slippage sensitivity sweep"
    ),
    regime_filter: bool = typer.Option(
        False, "--regime-filter/--no-regime-filter", help="Gate entries by market regime"
    ),
    track: bool = typer.Option(
        True, "--track/--no-track", help="Record run in .experiments/ store"
    ),
    out: str | None = typer.Option(
        None, "--out", "-o", help="Write the full report to this .txt file"
    ),
) -> None:
    """Validation harness: Phase 1 metrics + walk-forward + Monte Carlo + research gates."""
    from datetime import UTC, datetime, timedelta
    from typing import Literal, cast

    from backend.marketdata.models import Candle, Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from backtesting.costs import CostModel
    from backtesting.engine import BacktestEngine, FillMode, Trade
    from backtesting.experiments import (
        ExperimentRecord,
        ExperimentStore,
        compute_dataset_id,
    )
    from backtesting.metrics import PerformanceReport, build_report
    from backtesting.monte_carlo import monte_carlo
    from backtesting.multi_symbol import align_equity_curves
    from backtesting.session import NSE_SESSION
    from backtesting.validation import (
        cost_sensitivity_analysis,
        evaluate_research_gates,
        regime_performance_breakdown,
    )
    from backtesting.walkforward import walk_forward
    from risk.limits import RiskLimits
    from risk.manager import RiskManager, SizingConfig
    from strategies.base import Strategy
    from strategies.registry import create_strategy

    if fill_mode not in ("next_open", "same_close"):
        typer.echo(f"Invalid fill_mode '{fill_mode}'. Choose: next_open, same_close.")
        raise typer.Exit(code=1)
    typed_fill_mode = cast(FillMode, fill_mode)

    settings = get_settings()
    profile = _normalize_profile(profile)
    interval_enum = Interval(interval)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    symbol_list = [s.strip() for s in symbols.split(",") if s.strip()]
    if not symbol_list:
        typer.echo("Provide at least one symbol.")
        raise typer.Exit(code=1)
    capital_each = settings.initial_capital / len(symbol_list)

    defaults = _RISK_PROFILE_DEFAULTS[profile]
    atr_period = _ATR_PERIOD_BY_PROFILE[profile]

    def _strategy_factory() -> Strategy:
        return create_strategy(strategy, profile=profile, regime_filter=regime_filter)

    def _risk_factory() -> RiskManager:
        return RiskManager(
            starting_equity=capital_each,
            limits=RiskLimits(
                max_daily_loss_pct=float(defaults["max_daily_loss_pct"]),
                max_open_positions=int(defaults["max_open_positions"]),
                max_consecutive_losses=int(defaults["max_consecutive_losses"]),
            ),
            sizing=SizingConfig(
                risk_per_trade_pct=float(defaults["risk_per_trade_pct"]),
                atr_multiple=float(defaults["atr_multiple"]),
            ),
        )

    provider = YahooHistoricalProvider()
    candles_by_symbol: dict[str, list[Candle]] = {}
    per_symbol: dict[str, PerformanceReport] = {}
    all_pnls: list[float] = []
    all_trades: list[Trade] = []
    curves: list[tuple[list[datetime], list[float]]] = []
    capitals: list[float] = []
    bars_in_market_total = 0
    wf_profitable: list[float] = []
    wf_consistency: list[float] = []
    skipped: list[str] = []

    for sym in symbol_list:
        candles = provider.get_candles(sym, interval_enum, start, end)
        if not candles:
            skipped.append(sym)
            continue
        candles_by_symbol[sym] = candles
        engine = BacktestEngine(
            _strategy_factory(),
            initial_capital=capital_each,
            risk_manager=_risk_factory() if use_risk else None,
            atr_period=atr_period,
            fill_mode=typed_fill_mode,
            intraday_square_off=square_off,
            session_config=NSE_SESSION,
        )
        result = engine.run(candles)
        per_symbol[sym] = result.report
        all_trades.extend(result.trades)
        all_pnls.extend(trade.pnl for trade in result.trades)
        curves.append((result.equity_timestamps, result.equity_curve))
        capitals.append(capital_each)
        bars_in_market_total += result.bars_in_market

        wf = walk_forward(
            candles,
            _strategy_factory,
            n_windows=windows,
            initial_capital=capital_each,
            interval=interval_enum,
            risk_manager_factory=_risk_factory if use_risk else None,
            atr_period=atr_period,
            fill_mode=typed_fill_mode,
            intraday_square_off=square_off,
            session_config=NSE_SESSION,
        )
        wf_profitable.append(wf.profitable_window_pct)
        wf_consistency.append(wf.consistency)

    if not per_symbol:
        typer.echo(f"No candle data for any symbol (skipped: {', '.join(skipped)}).")
        raise typer.Exit(code=1)

    aligned_ts, combined_curve = align_equity_curves(curves, capitals)
    initial_combined = sum(capitals)
    combined = build_report(
        initial_combined,
        combined_curve,
        all_pnls,
        trades=all_trades,
        interval=interval_enum,
        total_bars=len(aligned_ts),
        bars_in_market=round(bars_in_market_total / len(per_symbol)),
    )
    mc = monte_carlo(all_pnls, initial_combined, n_sims=sims, dd_threshold_pct=dd_threshold)
    avg_wf_profitable = sum(wf_profitable) / len(wf_profitable) if wf_profitable else 0.0
    avg_wf_consistency = sum(wf_consistency) / len(wf_consistency) if wf_consistency else 0.0

    from backtesting.walkforward import WalkForwardResult

    wf_agg = WalkForwardResult(
        windows=[],
        profitable_window_pct=avg_wf_profitable,
        mean_return_pct=combined.total_return_pct,
        std_return_pct=0.0,
        worst_window_pct=0.0,
        best_window_pct=0.0,
        consistency=avg_wf_consistency,
    )
    decision = evaluate_research_gates(combined, wf_agg, mc)
    regimes = regime_performance_breakdown(candles_by_symbol, all_trades)
    dataset_id = compute_dataset_id(candles_by_symbol, interval_enum)

    sized = "risk-sized (ATR stop + risk%)" if use_risk else "fixed 1-unit"
    lines: list[str] = []
    lines.append("=" * 70)
    lines.append("VALIDATION REPORT (Phase 1)")
    lines.append("=" * 70)
    lines.append(
        f"Strategy   : {strategy} ({profile}), {sized}\n"
        f"Execution  : fill={fill_mode}, intraday_square_off={square_off}\n"
        f"Dataset    : {dataset_id}   Interval: {interval}   Lookback: {days}d   "
        f"Symbols: {len(per_symbol)}"
    )
    if skipped:
        lines.append(f"Skipped (no data): {', '.join(skipped)}")
    lines.append("")
    lines.append("== COMBINED PERFORMANCE (net of costs+slippage) ==")
    lines.append(combined.as_text())
    lines.append("")
    lines.append("== WALK-FORWARD STABILITY (avg across symbols) ==")
    lines.append(f"Profitable windows : {avg_wf_profitable:.1f}%")
    lines.append(f"Consistency        : {avg_wf_consistency:.2f}  (mean/std of window returns)")
    lines.append("")
    lines.append("== MONTE CARLO ROBUSTNESS (trade bootstrap) ==")
    lines.append(mc.as_text())
    lines.append("")
    lines.append("== RESEARCH GATES ==")
    lines.append(decision.as_text())
    if regimes:
        lines.append("")
        lines.append("== REGIME BREAKDOWN (causal at entry) ==")
        for reg_name, stats in sorted(regimes.items()):
            pf_str = "inf" if stats.profit_factor == float("inf") else f"{stats.profit_factor:.2f}"
            lines.append(
                f"  {reg_name:<14} trades {stats.trades:>4}  WR {stats.win_rate:5.1f}%  "
                f"PnL {stats.total_pnl:9.2f}  PF {pf_str:>5}"
            )
    if cost_sensitivity:
        lines.append("")
        lines.append("== COST & SLIPPAGE SENSITIVITY ==")
        sens = cost_sensitivity_analysis(
            candles_by_symbol,
            _strategy_factory,
            capital_per_symbol=capital_each,
            risk_manager_factory=_risk_factory if use_risk else None,
            atr_period=atr_period,
            fill_mode=typed_fill_mode,
            intraday_square_off=square_off,
            session_config=NSE_SESSION,
        )
        for pt in sens:
            pf_str = "inf" if pt.profit_factor == float("inf") else f"{pt.profit_factor:.2f}"
            lines.append(
                f"  {pt.multiplier:>3.1f}x  ret {pt.total_return_pct:7.2f}%  "
                f"Sharpe {pt.sharpe:6.2f}  PF {pf_str:>5}  costs {pt.total_costs:8.2f}"
            )
    lines.append("")
    lines.append("== PER-SYMBOL ==")
    for sym, report in sorted(per_symbol.items()):
        pf_str = "inf" if report.profit_factor == float("inf") else f"{report.profit_factor:5.2f}"
        lines.append(
            f"  {sym:<14} ret {report.total_return_pct:7.2f}%  "
            f"trades {report.num_trades:>4}  PF {pf_str}  "
            f"Sharpe {report.sharpe:6.2f}  maxDD {report.max_drawdown_pct:5.2f}%"
        )
    lines.append("=" * 70)
    report_text = "\n".join(lines)
    typer.echo(report_text)

    if track:
        from dataclasses import asdict

        period_str = (
            f"{aligned_ts[0].isoformat()}..{aligned_ts[-1].isoformat()}"
            if aligned_ts
            else f"{start.isoformat()}..{end.isoformat()}"
        )
        partition_val: Literal["full"] = "full"
        rec = ExperimentRecord(
            strategy_name=strategy,
            strategy_version="v1-phase1",
            profile=profile,
            parameters={
                "use_risk": use_risk,
                "atr_period": atr_period,
                **defaults,
            },
            dataset_id=dataset_id,
            symbols=sorted(per_symbol),
            timeframe=interval,
            train_period="none (full rule-based OOS window)",
            validation_period=period_str,
            test_period=period_str,
            partition=partition_val,
            cost_assumptions={"model": "CostModel", "slippage_pct": 0.0005, **asdict(CostModel())},
            execution_assumptions={
                "fill_mode": fill_mode,
                "intraday_square_off": square_off,
                "session": "NSE 09:15-15:30 IST, square_off 15:15",
            },
            performance_metrics=combined.to_dict(),
            risk_metrics={
                "wf_profitable_window_pct": avg_wf_profitable,
                "wf_consistency": avg_wf_consistency,
                "mc_prob_profit": mc.prob_profit,
                "mc_return_p5": mc.return_p5,
                "mc_return_p50": mc.return_p50,
                "mc_return_p95": mc.return_p95,
            },
            validation_status=decision.status,
            decision_reason=decision.summary,
        )
        art = ExperimentStore().record(rec)
        typer.echo(f"\nTracked experiment {rec.experiment_id} -> {art}")

    if out:
        from pathlib import Path

        Path(out).write_text(report_text)
        typer.echo(f"\nWrote report to {out}")


@app.command()
def experiments(
    limit: int = typer.Option(20, help="Maximum recent experiments to display"),
    strategy: str | None = typer.Option(None, help="Filter by strategy name"),
) -> None:
    """List tracked validation experiments from `.experiments/`."""
    from backtesting.experiments import ExperimentStore

    records = ExperimentStore().list_recent(limit=limit, strategy_name=strategy)
    if not records:
        typer.echo("No recorded experiments found.")
        return
    for rec in records:
        ret = rec.performance_metrics.get("total_return_pct", 0.0)
        sharpe = rec.performance_metrics.get("sharpe", 0.0)
        trades = rec.performance_metrics.get("num_trades", 0)
        typer.echo(
            f"{rec.experiment_id} | {rec.created_at[:19]} | {rec.strategy_name} ({rec.profile}) | "
            f"{rec.validation_status:<12} | ret={ret}% sharpe={sharpe} trades={trades}"
        )


@app.command()
def diagnose(
    symbols: str = typer.Option(
        "RELIANCE.NS,TCS.NS,INFY.NS,HDFCBANK.NS,SBIN.NS,ITC.NS,TATASTEEL.NS,SUZLON.NS",
        help="Comma-separated Yahoo symbols",
    ),
    interval: str = typer.Option("15m", help="Candle interval: 1m, 5m, 15m, 1d"),
    days: int = typer.Option(58, help="Lookback window in days"),
    strategy: str = typer.Option("opening_range_breakout", help="Strategy name"),
    profile: str = typer.Option("balanced", help="Strategy profile"),
    partition: str = typer.Option("train", help="Chronological split: train, validation, full"),
) -> None:
    """Run Phase 2.1 gross-vs-net diagnostics (MFE/MAE, exits, regimes, costs)."""
    from datetime import UTC, datetime, timedelta

    from backend.marketdata.models import Candle, Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from backtesting.diagnostics import diagnose_strategy
    from backtesting.walkforward import chronological_split
    from risk.limits import RiskLimits
    from risk.manager import RiskManager, SizingConfig
    from strategies.base import Strategy
    from strategies.registry import create_strategy

    settings = get_settings()
    profile = _normalize_profile(profile)
    interval_enum = Interval(interval)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    symbol_list = [s.strip() for s in symbols.split(",") if s.strip()]
    provider = YahooHistoricalProvider()
    by_sym: dict[str, list[Candle]] = {}
    for sym in symbol_list:
        c = provider.get_candles(sym, interval_enum, start, end)
        if not c:
            continue
        if partition == "train":
            by_sym[sym] = chronological_split(c, embargo_bars=5).train
        elif partition == "validation":
            by_sym[sym] = chronological_split(c, embargo_bars=5).validation
        else:
            by_sym[sym] = c
    if not by_sym:
        typer.echo("No candle data fetched.")
        raise typer.Exit(code=1)

    defaults = _RISK_PROFILE_DEFAULTS[profile]
    atr_period = _ATR_PERIOD_BY_PROFILE[profile]
    cap_each = settings.initial_capital / len(by_sym)

    def _sf() -> Strategy:
        return create_strategy(strategy, profile=profile)

    def _rf() -> RiskManager:
        return RiskManager(
            starting_equity=cap_each,
            limits=RiskLimits(
                max_daily_loss_pct=float(defaults["max_daily_loss_pct"]),
                max_open_positions=int(defaults["max_open_positions"]),
                max_consecutive_losses=int(defaults["max_consecutive_losses"]),
            ),
            sizing=SizingConfig(
                risk_per_trade_pct=float(defaults["risk_per_trade_pct"]),
                atr_multiple=float(defaults["atr_multiple"]),
            ),
        )

    rep = diagnose_strategy(
        by_sym,
        _sf,
        initial_capital=settings.initial_capital,
        interval=interval_enum,
        strategy_name=strategy,
        profile=profile,
        partition=partition,
        risk_manager_factory=_rf,
        atr_period=atr_period,
    )
    typer.echo(rep.as_text())


@app.command(name="validate-pairs")
def validate_pairs(
    symbol_a: str = typer.Option("INFY.NS", help="First symbol in pair"),
    symbol_b: str = typer.Option("WIPRO.NS", help="Second symbol in pair"),
    interval: str = typer.Option("1d", help="Candle interval: 15m or 1d"),
    days: int = typer.Option(730, help="Lookback window in days"),
    profile: str = typer.Option("balanced", help="Strategy profile"),
    long_only: bool = typer.Option(False, help="Restrict to long-only leg"),
) -> None:
    """Validate cointegration pairs trading on two Yahoo Finance symbols."""
    from datetime import UTC, datetime, timedelta

    from backend.marketdata.models import Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from backtesting.monte_carlo import monte_carlo
    from backtesting.pairs import PairBacktestEngine
    from backtesting.validation import evaluate_research_gates
    from backtesting.walkforward import WalkForwardResult
    from strategies.registry import create_pair_strategy

    settings = get_settings()
    profile = _normalize_profile(profile)
    interval_enum = Interval(interval)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    provider = YahooHistoricalProvider()
    ca = provider.get_candles(symbol_a, interval_enum, start, end)
    cb = provider.get_candles(symbol_b, interval_enum, start, end)
    if not ca or not cb:
        typer.echo("Insufficient candle data for pair symbols.")
        raise typer.Exit(code=1)

    strat = create_pair_strategy("pairs_trading", profile=profile, long_only=long_only)
    eng = PairBacktestEngine(
        strat,
        initial_capital=settings.initial_capital,
        long_only=long_only,
    )
    res = eng.run(ca, cb)
    pnls = [t.pnl for t in res.trades]
    mc = monte_carlo(pnls, settings.initial_capital, n_sims=2000)
    wf_pct = 100.0 if res.report.total_return_pct > 0 else 0.0
    wf_stub = WalkForwardResult([], wf_pct, res.report.total_return_pct, 0, 0, 0, 0)
    dec = evaluate_research_gates(res.report, wf_stub, mc)

    typer.echo(
        f"Pair Validation: {symbol_a} / {symbol_b} ({interval}, {profile}, long_only={long_only})"
    )
    typer.echo(res.report.as_text())
    typer.echo("")
    typer.echo(mc.as_text())
    typer.echo("")
    typer.echo(dec.as_text())


def _load_portfolio_data(
    *,
    universe: str,
    years: int,
    safe_haven: str = "GOLDBEES.NS",
    benchmark: str = "^NSEI",
) -> tuple[dict[str, list[Any]], list[Any], list[Any]]:
    from datetime import UTC, timedelta

    from backend.marketdata.models import Candle, Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from strategies.portfolio.base import NIFTY50_UNIVERSE, NIFTY75_UNIVERSE

    u_key = universe.strip().lower()
    if u_key == "nifty50":
        tickers = list(NIFTY50_UNIVERSE)
    elif u_key == "nifty75":
        tickers = list(NIFTY75_UNIVERSE)
    else:
        tickers = [s.strip() for s in universe.split(",") if s.strip()]
    if not tickers:
        typer.echo("Universe produced zero tickers.")
        raise typer.Exit(code=1)

    end = datetime.now(UTC)
    start = end - timedelta(days=max(365, years * 366))
    provider = YahooHistoricalProvider(auto_adjust=True)
    by_sym: dict[str, list[Candle]] = {}
    for sym in tickers:
        candles = provider.get_candles(sym, Interval.ONE_DAY, start, end)
        if len(candles) >= 260:
            by_sym[sym] = candles
    if not by_sym:
        typer.echo("No daily candle history downloaded for universe.")
        raise typer.Exit(code=1)

    bench_candles = (
        provider.get_candles(benchmark, Interval.ONE_DAY, start, end) if benchmark else []
    )
    haven_candles = (
        provider.get_candles(safe_haven, Interval.ONE_DAY, start, end) if safe_haven else []
    )
    return by_sym, bench_candles, haven_candles


@app.command(name="backtest-portfolio")
def backtest_portfolio(
    strategy: str = typer.Option(
        "vol_scaled_momentum",
        "--strategy",
        "-s",
        help=(
            "Portfolio strategy: vol_scaled_momentum, portfolio_breakout, regime_adaptive_portfolio"
        ),
    ),
    profile: str = typer.Option("balanced", help="conservative, balanced, or aggressive"),
    universe: str = typer.Option(
        "nifty50",
        help="Universe preset (nifty50, nifty75) or comma-separated Yahoo symbols",
    ),
    partition: str = typer.Option(
        "validation",
        help="Chronological slice: train (60%), validation (20%), holdout (20%), or full",
    ),
    cost_schedule: str = typer.Option(
        "upstox_delivery",
        help="Charge schedule: upstox_delivery (CNC + DP fee) or upstox_intraday (MIS)",
    ),
    capital: float | None = typer.Option(None, help="Starting shared capital in INR"),
    years: int = typer.Option(10, help="Lookback history in years"),
    slippage_pct: float = typer.Option(0.0005, help="Per-side slippage fraction"),
    record: bool = typer.Option(
        False, "--record/--no-record", help="Record run in ExperimentStore (enforces Holdout lock)"
    ),
) -> None:
    """Backtest a shared-capital multi-asset portfolio strategy with full Upstox costs."""
    from agents.evaluation_agent import EvaluationAgent
    from backtesting.costs import CostModel
    from backtesting.experiments import ExperimentStore, HoldoutContaminationError, Partition
    from strategies.portfolio import (
        DEFAULT_BENCHMARK,
        DEFAULT_SAFE_HAVEN,
        available_portfolio_strategies,
    )

    profile = _normalize_profile(profile)
    if strategy not in available_portfolio_strategies():
        typer.echo(
            f"Unknown portfolio strategy '{strategy}'. "
            f"Available: {', '.join(available_portfolio_strategies())}"
        )
        raise typer.Exit(code=1)
    if partition not in {"train", "validation", "holdout", "full"}:
        typer.echo("partition must be one of: train, validation, holdout, full")
        raise typer.Exit(code=1)

    settings = get_settings()
    init_cap = float(capital or max(100_000.0, settings.initial_capital))
    cm = (
        CostModel.upstox_intraday()
        if cost_schedule.strip().lower() == "upstox_intraday"
        else CostModel.upstox_delivery()
    )

    typer.echo(
        f"Loading {years}y daily data for universe={universe} (safe_haven={DEFAULT_SAFE_HAVEN})..."
    )
    by_sym, bench_c, haven_c = _load_portfolio_data(
        universe=universe,
        years=years,
        safe_haven=DEFAULT_SAFE_HAVEN,
        benchmark=DEFAULT_BENCHMARK,
    )

    evaluator = EvaluationAgent()
    store = ExperimentStore() if record else None
    part: Partition = partition  # type: ignore[assignment]
    try:
        rep = evaluator.evaluate_portfolio(
            by_sym,
            strategy_name=strategy,
            profile=profile,
            initial_capital=init_cap,
            partition=part,
            benchmark_candles=bench_c,
            safe_haven_symbol=DEFAULT_SAFE_HAVEN,
            safe_haven_candles=haven_c,
            experiment_store=store,
            slippage_pct=slippage_pct,
            cost_model=cm,
        )
    except HoldoutContaminationError as exc:
        typer.echo(f"HOLDOUT BLOCKED: {exc}")
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"\nPortfolio Backtest: {strategy} ({profile}, partition={partition}, "
        f"symbols={len(by_sym)}, costs={cm.schedule_name})"
    )
    typer.echo(rep.performance.as_text())
    if rep.benchmark_performance is not None:
        bp = rep.benchmark_performance
        typer.echo(
            f"\nBenchmark ({DEFAULT_BENCHMARK}) : Return {bp.total_return_pct:+.2f}% | "
            f"CAGR {bp.cagr_pct:+.2f}% | Sharpe {bp.sharpe:.2f} | MaxDD {bp.max_drawdown_pct:.2f}%"
        )
        typer.echo(
            f"Excess vs Bench    : Alpha CAGR {rep.alpha_cagr_pct:+.2f}% | "
            f"Excess Sharpe {rep.excess_sharpe:+.2f} | "
            f"DD Reduction {rep.max_dd_reduction_pct:+.2f}%"
        )
    typer.echo("")
    typer.echo(rep.walk_forward.as_text())
    typer.echo("")
    typer.echo(rep.monte_carlo.as_text())
    typer.echo("")
    typer.echo(rep.gate_decision.as_text())
    if rep.experiment_id:
        typer.echo(f"\nExperiment ID      : {rep.experiment_id}")


@app.command(name="portfolio-plan")
def portfolio_plan(
    strategy: str = typer.Option("vol_scaled_momentum", "--strategy", "-s"),
    profile: str = typer.Option("balanced", help="conservative, balanced, or aggressive"),
    universe: str = typer.Option("nifty50", help="Universe preset (nifty50, nifty75)"),
    capital: float | None = typer.Option(None, help="Target portfolio capital in INR"),
) -> None:
    """Compute today's causal, risk-checked NSE rebalance orders (read-only)."""
    from backend.engine.portfolio import Portfolio
    from backend.engine.rebalance_planner import PortfolioRebalancePlanner
    from backend.marketdata.yahoo import sanitize_split_anomalies
    from backtesting.portfolio_engine import _align_multi_asset_bars
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch
    from risk.limits import RiskLimits
    from risk.manager import RiskManager
    from strategies.portfolio import (
        DEFAULT_BENCHMARK,
        DEFAULT_SAFE_HAVEN,
        PortfolioContext,
        create_portfolio_strategy,
    )

    profile = _normalize_profile(profile)
    settings = get_settings()
    init_cap = float(capital or max(100_000.0, settings.initial_capital))
    by_sym, bench_c, haven_c = _load_portfolio_data(
        universe=universe,
        years=2,
        safe_haven=DEFAULT_SAFE_HAVEN,
        benchmark=DEFAULT_BENCHMARK,
    )
    strat = create_portfolio_strategy(strategy, profile=profile)
    timestamps, eq_syms, opens, highs, lows, closes, volumes, b_closes, h_closes, _ = (
        _align_multi_asset_bars(
            by_sym,
            benchmark_candles=bench_c,
            safe_haven_symbol=DEFAULT_SAFE_HAVEN,
            safe_haven_candles=haven_c,
            sanitize_splits=True,
        )
    )
    _ = sanitize_split_anomalies  # imported for consistency with alignment sanitization
    if not timestamps:
        typer.echo("Failed to align multi-asset daily candles.")
        raise typer.Exit(code=1)

    marks = {s: closes[s][-1] for s in closes}
    port = Portfolio.new(init_cap)
    ctx = PortfolioContext(
        bar_index=len(timestamps) - 1,
        eval_bar_index=0,
        timestamp=timestamps[-1],
        equity=init_cap,
        cash=init_cap,
        positions={},
        closes=closes,
        opens=opens,
        highs=highs,
        lows=lows,
        volumes=volumes,
        universe_symbols=eq_syms,
        benchmark_closes=b_closes,
        safe_haven_symbol=DEFAULT_SAFE_HAVEN if h_closes else None,
        safe_haven_closes=h_closes,
    )
    decision = strat.decide(ctx)
    ks = KillSwitch(DEFAULT_KILL_SWITCH_PATH)
    rm = RiskManager(
        starting_equity=init_cap,
        limits=RiskLimits(
            max_position_exposure_pct=max(settings.risk.max_position_exposure_pct, 30.0),
            max_capital_allocation_pct=98.0,
        ),
        kill_switch=ks,
    )
    plan = PortfolioRebalancePlanner(safe_haven_symbol=DEFAULT_SAFE_HAVEN).build_plan(
        decision, port, marks, risk_manager=rm, kill_switch=ks, now=timestamps[-1]
    )
    typer.echo(plan.as_text())


@app.command(name="portfolio-live")
def portfolio_live(
    strategy: str = typer.Option(
        "regime_adaptive_portfolio",
        "--strategy",
        "-s",
        help=(
            "Portfolio strategy: regime_adaptive_portfolio, vol_scaled_momentum, portfolio_breakout"
        ),
    ),
    profile: str = typer.Option("balanced", help="conservative, balanced, or aggressive"),
    universe: str = typer.Option("nifty50", help="Universe preset (nifty50, nifty75)"),
    capital: float | None = typer.Option(None, help="Starting capital in INR"),
    poll_seconds: float = typer.Option(60.0, help="Live MTM polling interval in seconds"),
    duration: float | None = typer.Option(
        None, help="Optional monitor duration in seconds (runs until 15:30 IST if omitted)"
    ),
    until_close: bool = typer.Option(
        True,
        "--until-close/--no-until-close",
        help="Stop monitoring cleanly after 15:30 IST while holding CNC positions",
    ),
    rebalance: bool = typer.Option(
        True,
        "--rebalance/--no-rebalance",
        help="Submit risk-checked CNC rebalance orders before live monitoring",
    ),
    reset: bool = typer.Option(
        False,
        help="Clear ONLY .state/portfolio_state.json and portfolio_order_journal.json",
    ),
) -> None:
    """Execute CNC portfolio rebalance in Upstox Sandbox and monitor live intraday MTM."""
    from datetime import UTC
    from pathlib import Path

    from backend.engine.portfolio import Portfolio
    from backend.engine.portfolio_runner import (
        DEFAULT_PORTFOLIO_JOURNAL_PATH,
        DEFAULT_PORTFOLIO_META_PATH,
        DEFAULT_PORTFOLIO_STATE_PATH,
        PortfolioMetadataStore,
        compute_effective_eval_bar_index,
        execute_rebalance_plan,
        fetch_validated_live_quotes,
        monitor_portfolio_session,
    )
    from backend.engine.rebalance_planner import PortfolioRebalancePlanner
    from backend.engine.reconciler import PositionReconciler
    from backend.engine.state_store import StateStore
    from backtesting.costs import CostModel
    from backtesting.portfolio_engine import _align_multi_asset_bars
    from backtesting.session import IST
    from broker.upstox.client import UpstoxClient
    from database.store import SQLiteKnowledgeStore
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch
    from risk.limits import RiskLimits
    from risk.manager import RiskManager
    from strategies.portfolio import (
        DEFAULT_BENCHMARK,
        DEFAULT_SAFE_HAVEN,
        NSE_SYMBOL_TO_SECTOR,
        PortfolioContext,
        PortfolioPosition,
        create_portfolio_strategy,
        get_universe_metadata,
    )
    from strategies.portfolio.base import classify_macro_allocation

    profile = _normalize_profile(profile)
    settings = get_settings()
    configure_logging(settings.log_level)
    init_cap = float(capital or max(100_000.0, settings.initial_capital))

    if settings.upstox.sandbox:
        if not settings.upstox.sandbox_access_token.strip():
            typer.echo("UPSTOX_SANDBOX_ACCESS_TOKEN is not set. Add a valid sandbox token in .env.")
            raise typer.Exit(code=1)
    else:
        from risk.readiness import LiveApprovalManager

        approved, reason = LiveApprovalManager().verify_live_deployment(
            strategy_name=strategy,
            capital_inr=init_cap,
        )
        if not approved:
            typer.echo(f"LIVE CAPITAL BLOCKED: {reason}")
            raise typer.Exit(code=1)
        typer.echo(f"Live-capital human approval verified: {reason}")

    meta_store = PortfolioMetadataStore(DEFAULT_PORTFOLIO_META_PATH)
    if reset:
        StateStore(DEFAULT_PORTFOLIO_STATE_PATH).clear()
        DEFAULT_PORTFOLIO_JOURNAL_PATH.unlink(missing_ok=True)
        meta_store.clear()
        typer.echo(
            "Cleared portfolio state, metadata & order journal; starting fresh CNC portfolio."
        )

    store = StateStore(DEFAULT_PORTFOLIO_STATE_PATH)
    loaded = store.load()
    portfolio = loaded if loaded is not None else Portfolio.new(init_cap)
    restored_meta = meta_store.load()
    if loaded is not None:
        typer.echo(
            f"Restored CNC portfolio: cash=Rs {portfolio.cash:,.2f}, "
            f"open_positions={len(portfolio.positions)}, realized=Rs {portfolio.realized_pnl:+,.2f}"
        )

    u_meta = get_universe_metadata(universe)
    typer.echo(
        f"Loading 2y daily history for {universe} "
        f"({u_meta.actual_count}/{u_meta.nominal_index_count}) + live quotes "
        f"(strategy={strategy}, profile={profile}, sandbox={settings.upstox.sandbox})..."
    )
    by_sym, bench_c, haven_c = _load_portfolio_data(
        universe=universe,
        years=2,
        safe_haven=DEFAULT_SAFE_HAVEN,
        benchmark=DEFAULT_BENCHMARK,
    )
    timestamps, eq_syms, opens, highs, lows, closes, volumes, b_closes, h_closes, _ = (
        _align_multi_asset_bars(
            by_sym,
            benchmark_candles=bench_c,
            safe_haven_symbol=DEFAULT_SAFE_HAVEN,
            safe_haven_candles=haven_c,
            sanitize_splits=True,
        )
    )
    if not timestamps:
        typer.echo("Failed to align multi-asset daily candles.")
        raise typer.Exit(code=1)

    now_utc = datetime.now(UTC)
    today_ist = now_utc.astimezone(IST).date()
    max_quote_age = (
        float(settings.risk.max_data_age_seconds)
        if settings.risk.max_data_age_seconds > 0
        else 60.0
    )
    broker = UpstoxClient(settings.upstox)
    try:
        quote_batch = fetch_validated_live_quotes(
            list(closes),
            broker=broker,
            max_age_seconds=max_quote_age,
            enforce_freshness=True,
            allow_stale_fallback=False,
            now=now_utc,
        )
        marks = dict(quote_batch.valid_marks)
        typer.echo(
            f"Live quotes fetched via {quote_batch.source}: "
            f"fresh={len(marks)}, rejected={len(quote_batch.rejected)}."
        )
        if quote_batch.rejected:
            sample_rej = ", ".join(f"{k}({v})" for k, v in sorted(quote_batch.rejected.items())[:5])
            typer.echo(f"Rejected stale/invalid quotes: {sample_rej}")

        strat = create_portfolio_strategy(strategy, profile=profile)
        rebal_cadence = int(getattr(strat, "rebalance_days", 21))
        eval_bar_idx = compute_effective_eval_bar_index(restored_meta, today_ist, rebal_cadence)
        last_rebal = restored_meta.last_rebalance_date if restored_meta else "never"
        typer.echo(
            f"Rebalance schedule check: eval_bar_index={eval_bar_idx} "
            f"(cadence={rebal_cadence}d, last_rebalance={last_rebal})"
        )

        # For portfolio equity readout, mark open positions at live valid quotes or entry price.
        display_marks = {**{s: p.entry_price for s, p in portfolio.positions.items()}, **marks}
        pos_view = {
            sym: PortfolioPosition(
                symbol=sym,
                quantity=p.quantity,
                avg_entry_price=p.entry_price,
                entry_cost=p.entry_cost,
                entry_bar_index=0,
            )
            for sym, p in portfolio.positions.items()
        }
        ctx = PortfolioContext(
            bar_index=len(timestamps) - 1,
            eval_bar_index=eval_bar_idx,
            timestamp=now_utc,
            equity=portfolio.equity(display_marks),
            cash=portfolio.cash,
            positions=pos_view,
            closes=closes,
            opens=opens,
            highs=highs,
            lows=lows,
            volumes=volumes,
            universe_symbols=eq_syms,
            benchmark_closes=b_closes,
            safe_haven_symbol=DEFAULT_SAFE_HAVEN if h_closes else None,
            safe_haven_closes=h_closes,
        )
        decision = strat.decide(ctx)
        ks = KillSwitch(DEFAULT_KILL_SWITCH_PATH)
        cur_eq = portfolio.equity(display_marks)
        rm = RiskManager(
            starting_equity=portfolio.starting_cash,
            limits=RiskLimits(
                max_daily_loss_pct=3.0,
                max_drawdown_pct=10.0,
                max_open_positions=15,
                max_position_exposure_pct=settings.risk.max_position_exposure_pct,
                max_sector_exposure_pct=settings.risk.max_sector_exposure_pct,
                max_capital_allocation_pct=settings.risk.max_capital_allocation_pct,
                max_order_quantity=settings.risk.max_order_quantity,
                min_candle_volume=settings.risk.min_candle_volume,
                min_avg_turnover=settings.risk.min_avg_turnover,
                max_data_age_seconds=max_quote_age,
                max_risk_per_trade_amount=settings.risk.max_risk_per_trade_amount,
            ),
            kill_switch=ks,
            sector_map=NSE_SYMBOL_TO_SECTOR,
        )
        rm.state.equity = cur_eq
        rm.state.open_positions = len(portfolio.positions)
        if restored_meta is not None:
            rm.state.peak_equity = max(rm.state.peak_equity, restored_meta.peak_equity, cur_eq)

        cost_model = CostModel.upstox_delivery()
        decision_store = SQLiteKnowledgeStore()
        plan = PortfolioRebalancePlanner(
            cost_model=cost_model,
            safe_haven_symbol=DEFAULT_SAFE_HAVEN,
            sector_map=NSE_SYMBOL_TO_SECTOR,
        ).build_plan(
            decision,
            portfolio,
            marks,
            risk_manager=rm,
            kill_switch=ks,
            quote_timestamps=quote_batch.quote_timestamps,
            volumes=quote_batch.volumes,
            strategy_name=strategy,
            now=now_utc,
        )
        typer.echo(plan.as_text())

        reconciler = PositionReconciler(kill_switch=ks, halt_on_drift=True)
        if rebalance and plan.orders:
            summary = execute_rebalance_plan(
                plan,
                broker=broker,
                portfolio=portfolio,
                marks=marks,
                state_path=DEFAULT_PORTFOLIO_STATE_PATH,
                journal_path=DEFAULT_PORTFOLIO_JOURNAL_PATH,
                cost_model=cost_model,
                slippage_pct=settings.execution.slippage_pct,
                allow_simulated_fills=settings.upstox.sandbox,
                risk_manager=rm,
                kill_switch=ks,
                reconciler=reconciler,
                meta_store=meta_store,
                decision_store=decision_store,
                quote_timestamps=quote_batch.quote_timestamps,
                volumes=quote_batch.volumes,
                rebalance_days=rebal_cadence,
                now=now_utc,
            )
            typer.echo(
                f"\nSandbox Execution: submitted={summary.submitted}, filled={summary.filled}, "
                f"failed={summary.failed}, fees=Rs {summary.total_estimated_charges:,.2f}, "
                f"cash=Rs {summary.ending_cash:,.2f}, equity=Rs {summary.ending_equity:,.2f}, "
                f"reconciled={summary.reconciliation_clean}"
            )
            for ord_res in summary.orders:
                typer.echo(
                    f"  {ord_res.side.value:<4} {ord_res.symbol:<14} "
                    f"qty={ord_res.filled_quantity}/{ord_res.requested_quantity} "
                    f"@ Rs {ord_res.fill_price:,.2f} | status={ord_res.status.value} "
                    f"| src={ord_res.fill_source.value} | broker_id={ord_res.broker_order_id} "
                    f"| fee=Rs {ord_res.estimated_charges:.2f}"
                    + (f" | err={ord_res.error}" if ord_res.error else "")
                )
        elif plan.decisions:
            for dec in plan.decisions:
                decision_store.record_trade_decision(dec)

        if duration is None or duration > 0:

            def _check_live_crash() -> bool:
                b_batch = fetch_validated_live_quotes(
                    [DEFAULT_BENCHMARK],
                    broker=None,
                    max_age_seconds=max_quote_age,
                    enforce_freshness=True,
                    allow_stale_fallback=False,
                )
                live_bench = b_batch.valid_marks.get(DEFAULT_BENCHMARK)
                if live_bench is None or not b_closes:
                    return False
                return classify_macro_allocation(
                    bench_closes=[*b_closes, live_bench],
                    safe_haven_closes=h_closes,
                ).is_bear

            typer.echo("\nStarting live intraday CNC protective mark-to-market monitor...")
            try:
                mtm = monitor_portfolio_session(
                    portfolio=portfolio,
                    broker=broker,
                    strategy_name=strategy,
                    profile=profile,
                    regime=decision.regime,
                    initial_marks=display_marks,
                    poll_seconds=poll_seconds,
                    duration_seconds=duration,
                    until_close=until_close,
                    reports_dir=Path(settings.execution.reports_dir),
                    emit=typer.echo,
                    kill_switch=ks,
                    risk_manager=rm,
                    reconciler=reconciler,
                    state_path=DEFAULT_PORTFOLIO_STATE_PATH,
                    journal_path=DEFAULT_PORTFOLIO_JOURNAL_PATH,
                    meta_store=meta_store,
                    decision_store=decision_store,
                    max_drawdown_exit_pct=10.0,
                    crash_check_fn=_check_live_crash,
                    allow_simulated_fills=settings.upstox.sandbox,
                    slippage_pct=settings.execution.slippage_pct,
                    max_quote_age_seconds=max_quote_age,
                )
            except KeyboardInterrupt:
                typer.echo("\nInterrupted; CNC portfolio state preserved.")
                raise typer.Exit(code=0) from None
            typer.echo(
                f"\nMonitor done: ticks={mtm['ticks']}, equity=Rs {mtm['equity']:,.2f}, "
                f"net_pnl=Rs {mtm['net_pnl']:+,.2f}, exits={mtm['exits_triggered']}, "
                f"reconciled={mtm['reconciliation_clean']}, report={mtm['report_path']}"
            )
    finally:
        broker.close()


@app.command(name="dashboard")
def dashboard(
    host: str = typer.Option("127.0.0.1", help="Bind host for the read-only live dashboard"),
    port: int = typer.Option(8050, help="Bind port for the read-only live dashboard"),
    state_path: str | None = typer.Option(
        None, help="Path to portfolio state JSON (default .state/portfolio_state.json)"
    ),
    journal_path: str | None = typer.Option(
        None, help="Path to order journal JSON (default .state/portfolio_order_journal.json)"
    ),
    reports_dir: str | None = typer.Option(
        None, help="Path to live MTM snapshot reports directory (default .reports)"
    ),
    logs_dir: str | None = typer.Option(None, help="Path to runner logs directory (default logs)"),
    knowledge_db: str | None = typer.Option(
        None, help="Path to SQLite intelligence knowledge DB (default .memory/decisions.db)"
    ),
) -> None:
    """Serve the read-only real-time CNC portfolio & live candlestick chart dashboard."""
    from pathlib import Path

    from backend.dashboard import DashboardConfig, create_dashboard_server
    from backend.engine.portfolio_runner import (
        DEFAULT_PORTFOLIO_JOURNAL_PATH,
        DEFAULT_PORTFOLIO_STATE_PATH,
    )
    from database.store import DEFAULT_KNOWLEDGE_DB_PATH

    settings = get_settings()
    cfg = DashboardConfig(
        host=host,
        port=port,
        state_path=Path(state_path) if state_path else DEFAULT_PORTFOLIO_STATE_PATH,
        journal_path=Path(journal_path) if journal_path else DEFAULT_PORTFOLIO_JOURNAL_PATH,
        reports_dir=Path(reports_dir) if reports_dir else Path(settings.execution.reports_dir),
        logs_dir=Path(logs_dir) if logs_dir else Path("logs"),
        knowledge_db_path=Path(knowledge_db) if knowledge_db else DEFAULT_KNOWLEDGE_DB_PATH,
        slippage_pct=settings.execution.slippage_pct,
    )
    server = create_dashboard_server(cfg)
    actual_port = server.server_address[1]
    typer.echo(f"Upshot Trade Live Dashboard running at http://{host}:{actual_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        typer.echo("\nDashboard stopped.")
    finally:
        server.server_close()


@app.command(name="intelligence-run")
def intelligence_run(
    universe: str = typer.Option("nifty50", help="Universe preset (nifty50, nifty75)"),
    poll_seconds: float = typer.Option(60.0, help="Loop A market observation cadence (seconds)"),
    duration: float | None = typer.Option(
        60.0, help="Run duration in seconds (default 60s; <=0 runs until Ctrl+C)"
    ),
    knowledge_db: str | None = typer.Option(
        None, help="SQLite WAL knowledge DB path (default .memory/decisions.db)"
    ),
) -> None:
    """Run continuous Loops A & B (DataHub + Market Intelligence Agent) — read-only, no orders."""
    import asyncio
    from pathlib import Path

    from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
    from backend.marketdata.hub import LiveMarketDataHub
    from backend.runtime import (
        AsyncEventBus,
        DataAcquisitionLoop,
        EventType,
        IntelligenceRuntime,
    )
    from broker.upstox.client import UpstoxClient
    from database.store import DEFAULT_KNOWLEDGE_DB_PATH, SQLiteKnowledgeStore
    from strategies.portfolio.base import (
        DEFAULT_BENCHMARK,
        DEFAULT_SAFE_HAVEN,
        NIFTY50_UNIVERSE,
        NIFTY75_UNIVERSE,
    )

    settings = get_settings()
    configure_logging(settings.log_level)
    store = SQLiteKnowledgeStore(Path(knowledge_db) if knowledge_db else DEFAULT_KNOWLEDGE_DB_PATH)
    bus = AsyncEventBus(store=store)
    broker = UpstoxClient(settings.upstox)
    hub = LiveMarketDataHub(broker=broker)
    u_syms = list(NIFTY75_UNIVERSE if universe.strip().lower() == "nifty75" else NIFTY50_UNIVERSE)

    loop_a = DataAcquisitionLoop(
        hub=hub,
        bus=bus,
        universe_symbols=u_syms,
        store=store,
        benchmark_symbol=DEFAULT_BENCHMARK,
        safe_haven_symbol=DEFAULT_SAFE_HAVEN,
        poll_interval_seconds=poll_seconds,
        max_quote_age_seconds=max(60.0, settings.risk.max_data_age_seconds),
        enforce_freshness=False,  # Allow non-market-hours telemetry safely (zero orders placed)
    )
    loop_b = ContinuousMarketIntelligenceAgent(bus=bus, store=store)
    loop_b.register_subscriptions()

    def _on_intel(evt: object) -> None:
        from agents.contracts import EventEnvelope

        if isinstance(evt, EventEnvelope):
            typer.echo(
                f"[EVENT {evt.event_type}] prio={evt.priority} src={evt.source_agent} "
                f"payload={evt.payload}"
            )

    bus.subscribe(EventType.MARKET_OBSERVATION_UPDATED, _on_intel)
    bus.subscribe(EventType.MARKET_REGIME_CHANGED, _on_intel)
    bus.subscribe(EventType.VOLATILITY_EXPANSION_DETECTED, _on_intel)
    bus.subscribe(EventType.SECTOR_ROTATION_DETECTED, _on_intel)

    runtime = IntelligenceRuntime(bus=bus, store=store)
    runtime.register_loop("data_acquisition", lambda: loop_a.run())

    async def _serve() -> None:
        await runtime.start(recover_events=True)
        try:
            if duration is not None and duration > 0:
                await asyncio.sleep(duration)
            else:
                while True:
                    await asyncio.sleep(1.0)
        finally:
            await runtime.stop()

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        typer.echo("\nIntelligence runtime stopped.")
    finally:
        broker.close()


@app.command(name="shadow-run")
def shadow_run(
    universe: str = typer.Option("nifty50", help="Universe preset (nifty50, nifty75)"),
    poll_seconds: float = typer.Option(60.0, help="Loop A market observation cadence (seconds)"),
    duration: float | None = typer.Option(
        60.0, help="Run duration in seconds (default 60s; <=0 runs until Ctrl+C)"
    ),
    capital: float = typer.Option(100_000.0, help="Shadow evaluation notional capital (INR)"),
    max_candidates: int = typer.Option(6, help="Max accepted candidates per Loop C scan"),
    knowledge_db: str | None = typer.Option(
        None, help="SQLite WAL knowledge DB path (default .memory/decisions.db)"
    ),
) -> None:
    """Run Phase 3 Loops A–D + Stock Research + Shadow Evaluator (ZERO orders submitted)."""
    import asyncio
    from pathlib import Path

    from agents.continuous_market_intel import ContinuousMarketIntelligenceAgent
    from agents.contracts import EventEnvelope
    from agents.opportunity_discovery import OpportunityDiscoveryAgent
    from agents.shadow_evaluator import ShadowOutcomeEvaluator
    from agents.stock_research import StockResearchAgent
    from agents.strategy_intelligence import StrategyIntelligenceAgent
    from backend.marketdata.hub import LiveMarketDataHub
    from backend.runtime import (
        AsyncEventBus,
        DataAcquisitionLoop,
        EventType,
        IntelligenceRuntime,
    )
    from broker.upstox.client import UpstoxClient
    from database.store import DEFAULT_KNOWLEDGE_DB_PATH, SQLiteKnowledgeStore
    from strategies.portfolio.base import (
        DEFAULT_BENCHMARK,
        DEFAULT_SAFE_HAVEN,
        NIFTY50_UNIVERSE,
        NIFTY75_UNIVERSE,
    )

    settings = get_settings()
    configure_logging(settings.log_level)
    store = SQLiteKnowledgeStore(Path(knowledge_db) if knowledge_db else DEFAULT_KNOWLEDGE_DB_PATH)
    bus = AsyncEventBus(store=store)
    broker = UpstoxClient(settings.upstox)
    hub = LiveMarketDataHub(broker=broker)
    u_syms = list(NIFTY75_UNIVERSE if universe.strip().lower() == "nifty75" else NIFTY50_UNIVERSE)

    loop_a = DataAcquisitionLoop(
        hub=hub,
        bus=bus,
        universe_symbols=u_syms,
        store=store,
        benchmark_symbol=DEFAULT_BENCHMARK,
        safe_haven_symbol=DEFAULT_SAFE_HAVEN,
        poll_interval_seconds=poll_seconds,
        max_quote_age_seconds=max(60.0, settings.risk.max_data_age_seconds),
        enforce_freshness=False,  # Safe non-trading telemetry outside market hours
    )
    loop_b = ContinuousMarketIntelligenceAgent(bus=bus, store=store)
    loop_c = OpportunityDiscoveryAgent(
        bus=bus, store=store, max_candidates_per_cycle=max_candidates
    )
    research = StockResearchAgent(bus=bus, store=store)
    loop_d = StrategyIntelligenceAgent(bus=bus, store=store, capital_inr=capital)
    shadow = ShadowOutcomeEvaluator(bus=bus, store=store)

    loop_b.register_subscriptions()
    loop_c.register_subscriptions()
    research.register_subscriptions()
    loop_d.register_subscriptions()
    shadow.register_subscriptions()

    def _on_shadow_evt(evt: object) -> None:
        if isinstance(evt, EventEnvelope):
            typer.echo(
                f"[{evt.event_type}] inst={evt.instrument} prio={evt.priority} "
                f"src={evt.source_agent} payload={evt.payload}"
            )

    for ev_t in (
        EventType.MARKET_OBSERVATION_UPDATED,
        EventType.OPPORTUNITY_CANDIDATE_DISCOVERED,
        EventType.OPPORTUNITY_INVALIDATED,
        EventType.STOCK_RESEARCH_COMPLETED,
        EventType.STRATEGY_CHALLENGE_RAISED,
        EventType.STRATEGY_HYPOTHESIS_WITHDRAWN,
        EventType.TRADE_DECISION_PROPOSED,
        EventType.REASSESSMENT_TRIGGERED,
    ):
        bus.subscribe(ev_t, _on_shadow_evt)

    runtime = IntelligenceRuntime(bus=bus, store=store)
    runtime.register_loop("data_acquisition", lambda: loop_a.run())

    async def _serve() -> None:
        await runtime.start(recover_events=True)
        try:
            if duration is not None and duration > 0:
                await asyncio.sleep(duration)
            else:
                while True:
                    await asyncio.sleep(1.0)
        finally:
            await runtime.stop()

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        typer.echo("\nShadow intelligence runtime stopped.")
    finally:
        broker.close()


kill_switch_app = typer.Typer(
    help="Inspect, engage, or reset the independent emergency trading kill switch."
)
app.add_typer(kill_switch_app, name="kill-switch")


@kill_switch_app.command(name="status")
def kill_switch_status() -> None:
    """Show the current kill-switch state."""
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch

    ks = KillSwitch(DEFAULT_KILL_SWITCH_PATH)
    st = ks.status()
    state_label = "ENGAGED" if st.engaged else "DISENGAGED"
    typer.echo(f"Kill switch: {state_label}")
    if st.reason:
        typer.echo(f"Reason     : {st.reason}")
    if st.triggered_by:
        typer.echo(f"Actor      : {st.triggered_by}")
    if st.triggered_at is not None:
        typer.echo(f"Timestamp  : {st.triggered_at.isoformat()}")
    typer.echo(f"Flatten    : {st.flatten_positions}")


@kill_switch_app.command(name="engage")
def kill_switch_engage(
    reason: str = typer.Option(..., "--reason", help="Audit reason for halting entries"),
    flatten: bool = typer.Option(
        False, "--flatten/--no-flatten", help="Request flattening open positions on next tick"
    ),
) -> None:
    """Engage the emergency kill switch immediately (persists to .state/kill_switch.json)."""
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch

    ks = KillSwitch(DEFAULT_KILL_SWITCH_PATH)
    st = ks.engage(reason, triggered_by="cli_operator", flatten_positions=flatten)
    typer.echo(f"Kill switch ENGAGED (reason='{st.reason}', flatten={st.flatten_positions}).")


@kill_switch_app.command(name="reset")
def kill_switch_reset(
    reason: str = typer.Option("operator_cleared", "--reason", help="Audit reason for clearing"),
) -> None:
    """Reset the emergency kill switch after review."""
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch

    ks = KillSwitch(DEFAULT_KILL_SWITCH_PATH)
    st = ks.disengage(authorized_by="cli_operator", reason=reason)
    typer.echo(f"Kill switch DISENGAGED (reason='{st.reason}').")


@app.command()
def reconcile(
    broker_check: bool = typer.Option(
        False,
        "--broker/--ledger-only",
        help="Also compare against live broker positions/orders (not available on Upstox sandbox)",
    ),
) -> None:
    """Reconcile saved portfolio state against the order journal and/or broker API."""
    from backend.engine.order_manager import (
        DEFAULT_ORDER_JOURNAL_PATH,
        OrderManager,
        OrderManagerConfig,
    )
    from backend.engine.portfolio import Portfolio
    from backend.engine.reconciler import PositionReconciler
    from backend.engine.state_store import StateStore
    from broker.upstox.client import UpstoxClient

    settings = get_settings()
    portfolio = StateStore().load()
    if portfolio is None:
        portfolio = Portfolio.new(settings.initial_capital)
        typer.echo("No saved engine state found; checking empty portfolio against initial capital.")

    reconciler = PositionReconciler()
    client = UpstoxClient(settings.upstox)
    try:
        om = OrderManager(
            client,
            config=OrderManagerConfig(journal_path=DEFAULT_ORDER_JOURNAL_PATH),
        )
        if broker_check:
            report = reconciler.reconcile_with_broker(portfolio, client, order_manager=om)
        else:
            report = reconciler.reconcile_with_order_ledger(portfolio, om)
    finally:
        client.close()

    typer.echo(report.as_text())
    if not report.is_clean:
        raise typer.Exit(code=1)


agents_app = typer.Typer(
    help="Run and inspect the Phase 4 autonomous multi-agent research & adaptation platform."
)
app.add_typer(agents_app, name="agents")


@agents_app.command(name="run-cycle")
def agents_run_cycle(
    strategy: str = typer.Option(..., "--strategy", help="Base strategy name to evaluate/adapt"),
    symbols: str = typer.Option(
        "RELIANCE.NS,TCS.NS,HDFCBANK.NS,INFY.NS",
        help="Comma-separated Yahoo Finance symbols",
    ),
    interval: str = typer.Option("15m", help="Candle interval: 5m, 15m, 1d"),
    days: int = typer.Option(30, help="Lookback calendar days"),
    profile: str = typer.Option("balanced", help="Strategy/risk profile"),
    max_candidates: int = typer.Option(2, help="Maximum EXPERIMENTAL repair candidates per cycle"),
) -> None:
    """Run one 11-step autonomous observation -> repair -> OOS validation cycle."""
    from datetime import UTC, timedelta

    from agents.orchestrator import OrchestratorAgent
    from backend.marketdata.models import Candle, Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider

    settings = get_settings()
    profile = _normalize_profile(profile)
    interval_enum = Interval(interval)
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    sym_list = [s.strip() for s in symbols.split(",") if s.strip()]
    provider = YahooHistoricalProvider()
    by_sym: dict[str, list[Candle]] = {}
    for sym in sym_list:
        candles = provider.get_candles(sym, interval_enum, start, end)
        if candles:
            by_sym[sym] = candles
    if not by_sym:
        typer.echo("No candle data fetched.")
        raise typer.Exit(code=1)

    orch = OrchestratorAgent()
    rep = orch.run_adaptation_cycle(
        by_sym,
        strategy_name=strategy,
        profile=profile,
        interval=interval_enum,
        initial_capital=settings.initial_capital,
        atr_period=_ATR_PERIOD_BY_PROFILE[profile],
        max_candidates=max_candidates,
    )
    typer.echo(rep.as_text())


@agents_app.command(name="run-portfolio-cycle")
def agents_run_portfolio_cycle(
    strategy: str = typer.Option(
        "vol_scaled_momentum",
        "--strategy",
        help=(
            "Portfolio strategy: vol_scaled_momentum, portfolio_breakout, regime_adaptive_portfolio"
        ),
    ),
    universe: str = typer.Option("nifty50", help="Universe preset (nifty50, nifty75)"),
    years: int = typer.Option(10, help="Lookback history in years"),
    profile: str = typer.Option("balanced", help="Strategy profile"),
    max_candidates: int = typer.Option(2, help="Maximum EXPERIMENTAL repair candidates per cycle"),
) -> None:
    """Run the 11-step autonomous agent adaptation cycle on a portfolio strategy."""
    from agents.orchestrator import OrchestratorAgent
    from strategies.portfolio import DEFAULT_BENCHMARK, DEFAULT_SAFE_HAVEN

    settings = get_settings()
    profile = _normalize_profile(profile)
    init_cap = max(100_000.0, settings.initial_capital)
    by_sym, bench_c, haven_c = _load_portfolio_data(
        universe=universe,
        years=years,
        safe_haven=DEFAULT_SAFE_HAVEN,
        benchmark=DEFAULT_BENCHMARK,
    )
    orch = OrchestratorAgent()
    rep = orch.run_portfolio_adaptation_cycle(
        by_sym,
        strategy_name=strategy,
        profile=profile,
        initial_capital=init_cap,
        benchmark_candles=bench_c,
        safe_haven_symbol=DEFAULT_SAFE_HAVEN,
        safe_haven_candles=haven_c,
        max_candidates=max_candidates,
    )
    typer.echo(rep.as_text())


@agents_app.command(name="memory")
def agents_memory(
    limit: int = typer.Option(20, help="Number of recent agent decisions to display"),
    strategy: str | None = typer.Option(None, help="Filter hypotheses by strategy name"),
) -> None:
    """Inspect persistent agent decisions and hypothesis history."""
    from agents.memory import MemoryAgent

    mem = MemoryAgent()
    decisions = mem.recent_decisions(limit=limit)
    failed = mem.get_failed_hypotheses(strategy_name=strategy)
    validated = mem.get_validated_improvements(strategy_name=strategy)

    typer.echo(
        f"MemoryAgent: decisions={len(decisions)} validated_hypotheses={len(validated)} "
        f"rejected_hypotheses={len(failed)}"
    )
    for d in decisions:
        typer.echo(
            f"  {d.timestamp.isoformat()[:19]} | {d.agent_role.value:<19} | "
            f"{d.outcome:<14} | {d.summary}"
        )


@agents_app.command(name="registry")
def agents_registry(
    strategy: str | None = typer.Option(None, help="Filter versions by strategy name"),
) -> None:
    """List versioned strategies and governance lifecycle states."""
    from agents.promotion import PromotionRegistry

    reg = PromotionRegistry()
    for rec in reg.list_versions(strategy_name=strategy):
        typer.echo(
            f"{rec.strategy_name:<28} v{rec.version:<12} | {rec.status.value:<13} | "
            f"base=v{rec.base_version}"
        )


@agents_app.command(name="rollback")
def agents_rollback(
    strategy: str = typer.Option(..., "--strategy", help="Strategy name"),
    version: str = typer.Option(..., "--version", help="Target version to restore"),
    reason: str = typer.Option(..., "--reason", help="Audit reason for rollback"),
) -> None:
    """Roll back an active strategy version to a previously validated version."""
    from agents.promotion import PromotionError, PromotionRegistry

    reg = PromotionRegistry()
    try:
        restored = reg.rollback(strategy, version, actor="cli_operator", reason=reason)
    except PromotionError as exc:
        typer.echo(f"Rollback failed: {exc}")
        raise typer.Exit(code=1) from None
    typer.echo(
        f"Rolled back {restored.strategy_name} to v{restored.version} "
        f"(status={restored.status.value})."
    )


readiness_app = typer.Typer(
    help="Phase 5: Evaluate real-capital readiness and manage human live approvals."
)
app.add_typer(readiness_app, name="readiness")


@readiness_app.command(name="evaluate")
def readiness_evaluate(
    strategy: str = typer.Option(
        "donchian_breakout", "--strategy", "-s", help="Strategy to evaluate for readiness"
    ),
    strategy_version: str | None = typer.Option(
        None, "--version", help="Specific strategy version (defaults to latest approved/registered)"
    ),
    capital: float | None = typer.Option(
        None,
        "--capital",
        help="Proposed pilot capital in INR (defaults to settings.initial_capital)",
    ),
    save_report: str | None = typer.Option(
        None, "--save-report", help="Optional Markdown file path to write the readiness report"
    ),
    json_out: bool = typer.Option(False, "--json", help="Print JSON instead of text summary"),
) -> None:
    """Evaluate all 8 real-capital readiness gates (never enables live mode automatically)."""
    import json as _json
    from pathlib import Path as _Path

    from risk.readiness import LiveApprovalManager, ReadinessEvaluator

    settings = get_settings()
    token = TokenStore().load()
    token_valid = token is not None and token.is_valid()
    evaluator = ReadinessEvaluator()
    approval_mgr = LiveApprovalManager()
    report = evaluator.evaluate(
        strategy_name=strategy,
        strategy_version=strategy_version,
        settings=settings,
        approval_manager=approval_mgr,
        token_valid=token_valid,
        proposed_capital_inr=capital,
    )
    if save_report:
        out_path = report.save_markdown(_Path(save_report))
        if not json_out:
            typer.echo(f"Saved readiness report to {out_path}")

    if json_out:
        typer.echo(_json.dumps(report.to_dict(), indent=2))
        return

    badge = "READY FOR HUMAN APPROVAL" if report.ready else "NOT READY (SANDBOX ONLY)"
    typer.echo(
        f"Readiness [{report.strategy_name} v{report.strategy_version}]: {badge} "
        f"| stage={report.current_stage.value} "
        f"({report.summary['passed_checks']}/{report.summary['total_checks']} passed)"
    )
    for item in report.checks:
        mark = "PASS" if item.passed else "FAIL"
        typer.echo(f"  [{mark}] {item.label}: {item.details}")
    for warn in report.warnings:
        typer.echo(f"  WARN: {warn}")


@readiness_app.command(name="status")
def readiness_status(
    strategy: str | None = typer.Option(
        None, "--strategy", "-s", help="Optional strategy filter for recorded approvals"
    ),
) -> None:
    """Show active and historical human live-capital approvals."""
    from risk.readiness import LiveApprovalManager

    mgr = LiveApprovalManager()
    records = mgr.list_approvals()
    if strategy:
        records = [r for r in records if r.strategy_name == strategy]
    settings = get_settings()
    mode = "SANDBOX" if settings.upstox.sandbox else "LIVE (UPSTOX_SANDBOX=false)"
    typer.echo(f"Broker mode: {mode}")
    if not records:
        typer.echo("Live approvals: none recorded (Sandbox/paper trading only).")
        return
    for rec in records:
        if rec.revoked:
            state = f"REVOKED by {rec.revoked_by}"
        elif rec.is_expired():
            state = "EXPIRED"
        else:
            state = "ACTIVE"
        typer.echo(
            f"  {rec.approval_id}: {rec.strategy_name} v{rec.strategy_version} | "
            f"{state} | by={rec.approved_by} | cap=Rs {rec.max_capital_inr:,.2f} | "
            f"expires={rec.expires_at}"
        )


@readiness_app.command(name="approve")
def readiness_approve(
    strategy: str = typer.Option(..., "--strategy", "-s", help="Strategy to approve for pilot"),
    approved_by: str = typer.Option(
        ..., "--approved-by", help="Human operator name/identifier granting explicit approval"
    ),
    max_capital: float = typer.Option(
        25_000.0, "--max-capital", help="Maximum pilot capital in INR"
    ),
    strategy_version: str | None = typer.Option(None, "--version", help="Strategy version"),
    valid_days: int = typer.Option(14, "--valid-days", help="Approval validity window in days"),
    notes: str = typer.Option("", "--notes", help="Approval rationale / sign-off notes"),
) -> None:
    """Record explicit human sign-off for limited live pilot ONLY if all 8 readiness gates pass."""
    from risk.readiness import ApprovalError, LiveApprovalManager, ReadinessEvaluator

    settings = get_settings()
    token = TokenStore().load()
    report = ReadinessEvaluator().evaluate(
        strategy_name=strategy,
        strategy_version=strategy_version,
        settings=settings,
        token_valid=token is not None and token.is_valid(),
        proposed_capital_inr=max_capital,
    )
    mgr = LiveApprovalManager()
    try:
        record = mgr.grant_approval(
            approved_by=approved_by,
            strategy_name=report.strategy_name,
            strategy_version=report.strategy_version,
            max_capital_inr=max_capital,
            readiness_report=report,
            valid_days=valid_days,
            notes=notes,
        )
    except ApprovalError as exc:
        typer.echo(f"LIVE APPROVAL DENIED: {exc}")
        raise typer.Exit(code=1) from exc

    typer.echo(
        f"LIVE APPROVAL GRANTED: {record.approval_id} for {record.strategy_name} "
        f"v{record.strategy_version} (cap=Rs {record.max_capital_inr:,.2f}, "
        f"by={record.approved_by}, expires={record.expires_at})."
    )


@readiness_app.command(name="revoke")
def readiness_revoke(
    approval_id: str | None = typer.Option(
        None, "--id", help="Specific approval ID to revoke (omit to revoke all active approvals)"
    ),
    revoked_by: str = typer.Option("cli_operator", "--by", help="Operator revoking approval"),
    reason: str = typer.Option("manual_revocation", "--reason", help="Audit reason"),
) -> None:
    """Revoke live-capital human approval immediately, reverting to Sandbox-only."""
    from risk.readiness import LiveApprovalManager

    changed = LiveApprovalManager().revoke_approval(
        approval_id=approval_id,
        revoked_by=revoked_by,
        reason=reason,
    )
    if not changed:
        typer.echo("No active live approvals matched for revocation.")
        return
    revoked_ids = ", ".join(r.approval_id for r in changed)
    typer.echo(f"Revoked {len(changed)} live approval(s): {revoked_ids}")


@app.command()
def live(
    symbol: list[str] = typer.Option(  # noqa: B008 - typer option default (idiomatic)
        None,
        "--symbol",
        "-s",
        help="Instrument token to trade, e.g. NSE_EQ|INE002A01018 (repeatable)",
    ),
    watchlist: str | None = typer.Option(
        None,
        "--watchlist",
        "-w",
        help="Named watchlist to trade (see `upshot watchlists`); combines with --symbol",
    ),
    strategy: str = typer.Option("opening_range_breakout", help="Strategy name"),
    profile: str = typer.Option(
        "aggressive",
        help="Strategy/risk profile: conservative, balanced, aggressive",
    ),
    interval: str = typer.Option("1m", help="Candle interval: 1m, 5m, 15m"),
    poll_seconds: float = typer.Option(3.0, help="Quote polling interval in seconds"),
    risk_per_trade_pct: float | None = typer.Option(
        None,
        help="Override profile risk per trade as percent of equity",
    ),
    atr_multiple: float | None = typer.Option(
        None,
        help="Override ATR stop multiple; lower is more aggressive",
    ),
    atr_period: int | None = typer.Option(
        None,
        help="Override ATR warmup period; lower starts risk sizing sooner",
    ),
    max_daily_loss_pct: float | None = typer.Option(
        None,
        help="Override max realized daily loss percent before halting entries",
    ),
    max_open_positions: int | None = typer.Option(
        None,
        help="Override maximum simultaneous open positions",
    ),
    max_consecutive_losses: int | None = typer.Option(
        None,
        help="Override loss streak limit before halting entries",
    ),
    max_position_exposure_pct: float | None = typer.Option(
        None,
        help="Maximum single-position exposure as % of equity (default 25%)",
    ),
    max_sector_exposure_pct: float | None = typer.Option(
        None,
        help="Maximum single-sector exposure as % of equity (default 40%)",
    ),
    max_capital_allocation_pct: float | None = typer.Option(
        None,
        help="Maximum total invested capital as % of equity (default 80%)",
    ),
    max_order_quantity: int | None = typer.Option(
        None,
        help="Hard cap on shares per single order (0 disables)",
    ),
    max_data_age_seconds: float | None = typer.Option(
        None,
        help="Reject entries when last tick is older than N seconds (0 disables)",
    ),
    slippage_pct: float | None = typer.Option(
        None,
        help="Simulated slippage fraction in sandbox when broker returns 0 fill price",
    ),
    zero_costs: bool = typer.Option(
        False,
        "--zero-costs",
        help="Disable transaction cost charges (CostModel) during live paper session",
    ),
    trailing_stop: bool | None = typer.Option(
        None,
        "--trailing-stop/--no-trailing-stop",
        help="Ratchet ATR trailing stops on completed candles",
    ),
    eod_square_off: bool | None = typer.Option(
        None,
        "--eod-square-off/--no-eod-square-off",
        help="Automatically square off open positions at 15:15 IST",
    ),
    flatten_on_exit: bool | None = typer.Option(
        None,
        "--flatten-on-exit/--no-flatten-on-exit",
        help="Flatten remaining open positions when live session stops",
    ),
    reconcile_every: int | None = typer.Option(
        None,
        help="Run order sync and portfolio reconciliation every N ticks (0 disables)",
    ),
    report_dir: str | None = typer.Option(
        None,
        help="Directory for structured audit logs and daily reports (default .reports)",
    ),
    duration: float | None = typer.Option(
        None, help="Optional session length in seconds (runs until Ctrl-C if omitted)"
    ),
    reset: bool = typer.Option(
        False, help="Clear saved engine state and start fresh from configured capital"
    ),
    status_every: int = typer.Option(
        5, help="Emit an equity/PnL status line every N ticks (<=0 disables)"
    ),
    show_ticks: bool = typer.Option(
        False,
        "--show-ticks/--hide-ticks",
        help="Print every raw quote tick in addition to candles, signals, and trades",
    ),
    feed: str = typer.Option(
        "auto",
        "--feed",
        help="Market-data feed: auto (WSS v3 full with poll fallback), ws, or poll",
    ),
    allow_short: bool = typer.Option(
        False,
        "--allow-short/--long-only",
        help="Enable short-side MIS signals where instrument and strategy support it",
    ),
    limit_collars: bool = typer.Option(
        False,
        "--limit-collars/--market-orders",
        help="Use spread-aware marketable LIMIT collars instead of MARKET entries",
    ),
    max_spread_bps: float = typer.Option(
        0.0,
        "--max-spread-bps",
        help="Skip entry if live bid/ask spread exceeds this threshold (0 disables)",
    ),
) -> None:
    """Run the live paper-trading bot against the Upstox sandbox."""
    import asyncio
    from pathlib import Path

    from backend.engine.intraday_scanner import DEFAULT_INTRADAY_UNIVERSE
    from backend.engine.live_engine import LiveTradingEngine
    from backend.engine.monitoring import ExecutionMonitor, chain_event_handlers
    from backend.engine.order_manager import (
        DEFAULT_ORDER_JOURNAL_PATH,
        OrderManager,
        OrderManagerConfig,
    )
    from backend.engine.reconciler import PositionReconciler
    from backend.engine.runner import run_live
    from backend.engine.state_store import StateStore
    from backend.marketdata.base import LiveDataProvider
    from backend.marketdata.models import Interval
    from backend.marketdata.quote_poller import QuotePollingProvider
    from backend.marketdata.upstox_live import (
        ResilientLiveDataProvider,
        UpstoxLiveProvider,
    )
    from backtesting.costs import CostModel
    from backtesting.session import session_date
    from broker.upstox.client import UpstoxClient
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch
    from risk.limits import RiskLimits
    from risk.manager import RiskManager, SizingConfig
    from strategies.opening_range_breakout import OpeningRangeBreakoutStrategy
    from strategies.registry import (
        PerInstrumentStrategy,
        create_per_instrument_strategy,
        get_strategy_spec,
    )

    settings = get_settings()
    profile = _normalize_profile(profile)

    symbols: list[str] = list(symbol or [])
    if watchlist is not None:
        name = watchlist.strip().lower()
        if name not in _WATCHLISTS:
            typer.echo(f"Unknown watchlist '{watchlist}'. Available: {', '.join(_WATCHLISTS)}.")
            raise typer.Exit(code=1)
        symbols.extend(token for token in _WATCHLISTS[name].values() if token not in symbols)
    if not symbols:
        typer.echo("Provide at least one --symbol or a --watchlist (see `upshot watchlists`).")
        raise typer.Exit(code=1)
    symbol = symbols

    profile_defaults = _RISK_PROFILE_DEFAULTS[profile]
    risk_per_trade_pct = _positive_float(risk_per_trade_pct, "risk_per_trade_pct")
    atr_multiple = _positive_float(atr_multiple, "atr_multiple")
    atr_period = _positive_int(atr_period, "atr_period")
    max_daily_loss_pct = _positive_float(max_daily_loss_pct, "max_daily_loss_pct")
    max_open_positions = _positive_int(max_open_positions, "max_open_positions")
    max_consecutive_losses = _positive_int(max_consecutive_losses, "max_consecutive_losses")

    effective_risk_per_trade = float(risk_per_trade_pct or profile_defaults["risk_per_trade_pct"])
    effective_atr_multiple = float(atr_multiple or profile_defaults["atr_multiple"])
    effective_max_daily_loss = float(max_daily_loss_pct or profile_defaults["max_daily_loss_pct"])
    effective_max_open = int(max_open_positions or profile_defaults["max_open_positions"])
    effective_max_losses = int(max_consecutive_losses or profile_defaults["max_consecutive_losses"])
    effective_atr_period = atr_period or _ATR_PERIOD_BY_PROFILE[profile]

    eff_pos_exp = (
        max_position_exposure_pct
        if max_position_exposure_pct is not None
        else settings.risk.max_position_exposure_pct
    )
    eff_sec_exp = (
        max_sector_exposure_pct
        if max_sector_exposure_pct is not None
        else settings.risk.max_sector_exposure_pct
    )
    eff_cap_alloc = (
        max_capital_allocation_pct
        if max_capital_allocation_pct is not None
        else settings.risk.max_capital_allocation_pct
    )
    eff_max_qty = (
        max_order_quantity if max_order_quantity is not None else settings.risk.max_order_quantity
    )
    eff_max_age = (
        max_data_age_seconds
        if max_data_age_seconds is not None
        else settings.risk.max_data_age_seconds
    )
    eff_slippage = slippage_pct if slippage_pct is not None else settings.execution.slippage_pct
    eff_trailing = trailing_stop if trailing_stop is not None else settings.execution.trailing_stop
    eff_eod = (
        eod_square_off if eod_square_off is not None else settings.execution.enforce_eod_square_off
    )
    eff_flatten = (
        flatten_on_exit if flatten_on_exit is not None else settings.execution.flatten_on_exit
    )
    eff_reconcile_every = (
        reconcile_every if reconcile_every is not None else settings.execution.reconcile_every_ticks
    )
    eff_reports_dir = Path(report_dir or settings.execution.reports_dir)

    terminal_events = _make_terminal_event_handler(show_ticks=show_ticks)

    configure_logging(settings.log_level)
    log = get_logger("cli")

    token = TokenStore().load()
    if token is None or not token.is_valid():
        typer.echo(
            "No valid Upstox access token. Run `upshot auth-url` then "
            "`upshot auth-token <code>` first."
        )
        raise typer.Exit(code=1)
    if settings.upstox.sandbox and not settings.upstox.sandbox_access_token.strip():
        typer.echo(
            "UPSTOX_SANDBOX_ACCESS_TOKEN is not set. Generate a sandbox token from "
            "the Upstox Developer Apps sandbox section, add it to .env, then rerun."
        )
        raise typer.Exit(code=1)
    if not settings.upstox.sandbox:
        from risk.readiness import LiveApprovalManager

        approved, reason = LiveApprovalManager().verify_live_deployment(
            strategy_name=strategy,
            capital_inr=settings.initial_capital,
        )
        if not approved:
            typer.echo(f"LIVE CAPITAL BLOCKED: {reason}")
            raise typer.Exit(code=1)
        typer.echo(f"Live-capital human approval verified: {reason}")

    if reset:
        StateStore().clear()
        DEFAULT_ORDER_JOURNAL_PATH.unlink(missing_ok=True)
        typer.echo("Cleared saved engine state and order journal; starting fresh.")

    from datetime import UTC

    today_ist = session_date(datetime.now(UTC))
    monitor = ExecutionMonitor(
        audit_log_path=eff_reports_dir / f"audit_{today_ist.isoformat()}.jsonl"
    )
    combined_handler = chain_event_handlers(monitor.handle_event, terminal_events)
    kill_switch = KillSwitch(DEFAULT_KILL_SWITCH_PATH)

    from strategies.base import Strategy

    live_strategy: Strategy
    if allow_short and strategy == "opening_range_breakout":
        orb_spec = get_strategy_spec("opening_range_breakout")
        orb_params = dict(orb_spec.parameters_by_profile[profile])  # type: ignore[index]
        live_strategy = PerInstrumentStrategy(
            lambda: OpeningRangeBreakoutStrategy(**orb_params, allow_short=True),
            name=f"{strategy}:{profile}:short:per_instrument",
        )
    else:
        live_strategy = create_per_instrument_strategy(strategy, profile=profile)
    short_eligible = (
        {inst.instrument_token for inst in DEFAULT_INTRADAY_UNIVERSE if inst.mis_short_eligible}
        if allow_short
        else None
    )

    broker = UpstoxClient(settings.upstox, on_api_call=monitor.record_api_call)
    try:
        order_manager = OrderManager(
            broker,
            config=OrderManagerConfig(
                poll_attempts=settings.execution.order_poll_attempts,
                poll_interval_seconds=settings.execution.order_poll_interval_seconds,
                cancel_unfilled_after_polls=settings.execution.cancel_unfilled_after_polls,
                journal_path=DEFAULT_ORDER_JOURNAL_PATH,
                allow_simulated_fills=settings.upstox.sandbox,
            ),
            event_handler=combined_handler,
        )
        engine = LiveTradingEngine(
            broker=broker,
            strategy=live_strategy,
            risk=RiskManager(
                starting_equity=settings.initial_capital,
                limits=RiskLimits(
                    max_daily_loss_pct=effective_max_daily_loss,
                    max_open_positions=effective_max_open,
                    max_consecutive_losses=effective_max_losses,
                    max_position_exposure_pct=eff_pos_exp,
                    max_sector_exposure_pct=eff_sec_exp,
                    max_capital_allocation_pct=eff_cap_alloc,
                    max_order_quantity=eff_max_qty,
                    min_candle_volume=settings.risk.min_candle_volume,
                    min_avg_turnover=settings.risk.min_avg_turnover,
                    max_data_age_seconds=eff_max_age,
                    max_risk_per_trade_amount=settings.risk.max_risk_per_trade_amount,
                ),
                sizing=SizingConfig(
                    risk_per_trade_pct=effective_risk_per_trade,
                    atr_multiple=effective_atr_multiple,
                ),
                kill_switch=kill_switch,
                sector_map=_sector_map_from_watchlists(),
            ),
            interval=Interval(interval),
            starting_cash=settings.initial_capital,
            atr_period=effective_atr_period,
            trailing_stop=eff_trailing,
            event_handler=terminal_events,
            order_manager=order_manager,
            cost_model=None if zero_costs else CostModel.upstox_intraday(),
            slippage_pct=eff_slippage,
            enforce_eod_square_off=eff_eod,
            kill_switch=kill_switch,
            reconciler=PositionReconciler(kill_switch=kill_switch, halt_on_drift=True),
            reconcile_with_broker=settings.execution.reconcile_with_broker,
            monitor=monitor,
            allow_short=allow_short,
            short_eligible_tokens=short_eligible,
            max_spread_bps=max_spread_bps,
            use_limit_collars=limit_collars,
        )
        poll_provider = QuotePollingProvider(
            broker,
            poll_interval=poll_seconds,
            on_health_event=monitor.handle_health_event,
        )
        feed_mode = feed.strip().lower()
        provider: LiveDataProvider
        if feed_mode == "poll":
            provider = poll_provider
        elif feed_mode == "ws":
            provider = UpstoxLiveProvider(
                on_health_event=monitor.handle_health_event,
            )
        else:
            provider = ResilientLiveDataProvider(
                primary=UpstoxLiveProvider(
                    on_health_event=monitor.handle_health_event,
                    max_retries=2,
                ),
                fallback=poll_provider,
                on_health_event=monitor.handle_health_event,
            )

        # Validate configured instruments against Upstox NSE master before warmup/WSS.
        try:
            from broker.upstox.instruments import load_upstox_nse_master, validate_instruments

            by_key, by_sym = load_upstox_nse_master()
            sym_hints = {inst.instrument_token: inst.symbol for inst in DEFAULT_INTRADAY_UNIVERSE}
            for _wn, _wm in _WATCHLISTS.items():
                for _s, _t in _wm.items():
                    sym_hints.setdefault(_t, _s)
            val_rep = validate_instruments(
                symbol, symbol_hints=sym_hints, by_key=by_key, by_symbol=by_sym
            )
            if val_rep.invalid_tokens:
                for bad_tok, bad_reason in val_rep.quarantined.items():
                    log.warning("instrument_quarantined", token=bad_tok, reason=bad_reason)
                    typer.echo(f"QUARANTINED {bad_tok}: {bad_reason}")
                symbol = val_rep.valid_tokens
            if not symbol:
                typer.echo("SAFETY BLOCK: zero valid Upstox NSE_EQ instruments remain.")
                raise typer.Exit(code=1)
        except typer.Exit:
            raise
        except Exception as exc:  # noqa: BLE001 - best-effort offline warning
            log.warning("instrument_master_validation_skipped", error=str(exc))

        # Warm-start ATR(14) and ORB context from multi-session completed candles.
        warmup_now = datetime.now(UTC)
        warmup_candles = []
        for tok in symbol:
            try:
                warmup_candles.extend(
                    broker.get_warmup_candles(
                        tok,
                        Interval(interval),
                        lookback_days=5,
                        now=warmup_now,
                        completed_only=True,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - warmup is best-effort
                log.warning("warmup_fetch_failed", token=tok, error=str(exc))
                typer.echo(f"WARMUP {tok} failed ({exc}); ATR will warm up live.")
        if warmup_candles:
            warmup_candles.sort(key=lambda c: c.start_time)
            engine.warmup(warmup_candles, completed_only_before=warmup_now)

        typer.echo(
            f"Starting live session: strategy={strategy} profile={profile} interval={interval} "
            f"symbols={','.join(symbol)} sandbox={settings.upstox.sandbox} "
            f"capital=Rs {settings.initial_capital:,.0f} "
            f"risk={effective_risk_per_trade:.2f}% atr_multiple={effective_atr_multiple:.2f} "
            f"atr_period={effective_atr_period} max_open={effective_max_open} "
            f"trailing={eff_trailing} eod_square_off={eff_eod} slip={eff_slippage:.4f}"
        )
        log.info(
            "live_session_start",
            strategy=strategy,
            profile=profile,
            interval=interval,
            symbols=symbol,
            sandbox=settings.upstox.sandbox,
            risk_per_trade_pct=effective_risk_per_trade,
            atr_multiple=effective_atr_multiple,
            atr_period=effective_atr_period,
            max_open_positions=effective_max_open,
            trailing_stop=eff_trailing,
            eod_square_off=eff_eod,
        )

        try:
            summary = asyncio.run(
                run_live(
                    engine=engine,
                    provider=provider,
                    instrument_tokens=symbol,
                    status_every=status_every,
                    duration=duration,
                    event_handler=terminal_events,
                    reconcile_every=eff_reconcile_every,
                    flatten_on_exit=eff_flatten,
                    monitor=monitor,
                )
            )
        except KeyboardInterrupt:
            typer.echo("\nInterrupted. Shutting down.")
            raise typer.Exit(code=0) from None
    finally:
        broker.close()

    if summary.daily_report is not None:
        json_path = eff_reports_dir / f"daily_{today_ist.isoformat()}.json"
        md_path = eff_reports_dir / f"daily_{today_ist.isoformat()}.md"
        summary.daily_report.save_json(json_path)
        summary.daily_report.save_markdown(md_path)
        typer.echo(f"Daily report saved: {json_path} / {md_path}")

    typer.echo(
        f"Session done: {summary.ticks_processed} ticks, "
        f"realized PnL Rs {summary.realized_pnl:,.2f}, "
        f"equity Rs {summary.equity:,.2f}, "
        f"open positions {summary.open_positions}, "
        f"reconciled={summary.reconciliations_clean}."
    )


@app.command(name="alpha-research")
def alpha_research(
    freeze: bool = typer.Option(
        False,
        "--freeze/--no-freeze",
        help="Re-download & freeze NSE history <= 2025-06-30 UTC (Holdout locked out)",
    ),
    dataset: str = typer.Option(
        ".reports/phase3_7_research_dataset.json",
        "--dataset",
        help="Frozen Phase 3.7 research dataset path",
    ),
    output: str = typer.Option(
        ".reports/phase3_7_alpha_research.json",
        "--output",
        help="Output JSON report path",
    ),
    slot_notional: float = typer.Option(
        25_000.0,
        "--slot-notional",
        help="Reference CNC notional per stock slot in INR (default 25000)",
    ),
    json_summary: bool = typer.Option(
        False,
        "--json-summary",
        help="Print compact JSON summary instead of formatted table",
    ),
) -> None:
    """Run Phase 3.7 Cross-Sectional Alpha Research (read-only, Holdout locked <= 2025-06-30)."""
    import json
    from pathlib import Path

    from agents.alpha_research.engine import run_phase3_7_research

    report = run_phase3_7_research(
        dataset_path=Path(dataset),
        output_path=Path(output),
        freeze=freeze,
        slot_notional_inr=slot_notional,
    )

    if json_summary:
        typer.echo(
            json.dumps(
                {
                    "dataset_sha256": report["dataset_sha256"],
                    "output_sha256": report["output_sha256"],
                    "holdout_locked_out": report["holdout_locked_out"],
                    "research_cutoff_utc": report["research_cutoff_utc"],
                    "status_counts": report["status_counts"],
                    "effective_factors": report["factor_independence"]["effective_factors"],
                },
                indent=2,
            )
        )
        return

    typer.echo(
        f"Phase 3.7 Alpha Research | Cutoff <= {report['research_cutoff_utc']} "
        f"| HoldoutLocked={report['holdout_locked_out']} "
        f"| Dataset={report['dataset_sha256']} | OutHash={report['output_sha256']}"
    )
    eff = report["factor_independence"]["effective_factors"]
    typer.echo(
        f"Universe={report['universe_count']} stocks ({report['date_range']['first_bar']} .. "
        f"{report['date_range']['last_bar']}) | N_eff(12 new)={eff['new_12_train']} / "
        f"N_eff(all 17)={eff['all_17_train']} | Status={report['status_counts']}"
    )
    typer.echo("-" * 108)
    typer.echo(
        f"{'ID':26s} {'H':>2s} {'TR_IC':>7s} {'VAL_IC':>7s} {'SEC_IC':>7s} "
        f"{'VAL_t':>6s} {'BH_q':>6s} {'VAL_Ex%':>8s} {'TO%':>6s} {'STATUS':16s}"
    )
    typer.echo("-" * 108)
    for hid, rec in report["hypotheses"].items():
        prim_h = int(rec["spec"]["primary_horizon"])
        t_m = rec["horizon_metrics"]["TRAIN"][str(prim_h)]
        v_m = rec["horizon_metrics"]["VALIDATION"][str(prim_h)]
        vp = rec["portfolio_metrics"][f"VALIDATION_h{prim_h}"]
        tr_ic = t_m["mean_non_overlap_ic"] or 0.0
        va_ic = v_m["mean_non_overlap_ic"] or 0.0
        sc_ic = v_m["sector_neutral_ic"] or 0.0
        nw_t = v_m["newey_west_tstat"] or 0.0
        q_v = v_m["bh_q_value"] if v_m["bh_q_value"] is not None else 1.0
        ex_v = float(vp["q5_net_excess_vs_eqw_pct"])
        to_v = float(vp["avg_turnover_pct"])
        typer.echo(
            f"{hid:26s} {prim_h:2d} {tr_ic:+7.4f} {va_ic:+7.4f} {sc_ic:+7.4f} "
            f"{nw_t:+6.2f} {q_v:6.3f} {ex_v:+8.2f} {to_v:6.1f} {rec['status']:16s}"
        )


@app.command(name="alpha-refine")
def alpha_refine(
    dataset: str = typer.Option(
        ".reports/phase3_7_research_dataset.json",
        "--dataset",
        help="Frozen research dataset path (Holdout locked <= 2025-06-30 UTC)",
    ),
    output: str = typer.Option(
        ".reports/phase3_8_alpha_refinement.json",
        "--output",
        help="Output Phase 3.8 JSON report path",
    ),
    slot_notional: float = typer.Option(
        25_000.0,
        "--slot-notional",
        help="Reference CNC slot notional in INR (default 25000)",
    ),
    json_summary: bool = typer.Option(
        False,
        "--json-summary",
        help="Print compact JSON summary instead of formatted table",
    ),
) -> None:
    """Run Phase 3.8 Alpha Refinement & Venue Economics Study (read-only, <= 2025-06-30)."""
    import json
    from pathlib import Path

    from agents.alpha_research.refinement import run_phase3_8_refinement

    report = run_phase3_8_refinement(
        dataset_path=Path(dataset),
        output_path=Path(output),
        slot_notional_inr=slot_notional,
    )

    if json_summary:
        typer.echo(
            json.dumps(
                {
                    "dataset_sha256": report["dataset_sha256"],
                    "output_sha256": report["output_sha256"],
                    "holdout_locked_out": report["holdout_locked_out"],
                    "status_counts": report["status_counts"],
                    "holdout_unlock_decision": report["holdout_unlock_decision"],
                },
                indent=2,
            )
        )
        return

    typer.echo(
        f"Phase 3.8 Alpha Refinement | Cutoff <= {report['research_cutoff_utc']} "
        f"| HoldoutLocked={report['holdout_locked_out']} "
        f"| Dataset={report['dataset_sha256']} | OutHash={report['output_sha256']}"
    )
    gate = report["holdout_unlock_decision"]
    typer.echo(
        f"Status={report['status_counts']} | HoldoutGate={gate['verdict']} "
        f"| Promising={gate['promising_candidates']}"
    )
    typer.echo("-" * 104)
    for hid, info in report["classifications"].items():
        ph = str(info["primary_horizon"])
        hm_t = report["horizon_metrics"][hid]["TRAIN"][ph]
        hm_v = report["horizon_metrics"][hid]["VALIDATION"][ph]
        tr_ic = hm_t["mean_non_overlap_ic"] or 0.0
        va_ic = hm_v["mean_non_overlap_ic"] or 0.0
        va_t = hm_v["newey_west_tstat"] or 0.0
        q_v = hm_v["bh_q_value"] if hm_v["bh_q_value"] is not None else 1.0
        typer.echo(
            f"{hid:32s} H={ph:>2s} TR={tr_ic:+7.4f} VA={va_ic:+7.4f} "
            f"t={va_t:+6.2f} q={q_v:5.3f} mode={info['best_cnc_mode']:24s} {info['status']}"
        )


@app.command(name="alpha-nonmom")
def alpha_nonmom(
    dataset_path: str = typer.Option(
        ".reports/phase3_7_research_dataset.json",
        "--dataset",
        help="Path to the sealed frozen Phase 3.7 research dataset (holdout excluded).",
    ),
    report_path: str = typer.Option(
        ".reports/phase3_9_non_momentum.json",
        "--report",
        help="Destination path for Phase 3.9 orthogonal non-momentum JSON report.",
    ),
    slot_notional_inr: float = typer.Option(
        25_000.0,
        "--slot-notional",
        help="Per-position INR notional for Upstox CNC fee scaling.",
    ),
    slippage_bps: float = typer.Option(
        5.0,
        "--slippage-bps",
        help="Per-side baseline slippage in bps (N02 also stressed at 10 bps/side).",
    ),
) -> None:
    """Run Phase 3.9 orthogonal non-momentum alpha discovery (read-only; zero orders)."""
    from pathlib import Path

    from agents.alpha_research.non_momentum import run_phase3_9_non_momentum

    report = run_phase3_9_non_momentum(
        dataset_path=Path(dataset_path),
        report_path=Path(report_path),
        slot_notional_inr=slot_notional_inr,
        slippage_bps=slippage_bps,
        persist=True,
    )
    typer.echo(
        f"Phase 3.9 Orthogonal Non-Momentum | DatasetSHA={report['dataset_sha256']} "
        f"| OutputSHA={report['output_sha256']} | HoldoutLocked={report['holdout_locked_out']}"
    )
    typer.echo(
        f"StatusCounts={report['status_counts']} | "
        f"HoldoutDecision={report['holdout_unlock_decision']}"
    )
    for hid, info in report["classifications"].items():
        ph = str(info["primary_horizon"])
        if hid in report["horizon_metrics"]:
            hm_t = report["horizon_metrics"][hid]["TRAIN"][ph]
            hm_v = report["horizon_metrics"][hid]["VALIDATION"][ph]
            tr_ic = hm_t["mean_non_overlap_ic"] or 0.0
            va_ic = hm_v["mean_non_overlap_ic"] or 0.0
            va_t = hm_v["newey_west_tstat"] or 0.0
            q_v = hm_v["bh_q_value"] if hm_v["bh_q_value"] is not None else 1.0
            corr_r03 = report["orthogonality_audit"]["vs_controls"][hid][
                "val_vs_R03_NOINT_RESID_MOM_12_1"
            ]
            o_ic = report["orthogonality_audit"]["vs_controls"][hid]["ortho_val_ic_ph"] or 0.0
            typer.echo(
                f"{hid:30s} H={ph:>2s} TR={tr_ic:+7.4f} VA={va_ic:+7.4f} "
                f"t={va_t:+6.2f} q={q_v:5.3f} rR03={corr_r03:+6.3f} "
                f"oIC={o_ic:+7.4f} {info['status']}"
            )
        else:
            typer.echo(f"{hid:30s} H={ph:>2s} {info['status']} ({info['best_cnc_mode']})")


@app.command(name="alpha-pit")
def alpha_pit(
    dataset_path: str = typer.Option(
        ".reports/phase3_10_pit_nifty50_dataset.json",
        "--dataset",
        help="Path to the frozen Phase 3.10 PIT Nifty 50 dataset (<= 2025-06-30).",
    ),
    report_path: str = typer.Option(
        ".reports/phase3_10_pit_validation.json",
        "--report",
        help="Destination path for Phase 3.10 survivorship-free JSON report.",
    ),
    refresh_data: bool = typer.Option(
        False,
        "--refresh-data",
        help="Re-download & freeze PIT Nifty 50 OHLCV (<= 2025-06-30) via yfinance.",
    ),
    slot_notional_inr: float = typer.Option(
        25_000.0,
        "--slot-notional",
        help="Per-position INR notional for Upstox CNC fee scaling.",
    ),
    slippage_bps: float = typer.Option(
        5.0,
        "--slippage-bps",
        help="Per-side baseline slippage in bps (N02/BLEND also stressed at 10 bps/side).",
    ),
) -> None:
    """Run Phase 3.10 survivorship-free PIT Nifty 50 validation (read-only; zero orders)."""
    from pathlib import Path

    from agents.alpha_research.pit_validation import run_phase3_10_pit_validation

    report = run_phase3_10_pit_validation(
        dataset_path=Path(dataset_path),
        report_path=Path(report_path),
        refresh_data=refresh_data,
        slot_notional_inr=slot_notional_inr,
        slippage_bps=slippage_bps,
        persist=True,
    )
    typer.echo(
        f"Phase 3.10 PIT Nifty 50 | DatasetSHA={report['dataset_sha256']} "
        f"| OutputSHA={report['output_sha256']} | HoldoutLocked={report['holdout_locked_out']}"
    )
    typer.echo(
        f"StatusCounts={report['status_counts']} | "
        f"HoldoutDecision={report['holdout_unlock_decision']}"
    )
    deltas = report["survivorship_bias_deltas"]
    for fid, info in report["classifications"].items():
        ph = str(info["primary_horizon"])
        if fid in deltas:
            d = deltas[fid]
            d_net = d["delta_net_val_static_minus_pit_pct"]
            typer.echo(
                f"{fid:28s} H={ph:>2s} PIT_VA={d['pit_val_ic']:+7.4f} "
                f"STA_VA={d['static_val_ic']:+7.4f} dNet={d_net:+6.2f}% "
                f"PIT_Ex={d['pit_val_ex_eqw_pct']:+6.2f}% {info['status']}"
            )
        else:
            typer.echo(f"{fid:28s} H={ph:>2s} {info['status']} ({info['best_cnc_mode']})")


@app.command(name="pit-universe")
def pit_universe(
    action: str = typer.Argument(
        "audit",
        help="audit|ingest|validate|snapshot|coverage|survivorship-report|fundamental-audit",
    ),
    universe_id: str = typer.Option(
        "NIFTY100", "--universe", help="NIFTY50 | NIFTY_NEXT_50 | NIFTY100"
    ),
    as_of_date: str = typer.Option(
        "2025-06-30", "--date", help="Snapshot or validation date (<=2025-06-30)"
    ),
    mode: str = typer.Option("strict", "--mode", help="strict | research"),
    offline: bool = typer.Option(
        False, "--offline", help="Use local immutable cache only (zero network)."
    ),
    db_path: str = typer.Option(".state/pit_universe_v2.db", "--db", help="PIT v2 SQLite DB path."),
    raw_cache_dir: str = typer.Option(
        ".state/pit_raw_cache", "--raw-cache", help="Immutable raw archive dir."
    ),
    dataset_path: str = typer.Option(".reports/phase3_11_pit_nifty100_dataset.json", "--dataset"),
    manifest_path: str = typer.Option(".reports/phase3_11_source_manifest.json", "--manifest"),
    report_path: str = typer.Option(".reports/phase3_11_pit_audit.json", "--report"),
    output_path: str = typer.Option("", "--output", help="Optional snapshot JSON destination."),
) -> None:
    """Phase 3.11 historical PIT universe reconstruction, provenance & coverage CLI."""
    import json
    from pathlib import Path
    from typing import cast

    from agents.alpha_research.pit_audit import (
        build_fundamental_feasibility_summary,
        compute_universe_coverage_audit,
        run_phase3_11_pit_audit,
    )
    from agents.alpha_research.pit_universe import PITUniverseBuilder, UniverseQueryMode

    valid_actions = {
        "audit",
        "ingest",
        "validate",
        "snapshot",
        "coverage",
        "survivorship-report",
        "fundamental-audit",
    }
    act = action.strip().lower()
    if act not in valid_actions:
        raise typer.BadParameter(
            f"Unknown action {action!r}; expected one of {sorted(valid_actions)}"
        )
    q_mode = cast(UniverseQueryMode, mode.strip().lower())

    if act == "fundamental-audit":
        summary = build_fundamental_feasibility_summary()
        typer.echo(json.dumps(summary, indent=2))
        return

    if act in {"ingest", "survivorship-report", "audit"}:
        rep = run_phase3_11_pit_audit(
            db_path=Path(db_path),
            raw_cache_dir=Path(raw_cache_dir),
            dataset_path=Path(dataset_path),
            manifest_path=Path(manifest_path),
            report_path=Path(report_path),
            offline_cache_only=offline,
            refresh_ingestion=(act == "ingest"),
            persist=True,
        )
        typer.echo(
            f"Phase 3.11 PIT Universe ({act}) | DatasetSHA={rep['dataset_sha256']} "
            f"| ManifestSHA={rep['manifest_sha256']} | OutputSHA={rep['output_sha256']} "
            f"| HoldoutLocked={rep['holdout_locked_out']}"
        )
        for uid, u_info in rep["coverage_audit"]["universes"].items():
            if (
                "unique_historical_securities" in u_info
                and u_info["unique_historical_securities"] > 0
            ):
                typer.echo(
                    f"  {uid:16s} syms={u_info['unique_historical_securities']:3d} "
                    f"verified={u_info['verified_membership_interval_pct']:6.2f}% "
                    f"ohlcv={u_info['ohlcv_coverage_pct']:6.2f}%"
                )
            else:
                typer.echo(f"  {uid:16s} status={u_info.get('verification_status', 'UNRESOLVED')}")
        return

    with PITUniverseBuilder(db_path=Path(db_path), raw_cache_dir=Path(raw_cache_dir)) as builder:
        if act == "validate":
            res = builder.validate_universe_snapshot(universe_id, as_of_date, mode=q_mode)
            typer.echo(json.dumps(res, indent=2))
        elif act == "snapshot":
            out_p = Path(output_path) if output_path else None
            snap = builder.export_reproducible_snapshot(
                universe_id, as_of_date, mode=q_mode, output_path=out_p
            )
            typer.echo(
                f"Snapshot {universe_id} @ {as_of_date} ({q_mode}): members={len(snap['members'])} "
                f"| ManifestSHA={snap['manifest_sha256']} | SnapshotSHA={snap['snapshot_sha256']}"
            )
        elif act == "coverage":
            cov = compute_universe_coverage_audit(builder)
            typer.echo(json.dumps(cov, indent=2))


@app.command(name="intraday-shadow")
def intraday_shadow(
    interval: str = typer.Option(
        "5m", "--interval", "-i", help="Intraday candle interval (5m/15m)"
    ),
    max_symbols: int = typer.Option(15, "--max-symbols", help="Max universe instruments to fetch"),
    allow_short: bool = typer.Option(
        True, "--allow-short/--long-only", help="Evaluate short setups"
    ),
    report_path: str = typer.Option(
        "", "--report-path", help="Optional JSON report path under .reports/"
    ),
) -> None:
    """Run full I-0..I-6 intraday discovery, competition & allocation strictly in SHADOW mode."""
    import json
    import math
    from datetime import UTC, timedelta
    from pathlib import Path

    from backend.engine.intraday_scanner import DEFAULT_INTRADAY_UNIVERSE
    from backend.engine.intraday_telemetry import IntradayShadowOrchestrator
    from backend.marketdata.models import Candle, Interval
    from backend.marketdata.yahoo import YahooHistoricalProvider
    from backtesting.session import session_date
    from broker.upstox.client import UpstoxClient
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch
    from risk.limits import RiskLimits
    from risk.manager import RiskManager

    settings = get_settings()
    if not settings.upstox.sandbox:
        typer.echo("SAFETY BLOCK: intraday-shadow only runs with UPSTOX_SANDBOX=true.")
        raise typer.Exit(code=1)

    iv = Interval(interval)
    universe = DEFAULT_INTRADAY_UNIVERSE[: max(1, max_symbols)]
    candles_by_token: dict[str, list[Any]] = {}
    fetch_errors: list[str] = []
    data_source = "upstox_intraday_candles"
    upstox_blocker: str | None = None
    now_utc = datetime.now(UTC)

    token = TokenStore().load()
    quarantined_instruments: dict[str, str] = {}
    try:
        from broker.upstox.instruments import load_upstox_nse_master, validate_instruments

        by_key, by_sym = load_upstox_nse_master()
        sym_hints = {inst.instrument_token: inst.symbol for inst in universe}
        val_rep = validate_instruments(
            [inst.instrument_token for inst in universe],
            symbol_hints=sym_hints,
            by_key=by_key,
            by_symbol=by_sym,
        )
        quarantined_instruments = dict(val_rep.quarantined)
        valid_set = set(val_rep.valid_tokens)
        universe = tuple(inst for inst in universe if inst.instrument_token in valid_set)
    except Exception as exc:  # noqa: BLE001 - report offline master check gracefully
        fetch_errors.append(f"master_check:{exc}")

    if token is not None and token.is_valid():
        client = UpstoxClient(settings.upstox)
        data_source = "upstox_historical_plus_intraday"
        try:
            for inst in universe:
                try:
                    bars = client.get_warmup_candles(
                        inst.instrument_token,
                        iv,
                        lookback_days=5,
                        now=now_utc,
                        completed_only=True,
                    )
                    if bars:
                        candles_by_token[inst.instrument_token] = sorted(
                            bars, key=lambda c: c.start_time
                        )
                except Exception as exc:  # noqa: BLE001 - report exact symbol fetch error
                    fetch_errors.append(f"{inst.symbol}:{exc}")
        finally:
            client.close()
        if not candles_by_token:
            upstox_blocker = "upstox_returned_zero_candles"
    else:
        upstox_blocker = "no_valid_upstox_oauth_token"
        fetch_errors.append(upstox_blocker)

    if not candles_by_token:
        data_source = "yfinance_intraday_fallback"
        yf_provider = YahooHistoricalProvider()
        start_utc = now_utc - timedelta(days=5)
        for inst in universe:
            yf_symbol = f"{inst.symbol}.NS"
            try:
                raw_bars = yf_provider.get_candles(yf_symbol, iv, start_utc, now_utc)
                valid_bars = [
                    Candle(
                        instrument_token=inst.instrument_token,
                        interval=b.interval,
                        open=b.open,
                        high=b.high,
                        low=b.low,
                        close=b.close,
                        volume=b.volume,
                        start_time=b.start_time,
                    )
                    for b in raw_bars
                    if all(
                        math.isfinite(v) and v > 0 for v in (b.open, b.high, b.low, b.close)
                    )
                ]
                if valid_bars:
                    candles_by_token[inst.instrument_token] = sorted(
                        valid_bars, key=lambda c: c.start_time
                    )
            except Exception as exc:  # noqa: BLE001 - report exact fallback fetch error
                fetch_errors.append(f"yf:{inst.symbol}:{exc}")

    today_ist = session_date(now_utc)
    out_path = (
        Path(report_path)
        if report_path
        else Path(".reports") / f"intraday_shadow_{today_ist.isoformat()}.json"
    )
    sector_map = {inst.instrument_token: inst.sector for inst in universe}
    rm = RiskManager(
        starting_equity=settings.initial_capital,
        limits=RiskLimits(
            max_daily_loss_pct=3.0,
            max_open_positions=3,
            max_position_exposure_pct=settings.risk.max_position_exposure_pct,
            max_sector_exposure_pct=settings.risk.max_sector_exposure_pct,
            max_capital_allocation_pct=settings.risk.max_capital_allocation_pct,
        ),
        kill_switch=KillSwitch(DEFAULT_KILL_SWITCH_PATH),
        sector_map=sector_map,
    )
    orch = IntradayShadowOrchestrator(
        universe=universe,
        starting_capital=settings.initial_capital,
        allow_short=allow_short,
    )
    result = orch.run_cycle(
        candles_by_token=candles_by_token,
        risk_manager=rm,
        now=now_utc,
        report_path=None,
    )
    result["data_source"] = data_source
    result["upstox_blocker"] = upstox_blocker
    result["quarantined_instruments"] = quarantined_instruments
    result["valid_universe_count"] = len(universe)
    result["instruments_with_candles"] = len(candles_by_token)
    result["total_candles"] = sum(len(v) for v in candles_by_token.values())
    latest_ts = max(
        (bars[-1].start_time for bars in candles_by_token.values() if bars),
        default=None,
    )
    result["latest_bar_time"] = latest_ts.isoformat() if latest_ts is not None else None
    result["fetch_errors_count"] = len(fetch_errors)
    if fetch_errors:
        result["fetch_errors_sample"] = fetch_errors[:5]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    typer.echo(json.dumps(result, indent=2))
    typer.echo(f"Saved intraday shadow report -> {out_path}")


@app.command(name="validate-instruments")
def validate_instruments_cmd(
    refresh: bool = typer.Option(
        False, "--refresh", help="Force re-download of Upstox NSE instrument master"
    ),
) -> None:
    """Validate DEFAULT_INTRADAY_UNIVERSE and watchlists against Upstox NSE master."""
    import json

    from backend.engine.intraday_scanner import DEFAULT_INTRADAY_UNIVERSE
    from broker.upstox.instruments import load_upstox_nse_master, validate_instruments

    by_key, by_sym = load_upstox_nse_master(max_age_hours=0.0 if refresh else 12.0)
    uni_hints = {i.instrument_token: i.symbol for i in DEFAULT_INTRADAY_UNIVERSE}
    uni_report = validate_instruments(
        [i.instrument_token for i in DEFAULT_INTRADAY_UNIVERSE],
        symbol_hints=uni_hints,
        by_key=by_key,
        by_symbol=by_sym,
    )
    wl_tokens: list[str] = []
    wl_hints: dict[str, str] = {}
    for _wname, mapping in _WATCHLISTS.items():
        if _wname == "all":
            continue
        for sym, tok in mapping.items():
            if tok not in wl_hints:
                wl_tokens.append(tok)
                wl_hints[tok] = sym
    wl_report = validate_instruments(
        wl_tokens, symbol_hints=wl_hints, by_key=by_key, by_symbol=by_sym
    )
    out = {
        "default_intraday_universe": uni_report.to_dict(),
        "watchlists": wl_report.to_dict(),
    }
    typer.echo(json.dumps(out, indent=2))
    if uni_report.invalid_tokens or wl_report.invalid_tokens:
        raise typer.Exit(code=1)


@app.command(name="verify-feed")
def verify_feed_cmd(
    max_symbols: int = typer.Option(18, "--max-symbols", help="Max valid symbols to subscribe"),
    duration: float = typer.Option(6.0, "--duration", help="Seconds to sample live WSS v3 feed"),
) -> None:
    """Read-only verification of Upstox WSS v3 binary subscribe, ack, and decoded ticks."""
    import asyncio
    import json

    from backend.engine.intraday_scanner import DEFAULT_INTRADAY_UNIVERSE
    from backend.marketdata.upstox_live import UpstoxLiveProvider
    from broker.upstox.instruments import load_upstox_nse_master, validate_instruments

    settings = get_settings()
    if not settings.upstox.sandbox:
        typer.echo("SAFETY BLOCK: verify-feed runs only with UPSTOX_SANDBOX=true.")
        raise typer.Exit(code=1)

    universe = DEFAULT_INTRADAY_UNIVERSE[: max(1, max_symbols)]
    by_key, by_sym = load_upstox_nse_master()
    val_rep = validate_instruments(
        [i.instrument_token for i in universe],
        symbol_hints={i.instrument_token: i.symbol for i in universe},
        by_key=by_key,
        by_symbol=by_sym,
    )
    valid_tokens = val_rep.valid_tokens
    health_events: list[dict[str, Any]] = []
    provider = UpstoxLiveProvider(
        on_health_event=lambda ev, data: health_events.append({"event": ev, "data": data}),
        max_retries=1,
    )

    async def _sample() -> None:
        try:
            async with asyncio.timeout(duration):
                async for _tick in provider.stream(valid_tokens):
                    pass
        except TimeoutError:
            return

    asyncio.run(_sample())
    diag = provider.feed_diagnostics()
    diag["instrument_validation"] = {
        "valid_count": len(val_rep.valid_tokens),
        "invalid_count": len(val_rep.invalid_tokens),
        "quarantined": val_rep.quarantined,
    }
    diag["health_events"] = health_events[:20]
    diag["orders_submitted"] = 0
    diag["sandbox"] = True
    typer.echo(json.dumps(diag, indent=2))


if __name__ == "__main__":
    app()
