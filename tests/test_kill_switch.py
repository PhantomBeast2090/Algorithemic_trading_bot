"""Tests for the independent KillSwitch."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from risk.kill_switch import KillSwitch


def test_in_memory_engage_and_disengage() -> None:
    ks = KillSwitch()
    assert not ks.is_engaged()

    status = ks.engage("manual_halt", triggered_by="risk_guard", flatten_positions=True)
    assert status.engaged is True
    assert status.reason == "manual_halt"
    assert status.flatten_positions is True
    assert ks.is_engaged() is True

    reset = ks.disengage(authorized_by="operator", reason="reviewed")
    assert reset.engaged is False
    assert ks.is_engaged() is False


def test_file_backed_external_engagement_and_corrupt_failsafe(tmp_path: Path) -> None:
    path = tmp_path / "kill_switch.json"
    engine_ks = KillSwitch(path)
    assert not engine_ks.is_engaged()

    # Simulate an external CLI/operator engaging the kill switch on disk.
    external_ks = KillSwitch(path)
    t0 = datetime(2026, 7, 17, 10, 0, tzinfo=UTC)
    external_ks.engage("external_cli", triggered_by="cli", flatten_positions=True, now=t0)

    assert engine_ks.is_engaged() is True
    st = engine_ks.status()
    assert st.reason == "external_cli"
    assert st.flatten_positions is True
    assert st.triggered_at == t0

    # Corrupt file must fail-safe closed (engaged=True).
    path.write_text("{not valid json")
    corrupt_ks = KillSwitch(path)
    assert corrupt_ks.is_engaged() is True
    assert corrupt_ks.status().reason == "corrupt_kill_switch_file"
