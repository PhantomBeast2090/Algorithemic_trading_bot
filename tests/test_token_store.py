"""Tests for token storage and expiry logic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from broker.token_store import StoredToken, TokenStore


def test_valid_when_future_expiry() -> None:
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert StoredToken("abc", future).is_valid() is True


def test_invalid_when_past_expiry() -> None:
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert StoredToken("abc", past).is_valid() is False


def test_invalid_when_empty_token() -> None:
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert StoredToken("", future).is_valid() is False


def test_save_load_clear(tmp_path: Path) -> None:
    path = tmp_path / "token.json"
    store = TokenStore(path)
    assert store.load() is None

    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    store.save(StoredToken("tok", future))
    loaded = store.load()
    assert loaded is not None
    assert loaded.access_token == "tok"

    store.clear()
    assert store.load() is None
