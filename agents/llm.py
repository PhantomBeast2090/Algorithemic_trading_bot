"""Lightweight optional LLM adapter with graceful offline degradation.

Deterministic Python always drives financial math, signals, backtests, and
risk limits. When configured, an OpenAI-compatible HTTP endpoint may assist with
research/diagnosis prose; if unavailable or unconfigured, the system continues
operating without error via ``NullLLMProvider`` and ``safe_llm_suggest``.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import httpx

from backend.logging_config import get_logger

log = get_logger("agents.llm")


class LLMUnavailableError(RuntimeError):
    """Raised when an external LLM endpoint fails, times out, or returns invalid JSON."""


@runtime_checkable
class LLMProvider(Protocol):
    """Minimal text-completion protocol for optional hypothesis/diagnosis synthesis."""

    provider_name: str

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 400,
    ) -> str:
        """Return completion text or raise ``LLMUnavailableError``."""
        ...


class NullLLMProvider:
    """Zero-dependency offline fallback used when no LLM provider is configured."""

    provider_name = "deterministic-null"

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 400,
    ) -> str:
        return ""


class OpenAICompatibleLLMProvider:
    """Lightweight HTTP client for local (e.g. Ollama) or cloud chat endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout_seconds: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout_seconds)
        self.provider_name = f"openai-compatible:{model}"

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 400,
    ) -> str:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self._model,
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            resp = self._client.post(
                f"{self._base_url}/chat/completions",
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
            body: dict[str, Any] = resp.json()
            choices = body.get("choices", [])
            if not isinstance(choices, list) or not choices:
                raise LLMUnavailableError("No choices in LLM response")
            content = choices[0].get("message", {}).get("content", "")
            return str(content).strip()
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise LLMUnavailableError(f"LLM completion failed: {exc}") from exc


def safe_llm_suggest(
    provider: LLMProvider | None,
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 400,
) -> str | None:
    """Query ``provider`` best-effort; return ``None`` if unavailable or failing."""
    if provider is None or isinstance(provider, NullLLMProvider):
        return None
    try:
        text = provider.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
        )
        cleaned = text.strip()
        return cleaned or None
    except LLMUnavailableError as exc:
        log.warning(
            "llm_provider_unavailable",
            provider=getattr(provider, "provider_name", "unknown"),
            error=str(exc),
        )
        return None
