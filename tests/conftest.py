"""Shared pytest configuration — isolate tests from user's real config file."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Isolate tests from user config file, XDG dirs, project config, and live ODA env overrides."""
    fake_cfg = str(tmp_path / "_no_user_config.json")
    monkeypatch.setenv("VENUE_MODELER_CONFIG", fake_cfg)
    monkeypatch.setenv("ACOUSTIC_VENUE_CONFIG", fake_cfg)
    monkeypatch.chdir(tmp_path)
    for var in (
        "XDG_CONFIG_HOME",
        "ODA_CONVERTER_URL",
        "ODA_CONVERTER_TOKEN",
        "ODA_FILE_CONVERTER",
        "ODA_MODE",
        "ODA_CONVERT_TIMEOUT_S",
    ):
        monkeypatch.delenv(var, raising=False)
