"""Self-contained zero-CDN offline HTML worksheet for EASE Focus 3 manual entry.

Presents exported audience zones in the exact field order of EASE Focus 3's
``Object Properties`` panel with:
  - Sticky calibrated plan image + interactive SVG zone overlay
  - One-click Copy buttons on every value (plus Background Picture calibration)
  - Persistent Done checkboxes (``localStorage``) with progress counter
  - Exact ordered ``(X, Y, Z)`` corner coordinates for custom/manual-trace zones
  - Toggle between ``Object Properties Cards`` and ``Compact Table`` views
  - Clean print styling (``@media print``)

All dynamic text is rendered via ``textContent`` and embedded JSON is escaped
for safe inline ``<script>`` inclusion.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML <script> tag."""
    raw = json.dumps(obj, allow_nan=False, separators=(",", ":"))
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def build_focus3_worksheet_html(
    *,
    stem: str,
    units: str,
    rows: Sequence[Dict[str, Any]],
    zone_polygons: Sequence[Dict[str, Any]],
    png_bytes: bytes,
    png_filename: str,
    csv_filename: str,
    fc3_filename: Optional[str],
    world_bounds: Dict[str, float],
    seated_ear: float,
    standing_ear: float,
) -> str:
    """Return a self-contained HTML string for the EASE Focus 3 worksheet."""
    png_b64 = base64.b64encode(png_bytes).decode("ascii")
    x0 = float(world_bounds["x0"])
    x1 = float(world_bounds["x1"])
    y0 = float(world_bounds["y0"])
    y1 = float(world_bounds["y1"])
    world_w = x1 - x0
    world_h = y1 - y0

    poly_by_id: Dict[str, List[List[float]]] = {
        str(p["zone_id"]): p["points"] for p in zone_polygons
    }
    label_xy_by_id: Dict[str, List[float]] = {
        str(p["zone_id"]): p["label_xy"] for p in zone_polygons if "label_xy" in p
    }

    zones_payload: List[Dict[str, Any]] = []
    exact_count = 0
    manual_count = 0
    for r in rows:
        zid = str(r["Zone ID"])
        status = str(r["Status"])
        is_manual = status == "manual_trace_required"
        if is_manual:
            manual_count += 1
        else:
            exact_count += 1
        anchor_x_str = ""
        anchor_y_str = ""
        ral_val = r.get("_right_angle_left")
        ral_str = "" if ral_val is None else ("Left" if int(ral_val) == 1 else "Right")
        if r.get("_anchor_x") is not None and r.get("_anchor_y") is not None:
            anchor_x_str = f"{float(r['_anchor_x']):.2f}"
            anchor_y_str = f"{float(r['_anchor_y']):.2f}"
        elif not is_manual and r.get("Front Center X") and r.get("Front Center Y") and r.get("Plan Depth"):
            ori_r = math.radians(float(r["Orientation (deg)"]))
            d_val = float(r["Plan Depth"])
            anchor_x_str = f"{float(r['Front Center X']) + 0.5 * d_val * math.cos(ori_r):.2f}"
            anchor_y_str = f"{float(r['Front Center Y']) + 0.5 * d_val * math.sin(ori_r):.2f}"
        zones_payload.append({
            "id": zid,
            "area_id": str(r["Area ID"]),
            "layer": str(r["Layer"]),
            "shape": str(r["Shape"]),
            "status": status,
            "is_manual": is_manual,
            "label": f"{zid} - {r['Layer']}",
            "orientation": str(r["Orientation (deg)"]),
            "front_x": str(r["Front Center X"]),
            "front_y": str(r["Front Center Y"]),
            "anchor_x": anchor_x_str,
            "anchor_y": anchor_y_str,
            "right_angle_side": ral_str,
            "front_width": str(r["Front Width"]),
            "back_width": str(r["Back Width"]),
            "start_d": str(r["Start D"]),
            "end_d": str(r["End D"]),
            "plan_depth": str(r["Plan Depth"]),
            "slope_length": str(r["Slope Length"]),
            "start_z": str(r["Start Z (Floor)"]),
            "end_z": str(r["End Z (Floor)"]),
            "rake_deg": str(r["Rake Angle (deg)"]),
            "max_fit_error": str(r["Max Fit Error"]),
            "notes": str(r["Notes"]),
            "points": poly_by_id.get(zid, []),
            "label_xy": label_xy_by_id.get(zid, []),
        })

    fingerprint = hashlib.sha256(
        json.dumps(zones_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:8]

    data = {
        "stem": stem,
        "fingerprint": fingerprint,
        "units": units,
        "png_filename": png_filename,
        "csv_filename": csv_filename,
        "fc3_filename": fc3_filename or "",
        "seated_ear": f"{seated_ear:.2f}",
        "standing_ear": f"{standing_ear:.2f}",
        "exact_count": exact_count,
        "manual_count": manual_count,
        "bounds": {
            "x0": x0,
            "x1": x1,
            "y0": y0,
            "y1": y1,
            "w": world_w,
            "h": world_h,
            "origin_x": -x0,
            "origin_y": -y0,
        },
        "zones": zones_payload,
    }

    title_esc = html.escape(f"EASE Focus 3 Worksheet — {stem}")
    data_json = _safe_json_for_script(data)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title_esc}</title>
