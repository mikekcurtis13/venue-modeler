---
name: venue-modeler
description: >
  Build clean 3D room models (.dwg / .dxf) for AFMG EASE 5 and read/write EASE
  loudspeaker files (.xld) from architectural DWGs, DXFs, PDF drawing sets,
  scans, site photos, SketchUp files, civil drawings, USGS lidar + aerial
  imagery, or EASE Focus (.fc3) projects. Use it whenever someone asks for a
  "DWG for EASE", an "EASE model", a "3D model to import into EASE", or "build
  a DWG from these drawings/PDFs/photos", or wants a venue (church, gym,
  auditorium, theater, arena, stadium) modelled for acoustic simulation, even
  if EASE isn't named. Also use it to clean up a model that is triangle soup,
  to merge faces, to re-origin a model or convert its units, to add audience
  planes, or to make, import, or check an .xld speaker file.
---

# Venue Modeler & Multi-Platform Export Skill

Turn architectural drawings, PDFs, scans, SketchUp models, lidar/aerial data, or triangle-soup CAD exports into a **clean canonical 3D room model (`.dwg` / `.dxf`)** for **AFMG EASE 5**, inspect it in a **self-contained interactive 3D HTML viewer**, verify real-world dimensions, export to other acoustic platforms (**Fulcrum One, MAPP 3D, JBL Venue Synthesis, CODA Audio, Universal / SketchUp, EASE Focus 3**), and exchange loudspeaker coordinates/aiming via **`.xld`**.

"Clean" means acoustically relevant geometry only, with **one `POLYLINE` polyface entity per flat surface** in the canonical EASE 5 model (a small church is ~20 faces; a large event center ~150–300 faces) — never `3DFACE` triangle soup. *(Other targets such as MAPP 3D and Universal / SketchUp DXF intentionally export quad-preserving `3DFACE`s derived from that clean canonical model.)*

---

## Requirements

- **Python 3.9+** with:
  - `ezdxf >= 1.3.0`
  - `shapely >= 2.0.0` (`>= 2.1` recommended on Python 3.10+)
  - `numpy >= 1.24.0`
  - `matplotlib >= 3.7.0`
- **Optional:**
  - `pymupdf` (`pip install pymupdf`) — required for `scripts/pdf_tools.py`
  - **ODA File Converter** — required to convert `.dxf ↔ .dwg` (free from Open Design Alliance). Auto-detected on Windows, macOS, and Linux, or override with `ODA_FILE_CONVERTER`. To avoid desktop GUI popups on macOS, deploy [`deploy/oda-railway/`](deploy/oda-railway/) to your own private Railway/Docker instance and configure it via `venue-modeler setup --oda-url <url> --oda-token-prompt` (check with `--check-oda`). Set `ODA_MODE=remote|local|auto` to control backend selection, or `ODA_CONVERTER_URL=""` to explicitly disable remote ODA — see [`references/self-host-oda.md`](references/self-host-oda.md). Without ODA, scripts still write and validate `.dxf` R2018 cleanly.
- If installed via `pip install -e .` (recommended), use the unified CLI **`venue-modeler <command>`** (`setup`, `check`, `export`, `view`, `inspect`, `merge`, `transform`, `pdf`, `skp`, `xld`) from any project directory and import `from venue_modeler import RoomModel`. If running from an unactivated agent shell where bare `venue-modeler` isn't on `PATH`, call **`<skill_dir>/.venv/bin/venue-modeler`** (`.venv\Scripts\venue-modeler.exe` on Windows) — or create `<skill_dir>/.venv` and run `python -m pip install --upgrade pip && pip install -e ".[pdf]"` first if it doesn't exist yet.
- When running directly from a cloned skill directory without `pip install -e .`, invoke `<skill_dir>/.venv/bin/python <skill_dir>/scripts/<tool>.py` (where `<skill_dir>` is the installed skill folder, e.g. `~/.claude/skills/venue-modeler` or `~/.agents/skills/venue-modeler`). If stored elsewhere, set `EASE_SKILL_DIR` to its `scripts` folder.

---

## Target Model Specification

