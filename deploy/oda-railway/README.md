# Headless ODA File Converter on Railway

Silent, private Linux HTTP service wrapping the official **ODA File Converter** `.deb` package so `venue-modeler` can convert `.dxf ↔ .dwg` in the background without popping up desktop GUI windows on macOS.

> [!IMPORTANT]
> **Privacy & licensing:** Always deploy a **private instance** with a strong random `ODA_CONVERTER_TOKEN` (`openssl rand -hex 32`). Client CAD files may be under NDA. Review [Open Design Alliance](https://www.opendesign.com/guestfiles/oda_file_converter) licensing terms before hosting a shared instance for a team.

## Quick Deploy (Personal or Team Workspace)

1. Create a Railway project & service:
   ```bash
   railway init --name headless-oda-converter --workspace <workspace-id-or-name> --json
   railway add --service headless-oda --json
   ```
2. Set required environment variables (service fails closed with HTTP `503` if `ODA_CONVERTER_TOKEN` is unset while `REQUIRE_TOKEN=1`):
   ```bash
   TOKEN="$(openssl rand -hex 32)"
   railway variable set "ODA_CONVERTER_TOKEN=$TOKEN" "QT_QPA_PLATFORM=offscreen" "REQUIRE_TOKEN=1" \
     --project <project-id> --environment production --service headless-oda
   ```
3. Generate a public HTTPS domain on port `8080` protected by bearer-token auth (for strict internal-only traffic, use Railway private networking or a VPN/Tailscale instead of a public domain):
   ```bash
   railway domain --project <project-id> --environment production --service headless-oda --port 8080 --json
   ```
4. Deploy this directory with `--path-as-root`:
   ```bash
   railway up ./deploy/oda-railway --path-as-root \
     --project <project-id> --environment production --service headless-oda \
     --ci -m "Deploy headless ODA File Converter"
   ```
5. Connect your local CLI (stored in `~/.config/venue-modeler/config.json` with mode `0600`; use `--oda-token-prompt` to avoid shell history, or `--oda-token-stdin` for scripts):
   ```bash
   venue-modeler setup \
     --oda-url "https://<your-domain>.up.railway.app" \
     --oda-token-prompt
   ```

For teams (for example, deploying a separate isolated instance inside a shared team workspace), repeat steps 1–5 in the team workspace with its own unique token and share the URL/token via your team password manager or env vars (`ODA_CONVERTER_URL` / `ODA_CONVERTER_TOKEN`).

## Local Docker Alternative

```bash
docker build --platform linux/amd64 -t headless-oda ./deploy/oda-railway
docker run --platform linux/amd64 --rm -p 127.0.0.1:8080:8080 -e ODA_CONVERTER_TOKEN=devtoken headless-oda
```

## Notes

- `server.py` runs `ODAFileConverter` with `QT_QPA_PLATFORM=offscreen` first and automatically falls back to `xvfb-run -a` (`QT_QPA_PLATFORM=xcb`) if a build requires a virtual X11 display.
- To pin and enforce a specific ODA Linux `.deb` URL and checksum at build time, pass `--build-arg ODA_DEB_URL=... --build-arg ODA_DEB_SHA256=<sha256> --build-arg REQUIRE_ODA_SHA256=1` (or set them as Railway build variables).
- No `.deb` binaries or secrets are committed to this repository.
