"""Multi-target exporter from canonical AFMG EASE 5 room models (DXF/DWG).

Keeps EASE 5 (R2018, inches, one POLYLINE polyface per flat surface, inward
normals) as the single canonical source of truth and exports clean, target-
specific deliverables:

  - ease5 (alias: ease)            R2018 .dxf (+ .dwg via ODA), polyface, inches
  - fulcrum (alias: fulcrum-one)   R2013 .dxf, 3DFACE (or --polyface), ft/m, +90 deg Z
  - mapp3d (alias: mapp)           R2013 .dxf, 3DFACE ONLY, ft/m, +90 deg Z (reference)
  - jbl (alias: venue-synthesis)   R2013 .dxf, 3DFACE, ft/m, 180 deg Z (provisional)
  - coda (alias: coda-audio)       R2013 .dxf + .obj/.mtl, m/ft, 0 deg Z (provisional)
  - universal (aliases: sketchup, universal-sketchup)
                                   R2013 .dxf + .obj/.mtl, ft/m, 0 deg Z
                                   (clean bridge to SketchUp plugins: d&b ArrayCalc
                                   Exchange .dbacv, Danley Direct, Soundvision SU4SV,
                                   Adamson Blueprint AV)
  - ease-focus-3 (alias: focus3)   Manual-entry CSV + Markdown worksheet + calibrated
                                   zero-margin top-view PNG underlay

RCF RDShape is intentionally excluded from automated export until RCF adds
native 3D venue CAD import (RDShape documents STEP as export-only).
"""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import ezdxf
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_model import ExtractedFace, extract_model_faces, layer_color
from ease_cad import ODANotFoundError, _layer_aci, convert_dxf_to_dwg

UNIT_SCALE_FROM_IN = {
    "in": 1.0,
    "ft": 1.0 / 12.0,
    "m": 0.0254,
}
UNIT_INSUNITS = {
    "in": 1,
    "ft": 2,
    "m": 6,
}
UNIT_MEASUREMENT = {
    "in": 0,  # Imperial
    "ft": 0,  # Imperial
    "m": 1,   # Metric
}
UNIT_LONG_NAME = {
    "in": "inches",
    "ft": "feet",
    "m": "meters",
}


@dataclass(frozen=True)
class TargetSpec:
    canonical: str
    aliases: Tuple[str, ...]
    default_units: str
    default_rotate_z_deg: float
    dxf_version: str
    formats: Tuple[str, ...]
    status: str
    import_note: str


TARGETS: Dict[str, TargetSpec] = {
    "ease5": TargetSpec(
        canonical="ease5",
        aliases=("ease",),
        default_units="in",
        default_rotate_z_deg=0.0,
        dxf_version="R2018",
        formats=("dxf",),
        status="verified",
        import_note=(
            "AFMG EASE 5 (and Danley in EASE 5): import R2018 .dxf/.dwg directly in inches. "
            "Assign acoustic materials per layer; audience faces sit at floor level."
        ),
    ),
    "fulcrum": TargetSpec(
        canonical="fulcrum",
        aliases=("fulcrum-one",),
        default_units="ft",
        default_rotate_z_deg=90.0,
        dxf_version="R2013",
        formats=("dxf",),
        status="provisional",
        import_note=(
            "Fulcrum One: select matching units (Feet or Meters) on import (+X toward audience, "
            "+Y stage left). Defaults to 3DFACE (pass --polyface to test POLYMESH). Enable Mapping "
            "on AUDIENCE layers and verify face normals (use Reverse Faces only if inverted)."
        ),
    ),
    "mapp3d": TargetSpec(
        canonical="mapp3d",
        aliases=("mapp",),
        default_units="ft",
        default_rotate_z_deg=90.0,
        dxf_version="R2013",
        formats=("dxf",),
        status="provisional",
        import_note=(
            "Meyer Sound MAPP 3D: drawing reference ONLY (R2013 3DFACE, zero polyfaces/blocks/text). "
            "Select matching Distance Unit on import, verify scale with Distance Tape Measure, "
            "and build/offset prediction planes with ear height inside MAPP 3D."
        ),
    ),
    "jbl": TargetSpec(
        canonical="jbl",
        aliases=("venue-synthesis",),
        default_units="ft",
        default_rotate_z_deg=180.0,
        dxf_version="R2013",
        formats=("dxf",),
        status="provisional",
        import_note=(
            "JBL Venue Synthesis (provisional orientation — verify on first import): "
            "match project units (Feet or Meters), rotated 180 deg Z so +Y faces audience."
        ),
    ),
    "coda": TargetSpec(
        canonical="coda",
        aliases=("coda-audio",),
        default_units="m",
        default_rotate_z_deg=0.0,
        dxf_version="R2013",
        formats=("dxf", "obj"),
        status="provisional",
        import_note=(
            "CODA Audio System Optimiser (provisional — verify venue import support, units, "
            "and axis orientation in your version): exported in meters with DXF + OBJ/MTL."
        ),
    ),
    "universal": TargetSpec(
        canonical="universal",
        aliases=("sketchup", "universal-sketchup"),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="R2013",
        formats=("dxf", "obj"),
        status="generic",
        import_note=(
            "Universal / SketchUp (R2013 3DFACE DXF + Z-up OBJ/MTL grouped by layer): "
            "select matching units on import. Use SketchUp plugins to bridge to d&b ArrayCalc "
            "Exchange (.dbacv), Danley Direct, L-Acoustics Soundvision (SU4SV), or Adamson Blueprint AV."
        ),
    ),
    "ease-focus-3": TargetSpec(
        canonical="ease-focus-3",
        aliases=("focus3",),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="",
        formats=("focus3",),
        status="manual-worksheet",
        import_note=(
            "AFMG EASE Focus 3 (distinct from EASE 5 — Focus 3 has NO 3D DXF import): "
            "import <stem>_ease_focus_3_plan.png as a Top View Background Picture using the exact "
            "extents in the .md worksheet, then enter each Rectangle/Trapezoid Zone and Area profile."
        ),
    ),
}

