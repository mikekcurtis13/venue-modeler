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

Save your private endpoint and bearer token once in `~/.config/venue-modeler/config.json` (written with mode `0600`, masked in `--show` output). Use `--oda-token-prompt` so the token never enters shell history (or `--oda-token-stdin` for scripted setup):

```bash
venue-modeler setup \
  --oda-url "https://your-private-oda.up.railway.app" \
  --oda-token-prompt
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

## Deploying to Railway

1. Create a **new private Railway project** and deploy [`deploy/oda-railway/`](../deploy/oda-railway/) (`Dockerfile`, `server.py`, `railway.toml`).
2. Set Railway variables:
   - `ODA_CONVERTER_TOKEN`: a strong random token (`openssl rand -hex 32`) — the server fails closed (`HTTP 503`) on both `/health` and `/convert` if unset when `REQUIRE_TOKEN=1` (default)
   - `QT_QPA_PLATFORM`: `offscreen` (server automatically retries under `xvfb-run -a` inside one shared `CONVERT_TIMEOUT_S` deadline)
   - Optional limits: `ODA_MAX_CONCURRENT` (default `2`), `ODA_QUEUE_TIMEOUT_S` (default `10`), `ODA_READ_TIMEOUT_S` (default `30`), `MAX_BYTES` (default `100 MB`)
3. Generate a Railway HTTPS domain (publicly reachable, protected by `Authorization: Bearer <ODA_CONVERTER_TOKEN>`) — or skip generating a public domain and keep traffic strictly inside Railway private networking or a VPN/Tailscale — then configure your laptop:
   ```bash
   venue-modeler setup \
     --oda-url "https://your-private-oda.up.railway.app" \
     --oda-token-prompt
   venue-modeler setup --check-oda
   ```
4. Backend selection: set `ODA_MODE=remote` (fail if no remote URL is configured instead of using local desktop ODA), `ODA_MODE=local` (always skip remote ODA), or `ODA_MODE=auto` (default: use remote ODA whenever configured, or local desktop ODA when no remote URL is configured). Setting `ODA_CONVERTER_URL=""` explicitly disables remote ODA even if a URL is saved in `config.json`.

## Running Locally in Docker Instead (Zero Cloud)

```bash
docker build --platform linux/amd64 -t headless-oda ./deploy/oda-railway
docker run -d --platform linux/amd64 --rm --name headless-oda \
  -p 127.0.0.1:8080:8080 -e ODA_CONVERTER_TOKEN=devtoken headless-oda
export ODA_CONVERTER_URL="http://127.0.0.1:8080"
export ODA_CONVERTER_TOKEN="devtoken"
```
