# Source Ingestion Reference for EASE 5 Room Models

Every project arrives with different source material. Use the matching workflow below to extract accurate coordinates and heights in feet before building your model in `ease_cad.py`.

---

## 1. Revit / AutoCAD DWG & DXF

1. Survey the file first (add `--explode-blocks` if the file is a Revit sheet export wrapped in `INSERT` view blocks):
   ```bash
   python scripts/inspect_cad.py survey "A101_FloorPlan.dwg" --explode-blocks
   ```
2. Check `$INSUNITS` — Revit exports are frequently in **inches** or **feet** (sometimes mm on international projects). Confirm against a known door (3 ft) or stair width (4–6 ft).
3. Plot the wall layers with a feet coordinate grid to pick out the room outline:
   ```bash
   python scripts/inspect_cad.py plot "A101_FloorPlan.dwg" plan_grid.png --layers A-WALL,A-GLAZ --explode-blocks
   ```
4. Dump exact wall segment endpoints and elevation/ceiling callouts:
   ```bash
   python scripts/inspect_cad.py walls "A101_FloorPlan.dwg" --layers A-WALL --explode-blocks
   python scripts/inspect_cad.py text "A201_Sections.dwg" --pattern "CLG|AFF|EL\\.|TOS|STAGE|BALC" --explode-blocks
   ```
5. Translate coordinates to the EASE origin (`X = 0` centerline, `Y = 0` downstage edge, `Z = 0` main floor).

---

## 2. Vector PDF Drawing Sets

1. Index all sheets and generate thumbnails to locate the floor plan, RCP, sections, elevations, and finish schedule:
   ```bash
   python scripts/pdf_tools.py index "Arch_Set.pdf" --thumbs thumbs/
   ```
2. Verify the sheet scale (`1/8" = 1'-0"` → `0.125`, `1/4" = 1'-0"` → `0.25`, `3/32" = 1'-0"` → `0.09375`). If a sheet was printed fit-to-page, calibrate against a known dimension string:
   ```bash
   python scripts/pdf_tools.py calibrate --pdf-pts 288.0 --known-ft 32.0
   ```
3. Render key sheets with a calibrated feet ruler overlay (bottom-left of displayed sheet = `(0, 0)` ft), then zoom into the target room or section with `--crop x0,y0,x1,y1` at full DPI so small dimension strings stay sharp:
   ```bash
   python scripts/pdf_tools.py render "Arch_Set.pdf" 5 plan_ruler.png --scale-in-per-ft 0.125 --grid-ft 10
   python scripts/pdf_tools.py render "Arch_Set.pdf" 5 room_crop.png --scale-in-per-ft 0.125 --crop 35,15,135,95 --dpi 250 --grid-ft 5
   ```
4. Extract elevation/ceiling text callouts and exact vector line segments in the same displayed-sheet feet frame (rotated sheets are handled automatically):
   ```bash
   python scripts/pdf_tools.py text "Arch_Set.pdf" 8 --scale-in-per-ft 0.125 --pattern "CLG|AFF|EL\\.|TOS|STAGE|BALC"
   python scripts/pdf_tools.py vectors "Arch_Set.pdf" 5 --scale-in-per-ft 0.125 --min-len-ft 4.0 > wall_lines.csv
   ```

---

## 3. Scanned (Raster) PDF Drawings

- `vectors` and `text` return 0 results on image-only PDFs. `pdf_tools.py index` flags them as `[raster: N img, 0 text]`.
- **Fast sheet triage:** Build labeled title-block contact sheets (auto-paginated) instead of opening 60-DPI whole-sheet thumbnails:
  ```bash
  python scripts/pdf_tools.py index "Arch_Set.pdf" --pages 1-60 --contact-sheet sheets.png --title-block bottom-right
  ```
- **Zoom before scale lock:** Use `--crop-norm rx0,ry0,rx1,ry1` (normalized `0..1` bottom-left coordinates) on `pdf_tools.py render`, then switch to calibrated `--crop x0,y0,x1,y1 --dpi 250`.
- **Dual-axis scale calibration & skew check:** Measure the longest clear dimensioned string along both X and Y axes and pass both to `calibrate`:
  ```bash
  python scripts/pdf_tools.py calibrate --x-pts 940.32 --x-ft 106 --y-pts 252.90 --y-ft 28.3333 --nominal-in-per-ft 0.125 --skew-deg 0.38
  ```
  `calibrate` warns at `>0.5%` perpendicular disagreement (apply separate X/Y factors on large spans) and stops at `>3%`.
- Always record scale factors, scan skew notes, source-sheet conflicts (e.g., two sections showing different heights), and estimated dimensions explicitly as `[SCALED]` or `[ASSUMED]` in `MODEL NOTES.txt`.

---

## 4. Site Photos & Laser-Measure Sketches