_ALIAS_MAP: Dict[str, str] = {}
for _canon, _spec in TARGETS.items():
    _ALIAS_MAP[_canon] = _canon
    for _al in _spec.aliases:
        _ALIAS_MAP[_al] = _canon


def resolve_target(name: str) -> TargetSpec:
    key = name.strip().lower()
    if key not in _ALIAS_MAP:
        valid = ", ".join(sorted(TARGETS.keys()))
        raise ValueError(f"Unknown export target '{name}'. Valid targets: {valid}.")
    return TARGETS[_ALIAS_MAP[key]]


def _sanitize_material_name(name: str, used: Dict[str, str]) -> str:
    """Return a collision-safe ASCII OBJ/MTL material identifier."""
    base = re.sub(r"[^A-Za-z0-9_]+", "_", name.strip().upper()).strip("_") or "SURFACE"
    cand = base
    idx = 2
    while cand in used and used[cand] != name:
        cand = f"{base}_{idx}"
        idx += 1
    used[cand] = name
    return cand


def _hex_to_rgb01(hex_color: str) -> Tuple[float, float, float]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return (0.6, 0.65, 0.7)
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)


def _rotate_and_scale_pts(
    pts_in: Sequence[Tuple[float, float, float]],
    *,
    rotate_z_deg: float,
    scale: float,
    audience_offset_in: float = 0.0,
) -> List[Tuple[float, float, float]]:
    """Transform canonical inch coordinates once: offset Z -> rotate Z -> scale."""
    rad = math.radians(rotate_z_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    out: List[Tuple[float, float, float]] = []
    for x, y, z in pts_in:
        zz = z + audience_offset_in
        xr = x * c - y * s
        yr = x * s + y * c
        out.append((xr * scale, yr * scale, zz * scale))
    return out


def _guard_not_source(out_path: Path, src_path: Path) -> None:
    if out_path.resolve() == src_path.resolve():
        raise ValueError(f"Refusing to overwrite source input file: {src_path}")


def _write_dxf_3dface(
    faces: Sequence[ExtractedFace],
    out_path: Path,
    *,
    dxf_version: str,
    units: str,
    rotate_z_deg: float,
    exclude_audience: bool,
    audience_offset_in: float,
) -> Path:
    scale = UNIT_SCALE_FROM_IN[units]
    doc = ezdxf.new(dxf_version)
    doc.header["$INSUNITS"] = UNIT_INSUNITS[units]
    doc.header["$MEASUREMENT"] = UNIT_MEASUREMENT[units]

    seen_layers = set()
    msp = doc.modelspace()
    for f in faces:
        if exclude_audience and f.is_audience:
            continue
        if f.layer not in seen_layers:
            seen_layers.add(f.layer)
            if f.layer not in doc.layers:
                doc.layers.add(f.layer, color=_layer_aci(f.layer))
        z_off = audience_offset_in if f.is_audience else 0.0
        pts = _rotate_and_scale_pts(
            f.vertices,
            rotate_z_deg=rotate_z_deg,
            scale=scale,
            audience_offset_in=z_off,
        )
        for i0, i1, i2 in f.triangles:
            p0, p1, p2 = pts[i0], pts[i1], pts[i2]
            # Per Autodesk DXF spec, triangular 3DFACE repeats vertex 3 as vertex 4
            msp.add_3dface([p0, p1, p2, p2], dxfattribs={"layer": f.layer})

    doc.audit()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(out_path))
    return out_path


def _write_dxf_polyface(
    faces: Sequence[ExtractedFace],
    out_path: Path,
    *,
    dxf_version: str,
    units: str,
    rotate_z_deg: float,
    exclude_audience: bool,
    audience_offset_in: float,
) -> Path:
    """Write extracted polyfaces directly (used for ease5 or optional fulcrum --polyface)."""
    scale = UNIT_SCALE_FROM_IN[units]
    doc = ezdxf.new(dxf_version)
    doc.header["$INSUNITS"] = UNIT_INSUNITS[units]
    doc.header["$MEASUREMENT"] = UNIT_MEASUREMENT[units]

    vertex_flags = (
        ezdxf.const.VTX_3D_POLYFACE_MESH_VERTEX | ezdxf.const.VTX_3D_POLYGON_MESH_VERTEX
    )
    face_record_flags = ezdxf.const.VTX_3D_POLYFACE_MESH_VERTEX

    seen_layers = set()
    msp = doc.modelspace()
    for f in faces:
        if exclude_audience and f.is_audience:
            continue
        if f.layer not in seen_layers:
            seen_layers.add(f.layer)
            if f.layer not in doc.layers:
                doc.layers.add(f.layer, color=_layer_aci(f.layer))

        z_off = audience_offset_in if f.is_audience else 0.0
        pts = _rotate_and_scale_pts(
            f.vertices,
            rotate_z_deg=rotate_z_deg,
            scale=scale,
            audience_offset_in=z_off,
        )
        boundary_set = {(min(a, b), max(a, b)) for a, b in f.boundary_edges}
        pf = msp.add_polyface(dxfattribs={"layer": f.layer})
        for pt in pts:
            pf.append_vertex(pt, dxfattribs={"layer": f.layer, "flags": vertex_flags})
        for i0, i1, i2 in f.triangles:
            e01 = (min(i0, i1), max(i0, i1))
            e12 = (min(i1, i2), max(i1, i2))
            e20 = (min(i2, i0), max(i2, i0))
            v0 = (i0 + 1) if e01 in boundary_set else -(i0 + 1)
            v1 = (i1 + 1) if e12 in boundary_set else -(i1 + 1)
            v2 = (i2 + 1) if e20 in boundary_set else -(i2 + 1)
            pf.append_vertex(
                (0.0, 0.0, 0.0),
                dxfattribs={"layer": f.layer, "vtx0": v0, "vtx1": v1, "vtx2": v2},
            )
            pf.vertices[-1].dxf.flags = face_record_flags
        pf.dxf.m_count = len(pts)
        pf.dxf.n_count = len(f.triangles)

    doc.audit()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(out_path))
    return out_path


