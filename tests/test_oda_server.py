"""Unit tests for deploy/oda-railway/server.py HTTP handler (no live ODA binary required)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

SERVER_PATH = Path(__file__).resolve().parent.parent / "deploy" / "oda-railway" / "server.py"


def _load_server_module():
    spec = importlib.util.spec_from_file_location("oda_railway_server", SERVER_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _post(url: str, body: bytes, headers: dict[str, str]):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _get(url: str):
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_oda_server_auth_health_validation_and_convert(monkeypatch: pytest.MonkeyPatch):
    mod = _load_server_module()
    monkeypatch.setattr(mod, "find_oda_binary", lambda: "/fake/ODAFileConverter")
    monkeypatch.setattr(mod, "REQUIRE_TOKEN", True)
    monkeypatch.setattr(mod, "API_TOKEN", "")

    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        # Fail closed on /health and /convert when token is required but unset
        code, body = _get(f"{base}/health")
        assert code == 503
        assert json.loads(body)["status"] == "error"
        code, _ = _post(f"{base}/convert?from=dxf&to=dwg", b"abc", {})
        assert code == 503

        # Configure token -> /health 200, wrong token 401, same format 400
        monkeypatch.setattr(mod, "API_TOKEN", "topsecret")
        code, body = _get(f"{base}/health")
        assert code == 200
        health_json = json.loads(body)
        assert health_json["status"] == "ok"
        assert "oda_bin" not in health_json

        code, _ = _post(f"{base}/convert?from=dxf&to=dwg", b"abc", {"Authorization": "Bearer nope"})
        assert code == 401

        code, _ = _post(f"{base}/convert?from=dxf&to=dxf", b"abc", {"Authorization": "Bearer topsecret"})
        assert code == 400

        # Stub _run_oda to write valid DWG bytes
        def fake_run_oda(oda_bin, in_dir, out_dir, src_fmt, dst_fmt, version):
            (out_dir / f"model.{dst_fmt}").write_bytes(b"AC1032_OK")
            return subprocess.CompletedProcess([oda_bin], 0, "", "")

        monkeypatch.setattr(mod, "_run_oda", fake_run_oda)
        code, data = _post(f"{base}/convert?from=dxf&to=dwg", b"RAW_DXF", {"Authorization": "Bearer topsecret"})
        assert code == 200
        assert data == b"AC1032_OK"

        # Timeout maps to 504
        def slow_run_oda(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="oda", timeout=1)

        monkeypatch.setattr(mod, "_run_oda", slow_run_oda)
        code, _ = _post(f"{base}/convert?from=dxf&to=dwg", b"RAW_DXF", {"Authorization": "Bearer topsecret"})
        assert code == 504

        # Concurrency limit returns 429 when conversion semaphore is exhausted
        monkeypatch.setattr(mod, "QUEUE_TIMEOUT_S", 0.05)
        monkeypatch.setattr(mod, "_CONVERT_SEM", threading.BoundedSemaphore(1))
        mod._CONVERT_SEM.acquire()
        try:
            code, _ = _post(f"{base}/convert?from=dxf&to=dwg", b"RAW_DXF", {"Authorization": "Bearer topsecret"})
            assert code == 429
        finally:
            mod._CONVERT_SEM.release()

        # Upload admission limit returns 429 when upload semaphore is exhausted
        monkeypatch.setattr(mod, "_UPLOAD_SEM", threading.BoundedSemaphore(1))
        mod._UPLOAD_SEM.acquire()
        try:
            code, _ = _post(f"{base}/convert?from=dxf&to=dwg", b"RAW_DXF", {"Authorization": "Bearer topsecret"})
            assert code == 429
        finally:
            mod._UPLOAD_SEM.release()

        # Disk full (ENOSPC) during staging maps to 507, not 408
        import errno
        orig_open = Path.open

        def enospc_open(self, mode="r", *args, **kwargs):
            if "w" in mode and self.name.startswith("model."):
                raise OSError(errno.ENOSPC, "No space left on device")
            return orig_open(self, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", enospc_open)
        code, _ = _post(f"{base}/convert?from=dxf&to=dwg", b"RAW_DXF", {"Authorization": "Bearer topsecret"})
        assert code == 507
    finally:
        server.shutdown()
        server.server_close()
