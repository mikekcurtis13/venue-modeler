"""Self-contained zero-CDN interactive WebGL 3D viewer for EASE room models.

Generates a single offline HTML file showing:
  - Orbit / pan / zoom 3D room model with two-sided lighting and X-ray opacity
  - Camera presets: Iso, Plan (Top), Front, Side, Stage POV
  - Layer visibility toggles with fixed surface-role colours
  - Inward-normal centroid arrow toggle
  - Click-to-measure tape tool (screen-space snap to visible vertices, ft-in / m)
  - QA PASS/FAIL badge, Sanity Receipt dimensions, and 3D defect overlays

All dynamic text is rendered via textContent and JSON is safely escaped for
inline <script> embedding. Uses non-indexed WebGL 1 drawArrays() so models with
>65,535 vertices never overflow 16-bit element indices.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, unquote, urlparse

import numpy as np


def _round_finite(val: float, digits: int = 4) -> float:
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite coordinate or metric in viewer export: {val!r}")
    return round(f, digits)


def _hex_to_rgb01(hex_color: str) -> List[float]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return [0.6, 0.65, 0.7]
    return [
        round(int(h[0:2], 16) / 255.0, 4),
        round(int(h[2:4], 16) / 255.0, 4),
        round(int(h[4:6], 16) / 255.0, 4),
    ]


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


def _sanitize_defect_edges(edges: Sequence[Dict[str, Any]]) -> List[List[float]]:
    out: List[List[float]] = []
    for e in edges or []:
        p0 = e.get("p0_ft")
        p1 = e.get("p1_ft")
        if p0 and p1 and len(p0) == 3 and len(p1) == 3:
            out.append([
                _round_finite(p0[0]),
                _round_finite(p0[1]),
                _round_finite(p0[2]),
                _round_finite(p1[0]),
                _round_finite(p1[1]),
                _round_finite(p1[2]),
            ])
    return out


def _layer_color_lookup(layer: str) -> str:
    # Local import to avoid circular module dependency
    if __package__:
        from .check_model import layer_color
    else:
        from check_model import layer_color

    return layer_color(layer)


def _build_viewer_payload(
    faces: Sequence[Any],
    report: Any,
    title: str,
    default_units: str = "ft",
) -> Dict[str, Any]:
    """Normalize geometry (inches -> feet) and QA report into compact viewer JSON."""
    unit_mode = "m" if str(default_units).strip().lower() == "m" else "ft"
    layer_faces: Dict[str, List[Any]] = {}
    for f in faces:
        layer_faces.setdefault(f.layer, []).append(f)

    # Global bounds in feet from extracted geometry
    all_pts_ft: List[np.ndarray] = []
    layers_payload: List[Dict[str, Any]] = []

    for layer in sorted(layer_faces.keys()):
        group = layer_faces[layer]
        color_hex = _layer_color_lookup(layer)
        color_rgb = _hex_to_rgb01(color_hex)
        is_audience = layer.upper().startswith("AUDIENCE")

        layer_verts: List[float] = []
        layer_tris: List[int] = []
        layer_edges: List[int] = []
        layer_normals: List[float] = []
        vert_offset = 0

        for f in group:
            pts_ft = np.asarray(f.vertices, dtype=float) / 12.0
            if pts_ft.size == 0:
                continue
            all_pts_ft.append(pts_ft)
            for p in pts_ft:
                layer_verts.extend([_round_finite(p[0]), _round_finite(p[1]), _round_finite(p[2])])

            for i0, i1, i2 in f.triangles:
                layer_tris.extend([vert_offset + int(i0), vert_offset + int(i1), vert_offset + int(i2)])

            for a, b in f.boundary_edges:
                layer_edges.extend([vert_offset + int(a), vert_offset + int(b)])

            # Inward normal arrow starting inside the face: centroid of largest triangle
            # (guaranteed strictly inside concave, U-shaped, and holed polygons).
            if f.triangles:
                best_area = -1.0
                centroid = pts_ft[f.triangles[0][0]]
                for i0, i1, i2 in f.triangles:
                    p0, p1, p2 = pts_ft[i0], pts_ft[i1], pts_ft[i2]
                    a = float(np.linalg.norm(np.cross(p1 - p0, p2 - p0)))
                    if a > best_area:
                        best_area = a
                        centroid = (p0 + p1 + p2) / 3.0
            else:
                centroid = pts_ft.mean(axis=0)
            n = np.asarray(f.normal, dtype=float)
            n_len = float(np.linalg.norm(n))
            if n_len > 1e-8:
                n = n / n_len
                layer_normals.extend([
                    _round_finite(centroid[0]),
                    _round_finite(centroid[1]),
                    _round_finite(centroid[2]),
                    _round_finite(n[0]),
                    _round_finite(n[1]),
                    _round_finite(n[2]),
                ])

            vert_offset += len(pts_ft)

        layers_payload.append({
            "name": layer,
            "color": color_hex,
            "rgb": color_rgb,
            "is_audience": is_audience,
            "face_count": len(group),
            "verts": layer_verts,
            "tris": layer_tris,
            "edges": layer_edges,
            "normals": layer_normals,
        })

    if all_pts_ft:
        stacked = np.vstack(all_pts_ft)
        mins = stacked.min(axis=0)
        maxs = stacked.max(axis=0)
        bbox = {
            "x": [_round_finite(mins[0]), _round_finite(maxs[0])],
            "y": [_round_finite(mins[1]), _round_finite(maxs[1])],
            "z": [_round_finite(mins[2]), _round_finite(maxs[2])],
        }
    else:
        bbox = {"x": [-10.0, 10.0], "y": [-10.0, 10.0], "z": [0.0, 10.0]}

    defects = getattr(report, "defects", {}) or {}
    measured = getattr(report, "measured_dims_ft", {}) or {}
    measured_clean: Dict[str, Any] = {}
    for k, v in measured.items():
        measured_clean[str(k)] = _round_finite(v, 2) if v is not None and math.isfinite(float(v)) else None

    dim_checks = []
    for chk in getattr(report, "dimension_checks", []) or []:
        dim_checks.append({
            "key": str(chk.get("key", "")),
            "passed": bool(chk.get("passed", False)),
            "expected_ft": _round_finite(chk["expected_ft"], 3) if chk.get("expected_ft") is not None else None,
            "actual_ft": _round_finite(chk["actual_ft"], 3) if chk.get("actual_ft") is not None else None,
            "delta_ft": _round_finite(chk["delta_ft"], 3) if chk.get("delta_ft") is not None else None,
            "message": str(chk.get("message", "")),
        })

    vol_ft3 = getattr(report, "volume_ft3", None)
    vol_clean = _round_finite(vol_ft3, 1) if vol_ft3 is not None and math.isfinite(float(vol_ft3)) else None

    def _sanitize_point_markers(items: Sequence[Dict[str, Any]], key: str) -> List[List[float]]:
        out: List[List[float]] = []
        for item in items or []:
            pt = item.get(key)
            if isinstance(pt, (list, tuple)) and len(pt) == 3:
                try:
                    out.append([_round_finite(pt[0]), _round_finite(pt[1]), _round_finite(pt[2])])
                except ValueError:
                    continue
        return out

    return {
        "title": str(title),
        "units": unit_mode,
        "bbox": bbox,
        "layers": layers_payload,
        "defects": {
            "open_edges": _sanitize_defect_edges(defects.get("open_edges", [])),
            "flipped_edges": _sanitize_defect_edges(defects.get("flipped_edges", [])),
            "non_manifold_edges": _sanitize_defect_edges(defects.get("non_manifold_edges", [])),
            "non_planar_pts": _sanitize_point_markers(defects.get("non_planar", []), "worst_vertex_ft"),
            "overlap_pts": _sanitize_point_markers(defects.get("overlaps", []), "point_ft"),
        },
        "qa": {
            "passed": bool(getattr(report, "passed", False)),
            "units_code": int(getattr(report, "units_code", 0)),
            "units_ok": bool(getattr(report, "units_ok", False)),
            "face_count": int(getattr(report, "face_count", 0)),
            "structural_face_count": int(getattr(report, "structural_face_count", 0)),
            "audience_face_count": int(getattr(report, "audience_face_count", 0)),
            "three_d_face_count": int(getattr(report, "three_d_face_count", 0)),
            "open_edges": int(getattr(report, "open_edges", 0)),
            "flipped_edges": int(getattr(report, "flipped_edges", 0)),
            "non_manifold_edges": int(getattr(report, "non_manifold_edges", 0)),
            "non_planar_faces": int(getattr(report, "non_planar_faces", 0)),
            "overlapping_faces": int(getattr(report, "overlapping_faces", 0)),
            "volume_ft3": vol_clean,
            "volume_note": str(getattr(report, "volume_note", "")),
            "outdoor": bool(getattr(report, "outdoor", False)),
            "measured_dims_ft": measured_clean,
            "dimension_checks": dim_checks,
            "errors": [str(e) for e in getattr(report, "errors", []) or []],
            "warnings": [str(w) for w in getattr(report, "warnings", []) or []],
        },
    }


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #0f172a;
    --panel: rgba(15, 23, 42, 0.88);
    --border: rgba(148, 163, 184, 0.24);
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --pass: #22c55e;
    --fail: #ef4444;
    --warn: #f59e0b;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 13px;
  }
  #gl-canvas { display: block; width: 100%; height: 100%; cursor: grab; touch-action: none; user-select: none; -webkit-user-select: none; }
  #gl-canvas.dragging { cursor: grabbing; }
  #gl-canvas.measure { cursor: crosshair; }

  .hud {
    position: fixed; z-index: 10; background: var(--panel);
    border: 1px solid var(--border); border-radius: 10px;
    backdrop-filter: blur(10px); box-shadow: 0 8px 28px rgba(0,0,0,0.4);
  }
  #topbar {
    top: 12px; left: 12px; right: 12px; padding: 8px 12px;
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  }
  #model-title { font-weight: 700; font-size: 14px; margin-right: 4px; max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .badge {
    padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700;
    letter-spacing: 0.04em; text-transform: uppercase;
  }
  .badge.pass { background: rgba(34,197,94,0.2); color: #86efac; border: 1px solid rgba(34,197,94,0.5); }
  .badge.fail { background: rgba(239,68,68,0.22); color: #fca5a5; border: 1px solid rgba(239,68,68,0.55); }
  .btn-group { display: flex; gap: 4px; flex-wrap: wrap; }
  button {
    background: rgba(30, 41, 59, 0.9); color: var(--text);
    border: 1px solid var(--border); border-radius: 6px;
    padding: 4px 9px; font-size: 12px; cursor: pointer;
  }
  button:hover { border-color: var(--accent); color: #fff; }
  button.active { background: var(--accent); color: #0b1220; border-color: var(--accent); font-weight: 600; }
  .spacer { flex: 1; }

  #sidebar {
    top: 66px; left: 12px; width: 230px; max-height: calc(100% - 130px);
    overflow-y: auto; padding: 10px;
  }
  #qa-panel {
    top: 66px; right: 12px; width: 256px; max-height: calc(100% - 130px);
    overflow-y: auto; padding: 10px;
  }
  .hud.collapsed { display: none; }
  @media (max-width: 920px) {
    #sidebar, #qa-panel { max-width: calc(100% - 24px); }
    #model-title { max-width: 190px; }
  }
  .section-title {
    font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em;
    color: var(--muted); font-weight: 700; margin: 0 0 6px 0;
    display: flex; align-items: center; justify-content: space-between;
  }
  .layer-row {
    display: flex; align-items: center; gap: 7px; padding: 3px 2px;
    border-radius: 4px; cursor: pointer;
  }
  .layer-row:hover { background: rgba(255,255,255,0.05); }
  .swatch { width: 12px; height: 12px; border-radius: 3px; border: 1px solid rgba(255,255,255,0.35); flex-shrink: 0; }
  .layer-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
  .layer-count { color: var(--muted); font-size: 11px; }
  .control-block { margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border); }
  input[type="range"] { width: 100%; accent-color: var(--accent); }
  .kv { display: flex; justify-content: space-between; gap: 8px; padding: 2px 0; font-size: 12px; }
  .kv .k { color: var(--muted); }
  .kv .v { font-variant-numeric: tabular-nums; text-align: right; }
  .msg-list { margin: 4px 0 0 0; padding-left: 16px; font-size: 11px; line-height: 1.35; }
  .msg-err { color: #fca5a5; }
  .msg-warn { color: #fcd34d; }
  .msg-ok { color: #86efac; }

  #bottom-bar {
    bottom: 12px; left: 12px; right: 12px; padding: 6px 12px;
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    font-size: 12px; color: var(--muted);
  }
  #measure-readout { color: #f8fafc; font-weight: 600; font-variant-numeric: tabular-nums; }
  #snap-dot {
    position: fixed; width: 12px; height: 12px; border-radius: 50%;
    border: 2px solid #facc15; background: rgba(250,204,21,0.3);
    transform: translate(-50%, -50%); pointer-events: none; z-index: 20; display: none;
  }
  #fallback {
    position: fixed; inset: 0; display: none; align-items: center; justify-content: center;
    background: var(--bg); color: var(--text); text-align: center; padding: 24px; z-index: 50;
  }
</style>
</head>
<body>
<canvas id="gl-canvas"></canvas>
<div id="snap-dot"></div>

<div id="topbar" class="hud">
  <span id="model-title"></span>
  <span id="qa-badge" class="badge"></span>
  <div class="btn-group">
    <button id="btn-iso" type="button">Iso</button>
    <button id="btn-plan" type="button">Plan</button>
    <button id="btn-front" type="button">Front</button>
    <button id="btn-side" type="button">Side</button>
    <button id="btn-stage" type="button">Stage POV</button>
  </div>
  <div class="spacer"></div>
  <div class="btn-group">
    <button id="btn-toggle-layers" type="button">Layers</button>
    <button id="btn-toggle-qa" type="button">QA</button>
    <button id="btn-measure" type="button">Measure</button>
    <button id="btn-normals" type="button">Normals</button>
    <button id="btn-units" type="button">ft-in</button>
    <button id="btn-reset" type="button">Reset</button>
    <button id="btn-external" type="button" style="display:none;" title="Launch in default OS browser">External &#8599;</button>
  </div>
</div>

<div id="sidebar" class="hud">
  <div class="section-title">
    <span>Layers</span>
    <span>
      <button id="btn-layers-all" type="button" style="padding:1px 5px;font-size:10px;">All</button>
      <button id="btn-layers-none" type="button" style="padding:1px 5px;font-size:10px;">None</button>
    </span>
  </div>
  <div id="layer-list"></div>
  <div class="control-block">
    <div class="section-title"><span>X-Ray Opacity</span><span id="opacity-label">78%</span></div>
    <input id="opacity-slider" type="range" min="15" max="100" step="1" value="78">
  </div>
  <div class="control-block" style="font-size:11px;color:var(--muted);line-height:1.4;">
    Axes: <span style="color:#f87171;">+X Right</span> &middot;
    <span style="color:#4ade80;">+Y Stage</span> &middot;
    <span style="color:#60a5fa;">+Z Up</span><br>
    Drag: Orbit &middot; Shift/Right-drag: Pan &middot; Scroll: Zoom
  </div>
</div>

<div id="qa-panel" class="hud">
  <div class="section-title"><span>Dimensions &amp; QA</span></div>
  <div id="qa-stats"></div>
  <div id="dim-checks-wrap" class="control-block" style="display:none;">
    <div class="section-title"><span>Expected Dimensions</span></div>
    <ul id="dim-checks-list" class="msg-list"></ul>
  </div>
  <div id="err-wrap" class="control-block" style="display:none;">
    <div class="section-title"><span style="color:#fca5a5;">Errors</span></div>
    <ul id="err-list" class="msg-list"></ul>
  </div>
  <div id="warn-wrap" class="control-block" style="display:none;">
    <div class="section-title"><span style="color:#fcd34d;">Warnings</span></div>
    <ul id="warn-list" class="msg-list"></ul>
  </div>
</div>

<div id="bottom-bar" class="hud">
  <span id="hint-text">Click a camera preset or drag to orbit.</span>
  <span id="measure-readout"></span>
</div>

<div id="fallback">
  <div>
    <h2>WebGL Unavailable</h2>
    <p>This browser could not initialize a WebGL 1 context to display the 3D room model.</p>
  </div>
</div>

<script id="model-data" type="application/json">__MODEL_JSON__</script>
<script>
(function () {
  "use strict";

  const DATA = JSON.parse(document.getElementById("model-data").textContent);
  const canvas = document.getElementById("gl-canvas");
  const snapDot = document.getElementById("snap-dot");

  let unitMode = (DATA.units === "m") ? "m" : "ft"; // "ft" | "m"
  let globalOpacity = 0.78;
  let showNormals = false;
  let measureMode = false;
  let measurePts = []; // array of [x, y, z] in ft
  let hoverSnap = null; // [x, y, z] in ft

  // Populate safe header / QA text via textContent only
  document.getElementById("model-title").textContent = DATA.title || "EASE Room Model";
  const badge = document.getElementById("qa-badge");
  badge.textContent = DATA.qa.passed ? "PASS" : "FAIL";
  badge.classList.add(DATA.qa.passed ? "pass" : "fail");

  function fmtLen(ft) {
    if (ft === null || ft === undefined || !isFinite(ft)) return "n/a";
    if (unitMode === "m") return (ft * 0.3048).toFixed(2) + " m";
    const sign = ft < 0 ? "-" : "";
    const absIn = Math.round(Math.abs(ft) * 12);
    const wholeFt = Math.floor(absIn / 12);
    const remIn = absIn - wholeFt * 12;
    return sign + wholeFt + "'-" + remIn + '"';
  }

  function fmtVol(ft3) {
    if (ft3 === null || ft3 === undefined || !isFinite(ft3)) return "n/a";
    if (unitMode === "m") return (ft3 * 0.0283168466).toFixed(0) + " m\u00b3";
    return Math.round(ft3).toLocaleString() + " ft\u00b3";
  }

  function addKV(parent, k, v) {
    const row = document.createElement("div");
    row.className = "kv";
    const ke = document.createElement("span");
    ke.className = "k";
    ke.textContent = k;
    const ve = document.createElement("span");
    ve.className = "v";
    ve.textContent = v;
    row.appendChild(ke);
    row.appendChild(ve);
    parent.appendChild(row);
  }

  function renderQAPanel() {
    const stats = document.getElementById("qa-stats");
    stats.textContent = "";
    const m = DATA.qa.measured_dims_ft || {};
    addKV(stats, "Width (X)", fmtLen(m.width));
    addKV(stats, "Depth (Y)", fmtLen(m.depth));
    if (m.house_depth !== null && m.house_depth !== undefined) addKV(stats, "House Depth", fmtLen(m.house_depth));
    if (m.stage_depth !== null && m.stage_depth !== undefined) addKV(stats, "Stage Depth", fmtLen(m.stage_depth));
    if (m.stage_height !== null && m.stage_height !== undefined) addKV(stats, "Stage Height", fmtLen(m.stage_height));
    if (m.ceiling_min !== null && m.ceiling_max !== null && m.ceiling_min !== undefined && m.ceiling_max !== undefined) {
      addKV(stats, "Ceiling", fmtLen(m.ceiling_min) + " \u2013 " + fmtLen(m.ceiling_max));
    } else if (m.height !== null && m.height !== undefined) {
      addKV(stats, "Height (Z)", fmtLen(m.height));
    }
    if (!DATA.qa.units_ok) {
      addKV(stats, "Units WARNING", "UNVERIFIED ($INSUNITS=" + DATA.qa.units_code + ")");
    }
    const volText = fmtVol(DATA.qa.volume_ft3) + (DATA.qa.volume_note ? " (" + DATA.qa.volume_note + ")" : "");
    addKV(stats, "Volume", volText);
    addKV(stats, "Faces", DATA.qa.structural_face_count + " struct / " + DATA.qa.audience_face_count + " aud");
    addKV(stats, "Open / Flipped", DATA.qa.open_edges + " / " + DATA.qa.flipped_edges);
    if (DATA.qa.non_manifold_edges > 0 || DATA.qa.overlapping_faces > 0) {
      addKV(stats, "Non-man / Overlap", DATA.qa.non_manifold_edges + " / " + DATA.qa.overlapping_faces);
    }

    const chkWrap = document.getElementById("dim-checks-wrap");
    const chkList = document.getElementById("dim-checks-list");
    chkList.textContent = "";
    if (DATA.qa.dimension_checks && DATA.qa.dimension_checks.length) {
      chkWrap.style.display = "block";
      DATA.qa.dimension_checks.forEach(c => {
        const li = document.createElement("li");
        li.className = c.passed ? "msg-ok" : "msg-err";
        li.textContent = (c.passed ? "OK " : "FAIL ") + c.key + ": " + c.message;
        chkList.appendChild(li);
      });
    }

    const errWrap = document.getElementById("err-wrap");
    const errList = document.getElementById("err-list");
    errList.textContent = "";
    if (DATA.qa.errors && DATA.qa.errors.length) {
      errWrap.style.display = "block";
      DATA.qa.errors.forEach(msg => {
        const li = document.createElement("li");
        li.className = "msg-err";
        li.textContent = msg;
        errList.appendChild(li);
      });
    }

    const warnWrap = document.getElementById("warn-wrap");
    const warnList = document.getElementById("warn-list");
    warnList.textContent = "";
    if (DATA.qa.warnings && DATA.qa.warnings.length) {
      warnWrap.style.display = "block";
      DATA.qa.warnings.forEach(msg => {
        const li = document.createElement("li");
        li.className = "msg-warn";
        li.textContent = msg;
        warnList.appendChild(li);
      });
    }
  }

  // Layer visibility state
  const layerState = DATA.layers.map(l => ({
    meta: l,
    visible: true,
    triBuf: null,
    normBuf: null,
    triVertCount: 0,
    edgeBuf: null,
    edgeVertCount: 0,
    normalLineBuf: null,
    normalLineCount: 0,
    uniqueVerts: [],
  }));

  function buildLayerUI() {
    const list = document.getElementById("layer-list");
    list.textContent = "";
    layerState.forEach(ls => {
      const row = document.createElement("label");
      row.className = "layer-row";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = ls.visible;
      cb.addEventListener("change", () => {
        ls.visible = cb.checked;
        draw();
      });
      ls.checkbox = cb;

      const sw = document.createElement("span");
      sw.className = "swatch";
      sw.style.background = ls.meta.color;

      const nm = document.createElement("span");
      nm.className = "layer-name";
      nm.textContent = ls.meta.name;

      const cnt = document.createElement("span");
      cnt.className = "layer-count";
      cnt.textContent = String(ls.meta.face_count);

      row.appendChild(cb);
      row.appendChild(sw);
      row.appendChild(nm);
      row.appendChild(cnt);
      list.appendChild(row);
    });
  }

  renderQAPanel();
  buildLayerUI();

  // Initialize WebGL 1
  const gl = canvas.getContext("webgl", { antialias: true, alpha: false })
          || canvas.getContext("experimental-webgl", { antialias: true, alpha: false });
  if (!gl) {
    document.getElementById("fallback").style.display = "flex";
    return;
  }

  function compileShader(type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      throw new Error("Shader compile error: " + gl.getShaderInfoLog(sh));
    }
    return sh;
  }

  function makeProgram(vsSrc, fsSrc) {
    const prog = gl.createProgram();
    gl.attachShader(prog, compileShader(gl.VERTEX_SHADER, vsSrc));
    gl.attachShader(prog, compileShader(gl.FRAGMENT_SHADER, fsSrc));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      throw new Error("Program link error: " + gl.getProgramInfoLog(prog));
    }
    return prog;
  }

  const faceProg = makeProgram(
    "attribute vec3 aPos;\n" +
    "attribute vec3 aNorm;\n" +
    "uniform mat4 uMVP;\n" +
    "varying vec3 vNorm;\n" +
    "void main() {\n" +
    "  vNorm = aNorm;\n" +
    "  gl_Position = uMVP * vec4(aPos, 1.0);\n" +
    "}\n",
    "precision mediump float;\n" +
    "varying vec3 vNorm;\n" +
    "uniform vec3 uColor;\n" +
    "uniform float uAlpha;\n" +
    "void main() {\n" +
    "  vec3 n = normalize(vNorm);\n" +
    "  if (!gl_FrontFacing) n = -n;\n" +
    "  vec3 l1 = normalize(vec3(0.45, 0.35, 0.82));\n" +
    "  vec3 l2 = normalize(vec3(-0.6, -0.5, 0.35));\n" +
    "  float d1 = abs(dot(n, l1));\n" +
    "  float d2 = abs(dot(n, l2));\n" +
    "  float shade = 0.38 + 0.42 * d1 + 0.20 * d2;\n" +
    "  vec3 col = uColor * shade;\n" +
    "  if (!gl_FrontFacing) col = mix(col, vec3(0.95, 0.85, 0.72), 0.14);\n" +
    "  gl_FragColor = vec4(col, uAlpha);\n" +
    "}\n"
  );

  const lineProg = makeProgram(
    "attribute vec3 aPos;\n" +
    "uniform mat4 uMVP;\n" +
    "void main() { gl_Position = uMVP * vec4(aPos, 1.0); }\n",
    "precision mediump float;\n" +
    "uniform vec4 uColor;\n" +
    "void main() { gl_FragColor = uColor; }\n"
  );

  const faceLoc = {
    aPos: gl.getAttribLocation(faceProg, "aPos"),
    aNorm: gl.getAttribLocation(faceProg, "aNorm"),
    uMVP: gl.getUniformLocation(faceProg, "uMVP"),
    uColor: gl.getUniformLocation(faceProg, "uColor"),
    uAlpha: gl.getUniformLocation(faceProg, "uAlpha"),
  };
  const lineLoc = {
    aPos: gl.getAttribLocation(lineProg, "aPos"),
    uMVP: gl.getUniformLocation(lineProg, "uMVP"),
    uColor: gl.getUniformLocation(lineProg, "uColor"),
  };

  // Bounding box metrics
  const bb = DATA.bbox;
  const cx0 = 0.5 * (bb.x[0] + bb.x[1]);
  const cy0 = 0.5 * (bb.y[0] + bb.y[1]);
  const cz0 = 0.5 * (bb.z[0] + bb.z[1]);
  const spanX = Math.max(bb.x[1] - bb.x[0], 1);
  const spanY = Math.max(bb.y[1] - bb.y[0], 1);
  const spanZ = Math.max(bb.z[1] - bb.z[0], 1);
  const maxSpan = Math.max(spanX, spanY, spanZ);
  const arrowLen = Math.max(1.2, Math.min(4.0, maxSpan * 0.04));

  function makeBuf(arr) {
    const b = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(arr), gl.STATIC_DRAW);
    return b;
  }

  // Upload non-indexed arrays (avoids WebGL 1 65,535-vertex index cap)
  layerState.forEach(ls => {
    const v = ls.meta.verts;
    const t = ls.meta.tris;
    const e = ls.meta.edges;
    const nArr = ls.meta.normals;

    const posOut = [];
    const normOut = [];
    for (let i = 0; i < t.length; i += 3) {
      const i0 = t[i] * 3, i1 = t[i + 1] * 3, i2 = t[i + 2] * 3;
      const ax = v[i0], ay = v[i0 + 1], az = v[i0 + 2];
      const bx = v[i1], by = v[i1 + 1], bz = v[i1 + 2];
      const cx = v[i2], cy = v[i2 + 1], cz = v[i2 + 2];
      const ux = bx - ax, uy = by - ay, uz = bz - az;
      const wx = cx - ax, wy = cy - ay, wz = cz - az;
      let nx = uy * wz - uz * wy;
      let ny = uz * wx - ux * wz;
      let nz = ux * wy - uy * wx;
      const len = Math.hypot(nx, ny, nz) || 1;
      nx /= len; ny /= len; nz /= len;
      posOut.push(ax, ay, az, bx, by, bz, cx, cy, cz);
      normOut.push(nx, ny, nz, nx, ny, nz, nx, ny, nz);
    }
    ls.triVertCount = posOut.length / 3;
    if (ls.triVertCount > 0) {
      ls.triBuf = makeBuf(posOut);
      ls.normBuf = makeBuf(normOut);
    }

    const edgeOut = [];
    for (let i = 0; i < e.length; i += 2) {
      const i0 = e[i] * 3, i1 = e[i + 1] * 3;
      edgeOut.push(v[i0], v[i0 + 1], v[i0 + 2], v[i1], v[i1 + 1], v[i1 + 2]);
    }
    ls.edgeVertCount = edgeOut.length / 3;
    if (ls.edgeVertCount > 0) ls.edgeBuf = makeBuf(edgeOut);

    const nLines = [];
    for (let i = 0; i < nArr.length; i += 6) {
      const px = nArr[i], py = nArr[i + 1], pz = nArr[i + 2];
      const dx = nArr[i + 3], dy = nArr[i + 4], dz = nArr[i + 5];
      nLines.push(px, py, pz, px + dx * arrowLen, py + dy * arrowLen, pz + dz * arrowLen);
    }
    ls.normalLineCount = nLines.length / 3;
    if (ls.normalLineCount > 0) ls.normalLineBuf = makeBuf(nLines);

    // Deduplicate vertices for snappy cursor picking
    const seen = new Set();
    for (let i = 0; i < v.length; i += 3) {
      const key = v[i].toFixed(2) + "," + v[i + 1].toFixed(2) + "," + v[i + 2].toFixed(2);
      if (!seen.has(key)) {
        seen.add(key);
        ls.uniqueVerts.push([v[i], v[i + 1], v[i + 2]]);
      }
    }
  });

  // Defect buffers
  function makeDefectBuf(edges) {
    const out = [];
    (edges || []).forEach(e => out.push(e[0], e[1], e[2], e[3], e[4], e[5]));
    return { buf: out.length ? makeBuf(out) : null, count: out.length / 3 };
  }
  function makePointCrossBuf(pts, half) {
    const out = [];
    (pts || []).forEach(p => {
      const x = p[0], y = p[1], z = p[2];
      out.push(x - half, y, z, x + half, y, z);
      out.push(x, y - half, z, x, y + half, z);
      out.push(x, y, z - half, x, y, z + half);
    });
    return { buf: out.length ? makeBuf(out) : null, count: out.length / 3 };
  }
  const openBuf = makeDefectBuf(DATA.defects.open_edges);
  const flipBuf = makeDefectBuf(DATA.defects.flipped_edges);
  const nonManBuf = makeDefectBuf(DATA.defects.non_manifold_edges);
  const markerHalf = Math.max(0.8, maxSpan * 0.015);
  const nonPlanarBuf = makePointCrossBuf(DATA.defects.non_planar_pts, markerHalf);
  const overlapBuf = makePointCrossBuf(DATA.defects.overlap_pts, markerHalf);

  // Origin axes triad
  const axLen = Math.max(4, maxSpan * 0.12);
  const axisXBuf = makeBuf([0, 0, 0.02, axLen, 0, 0.02]);
  const axisYBuf = makeBuf([0, 0, 0.02, 0, axLen, 0.02]);
  const axisZBuf = makeBuf([0, 0, 0, 0, 0, axLen]);

  // Dynamic measure line buffer
  const measureBuf = gl.createBuffer();

  // Camera state (Z-up)
  const cam = { target: [cx0, cy0, cz0], yaw: -0.96, pitch: 0.42, dist: maxSpan * 1.45 };
  let lastMVP = null;

  // Minimal column-major 4x4 matrix math
  function mulMat4(a, b) {
    const out = new Float32Array(16);
    for (let c = 0; c < 4; c++) {
      for (let r = 0; r < 4; r++) {
        out[c * 4 + r] =
          a[0 * 4 + r] * b[c * 4 + 0] +
          a[1 * 4 + r] * b[c * 4 + 1] +
          a[2 * 4 + r] * b[c * 4 + 2] +
          a[3 * 4 + r] * b[c * 4 + 3];
      }
    }
    return out;
  }

  function perspective(fovY, aspect, near, far) {
    const f = 1.0 / Math.tan(fovY * 0.5);
    const nf = 1.0 / (near - far);
    return new Float32Array([
      f / aspect, 0, 0, 0,
      0, f, 0, 0,
      0, 0, (far + near) * nf, -1,
      0, 0, 2 * far * near * nf, 0,
    ]);
  }

  function normalize3(v) {
    const l = Math.hypot(v[0], v[1], v[2]) || 1;
    return [v[0] / l, v[1] / l, v[2] / l];
  }
  function cross3(a, b) {
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  }
  function dot3(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

  function lookAt(eye, target, upHint) {
    const f = normalize3([target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]]);
    const r = normalize3(cross3(f, upHint));
    const u = cross3(r, f);
    return new Float32Array([
      r[0], u[0], -f[0], 0,
      r[1], u[1], -f[1], 0,
      r[2], u[2], -f[2], 0,
      -dot3(r, eye), -dot3(u, eye), dot3(f, eye), 1,
    ]);
  }

  function getCameraVectors() {
    const cp = Math.cos(cam.pitch), sp = Math.sin(cam.pitch);
    const sy = Math.sin(cam.yaw), cy = Math.cos(cam.yaw);
    const offsetDir = [cp * sy, -cp * cy, sp];
    const eye = [
      cam.target[0] + offsetDir[0] * cam.dist,
      cam.target[1] + offsetDir[1] * cam.dist,
      cam.target[2] + offsetDir[2] * cam.dist,
    ];
    const f = normalize3([cam.target[0] - eye[0], cam.target[1] - eye[1], cam.target[2] - eye[2]]);
    const r = normalize3(cross3(f, [0, 0, 1]));
    const u = cross3(r, f);
    return { eye, f, r, u };
  }

  function projectPoint(pt, mvp, width, height) {
    const x = pt[0], y = pt[1], z = pt[2];
    const cx = mvp[0] * x + mvp[4] * y + mvp[8] * z + mvp[12];
    const cy = mvp[1] * x + mvp[5] * y + mvp[9] * z + mvp[13];
    const cz = mvp[2] * x + mvp[6] * y + mvp[10] * z + mvp[14];
    const cw = mvp[3] * x + mvp[7] * y + mvp[11] * z + mvp[15];
    if (cw <= 0.001) return null;
    const ndcX = cx / cw, ndcY = cy / cw, ndcZ = cz / cw;
    if (ndcZ < -1 || ndcZ > 1) return null;
    return {
      sx: (ndcX * 0.5 + 0.5) * width,
      sy: (0.5 - ndcY * 0.5) * height,
      ndcZ: ndcZ,
    };
  }

  function resize() {
    const tb = document.getElementById('topbar');
    if (tb) {
      const panelTop = Math.ceil(tb.getBoundingClientRect().bottom) + 8;
      const maxH = 'calc(100% - ' + (panelTop + 64) + 'px)';
      const sb = document.getElementById('sidebar');
      const qp = document.getElementById('qa-panel');
      if (sb) { sb.style.top = panelTop + 'px'; sb.style.maxHeight = maxH; }
      if (qp) { qp.style.top = panelTop + 'px'; qp.style.maxHeight = maxH; }
    }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.floor(window.innerWidth * dpr);
    const h = Math.floor(window.innerHeight * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
  }

  function drawLineBuf(buf, count, color, mvp) {
    if (!buf || count <= 0) return;
    if (faceLoc.aNorm >= 0 && faceLoc.aNorm !== lineLoc.aPos) {
      gl.disableVertexAttribArray(faceLoc.aNorm);
    }
    gl.useProgram(lineProg);
    gl.uniformMatrix4fv(lineLoc.uMVP, false, mvp);
    gl.uniform4fv(lineLoc.uColor, color);
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.enableVertexAttribArray(lineLoc.aPos);
    gl.vertexAttribPointer(lineLoc.aPos, 3, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.LINES, 0, count);
  }

  function draw() {
    resize();
    gl.clearColor(0.059, 0.09, 0.165, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.disable(gl.CULL_FACE);

    const aspect = canvas.width / Math.max(canvas.height, 1);
    const near = Math.max(0.1, maxSpan * 0.002);
    const far = Math.max(1000, maxSpan * 12);
    const proj = perspective(45 * Math.PI / 180, aspect, near, far);
    const cv = getCameraVectors();
    const view = lookAt(cv.eye, cam.target, [0, 0, 1]);
    const mvp = mulMat4(proj, view);
    lastMVP = mvp;

    const opaquePass = globalOpacity >= 0.99;
    gl.useProgram(faceProg);
    gl.uniformMatrix4fv(faceLoc.uMVP, false, mvp);

    if (opaquePass) {
      gl.disable(gl.BLEND);
      gl.depthMask(true);
    } else {
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.depthMask(false);
    }

    // Draw structural faces first, then audience with polygon offset
    for (let pass = 0; pass < 2; pass++) {
      const wantAudience = pass === 1;
      if (wantAudience) {
        gl.enable(gl.POLYGON_OFFSET_FILL);
        gl.polygonOffset(-1.5, -1.5);
      } else {
        gl.disable(gl.POLYGON_OFFSET_FILL);
      }

      layerState.forEach(ls => {
        if (!ls.visible || ls.triVertCount <= 0) return;
        if (Boolean(ls.meta.is_audience) !== wantAudience) return;
        const alpha = wantAudience ? Math.min(0.9, globalOpacity + 0.12) : (ls.meta.name === "GLASS" ? Math.min(0.45, globalOpacity) : globalOpacity);
        gl.uniform3fv(faceLoc.uColor, ls.meta.rgb);
        gl.uniform1f(faceLoc.uAlpha, alpha);
        gl.bindBuffer(gl.ARRAY_BUFFER, ls.triBuf);
        gl.enableVertexAttribArray(faceLoc.aPos);
        gl.vertexAttribPointer(faceLoc.aPos, 3, gl.FLOAT, false, 0, 0);
        gl.bindBuffer(gl.ARRAY_BUFFER, ls.normBuf);
        gl.enableVertexAttribArray(faceLoc.aNorm);
        gl.vertexAttribPointer(faceLoc.aNorm, 3, gl.FLOAT, false, 0, 0);
        gl.drawArrays(gl.TRIANGLES, 0, ls.triVertCount);
      });
    }
    gl.disable(gl.POLYGON_OFFSET_FILL);
    gl.depthMask(true);
    gl.disable(gl.BLEND);

    // Boundary edges
    layerState.forEach(ls => {
      if (!ls.visible || ls.edgeVertCount <= 0) return;
      const c = ls.meta.is_audience ? [0.98, 0.45, 0.45, 1.0] : [0.92, 0.96, 1.0, 0.65];
      drawLineBuf(ls.edgeBuf, ls.edgeVertCount, c, mvp);
    });

    // Optional inward normal arrows
    if (showNormals) {
      layerState.forEach(ls => {
        if (!ls.visible || ls.normalLineCount <= 0) return;
        drawLineBuf(ls.normalLineBuf, ls.normalLineCount, [0.22, 0.95, 0.65, 1.0], mvp);
      });
    }

    // Origin triad
    drawLineBuf(axisXBuf, 2, [0.97, 0.44, 0.44, 1.0], mvp);
    drawLineBuf(axisYBuf, 2, [0.29, 0.87, 0.50, 1.0], mvp);
    drawLineBuf(axisZBuf, 2, [0.38, 0.65, 0.98, 1.0], mvp);

    // Defect overlays rendered on top
    gl.disable(gl.DEPTH_TEST);
    drawLineBuf(openBuf.buf, openBuf.count, [1.0, 0.16, 0.10, 1.0], mvp);
    drawLineBuf(flipBuf.buf, flipBuf.count, [0.96, 0.62, 0.04, 1.0], mvp);
    drawLineBuf(nonManBuf.buf, nonManBuf.count, [0.99, 0.88, 0.28, 1.0], mvp);
    drawLineBuf(nonPlanarBuf.buf, nonPlanarBuf.count, [0.93, 0.28, 0.60, 1.0], mvp);
    drawLineBuf(overlapBuf.buf, overlapBuf.count, [0.66, 0.33, 0.97, 1.0], mvp);

    // Tape measure line
    if (measurePts.length === 2) {
      const a = measurePts[0], b = measurePts[1];
      gl.bindBuffer(gl.ARRAY_BUFFER, measureBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([a[0], a[1], a[2], b[0], b[1], b[2]]), gl.DYNAMIC_DRAW);
      drawLineBuf(measureBuf, 2, [0.98, 0.80, 0.08, 1.0], mvp);
    }
    gl.enable(gl.DEPTH_TEST);
  }

  function setPreset(name) {
    resize();
    const aspect = canvas.width / Math.max(canvas.height, 1);
    const aspectScale = Math.max(0.35, Math.min(1.0, aspect));
    if (name === "iso") {
      cam.target = [cx0, cy0, cz0];
      cam.yaw = -0.96; cam.pitch = 0.42; cam.dist = (maxSpan * 1.45) / aspectScale;
    } else if (name === "plan") {
      cam.target = [cx0, cy0, cz0];
      cam.yaw = 0; cam.pitch = 1.553; cam.dist = (maxSpan * 1.55) / aspectScale;
    } else if (name === "front") {
      cam.target = [cx0, cy0, cz0];
      cam.yaw = 0; cam.pitch = 0.0; cam.dist = (Math.max(spanX, spanZ) * 1.6 + spanY * 0.5) / aspectScale;
    } else if (name === "side") {
      cam.target = [cx0, cy0, cz0];
      cam.yaw = Math.PI * 0.5; cam.pitch = 0.0; cam.dist = (Math.max(spanY, spanZ) * 1.5 + spanX * 0.5) / aspectScale;
    } else if (name === "stage") {
      const floorBase = DATA.qa.measured_dims_ft.floor_min || 0;
      const stageTop = floorBase + (DATA.qa.measured_dims_ft.stage_height || 0);
      const eyeY = Math.min(Math.max(bb.y[0] + 2, 2.0), bb.y[1] - 2);
      const eyeZ = Math.min(Math.max(stageTop + 5.5, bb.z[0] + 2), bb.z[1] - 1.5);
      const lookDist = Math.max(12, spanY * 0.5);
      cam.yaw = Math.PI;
      cam.pitch = 0.05;
      cam.dist = lookDist;
      const cp = Math.cos(cam.pitch), sp = Math.sin(cam.pitch);
      const sy = Math.sin(cam.yaw), cy = Math.cos(cam.yaw);
      cam.target = [
        cx0 - cp * sy * lookDist,
        eyeY - (-cp * cy) * lookDist,
        eyeZ - sp * lookDist,
      ];
    }
    draw();
  }

  function updateMeasureReadout() {
    const out = document.getElementById("measure-readout");
    if (measurePts.length === 0) {
      out.textContent = measureMode ? "Click start vertex" : "";
    } else if (measurePts.length === 1) {
      out.textContent = "A set \u2014 click end vertex";
    } else {
      const a = measurePts[0], b = measurePts[1];
      const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2];
      const d = Math.hypot(dx, dy, dz);
      const secondary = unitMode === "m" ? " (" + d.toFixed(2) + " ft)" : " (" + (d * 0.3048).toFixed(2) + " m)";
      out.textContent = "Dist: " + fmtLen(d) + secondary + "  |  \u0394X " +
        fmtLen(Math.abs(dx)) + "  \u0394Y " + fmtLen(Math.abs(dy)) + "  \u0394Z " + fmtLen(Math.abs(dz));
    }
  }

  function findSnapVertex(clientX, clientY) {
    if (!lastMVP) return null;
    const rect = canvas.getBoundingClientRect();
    const mx = clientX - rect.left;
    const my = clientY - rect.top;
    const thresh = 14;
    let best = null;
    let bestZ = Infinity;
    let bestDist = thresh + 1;
    for (let i = 0; i < layerState.length; i++) {
      const ls = layerState[i];
      if (!ls.visible) continue;
      const verts = ls.uniqueVerts;
      for (let j = 0; j < verts.length; j++) {
        const pt = verts[j];
        const p = projectPoint(pt, lastMVP, rect.width, rect.height);
        if (!p) continue;
        const d = Math.hypot(p.sx - mx, p.sy - my);
        if (d <= thresh && (p.ndcZ < bestZ - 0.002 || (Math.abs(p.ndcZ - bestZ) <= 0.002 && d < bestDist))) {
          best = { pt: pt, sx: p.sx + rect.left, sy: p.sy + rect.top };
          bestZ = p.ndcZ;
          bestDist = d;
        }
      }
    }
    return best;
  }

  // Unified Pointer Events (mouse + touch orbit, pinch-zoom, two-finger pan)
  const activePointers = new Map();
  let dragging = false, panning = false, lastX = 0, lastY = 0, moved = false;
  let pinchDist = 0, pinchMid = null;
  canvas.addEventListener("contextmenu", e => e.preventDefault());
  canvas.addEventListener("pointerdown", e => {
    try { canvas.setPointerCapture(e.pointerId); } catch (_) {}
    activePointers.set(e.pointerId, {
      x: e.clientX, y: e.clientY,
      startX: e.clientX, startY: e.clientY,
      button: e.button, shiftKey: e.shiftKey,
      pointerType: e.pointerType,
    });
    if (activePointers.size === 1) {
      dragging = true;
      panning = e.button === 2 || e.shiftKey;
      moved = false;
      lastX = e.clientX;
      lastY = e.clientY;
      pinchDist = 0;
      pinchMid = null;
      canvas.classList.add("dragging");
    } else if (activePointers.size === 2) {
      const pts = Array.from(activePointers.values());
      pinchDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
      pinchMid = { x: (pts[0].x + pts[1].x) * 0.5, y: (pts[0].y + pts[1].y) * 0.5 };
      moved = true;
      dragging = true;
    }
  });
  canvas.addEventListener("pointermove", e => {
    const p = activePointers.get(e.pointerId);
    if (p) {
      p.x = e.clientX;
      p.y = e.clientY;
    }
    if (activePointers.size >= 2) {
      const pts = Array.from(activePointers.values());
      const newDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y);
      const newMid = { x: (pts[0].x + pts[1].x) * 0.5, y: (pts[0].y + pts[1].y) * 0.5 };
      if (pinchMid && pinchDist > 0) {
        const dx = newMid.x - pinchMid.x;
        const dy = newMid.y - pinchMid.y;
        const cv = getCameraVectors();
        const scale = cam.dist * 0.0014;
        cam.target[0] += (-cv.r[0] * dx + cv.u[0] * dy) * scale;
        cam.target[1] += (-cv.r[1] * dx + cv.u[1] * dy) * scale;
        cam.target[2] += (-cv.r[2] * dx + cv.u[2] * dy) * scale;
        cam.dist = Math.max(2.0, Math.min(maxSpan * 10, cam.dist * (pinchDist / Math.max(newDist, 1))));
        draw();
      }
      pinchDist = newDist;
      pinchMid = newMid;
      moved = true;
      return;
    }
    if (dragging && p) {
      const dx = e.clientX - lastX;
      const dy = e.clientY - lastY;
      const tapThresh = p.pointerType === "touch" ? 4 : 2;
      if (Math.hypot(e.clientX - p.startX, e.clientY - p.startY) > tapThresh) moved = true;
      lastX = e.clientX;
      lastY = e.clientY;
      if (panning) {
        const cv = getCameraVectors();
        const scale = cam.dist * 0.0014;
        cam.target[0] += (-cv.r[0] * dx + cv.u[0] * dy) * scale;
        cam.target[1] += (-cv.r[1] * dx + cv.u[1] * dy) * scale;
        cam.target[2] += (-cv.r[2] * dx + cv.u[2] * dy) * scale;
      } else {
        cam.yaw -= dx * 0.007;
        cam.pitch = Math.max(-1.55, Math.min(1.55, cam.pitch + dy * 0.007));
      }
      draw();
      return;
    }
    if (measureMode && activePointers.size === 0) {
      const snap = findSnapVertex(e.clientX, e.clientY);
      hoverSnap = snap ? snap.pt : null;
      if (snap) {
        snapDot.style.display = "block";
        snapDot.style.left = snap.sx + "px";
        snapDot.style.top = snap.sy + "px";
      } else {
        snapDot.style.display = "none";
      }
    }
  });
  function handlePointerEnd(e) {
    if (activePointers.size === 1 && dragging && !moved && measureMode && e.type === "pointerup") {
      const snap = findSnapVertex(e.clientX, e.clientY);
      if (snap) {
        if (measurePts.length >= 2) measurePts = [];
        measurePts.push(snap.pt);
        updateMeasureReadout();
        draw();
      }
    }
    activePointers.delete(e.pointerId);
    try { canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    if (activePointers.size === 1) {
      const rem = activePointers.values().next().value;
      lastX = rem.x;
      lastY = rem.y;
      pinchDist = 0;
      pinchMid = null;
      moved = true;
    } else if (activePointers.size === 0) {
      dragging = false;
      pinchDist = 0;
      pinchMid = null;
      canvas.classList.remove("dragging");
    }
  }
  canvas.addEventListener("pointerup", handlePointerEnd);
  canvas.addEventListener("pointercancel", handlePointerEnd);
  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    cam.dist = Math.max(2.0, Math.min(maxSpan * 10, cam.dist * Math.exp(e.deltaY * 0.0012)));
    draw();
  }, { passive: false });
  canvas.addEventListener("dblclick", () => { if (!measureMode) setPreset("iso"); });
  window.addEventListener("resize", draw);

  // Controls
  document.getElementById("btn-iso").addEventListener("click", () => setPreset("iso"));
  document.getElementById("btn-plan").addEventListener("click", () => setPreset("plan"));
  document.getElementById("btn-front").addEventListener("click", () => setPreset("front"));
  document.getElementById("btn-side").addEventListener("click", () => setPreset("side"));
  document.getElementById("btn-stage").addEventListener("click", () => setPreset("stage"));
  document.getElementById("btn-reset").addEventListener("click", () => {
    measurePts = [];
    updateMeasureReadout();
    setPreset("iso");
  });
  const btnMeasure = document.getElementById("btn-measure");
  btnMeasure.addEventListener("click", () => {
    measureMode = !measureMode;
    btnMeasure.classList.toggle("active", measureMode);
    canvas.classList.toggle("measure", measureMode);
    if (!measureMode) {
      snapDot.style.display = "none";
      hoverSnap = null;
    }
    document.getElementById("hint-text").textContent = measureMode
      ? "Measure mode: click two snapped vertices (drag still orbits)."
      : "Click a camera preset or drag to orbit.";
    updateMeasureReadout();
  });
  const btnNormals = document.getElementById("btn-normals");
  btnNormals.addEventListener("click", () => {
    showNormals = !showNormals;
    btnNormals.classList.toggle("active", showNormals);
    draw();
  });
  const btnUnits = document.getElementById("btn-units");
  btnUnits.textContent = unitMode === "ft" ? "ft-in" : "m";
  btnUnits.addEventListener("click", () => {
    unitMode = unitMode === "ft" ? "m" : "ft";
    btnUnits.textContent = unitMode === "ft" ? "ft-in" : "m";
    renderQAPanel();
    updateMeasureReadout();
  });
  document.getElementById("btn-layers-all").addEventListener("click", () => {
    layerState.forEach(ls => { ls.visible = true; if (ls.checkbox) ls.checkbox.checked = true; });
    draw();
  });
  document.getElementById("btn-layers-none").addEventListener("click", () => {
    layerState.forEach(ls => { ls.visible = false; if (ls.checkbox) ls.checkbox.checked = false; });
    draw();
  });
  const opSlider = document.getElementById("opacity-slider");
  const opLabel = document.getElementById("opacity-label");
  opSlider.addEventListener("input", () => {
    globalOpacity = Number(opSlider.value) / 100;
    opLabel.textContent = opSlider.value + "%";
    draw();
  });

  // Collapsible side panels (auto-collapse on narrow panes so the 3D view stays clear)
  const sidebarEl = document.getElementById("sidebar");
  const qaPanelEl = document.getElementById("qa-panel");
  const btnToggleLayers = document.getElementById("btn-toggle-layers");
  const btnToggleQA = document.getElementById("btn-toggle-qa");
  const topbarEl = document.getElementById("topbar");

  function syncPanelTop() {
    const topPx = Math.ceil(topbarEl.getBoundingClientRect().bottom + 8);
    const maxH = "calc(100% - " + (topPx + 56) + "px)";
    sidebarEl.style.top = topPx + "px";
    qaPanelEl.style.top = topPx + "px";
    sidebarEl.style.maxHeight = maxH;
    qaPanelEl.style.maxHeight = maxH;
  }

  function setPanelOpen(el, btn, open) {
    el.classList.toggle("collapsed", !open);
    btn.classList.toggle("active", open);
    syncPanelTop();
  }

  const startOpen = window.innerWidth >= 920;
  setPanelOpen(sidebarEl, btnToggleLayers, startOpen);
  setPanelOpen(qaPanelEl, btnToggleQA, startOpen);
  btnToggleLayers.addEventListener("click", () => {
    setPanelOpen(sidebarEl, btnToggleLayers, sidebarEl.classList.contains("collapsed"));
  });
  btnToggleQA.addEventListener("click", () => {
    setPanelOpen(qaPanelEl, btnToggleQA, qaPanelEl.classList.contains("collapsed"));
  });
  window.addEventListener("resize", syncPanelTop);

  // External default-browser launcher (shown only when served over loopback HTTP)
  const btnExternal = document.getElementById("btn-external");
  const isLoopbackHttp = location.protocol === "http:" && (location.hostname === "127.0.0.1" || location.hostname === "localhost");
  if (isLoopbackHttp) {
    btnExternal.style.display = "inline-block";
    btnExternal.addEventListener("click", () => {
      btnExternal.disabled = true;
      fetch("/open-external", { method: "POST" })
        .catch(() => {})
        .finally(() => { setTimeout(() => { btnExternal.disabled = false; }, 400); });
    });
  }

  // Read-only diagnostic hook for automated smoke checks
  window.__easeViewer = {
    getStats: () => ({
      title: DATA.title,
      passed: DATA.qa.passed,
      layerCount: layerState.length,
      totalTriVerts: layerState.reduce((s, l) => s + l.triVertCount, 0),
      camera: { target: cam.target.slice(), yaw: cam.yaw, pitch: cam.pitch, dist: cam.dist },
      unitMode: unitMode,
    }),
    setPreset: setPreset,
    toggleNormals: () => btnNormals.click(),
    setOpacity: v => { opSlider.value = String(v); opSlider.dispatchEvent(new Event("input")); },
    measureDistance: (a, b) => {
      measurePts = [a, b];
      updateMeasureReadout();
      draw();
      return document.getElementById("measure-readout").textContent;
    },
  };

  setPreset("iso");
})();
</script>
</body>
</html>
"""


