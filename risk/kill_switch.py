"""Independent kill switch for emergency trading halts.

Provides an out-of-band, deterministic circuit breaker that blocks all new
entries regardless of strategy signals or autonomous agent requests. When backed
by a file path, an external operator or watchdog process can engage the kill
switch without touching the running engine, and the engine checks the persisted
state before any new order. Fail-safe: corrupt/unreadable kill-switch files keep
entries blocked until explicitly inspected and reset.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_KILL_SWITCH_PATH = Path(".state/kill_switch.json")


@dataclass(slots=True, frozen=True)
class KillSwitchStatus:
    engaged: bool
    reason: str = ""
    triggered_by: str = ""
    triggered_at: datetime | None = None
    flatten_positions: bool = False


class KillSwitch:
    """Thread/process-resilient kill switch backed by optional JSON persistence."""

    def __init__(self, file_path: Path | None = None) -> None:
        self._file_path = file_path
        self._status = KillSwitchStatus(engaged=False)
        if self._file_path is not None and self._file_path.exists():
            self._status = self._read_file(self._file_path)

    @property
    def file_path(self) -> Path | None:
        return self._file_path

    def engage(
        self,
        reason: str,
        *,
        triggered_by: str = "operator",
        flatten_positions: bool = False,
        now: datetime | None = None,
    ) -> KillSwitchStatus:
        """Engage the kill switch and persist atomically if file-backed."""
        ts = now or datetime.now(UTC)
        status = KillSwitchStatus(
            engaged=True,
            reason=reason,
            triggered_by=triggered_by,
            triggered_at=ts,
            flatten_positions=flatten_positions,
        )
        self._status = status
        if self._file_path is not None:
            self._write_file(self._file_path, status)
        return status

    def disengage(
        self,
        *,
        authorized_by: str = "operator",
        reason: str = "",
        now: datetime | None = None,
    ) -> KillSwitchStatus:
        """Reset the kill switch after operator review."""
        ts = now or datetime.now(UTC)
        status = KillSwitchStatus(
            engaged=False,
            reason=reason,
            triggered_by=authorized_by,
            triggered_at=ts,
            flatten_positions=False,
        )
        self._status = status
        if self._file_path is not None:
            self._write_file(self._file_path, status)
        return status

    def status(self) -> KillSwitchStatus:
        """Return the latest status, reloading file-backed external updates."""
        if self._file_path is not None and self._file_path.exists():
            self._status = self._read_file(self._file_path)
        return self._status

    def is_engaged(self) -> bool:
        """Return True when the kill switch is engaged (or file is corrupt)."""
        if self._status.engaged:
            return True
        if self._file_path is not None and self._file_path.exists():
            self._status = self._read_file(self._file_path)
            return self._status.engaged
        return False

    @staticmethod
    def _read_file(path: Path) -> KillSwitchStatus:
        try:
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict):
                return KillSwitchStatus(
                    engaged=True,
                    reason="corrupt_kill_switch_file",
                    triggered_by="failsafe",
                )
            raw_ts = raw.get("triggered_at")
            ts: datetime | None = None
            if isinstance(raw_ts, str) and raw_ts:
                try:
                    ts = datetime.fromisoformat(raw_ts)
                except ValueError:
                    ts = None
            return KillSwitchStatus(
                engaged=bool(raw.get("engaged", False)),
                reason=str(raw.get("reason", "")),
                triggered_by=str(raw.get("triggered_by", "")),
                triggered_at=ts,
                flatten_positions=bool(raw.get("flatten_positions", False)),
            )
        except Exception:
            # Fail-safe closed if an external control file exists but cannot be parsed.
            return KillSwitchStatus(
                engaged=True,
                reason="corrupt_kill_switch_file",
                triggered_by="failsafe",
            )

    @staticmethod
    def _write_file(path: Path, status: KillSwitchStatus) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "engaged": status.engaged,
            "reason": status.reason,
            "triggered_by": status.triggered_by,
            "triggered_at": (
                status.triggered_at.isoformat() if status.triggered_at is not None else None
            ),
            "flatten_positions": status.flatten_positions,
        }
        tmp_path = path.with_name(f".{path.name}.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2))
        os.replace(tmp_path, path)