| Property | Standard |
|---|---|
| **Geometry** | **Canonical EASE 5:** One `POLYLINE` polyface per flat surface (any number of corners, including holes for flush insets). Never `3DFACE` triangles in canonical EASE 5 models. |
| **Units** | **Inches** (`$INSUNITS = 1`), DWG/DXF **R2018** (`ACAD2018`). (`ease_cad.RoomModel` accepts feet by default and converts to inches on export.) |
| **Origin** | `X = 0` on room centerline (`+X` house right, `-X` house left). `Y = 0` at downstage edge (`+Y` stage/upstage, `-Y` house/audience). `Z = 0` at main audience floor (`+Z` up). Gyms and stadiums use center court or midfield. |
| **Normals** | Point **into the room** (inward). |
| **Closure** | Indoor rooms are **fully closed** (required by EASE for RT and room statistics). Outdoor venues are left open (validate with `--outdoor`). |
| **Layers** | Named by surface role (`FLOOR`, `WALLS`, `CEILING`, `STAGE`, `BALCONY`, `GLASS`, `ACOUSTIC PANEL`, `OPENING`, `FOH`, `SOFFIT`, `AUDIENCE …`) so EASE can assign acoustic materials per layer. |
| **Audience** | Separate faces on `AUDIENCE` (or `AUDIENCE BALCONY`, etc.) **at floor level** — EASE adds listener ear height automatically. For stadiums, ballparks, arenas, and gyms, also include an `AUDIENCE FIELD` or `AUDIENCE COURT` face at `Z = 0` so on-field/on-court energy and spill can be evaluated in EASE 5 and EASE Focus 3. |
| **Detail** | Include: room shell, stage, floor rake, balconies, soffits, large glass/window expanses, acoustic panel zones, FOH desk/booth. Omit: doors, small windows, columns, stairs, furniture, ceiling coffers, trim. |

---

## 8-Step Workflow

> **Running CLI commands from any project folder:** If `venue-modeler` is installed (`pip install -e .`), substitute `venue-modeler <cmd>` for `python <skill_dir>/scripts/<tool>.py` (e.g. `venue-modeler setup`, `venue-modeler check`, `venue-modeler export`, `venue-modeler view`, `venue-modeler xld`).

### 1. Check Existing Project & Minimal-Input Kickoff
Look for any existing EASE model or CAD work in the project folder. If a designer has already edited a model, build on their file and **never overwrite it**.

#### First-Run Setup (Default Units & Targets)
Check whether the user has saved preferences:

```bash
venue-modeler setup --show --json
# Or without package install: python <skill_dir>/scripts/setup_config.py --show --json
```

If `"configured": false`, ask **once** for their **preferred units (`ft` or `m`)** and **default export targets** (e.g., `ease5`, `ease-focus-3`, `fc3`, `fulcrum`, `jbl`, `mapp3d`, `universal`, `underlay`), then persist them:

```bash
venue-modeler setup --units <ft|m> --targets ease5,fulcrum,jbl
```

Preferences live at `~/.config/venue-modeler/config.json` and can be updated anytime (or overridden per repo with `--project` → `.venue-modeler.json`). Explicit `--units` / `--targets` flags always win, and canonical **EASE 5** DXF/DWG outputs always remain in **inches** (`$INSUNITS = 1`).

Accept whatever source assets the user hands you (PDF set, DWG/DXF, SketchUp, site photos, laser notes, or venue address for aerial + lidar). Ask **one brief kickoff question** only for what isn't already stated:
- **Export targets?** Default to the user's saved `default_targets` (or **EASE 5** `.dwg`/`.dxf`). Optional additional targets: **Fulcrum One**, **MAPP 3D**, **JBL Venue Synthesis**, **CODA Audio**, **Universal / SketchUp**, or **EASE Focus 3**.
- **Room scope?** Only ask when a drawing set contains multiple rooms.
- **Indoor closed shell vs. outdoor open?** Infer from the venue type; confirm only if ambiguous.

