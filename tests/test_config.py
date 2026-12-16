"""Tests for configuration loading."""

from __future__ import annotations

from backend.config import Settings


def test_defaults() -> None:
    settings = Settings()
    assert settings.initial_capital == 10_000.0
    assert settings.upstox.sandbox is True
    assert settings.upstox.sandbox_access_token == ""
    assert settings.postgres.dsn.startswith("postgresql+psycopg://")
    assert settings.redis.url.startswith("redis://")


def test_env_override(monkeypatch) -> None:
    monkeypatch.setenv("INITIAL_CAPITAL", "25000")
    monkeypatch.setenv("UPSTOX_SANDBOX", "false")
    monkeypatch.setenv("UPSTOX_SANDBOX_ACCESS_TOKEN", "sandbox-token")
    monkeypatch.setenv("RISK_MAX_POSITION_EXPOSURE_PCT", "15.0")
    monkeypatch.setenv("EXECUTION_SLIPPAGE_PCT", "0.001")
    settings = Settings()
    assert settings.initial_capital == 25_000.0
    assert settings.upstox.sandbox is False
    assert settings.upstox.sandbox_access_token == "sandbox-token"
    assert settings.risk.max_position_exposure_pct == 15.0
    assert settings.execution.slippage_pct == 0.001
