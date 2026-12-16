"""Smoke tests for the CLI."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from typer.testing import CliRunner

from backend.cli import app
from backend.config import Settings, UpstoxSettings
from broker.token_store import StoredToken

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip()


def test_check() -> None:
    result = runner.invoke(app, ["check"])
    assert result.exit_code == 0
    assert "OK" in result.stdout


def test_live_requires_token(monkeypatch) -> None:
    # With no valid stored token, `live` must fail fast with guidance and never
    # attempt to hit the network.
    from broker.token_store import TokenStore

    monkeypatch.setattr(TokenStore, "load", lambda self: None)
    result = runner.invoke(app, ["live", "-s", "NSE_EQ|INE002A01018"])
    assert result.exit_code == 1
    assert "auth-url" in result.stdout


def test_live_requires_sandbox_token(monkeypatch) -> None:
    from broker.token_store import TokenStore

    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    monkeypatch.setattr(TokenStore, "load", lambda self: StoredToken("valid-token", future))
    monkeypatch.setattr(
        "backend.cli.get_settings",
        lambda: Settings(upstox=UpstoxSettings(sandbox=True, sandbox_access_token="")),
    )

    result = runner.invoke(app, ["live", "-s", "NSE_EQ|INE002A01018"])

    assert result.exit_code == 1
    assert "UPSTOX_SANDBOX_ACCESS_TOKEN" in result.stdout


def test_live_command_registered() -> None:
    result = runner.invoke(app, ["live", "--help"])
    assert result.exit_code == 0
    assert "--symbol" in result.stdout
    assert "--watchlist" in result.stdout


def test_live_requires_symbol_or_watchlist() -> None:
    result = runner.invoke(app, ["live"])
    assert result.exit_code == 1
    assert "watchlist" in result.stdout.lower()


def test_live_rejects_unknown_watchlist() -> None:
    result = runner.invoke(app, ["live", "--watchlist", "nope"])
    assert result.exit_code == 1
    assert "Unknown watchlist" in result.stdout


def test_watchlists_command_lists_presets() -> None:
    result = runner.invoke(app, ["watchlists"])
    assert result.exit_code == 0
    assert "smallcap-volatile" in result.stdout
    assert "NSE_EQ|INE877F01012" in result.stdout  # PTC India
    assert "NSE_EQ|INE002A01018" in result.stdout  # Reliance


def test_kill_switch_and_reconcile_cli() -> None:
    st0 = runner.invoke(app, ["kill-switch", "status"])
    assert st0.exit_code == 0
    assert "DISENGAGED" in st0.stdout

    eng = runner.invoke(app, ["kill-switch", "engage", "--reason", "drill", "--flatten"])
    assert eng.exit_code == 0
    assert "ENGAGED" in eng.stdout

    st1 = runner.invoke(app, ["kill-switch", "status"])
    assert "ENGAGED" in st1.stdout
    assert "drill" in st1.stdout

    rst = runner.invoke(app, ["kill-switch", "reset", "--reason", "done"])
    assert rst.exit_code == 0
    assert "DISENGAGED" in rst.stdout

    rec = runner.invoke(app, ["reconcile"])
    assert rec.exit_code == 0
    assert "CLEAN" in rec.stdout


def test_live_help_exposes_phase3_safety_flags() -> None:
    res = runner.invoke(
        app, ["live", "--help"], env={"COLUMNS": "200", "NO_COLOR": "1"}
    )
    assert res.exit_code == 0
    for flag in (
        "--trailing-stop",
        "--eod-square-off",
        "--max-position-exposure-pct",
        "--max-sector-exposure-pct",
        "--max-capital-allocation-pct",
        "--max-data-age-seconds",
        "--reconcile-every",
    ):
        assert flag in res.stdout


def test_agents_cli_commands() -> None:
    help_res = runner.invoke(app, ["agents", "--help"], env={"COLUMNS": "200", "NO_COLOR": "1"})
    assert help_res.exit_code == 0
    for cmd in ("run-cycle", "memory", "registry", "rollback"):
        assert cmd in help_res.stdout

    reg_res = runner.invoke(app, ["agents", "registry"])
    assert reg_res.exit_code == 0
    assert "donchian_breakout" in reg_res.stdout

    mem_res = runner.invoke(app, ["agents", "memory"])
    assert mem_res.exit_code == 0
    assert "MemoryAgent:" in mem_res.stdout


def test_readiness_cli_and_live_mode_approval_guard(monkeypatch) -> None:
    help_res = runner.invoke(
        app, ["readiness", "--help"], env={"COLUMNS": "200", "NO_COLOR": "1"}
    )
    assert help_res.exit_code == 0
    for cmd in ("evaluate", "status", "approve", "revoke"):
        assert cmd in help_res.stdout

    eval_res = runner.invoke(app, ["readiness", "evaluate", "--strategy", "donchian_breakout"])
    assert eval_res.exit_code == 0
    assert "NOT READY (SANDBOX ONLY)" in eval_res.stdout

    status_res = runner.invoke(app, ["readiness", "status"])
    assert status_res.exit_code == 0
    assert "SANDBOX" in status_res.stdout

    # Switching UPSTOX_SANDBOX=false without explicit human approval must fail fast.
    from broker.token_store import TokenStore

    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    monkeypatch.setattr(TokenStore, "load", lambda self: StoredToken("valid-token", future))
    monkeypatch.setattr(
        "backend.cli.get_settings",
        lambda: Settings(
            upstox=UpstoxSettings(sandbox=False, client_id="cid", client_secret="sec")
        ),
    )
    live_res = runner.invoke(
        app, ["live", "--strategy", "donchian_breakout", "-s", "NSE_EQ|INE002A01018"]
    )
    assert live_res.exit_code == 1
    assert "LIVE CAPITAL BLOCKED" in live_res.stdout

