"""Tests for setup_config.py and config integration with export_model, check_model, viewer_html."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import ezdxf
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "examples"))

from build_example_room import build_example
from check_model import check_model
from export_model import main as export_main
from setup_config import (
    config_exists,
    find_project_config_path,
    load_config,
    main as setup_main,
    reset_config,
    save_config,
)


def test_default_unconfigured_state(tmp_path: Path):
    assert not config_exists(start_dir=tmp_path)
    cfg = load_config(start_dir=tmp_path)
    assert cfg["configured"] is False
    assert cfg["units"] == "ft"
    assert cfg["default_targets"] == ["ease5"]
    assert cfg["sources"] == []
    assert cfg["project_path"] is None


def test_global_save_load_alias_normalization_and_partial_preserve(tmp_path: Path):
    saved = save_config(units="m", default_targets="fulcrum-one,venue-synthesis,sketchup,fulcrum")
    assert saved.is_file()
    assert config_exists(start_dir=tmp_path)

    cfg = load_config(start_dir=tmp_path)
    assert cfg["configured"] is True
    assert cfg["units"] == "m"
    assert cfg["default_targets"] == ["fulcrum", "jbl", "universal"]

    # Partial update preserves default_targets
    save_config(units="ft")
    cfg2 = load_config(start_dir=tmp_path)
    assert cfg2["units"] == "ft"
    assert cfg2["default_targets"] == ["fulcrum", "jbl", "universal"]

    # Partial update preserves units and keeps distinct ease-focus-3 preset
    save_config(default_targets=["mapp", "focus3"])
    cfg3 = load_config(start_dir=tmp_path)
    assert cfg3["units"] == "ft"
    assert cfg3["default_targets"] == ["mapp3d", "ease-focus-3"]

    # Standalone fc3 target is accepted and normalized
    save_config(default_targets=["ease-focus-fc3"])
    cfg4 = load_config(start_dir=tmp_path)
    assert cfg4["default_targets"] == ["fc3"]


def test_project_config_override_in_ancestor_directory(tmp_path: Path):
    save_config(units="ft", default_targets=["ease5", "fulcrum"])

    proj_root = tmp_path / "venue_project"
    sub = proj_root / "Working" / "EASE Model"
    sub.mkdir(parents=True)

    proj_cfg = proj_root / ".venue-modeler.json"
    proj_cfg.write_text(json.dumps({"units": "m"}) + "\n", encoding="utf-8")

    found = find_project_config_path(sub)
    assert found == proj_cfg.resolve()

    cfg = load_config(start_dir=sub)
    assert cfg["configured"] is True
    assert cfg["units"] == "m"  # overridden by project
    assert cfg["default_targets"] == ["ease5", "fulcrum"]  # inherited from global
    assert len(cfg["sources"]) == 2
    assert cfg["project_path"] == str(proj_cfg.resolve())


def test_validation_errors_on_invalid_units_targets_and_json(tmp_path: Path):
    with pytest.raises(ValueError, match="Invalid units"):
        save_config(units="yd")

    with pytest.raises(ValueError, match="Unknown target"):
        save_config(default_targets="ease5,not-a-target")

    with pytest.raises(ValueError, match="At least one default target"):
        save_config(default_targets=" , ")

    bad = tmp_path / ".venue-modeler.json"
    bad.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="Malformed JSON"):
        load_config(start_dir=tmp_path)


def test_cli_set_show_project_and_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert setup_main(["--units", "m", "--targets", "ease5,jbl,sketchup", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["configured"] is True
    assert out["units"] == "m"
    assert out["default_targets"] == ["ease5", "jbl", "universal"]

    assert setup_main(["--show", "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["units"] == "m"

    assert setup_main(["--project", "--units", "ft", "--json"]) == 0
    proj_out = json.loads(capsys.readouterr().out)
    assert proj_out["units"] == "ft"
    assert proj_out["default_targets"] == ["ease5", "jbl", "universal"]
    assert (tmp_path / ".venue-modeler.json").is_file()

    assert setup_main(["--project", "--reset", "--json"]) == 0
    reset_proj = json.loads(capsys.readouterr().out)
    assert reset_proj["reset"] is True
    assert not (tmp_path / ".venue-modeler.json").is_file()

    assert reset_config() is not None
    assert not config_exists(start_dir=tmp_path)


def test_export_model_respects_config_and_cli_overrides(tmp_path: Path):
    src = build_example(tmp_path)
    save_config(units="m", default_targets=["fulcrum", "jbl"])

    # Omitting --targets and --units uses config (m + fulcrum,jbl)
    out_dir = tmp_path / "exp_cfg"
    assert export_main([str(src), "--out-dir", str(out_dir)]) == 0
    ful_p = out_dir / "example_gabled_room_fulcrum.dxf"
    jbl_p = out_dir / "example_gabled_room_jbl.dxf"
    assert ful_p.is_file() and jbl_p.is_file()
    for p in (ful_p, jbl_p):
        doc = ezdxf.readfile(str(p))
        assert doc.header["$INSUNITS"] == 6  # meters
        assert doc.header["$MEASUREMENT"] == 1

    # ease5 canonical invariant ALWAYS stays inches even when config units == 'm'
    out_ease = tmp_path / "exp_ease"
    assert export_main([str(src), "--targets", "ease5", "--out-dir", str(out_ease)]) == 0
    ease_doc = ezdxf.readfile(str(out_ease / "example_gabled_room_ease5.dxf"))
    assert ease_doc.header["$INSUNITS"] == 1  # inches

    # Explicit --units ft overrides config units == 'm'
    out_ft = tmp_path / "exp_ft"
    assert export_main([str(src), "--targets", "fulcrum", "--units", "ft", "--out-dir", str(out_ft)]) == 0
    ft_doc = ezdxf.readfile(str(out_ft / "example_gabled_room_fulcrum.dxf"))
    assert ft_doc.header["$INSUNITS"] == 2  # feet


def test_check_model_and_viewer_html_use_configured_units(tmp_path: Path):
    src = build_example(tmp_path)
    save_config(units="m", default_targets=["ease5"])

    html_out = tmp_path / "metric_viewer.html"
    report = check_model(src, html_path=html_out)
    assert report.passed
    assert html_out.is_file()

    text = html_out.read_text(encoding="utf-8")
    assert '"units":"m"' in text
    assert 'let unitMode = (DATA.units === "m") ? "m" : "ft";' in text
    assert 'btnUnits.textContent = unitMode === "ft" ? "ft-in" : "m";' in text

    # Validate inline script JS syntax if node is installed
    node = shutil.which("node")
    if node:
        scripts = re.findall(r"<script(?![^>]*application/json)[^>]*>(.*?)</script>", text, re.DOTALL)
        assert scripts
        js_file = tmp_path / "viewer_check.js"
        js_file.write_text(scripts[0], encoding="utf-8")
        res = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"Viewer JS syntax error:\n{res.stderr}"

    # Explicit display_units override beats config
    html_ft = tmp_path / "imperial_viewer.html"
    check_model(src, html_path=html_ft, display_units="ft")
    assert '"units":"ft"' in html_ft.read_text(encoding="utf-8")


def test_oda_config_permissions_masking_project_guard_and_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    import stat

    monkeypatch.chdir(tmp_path)

    # Refuse saving bearer token in a project-local file
    with pytest.raises(ValueError, match="Refusing to save oda_converter_token"):
        save_config(project=True, oda_token="should-fail")

    # Save global URL + token -> file mode 0600, masked in --show --json
    assert setup_main([
        "--oda-url", "https://oda.example.test/",
        "--oda-token", "super-secret-oda-tok",
        "--json",
    ]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["oda_converter_url"] == "https://oda.example.test"
    assert out["oda_converter_token_set"] is True
    assert out["oda_converter_token"] == "***"
    assert out["configured"] is False  # ODA-only config must not skip first-run units/targets setup
    assert "super-secret-oda-tok" not in json.dumps(out)

    import os

    cfg_file = Path(out["global_path"])
    if os.name != "nt":
        mode = stat.S_IMODE(cfg_file.stat().st_mode)
        assert mode == 0o600

    # --reveal-secrets exposes raw token when explicitly requested
    assert setup_main(["--show", "--reveal-secrets", "--json"]) == 0
    rev = json.loads(capsys.readouterr().out)
    assert rev["oda_converter_token"] == "super-secret-oda-tok"

    # --clear-oda removes both keys while preserving units/default_targets
    assert setup_main(["--clear-oda", "--json"]) == 0
    cleared = json.loads(capsys.readouterr().out)
    assert cleared["oda_converter_url"] is None
    assert cleared["oda_converter_token_set"] is False
    assert "oda_converter_token" not in cleared
    assert cleared["units"] == "ft"
    assert cleared["default_targets"] == ["ease5"]


def test_oda_url_validation_and_token_cleared_on_origin_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    from setup_config import load_config, normalize_oda_url

    monkeypatch.chdir(tmp_path)

    # Reject insecure non-loopback http://, credentials in URL, missing host
    for bad in ("http://remote.example.com", "https://user:pass@oda.example.com", "https://", "https://oda.example.com?x=1"):
        with pytest.raises(ValueError):
            normalize_oda_url(bad)

    # Allow https:// and loopback http://
    assert normalize_oda_url("https://oda.example.com/") == "https://oda.example.com"
    assert normalize_oda_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"
    assert normalize_oda_url("http://localhost:8080") == "http://localhost:8080"

    # Changing saved URL origin without a new token clears the stale token
    save_config(oda_url="https://one.example.test", oda_token="tok-one")
    assert load_config()["oda_converter_token_set"] is True
    save_config(oda_url="https://two.example.test")
    changed = load_config()
    assert changed["oda_converter_url"] == "https://two.example.test"
    assert changed["oda_converter_token_set"] is False

    # Project-local oda_converter_url is ignored so repos cannot redirect CAD uploads
    save_config(oda_url="https://global.example.test", oda_token="global-tok")
    (tmp_path / ".venue-modeler.json").write_text(
        json.dumps({"oda_converter_url": "https://other.example.test"}),
        encoding="utf-8",
    )
    merged = load_config(start_dir=tmp_path)
    assert merged["oda_converter_url"] == "https://global.example.test"
    assert merged["oda_converter_token_set"] is True

    # --check-oda --json runs cleanly with zero live network call when unconfigured
    (tmp_path / ".venue-modeler.json").unlink()
    save_config(clear_oda=True)
    setup_main(["--check-oda", "--json"])
    info = json.loads(capsys.readouterr().out)
    assert "active_backend" in info and "oda_mode" in info and info["remote_url"] is None


def test_oda_token_stdin_project_url_and_local_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Test --oda-token-stdin, project-local oda_converter_url consistency, and ODA_MODE=local."""
    import io
    from ease_cad import _read_oda_config_fallback
    from setup_config import check_oda_status

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO("stdin-secret-token\n"))
    assert setup_main(["--oda-url", "https://global.example.test", "--oda-token-stdin", "--json"]) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["oda_converter_token_set"] is True
    assert saved["oda_converter_token"] == "***"

    # Refusing to save oda_converter_url into project-local config
    with pytest.raises(ValueError, match="oda_converter_url"):
        save_config(project=True, oda_url="https://project.example.test")

    # Even if manually written into .venue-modeler.json, both check_oda_status and ease_cad ignore it
    # (and never pair ODA_CONVERTER_TOKEN from env with an untrusted project file).
    (tmp_path / ".venue-modeler.json").write_text(
        json.dumps({"oda_converter_url": "https://project.example.test"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ODA_CONVERTER_TOKEN", "env-only-secret")
    monkeypatch.delenv("ODA_CONVERTER_URL", raising=False)
    ec_url, ec_tok = _read_oda_config_fallback(start_dir=tmp_path)
    assert ec_url == "https://global.example.test"
    assert ec_tok == "stdin-secret-token"
    status_proj = check_oda_status(start_dir=tmp_path)
    assert status_proj["remote_url"] == "https://global.example.test"
    assert status_proj["remote_source"] == "global_config"

    # Also verify with NO global config at all: project URL alone never triggers remote ODA
    save_config(clear_oda=True)
    ec_url2, ec_tok2 = _read_oda_config_fallback(start_dir=tmp_path)
    assert ec_url2 == "" and ec_tok2 == ""
    monkeypatch.delenv("ODA_CONVERTER_TOKEN", raising=False)

    # ODA_MODE=local skips remote URL validation even if ODA_CONVERTER_URL is invalid
    monkeypatch.setenv("ODA_MODE", "local")
    monkeypatch.setenv("ODA_CONVERTER_URL", "http://insecure.example.test")
    status = check_oda_status(start_dir=tmp_path)
    assert status["oda_mode"] == "local"
    assert status["remote_url"] is None


def test_check_oda_status_http_health_and_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Test check_oda_status against 200, 503, unreachable, ODA_MODE=remote + disabled URL, and invalid mode."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from setup_config import check_oda_status

    state = {"status": 200, "body": b'{"ok":true}'}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(state["body"])

        def log_message(self, format, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setenv("ODA_CONVERTER_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("ODA_MODE", "auto")
        ok_res = check_oda_status(start_dir=tmp_path)
        assert ok_res["ok"] is True
        assert ok_res["active_backend"] == "remote"
        assert ok_res["remote_health"] == "ok"

        state["status"] = 503
        state["body"] = b'{"error":"ODA token unset"}'
        deg_res = check_oda_status(start_dir=tmp_path)
        assert deg_res["ok"] is False
        assert deg_res["remote_health"] == "http_503"
        assert "ODA token unset" in (deg_res["remote_error"] or "")

        # Unreachable port
        monkeypatch.setenv("ODA_CONVERTER_URL", "http://127.0.0.1:1")
        unreach = check_oda_status(timeout_s=1.0, start_dir=tmp_path)
        assert unreach["ok"] is False
        assert unreach["remote_health"] == "unreachable"

        # ODA_MODE=remote with ODA_CONVERTER_URL="" explicitly disabled
        monkeypatch.setenv("ODA_MODE", "remote")
        monkeypatch.setenv("ODA_CONVERTER_URL", "")
        rem_disabled = check_oda_status(start_dir=tmp_path)
        assert rem_disabled["ok"] is False
        assert rem_disabled["active_backend"] == "none"
        assert "disabled" in rem_disabled["remote_source"]

        # Invalid ODA_MODE raises ValueError
        monkeypatch.setenv("ODA_MODE", "bogus")
        with pytest.raises(ValueError, match="Invalid ODA_MODE"):
            check_oda_status(start_dir=tmp_path)
    finally:
        srv.shutdown()
        srv.server_close()



