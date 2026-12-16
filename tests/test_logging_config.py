"""Tests for logging configuration."""

from __future__ import annotations

import logging

import structlog

from backend.logging_config import configure_logging


def test_configure_logging_respects_warning_level(capsys) -> None:
    structlog.reset_defaults()
    configure_logging("WARNING")
    log = structlog.get_logger("test_level")
    log.info("should_not_appear")
    log.warning("should_appear")

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "should_not_appear" not in combined
    assert "should_appear" in combined
    # Restore INFO defaults for subsequent tests.
    structlog.reset_defaults()
    configure_logging("INFO")
    logging.getLogger().setLevel(logging.INFO)
