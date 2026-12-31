# Self-Hosting Headless ODA File Converter (Docker / Railway)

By default, this skill runs **100% locally** and calls your installed desktop copy of ODA File Converter when converting `.dxf ↔ .dwg`. On macOS, desktop ODA briefly opens a GUI window during each conversion, which can interrupt background work.

If you want silent, headless `.dxf ↔ .dwg` conversion in the background, you can run ODA File Converter inside a **private Linux container** (locally in Docker, on a homelab server, or as a private Railway service) using Qt's offscreen platform (`QT_QPA_PLATFORM=offscreen`), and point this skill at it via two environment variables.

> [!IMPORTANT]
> **Privacy & NDA notice:** Architectural DWGs often belong to clients under NDA (unannounced buildings, churches, schools, corporate campuses). Always host this container on **your own private instance** with a strong bearer token — never expose it as an unauthenticated or shared public endpoint.
>
> **Licensing note:** ODA File Converter is free for individual desktop use. Check [Open Design Alliance](https://www.opendesign.com/guestfiles/oda_file_converter) terms before hosting it for anyone other than yourself.

---

## Ready-to-Deploy Railway Package (`deploy/oda-railway/`)

This repository includes a ready-to-deploy, zero-binary container package at [`deploy/oda-railway/`](../deploy/oda-railway/) (`Dockerfile`, `server.py`, `railway.toml`, `README.md`) that downloads the official Linux ODA `.deb` at Docker build time, runs with `QT_QPA_PLATFORM=offscreen` (with automatic `xvfb-run -a` fallback), and fails closed (`HTTP 503`) unless `ODA_CONVERTER_TOKEN` is set.

## Client Configuration

Save your private endpoint and bearer token once in `~/.config/acoustic-venue-model/config.json` (written with mode `0600`, masked in `--show` output):

```bash
python scripts/setup_config.py \
  --oda-url "https://your-private-oda.up.railway.app" \
  --oda-token "replace-with-a-long-random-secret"
```

Or pass them as shell environment variables (env vars always override `config.json`):

```bash
export ODA_CONVERTER_URL="https://your-private-oda.up.railway.app"
export ODA_CONVERTER_TOKEN="replace-with-a-long-random-secret"
```

When neither `ODA_CONVERTER_URL` nor `oda_converter_url` is set (the default), zero network requests are made and the toolkit uses local ODA File Converter as before.

### HTTP Contract

- `POST /convert?from=dxf&to=dwg&version=ACAD2018` (or `from=dwg&to=dxf`)
- Request headers:
  - `Content-Type: application/octet-stream`
  - `X-Filename: model.dxf`
  - `Authorization: Bearer <ODA_CONVERTER_TOKEN>` (sent when `ODA_CONVERTER_TOKEN` is set)
- Request body: raw `.dxf` or `.dwg` bytes
- Response: HTTP `200` with converted raw `.dwg` or `.dxf` bytes

---

## Minimal Container Recipe (`Dockerfile` + `server.py`)

Download the Linux `.deb` package from [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) into the same folder as these two files (rename or match `ODAFileConverter_*.deb`).

### `server.py`

```python
import hmac
import os
import shutil
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ODA_BIN = os.environ.get("ODA_FILE_CONVERTER", "/usr/bin/ODAFileConverter")
API_TOKEN = os.environ.get("ODA_CONVERTER_TOKEN", "")
MAX_BYTES = 100 * 1024 * 1024  # 100 MB safety cap


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            return
        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/convert":
            self.send_error(404)
            return

        if API_TOKEN:
            auth = self.headers.get("Authorization", "")
            expected = f"Bearer {API_TOKEN}"
            if not hmac.compare_digest(auth, expected):
                self.send_error(401, "Unauthorized")
                return

        qs = parse_qs(parsed.query)
        src_fmt = (qs.get("from", [""])[0] or "").lower()
        dst_fmt = (qs.get("to", [""])[0] or "").lower()
        version = (qs.get("version", ["ACAD2018"])[0] or "ACAD2018").upper()

        if src_fmt not in ("dxf", "dwg") or dst_fmt not in ("dxf", "dwg"):
            self.send_error(400, "from/to must be dxf or dwg")
            return
        if version not in ("ACAD2010", "ACAD2013", "ACAD2018"):
            self.send_error(400, "unsupported version")
            return

        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BYTES:
            self.send_error(400, "invalid Content-Length")
            return
        payload = self.rfile.read(length)

        with tempfile.TemporaryDirectory(prefix="oda_") as tmp:
            in_dir = Path(tmp) / "in"
            out_dir = Path(tmp) / "out"
            in_dir.mkdir()
            out_dir.mkdir()
            in_file = in_dir / f"model.{src_fmt}"
            in_file.write_bytes(payload)

            env = os.environ.copy()
            env["QT_QPA_PLATFORM"] = "offscreen"
            cmd = [
                ODA_BIN,
                str(in_dir),
                str(out_dir),
                version,
                dst_fmt.upper(),
                "0",
                "1",
                f"*.{src_fmt}",
            ]
            res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
            out_file = out_dir / f"model.{dst_fmt}"
            if res.returncode != 0 or not out_file.is_file():
                msg = (res.stderr or res.stdout or "ODA failed").encode("utf-8", errors="replace")
                self.send_response(500)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return

            data = out_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Headless ODA server listening on :{port}", flush=True)
    server.serve_forever()
```

### `Dockerfile`

```dockerfile
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    QT_QPA_PLATFORM=offscreen

# Runtime libraries commonly required by Qt5/ODA File Converter on headless Linux
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 \
      libgl1 \
      libegl1 \
      libxcb1 \
      libxcb-xinerama0 \
      libxcb-cursor0 \
      libxcb-icccm4 \
      libxcb-image0 \
      libxcb-keysyms1 \
      libxcb-randr0 \
      libxcb-render-util0 \
      libxcb-shape0 \
      libxkbcommon-x11-0 \
      libfontconfig1 \
      libfreetype6 \
      libdbus-1-3 \
      xvfb \
    && rm -rf /var/lib/apt/lists/*

# Copy the Linux .deb downloaded from opendesign.com into the build context
COPY ODAFileConverter_*.deb /tmp/oda.deb
RUN dpkg -i /tmp/oda.deb || apt-get -f install -y && rm -f /tmp/oda.deb

WORKDIR /app
COPY server.py /app/server.py

EXPOSE 8080
CMD ["python3", "/app/server.py"]
```

---

## Deploying to Railway

1. Create a **new private Railway project** and add this folder (`Dockerfile`, `server.py`, and the downloaded Linux `.deb`).
2. Set Railway variables:
   - `ODA_CONVERTER_TOKEN`: a strong random token (`openssl rand -hex 32`)
   - `QT_QPA_PLATFORM`: `offscreen`
3. Generate a service domain (or keep it on a private Tailscale/VPN network) and set `ODA_CONVERTER_URL` and `ODA_CONVERTER_TOKEN` on your laptop.
4. Test with a quick health check:
   ```bash
   curl -fsS "$ODA_CONVERTER_URL/health"
   ```
5. If a Linux ODA build complains about missing X11 display inside `offscreen`, wrap `ODA_BIN` with `xvfb-run -a` inside `server.py`.

## Running Locally in Docker Instead (Zero Cloud)

```bash
docker build -t headless-oda .
docker run --rm -p 127.0.0.1:8080:8080 -e ODA_CONVERTER_TOKEN=devtoken headless-oda
export ODA_CONVERTER_URL="http://127.0.0.1:8080"
export ODA_CONVERTER_TOKEN="devtoken"
```