def render_html_viewer(
    faces: Sequence[Any],
    report: Any,
    out_path: Union[str, Path],
    title: str = "",
    default_units: Union[str, None] = None,
) -> Path:
    """Write a self-contained zero-CDN WebGL 3D HTML viewer for the room model."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if default_units is None:
        try:
            if __package__:
                from .setup_config import load_config
            else:
                from setup_config import load_config

            eff_units = load_config(start_dir=out.parent)["units"]
        except Exception:
            eff_units = "ft"
    else:
        eff_units = "m" if str(default_units).strip().lower() == "m" else "ft"
    display_title = title or Path(getattr(report, "path", "EASE Room Model")).name
    payload = _build_viewer_payload(faces, report, display_title, default_units=eff_units)
    safe_json = _safe_json_for_script(payload)
    safe_title = html.escape(display_title, quote=True)
    html_text = re.sub(
        r"__TITLE__|__MODEL_JSON__",
        lambda m: safe_title if m.group(0) == "__TITLE__" else safe_json,
        _HTML_TEMPLATE,
    )
    out.write_text(html_text, encoding="utf-8")
    return out


def _create_single_file_server(
    html_path: Union[str, Path],
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    open_fn: Optional[Callable[[str], Any]] = None,
) -> Tuple[ThreadingHTTPServer, str]:
    """Create a loopback HTTP server serving only ``html_path`` (no directory listing)."""
    target = Path(html_path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"Viewer HTML file not found: {target}")
    if target.suffix.lower() not in (".html", ".htm"):
        raise ValueError(f"Refusing to serve non-HTML file: {target.name}")

    filename = target.name
    encoded_name = quote(filename)
    allowed_paths = {"/", f"/{filename}"}
    launcher = open_fn if open_fn is not None else webbrowser.open
    server_url_ref: List[str] = [""]

    class _SingleFileHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            req_path = unquote(urlparse(self.path).path)
            if req_path not in allowed_paths:
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                body = b"Not found"
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            try:
                data = target.read_bytes()
            except FileNotFoundError:
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                body = b"Viewer file no longer exists"
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except OSError as exc:
                self.send_response(500)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                body = f"Failed to read viewer file: {exc}".encode("utf-8", errors="replace")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            req_path = unquote(urlparse(self.path).path)
            if req_path != "/open-external":
                self._send_json(404, {"ok": False, "error": "not found"})
                return

            actual_port = self.server.server_address[1]
            allowed_hosts = {f"127.0.0.1:{actual_port}", f"localhost:{actual_port}"}
            allowed_origins = {f"http://127.0.0.1:{actual_port}", f"http://localhost:{actual_port}"}
            req_host = (self.headers.get("Host") or "").strip().lower()
            req_origin = (self.headers.get("Origin") or "").strip().lower()
            if req_host not in allowed_hosts:
                self._send_json(403, {"ok": False, "error": "forbidden host"})
                return
            if req_origin not in allowed_origins:
                self._send_json(403, {"ok": False, "error": "forbidden origin"})
                return

            try:
                launcher(server_url_ref[0])
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            self._send_json(200, {"ok": True})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer((host, int(port)), _SingleFileHandler)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/{encoded_name}"
    server_url_ref[0] = url
    return server, url


def serve_viewer_html(
    html_path: Union[str, Path],
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> None:
    """Serve a single generated viewer HTML file on loopback until interrupted."""
    server, url = _create_single_file_server(html_path, host=host, port=port)
    print(f"Viewer URL: {url}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve a single self-contained venue-modeler HTML viewer on 127.0.0.1."
    )
    parser.add_argument(
        "html_file",
        nargs="?",
        default=None,
        metavar="VIEWER_HTML",
        help="Path to the generated <model>_viewer.html file to serve",
    )
    parser.add_argument(
        "--serve",
        required=False,
        default=None,
        metavar="VIEWER_HTML",
        help="Path to the generated <model>_viewer.html file to serve (alternative to positional path)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Loopback port to bind on 127.0.0.1 (default: 0 = ephemeral free port)",
    )
    args = parser.parse_args(argv)
    if args.serve and args.html_file and Path(args.serve).resolve() != Path(args.html_file).resolve():
        parser.error("Provide either positional VIEWER_HTML or --serve VIEWER_HTML, not two different paths.")
    target_html = args.serve or args.html_file
    if not target_html:
        parser.error("Provide a viewer HTML path (e.g. `venue-modeler view model_viewer.html` or `--serve model_viewer.html`).")
    try:
        serve_viewer_html(target_html, host="127.0.0.1", port=args.port)
    except (FileNotFoundError, ValueError, OSError) as exc:
        import sys

        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