def _write_obj_mtl(
    faces: Sequence[ExtractedFace],
    obj_path: Path,
    *,
    units: str,
    rotate_z_deg: float,
    exclude_audience: bool,
    audience_offset_in: float,
) -> Tuple[Path, Path]:
    """Write Z-up Wavefront .obj + companion .mtl grouped by sanitized layer name."""
    scale = UNIT_SCALE_FROM_IN[units]
    mtl_path = obj_path.with_suffix(".mtl")
    obj_path.parent.mkdir(parents=True, exist_ok=True)

    used_mat: Dict[str, str] = {}
    layer_to_mat: Dict[str, str] = {}
    by_layer: Dict[str, List[ExtractedFace]] = defaultdict(list)
    for f in faces:
        if exclude_audience and f.is_audience:
            continue
        by_layer[f.layer].append(f)

    mtl_lines = [
        "# Generated by acoustic-venue-model export_model.py",
        f"# Units: {UNIT_LONG_NAME[units]} | Axis: Z-up (rotated {rotate_z_deg:g} deg Z from EASE 5)",
        "",
    ]
    obj_lines = [
        "# Generated by acoustic-venue-model export_model.py",
        f"# Units: {UNIT_LONG_NAME[units]} | Axis: Z-up (rotated {rotate_z_deg:g} deg Z from EASE 5)",
        f"mtllib {mtl_path.name}",
        "",
    ]

    next_v_idx = 1  # OBJ vertex indices are 1-based global
    for layer in sorted(by_layer.keys()):
        mat = _sanitize_material_name(layer, used_mat)
        layer_to_mat[layer] = mat
        r, g, b = _hex_to_rgb01(layer_color(layer))
        mtl_lines.extend([
            f"newmtl {mat}",
            f"Kd {r:.4f} {g:.4f} {b:.4f}",
            f"Ka {r * 0.2:.4f} {g * 0.2:.4f} {b * 0.2:.4f}",
            "Ks 0.0500 0.0500 0.0500",
            f"d {'0.45' if layer == 'GLASS' else '1.00'}",
            "",
        ])

        obj_lines.append(f"g {mat}")
        obj_lines.append(f"usemtl {mat}")
        for f in by_layer[layer]:
            z_off = audience_offset_in if f.is_audience else 0.0
            pts = _rotate_and_scale_pts(
                f.vertices,
                rotate_z_deg=rotate_z_deg,
                scale=scale,
                audience_offset_in=z_off,
            )
            base_idx = next_v_idx
            for px, py, pz in pts:
                obj_lines.append(f"v {px:.6f} {py:.6f} {pz:.6f}")
            for i0, i1, i2 in f.triangles:
                obj_lines.append(f"f {base_idx + i0} {base_idx + i1} {base_idx + i2}")
            next_v_idx += len(pts)
        obj_lines.append("")

    mtl_path.write_text("\n".join(mtl_lines), encoding="utf-8")
    obj_path.write_text("\n".join(obj_lines), encoding="utf-8")
    return obj_path, mtl_path


# ---------------------------------------------------------------------------
# EASE Focus 3 Manual-Entry Worksheet & Calibrated Top-View PNG Underlay
# ---------------------------------------------------------------------------

def _trace_outer_ring_indices(face: ExtractedFace) -> Optional[List[int]]:
    """Trace the single outer boundary ring vertex index sequence from directed edges."""
    if not face.boundary_edges:
        return None
    nxt: Dict[int, List[int]] = defaultdict(list)
    for a, b in face.boundary_edges:
        nxt[a].append(b)

    # Walk all closed cycles and pick the one with largest 2D footprint area
    visited_edges = set()
    cycles: List[List[int]] = []
    for a, b in face.boundary_edges:
        if (a, b) in visited_edges:
            continue
        ring: List[int] = [a]
        cur_a, cur_b = a, b
        steps = 0
        limit = len(face.boundary_edges) + 2
        while steps < limit:
            visited_edges.add((cur_a, cur_b))
            if cur_b == a:
                break
            ring.append(cur_b)
            candidates = [c for c in nxt.get(cur_b, []) if (cur_b, c) not in visited_edges]
            if not candidates:
                ring = []
                break
            cur_a, cur_b = cur_b, candidates[0]
            steps += 1
        if len(ring) >= 3:
            cycles.append(ring)

    if not cycles:
        return None
    if len(cycles) == 1:
        return _collapse_collinear_2d(cycles[0], face.vertices)

    # Pick largest XY-area cycle
    def _xy_area(ring: List[int]) -> float:
        pts = [face.vertices[i] for i in ring]
        s = 0.0
        n = len(pts)
        for i in range(n):
            x0, y0 = pts[i][0], pts[i][1]
            x1, y1 = pts[(i + 1) % n][0], pts[(i + 1) % n][1]
            s += x0 * y1 - x1 * y0
        return abs(0.5 * s)

    best = max(cycles, key=_xy_area)
    return _collapse_collinear_2d(best, face.vertices)


