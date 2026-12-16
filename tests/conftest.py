"""Global test isolation fixtures.

Prevents host environment variables, `.env`, `.secrets/`, `.state/`, and
`.experiments/` in the repository root from leaking into unit tests regardless
of the working directory from which `pytest` is invoked.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.config import get_settings

_ISOLATED_ENV_PREFIXES = ("UPSTOX_", "POSTGRES_", "REDIS_", "RISK_", "EXECUTION_")
_ISOLATED_ENV_KEYS = ("INITIAL_CAPITAL", "APP_ENV", "LOG_LEVEL")


@pytest.fixture(autouse=True)
def _isolate_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for env_key in list(os.environ):
        if env_key.startswith(_ISOLATED_ENV_PREFIXES) or env_key in _ISOLATED_ENV_KEYS:
            monkeypatch.delenv(env_key, raising=False)

    get_settings.cache_clear()
