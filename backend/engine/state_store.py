"""Persist and restore engine state for crash recovery.

State is written to JSON after every state change so a restart can resume with
the same open positions and cash. Simple and dependency-free; a DB-backed store
can replace this later (issue #8) behind the same interface.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from backend.engine.portfolio import Portfolio

DEFAULT_STATE_PATH = Path(".state/engine_state.json")


class StateStore:
    def __init__(self, path: Path = DEFAULT_STATE_PATH) -> None:
        self._path = path

    def save(self, portfolio: Portfolio) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_name(f".{self._path.name}.tmp")
        tmp_path.write_text(json.dumps(portfolio.to_dict(), indent=2))
        os.replace(tmp_path, self._path)

    def load(self) -> Portfolio | None:
        if not self._path.exists():
            return None
        data = json.loads(self._path.read_text())
        return Portfolio.from_dict(data)

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)