- Anchor the room dimensions using laser-disto measurements or known architectural references (standard door height = 6'-8" or 7'-0", CMU block = 8" × 16", acoustic ceiling tile grid = 2' × 2' or 2' × 4', standard chair row pitch ≈ 32"–36").
- Count ceiling grid tiles or structural bays along length and width to cross-check proportions.
- Model the clean macro shell only; mark every photo-derived height as `[ASSUMED]` in `MODEL NOTES.txt` so the designer knows which numbers to verify on site.

### Laser Distance + Angle Shots & OK-Sound On-Axis App
- Field shots recorded as `(distance, angle_deg)` from a laser disto / inclinometer (or exported from the **OK-Sound On-Axis** iOS app in *Venue*, *Planes*, or *On-Axis Profiles* mode) convert directly to horizontal depth and floor elevation:
  - `run = distance * cos(radians(angle_deg))` (plus any `depth_offset` from origin)
  - `z = instrument_height + height_offset + distance * sin(radians(angle_deg)) - seat_height` (set `seat_height = 0` when shooting floor directly)
- **Using On-Axis exports as inputs:** On-Axis captures listener/audience planes fast on site (supporting Bluetooth Leica/Bosch lasers and exporting to formats such as d&b ArrayCalc, Soundvision, MAPP 3D, JBL Venue Synthesis, RCF RDShape, and DAE). Drop the exported DXF/DAE or profile table alongside room width/ceiling measurements so this skill can wrap those measured audience planes in a clean, closed acoustic shell for EASE 5 (and re-export cleanly to other targets).

---

## 5. SketchUp (`.skp` / `.obj`) & Triangle-Soup 3D Exports

Client SketchUp or Revit 3D exports usually arrive as hundreds or thousands of `3DFACE` triangles with arbitrary origins and mixed units.

1. Convert `.skp` (via SketchUp C API) or exported `.obj` to raw DXF:
   ```bash
   python scripts/skp_to_dxf.py "Venue.skp" raw_mesh.dxf
   # or if exported as OBJ from SketchUp:
   python scripts/skp_to_dxf.py "Venue.obj" raw_mesh.dxf --obj-units in
   ```
2. Collapse coplanar triangles into **one `POLYLINE` polyface per flat surface**, re-origin, rotate to align stage toward `+Y`, and map layers to EASE roles:
   ```bash
   python scripts/merge_coplanar.py raw_mesh.dxf "EASE_Model/Venue_R1.dwg" \
     --in-units in --origin 120,450,0 --rotate-z 90 \
     --layer-map "Wall=WALLS,Window=GLASS,Roof=CEILING,Ground=FLOOR"
   ```
3. Run `scripts/check_model.py` to check for open edges, flipped normals, or leftover small detail surfaces.

---

## 6. Civil / Site DWGs (Stadiums, Amphitheaters, Outdoor Venues)

- Civil DWGs are typically in **US Survey Feet** or **Meters** at State Plane coordinates (millions of feet from `(0, 0)`). Always shift the origin to **midfield / center court / downstage center** (`X = 0, Y = 0, Z = 0` at field or stage datum) before modeling — EASE loses floating-point precision at State Plane coordinates.
- Extract bowl tier contours (front rail, back wall, aisle breaks) and canopy/press-box overhangs.
- Include an `AUDIENCE FIELD` (or `AUDIENCE COURT`) face at `Z = 0` alongside bleacher/bowl `AUDIENCE` faces so designers can inspect on-field energy and spill in EASE 5 and EASE Focus 3.
- Leave the sky/perimeter open and validate with:
  ```bash
  python scripts/check_model.py "EASE_Model/Stadium_R1.dxf" --outdoor
  ```

---

## 7. Venues With No Drawings (Google Maps / Earth + USGS Lidar + Esri Aerial)

When a client has no architectural drawings (common for outdoor amphitheaters, stadiums, ballparks, churches, and older civic venues):

> **Opt-in & privacy guardrail:** `venue-modeler` has **no built-in LiDAR/geospatial parser** and makes zero network requests by default. Only query public geospatial APIs when the user explicitly provides a venue address or coordinates with no drawings (and avoid sending unannounced NDA site locations to external endpoints without permission).

1. **Footprint from Google Maps / Google Earth / Esri World Imagery:**
   - Measure the building or stadium footprint, field centerline, seating bowl edges, and press-box/canopy overhangs in Google Maps (Measure Distance), Google Earth Pro (`.kml` / `.kmz` polygons), or Esri World Imagery REST export tiles (free, keyless):
     ```text
     https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export?bbox=<west>,<south>,<east>,<north>&bboxSR=4326&imageSR=4326&size=1600,1600&format=png&f=image
     ```
   - Establish a local tangent-plane origin in feet at midfield or downstage center and rotate the field/stage axis to `+Y`.

2. **Elevations from USGS 3DEP APIs (Free, Keyless, US-Only):**
   - **Bare-earth terrain only — Elevation Point Query Service (EPQS):**
     ```text
     https://epqs.nationalmap.gov/v1/json?x=<lon>&y=<lat>&wkid=4326&units=Feet&includeDate=true
     ```
     *Guardrail:* **EPQS and 1 m DEM GeoTIFFs are bare-earth only** — they strip buildings, bleachers, press boxes, and roofs. Use them for field datum (`Z = 0`), berms, and terrain grades, *never* for structure, grandstand, or canopy heights.
   - **3D structure / grandstand / canopy heights — The National Map (TNM) Access API:**
     Search by bounding box (`west,south,east,north`) for raw Lidar Point Cloud (`.laz`) tiles — or 1 m DEM GeoTIFFs for terrain:
     ```text
     # Lidar Point Cloud (LPC) — includes buildings, bleachers, canopies, light towers
     https://tnmaccess.nationalmap.gov/api/v1/products?datasets=Lidar%20Point%20Cloud%20(LPC)&bbox=<west>,<south>,<east>,<north>&prodFormats=LAZ&outputFormat=JSON

     # 1-meter DEM GeoTIFF — bare-earth terrain only
     https://tnmaccess.nationalmap.gov/api/v1/products?datasets=Digital%20Elevation%20Model%20(DEM)%201%20meter&bbox=<west>,<south>,<east>,<north>&prodFormats=GeoTIFF&outputFormat=JSON
     ```
     Manual browser downloads are also available at the [USGS National Map](https://apps.nationalmap.gov/downloader/).
   - **Reading downloaded `.laz` tiles (ad hoc):** Use `laspy` (with `lazrs` backend) or `pdal` in a one-off script:
     - Separate ground (`classification == 2`) from buildings/structures (`classification == 6` or `1`).
     - Always inspect the LAS header CRS and vertical units (**meters** vs. **US survey feet**) before converting to EASE feet.
     - Note: USGS 3DEP covers the **United States only** and tiles may be several years old.

3. **Model, validate & document vintage:**
   - Simplify the seating bowl into clean planar faceted tiers (`AUDIENCE` faces at tier elevation) and flat canopy/press-box planes.
   - Validate with `--outdoor` (or closed if modeling an indoor shell from lidar roof heights + known interior clearances).
   - Tag lidar-derived dimensions with the scan year (e.g., `[USGS 3DEP 2022]`) and record the dataset vintage, CRS/vertical datum, and vertical accuracy in `MODEL NOTES.txt`, flagging any potential post-scan renovations.

---

## 8. Other Architect, Electrician & Integrator Formats

- **BIM & 3D Exports (Revit `.rvt`, IFC `.ifc`, Navisworks `.nwd`/`.fbx`, Rhino `.3dm`, `.dae`/`.stl`/`.obj`):**
  - Ask the architect/GC for a **3D DXF/DWG** (surfaces/polyface meshes) or **OBJ** export filtered to walls, floors, ceilings, glazing, and balconies (hide furniture, MEP ducts, and structural steel).
  - Run `scripts/skp_to_dxf.py` on `.obj` exports and `scripts/merge_coplanar.py` on any triangle-soup DXF/DWG to collapse facets into one polyface per flat surface.
- **Electrical / MEP / Lighting / Rigging Drawings (`E-` / `M-` / `S-` sheets):**
  - Electrical Reflected Ceiling Plans (RCPs) and structural steel plans often carry the **exact ceiling cloud heights, soffit drops, truss/bar-joist trim heights, and catwalk elevations** missing from architectural floor plans. Cross-check `AFF` (Above Finished Floor) tags via `inspect_cad.py text` or `pdf_tools.py render`.
- **Integrator Acoustic Projects (EASE Focus `.fc3`, d&b ArrayCalc, L-Acoustics Soundvision):**
  - **EASE Focus `.fc3`** holds audience polygons and array coordinates/angles; export loudspeakers as `.xld` (or convert coordinates to CSV → `scripts/xld.py write`). To go the other direction (canonical EASE 5 room → **EASE Focus 3** manual-entry zone worksheet + calibrated top-view PNG underlay), run `python scripts/export_model.py <model.dxf> --targets ease-focus-3`.
  - **ArrayCalc** exports AFMG `.xld` natively (readable directly by `scripts/xld.py read`). To go from canonical EASE 5 → ArrayCalc (`.dbacv`) or Danley Direct, export `--targets universal` (DXF + OBJ/MTL) and pass through SketchUp plugins.
  - **Soundvision** exports `.dxf` room geometry (run through `scripts/merge_coplanar.py`) and text/CSV speaker tables (convert to CSV → `scripts/xld.py write`).
  - **EASE 5 `.eprj`** files are encrypted — ask the integrator for `.dxf`/`.dwg` room export + `.xld` loudspeaker export.
  - **Headless DWG conversion:** To avoid desktop ODA popups during background runs, see [`references/self-host-oda.md`](self-host-oda.md).
