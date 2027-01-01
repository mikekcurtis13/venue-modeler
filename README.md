# Venue Modeler Skill

[![CI](https://github.com/mikekcurtis13/venue-modeler/actions/workflows/ci.yml/badge.svg)](https://github.com/mikekcurtis13/venue-modeler/actions/workflows/ci.yml)
[![Live 3D Viewer Demo](https://img.shields.io/badge/Live_3D_Viewer-Open_Interactive_Demo-2563EB?logo=webgl&logoColor=white)](https://mikekcurtis13.github.io/venue-modeler/)

Turn architectural drawings, PDFs, USGS lidar, SketchUp models, and more into clean 3D room models optimized for **AFMG EASE 5** with multi-platform export, an offline interactive 3D viewer, and bidirectional `.xld` loudspeaker tooling.

### Supported Input Files

- **AutoCAD / Revit / Civil CAD (`.dxf`, `.dwg`):** 2D plans, sections, elevations, and 3D triangle-soup meshes (`inspect_cad.py`, `merge_coplanar.py`; `.dwg` via ODA File Converter).
- **Architectural PDFs (`.pdf`):** Vector drawing sets and scanned/raster sheets with scale calibration, cropped renders, vector extraction, and text/elevation callouts (`pdf_tools.py`).
- **SketchUp & 3D Meshes (`.skp`, `.obj`):** Direct `.skp` import when SketchUp / SketchUp C API SDK is installed (single layer), or layer-preserving `.obj` / `.dxf` exports everywhere (`skp_to_dxf.py` + `merge_coplanar.py`).
- **Loudspeaker Files (`.xld`, `.csv`):** AFMG `.xld` speaker coordinates and aiming from EASE 5, EASE Focus 3, or d&b ArrayCalc (`xld.py`).
- **No-Drawing & Field Sources *(agent-guided workflows)*:** Site photos, laser-disto / OK-Sound On-Axis shots, Google Maps/Earth + Esri World Imagery aerials, and USGS 3DEP Lidar (EPQS & `.laz` point clouds — see [`references/sources.md`](references/sources.md)).

### Supported Output Targets

- **AFMG EASE 5 (`ease5`):** Canonical R2018 `.dxf` / `.dwg` (`POLYLINE` polyfaces, inches, inward normals, watertight T-junctions) — *verified*.
- **AFMG EASE Focus 3 (`ease-focus-3`, `fc3`):** Native `.fc3` project (`+90° Z` default — stage left `-X`, audience right `+X` East, `Orientation = 0°`; Rectangle, Trapezoid, and Right Trapezoid zones with automatic odd-polygon decomposition + calibrated plan PNG embedded) plus offline interactive HTML worksheet, `.csv`, `.md`, and `.png` — *verified*.
- **Fulcrum One (`fulcrum`):** Quad-preserving R2013 `3DFACE` `.dxf` (`ft`, `+90° Z`) — *verified*.
- **JBL Venue Synthesis (`jbl`):** Quad-preserving R2013 `3DFACE` `.dxf` (`ft`, `180° Z`) — *verified*.
- **Meyer Sound MAPP 3D (`mapp3d`):** Quad-preserving R2013 `3DFACE` `.dxf` drawing reference (`ft`, `+90° Z`) — *verified*.
- **Universal / SketchUp Bridge (`universal`, `dxf-3dface`, `obj`, `dae`):** Quad-preserving `3DFACE` `.dxf`, Z-up `.obj` + `.mtl`, and COLLADA 1.4.1 `.dae` (bridge via SketchUp to d&b ArrayCalc `.dbacv`, Danley Direct, Soundvision SU4SV, EV Preview, Fohhn, Adamson Blueprint AV).
- **CODA Audio System Optimiser (`coda`):** `dxf-3dface` + `.obj`/`.mtl` + `.dae` (`m`) — *provisional*.
- **2D Calibrated Underlay / RCF RDShape (`underlay`):** Manual-entry `.csv` / `.md` / interactive offline HTML worksheet (`0° Z` default) **and** a calibrated zero-margin `.png` top-view basemap for tools without 3D CAD import (such as RCF RDShape).
- **Interactive 3D Review & Loudspeakers:** Self-contained offline WebGL HTML viewer (`_viewer.html`), 4-view QA PNG (`_preview.png`), and AFMG `.xld` loudspeaker files.

## Live Interactive 3D Viewer Demo

**Workflow:** `Architectural Drawings / PDF` → **`Verify in 3D Browser First`** → `Final EASE 5 .dwg & Multi-Platform Exports`

[![Interactive 3D Viewer Preview — Click to launch live WebGL demo](https://mikekcurtis13.github.io/venue-modeler/preview.png)](https://mikekcurtis13.github.io/venue-modeler/)

> **[Launch the Live Interactive 3D Viewer →](https://mikekcurtis13.github.io/venue-modeler/)** *(auto-built from [`examples/demo_auditorium.dxf`](examples/demo_auditorium.dxf), a 104' × 125' tiered auditorium with stage, FOH booth, acoustic wall panels, and sloped seating — orbit & camera presets, layer toggles, X-ray opacity, inward normal arrows, click-to-measure tape tool in `ft-in`/`m`, and QA Sanity Receipt, zero external CDN dependencies).*

## Quick Install (Paste into Your AI Agent)

Copy and paste this into **Claude Code, Antigravity, Cursor, or Codex**:

> Install the EASE 5 room modeling skill from https://github.com/mikekcurtis13/venue-modeler and install its Python requirements.

Or install via the cross-agent CLI, then install the Python package:

```bash
npx skills add mikekcurtis13/venue-modeler
cd ~/.agents/skills/venue-modeler   # or wherever your agent placed the skill
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip && pip install -e ".[pdf]"
```

> **Want `.dwg` files in addition to `.dxf`?** Download and install the free **[ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter)** (Windows, macOS, Linux). Once installed, the toolkit auto-detects it for `.dxf ↔ .dwg` conversion when saving `.dwg` (`m.save("room.dwg")`) or running `venue-modeler export ... --targets ease5 --dwg`. Without ODA, everything still runs and exports clean R2018 `.dxf` files.

## Why?

Raw CAD and SketchUp exports import into EASE 5 as hundreds or thousands of `3DFACE` triangles with flipped normals, open edges, wrong units, and cluttered non-acoustic detail. This skill builds **clean, acoustically relevant room models**:

- **One `POLYLINE` polyface per flat surface** in canonical EASE 5 models (20 faces for a small church, 150–300 for a large event center) — never `3DFACE` triangles. *(Other export targets such as MAPP 3D and Universal / SketchUp intentionally emit clean `3DFACE`s derived from that model.)*
- **Standard EASE coordinate frame:** `X = 0` centerline, `Y = 0` downstage edge (`+Y` stage, `-Y` house), `Z = 0` main audience floor, **inches**, **DWG/DXF R2018**.
- **Inward-pointing normals** and **automatic T-junction welding** (concave/L-shaped room safe via `walls_around()`).
- **Surface-role layers** (`FLOOR`, `WALLS`, `CEILING`, `STAGE`, `BALCONY`, `GLASS`, `ACOUSTIC PANEL`, `AUDIENCE …`) for one-click material assignment in EASE 5.
- **Built-in QA + 4-view PNG + verify-first 3D HTML viewer** (`check_model.py` + `viewer_html.py`) with `--expect` dimension verification, Sanity Receipt, layer toggles, X-ray opacity, normal arrows, click-to-measure tape tool, and an explicit browser sign-off gate before generating final `.dwg` and multi-platform exports.
- **Format-first quad-preserving export** (`export_model.py`) — `ease5` (R2018 polyface, inches), `fc3` (native **AFMG EASE Focus 3** `.fc3` with embedded calibrated PNG + automatic odd-polygon decomposition into Rectangle/Trapezoid/Right Trapezoid), `dxf-3dface` (live-verified in Fulcrum One, JBL Venue Synthesis, and Meyer Sound MAPP 3D; also SketchUp Pro, Soundvision DXF, Adamson Blueprint AV), `obj` + `.mtl` (SketchUp Pro plugin bridge to d&b ArrayCalc `.dbacv` / Danley Direct / SU4SV), `dae` (COLLADA for SketchUp Free/Pro, EV Preview, Fohhn, CODA), `universal` bundle, and `underlay` (`.csv` / `.md` / interactive offline HTML worksheet + calibrated zero-margin PNG plan, also usable as a scaled **RCF RDShape** 2D basemap). Optional triangulated `dxf-polyface` is also supported. Convenience presets: `ease-focus-3`, `fulcrum`, `jbl`, `mapp3d`, `coda`, `sketchup`.
- **Bidirectional `.xld` loudspeaker tooling** (`xld.py`) so speaker positions, aiming, and audience-hit checks stay synced with the room model.

---

## Install as an Agent Skill

This repository follows the open **Agent Skills** format (`SKILL.md` at the repo root) and works with Claude Code, Antigravity, Cursor, Codex, and other compatible agents.

```bash
# Clone into your agent's skills directory (example: Claude Code global skills)
git clone https://github.com/mikekcurtis13/venue-modeler.git ~/.claude/skills/venue-modeler

# Install the Python package & `venue-modeler` CLI into a virtual environment
cd ~/.claude/skills/venue-modeler
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -e ".[pdf]"     # Omit [pdf] if you don't need PyMuPDF / pdf_tools.py
```

### Optional: ODA File Converter (Local or Self-Hosted Headless Linux / Railway)

`ezdxf` natively reads and writes DXF R2018/R2013. To automatically convert `.dxf ↔ .dwg`, install the free [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter). The toolkit auto-detects the newest installed version on Windows, macOS, and Linux, or you can set:

```bash
export ODA_FILE_CONVERTER="/path/to/ODAFileConverter"
```

If desktop ODA pops up GUI windows during background runs on macOS, you can deploy the ready-to-use [`deploy/oda-railway/`](deploy/oda-railway/) container on **your own private** Docker or Railway instance and save the endpoint once with `venue-modeler setup --oda-url <url> --oda-token-prompt` (or via `ODA_CONVERTER_URL` / `ODA_CONVERTER_TOKEN` env vars) — see [`references/self-host-oda.md`](references/self-host-oda.md). By default, zero network requests are ever made.

---

## Quickstart

Run the included example (a gabled room with a stage, flush glass inset, and audience area):

```bash
python examples/build_example_room.py
venue-modeler check examples/output/example_gabled_room.dxf
# Or without package install: python scripts/check_model.py examples/output/example_gabled_room.dxf
```

### First-Run Setup (Default Units & Targets)

Set your preferred working/display/export units (`ft` or `m`) and default export targets once:

```bash
venue-modeler setup --units ft --targets ease5,fulcrum,jbl
# Metric example:
venue-modeler setup --units m --targets ease5,universal
# Optional per-project override (.venue-modeler.json):
venue-modeler setup --project --units m
```

Explicit `--units` / `--targets` flags always override saved defaults, and canonical **EASE 5** models always stay in **inches** (`$INSUNITS = 1`).

---

## Toolkit Overview

| Script | Purpose |
|---|---|
| [`scripts/ease_cad.py`](scripts/ease_cad.py) | Model builder (`RoomModel`: `face`, `face_with_insets`, `wall`, `wall_with_bands`, `walls_around`, `floor`, `ceiling`, `gable_ceiling`, `prism`, `audience`), T-junction welding, DXF + local or self-hosted headless ODA DWG export. |
| [`scripts/check_model.py`](scripts/check_model.py) | QA validator (units, origin, face counts, `3DFACE`s, planarity, overlaps, open edges, flipped faces, enclosed volume, `--expect` dimension checks, architectural sanity warnings, Sanity Receipt) with `--diff`, 4-view PNG, and interactive HTML viewer. Exits non-zero on errors. |
| [`scripts/viewer_html.py`](scripts/viewer_html.py) | Self-contained zero-CDN offline WebGL 3D HTML viewer (orbit, camera presets, layer toggles, X-ray opacity, normal arrows, click-to-measure tape tool, QA/defect HUD). |
| [`scripts/export_model.py`](scripts/export_model.py) | Format-first quad-preserving exporter (`ease5`, `dxf-3dface`, `obj`, `dae`, `universal`, `underlay`, `fc3`; optional triangulated `dxf-polyface`) plus platform presets (`fulcrum`, `jbl`, `mapp3d`, `coda`, `ease-focus-3`). |
| [`scripts/fc3_writer.py`](scripts/fc3_writer.py) | Native AFMG EASE Focus 3 `.fc3` project writer and round-trip parser (`+90° Z` default, internal meters, Rectangle/Trapezoid/Right Trapezoid zones, embedded calibrated PNG). |
| [`scripts/focus3_worksheet_html.py`](scripts/focus3_worksheet_html.py) | Self-contained zero-CDN offline HTML worksheet for EASE Focus 3 manual entry (clickable plan overlay, click-to-copy fields, progress tracker, custom polygon corner tables). |
| [`scripts/setup_config.py`](scripts/setup_config.py) | First-run user preferences (`ft`/`m` units and default export targets) stored in `~/.config/venue-modeler/config.json` with optional `.venue-modeler.json` override. |
| [`scripts/merge_coplanar.py`](scripts/merge_coplanar.py) | Collapses triangle soup (`3DFACE`, `MESH`, SketchUp/Revit exports) into one polyface per flat surface with unit conversion, re-origin, Z-rotation, and layer mapping. |
| [`scripts/transform_model.py`](scripts/transform_model.py) | Losslessly shifts origin (`--origin`, `--translate`, `--origin-preset`), rotates around Z, mirrors/flips axes (auto-preserving inward normals & hidden edges), and syncs `.xld` loudspeaker files in lockstep. |
| [`scripts/inspect_cad.py`](scripts/inspect_cad.py) | Surveys client DWGs/DXFs, plots 2D coordinate grids in feet, dumps wall coordinates, extracts dimensions/levels, and explodes Revit view blocks. |
| [`scripts/pdf_tools.py`](scripts/pdf_tools.py) | Indexes PDF sets with thumbnails, renders full sheets or high-DPI `--crop` windows (capped at 6000 px on the long edge) with calibrated feet rulers, extracts vector lines and coordinate-tagged `text` callouts in feet, and calibrates scale. |
| [`scripts/skp_to_dxf.py`](scripts/skp_to_dxf.py) | Converts SketchUp `.skp` (via SketchUp C API) or exported `.obj` meshes into raw DXF for `merge_coplanar.py`. |
| [`scripts/xld.py`](scripts/xld.py) | Writes `.xld` from CSV (feet), reads `.xld` into a speaker schedule with room containment & audience-hit checks, and writes a 6-box aiming calibration `.xld` (Hor, Ver, Rot). |

See [`SKILL.md`](SKILL.md) for the complete 8-step modeling workflow and [`references/sources.md`](references/sources.md) for source-specific ingestion guides (DWG, PDF, scans, photos, SketchUp, civil/stadiums, USGS lidar + Esri aerial, and EASE Focus / ArrayCalc `.xld`).

---

## Running Tests

```bash
pytest -v
```

---

## License

MIT — see [`LICENSE`](LICENSE).
