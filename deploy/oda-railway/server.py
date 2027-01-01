"""Headless ODA File Converter HTTP server for Docker / Railway (stdlib-only).

Endpoints:
  GET  /health
  POST /convert?from=<dxf|dwg>&to=<dxf|dwg>&version=<ACAD2010|ACAD2013|ACAD2018>
       Header: Authorization: Bearer <ODA_CONVERTER_TOKEN>
       Body:   raw .dxf or .dwg bytes
       Returns 200 application/octet-stream with converted bytes.
"""

from __future__ import annotations

import errno
import glob
import hmac
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

API_TOKEN = os.environ.get("ODA_CONVERTER_TOKEN", "").strip()
REQUIRE_TOKEN = os.environ.get("REQUIRE_TOKEN", "1").strip().lower() not in ("0", "false", "no")
MAX_BYTES = int(os.environ.get("MAX_BYTES", str(100 * 1024 * 1024)))
CONVERT_TIMEOUT_S = int(os.environ.get("CONVERT_TIMEOUT_S", "120"))
MAX_CONCURRENT = max(1, int(os.environ.get("ODA_MAX_CONCURRENT", "2")))
MAX_UPLOADS = max(MAX_CONCURRENT, int(os.environ.get("ODA_MAX_UPLOADS", str(MAX_CONCURRENT * 2))))
QUEUE_TIMEOUT_S = max(0.0, float(os.environ.get("ODA_QUEUE_TIMEOUT_S", "10")))
READ_TIMEOUT_S = max(1.0, float(os.environ.get("ODA_READ_TIMEOUT_S", "30")))
UPLOAD_TIMEOUT_S = max(READ_TIMEOUT_S, float(os.environ.get("ODA_UPLOAD_TIMEOUT_S", "120")))
STREAM_CHUNK_BYTES = 1024 * 1024
ALLOWED_FORMATS = ("dxf", "dwg")
ALLOWED_VERSIONS = ("ACAD2010", "ACAD2013", "ACAD2018")

_UPLOAD_SEM = threading.BoundedSemaphore(MAX_UPLOADS)
_CONVERT_SEM = threading.BoundedSemaphore(MAX_CONCURRENT)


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


def _run_proc_with_timeout(
    cmd: list[str],
    env: dict[str, str],
    timeout_s: float,
) -> subprocess.CompletedProcess[str]:
    """Run a command in its own process group so timeout kills Xvfb/ODA children."""
    if timeout_s <= 0:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=0)
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _run_oda(
    oda_bin: str,
    in_dir: Path,
    out_dir: Path,
    src_fmt: str,
    dst_fmt: str,
    version: str,
) -> subprocess.CompletedProcess[str]:
    """Run ODA offscreen first, falling back to xvfb-run within one shared deadline."""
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
    deadline = time.monotonic() + CONVERT_TIMEOUT_S

    env_offscreen = os.environ.copy()
    env_offscreen["QT_QPA_PLATFORM"] = "offscreen"
    res = _run_proc_with_timeout(base_cmd, env_offscreen, max(0.01, deadline - time.monotonic()))
    if res.returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
        return res

    xvfb = shutil.which("xvfb-run")
    remaining = deadline - time.monotonic()
    if not xvfb or remaining <= 0.1:
        return res

    # Clean partial output before retrying under virtual X11 display
    if out_file.exists():
        out_file.unlink()
    env_xcb = os.environ.copy()
    env_xcb["QT_QPA_PLATFORM"] = "xcb"
    return _run_proc_with_timeout([xvfb, "-a", *base_cmd], env_xcb, remaining)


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
        if REQUIRE_TOKEN and not API_TOKEN:
            self._send_json(503, {"status": "error", "error": "ODA_CONVERTER_TOKEN required but unset"})
            return
        oda_bin = find_oda_binary()
        if not oda_bin:
            self._send_json(503, {"status": "error", "error": "ODAFileConverter binary not found"})
            return
        self._send_json(200, {"status": "ok"})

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
        if src_fmt == dst_fmt:
            self._send_text(400, "Query parameters 'from' and 'to' must differ.")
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

        try:
            self.connection.settimeout(READ_TIMEOUT_S)
        except OSError:
            pass

        upload_sem = _UPLOAD_SEM
        if not upload_sem.acquire(timeout=QUEUE_TIMEOUT_S):
            self._send_text(429, "Server busy: too many concurrent uploads. Retry shortly.")
            return

        upload_released = False
        try:
            with tempfile.TemporaryDirectory(prefix="oda_") as tmp:
                in_dir = Path(tmp) / "in"
                out_dir = Path(tmp) / "out"
                in_dir.mkdir()
                out_dir.mkdir()
                in_file = in_dir / f"model.{src_fmt}"
                out_file = out_dir / f"model.{dst_fmt}"

                # Stream request body directly to disk BEFORE acquiring conversion semaphore
                # so slow uploads do not tie up active ODA conversion slots.
                remaining = length
                upload_deadline = time.monotonic() + UPLOAD_TIMEOUT_S
                try:
                    fh = in_file.open("wb")
                except OSError as exc:
                    code = 507 if exc.errno == errno.ENOSPC else 500
                    msg = "Insufficient storage for upload." if code == 507 else "Failed to stage upload."
                    self._send_text(code, msg)
                    return

                with fh:
                    while remaining > 0:
                        if time.monotonic() > upload_deadline:
                            self._send_text(408, "Upload timed out.")
                            return
                        try:
                            chunk = self.rfile.read(min(STREAM_CHUNK_BYTES, remaining))
                        except (socket.timeout, TimeoutError):
                            self._send_text(408, "Timed out reading request body.")
                            return
                        except OSError:
                            self._send_text(400, "Connection error while reading request body.")
                            return
                        if not chunk:
                            break
                        try:
                            fh.write(chunk)
                        except OSError as exc:
                            code = 507 if exc.errno == errno.ENOSPC else 500
                            msg = "Insufficient storage for upload." if code == 507 else "Failed to stage upload."
                            self._send_text(code, msg)
                            return
                        remaining -= len(chunk)

                if remaining != 0:
                    self._send_text(400, "Incomplete request body.")
                    return

                upload_sem.release()
                upload_released = True

                sem = _CONVERT_SEM
                acquired = sem.acquire(timeout=QUEUE_TIMEOUT_S)
                if not acquired:
                    self._send_text(429, "Server busy: too many concurrent conversions. Retry shortly.")
                    return
                try:
                    try:
                        res = _run_oda(oda_bin, in_dir, out_dir, src_fmt, dst_fmt, version)
                    except subprocess.TimeoutExpired:
                        self._send_text(504, f"ODA conversion timed out after {CONVERT_TIMEOUT_S}s.")
                        return

                    if res.returncode != 0 or not out_file.is_file() or out_file.stat().st_size == 0:
                        diag = (res.stderr or res.stdout or f"ODA exited {res.returncode} with no output").strip()
                        print(f"[oda-server] conversion failed ({src_fmt}->{dst_fmt}): {diag}", flush=True)
                        self._send_text(500, f"ODA conversion failed (exit {res.returncode}).")
                        return

                    out_size = out_file.stat().st_size
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(out_size))
                    self.end_headers()
                    with out_file.open("rb") as fh:
                        shutil.copyfileobj(fh, self.wfile, length=STREAM_CHUNK_BYTES)
                finally:
                    sem.release()
        except OSError as exc:
            code = 507 if exc.errno == errno.ENOSPC else 500
            msg = "Insufficient storage for upload." if code == 507 else "Failed to stage upload."
            self._send_text(code, msg)
        finally:
            if not upload_released:
                upload_sem.release()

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