### 2. Triage the Sources & Lock Scale
Index PDF drawing sets, survey client DWGs, and identify the authoritative sheets: floor plan, reflected ceiling plan (RCP), building sections, interior elevations, and finish schedule. See [`references/sources.md`](references/sources.md) for source-specific workflows (DWG, vector PDF, scans, site photos, SketchUp, civil/stadium DWGs, USGS lidar + Esri aerial, and EASE Focus `.fc3`).

**Scale Lock:** When calibrating PDFs or 2D CAD drawings, prefer **two independent dimensioned references** (ideally along perpendicular axes). Use nominal architectural features (3'-0" single door, 2'×4' ceiling tile) only as plausibility checks — never let a short door width override a long dimensioned string. If two references disagree by >3%, stop and investigate before modeling. When only one dimension exists (e.g., scans or field sketches), document it as a single-reference `[ASSUMED]` scale in `MODEL NOTES.txt`.

### 3. Confirm Scope
When a drawing set contains multiple rooms (sanctuary + fellowship hall + gym), confirm which room(s) the PA serves before modeling. Decide whether connected volumes (lobby, balcony, bar, cry room) are modeled or sealed off with an `OPENING` face.

### 4. Write the Numbers Down First
Before writing code, list every key coordinate and elevation in feet — room outline corners, stage depth/height, floor rake, ceiling/gable heights, balcony tiers, large glass/panel bounds — each tagged with its source sheet (or explicitly marked `[ASSUMED]`).

### 5. Build with `build_ease_model.py`
Write a short, reproducible `build_ease_model.py` script using `venue_modeler` (`scripts/ease_cad.py`) and save it alongside the output model so revisions after designer feedback are fast and repeatable.

> **Concave / L-shaped / notched rooms:** Always use `m.walls_around(outline, ...)` or pass an explicit `normal=` to `m.wall(...)`. Never rely on a single `inside_point` for concave perimeters — it will flip walls on notched corners.

#### Starter Template (`build_ease_model.py`)

```python
import importlib.util
import os
from pathlib import Path
import sys

try:
    from venue_modeler.ease_cad import RoomModel
except ModuleNotFoundError as exc:
    if exc.name not in ("venue_modeler", "venue_modeler.ease_cad"):
        raise
    if importlib.util.find_spec("ease_cad") is None:
        here = Path(__file__).resolve().parent
        candidates = []
        if os.environ.get("EASE_SKILL_DIR"):
            candidates.append(Path(os.environ["EASE_SKILL_DIR"]))
        for ancestor in [here, *here.parents]:
            candidates.append(ancestor / ".claude/skills/venue-modeler/scripts")
            candidates.append(ancestor / ".agents/skills/venue-modeler/scripts")
            candidates.append(ancestor / ".claude/skills/acoustic-venue-model/scripts")
            candidates.append(ancestor / ".agents/skills/acoustic-venue-model/scripts")
            candidates.append(ancestor / ".claude/skills/ease-room-model/scripts")
        candidates.extend([
            Path.home() / ".claude/skills/venue-modeler/scripts",
            Path.home() / ".agents/skills/venue-modeler/scripts",
            Path.home() / ".claude/skills/acoustic-venue-model/scripts",
            Path.home() / ".agents/skills/acoustic-venue-model/scripts",
            Path.home() / ".claude/skills/ease-room-model/scripts",
            here / "scripts",
        ])
        for path in candidates:
            if (path / "ease_cad.py").is_file():
                sys.path.insert(0, str(path))
                break
        else:
            tried = "\n  - ".join(str(p) for p in candidates)
            sys.exit(
                "Could not find ease_cad.py. Tried:\n"
                f"  - {tried}\n"
                "Install the package (`pip install -e .`) or set EASE_SKILL_DIR to the skill's scripts folder."
            )
    from ease_cad import RoomModel

m = RoomModel(units="ft")

# Room outline extends upstage behind y = 0 so the stage sits INSIDE the room.
# House: y = -60 -> 0 ft | Stage bay: y = 0 -> +18 ft | Width: x = -25 -> +25 ft
outline = [
    (-25, -60),
    (25, -60),
    (25, 18),
    (-25, 18),
]

# Gable ceiling: 18 ft at side walls, 24 ft at X = 0 ridge
def roof_z(x, y):
    return 24.0 - (6.0 / 25.0) * abs(x)

m.floor(outline, z=0.0, layer="FLOOR")
m.walls_around(outline, z_bottom=0.0, z_top=roof_z, layer="WALLS", ridge_x=0.0)

# Two sloped ceiling planes meeting at X = 0 ridge
m.ceiling([(-25, -60), (0, -60), (0, 18), (-25, 18)], z=roof_z, layer="CEILING")
m.ceiling([(0, -60), (25, -60), (25, 18), (0, 18)], z=roof_z, layer="CEILING")

# Stage resting inside the upstage bay (skip_sides=[2] omits the back face flush with y=+18 wall)
stage_outline = [(-20, 0), (20, 0), (20, 18), (-20, 18)]
m.prism(stage_outline, z_bottom=0.0, z_top=3.0, layer="STAGE", skip_sides=[2])

# Audience area at floor level (EASE adds ear height)
m.audience([(-22, -56), (22, -56), (22, -4), (-22, -4)], z=0.0, layer="AUDIENCE")

m.save_dxf("EASE_Model/Venue_R1.dxf")
```

### 6. Check Dimensions & Inspect Interactively (PNG + HTML Viewer)
Run `venue-modeler check` (or `python <skill_dir>/scripts/check_model.py`) on the exported DXF/DWG, passing your Step 4 control dimensions with `--expect`:

```bash
venue-modeler check "EASE_Model/Venue_R1.dxf" \
  --expect width=50,depth=78,house_depth=60,stage_depth=18,stage_height=3,ceiling_min=18,ceiling_max=24

# On revisions (_R2, _R3, ...), diff against the previous revision to catch collateral changes
venue-modeler check "EASE_Model/Venue_R2.dxf" --diff "EASE_Model/Venue_R1.dxf"
```

- By default, `check_model.py` writes **both** a 4-view preview PNG (`<model>_preview.png`) and a **self-contained offline interactive 3D HTML viewer** (`<model>_viewer.html`). Use `--no-html` to skip only the HTML, or `--no-preview` to skip both.
- Fix every `[ERROR]` (units, `3DFACE`s, non-planar faces, overlaps, open edges, flipped normals, and `--expect` dimension mismatches) until it exits `0`. Pass only **independent source-sheet control dimensions** to `--expect` (not values echoed from `build_ease_model.py`). Review the printed **Sanity Receipt** (footprint, house/stage breakdown, heights, volume) and any advisory architectural `[WARN]`s.
- Use `--outdoor` for open-air venues (stadiums, amphitheaters).
- **Open the HTML viewer in the harness browser by default** once `check_model.py` finishes (unless the user passed `--no-html` or `--no-preview`):
  1. Launch `venue-modeler view --serve "<model>_viewer.html"` (or `python <skill_dir>/scripts/viewer_html.py --serve "<model>_viewer.html"`) as a background daemon (serves **only** that single HTML file on `127.0.0.1` with no directory listing and prints `Viewer URL: http://127.0.0.1:<port>/...`).
  2. Open that printed `http://127.0.0.1:<port>/...` URL directly in the **harness's built-in browser** (do not use OS shell `open` / `xdg-open` when a harness browser is available), confirm the 3D canvas and QA badge render, and leave it open so the user can orbit, toggle layers, adjust X-ray opacity, inspect inward normal arrows, and click-measure key dimensions (`ft-in` / `m`).

#### Visual Verification & Sign-Off Gate (Before Final Export)
Once `check_model` passes on the canonical `.dxf` and the interactive 3D HTML viewer is open, **pause for user visual sign-off before running Step 7** (final ODA `.dwg` conversion, multi-platform `venue-modeler export`, and `MODEL NOTES.txt` packaging):

1. Present a concise review summary containing:
   - **Browser Preview:** Confirm `_viewer.html` is live (or provide the local path alongside `<model>_preview.png`).
   - **Sanity Receipt:** Overall footprint (width × depth), house vs. stage depth, floor/stage/ceiling heights, enclosed volume, and QA status.
   - **Layer Breakdown & `[ASSUMED]` Dimensions:** List each layer's face count and explicitly flag any assumed, interpolated, or single-reference measurements.
2. Ask the user to confirm: *"Does the 3D geometry and dimension summary look right to proceed with final `.dwg` conversion, requested platform exports, and `MODEL NOTES.txt` — or would you like any adjustments first?"*
3. If the user requests changes, edit `build_ease_model.py` (or adjust origin/orientation losslessly with `venue-modeler transform`), re-run `venue-modeler check` (with `--diff` against the previous revision), refresh the browser viewer, and re-confirm.

> **One-shot / non-interactive escape hatch:** Skip this pause and proceed straight to Step 7 when the user explicitly requests non-interactive delivery (e.g., *"build and export everything"*, *"skip confirmation"*, or automated/batch workflows).

### 7. Deliver & Export to Other Targets
After user sign-off (or immediately in one-shot mode), generate the final `.dwg` (if ODA is configured — either via `m.save("EASE_Model/Venue_R1.dwg")` in `build_ease_model.py` or `venue-modeler export "EASE_Model/Venue_R1.dxf" --targets ease5 --dwg --out-dir EASE_Model`, and verify the `.dwg` round-trip with `venue-modeler check "<model>.dwg" --no-preview` to confirm counts, extents, and volume match the `.dxf`) and place canonical EASE 5 deliverables in the project's EASE model folder:
- `<Project>_R1.dwg` and `<Project>_R1.dxf`
- `<Project>_R1_preview.png` and `<Project>_R1_viewer.html`
- `build_ease_model.py`
- `MODEL NOTES.txt` documenting: source files/sheets, scale references, coordinate origin, key dimensions & heights, suggested EASE acoustic materials per layer, explicit assumptions, and revision log.
- Save subsequent revisions as `_R2`, `_R3`, … alongside previous versions without overwriting.

If the user requested additional formats or software targets, export from the validated canonical EASE 5 DXF/DWG with `venue-modeler export` (or `python <skill_dir>/scripts/export_model.py`; non-EASE exports collapse collinear T-junction vertices and emit clean **4-vertex quads** with hidden internal diagonals):

```bash
venue-modeler export "EASE_Model/Venue_R1.dxf" \
  --targets fulcrum,jbl,mapp3d,universal,dae,ease-focus-3 \
  --out-dir "EASE_Model/exports"
```

#### Primary Format Targets

| Format Target | Output | Compatible Platforms |
|---|---|---|
| `ease5` (`ease`) | R2018 Polyface `.dxf` (+ `.dwg` via ODA with `--dwg`), inches | **AFMG EASE 5** *(verified)*, **Danley** (in EASE 5) |
| `dxf-3dface` (`3dface`) | R2013 quad-preserving `3DFACE` `.dxf` (hidden internal diagonals), ft/m | **Fulcrum One** *(verified — leave "Import polylines as faces" OFF)*, **JBL Venue Synthesis** *(verified)*, **Meyer Sound MAPP 3D** *(verified)*, **SketchUp Pro**, **CODA**, **Soundvision DXF**, **Adamson Blueprint AV** |
| `obj` | Quad-preserving Z-up `.obj` + `.mtl`, ft/m | **SketchUp Pro** *(plugin bridge to d&b ArrayCalc `.dbacv`, Danley Direct, Soundvision SU4SV)*, **CODA**, general 3D CAD |
| `dae` (`collada`) | Quad-preserving COLLADA 1.4.1 `.dae` (plain XML), ft/m | **SketchUp Free & Pro**, **CODA System Optimiser**, **EV Preview**, **Fohhn Designer** |
| `universal` (`sketchup`) | Bundle: `dxf-3dface` + `.obj`/`.mtl` + `.dae`, ft/m | Universal 3D & SketchUp bridge |
| `underlay` (`worksheet`) | Manual-entry `.csv` + `.md` + interactive offline `.html` worksheet + calibrated zero-margin `.png` (`0° Z` default) | **RCF RDShape** *(scaled 2D basemap)*, manual **EASE Focus 3** reference |
| `fc3` (`ease-focus-fc3`) | Native `.fc3` project (`+90° Z` default → audience `+X` East / `Orientation = 0°`, meters internal, calibrated plan PNG embedded) | **AFMG EASE Focus 3** *(verified — Rectangle/Trapezoid/Right Trapezoid with automatic odd-polygon decomposition)* |

*(Note: `dxf-polyface` remains available as an optional R2018 triangulated `POLYLINE` polyface export in ft/m, avoiding 4-vertex polyface records because Fulcrum One drops their 4th vertex.)*

#### Convenience Platform Presets

| Preset | Maps To | Defaults | Status |
|---|---|---|---|
| `ease-focus-3` (`focus3`) | `fc3` + `underlay` | ft, `+90° Z` | **Verified** in live EASE Focus 3 import |
| `fulcrum` (`fulcrum-one`) | `dxf-3dface` | ft, `+90° Z` | **Verified** in live Fulcrum One import |
| `jbl` (`venue-synthesis`) | `dxf-3dface` | ft, `180° Z` | **Verified** in live Venue Synthesis import |
| `mapp3d` (`mapp`) | `dxf-3dface` (drawing reference only) | ft, `+90° Z` | **Verified** in live MAPP 3D import |
| `coda` (`coda-audio`) | `dxf-3dface` + `.obj`/`.mtl` + `.dae` | m, `0° Z` | **Provisional** (awaiting live CODA check) |

*Roadmap:* **RCF RDShape** is not an automated 3D export target yet (confirmed: RDShape currently accepts 2D basemaps only and documents STEP as export-only; the calibrated zero-margin PNG underlay from `--targets underlay` / `ease-focus-3` doubles as a scaled RDShape basemap until RCF adds native 3D venue import).

### 8. Loudspeakers (`.xld`)
Create or inspect AFMG `.xld` loudspeaker files in the exact same room coordinate frame (load in EASE 5 via **FILE > PROJECT > ADD**):

```bash
# Create .xld from a CSV in feet (label, speaker, x, y, z + ver/hor/rot OR aim_x/aim_y/aim_z)
venue-modeler xld write speakers.csv "EASE_Model/Venue_Speakers.xld"

# Read any .xld (EASE, Focus, ArrayCalc) and check containment + audience hit against the room model
venue-modeler xld read "Venue_Speakers.xld" --model "EASE_Model/Venue_R1.dxf" --csv schedule.csv

# Generate a 6-box aiming calibration .xld (Hor, Ver, Rot) to verify Ver/Hor/Rot = 0 once in EASE 5
venue-modeler xld calibrate cal.xld --speaker "<Exact GLL Display Name>"
```

---

## Toolkit Reference

| Script | Purpose |
|---|---|
| `scripts/ease_cad.py` | Room builder (`RoomModel`: `face`, `face_with_insets`, `wall`, `wall_with_bands`, `walls_around`, `floor`, `ceiling`, `gable_ceiling`, `prism`, `audience`), automatic T-junction welding, DXF R2018 + hardened local or remote headless ODA DWG export. |
| `scripts/check_model.py` | QA validator with localized 3D defect coordinates, `--expect` dimension checks, architectural sanity warnings, Sanity Receipt, `--diff` revision comparison, 4-view preview PNG, and interactive HTML viewer hook. Exits non-zero on errors. |
| `scripts/viewer_html.py` | Generates a self-contained zero-CDN offline WebGL 3D HTML viewer with orbit/presets, layer toggles, X-ray opacity, normal arrows, click-to-measure tape tool, and QA/defect HUD; `--serve <viewer.html>` serves that single file on `127.0.0.1` for harness-browser preview. |
| `scripts/export_model.py` | Format-first quad-preserving exporter (`ease5`, `dxf-3dface`, `obj`, `dae`, `universal`, `underlay`; optional triangulated `dxf-polyface`) plus platform presets (`fulcrum`, `jbl`, `mapp3d`, `coda`, `ease-focus-3`). |
| `scripts/setup_config.py` | Manages first-run default units (`ft`/`m`) and export targets (`~/.config/venue-modeler/config.json` + optional `.venue-modeler.json` override). |
| `scripts/merge_coplanar.py` | Collapses triangle soup (`3DFACE`, `MESH`, SketchUp/Revit exports) into one polyface per flat surface with unit conversion, re-origin, Z-rotation, and layer mapping. |
| `scripts/transform_model.py` | Losslessly shifts origin (`--origin`, `--translate`, `--origin-preset center-floor\|downstage-center\|min-z`), rotates around Z (`--rotate-z`), mirrors/flips axes (`--mirror-x`, `--mirror-y`, `--swap-xy`, `--flip-normals`) while preserving polyface topology & inward normals, and optionally syncs `.xld` speaker files (`--xld` / `--xld-out`). |
| `scripts/inspect_cad.py` | Surveys client DWGs/DXFs, renders coordinate-grid plots, dumps wall line coordinates, extracts dimensions/levels, and explodes Revit view blocks. |
| `scripts/pdf_tools.py` | Indexes PDF drawing sets (raster detection + paginated `--contact-sheet` title-block crops), renders full sheets or `--crop` / `--crop-norm` regions with calibrated feet rulers, extracts vector lines and `text` callouts, and performs single/dual-axis `calibrate` with skew projection. |
| `scripts/skp_to_dxf.py` | Converts SketchUp `.skp` (via SketchUp C API) or exported `.obj` meshes into raw DXF ready for `merge_coplanar.py`. |
| `scripts/xld.py` | Writes, reads, validates, and calibrates AFMG `.xld` loudspeaker files and checks room containment + audience-face hits. |

---

## Gotchas & Known Limitations

- **`.eprj` files are encrypted.** You cannot parse an EASE 5 `.eprj` directly; ask the designer to export `.xld` (loudspeakers) and `.dxf`/`.dwg` (room geometry).
- **EASE 5 re-exported `.dwg` files collapse acoustic layers.** Across real deliverables, `.dwg` files re-exported out of EASE 5 merge all surfaces onto a single `'DEFAULT  100% REFLECTIVE'` layer (double space) and can introduce overlap/open/flipped-edge artifacts. Always validate and export downstream formats from the **pre-EASE canonical `.dxf`/`.dwg`** in `Working Files/EASE Model/`.
- **Outdoor stadiums and `--outdoor` non-manifold edges.** In open-air venues (press boxes resting on bleacher decks, windscreens/parapets on wall/roof seams, scoreboard housings), `check_model --outdoor` reports non-manifold edges as advisory `[WARN]`s rather than hard failures while still recording every junction in `defects["non_manifold_edges"]`.
- **CAD-plotted PDFs with outlined text.** `pdf_tools.py index` inspects `page.get_drawings()` on zero-text pages so pure-vector drawings are labeled `[vector: N paths, 0 text, 0 img]` (and mixed plots `[raster: M img, N paths, 0 text]`) instead of `[empty: 0 text, 0 img]`.
- **GLL model names must match exactly.** In `.xld` files, `HDL30-A` ≠ `HDL 30-A` — EASE will fail to assign the loudspeaker if spacing or punctuation differs.
- **`.xld` aiming convention calibration.** AFMG's `.xld` spec does not hard-define which direction `Ver/Hor/Rot = 0` points. `xld.py` assumes `Hor = 0` aims at the house (`-Y`), `+90` aims at `+X`, and positive `Ver` tilts up. Run `xld.py calibrate` once in EASE 5 to confirm all 6 test boxes — `CAL_R90_ROLL` (`Rot = 90`) should roll the box onto its side; if it rolls the opposite way from house-right-down, add a roll-sign constant alongside the Hor/Ver constants at the top of `scripts/xld.py`.
- **Volume check is approximate when interior prisms rest on surfaces.** A stage prism resting on a continuous floor reads slightly high (typically a few hundred ft³); `check_model.py` flags this honestly and marks volume unreliable whenever any face is flipped.
- **Final verification is always in EASE 5.** Automated checks catch geometry, normal, unit, and closure defects, but the acoustic designer's import into EASE 5 remains the final sign-off.
