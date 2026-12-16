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
        "PTC": "NSE_EQ|INE877F01012",          # PTC India Ltd
        "MSTCLTD": "NSE_EQ|INE255X01014",      # MSTC Ltd
        "JAGRAN": "NSE_EQ|INE199G01027",       # Jagran Prakashan Ltd
        "BLIL": "NSE_EQ|INE525F01025",         # Balmer Lawrie Investments Ltd
        "BALMLAWRIE": "NSE_EQ|INE164A01016",   # Balmer Lawrie & Co Ltd
        "SUZLON": "NSE_EQ|INE040H01021",       # Suzlon Energy Ltd
        "RVNL": "NSE_EQ|INE415G01027",         # Rail Vikas Nigam Ltd
        "HUDCO": "NSE_EQ|INE031A01017",        # Housing & Urban Dev Corp
        "NBCC": "NSE_EQ|INE095N01031",         # NBCC (India) Ltd
        "IEX": "NSE_EQ|INE022Q01020",          # Indian Energy Exchange
        "TRIDENT": "NSE_EQ|INE064C01022",      # Trident Ltd
        "SJVN": "NSE_EQ|INE002L01015",         # SJVN Ltd
    },
    # Liquid large caps (Reliance + Tata group).
    "largecap": {
        "RELIANCE": "NSE_EQ|INE002A01018",     # Reliance Industries
        "TMCV": "NSE_EQ|INE1TAE01010",         # Tata Motors (CV)
        "TMPV": "NSE_EQ|INE155A01022",         # Tata Motors Passenger Vehicles
        "TATASTEEL": "NSE_EQ|INE081A01020",    # Tata Steel
        "TATAPOWER": "NSE_EQ|INE245A01021",    # Tata Power
    },
    # PSU / energy / infra: high-volume state-owned movers.
    "psu-energy": {
        "NTPC": "NSE_EQ|INE733E01010",         # NTPC Ltd
        "POWERGRID": "NSE_EQ|INE752E01010",    # Power Grid Corp
        "ONGC": "NSE_EQ|INE213A01029",         # Oil & Natural Gas Corp
        "COALINDIA": "NSE_EQ|INE522F01014",    # Coal India Ltd
        "IOC": "NSE_EQ|INE242A01010",          # Indian Oil Corp
        "GAIL": "NSE_EQ|INE129A01019",         # GAIL (India) Ltd
        "BEL": "NSE_EQ|INE263A01024",          # Bharat Electronics
        "BHEL": "NSE_EQ|INE257A01026",         # Bharat Heavy Electricals
        "SAIL": "NSE_EQ|INE114A01011",         # Steel Authority of India
        "NHPC": "NSE_EQ|INE848E01016",         # NHPC Ltd
        "IRFC": "NSE_EQ|INE053F01010",         # Indian Railway Finance Corp
        "IREDA": "NSE_EQ|INE202E01016",        # Indian Renewable Energy Dev
    },
    # Banks: liquid, trend cleanly intraday.
    "banks": {
        "SBIN": "NSE_EQ|INE062A01020",         # State Bank of India
        "HDFCBANK": "NSE_EQ|INE040A01034",     # HDFC Bank
        "ICICIBANK": "NSE_EQ|INE090A01021",    # ICICI Bank
        "AXISBANK": "NSE_EQ|INE238A01034",     # Axis Bank
        "KOTAKBANK": "NSE_EQ|INE237A01028",    # Kotak Mahindra Bank
        "PNB": "NSE_EQ|INE160A01022",          # Punjab National Bank
        "BANKBARODA": "NSE_EQ|INE028A01039",   # Bank of Baroda
        "CANBK": "NSE_EQ|INE476A01022",        # Canara Bank
        "IDFCFIRSTB": "NSE_EQ|INE092T01019",   # IDFC First Bank
        "FEDERALBNK": "NSE_EQ|INE171A01029",   # Federal Bank
        "YESBANK": "NSE_EQ|INE528G01035",      # Yes Bank
    },
    # IT services majors.
    "it": {
        "INFY": "NSE_EQ|INE009A01021",         # Infosys
        "TCS": "NSE_EQ|INE467B01029",          # Tata Consultancy Services
        "WIPRO": "NSE_EQ|INE075A01022",        # Wipro
        "HCLTECH": "NSE_EQ|INE860A01027",      # HCL Technologies
        "TECHM": "NSE_EQ|INE669C01036",        # Tech Mahindra
    },
    # High-beta / news-driven names that move hard intraday.
    "highbeta": {
        "ETERNAL": "NSE_EQ|INE758T01015",      # Eternal (Zomato)
        "PAYTM": "NSE_EQ|INE982J01020",        # One97 Communications
        "IDEA": "NSE_EQ|INE669E01016",         # Vodafone Idea
        "JIOFIN": "NSE_EQ|INE758E01017",       # Jio Financial Services
        "ITC": "NSE_EQ|INE154A01025",          # ITC Ltd
        "HINDALCO": "NSE_EQ|INE038A01020",     # Hindalco Industries
        "VEDL": "NSE_EQ|INE205A01025",         # Vedanta Ltd
        "DLF": "NSE_EQ|INE271C01023",          # DLF Ltd
        "ADANIENT": "NSE_EQ|INE423A01024",     # Adani Enterprises
        "ADANIPORTS": "NSE_EQ|INE742F01042",   # Adani Ports & SEZ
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
        return (
            f"WARMUP {token} candles={data.get('candles')} "
            f"ATR={_fmt_price(data.get('atr'))}"
        )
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
        typer.echo(f"-- {sym}: return {report.total_return_pct:.2f}% "
                   f"trades {report.num_trades} PF {report.profit_factor:.2f}")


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
    mc = monte_carlo(
        all_pnls, initial_combined, n_sims=sims, dd_threshold_pct=dd_threshold
    )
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
            report = reconciler.reconcile_with_broker(
                portfolio, client, order_manager=om
            )
        else:
            report = reconciler.reconcile_with_order_ledger(portfolio, om)
    finally:
        client.close()

    typer.echo(report.as_text())
    if not report.is_clean:
        raise typer.Exit(code=1)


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
) -> None:
    """Run the live paper-trading bot against the Upstox sandbox (polling feed)."""
    import asyncio
    from pathlib import Path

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
    from backend.marketdata.models import Interval
    from backend.marketdata.quote_poller import QuotePollingProvider
    from backtesting.costs import CostModel
    from backtesting.session import session_date
    from broker.upstox.client import UpstoxClient
    from risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, KillSwitch
    from risk.limits import RiskLimits
    from risk.manager import RiskManager, SizingConfig
    from strategies.registry import create_per_instrument_strategy

    settings = get_settings()
    profile = _normalize_profile(profile)

    symbols: list[str] = list(symbol or [])
    if watchlist is not None:
        name = watchlist.strip().lower()
        if name not in _WATCHLISTS:
            typer.echo(
                f"Unknown watchlist '{watchlist}'. Available: {', '.join(_WATCHLISTS)}."
            )
            raise typer.Exit(code=1)
        symbols.extend(
            token for token in _WATCHLISTS[name].values() if token not in symbols
        )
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

    effective_risk_per_trade = float(
        risk_per_trade_pct or profile_defaults["risk_per_trade_pct"]
    )
    effective_atr_multiple = float(atr_multiple or profile_defaults["atr_multiple"])
    effective_max_daily_loss = float(
        max_daily_loss_pct or profile_defaults["max_daily_loss_pct"]
    )
    effective_max_open = int(max_open_positions or profile_defaults["max_open_positions"])
    effective_max_losses = int(
        max_consecutive_losses or profile_defaults["max_consecutive_losses"]
    )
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
        max_order_quantity
        if max_order_quantity is not None
        else settings.risk.max_order_quantity
    )
    eff_max_age = (
        max_data_age_seconds
        if max_data_age_seconds is not None
        else settings.risk.max_data_age_seconds
    )
    eff_slippage = (
        slippage_pct if slippage_pct is not None else settings.execution.slippage_pct
    )
    eff_trailing = (
        trailing_stop if trailing_stop is not None else settings.execution.trailing_stop
    )
    eff_eod = (
        eod_square_off
        if eod_square_off is not None
        else settings.execution.enforce_eod_square_off
    )
    eff_flatten = (
        flatten_on_exit
        if flatten_on_exit is not None
        else settings.execution.flatten_on_exit
    )
    eff_reconcile_every = (
        reconcile_every
        if reconcile_every is not None
        else settings.execution.reconcile_every_ticks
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

    broker = UpstoxClient(settings.upstox, on_api_call=monitor.record_api_call)
    try:
        order_manager = OrderManager(
            broker,
            config=OrderManagerConfig(
                poll_attempts=settings.execution.order_poll_attempts,
                poll_interval_seconds=settings.execution.order_poll_interval_seconds,
                cancel_unfilled_after_polls=settings.execution.cancel_unfilled_after_polls,
                journal_path=DEFAULT_ORDER_JOURNAL_PATH,
            ),
            event_handler=combined_handler,
        )
        engine = LiveTradingEngine(
            broker=broker,
            strategy=create_per_instrument_strategy(strategy, profile=profile),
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
            cost_model=None if zero_costs else CostModel(),
            slippage_pct=eff_slippage,
            enforce_eod_square_off=eff_eod,
            kill_switch=kill_switch,
            reconciler=PositionReconciler(kill_switch=kill_switch, halt_on_drift=True),
            reconcile_with_broker=settings.execution.reconcile_with_broker,
            monitor=monitor,
        )
        provider = QuotePollingProvider(
            broker,
            poll_interval=poll_seconds,
            on_health_event=monitor.handle_health_event,
        )

        # Warm-start indicators from today's intraday candles.
        warmup_candles = []
        for tok in symbol:
            try:
                warmup_candles.extend(broker.get_intraday_candles(tok, Interval(interval)))
            except Exception as exc:  # noqa: BLE001 - warmup is best-effort
                log.warning("warmup_fetch_failed", token=tok, error=str(exc))
                typer.echo(f"WARMUP {tok} failed ({exc}); ATR will warm up live.")
        if warmup_candles:
            warmup_candles.sort(key=lambda c: c.start_time)
            engine.warmup(warmup_candles)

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


if __name__ == "__main__":
    app()