def _collapse_collinear_2d(ring: List[int], verts: Sequence[Tuple[float, float, float]]) -> List[int]:
    """Remove redundant vertices that are collinear in XY (preserves corners)."""
    if len(ring) <= 3:
        return ring
    out: List[int] = []
    n = len(ring)
    for i in range(n):
        p0 = verts[ring[(i - 1) % n]]
        p1 = verts[ring[i]]
        p2 = verts[ring[(i + 1) % n]]
        v1 = (p1[0] - p0[0], p1[1] - p0[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1 = math.hypot(*v1)
        l2 = math.hypot(*v2)
        if l1 < 1e-6 or l2 < 1e-6:
            continue
        cross = abs(v1[0] * v2[1] - v1[1] * v2[0]) / (l1 * l2)
        dot = (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)
        if cross < 1e-3 and dot > 0:
            continue
        out.append(ring[i])
    return out if len(out) >= 3 else ring


def _focus3_orientation_deg(fx: float, fy: float) -> float:
    """Convert unit facing vector (fx, fy) into EASE Focus 3 orientation angle.

    Per EASE Focus 3 User's Guide §2.4: 0 deg = facing left (-X).
    Increasing CCW angles rotate toward -Y (90 deg), +X (180 deg), +Y (270/-90 deg).
    """
    ang = math.degrees(math.atan2(fy, fx)) - 180.0
    # Normalize to (-180, 180]
    while ang <= -180.0:
        ang += 360.0
    while ang > 180.0:
        ang -= 360.0
    return 0.0 if abs(ang) < 1e-6 else ang


def _classify_quad_for_focus3(
    pts_scaled: List[Tuple[float, float, float]],
    *,
    tol_len: float,
) -> Optional[Dict[str, Any]]:
    """Classify a 4-point audience polygon as Rectangle or symmetric Trapezoid.

    Returns None when the quad is skewed/asymmetric/non-trapezoidal so the caller
    never silently substitutes a bounding rectangle.
    """
    if len(pts_scaled) != 4:
        return None

    def _vec2(i: int, j: int) -> np.ndarray:
        return np.array([pts_scaled[j][0] - pts_scaled[i][0], pts_scaled[j][1] - pts_scaled[i][1]], dtype=float)

    def _unit2(v: np.ndarray) -> Optional[np.ndarray]:
        ln = float(np.linalg.norm(v))
        return v / ln if ln > 1e-6 else None

    # Find pair(s) of parallel opposite edges: (0-1, 2-3) or (1-2, 3-0)
    pairs = [((0, 1), (3, 2)), ((1, 2), (0, 3))]
    parallel_pairs = []
    for (a0, a1), (b0, b1) in pairs:
        ua = _unit2(_vec2(a0, a1))
        ub = _unit2(_vec2(b0, b1))
        if ua is None or ub is None:
            return None
        if abs(float(ua[0] * ub[1] - ua[1] * ub[0])) < 0.02:
            parallel_pairs.append(((a0, a1), (b0, b1)))

    if not parallel_pairs:
        return None

    # Prefer the pair whose midpoints are closest in direction to stage origin (0, 0)
    def _mid(idxs: Tuple[int, int]) -> np.ndarray:
        p = np.asarray(pts_scaled[idxs[0]], dtype=float)
        q = np.asarray(pts_scaled[idxs[1]], dtype=float)
        return 0.5 * (p + q)

    def _pair_score(pair: Tuple[Tuple[int, int], Tuple[int, int]]) -> float:
        m0 = _mid(pair[0])[:2]
        m1 = _mid(pair[1])[:2]
        d = m0 - m1
        dn = float(np.linalg.norm(d))
        if dn < 1e-6:
            return 0.0
        # Alignment with +Y (canonical stage direction)
        return abs(float(d[1] / dn))

    (e0, e1) = max(parallel_pairs, key=_pair_score)
    m0 = _mid(e0)
    m1 = _mid(e1)

    # Choose the edge closer to origin (0, 0) as front (tie-break: higher Y closer to stage)
    r0 = float(np.hypot(m0[0], m0[1]))
    r1 = float(np.hypot(m1[0], m1[1]))
    if r0 < r1 - 1e-6:
        front_edge, back_edge = e0, e1
        front_mid, back_mid = m0, m1
    elif r1 < r0 - 1e-6:
        front_edge, back_edge = e1, e0
        front_mid, back_mid = m1, m0
    elif m0[1] >= m1[1]:
        front_edge, back_edge = e0, e1
        front_mid, back_mid = m0, m1
    else:
        front_edge, back_edge = e1, e0
        front_mid, back_mid = m1, m0

    # Symmetry check: line joining front_mid -> back_mid must be perpendicular to front edge
    axis_2d = front_mid[:2] - back_mid[:2]  # facing direction: back -> front (toward stage)
    depth = float(np.linalg.norm(axis_2d))
    if depth <= 1e-6:
        return None
    facing_u = axis_2d / depth

    front_vec = _vec2(front_edge[0], front_edge[1])
    back_vec = _vec2(back_edge[0], back_edge[1])
    front_w = float(np.linalg.norm(front_vec))
    back_w = float(np.linalg.norm(back_vec))
    front_u = front_vec / max(front_w, 1e-9)

    perp_err = abs(float(np.dot(front_u, facing_u)))
    if perp_err > 0.03:
        # Skewed non-isosceles quad — do not pretend it is a Focus 3 symmetric Trapezoid
        return None

    is_rect = abs(front_w - back_w) <= tol_len
    shape = "Rectangle" if is_rect else "Trapezoid"

    start_z = float(front_mid[2])
    end_z = float(back_mid[2])
    rise = end_z - start_z
    slope_len = math.hypot(depth, rise)
    rake_deg = math.degrees(math.atan2(rise, depth))

    return {
        "shape": shape,
        "status": "ok",
        "orientation_deg": _focus3_orientation_deg(float(facing_u[0]), float(facing_u[1])),
        "front_center_x": float(front_mid[0]),
        "front_center_y": float(front_mid[1]),
        "front_width": front_w,
        "back_width": back_w,
        "start_d": 0.0,
        "end_d": depth,
        "plan_depth": depth,
        "slope_length": slope_len,
        "start_z": start_z,
        "end_z": end_z,
        "rake_deg": rake_deg,
        "facing_vec": (float(facing_u[0]), float(facing_u[1])),
        "notes": "",
    }


def _export_focus3(
    faces: Sequence[ExtractedFace],
    out_dir: Path,
    stem: str,
    *,
    units: str,
    group_tiers: bool = False,
) -> List[Path]:
    """Export EASE Focus 3 manual-entry worksheet (CSV + MD) and calibrated PNG underlay."""
    if units not in ("ft", "m"):
        raise ValueError("EASE Focus 3 export supports --units ft or m.")
    scale = UNIT_SCALE_FROM_IN[units]
    tol_len = 0.05 if units == "ft" else 0.015
    seated_ear = 4.0 if units == "ft" else 1.2
    standing_ear = 5.6 if units == "ft" else 1.7

    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{stem}_ease_focus_3_zones.csv"
    md_path = out_dir / f"{stem}_ease_focus_3_zones.md"
    png_path = out_dir / f"{stem}_ease_focus_3_plan.png"

    audience_faces = [f for f in faces if f.is_audience]
    structural_faces = [f for f in faces if not f.is_audience]

    # Sort audience faces deterministically by layer then average Z elevation
    audience_faces.sort(
        key=lambda f: (f.layer, round(float(np.mean([v[2] for v in f.vertices])), 2), f.face_index)
    )

    rows: List[Dict[str, Any]] = []
    classified_items: List[Tuple[ExtractedFace, Dict[str, Any]]] = []
    for idx, f in enumerate(audience_faces, 1):
        ring_idx = _trace_outer_ring_indices(f)
        if ring_idx is None:
            rows.append({
                "Zone ID": f"Z{idx:02d}",
                "Area ID": "A01",
                "Layer": f.layer,
                "Shape": "Custom/Unsupported",
                "Status": "manual_trace_required",
                "Orientation (deg)": "",
                "Front Center X": "",
                "Front Center Y": "",
                "Front Width": "",
                "Back Width": "",
                "Start D": "",
                "End D": "",
                "Plan Depth": "",
                "Slope Length": "",
                "Start Z (Floor)": "",
                "End Z (Floor)": "",
                "Rake Angle (deg)": "",
                "Max Fit Error": "",
                "Units": units,
                "Seated Ear Offset": f"{seated_ear:.2f}",
                "Standing Ear Offset": f"{standing_ear:.2f}",
                "Notes": "Could not trace single outer boundary ring; trace manually over plan underlay.",
            })
            continue

        pts_scaled = [
            (f.vertices[i][0] * scale, f.vertices[i][1] * scale, f.vertices[i][2] * scale)
            for i in ring_idx
        ]
        cls = _classify_quad_for_focus3(pts_scaled, tol_len=tol_len)
        if cls is None:
            rows.append({
                "Zone ID": f"Z{idx:02d}",
                "Area ID": "A01",
                "Layer": f.layer,
                "Shape": "Custom/Unsupported",
                "Status": "manual_trace_required",
                "Orientation (deg)": "",
                "Front Center X": "",
                "Front Center Y": "",
                "Front Width": "",
                "Back Width": "",
                "Start D": "",
                "End D": "",
                "Plan Depth": "",
                "Slope Length": "",
                "Start Z (Floor)": "",
                "End Z (Floor)": "",
                "Rake Angle (deg)": "",
                "Max Fit Error": "",
                "Units": units,
                "Seated Ear Offset": f"{seated_ear:.2f}",
                "Standing Ear Offset": f"{standing_ear:.2f}",
                "Notes": f"{len(pts_scaled)}-vertex non-rectangular/non-symmetric polygon; trace manually over plan underlay.",
            })
            continue

        cx_plot = float(cls["front_center_x"] - cls["facing_vec"][0] * cls["plan_depth"] * 0.5)
        cy_plot = float(cls["front_center_y"] - cls["facing_vec"][1] * cls["plan_depth"] * 0.5)
        classified_items.append((f, {**cls, "label_xy": (cx_plot, cy_plot)}))

    # Optionally group stepped faces sharing the same layer and facing direction
    def _emit_classified_row(zone_id: str, area_id: str, layer: str, c: Dict[str, Any], max_err: str = "") -> Dict[str, Any]:
        return {
            "Zone ID": zone_id,
            "Area ID": area_id,
            "Layer": layer,
            "Shape": c["shape"],
            "Status": c["status"],
            "Orientation (deg)": f"{c['orientation_deg']:.1f}",
            "Front Center X": f"{c['front_center_x']:.2f}",
            "Front Center Y": f"{c['front_center_y']:.2f}",
            "Front Width": f"{c['front_width']:.2f}",
            "Back Width": f"{c['back_width']:.2f}",
            "Start D": f"{c['start_d']:.2f}",
            "End D": f"{c['end_d']:.2f}",
            "Plan Depth": f"{c['plan_depth']:.2f}",
            "Slope Length": f"{c['slope_length']:.2f}",
            "Start Z (Floor)": f"{c['start_z']:.2f}",
            "End Z (Floor)": f"{c['end_z']:.2f}",
            "Rake Angle (deg)": f"{c['rake_deg']:.2f}",
            "Max Fit Error": max_err,
            "Units": units,
            "Seated Ear Offset": f"{seated_ear:.2f}",
            "Standing Ear Offset": f"{standing_ear:.2f}",
            "Notes": c.get("notes", ""),
        }

    zone_labels_for_plot: List[Tuple[str, float, float]] = []
    if group_tiers and classified_items:
        groups: Dict[Tuple[str, int], List[Tuple[ExtractedFace, Dict[str, Any]]]] = defaultdict(list)
        for f, c in classified_items:
            ori_bucket = int(round(c["orientation_deg"] / 5.0))
            groups[(f.layer, ori_bucket)].append((f, c))

        z_num = len(rows) + 1
        for (layer, _), members in groups.items():
            if len(members) == 1:
                _, c = members[0]
                zid = f"Z{z_num:02d}"
                rows.append(_emit_classified_row(zid, "A01", layer, c, max_err="0.00"))
                zone_labels_for_plot.append((zid, c["front_center_x"], c["front_center_y"]))
                z_num += 1
                continue

            # Order from front (closest to origin) to back along shared facing axis
            fx, fy = members[0][1]["facing_vec"]
            depth_dir = (-fx, -fy)  # front -> back
            members.sort(
                key=lambda item: item[1]["front_center_x"] * depth_dir[0] + item[1]["front_center_y"] * depth_dir[1]
            )
            origin_front = (members[0][1]["front_center_x"], members[0][1]["front_center_y"])

            # Check monotonic depth progression & widths
            d_samples: List[Tuple[float, float]] = []
            max_w_diff = 0.0
            for _, c in members:
                d0 = (c["front_center_x"] - origin_front[0]) * depth_dir[0] + (c["front_center_y"] - origin_front[1]) * depth_dir[1]
                d1 = d0 + c["plan_depth"]
                d_samples.append((d0, c["start_z"]))
                d_samples.append((d1, c["end_z"]))
                max_w_diff = max(max_w_diff, abs(c["front_width"] - members[0][1]["front_width"]))

            total_d = max(d for d, _ in d_samples)
            if total_d <= 1e-6 or max_w_diff > max(tol_len * 4, 0.2):
                # Cannot merge cleanly -> keep individual zones
                for a_i, (_, c) in enumerate(members, 1):
                    zid = f"Z{z_num:02d}"
                    rows.append(_emit_classified_row(zid, f"A{a_i:02d}", layer, c, max_err="0.00"))
                    zone_labels_for_plot.append((zid, c["front_center_x"], c["front_center_y"]))
                    z_num += 1
                continue

            ds = np.array([p[0] for p in d_samples], dtype=float)
            zs = np.array([p[1] for p in d_samples], dtype=float)
            slope, intercept = np.polyfit(ds, zs, 1)
            fit_zs = slope * ds + intercept
            max_err = float(np.max(np.abs(zs - fit_zs)))
            start_z = float(intercept)
            end_z = float(slope * total_d + intercept)
            rise = end_z - start_z
            merged = {
                "shape": members[0][1]["shape"],
                "status": "grouped_simplified",
                "orientation_deg": members[0][1]["orientation_deg"],
                "front_center_x": origin_front[0],
                "front_center_y": origin_front[1],
                "front_width": members[0][1]["front_width"],
                "back_width": members[-1][1]["back_width"],
                "start_d": 0.0,
                "end_d": total_d,
                "plan_depth": total_d,
                "slope_length": math.hypot(total_d, rise),
                "start_z": start_z,
                "end_z": end_z,
                "rake_deg": math.degrees(math.atan2(rise, total_d)),
                "notes": f"Simplified from {len(members)} stepped tiers on {layer} (max vertical fit error {max_err:.2f} {units}).",
            }
            zid = f"Z{z_num:02d}"
            rows.append(_emit_classified_row(zid, "A01", layer, merged, max_err=f"{max_err:.3f}"))
            mx_plot = float(origin_front[0] + depth_dir[0] * total_d * 0.5)
            my_plot = float(origin_front[1] + depth_dir[1] * total_d * 0.5)
            zone_labels_for_plot.append((zid, mx_plot, my_plot))
            z_num += 1
    else:
        for i, (f, c) in enumerate(classified_items, 1):
            zid = f"Z{len(rows) + 1:02d}"
            rows.append(_emit_classified_row(zid, "A01", f.layer, c, max_err="0.00"))
            lx, ly = c.get("label_xy", (c["front_center_x"], c["front_center_y"]))
            zone_labels_for_plot.append((zid, lx, ly))

    fieldnames = [
        "Zone ID",
        "Area ID",
        "Layer",
        "Shape",
        "Status",
        "Orientation (deg)",
        "Front Center X",
        "Front Center Y",
        "Front Width",
        "Back Width",
        "Start D",
        "End D",
        "Plan Depth",
        "Slope Length",
        "Start Z (Floor)",
        "End Z (Floor)",
        "Rake Angle (deg)",
        "Max Fit Error",
        "Units",
        "Seated Ear Offset",
        "Standing Ear Offset",
        "Notes",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    # Render calibrated zero-margin Top View PNG underlay
    all_pts = [np.asarray(f.vertices, dtype=float) * scale for f in faces if f.vertices]
    if all_pts:
        stacked = np.vstack(all_pts)
        xmin, ymin = float(stacked[:, 0].min()), float(stacked[:, 1].min())
        xmax, ymax = float(stacked[:, 0].max()), float(stacked[:, 1].max())
    else:
        xmin, xmax, ymin, ymax = -25.0 * scale, 25.0 * scale, -50.0 * scale, 10.0 * scale

    pad = max(xmax - xmin, ymax - ymin, 1.0) * 0.08
    x0, x1 = xmin - pad, xmax + pad
    y0, y1 = ymin - pad, ymax + pad
    world_w = x1 - x0
    world_h = y1 - y0

    px_long = 1600
    if world_w >= world_h:
        fig_w = px_long / 100.0
        fig_h = max(2.0, fig_w * (world_h / world_w))
    else:
        fig_h = px_long / 100.0
        fig_w = max(2.0, fig_h * (world_w / world_h))

    fig = plt.figure(figsize=(fig_w, fig_h), dpi=100, facecolor="#FFFFFF")
    ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_axis_off()
    ax.set_facecolor("#FFFFFF")

    # Subtle reference grid
    grid_step = 10.0 if units == "ft" else 5.0
    gx = math.ceil(x0 / grid_step) * grid_step
    while gx <= x1:
        ax.plot([gx, gx], [y0, y1], color="#E5E7EB", linewidth=0.6, zorder=0)
        gx += grid_step
    gy = math.ceil(y0 / grid_step) * grid_step
    while gy <= y1:
        ax.plot([x0, x1], [gy, gy], color="#E5E7EB", linewidth=0.6, zorder=0)
        gy += grid_step

    # Draw structural faces (floor/stage faint fill + wall edges)
    for f in structural_faces:
        pts_s = np.asarray(f.vertices, dtype=float) * scale
        col = layer_color(f.layer)
        if f.layer in ("FLOOR", "STAGE", "BALCONY"):
            for i0, i1, i2 in f.triangles:
                ax.fill(
                    [pts_s[i0, 0], pts_s[i1, 0], pts_s[i2, 0]],
                    [pts_s[i0, 1], pts_s[i1, 1], pts_s[i2, 1]],
                    color=col,
                    alpha=0.22,
                    linewidth=0,
                    zorder=1,
                )
        for a, b in f.boundary_edges:
            ax.plot(
                [pts_s[a, 0], pts_s[b, 0]],
                [pts_s[a, 1], pts_s[b, 1]],
                color="#334155" if f.layer != "STAGE" else "#B45309",
                linewidth=1.5 if f.layer in ("WALLS", "STAGE") else 0.9,
                zorder=2,
            )

    # Audience zones highlighted
    for f in audience_faces:
        pts_s = np.asarray(f.vertices, dtype=float) * scale
        for i0, i1, i2 in f.triangles:
            ax.fill(
                [pts_s[i0, 0], pts_s[i1, 0], pts_s[i2, 0]],
                [pts_s[i0, 1], pts_s[i1, 1], pts_s[i2, 1]],
                color="#DC2626",
                alpha=0.20,
                linewidth=0,
                zorder=3,
            )
        for a, b in f.boundary_edges:
            ax.plot(
                [pts_s[a, 0], pts_s[b, 0]],
                [pts_s[a, 1], pts_s[b, 1]],
                color="#DC2626",
                linewidth=1.6,
                zorder=4,
            )

    # Origin crosshair (0, 0)
    cross_r = min(world_w, world_h) * 0.03
    ax.plot([-cross_r, cross_r], [0, 0], color="#0284C7", linewidth=1.8, zorder=5)
    ax.plot([0, 0], [-cross_r, cross_r], color="#0284C7", linewidth=1.8, zorder=5)
    ax.text(cross_r * 0.3, cross_r * 0.3, "(0,0)", color="#0284C7", fontsize=9, fontweight="bold", zorder=6)

    for zid, zx, zy in zone_labels_for_plot:
        ax.text(zx, zy, zid, color="#991B1B", fontsize=10, fontweight="bold", ha="center", va="center", zorder=6)

    fig.savefig(str(png_path), dpi=100, facecolor="#FFFFFF")
    plt.close(fig)

    # Markdown manual-entry worksheet
    md_lines = [
        f"# EASE Focus 3 Manual-Entry Worksheet — {stem}",
        "",
        "> **EASE Focus 3 vs. EASE 5:** EASE Focus 3 does **not** import 3D DXF/DWG room models.",
        "> Use this worksheet plus the calibrated top-view underlay to recreate Audience Zones/Areas cleanly.",
        "",
        "## 1. Background Picture Calibration (Exact Image Extents)",
        "",
        f"- File: `{png_path.name}`",
        f"- Units: **{UNIT_LONG_NAME[units]} ({units})**",
        f"- Exact image world bounds: `X = [{x0:.3f}, {x1:.3f}]`, `Y = [{y0:.3f}, {y1:.3f}]`",
        f"- **Image Width:** `{world_w:.3f} {units}`",
        f"- **Image Height:** `{world_h:.3f} {units}`",
        f"- **Origin `(0, 0)` offset from bottom-left corner:** `X = {-x0:.3f} {units}`, `Y = {-y0:.3f} {units}`",
        "",
        "*(Rendered with zero margins so the PNG border matches these exact coordinates.)*",
        "",
        "## 2. Audience Zones & Area Profiles",
        "",
        "Orientation convention (Focus 3 User's Guide §2.4): `0°` = facing `-X` (left), `90°` = `-Y`, `180°` = `+X`, `-90°` = `+Y` (toward stage).",
        f"Keep **Ear Height** separate from floor elevation: seated `+{seated_ear} {units}`, standing `+{standing_ear} {units}`.",
        "",
    ]
    if rows:
        md_lines.append("| Zone | Area | Layer | Shape | Status | Ori° | Front (X, Y) | W_front / W_back | D_start → D_end | Slope | Z_start → Z_end | Rake° | Notes |")
        md_lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            xy = f"({r['Front Center X']}, {r['Front Center Y']})" if r["Front Center X"] else "—"
            wb = f"{r['Front Width']} / {r['Back Width']}" if r["Front Width"] else "—"
            dd = f"{r['Start D']} → {r['End D']}" if r["End D"] else "—"
            zz = f"{r['Start Z (Floor)']} → {r['End Z (Floor)']}" if r["Start Z (Floor)"] else "—"
            md_lines.append(
                f"| {r['Zone ID']} | {r['Area ID']} | {r['Layer']} | {r['Shape']} | {r['Status']} | "
                f"{r['Orientation (deg)'] or '—'} | {xy} | {wb} | {dd} | {r['Slope Length'] or '—'} | "
                f"{zz} | {r['Rake Angle (deg)'] or '—'} | {r['Notes'] or ''} |"
            )
    else:
        md_lines.append("*No `AUDIENCE*` faces found in the source model.*")

    md_lines.extend([
        "",
        f"CSV companion: `{csv_path.name}`",
        "",
    ])
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return [csv_path, md_path, png_path]


def export_for_target(
    src_path: Union[str, Path],
    target: str,
    *,
    out_dir: Optional[Union[str, Path]] = None,
    units: Optional[str] = None,
    rotate_z_deg: Optional[float] = None,
    polyface: bool = False,
    exclude_audience: bool = False,
    audience_offset_ft: float = 0.0,
    group_tiers: bool = False,
    try_dwg: bool = False,
) -> Tuple[List[Path], TargetSpec]:
    """Export a canonical EASE 5 DXF/DWG model to a named target platform."""
    src = Path(src_path)
    spec = resolve_target(target)

    faces, insunits, _ = extract_model_faces(src, strict=True)
    if insunits != 1:
        raise ValueError(
            f"Expected canonical EASE 5 input in inches ($INSUNITS=1), got $INSUNITS={insunits}."
        )

    eff_units = (units or spec.default_units).lower()
    if eff_units not in UNIT_SCALE_FROM_IN:
        raise ValueError(f"Unsupported units '{eff_units}'. Use ft, m, or in.")
    eff_rot = spec.default_rotate_z_deg if rotate_z_deg is None else float(rotate_z_deg)
    aud_off_in = float(audience_offset_ft) * 12.0

    dest_dir = Path(out_dir) if out_dir is not None else src.parent / "exports"
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = src.stem

    written: List[Path] = []
    if spec.canonical == "ease-focus-3":
        written.extend(
            _export_focus3(
                faces,
                dest_dir,
                stem,
                units=eff_units,
                group_tiers=group_tiers,
            )
        )
        return written, spec

    dxf_out = dest_dir / f"{stem}_{spec.canonical}.dxf"
    _guard_not_source(dxf_out, src)

    if spec.canonical == "ease5":
        _write_dxf_polyface(
            faces,
            dxf_out,
            dxf_version=spec.dxf_version,
            units=eff_units,
            rotate_z_deg=eff_rot,
            exclude_audience=exclude_audience,
            audience_offset_in=aud_off_in,
        )
        written.append(dxf_out)
        if try_dwg:
            dwg_out = dest_dir / f"{stem}_{spec.canonical}.dwg"
            _guard_not_source(dwg_out, src)
            try:
                convert_dxf_to_dwg(dxf_out, dwg_out)
                written.append(dwg_out)
            except ODANotFoundError as exc:
                print(f"[export_model] WARNING: {exc}", file=sys.stderr)
        return written, spec

    if "dxf" in spec.formats:
        if polyface and spec.canonical == "fulcrum":
            _write_dxf_polyface(
                faces,
                dxf_out,
                dxf_version=spec.dxf_version,
                units=eff_units,
                rotate_z_deg=eff_rot,
                exclude_audience=exclude_audience,
                audience_offset_in=aud_off_in,
            )
        else:
            _write_dxf_3dface(
                faces,
                dxf_out,
                dxf_version=spec.dxf_version,
                units=eff_units,
                rotate_z_deg=eff_rot,
                exclude_audience=exclude_audience,
                audience_offset_in=aud_off_in,
            )
        written.append(dxf_out)

    if "obj" in spec.formats:
        obj_out = dest_dir / f"{stem}_{spec.canonical}.obj"
        _guard_not_source(obj_out, src)
        obj_p, mtl_p = _write_obj_mtl(
            faces,
            obj_out,
            units=eff_units,
            rotate_z_deg=eff_rot,
            exclude_audience=exclude_audience,
            audience_offset_in=aud_off_in,
        )
        written.extend([obj_p, mtl_p])

    return written, spec


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export a canonical EASE 5 room model (.dxf/.dwg) to multiple acoustic platforms."
    )
    parser.add_argument("model", help="Path to canonical EASE 5 .dxf or .dwg room model")
    parser.add_argument(
        "--targets",
        default="universal",
        help="Comma-separated targets: ease5, fulcrum, mapp3d, jbl, coda, universal (sketchup), ease-focus-3 (focus3)",
    )
    parser.add_argument("--out-dir", help="Output directory (default: <model_dir>/exports)")
    parser.add_argument("--units", choices=["in", "ft", "m"], help="Override output units for all requested targets")
    parser.add_argument("--rotate-z", type=float, help="Absolute Z-axis rotation override in degrees (CCW)")
    parser.add_argument("--polyface", action="store_true", help="For fulcrum target, emit POLYLINE polyfaces instead of 3DFACE")
    parser.add_argument("--exclude-audience", action="store_true", help="Omit AUDIENCE* faces from CAD/OBJ exports")
    parser.add_argument("--audience-offset-ft", type=float, default=0.0, help="Raise AUDIENCE* faces by this offset in feet before export")
    parser.add_argument("--group-tiers", action="store_true", help="For ease-focus-3, simplify consecutive stepped audience faces into one linear slope")
    parser.add_argument("--dwg", action="store_true", help="For ease5 target, also emit .dwg via ODA if available")
    args = parser.parse_args(argv)

    src = Path(args.model)
    if not src.is_file():
        parser.error(f"Input model not found: {src}")

    raw_targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    if not raw_targets:
        parser.error("No export targets specified.")

    try:
        for t in raw_targets:
            files, spec = export_for_target(
                src,
                t,
                out_dir=args.out_dir,
                units=args.units,
                rotate_z_deg=args.rotate_z,
                polyface=args.polyface,
                exclude_audience=args.exclude_audience,
                audience_offset_ft=args.audience_offset_ft,
                group_tiers=args.group_tiers,
                try_dwg=args.dwg,
            )
            print(f"[{spec.canonical}] ({spec.status}) wrote:")
            for fp in files:
                print(f"  - {fp}")
            print(f"  Import note: {spec.import_note}")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
