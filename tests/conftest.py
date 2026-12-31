"""Shared pytest configuration — isolate tests from user's real config file."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point ACOUSTIC_VENUE_CONFIG at a nonexistent temp path for every test."""
    monkeypatch.setenv("ACOUSTIC_VENUE_CONFIG", str(tmp_path / "_no_user_config.json"))
