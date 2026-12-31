"""Shared pytest configuration — isolate tests from user's real config file."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point config env vars at a nonexistent temp path for every test."""
    fake_cfg = str(tmp_path / "_no_user_config.json")
    monkeypatch.setenv("VENUE_MODELER_CONFIG", fake_cfg)
    monkeypatch.setenv("ACOUSTIC_VENUE_CONFIG", fake_cfg)
