"""Persistent storage for Upstox access tokens.

Upstox access tokens expire daily (~03:30 IST). There is no long-lived refresh
token in the standard OAuth flow, so we persist the token + its expiry and
re-authorize when it lapses. Stored as JSON on disk (gitignored).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_TOKEN_PATH = Path(".secrets/upstox_token.json")


@dataclass(slots=True)
class StoredToken:
    access_token: str
    expires_at: str  # ISO-8601 UTC

    def is_valid(self, *, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        try:
            expiry = datetime.fromisoformat(self.expires_at)
        except ValueError:
            return False
        return bool(self.access_token) and now < expiry


class TokenStore:
    """Read/write the Upstox token to a JSON file."""

    def __init__(self, path: Path = DEFAULT_TOKEN_PATH) -> None:
        self._path = path

    def load(self) -> StoredToken | None:
        if not self._path.exists():
            return None
        data = json.loads(self._path.read_text())
        return StoredToken(**data)

    def save(self, token: StoredToken) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(asdict(token), indent=2))

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)
