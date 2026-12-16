"""Tests for the Upstox OAuth helper (no network calls)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.config import UpstoxSettings
from broker.upstox.auth import UpstoxAuth


def _settings() -> UpstoxSettings:
    return UpstoxSettings(
        client_id="cid",
        client_secret="secret",
        redirect_uri="http://localhost:8000/auth/upstox/callback",
        sandbox=True,
    )


def test_authorization_url_contains_params() -> None:
    url = UpstoxAuth(_settings()).build_authorization_url()
    assert url.startswith("https://api.upstox.com/v2/login/authorization/dialog?")
    assert "client_id=cid" in url
    assert "response_type=code" in url
    assert "redirect_uri=" in url


def test_next_expiry_is_future_and_at_0330_ist() -> None:
    now = datetime(2026, 7, 11, 6, 0, tzinfo=UTC)  # 11:30 IST
    expiry = UpstoxAuth._next_expiry(now)
    assert expiry > now
    ist = expiry + timedelta(hours=5, minutes=30)
    assert (ist.hour, ist.minute) == (3, 30)