<style>
  :root {{
    --bg: #f4f6f8;
    --surface: #ffffff;
    --surface-alt: #f8fafc;
    --border: #d9e0e7;
    --text: #18212b;
    --muted: #5a6776;
    --accent: #0b6bcb;
    --accent-soft: #e6f2fc;
    --zone: #c81e1e;
    --zone-soft: #fdecec;
    --manual: #b45309;
    --manual-soft: #fef3c7;
    --ok: #166534;
    --ok-soft: #dcfce7;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: var(--sans);
    background: var(--bg);
    color: var(--text);
    line-height: 1.4;
  }}
  header {{
    position: sticky;
    top: 0;
    z-index: 30;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 12px 20px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px 20px;
    align-items: center;
    justify-content: space-between;
  }}
  .title-block h1 {{
    margin: 0;
    font-size: 17px;
    font-weight: 700;
    letter-spacing: -0.01em;
  }}
  .title-meta {{
    font-size: 12px;
    color: var(--muted);
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 3px;
    align-items: center;
  }}
  .pill {{
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: var(--surface-alt);
    border: 1px solid var(--border);
    color: var(--text);
  }}
  .pill.accent {{ background: var(--accent-soft); border-color: #b7d7f7; color: #084d92; }}
  .pill.manual {{ background: var(--manual-soft); border-color: #f6d58a; color: var(--manual); }}
  .pill.ok {{ background: var(--ok-soft); border-color: #bbf7d0; color: var(--ok); }}
  .header-controls {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: center;
  }}
  .progress-wrap {{
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 12px;
    font-weight: 600;
    color: var(--muted);
  }}
  .progress-bar {{
    width: 110px;
    height: 8px;
    border-radius: 999px;
    background: #e2e8f0;
    overflow: hidden;
  }}
  .progress-fill {{
    height: 100%;
    width: 0%;
    background: #16a34a;
    transition: width 0.2s ease;
  }}
  button.btn {{
    font-family: var(--sans);
    font-size: 12px;
    font-weight: 600;
    padding: 6px 11px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    cursor: pointer;
  }}
  button.btn:hover {{ background: var(--surface-alt); }}
  button.btn.active {{
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
  }}
  .segmented {{
    display: inline-flex;
    border-radius: 7px;
    overflow: hidden;
    border: 1px solid var(--border);
  }}
  .segmented button {{
    border: 0;
    border-radius: 0;
    border-right: 1px solid var(--border);
  }}
  .segmented button:last-child {{ border-right: 0; }}

  main {{
    max-width: 1480px;
    margin: 0 auto;
    padding: 18px 20px 40px;
    display: grid;
    grid-template-columns: minmax(340px, 460px) minmax(0, 1fr);
    gap: 20px;
    align-items: start;
  }}
  @media (max-width: 980px) {{
    main {{ grid-template-columns: 1fr; }}
    .plan-col {{ position: static !important; }}
  }}
  .plan-col {{
    position: sticky;
    top: 76px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
  }}
  .panel-head {{
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--surface-alt);
    font-size: 12px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }}
  .plan-stage {{
    position: relative;
    width: 100%;
    background: #fff;
    line-height: 0;
  }}
  .plan-stage img {{
    width: 100%;
    height: auto;
    display: block;
  }}
  .plan-stage svg {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
  }}
  .plan-poly {{
    fill: rgba(200, 30, 30, 0.08);
    stroke: transparent;
    stroke-width: 1.5;
    vector-effect: non-scaling-stroke;
    cursor: pointer;
    transition: fill 0.12s, stroke 0.12s;
  }}
  .plan-poly.manual {{ fill: rgba(180, 83, 9, 0.10); }}
  .plan-poly.done {{ fill: rgba(22, 163, 74, 0.14); stroke: rgba(22, 101, 52, 0.45); }}
  .plan-poly:hover, .plan-poly.highlight {{
    fill: rgba(11, 107, 203, 0.28);
    stroke: #0b6bcb;
    stroke-width: 2.5;
  }}
  .plan-poly.manual:hover, .plan-poly.manual.highlight {{
    fill: rgba(217, 119, 6, 0.30);
    stroke: #b45309;
    stroke-width: 2.5;
  }}
  .calib-body {{ padding: 12px 14px; font-size: 12px; }}
  .calib-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
  }}
  .hint {{
    margin-top: 10px;
    font-size: 11.5px;
    color: var(--muted);
    line-height: 1.45;
  }}
  .fc3-banner {{
    background: var(--ok-soft);
    border: 1px solid #bbf7d0;
    color: var(--ok);
    border-radius: 8px;
    padding: 9px 12px;
    font-size: 12px;
    line-height: 1.45;
  }}
  .fc3-banner code {{
    font-family: var(--mono);
    font-size: 11.5px;
    background: rgba(255, 255, 255, 0.7);
    padding: 1px 4px;
    border-radius: 4px;
  }}

  .cards-col {{
    display: flex;
    flex-direction: column;
    gap: 12px;
  }}
  .zone-card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
    transition: border-color 0.12s, box-shadow 0.12s, opacity 0.15s;
  }}
  .zone-card.highlight {{
    border-color: var(--accent);
    box-shadow: 0 0 0 3px rgba(11, 107, 203, 0.15);
  }}
  .zone-card.manual {{ border-left: 4px solid var(--manual); }}
  .zone-card.done {{ opacity: 0.72; }}
  .zone-card.done .zone-head {{ background: var(--ok-soft); }}
  .zone-head {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 10px;
    padding: 10px 14px;
    background: var(--surface-alt);
    border-bottom: 1px solid var(--border);
  }}
  .zone-check {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
  }}
  .zone-check input {{ width: 16px; height: 16px; cursor: pointer; accent-color: #16a34a; }}
  .zone-id {{
    font-family: var(--mono);
    font-weight: 800;
    font-size: 13px;
    padding: 2px 7px;
    border-radius: 5px;
    background: var(--zone-soft);
    color: var(--zone);
  }}
  .zone-card.manual .zone-id {{ background: var(--manual-soft); color: var(--manual); }}
  .zone-layer {{ font-size: 13px; font-weight: 600; margin-right: auto; }}
  .zone-body {{ padding: 12px 14px; }}

  .prop-section {{
    font-size: 10.5px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
    margin: 10px 0 6px;
  }}
  .prop-section:first-child {{ margin-top: 0; }}
  .prop-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 8px;
  }}
  .prop-grid.wide {{ grid-template-columns: minmax(220px, 2fr) repeat(auto-fit, minmax(130px, 1fr)); }}
  .field {{
    display: flex;
    flex-direction: column;
    gap: 3px;
    background: var(--surface-alt);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 8px;
    cursor: pointer;
    text-align: left;
    font-family: var(--sans);
    transition: border-color 0.1s, background 0.1s;
    position: relative;
  }}
  .field:hover {{ border-color: var(--accent); background: var(--accent-soft); }}
  .field .flabel {{ font-size: 10.5px; color: var(--muted); font-weight: 600; }}
  .field .fval {{
    font-family: var(--mono);
    font-size: 13.5px;
    font-weight: 700;
    color: var(--text);
    word-break: break-word;
  }}
  .field .funit {{ font-size: 10px; color: var(--muted); font-weight: 500; margin-left: 3px; }}
  .field.copied {{ border-color: #16a34a !important; background: var(--ok-soft) !important; }}
  .field.copied::after {{
    content: "Copied";
    position: absolute;
    top: 4px;
    right: 6px;
    font-size: 9.5px;
    font-weight: 700;
    color: var(--ok);
  }}
  .ref-row {{
    margin-top: 8px;
    font-size: 11.5px;
    color: var(--muted);
    display: flex;
    flex-wrap: wrap;
    gap: 8px 14px;
  }}
  .manual-note {{
    font-size: 12.5px;
    color: #7c2d12;
    background: #fffbeb;
    border: 1px solid #fde68a;
    border-radius: 6px;
    padding: 8px 10px;
    margin-bottom: 10px;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
  }}
  th, td {{
    padding: 6px 8px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }}
  th {{
    background: var(--surface-alt);
    font-size: 11px;
    font-weight: 700;
    color: var(--muted);
    white-space: nowrap;
  }}
  td.mono {{ font-family: var(--mono); white-space: nowrap; }}
  td.copyable {{ cursor: pointer; }}
  td.copyable:hover {{ background: var(--accent-soft); color: #084d92; }}
  td.copyable.copied {{ background: var(--ok-soft); color: var(--ok); }}
  tr.highlight td {{ background: var(--accent-soft); }}
  tr.done td {{ opacity: 0.65; }}
  .table-wrap {{ overflow-x: auto; }}
  .hidden {{ display: none !important; }}

  .toast {{
    position: fixed;
    bottom: 18px;
    right: 18px;
    background: #18212b;
    color: #fff;
    font-size: 12px;
    font-weight: 600;
    padding: 8px 14px;
    border-radius: 8px;
    opacity: 0;
    pointer-events: none;
    transform: translateY(6px);
    transition: opacity 0.16s, transform 0.16s;
    z-index: 60;
  }}
  .toast.show {{ opacity: 1; transform: translateY(0); }}

  @media print {{
    header {{ position: static; }}
    .header-controls, .toast {{ display: none !important; }}
    main {{ display: block; padding: 10px; }}
    .plan-col {{ position: static; margin-bottom: 16px; max-width: 480px; }}
    .zone-card {{ break-inside: avoid; margin-bottom: 10px; }}
  }}
</style>
</head>
<body>
<header>
  <div class="title-block">
    <h1 id="page-title"></h1>
    <div class="title-meta" id="page-meta"></div>
  </div>
  <div class="header-controls">
    <div class="progress-wrap">
      <div class="progress-bar"><div class="progress-fill" id="progress-fill"></div></div>
      <span id="progress-text">0 / 0 done</span>
    </div>
    <div class="segmented" role="tablist" aria-label="View mode">
      <button class="btn active" id="btn-cards" type="button">Cards</button>
      <button class="btn" id="btn-table" type="button">Table</button>
    </div>
    <button class="btn" id="btn-reset" type="button">Reset Checks</button>
  </div>
</header>

<main>
  <aside class="plan-col">
    <div id="fc3-slot"></div>
    <div class="panel">
      <div class="panel-head">
        <span>Calibrated Plan (Click Zone to Jump)</span>
        <span id="plan-units"></span>
      </div>
      <div class="plan-stage">
        <img alt="Calibrated top-view floor plan" src="data:image/png;base64,{png_b64}">
        <svg id="plan-svg" viewBox="{x0:.4f} {-y1:.4f} {world_w:.4f} {world_h:.4f}" preserveAspectRatio="none"></svg>
      </div>
    </div>
    <div class="panel">
      <div class="panel-head">
        <span>Background Picture Calibration</span>
        <span>Zero Margin</span>
      </div>
      <div class="calib-body">
        <div class="calib-grid" id="calib-grid"></div>
        <div class="hint" id="calib-hint"></div>
      </div>
    </div>
  </aside>

  <section class="cards-col">
    <div id="cards-view"></div>
    <div id="table-view" class="panel hidden">
      <div class="panel-head">
        <span>All Audience Zones (Click Any Cell to Copy)</span>
        <span id="table-hint"></span>
      </div>
      <div class="table-wrap" id="table-wrap"></div>
    </div>
  </section>
</main>

<div class="toast" id="toast"></div>

<script>
(() => {{
  const DATA = {data_json};
  const STORAGE_KEY = "vm_focus3_done_" + DATA.stem + "_" + DATA.fingerprint;
  let doneMap = {{}};
  try {{
    doneMap = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{{}}") || {{}};
  }} catch (_err) {{
    doneMap = {{}};
  }}

  const saveDone = () => {{
    try {{ localStorage.setItem(STORAGE_KEY, JSON.stringify(doneMap)); }} catch (_err) {{}}
  }};

  const el = (tag, cls, text) => {{
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }};

  const toastEl = document.getElementById("toast");
  let toastTimer = null;
  const showToast = (msg) => {{
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), 1300);
  }};

  const copyValue = async (val, node) => {{
    const str = String(val);
    try {{
      await navigator.clipboard.writeText(str);
    }} catch (_err) {{
      const ta = document.createElement("textarea");
      ta.value = str;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {{ document.execCommand("copy"); }} catch (_e2) {{}}
      document.body.removeChild(ta);
    }}
    if (node) {{
      node.classList.add("copied");
      setTimeout(() => node.classList.remove("copied"), 900);
    }}
    showToast("Copied: " + str);
  }};

  const makeField = (label, value, unit) => {{
    const btn = el("button", "field");
    btn.type = "button";
    btn.appendChild(el("span", "flabel", label));
    const valWrap = el("span", "fval", value);
    if (unit) valWrap.appendChild(el("span", "funit", unit));
    btn.appendChild(valWrap);
    btn.addEventListener("click", () => copyValue(value, btn));
    return btn;
  }};

  // Header
  document.getElementById("page-title").textContent = "EASE Focus 3 Worksheet — " + DATA.stem;
  const meta = document.getElementById("page-meta");
  meta.appendChild(el("span", "pill accent", "Units: " + DATA.units));
  meta.appendChild(el("span", "pill ok", DATA.exact_count + " exact zone" + (DATA.exact_count === 1 ? "" : "s")));
  if (DATA.manual_count > 0) {{
    meta.appendChild(el("span", "pill manual", DATA.manual_count + " manual trace"));
  }}
  meta.appendChild(el("span", null, "Orientation: 0° = -X, -90° = +Y (toward stage)"));
  document.getElementById("plan-units").textContent = DATA.units;

  if (DATA.fc3_filename) {{
    const slot = document.getElementById("fc3-slot");
    const box = el("div", "fc3-banner");
    box.appendChild(el("strong", null, "Native project exported: "));
    box.appendChild(el("code", null, DATA.fc3_filename));
    box.appendChild(el("span", null, " — open directly in EASE Focus 3 to skip manual entry for exact zones."));
    slot.appendChild(box);
  }}

  // Calibration card
  const b = DATA.bounds;
  const calibGrid = document.getElementById("calib-grid");
  calibGrid.appendChild(makeField("Image Width", b.w.toFixed(3), DATA.units));
  calibGrid.appendChild(makeField("Image Height", b.h.toFixed(3), DATA.units));
  calibGrid.appendChild(makeField("Origin X from Left", b.origin_x.toFixed(3), DATA.units));
  calibGrid.appendChild(makeField("Origin Y from Bottom", b.origin_y.toFixed(3), DATA.units));
  calibGrid.appendChild(makeField("Min X / Max X", b.x0.toFixed(3) + " to " + b.x1.toFixed(3), DATA.units));
  calibGrid.appendChild(makeField("Min Y / Max Y", b.y0.toFixed(3) + " to " + b.y1.toFixed(3), DATA.units));
  const hint = document.getElementById("calib-hint");
  hint.textContent = "PNG: " + DATA.png_filename + " · CSV: " + DATA.csv_filename + " · Ear offsets (keep separate from floor Z): Sitting +" + DATA.seated_ear + " " + DATA.units + ", Standing +" + DATA.standing_ear + " " + DATA.units + ".";

  // SVG overlay
  const svg = document.getElementById("plan-svg");
  const svgNS = "http://www.w3.org/2000/svg";
  const polyEls = {{}};
  const cardEls = {{}};
  const rowEls = {{}};

  const setHighlight = (zid, on) => {{
    if (polyEls[zid]) polyEls[zid].classList.toggle("highlight", on);
    if (cardEls[zid]) cardEls[zid].classList.toggle("highlight", on);
    if (rowEls[zid]) rowEls[zid].classList.toggle("highlight", on);
  }};

  const updateProgress = () => {{
    const total = DATA.zones.length;
    const done = DATA.zones.filter((z) => !!doneMap[z.id]).length;
    const pct = total ? Math.round((done / total) * 100) : 0;
    document.getElementById("progress-fill").style.width = pct + "%";
    document.getElementById("progress-text").textContent = done + " / " + total + " done";
    DATA.zones.forEach((z) => {{
      const isDone = !!doneMap[z.id];
      if (cardEls[z.id]) {{
        cardEls[z.id].classList.toggle("done", isDone);
        const cb = cardEls[z.id].querySelector('input[type="checkbox"]');
        if (cb) cb.checked = isDone;
      }}
      if (rowEls[z.id]) {{
        rowEls[z.id].classList.toggle("done", isDone);
        const cb = rowEls[z.id].querySelector('input[type="checkbox"]');
        if (cb) cb.checked = isDone;
      }}
      if (polyEls[z.id]) polyEls[z.id].classList.toggle("done", isDone);
    }});
  }};

  const jumpToZone = (zid) => {{
    const target = !document.getElementById("cards-view").classList.contains("hidden")
      ? cardEls[zid]
      : rowEls[zid];
    if (target) {{
      target.scrollIntoView({{ behavior: "smooth", block: "center" }});
      setHighlight(zid, true);
      setTimeout(() => setHighlight(zid, false), 1200);
    }}
  }};

  DATA.zones.forEach((z) => {{
    if (z.points && z.points.length >= 3) {{
      const poly = document.createElementNS(svgNS, "polygon");
      poly.setAttribute("points", z.points.map((p) => p[0].toFixed(3) + "," + (-p[1]).toFixed(3)).join(" "));
      poly.setAttribute("class", "plan-poly" + (z.is_manual ? " manual" : ""));
      const title = document.createElementNS(svgNS, "title");
      title.textContent = z.id + " · " + z.layer + " (" + z.shape + ")";
      poly.appendChild(title);
      poly.addEventListener("mouseenter", () => setHighlight(z.id, true));
      poly.addEventListener("mouseleave", () => setHighlight(z.id, false));
      poly.addEventListener("click", () => jumpToZone(z.id));
      svg.appendChild(poly);
      polyEls[z.id] = poly;
    }}
  }});

  // Cards view
  const cardsView = document.getElementById("cards-view");
  DATA.zones.forEach((z) => {{
    const card = el("article", "zone-card" + (z.is_manual ? " manual" : ""));
    card.id = "card-" + z.id;
    card.addEventListener("mouseenter", () => setHighlight(z.id, true));
    card.addEventListener("mouseleave", () => setHighlight(z.id, false));

    const head = el("div", "zone-head");
    const checkWrap = el("label", "zone-check");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.addEventListener("change", () => {{
      doneMap[z.id] = cb.checked;
      saveDone();
      updateProgress();
    }});
    checkWrap.appendChild(cb);
    checkWrap.appendChild(el("span", "zone-id", z.id));
    head.appendChild(checkWrap);
    head.appendChild(el("span", "zone-layer", z.layer));
    head.appendChild(el("span", z.is_manual ? "pill manual" : "pill", z.is_manual ? "Manual Trace" : z.shape));
    if (z.status === "decomposed") {{
      head.appendChild(el("span", "pill accent", "Decomposed"));
    }}
    if (!z.is_manual && Math.abs(parseFloat(z.rake_deg || "0")) > 0.05) {{
      head.appendChild(el("span", "pill accent", "Rake " + z.rake_deg + "°"));
    }}
    card.appendChild(head);

    const body = el("div", "zone-body");
    if (z.is_manual) {{
      body.appendChild(el("div", "manual-note", z.notes || "Non-rectangular/non-symmetric polygon; trace manually over the calibrated plan underlay."));
      if (z.points && z.points.length) {{
        const wrap = el("div", "table-wrap");
        const tbl = el("table");
        const thead = el("thead");
        const hr = el("tr");
        ["Corner", "X (" + DATA.units + ")", "Y (" + DATA.units + ")", "Z Floor (" + DATA.units + ")"].forEach((h) => hr.appendChild(el("th", null, h)));
        thead.appendChild(hr);
        tbl.appendChild(thead);
        const tb = el("tbody");
        z.points.forEach((pt, idx) => {{
          const tr = el("tr");
          tr.appendChild(el("td", "mono", "P" + (idx + 1)));
          [pt[0].toFixed(2), pt[1].toFixed(2), pt[2].toFixed(2)].forEach((val) => {{
            const td = el("td", "mono copyable", val);
            td.addEventListener("click", () => copyValue(val, td));
            tr.appendChild(td);
          }});
          tb.appendChild(tr);
        }});
        tbl.appendChild(tb);
        wrap.appendChild(tbl);
        body.appendChild(wrap);
      }}
    }} else {{
      body.appendChild(el("div", "prop-section", "Object Properties (Top to Bottom)"));
      const g1 = el("div", "prop-grid wide");
      g1.appendChild(makeField("Label", z.label));
      g1.appendChild(makeField("Orientation [°]", z.orientation, "°"));
      g1.appendChild(makeField("Depth", z.plan_depth, DATA.units));
      if (z.shape === "Trapezoid" || z.shape === "Right Trapezoid") {{
        g1.appendChild(makeField("Front Width", z.front_width, DATA.units));
        g1.appendChild(makeField("Back Width", z.back_width, DATA.units));
      }} else {{
        g1.appendChild(makeField("Width", z.front_width, DATA.units));
      }}
      body.appendChild(g1);

      if (z.shape === "Right Trapezoid") {{
        body.appendChild(el("div", "prop-section", "Right-Angle Edge Anchor (Focus 3 X / Y)"));
        const g2 = el("div", "prop-grid");
        g2.appendChild(makeField("Right-Angle Anchor X", z.anchor_x, DATA.units));
        g2.appendChild(makeField("Right-Angle Anchor Y", z.anchor_y, DATA.units));
        if (z.right_angle_side) {{
          g2.appendChild(makeField("Right-Angle Side", z.right_angle_side));
        }}
        g2.appendChild(makeField("Front Center X (ref)", z.front_x, DATA.units));
        g2.appendChild(makeField("Front Center Y (ref)", z.front_y, DATA.units));
        body.appendChild(g2);
      }} else {{
        body.appendChild(el("div", "prop-section", "Position (Front Center & Zone Center)"));
        const g2 = el("div", "prop-grid");
        g2.appendChild(makeField("Front Center X", z.front_x, DATA.units));
        g2.appendChild(makeField("Front Center Y", z.front_y, DATA.units));
        g2.appendChild(makeField("Zone Center X (.fc3)", z.anchor_x, DATA.units));
        g2.appendChild(makeField("Zone Center Y (.fc3)", z.anchor_y, DATA.units));
        body.appendChild(g2);
      }}

      body.appendChild(el("div", "prop-section", "Audience Area 1 Profile (Floor Elevation)"));
      const g3 = el("div", "prop-grid");
      g3.appendChild(makeField("A: D", z.start_d, DATA.units));
      g3.appendChild(makeField("A: Z", z.start_z, DATA.units));
      g3.appendChild(makeField("B: D", z.end_d, DATA.units));
      g3.appendChild(makeField("B: Z", z.end_z, DATA.units));
      body.appendChild(g3);

      const ref = el("div", "ref-row");
      ref.appendChild(el("span", null, "Slope Length: " + z.slope_length + " " + DATA.units));
      ref.appendChild(el("span", null, "Rake: " + z.rake_deg + "°"));
      ref.appendChild(el("span", null, "Ear Height: Sitting (+" + DATA.seated_ear + " " + DATA.units + ") / Standing (+" + DATA.standing_ear + " " + DATA.units + ")"));
      if (z.notes) ref.appendChild(el("span", null, z.notes));
      body.appendChild(ref);
    }}
    card.appendChild(body);
    cardsView.appendChild(card);
    cardEls[z.id] = card;
  }});

  // Table view
  document.getElementById("table-hint").textContent = "Units: " + DATA.units;
  const tableWrap = document.getElementById("table-wrap");
  const tbl = el("table");
  const thead = el("thead");
  const thr = el("tr");
  ["Done", "Zone", "Layer", "Shape", "Ori°", "Front X", "Front Y", "Width", "Depth", "A (D / Z)", "B (D / Z)", "Rake°"].forEach((h) => thr.appendChild(el("th", null, h)));
  thead.appendChild(thr);
  tbl.appendChild(thead);
  const tbody = el("tbody");
  DATA.zones.forEach((z) => {{
    const tr = el("tr");
    tr.addEventListener("mouseenter", () => setHighlight(z.id, true));
    tr.addEventListener("mouseleave", () => setHighlight(z.id, false));
    const tdCb = el("td");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.addEventListener("change", () => {{
      doneMap[z.id] = cb.checked;
      saveDone();
      updateProgress();
    }});
    tdCb.appendChild(cb);
    tr.appendChild(tdCb);

    const addCell = (val, cls, copyVal) => {{
      const td = el("td", cls, val);
      if (copyVal !== undefined && copyVal !== "") {{
        td.classList.add("copyable");
        td.addEventListener("click", () => copyValue(copyVal, td));
      }}
      tr.appendChild(td);
    }};
    addCell(z.id, "mono", z.label);
    addCell(z.layer, null);
    addCell(z.is_manual ? "Manual Trace" : z.shape, null);
    if (z.is_manual) {{
      const td = el("td", null, z.notes || "Trace manually over plan underlay.");
      td.colSpan = 8;
      tr.appendChild(td);
    }} else {{
      addCell(z.orientation, "mono", z.orientation);
      addCell(z.front_x, "mono", z.front_x);
      addCell(z.front_y, "mono", z.front_y);
      const wTxt = (z.shape === "Trapezoid" || z.shape === "Right Trapezoid") ? z.front_width + " / " + z.back_width : z.front_width;
      addCell(wTxt, "mono", z.front_width);
      addCell(z.plan_depth, "mono", z.plan_depth);
      addCell(z.start_d + " / " + z.start_z, "mono", z.start_z);
      addCell(z.end_d + " / " + z.end_z, "mono", z.end_z);
      addCell(z.rake_deg, "mono", z.rake_deg);
    }}
    tbody.appendChild(tr);
    rowEls[z.id] = tr;
  }});
  tbl.appendChild(tbody);
  tableWrap.appendChild(tbl);

  // View toggle
  const btnCards = document.getElementById("btn-cards");
  const btnTable = document.getElementById("btn-table");
  const tableView = document.getElementById("table-view");
  btnCards.addEventListener("click", () => {{
    btnCards.classList.add("active");
    btnTable.classList.remove("active");
    cardsView.classList.remove("hidden");
    tableView.classList.add("hidden");
  }});
  btnTable.addEventListener("click", () => {{
    btnTable.classList.add("active");
    btnCards.classList.remove("active");
    tableView.classList.remove("hidden");
    cardsView.classList.add("hidden");
  }});
  document.getElementById("btn-reset").addEventListener("click", () => {{
    doneMap = {{}};
    saveDone();
    updateProgress();
  }});

  updateProgress();
}})();
</script>
</body>
</html>
"""


def write_focus3_worksheet_html(out_path: Path, **kwargs: Any) -> Path:
    """Write the self-contained HTML worksheet to ``out_path``."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_focus3_worksheet_html(**kwargs), encoding="utf-8")
    return out
