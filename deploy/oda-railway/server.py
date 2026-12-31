"""Headless ODA File Converter HTTP server for Docker / Railway (stdlib-only).

Endpoints:
  GET  /health
  POST /convert?from=<dxf|dwg>&to=<dxf|dwg>&version=<ACAD2010|ACAD2013|ACAD2018>
       Header: Authorization: Bearer <ODA_CONVERTER_TOKEN>
       Body:   raw .dxf or .dwg bytes
       Returns 200 application/octet-stream with converted bytes.
"""

from __future__ import annotations

import glob
import hmac
import json
import os
import shutil
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

API_TOKEN = os.environ.get("ODA_CONVERTER_TOKEN", "").strip()
REQUIRE_TOKEN = os.environ.get("REQUIRE_TOKEN", "1").strip().lower() not in ("0", "false", "no")
MAX_BYTES = int(os.environ.get("MAX_BYTES", str(100 * 1024 * 1024)))
CONVERT_TIMEOUT_S = int(os.environ.get("CONVERT_TIMEOUT_S", "120"))
ALLOWED_FORMATS = ("dxf", "dwg")
ALLOWED_VERSIONS = ("ACAD2010", "ACAD2013", "ACAD2018")


def find_oda_binary() -> Optional[str]:
    """Locate the installed Linux ODAFileConverter executable."""
    env_bin = os.environ.get("ODA_FILE_CONVERTER", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    which = shutil.which("ODAFileConverter")
    if which:
        return which

    for candidate in (
        "/usr/bin/ODAFileConverter",
        "/usr/local/bin/ODAFileConverter",
    ):
        if Path(candidate).is_file():
            return candidate

    for pattern in (
        "/usr/bin/ODAFileConverter*/ODAFileConverter",
        "/opt/ODAFileConverter*/ODAFileConverter",
    ):
        matches = sorted(glob.glob(pattern), reverse=True)
        for m in matches:
            if Path(m).is_file():
                return m
    return None


def _run_oda(
    oda_bin: str,
    in_dir: Path,
    out_dir: Path,
    src_fmt: str,
    dst_fmt: str,
    version: str,
) -> subprocess.CompletedProcess[str]:
    """Run ODA offscreen first, falling back to xvfb-run if available."""
    base_cmd = [
        oda_bin,
        str(in_dir),
        str(out_dir),
        version,
        dst_fmt.upper(),
        "0",
        "1",
        f"*.{src_fmt}",
    ]
    out_file = out_dir / f"model.{dst_fmt}"

    env_offscreen = os.environ.copy()
    env_offscreen["QT_QPA_PLATFORM"] = "offscreen"
    res = subprocess.run(
        base_cmd,
        env=env_offscreen,
        capture_output=True,
        text=True,
        timeout=CONVERT_TIMEOUT_S,
        check=False,
    )
    if res.returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
        return res

    xvfb = shutil.which("xvfb-run")
    if not xvfb:
        return res

    # Clean partial output before retrying under virtual X11 display
    if out_file.exists():
        out_file.unlink()
    env_xcb = os.environ.copy()
    env_xcb["QT_QPA_PLATFORM"] = "xcb"
    return subprocess.run(
        [xvfb, "-a", *base_cmd],
        env=env_xcb,
        capture_output=True,
        text=True,
        timeout=CONVERT_TIMEOUT_S,
        check=False,
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "headless-oda/1.0"

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, code: int, text: str) -> None:
        body = text.encode("utf-8", errors="replace")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/health":
            self._send_text(404, "Not found")
            return
        oda_bin = find_oda_binary()
        if not oda_bin:
            self._send_json(503, {"status": "error", "error": "ODAFileConverter binary not found"})
            return
        self._send_json(200, {"status": "ok", "oda_bin": oda_bin})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path != "/convert":
            self._send_text(404, "Not found")
            return

        if REQUIRE_TOKEN and not API_TOKEN:
            self._send_text(503, "Server misconfigured: ODA_CONVERTER_TOKEN is required but unset")
            return

        if API_TOKEN:
            auth = self.headers.get("Authorization", "")
            expected = f"Bearer {API_TOKEN}"
            if not hmac.compare_digest(auth.encode("utf-8"), expected.encode("utf-8")):
                self._send_text(401, "Unauthorized")
                return

        qs = parse_qs(parsed.query)
        src_fmt = (qs.get("from", [""])[0] or "").strip().lower()
        dst_fmt = (qs.get("to", [""])[0] or "").strip().lower()
        version = (qs.get("version", ["ACAD2018"])[0] or "ACAD2018").strip().upper()

        if src_fmt not in ALLOWED_FORMATS or dst_fmt not in ALLOWED_FORMATS:
            self._send_text(400, "Query parameters 'from' and 'to' must be 'dxf' or 'dwg'.")
            return
        if version not in ALLOWED_VERSIONS:
            self._send_text(400, f"Unsupported version '{version}'. Allowed: {', '.join(ALLOWED_VERSIONS)}.")
            return

        oda_bin = find_oda_binary()
        if not oda_bin:
            self._send_text(503, "ODAFileConverter binary not found on server.")
            return

        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            self._send_text(400, "Invalid Content-Length header.")
            return
        if length <= 0 or length > MAX_BYTES:
            self._send_text(400, f"Payload must be between 1 and {MAX_BYTES} bytes.")
            return

        payload = self.rfile.read(length)
        if len(payload) != length:
            self._send_text(400, "Incomplete request body.")
            return

        with tempfile.TemporaryDirectory(prefix="oda_") as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            in_dir.mkdir()
            out_dir.mkdir()
            in_file = in_dir / f"model.{src_fmt}"
            out_file = out_dir / f"model.{dst_fmt}"
            in_file.write_bytes(payload)

            try:
                res = _run_oda(oda_bin, in_dir, out_dir, src_fmt, dst_fmt, version)
            except subprocess.TimeoutExpired:
                self._send_text(504, f"ODA conversion timed out after {CONVERT_TIMEOUT_S}s.")
                return

            if res.returncode != 0 or not out_file.is_file() or out_file.stat().st_size == 0:
                diag = (res.stderr or res.stdout or f"ODA exited {res.returncode} with no output").strip()
                self._send_text(500, diag)
                return

            data = out_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def log_message(self, format: str, *args) -> None:
        # Log method, path, status without printing Authorization headers or secrets.
        print(f"[oda-server] {self.address_string()} - {format % args}", flush=True)


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    oda_bin = find_oda_binary()
    print(
        f"Headless ODA server listening on 0.0.0.0:{port} "
        f"(oda_bin={oda_bin or 'MISSING'}, require_token={REQUIRE_TOKEN})",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
