"""Upstox OAuth 2.0 authorization-code flow.

Flow:
1. build_authorization_url() -> user opens it, logs in, approves.
2. Upstox redirects to the redirect URI with ``?code=...``.
3. exchange_code_for_token(code) -> access token (valid until ~03:30 IST next day).

Upstox does not issue a long-lived refresh token in this flow, so the token is
persisted and re-created via a fresh login when it expires.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx

from backend.config import UpstoxSettings
from broker.errors import AuthenticationError
from broker.token_store import StoredToken, TokenStore

AUTH_URL = "https://api.upstox.com/v2/login/authorization/dialog"
TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"

# Upstox tokens expire at ~03:30 IST. We store a conservative expiry to force
# re-auth slightly early rather than mid-request.
_IST_OFFSET = timedelta(hours=5, minutes=30)


class UpstoxAuth:
    def __init__(self, settings: UpstoxSettings, token_store: TokenStore | None = None) -> None:
        self._settings = settings
        self._store = token_store or TokenStore()

    def build_authorization_url(self, state: str = "upshot") -> str:
        """Return the URL the user must open to authorize the app."""
        params = {
            "client_id": self._settings.client_id,
            "redirect_uri": self._settings.redirect_uri,
            "response_type": "code",
            "state": state,
        }
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code_for_token(self, code: str) -> StoredToken:
        """Exchange an authorization code for an access token and persist it."""
        payload = {
            "code": code,
            "client_id": self._settings.client_id,
            "client_secret": self._settings.client_secret,
            "redirect_uri": self._settings.redirect_uri,
            "grant_type": "authorization_code",
        }
        headers = {"accept": "application/json",
                   "Content-Type": "application/x-www-form-urlencoded"}
        try:
            response = httpx.post(TOKEN_URL, data=payload, headers=headers, timeout=15.0)
            response.raise_for_status()
        except httpx.HTTPError as exc:  # pragma: no cover - network error path
            raise AuthenticationError(f"Token exchange failed: {exc}") from exc

        body = response.json()
        access_token = body.get("access_token")
        if not access_token:
            raise AuthenticationError(f"No access_token in response: {body}")

        token = StoredToken(
            access_token=access_token,
            expires_at=self._next_expiry().isoformat(),
        )
        self._store.save(token)
        return token

    def current_token(self) -> StoredToken | None:
        """Return a valid stored token, or None if missing/expired."""
        token = self._store.load()
        if token and token.is_valid():
            return token
        return None

    @staticmethod
    def _next_expiry(now: datetime | None = None) -> datetime:
        """Compute the next 03:30 IST boundary, returned in UTC."""
        now = now or datetime.now(UTC)
        ist_now = now + _IST_OFFSET
        expiry_ist = ist_now.replace(hour=3, minute=30, second=0, microsecond=0)
        if ist_now >= expiry_ist:
            expiry_ist = expiry_ist + timedelta(days=1)
        return expiry_ist - _IST_OFFSET
