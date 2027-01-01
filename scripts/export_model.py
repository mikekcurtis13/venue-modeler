"""Multi-format exporter from canonical AFMG EASE 5 room models (DXF/DWG).

Keeps EASE 5 (R2018, inches, one POLYLINE polyface per flat surface, inward
normals) as the single canonical source of truth and exports clean, quad-
preserving deliverables by **file format** (plus one-word platform presets):

Primary format targets:
  - ease5 (alias: ease)            R2018 .dxf (+ .dwg via ODA with --dwg), polyface, inches
                                   (AFMG EASE 5 [verified], Danley in EASE 5)
  - dxf-3dface (alias: 3dface)     R2013 quad-preserving 3DFACE .dxf with hidden
                                   internal diagonals (Fulcrum One [verified],
                                   JBL Venue Synthesis [verified], Meyer Sound
                                   MAPP 3D [verified], SketchUp Pro, CODA,
                                   Soundvision DXF, Adamson Blueprint AV)
  - dxf-polyface (alias: polyface) Optional R2018 triangulated POLYLINE polyface .dxf
                                   in ft/m (never emits 4-vertex polyface records,
                                   which Fulcrum One drops)
  - obj                            Quad-preserving Z-up Wavefront .obj + .mtl
                                   (SketchUp Pro -> d&b ArrayCalc Exchange .dbacv,
                                   Danley Direct, Soundvision SU4SV; CODA; CAD)
  - dae (alias: collada)           Quad-preserving COLLADA 1.4.1 .dae (plain XML)
                                   (SketchUp Free & Pro, CODA, EV Preview, Fohhn)
  - universal (aliases: sketchup, universal-sketchup)
                                   Bundle: dxf-3dface + .obj/.mtl + .dae
  - underlay (aliases: worksheet, ease-focus-3, focus3)
                                   Manual-entry .csv + .md + calibrated zero-margin
                                   .png plan (AFMG EASE Focus 3 zones, RCF RDShape
                                   2D basemap)

Convenience platform presets (map to the formats above with default units/rotation):
  - fulcrum (alias: fulcrum-one)       dxf-3dface, ft, +90 deg Z [verified]
  - jbl (alias: venue-synthesis)       dxf-3dface, ft, 180 deg Z [verified]
  - mapp3d (alias: mapp)               dxf-3dface, ft, +90 deg Z [verified]
  - coda (alias: coda-audio)           dxf-3dface + obj + dae, m, 0 deg Z [provisional]

RCF RDShape is not an automated 3D export target (accepts 2D basemaps only;
STEP is export-only). Use `--targets underlay` for a scaled RDShape basemap.
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

import ezdxf
import numpy as np

if __package__:
    from .check_model import ExtractedFace, extract_model_faces, layer_color
    from .fc3_writer import write_fc3
    from .focus3_worksheet_html import write_focus3_worksheet_html
    from .setup_config import load_config
    from .ease_cad import (
        ODANotFoundError,
        _is_convex_ccw_2d,
        _layer_aci,
        _plane_basis,
        _signed_area_2d,
        convert_dxf_to_dwg,
        triangulate_polygon_2d,
    )
else:
    from check_model import ExtractedFace, extract_model_faces, layer_color
    from fc3_writer import write_fc3
    from focus3_worksheet_html import write_focus3_worksheet_html
    from setup_config import load_config
    from ease_cad import (
        ODANotFoundError,
        _is_convex_ccw_2d,
        _layer_aci,
        _plane_basis,
        _signed_area_2d,
        convert_dxf_to_dwg,
        triangulate_polygon_2d,
    )

UNIT_SCALE_FROM_IN = {
    "in": 1.0,
    "ft": 1.0 / 12.0,
    "m": 0.0254,
}
UNIT_METER_FACTOR = {
    "in": 0.0254,
    "ft": 0.3048,
    "m": 1.0,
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
    dxf_entity: str  # "polyface" | "3dface" | ""
    simplify_quads: bool
    status: str
    import_note: str


TARGETS: Dict[str, TargetSpec] = {
    # --- Primary Format Targets ---
    "ease5": TargetSpec(
        canonical="ease5",
        aliases=("ease",),
        default_units="in",
        default_rotate_z_deg=0.0,
        dxf_version="R2018",
        formats=("dxf",),
        dxf_entity="polyface",
        simplify_quads=False,
        status="verified",
        import_note=(
            "AFMG EASE 5 (and Danley in EASE 5): import R2018 .dxf/.dwg directly in inches. "
            "Preserves canonical T-junction welded polyfaces; assign materials per layer."
        ),
    ),
    "dxf-polyface": TargetSpec(
        canonical="dxf-polyface",
        aliases=("polyface",),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="R2018",
        formats=("dxf",),
        dxf_entity="polyface",
        simplify_quads=False,
        status="generic",
        import_note=(
            "Optional R2018 triangulated POLYLINE polyface DXF (for polyface-only tools in "
            "ft/m; avoids 4-vertex polyface records, which Fulcrum One drops). Use dxf-3dface "
            "for Fulcrum One, JBL Venue Synthesis, and Meyer Sound MAPP 3D."
        ),
    ),
    "dxf-3dface": TargetSpec(
        canonical="dxf-3dface",
        aliases=("3dface",),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="R2013",
        formats=("dxf",),
        dxf_entity="3dface",
        simplify_quads=True,
        status="verified",
        import_note=(
            "Quad-preserving R2013 3DFACE DXF with hidden internal diagonals (zero polyfaces, "
            "blocks, or text). Live-verified in Fulcrum One, JBL Venue Synthesis, and Meyer "
            "Sound MAPP 3D; also compatible with SketchUp Pro, CODA, Soundvision DXF, and "
            "Adamson Blueprint AV."
        ),
    ),
    "obj": TargetSpec(
        canonical="obj",
        aliases=(),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="",
        formats=("obj",),
        dxf_entity="",
        simplify_quads=True,
        status="generic",
        import_note=(
            "Quad-preserving Z-up Wavefront .obj + .mtl grouped by layer. Select matching "
            "units on import (SketchUp Pro plugin bridge to d&b ArrayCalc .dbacv, Danley "
            "Direct, Soundvision SU4SV; CODA; general 3D CAD)."
        ),
    ),
    "dae": TargetSpec(
        canonical="dae",
        aliases=("collada",),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="",
        formats=("dae",),
        dxf_entity="",
        simplify_quads=True,
        status="generic",
        import_note=(
            "Quad-preserving COLLADA 1.4.1 .dae (Z-up, embedded unit factor & layer materials). "
            "Compatible with SketchUp Free & Pro, CODA System Optimiser, EV Preview, Fohhn Designer."
        ),
    ),
    "universal": TargetSpec(
        canonical="universal",
        aliases=("sketchup", "universal-sketchup"),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="R2013",
        formats=("dxf", "obj", "dae"),
        dxf_entity="3dface",
        simplify_quads=True,
        status="generic",
        import_note=(
            "Universal / SketchUp bundle (quad-preserving R2013 3DFACE DXF + Z-up OBJ/MTL + "
            "COLLADA DAE). Bridge SketchUp to d&b ArrayCalc Exchange (.dbacv), Danley Direct, "
            "Soundvision (SU4SV), or Adamson Blueprint AV."
        ),
    ),
    "underlay": TargetSpec(
        canonical="underlay",
        aliases=("worksheet",),
        default_units="ft",
        default_rotate_z_deg=0.0,
        dxf_version="",
        formats=("underlay",),
        dxf_entity="",
        simplify_quads=False,
        status="manual-worksheet",
        import_note=(
            "Manual-entry CSV + Markdown + self-contained interactive HTML worksheet + calibrated "
            "zero-margin top-view PNG (0 deg Z default; AFMG EASE Focus 3 manual entry or scaled "
            "2D basemap for RCF RDShape)."
        ),
    ),
    "ease-focus-3": TargetSpec(
        canonical="ease-focus-3",
        aliases=("focus3",),
        default_units="ft",
        default_rotate_z_deg=90.0,
        dxf_version="",
        formats=("underlay", "fc3"),
        dxf_entity="",
        simplify_quads=False,
        status="verified",
        import_note=(
            "AFMG EASE Focus 3 bundle: native .fc3 project + CSV + Markdown + interactive HTML "
            "worksheet + calibrated PNG (+90 deg Z default -> audience right/+X East, Orientation = 0 deg)."
        ),
    ),
    "fc3": TargetSpec(
        canonical="fc3",
        aliases=("ease-focus-fc3",),
        default_units="ft",
        default_rotate_z_deg=90.0,
        dxf_version="",
        formats=("fc3",),
        dxf_entity="",
        simplify_quads=False,
        status="verified",
        import_note=(
            "AFMG EASE Focus 3 native .fc3 project (+90 deg Z default so stage is left/-X, "
            "audience extends right/+X East, Orientation = 0 deg; Rectangle/Trapezoid/Right "
            "Trapezoid zones in internal meters with embedded calibrated plan PNG)."
        ),
    ),
    # --- Convenience Platform Presets ---
    "fulcrum": TargetSpec(
        canonical="fulcrum",
        aliases=("fulcrum-one",),
        default_units="ft",
        default_rotate_z_deg=90.0,
        dxf_version="R2013",
        formats=("dxf",),
        dxf_entity="3dface",
        simplify_quads=True,
        status="verified",
        import_note=(
            "Fulcrum One (preset -> dxf-3dface, ft, +90 deg Z). Leave 'Import polylines as "
            "faces' OFF, select matching units (+X toward audience), and enable Mapping on "
            "AUDIENCE layers. Clean 4-vertex quads."
        ),
    ),
    "jbl": TargetSpec(
        canonical="jbl",
        aliases=("venue-synthesis",),
        default_units="ft",
        default_rotate_z_deg=180.0,
        dxf_version="R2013",
        formats=("dxf",),
        dxf_entity="3dface",
        simplify_quads=True,
        status="verified",
        import_note=(
            "JBL Venue Synthesis (preset -> dxf-3dface, ft, 180 deg Z so +Y faces audience): "
            "match project units on import; clean quads with hidden internal diagonals."
        ),
    ),
    "mapp3d": TargetSpec(
        canonical="mapp3d",
        aliases=("mapp",),
        default_units="ft",
        default_rotate_z_deg=90.0,
        dxf_version="R2013",
        formats=("dxf",),
        dxf_entity="3dface",
        simplify_quads=True,
        status="verified",
        import_note=(
            "Meyer Sound MAPP 3D (preset -> dxf-3dface, ft, +90 deg Z; drawing reference ONLY). "
            "Select matching Distance Unit on import, verify with Distance Tape Measure, and "
            "add prediction planes/ear offset inside MAPP 3D."
        ),
    ),
    "coda": TargetSpec(
        canonical="coda",
        aliases=("coda-audio",),
        default_units="m",
        default_rotate_z_deg=0.0,
        dxf_version="R2013",
        formats=("dxf", "obj", "dae"),
        dxf_entity="3dface",
        simplify_quads=True,
        status="provisional",
        import_note=(
            "CODA Audio System Optimiser (preset -> dxf-3dface + obj + dae, meters — verify "
            "venue import support, units, and axis orientation in your version)."
        ),
    ),
}

_ALIAS_MAP: Dict[str, str] = {}
for _canon, _spec in TARGETS.items():
    _ALIAS_MAP[_canon] = _canon
    for _al in _spec.aliases:
        _ALIAS_MAP[_al] = _canon


def _format_rot_z(deg: float) -> str:
    if abs(deg) < 1e-6:
        return "0 deg Z"
    if abs(deg - round(deg)) < 1e-6:
        val = int(round(deg))
        return f"+{val} deg Z" if (val > 0 and val != 180) else f"{val} deg Z"
    return f"{deg:+.2f} deg Z" if deg > 0 else f"{deg:.2f} deg Z"


def _format_import_note(
    spec: TargetSpec,
    *,
    eff_units: str,
    eff_rot: float,
    use_polyface: bool,
) -> str:
    unit_label = UNIT_LONG_NAME.get(eff_units, eff_units)
    rot_label = _format_rot_z(eff_rot)
    if spec.canonical == "ease5":
        return (
            f"AFMG EASE 5 (and Danley in EASE 5): import R2018 .dxf/.dwg directly in {unit_label} "
            f"({rot_label}). Preserves canonical T-junction welded polyfaces; assign materials per layer."
        )
    if spec.canonical == "fulcrum":
        ent = "triangulated POLYLINE polyface" if use_polyface else "dxf-3dface"
        return (
            f"Fulcrum One (preset -> {ent}, {unit_label}, {rot_label}). Leave 'Import polylines as "
            "faces' OFF, select matching units on import, and enable Mapping on AUDIENCE layers."
        )
    if spec.canonical == "jbl":
        ent = "triangulated POLYLINE polyface" if use_polyface else "dxf-3dface"
        return (
            f"JBL Venue Synthesis (preset -> {ent}, {unit_label}, {rot_label}): "
            "match project units on import; clean quads with hidden internal diagonals."
        )
    if spec.canonical == "mapp3d":
        ent = "triangulated POLYLINE polyface" if use_polyface else "dxf-3dface"
        return (
            f"Meyer Sound MAPP 3D (preset -> {ent}, {unit_label}, {rot_label}; drawing reference ONLY). "
            "Select matching Distance Unit on import, verify with Distance Tape Measure, and "
            "add prediction planes/ear offset inside MAPP 3D."
        )
    if spec.canonical == "coda":
        ent = "triangulated POLYLINE polyface" if use_polyface else "dxf-3dface"
        return (
            f"CODA Audio System Optimiser (preset -> {ent} + obj + dae, {unit_label}, {rot_label} — "
            "verify venue import support, units, and axis orientation in your version)."
        )
    if spec.canonical == "dxf-polyface":
        return (
            f"Optional R2018 triangulated POLYLINE polyface DXF ({unit_label}, {rot_label}; avoids "
            "4-vertex polyface records, which Fulcrum One drops). Use dxf-3dface for Fulcrum One, "
            "JBL Venue Synthesis, and Meyer Sound MAPP 3D."
        )
    if spec.canonical == "dxf-3dface":
        ent = "triangulated POLYLINE polyface DXF" if use_polyface else "quad-preserving R2013 3DFACE DXF"
        return (
            f"{ent} ({unit_label}, {rot_label}; zero blocks or text). Live-verified in Fulcrum One, "
            "JBL Venue Synthesis, and Meyer Sound MAPP 3D; also compatible with SketchUp Pro, CODA, "
            "Soundvision DXF, and Adamson Blueprint AV."
        )
    if spec.canonical == "obj":
        return (
            f"Quad-preserving Z-up Wavefront .obj + .mtl ({unit_label}, {rot_label}, grouped by layer). "
            "Select matching units on import (SketchUp Pro plugin bridge to d&b ArrayCalc .dbacv, "
            "Danley Direct, Soundvision SU4SV; CODA; general 3D CAD)."
        )
    if spec.canonical == "dae":
        return (
            f"Quad-preserving COLLADA 1.4.1 .dae (Z-up, {unit_label}, {rot_label}, embedded unit factor "
            "& layer materials). Compatible with SketchUp Free & Pro, CODA System Optimiser, EV Preview, Fohhn Designer."
        )
    if spec.canonical == "universal":
        ent = "triangulated POLYLINE polyface DXF" if use_polyface else "R2013 3DFACE DXF"
        return (
            f"Universal / SketchUp bundle ({ent} + Z-up OBJ/MTL + COLLADA DAE; {unit_label}, {rot_label}). "
            "Bridge SketchUp to d&b ArrayCalc Exchange (.dbacv), Danley Direct, Soundvision (SU4SV), or Adamson Blueprint AV."
        )
    if spec.canonical == "underlay":
        return (
            f"Manual-entry CSV + Markdown + interactive HTML worksheet + calibrated zero-margin top-view PNG ({unit_label}, {rot_label}; "
            "AFMG EASE Focus 3 manual entry; also doubles as a scaled 2D basemap for RCF RDShape)."
        )
    if spec.canonical == "ease-focus-3":
        return (
            f"AFMG EASE Focus 3 bundle: native .fc3 project + CSV + Markdown + interactive HTML worksheet + calibrated PNG ({unit_label}, {rot_label}; "
            "default +90 deg Z aims audience right/+X East with Orientation = 0 deg)."
        )
    if spec.canonical == "fc3":
        return (
            f"Native AFMG EASE Focus 3 .fc3 project (internal meters, {rot_label} from canonical model; "
            "default +90 deg Z aims audience right/+X East with Orientation = 0 deg). "
            "Includes Rectangle, Trapezoid, and Right Trapezoid zones with embedded calibrated PNG."
        )
    return spec.import_note


def resolve_target(name: str) -> TargetSpec:
    key = name.strip().lower()
    if key not in _ALIAS_MAP:
        valid = ", ".join(sorted(TARGETS.keys()))
        raise ValueError(f"Unknown export target '{name}'. Valid targets: {valid}.")
    return TARGETS[_ALIAS_MAP[key]]


# ---------------------------------------------------------------------------
# Quad-Preserving & Collinear-Collapsing Polygon Simplifier (non-EASE exports)
# ---------------------------------------------------------------------------

def _collapse_collinear_3d(
    ring: List[int],
    verts: Sequence[Tuple[float, float, float]],
    tol: float = 1e-4,
) -> List[int]:
    """Remove vertices that lie strictly along straight 3D edges (e.g. T-junction welds)."""
    if len(ring) <= 3:
        return list(ring)
    cur = list(ring)
    changed = True
    while changed and len(cur) > 3:
        changed = False
        nxt: List[int] = []
        n = len(cur)
        for i in range(n):
            p0 = np.asarray(verts[cur[(i - 1) % n]], dtype=float)
            p1 = np.asarray(verts[cur[i]], dtype=float)
            p2 = np.asarray(verts[cur[(i + 1) % n]], dtype=float)
            v1 = p1 - p0
            v2 = p2 - p1
            l1 = float(np.linalg.norm(v1))
            l2 = float(np.linalg.norm(v2))
            if l1 < 1e-6 or l2 < 1e-6:
                changed = True
                continue
            cross_norm = float(np.linalg.norm(np.cross(v1, v2))) / (l1 * l2)
            dot = float(np.dot(v1, v2)) / (l1 * l2)
            if cross_norm < tol and dot > 0.0:
                changed = True
                continue
            nxt.append(cur[i])
        if len(nxt) >= 3:
            cur = nxt
        else:
            break
    return cur


def _extract_cycles_from_edges(
    boundary_edges: Sequence[Tuple[int, int]],
    verts: Sequence[Tuple[float, float, float]],
) -> List[List[int]]:
    """Trace all closed directed boundary cycles from half-edges."""
    if not boundary_edges:
        return []
    nxt_map: Dict[int, List[int]] = defaultdict(list)
    for a, b in boundary_edges:
        nxt_map[a].append(b)

    visited: Set[Tuple[int, int]] = set()
    cycles: List[List[int]] = []
    limit = len(boundary_edges) + 4
    for a, b in boundary_edges:
        if (a, b) in visited:
            continue
        ring: List[int] = [a]
        ca, cb = a, b
        steps = 0
        closed = False
        while steps < limit:
            visited.add((ca, cb))
            if cb == a:
                closed = True
                break
            ring.append(cb)
            cands = [c for c in nxt_map.get(cb, []) if (cb, c) not in visited]
            if not cands:
                break
            ca, cb = cb, cands[0]
            steps += 1
        if closed and len(ring) >= 3:
            cycles.append(ring)
    return cycles


def _quad_min_angle_cos(q_2d: Sequence[Tuple[float, float]]) -> float:
    """Return max |cos(theta)| across the 4 corners (0.0 = perfect rectangle)."""
    worst = 0.0
    for i in range(4):
        a = q_2d[(i - 1) % 4]
        b = q_2d[i]
        c = q_2d[(i + 1) % 4]
        v1 = (a[0] - b[0], a[1] - b[1])
        v2 = (c[0] - b[0], c[1] - b[1])
        l1 = math.hypot(*v1)
        l2 = math.hypot(*v2)
        if l1 < 1e-9 or l2 < 1e-9:
            return 1.0
        cos_t = abs((v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2))
        if cos_t > worst:
            worst = cos_t
    return worst


def _merge_triangles_to_quads(
    triangles: Sequence[Tuple[int, int, int]],
    verts_3d: Sequence[Tuple[float, float, float]],
    normal: np.ndarray,
) -> List[List[int]]:
    """Greedily merge pairs of triangles sharing an internal edge into strictly convex quads.

    Prioritizes merges closest to rectangles (smallest max |cos(corner_angle)|).
    Preserves exact vertex winding and total area.
    """
    if len(triangles) <= 1:
        return [list(t) for t in triangles]

    arr = np.asarray(verts_3d, dtype=float)
    origin = arr.mean(axis=0)
    u, v = _plane_basis(normal)
    pts_2d = [(float((p - origin) @ u), float((p - origin) @ v)) for p in arr]

    # Map directed half-edge (a, b) -> list of triangle indices
    active: Dict[int, Tuple[int, int, int]] = {i: t for i, t in enumerate(triangles)}
    he_to_tri: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for ti, (a, b, c) in active.items():
        he_to_tri[(a, b)].append(ti)
        he_to_tri[(b, c)].append(ti)
        he_to_tri[(c, a)].append(ti)

    # Candidate pairs sharing opposite half-edges (a, b) and (b, a)
    candidates: List[Tuple[float, int, int, List[int]]] = []
    seen_pairs: Set[Tuple[int, int]] = set()
    for (a, b), t_list in he_to_tri.items():
        rev_list = he_to_tri.get((b, a))
        if not rev_list:
            continue
        for ti in t_list:
            for tj in rev_list:
                if ti >= tj or (ti, tj) in seen_pairs:
                    continue
                t1 = active[ti]
                t2 = active[tj]
                opp1 = [x for x in t1 if x != a and x != b]
                opp2 = [x for x in t2 if x != a and x != b]
                if len(opp1) != 1 or len(opp2) != 1 or opp1[0] == opp2[0]:
                    continue
                # Preserve original CCW winding: t1 has (a -> b -> c), t2 has (b -> a -> d)
                # Merged quad order: (a, d, b, c)
                c = opp1[0]
                d = opp2[0]
                quad_idx = [a, d, b, c]
                q2 = [pts_2d[k] for k in quad_idx]
                if _signed_area_2d(q2) <= 0.0:
                    continue
                if not _is_convex_ccw_2d(q2, eps=1e-6):
                    continue
                score = _quad_min_angle_cos(q2)
                candidates.append((score, ti, tj, quad_idx))
                seen_pairs.add((ti, tj))

    candidates.sort(key=lambda item: item[0])
    merged_tris: Set[int] = set()
    out_polys: List[List[int]] = []
    for _, ti, tj, quad_idx in candidates:
        if ti in merged_tris or tj in merged_tris:
            continue
        merged_tris.add(ti)
        merged_tris.add(tj)
        out_polys.append(quad_idx)

    for ti, tri in active.items():
        if ti not in merged_tris:
            out_polys.append(list(tri))

    return out_polys


def _face_to_clean_polygons(
    face: ExtractedFace,
) -> Tuple[List[List[int]], List[Tuple[float, float, float]], Set[Tuple[int, int]]]:
    """Return (polygons_idx, verts_3d, boundary_undirected_edges) for non-EASE export.

    - Collapses collinear T-junction vertices on simple single-loop faces.
    - Emits 4-vertex convex quads whenever possible (rectangles, trapezoids, walls,
      floors, ceilings, stage, glass, audience) and clean triangle+quad splits on
      5+ corner gable walls and faces with holes.
    - Preserves exact original plane, normal/winding, and surface area.
    """
    verts = list(face.vertices)
    cycles = _extract_cycles_from_edges(face.boundary_edges, verts)

    # Compute undirected boundary edges from original true boundary
    orig_b_set: Set[Tuple[int, int]] = {(min(a, b), max(a, b)) for a, b in face.boundary_edges}

    # Fast path: single outer loop (no holes)
    if len(cycles) == 1:
        simp = _collapse_collinear_3d(cycles[0], verts)
        simp_b_set: Set[Tuple[int, int]] = {
            (min(simp[i], simp[(i + 1) % len(simp)]), max(simp[i], simp[(i + 1) % len(simp)]))
            for i in range(len(simp))
        }
        if len(simp) == 3:
            return [simp], verts, simp_b_set

        arr_s = np.asarray([verts[i] for i in simp], dtype=float)
        orig = arr_s.mean(axis=0)
        u, v = _plane_basis(face.normal)
        pts_2d = [(float((p - orig) @ u), float((p - orig) @ v)) for p in arr_s]

        if len(simp) == 4 and _signed_area_2d(pts_2d) > 0.0 and _is_convex_ccw_2d(pts_2d, eps=1e-6):
            return [simp], verts, simp_b_set

        # 5+ vertices or concave quad -> triangulate simplified ring & greedily merge to quads
        try:
            rev = False
            work_2d = list(pts_2d)
            work_idx = list(simp)
            if _signed_area_2d(work_2d) < 0.0:
                work_2d.reverse()
                work_idx.reverse()
                rev = True
            tris_local = triangulate_polygon_2d(work_2d)
            tris_global = []
            for i0, i1, i2 in tris_local:
                g = (work_idx[i0], work_idx[i1], work_idx[i2])
                tris_global.append((g[0], g[2], g[1]) if rev else g)
            polys = _merge_triangles_to_quads(tris_global, verts, face.normal)
            if polys:
                return polys, verts, simp_b_set
        except Exception:
            pass

    # Multi-cycle (with holes) or fallback: merge face.triangles greedily across internal edges
    polys = _merge_triangles_to_quads(face.triangles, verts, face.normal)
    return polys, verts, orig_b_set


# ---------------------------------------------------------------------------
# Coordinate Transform & File Writers
# ---------------------------------------------------------------------------

def _sanitize_material_name(name: str, used: Dict[str, str]) -> str:
    """Return a collision-safe ASCII OBJ/MTL/DAE material identifier (valid XML NCName)."""
    base = re.sub(r"[^A-Za-z0-9_]+", "_", name.strip().upper()).strip("_") or "SURFACE"
    if base[0].isdigit():
        base = f"M_{base}"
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
    simplify_quads: bool = True,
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

        if simplify_quads:
            polys, verts_in, b_set = _face_to_clean_polygons(f)
        else:
            polys = [list(t) for t in f.triangles]
            verts_in = f.vertices
            b_set = {(min(a, b), max(a, b)) for a, b in f.boundary_edges}

        pts = _rotate_and_scale_pts(
            verts_in,
            rotate_z_deg=rotate_z_deg,
            scale=scale,
            audience_offset_in=z_off,
        )
        for poly in polys:
            invis = 0
            if len(poly) == 4:
                i0, i1, i2, i3 = poly
                if (min(i0, i1), max(i0, i1)) not in b_set:
                    invis |= 1
                if (min(i1, i2), max(i1, i2)) not in b_set:
                    invis |= 2
                if (min(i2, i3), max(i2, i3)) not in b_set:
                    invis |= 4
                if (min(i3, i0), max(i3, i0)) not in b_set:
                    invis |= 8
                msp.add_3dface(
                    [pts[i0], pts[i1], pts[i2], pts[i3]],
                    dxfattribs={"layer": f.layer, "invisible": invis},
                )
            else:
                i0, i1, i2 = poly[:3]
                if (min(i0, i1), max(i0, i1)) not in b_set:
                    invis |= 1
                if (min(i1, i2), max(i1, i2)) not in b_set:
                    invis |= 2
                if (min(i2, i0), max(i2, i0)) not in b_set:
                    invis |= 8
                # Per Autodesk DXF spec, triangular 3DFACE repeats vertex 3 as vertex 4
                msp.add_3dface(
                    [pts[i0], pts[i1], pts[i2], pts[i2]],
                    dxfattribs={"layer": f.layer, "invisible": invis},
                )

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
    simplify_quads: bool = False,
) -> Path:
    """Write POLYLINE polyface entities (exact canonical when simplify_quads=False)."""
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
        if simplify_quads:
            raw_polys, raw_verts, b_set = _face_to_clean_polygons(f)
            # Re-index to keep only vertices actually referenced after collinear collapse
            remap: Dict[int, int] = {}
            compact_verts: List[Tuple[float, float, float]] = []
            polys: List[List[int]] = []
            for poly in raw_polys:
                np_poly: List[int] = []
                for idx in poly:
                    if idx not in remap:
                        remap[idx] = len(compact_verts)
                        compact_verts.append(raw_verts[idx])
                    np_poly.append(remap[idx])
                polys.append(np_poly)
            boundary_set = {
                (min(remap[a], remap[b]), max(remap[a], remap[b]))
                for a, b in b_set
                if a in remap and b in remap
            }
            verts_in = compact_verts
        else:
            polys = [list(t) for t in f.triangles]
            verts_in = f.vertices
            boundary_set = {(min(a, b), max(a, b)) for a, b in f.boundary_edges}

        pts = _rotate_and_scale_pts(
            verts_in,
            rotate_z_deg=rotate_z_deg,
            scale=scale,
            audience_offset_in=z_off,
        )
        pf = msp.add_polyface(dxfattribs={"layer": f.layer})
        for pt in pts:
            pf.append_vertex(pt, dxfattribs={"layer": f.layer, "flags": vertex_flags})

        for poly in polys:
            if len(poly) == 4:
                i0, i1, i2, i3 = poly
                dxf_rec = {
                    "layer": f.layer,
                    "vtx0": (i0 + 1) if (min(i0, i1), max(i0, i1)) in boundary_set else -(i0 + 1),
                    "vtx1": (i1 + 1) if (min(i1, i2), max(i1, i2)) in boundary_set else -(i1 + 1),
                    "vtx2": (i2 + 1) if (min(i2, i3), max(i2, i3)) in boundary_set else -(i2 + 1),
                    "vtx3": (i3 + 1) if (min(i3, i0), max(i3, i0)) in boundary_set else -(i3 + 1),
                }
            else:
                i0, i1, i2 = poly[:3]
                dxf_rec = {
                    "layer": f.layer,
                    "vtx0": (i0 + 1) if (min(i0, i1), max(i0, i1)) in boundary_set else -(i0 + 1),
                    "vtx1": (i1 + 1) if (min(i1, i2), max(i1, i2)) in boundary_set else -(i1 + 1),
                    "vtx2": (i2 + 1) if (min(i2, i0), max(i2, i0)) in boundary_set else -(i2 + 1),
                }
            pf.append_vertex((0.0, 0.0, 0.0), dxfattribs=dxf_rec)
            pf.vertices[-1].dxf.flags = face_record_flags

        pf.dxf.m_count = len(pts)
        pf.dxf.n_count = len(polys)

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
    """Write quad-preserving Z-up Wavefront .obj + companion .mtl grouped by layer."""
    scale = UNIT_SCALE_FROM_IN[units]
    mtl_path = obj_path.with_suffix(".mtl")
    obj_path.parent.mkdir(parents=True, exist_ok=True)

    used_mat: Dict[str, str] = {}
    by_layer: Dict[str, List[ExtractedFace]] = defaultdict(list)
    for f in faces:
        if exclude_audience and f.is_audience:
            continue
        by_layer[f.layer].append(f)

    mtl_lines = [
        "# Generated by venue-modeler export_model.py",
        f"# Units: {UNIT_LONG_NAME[units]} | Axis: Z-up (rotated {rotate_z_deg:g} deg Z from EASE 5)",
        "",
    ]
    obj_lines = [
        "# Generated by venue-modeler export_model.py",
        f"# Units: {UNIT_LONG_NAME[units]} | Axis: Z-up (rotated {rotate_z_deg:g} deg Z from EASE 5)",
        f"mtllib {mtl_path.name}",
        "",
    ]

    next_v_idx = 1  # OBJ vertex indices are 1-based global
    for layer in sorted(by_layer.keys()):
        mat = _sanitize_material_name(layer, used_mat)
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
            polys, verts_in, _ = _face_to_clean_polygons(f)
            used_idxs = sorted({i for poly in polys for i in poly})
            if not used_idxs:
                continue
            remap = {old_i: new_i for new_i, old_i in enumerate(used_idxs)}
            pts = _rotate_and_scale_pts(
                [verts_in[i] for i in used_idxs],
                rotate_z_deg=rotate_z_deg,
                scale=scale,
                audience_offset_in=z_off,
            )
            base_idx = next_v_idx
            for px, py, pz in pts:
                obj_lines.append(f"v {px:.6f} {py:.6f} {pz:.6f}")
            for poly in polys:
                idxs = " ".join(str(base_idx + remap[i]) for i in poly)
                obj_lines.append(f"f {idxs}")
            next_v_idx += len(pts)
        obj_lines.append("")

    mtl_path.write_text("\n".join(mtl_lines), encoding="utf-8")
    obj_path.write_text("\n".join(obj_lines), encoding="utf-8")
    return obj_path, mtl_path


def _write_collada_dae(
    faces: Sequence[ExtractedFace],
    dae_path: Path,
    *,
    units: str,
    rotate_z_deg: float,
    exclude_audience: bool,
    audience_offset_in: float,
) -> Path:
    """Write a zero-dependency quad-preserving COLLADA 1.4.1 (.dae) file (Z-up)."""
    from datetime import datetime, timezone

    scale = UNIT_SCALE_FROM_IN[units]
    unit_meter = UNIT_METER_FACTOR[units]
    dae_path.parent.mkdir(parents=True, exist_ok=True)

    ns = "http://www.collada.org/2005/11/COLLADASchema"
    ET.register_namespace("", ns)

    def _el(parent, tag: str, attrib: Optional[Dict[str, str]] = None, text: Optional[str] = None):
        node = ET.SubElement(parent, f"{{{ns}}}{tag}", attrib or {})
        if text is not None:
            node.text = text
        return node

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    root = ET.Element(f"{{{ns}}}COLLADA", {"version": "1.4.1"})
    asset = _el(root, "asset")
    _el(asset, "created", text=now_iso)
    _el(asset, "modified", text=now_iso)
    _el(asset, "unit", {"name": UNIT_LONG_NAME[units], "meter": f"{unit_meter:g}"})
    _el(asset, "up_axis", text="Z_UP")

    lib_effects = _el(root, "library_effects")
    lib_mats = _el(root, "library_materials")
    lib_geoms = _el(root, "library_geometries")
    lib_scenes = _el(root, "library_visual_scenes")
    vscene = _el(lib_scenes, "visual_scene", {"id": "Scene", "name": "Scene"})

    used_mat: Dict[str, str] = {}
    by_layer: Dict[str, List[ExtractedFace]] = defaultdict(list)
    for f in faces:
        if exclude_audience and f.is_audience:
            continue
        by_layer[f.layer].append(f)

    for layer in sorted(by_layer.keys()):
        base_id = _sanitize_material_name(layer, used_mat)
        mat_id = f"{base_id}-material"
        node_id = f"{base_id}-node"
        eff_id = f"{base_id}-effect"
        geom_id = f"{base_id}-mesh"
        r, g, b = _hex_to_rgb01(layer_color(layer))
        alpha = 0.45 if layer == "GLASS" else 1.0

        eff = _el(lib_effects, "effect", {"id": eff_id})
        prof = _el(eff, "profile_COMMON")
        tech = _el(prof, "technique", {"sid": "common"})
        lambert = _el(tech, "lambert")
        diff = _el(lambert, "diffuse")
        _el(diff, "color", text=f"{r:.4f} {g:.4f} {b:.4f} {alpha:.4f}")

        mat = _el(lib_mats, "material", {"id": mat_id, "name": base_id})
        _el(mat, "instance_effect", {"url": f"#{eff_id}"})

        pos_vals: List[str] = []
        vcounts: List[str] = []
        p_idxs: List[str] = []
        v_base = 0
        for f in by_layer[layer]:
            z_off = audience_offset_in if f.is_audience else 0.0
            polys, verts_in, _ = _face_to_clean_polygons(f)
            used_idxs = sorted({i for poly in polys for i in poly})
            if not used_idxs:
                continue
            remap = {old_i: new_i for new_i, old_i in enumerate(used_idxs)}
            pts = _rotate_and_scale_pts(
                [verts_in[i] for i in used_idxs],
                rotate_z_deg=rotate_z_deg,
                scale=scale,
                audience_offset_in=z_off,
            )
            for px, py, pz in pts:
                pos_vals.append(f"{px:.6f} {py:.6f} {pz:.6f}")
            for poly in polys:
                vcounts.append(str(len(poly)))
                p_idxs.extend(str(v_base + remap[i]) for i in poly)
            v_base += len(pts)

        geom = _el(lib_geoms, "geometry", {"id": geom_id, "name": base_id})
        mesh = _el(geom, "mesh")
        src = _el(mesh, "source", {"id": f"{geom_id}-positions"})
        _el(src, "float_array", {"id": f"{geom_id}-positions-array", "count": str(v_base * 3)}, " ".join(pos_vals))
        tc = _el(src, "technique_common")
        acc = _el(tc, "accessor", {"source": f"#{geom_id}-positions-array", "count": str(v_base), "stride": "3"})
        _el(acc, "param", {"name": "X", "type": "float"})
        _el(acc, "param", {"name": "Y", "type": "float"})
        _el(acc, "param", {"name": "Z", "type": "float"})

        verts_el = _el(mesh, "vertices", {"id": f"{geom_id}-vertices"})
        _el(verts_el, "input", {"semantic": "POSITION", "source": f"#{geom_id}-positions"})

        polylist = _el(mesh, "polylist", {"material": base_id, "count": str(len(vcounts))})
        _el(polylist, "input", {"semantic": "VERTEX", "source": f"#{geom_id}-vertices", "offset": "0"})
        _el(polylist, "vcount", text=" ".join(vcounts))
        _el(polylist, "p", text=" ".join(p_idxs))

        node = _el(vscene, "node", {"id": node_id, "name": base_id, "type": "NODE"})
        inst_g = _el(node, "instance_geometry", {"url": f"#{geom_id}"})
        bind_m = _el(inst_g, "bind_material")
        tc_m = _el(bind_m, "technique_common")
        _el(tc_m, "instance_material", {"symbol": base_id, "target": f"#{mat_id}"})

    scene = _el(root, "scene")
    _el(scene, "instance_visual_scene", {"url": "#Scene"})

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(str(dae_path), encoding="utf-8", xml_declaration=True)
    return dae_path


# ---------------------------------------------------------------------------
# EASE Focus 3 / RDShape Manual-Entry Worksheet & Calibrated PNG Underlay
# ---------------------------------------------------------------------------

def _trace_outer_ring_indices(face: ExtractedFace) -> Optional[List[int]]:
    """Trace the single outer boundary ring vertex index sequence from directed edges."""
    cycles = _extract_cycles_from_edges(face.boundary_edges, face.vertices)
    if not cycles:
        return None
    if len(cycles) == 1:
        return _collapse_collinear_2d(cycles[0], face.vertices)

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
    """
    ang = math.degrees(math.atan2(fy, fx)) - 180.0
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
    """Classify a 4-point audience polygon as Rectangle or symmetric Trapezoid."""
    if len(pts_scaled) != 4:
        return None

    def _vec2(i: int, j: int) -> np.ndarray:
        return np.array([pts_scaled[j][0] - pts_scaled[i][0], pts_scaled[j][1] - pts_scaled[i][1]], dtype=float)

    def _unit2(v: np.ndarray) -> Optional[np.ndarray]:
        ln = float(np.linalg.norm(v))
        return v / ln if ln > 1e-6 else None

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

    def _mid(idxs: Tuple[int, int]) -> np.ndarray:
        return 0.5 * (np.asarray(pts_scaled[idxs[0]], dtype=float) + np.asarray(pts_scaled[idxs[1]], dtype=float))

    def _pair_score(pair: Tuple[Tuple[int, int], Tuple[int, int]]) -> Tuple[int, float]:
        e_a, e_b = pair
        m_a = _mid(e_a)
        m_b = _mid(e_b)
        dz_a = abs(float(pts_scaled[e_a[0]][2] - pts_scaled[e_a[1]][2]))
        dz_b = abs(float(pts_scaled[e_b[0]][2] - pts_scaled[e_b[1]][2]))
        dz_between = abs(float(m_a[2] - m_b[2]))
        # Prefer the pair whose front/back edges are level and sloped along the depth axis
        is_sloped_depth = 1 if (dz_between > tol_len and max(dz_a, dz_b) <= tol_len) else 0
        d = m_a[:2] - m_b[:2]
        dn = float(np.linalg.norm(d))
        y_align = abs(float(d[1] / dn)) if dn >= 1e-6 else 0.0
        return (is_sloped_depth, y_align)

    (e0, e1) = max(parallel_pairs, key=_pair_score)
    m0 = _mid(e0)
    m1 = _mid(e1)

    if abs(float(m0[2] - m1[2])) > tol_len:
        # For raked seating, the lower edge is always the front edge closest to the stage/floor
        if m0[2] <= m1[2]:
            front_edge, back_edge, front_mid, back_mid = e0, e1, m0, m1
        else:
            front_edge, back_edge, front_mid, back_mid = e1, e0, m1, m0
    else:
        r0 = float(np.hypot(m0[0], m0[1]))
        r1 = float(np.hypot(m1[0], m1[1]))
        if r0 < r1 - 1e-6:
            front_edge, back_edge, front_mid, back_mid = e0, e1, m0, m1
        elif r1 < r0 - 1e-6:
            front_edge, back_edge, front_mid, back_mid = e1, e0, m1, m0
        elif m0[1] >= m1[1]:
            front_edge, back_edge, front_mid, back_mid = e0, e1, m0, m1
        else:
            front_edge, back_edge, front_mid, back_mid = e1, e0, m1, m0

    axis_2d = front_mid[:2] - back_mid[:2]
    depth = float(np.linalg.norm(axis_2d))
    if depth <= 1e-6:
        return None
    facing_u = axis_2d / depth

    front_vec = _vec2(front_edge[0], front_edge[1])
    back_vec = _vec2(back_edge[0], back_edge[1])
    front_w = float(np.linalg.norm(front_vec))
    back_w = float(np.linalg.norm(back_vec))
    front_u = front_vec / max(front_w, 1e-9)

    lateral_shift = abs(float(np.dot(front_u, axis_2d)))
    if lateral_shift > tol_len or abs(float(np.dot(front_u, facing_u))) > 0.005:
        return None

    shape = "Rectangle" if abs(front_w - back_w) <= tol_len else "Trapezoid"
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


def _collect_shapely_polygons(geom: Any) -> List[Any]:
    from shapely.geometry import Polygon as ShpPolygon

    if geom.is_empty:
        return []
    if isinstance(geom, ShpPolygon):
        return [geom] if geom.area > 1e-8 else []
    out: List[Any] = []
    if hasattr(geom, "geoms"):
        for g in geom.geoms:
            out.extend(_collect_shapely_polygons(g))
    return out


def _slice_l_interval(strip: Any, d_val: float, l_min: float, l_max: float, tol_len: float) -> Optional[Tuple[float, float]]:
    """Return lateral interval ``(l0, l1)`` of a strip polygon at depth ``d_val``."""
    from shapely.geometry import LineString

    ls: List[float] = []
    # Include all strip vertices within tol_len of d_val so 1e-12 float tilt on
    # a level front/back edge never collapses the slice to a single corner point.
    coords = list(strip.exterior.coords)[:-1]
    d_tol = max(tol_len, 1e-3)
    for dv, lv in coords:
        if abs(float(dv) - d_val) <= d_tol:
            ls.append(float(lv))

    line = LineString([(d_val, l_min - 1.0), (d_val, l_max + 1.0)])
    inter = strip.intersection(line)
    if not inter.is_empty:
        stack = [inter]
        while stack:
            g = stack.pop()
            if hasattr(g, "geoms"):
                stack.extend(list(g.geoms))
            elif hasattr(g, "coords"):
                for _, lv in g.coords:
                    ls.append(float(lv))
    if ls:
        return (min(ls), max(ls))
    return None


def _decompose_polygon_for_focus3(
    pts_scaled: List[Tuple[float, float, float]],
    *,
    tol_len: float,
    units: str,
    layer: str,
) -> List[Dict[str, Any]]:
    """Decompose an arbitrary planar audience polygon into native Focus 3 zones.

    Uses a sweep-line partition along the polygon's depth axis (uphill slope
    direction if raked, canonical ``-Y`` if flat) and emits non-overlapping
    ``Rectangle``, ``Trapezoid``, and ``Right Trapezoid`` pieces covering 100%
    of the polygon area.
    """
    from shapely.geometry import Polygon as ShpPolygon, box as shp_box

    if len(pts_scaled) < 3:
        return []

    arr = np.asarray(pts_scaled, dtype=float)
    z_min, z_max = float(arr[:, 2].min()), float(arr[:, 2].max())

    # Fit plane z = a*x + b*y + c via least squares
    A = np.column_stack([arr[:, 0], arr[:, 1], np.ones(len(arr))])
    coef, _, _, _ = np.linalg.lstsq(A, arr[:, 2], rcond=None)
    pa, pb, pc = float(coef[0]), float(coef[1]), float(coef[2])
    grad_norm = math.hypot(pa, pb)

    if (z_max - z_min) > tol_len and grad_norm > 1e-6:
        d_hat = (pa / grad_norm, pb / grad_norm)
    else:
        d_hat = (0.0, -1.0)
    l_hat = (-d_hat[1], d_hat[0])  # +90 deg CCW from depth_dir
    facing_vec = (-d_hat[0], -d_hat[1])
    ori_deg = _focus3_orientation_deg(facing_vec[0], facing_vec[1])
    min_edge = 0.05 / UNIT_METER_FACTOR[units]  # 0.05 m in active units

    def _to_xy(d_v: float, l_v: float) -> Tuple[float, float]:
        return (d_v * d_hat[0] + l_v * l_hat[0], d_v * d_hat[1] + l_v * l_hat[1])

    def _z_at(x: float, y: float) -> float:
        return pa * x + pb * y + pc

    dl_pts = [
        (float(p[0] * d_hat[0] + p[1] * d_hat[1]), float(p[0] * l_hat[0] + p[1] * l_hat[1]))
        for p in pts_scaled
    ]
    poly = ShpPolygon(dl_pts)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty or poly.area <= tol_len * tol_len:
        return []

    l_min_all = float(poly.bounds[1])
    l_max_all = float(poly.bounds[3])

    raw_ds = sorted(d for d, _ in dl_pts)
    d_breaks: List[float] = []
    for d in raw_ds:
        if not d_breaks or (d - d_breaks[-1]) > tol_len:
            d_breaks.append(d)
    if len(d_breaks) < 2:
        return []

    raw_pieces: List[Dict[str, Any]] = []
    piece_polys_dl: List[Any] = []
    incomplete = False

    def _emit_piece(
        lf0: float,
        lf1: float,
        lb0: float,
        lb1: float,
        d0: float,
        d1: float,
        shape: str,
        ral: Optional[int] = None,
    ) -> None:
        depth = d1 - d0
        fw = max(lf1 - lf0, 0.0)
        bw = max(lb1 - lb0, 0.0)
        if depth <= tol_len or max(fw, bw) <= tol_len:
            return
        fx_c, fy_c = _to_xy(d0, 0.5 * (lf0 + lf1))
        bx_c, by_c = _to_xy(d1, 0.5 * (lb0 + lb1))
        start_z = _z_at(fx_c, fy_c)
        end_z = _z_at(bx_c, by_c)
        rise = end_z - start_z
        d_mid = 0.5 * (d0 + d1)
        if shape == "Right Trapezoid" and ral == 1:
            ax, ay = _to_xy(d_mid, lf0)
        elif shape == "Right Trapezoid" and ral == 0:
            ax, ay = _to_xy(d_mid, lf1)
        else:
            ax, ay = _to_xy(d_mid, 0.25 * (lf0 + lf1 + lb0 + lb1))

        corners_dl = [(d0, lf0), (d0, lf1), (d1, lb1), (d1, lb0)]
        p_dl = ShpPolygon(corners_dl)
        if not p_dl.is_valid:
            p_dl = p_dl.buffer(0)
        if not p_dl.is_empty:
            piece_polys_dl.append(p_dl)
        poly_pts_canon: List[List[float]] = []
        for dv, lv in corners_dl:
            cx, cy = _to_xy(dv, lv)
            poly_pts_canon.append([cx, cy, _z_at(cx, cy)])

        raw_pieces.append({
            "shape": shape,
            "status": "decomposed",
            "orientation_deg": ori_deg,
            "front_center_x": fx_c,
            "front_center_y": fy_c,
            "anchor_x": ax,
            "anchor_y": ay,
            "right_angle_left": ral,
            "front_width": fw,
            "back_width": bw,
            "start_d": 0.0,
            "end_d": depth,
            "plan_depth": depth,
            "slope_length": math.hypot(depth, rise),
            "start_z": start_z,
            "end_z": end_z,
            "rake_deg": math.degrees(math.atan2(rise, depth)),
            "facing_vec": facing_vec,
            "poly_pts_canon": poly_pts_canon,
        })

    def _emit_strip_trapezoid(
        lf0: float,
        lf1: float,
        lb0: float,
        lb1: float,
        d0: float,
        d1: float,
        rec_depth: int = 0,
    ) -> None:
        nonlocal incomplete
        fw = lf1 - lf0
        bw = lb1 - lb0
        if (d1 - d0) <= tol_len or max(fw, bw) <= tol_len:
            return
        if abs(lf0 - lb0) <= tol_len and abs(lf1 - lb1) <= tol_len:
            _emit_piece(lf0, lf1, lb0, lb1, d0, d1, "Rectangle", ral=None)
            return
        if abs(0.5 * (lf0 + lf1) - 0.5 * (lb0 + lb1)) <= tol_len and fw >= min_edge and bw >= min_edge:
            _emit_piece(lf0, lf1, lb0, lb1, d0, d1, "Trapezoid", ral=None)
            return
        if abs(lf0 - lb0) <= tol_len:
            _emit_piece(lf0, lf1, lf0, lb1, d0, d1, "Right Trapezoid", ral=1)
            return
        if abs(lf1 - lb1) <= tol_len:
            _emit_piece(lf0, lf1, lb0, lf1, d0, d1, "Right Trapezoid", ral=0)
            return

        ov0 = max(lf0, lb0)
        ov1 = min(lf1, lb1)
        if ov0 <= ov1 + 1e-6:
            l_mid = 0.5 * (ov0 + ov1)
            if max(l_mid - lf0, l_mid - lb0) > tol_len:
                _emit_piece(lf0, l_mid, lb0, l_mid, d0, d1, "Right Trapezoid", ral=0)
            if max(lf1 - l_mid, lb1 - l_mid) > tol_len:
                _emit_piece(l_mid, lf1, l_mid, lb1, d0, d1, "Right Trapezoid", ral=1)
            return

        # Non-overlapping slanted parallelogram: subdivide depth so halves overlap
        if rec_depth >= 2:
            incomplete = True
            return
        k = max(2, math.ceil((ov0 - ov1) / max(fw, bw, tol_len)) + 1)
        k = min(k, 8)
        for j in range(k):
            t0 = j / float(k)
            t1 = (j + 1) / float(k)
            _emit_strip_trapezoid(
                lf0 + (lb0 - lf0) * t0,
                lf1 + (lb1 - lf1) * t0,
                lf0 + (lb0 - lf0) * t1,
                lf1 + (lb1 - lf1) * t1,
                d0 + (d1 - d0) * t0,
                d0 + (d1 - d0) * t1,
                rec_depth=rec_depth + 1,
            )

    for i in range(len(d_breaks) - 1):
        d0, d1 = d_breaks[i], d_breaks[i + 1]
        if (d1 - d0) <= tol_len:
            continue
        slab = poly.intersection(shp_box(d0, l_min_all - 1.0, d1, l_max_all + 1.0))
        strips = _collect_shapely_polygons(slab)
        strips.sort(key=lambda s: s.centroid.y)
        for strip in strips:
            if strip.area <= tol_len * tol_len:
                continue
            iv_f = _slice_l_interval(strip, d0, l_min_all, l_max_all, tol_len)
            iv_b = _slice_l_interval(strip, d1, l_min_all, l_max_all, tol_len)
            if iv_f is None or iv_b is None:
                incomplete = True
                continue
            _emit_strip_trapezoid(iv_f[0], iv_f[1], iv_b[0], iv_b[1], d0, d1)

    total = len(raw_pieces)
    if total == 0 or incomplete or not piece_polys_dl:
        return []
    from shapely.ops import unary_union

    got_union = unary_union(piece_polys_dl)
    if got_union.is_empty or got_union.symmetric_difference(poly).area / max(poly.area, 1e-9) > 0.02:
        return []
    for idx, piece in enumerate(raw_pieces, 1):
        if total == 1 and len(pts_scaled) == 4 and piece["shape"] == "Right Trapezoid":
            piece["status"] = "ok"
            side = "Left" if piece["right_angle_left"] == 1 else "Right"
            piece["notes"] = f"Right-angle side: {side} (RightAngleLeft={piece['right_angle_left']})."
        else:
            extra = ""
            if piece["shape"] == "Right Trapezoid":
                side = "Left" if piece["right_angle_left"] == 1 else "Right"
                extra = f"; Right-angle side: {side} (RightAngleLeft={piece['right_angle_left']})"
            piece["notes"] = (
                f"Decomposed piece {idx}/{total} from {len(pts_scaled)}-vertex polygon on {layer}{extra}."
            )
    return raw_pieces


def _export_focus3(
    faces: Sequence[ExtractedFace],
    out_dir: Path,
    stem: str,
    *,
    units: str,
    group_tiers: bool = False,
    prefix: str = "ease_focus_3",
    rotate_z_deg: float = 0.0,
    exclude_audience: bool = False,
    audience_offset_in: float = 0.0,
    write_html: bool = True,
    write_fc3_file: bool = False,
    fc3_only: bool = False,
    include_layers: Optional[Sequence[str]] = None,
) -> List[Path]:
    """Export Focus 3 worksheet (CSV + MD + HTML + PNG) and/or native ``.fc3`` project."""
    if units not in ("ft", "m"):
        raise ValueError("Worksheet/underlay export supports --units ft or m.")
    scale = UNIT_SCALE_FROM_IN[units]
    unit_to_m = UNIT_METER_FACTOR[units]
    tol_len = 0.05 if units == "ft" else 0.015
    seated_ear = 4.0 if units == "ft" else 1.2
    standing_ear = 5.6 if units == "ft" else 1.7

    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{stem}_{prefix}_zones.csv"
    md_path = out_dir / f"{stem}_{prefix}_zones.md"
    html_path = out_dir / f"{stem}_{prefix}_worksheet.html"
    png_path = out_dir / f"{stem}_{prefix}_plan.png"
    fc3_path = out_dir / f"{stem}_ease_focus_3.fc3"

    extra_layers = {x.strip().upper() for x in (include_layers or ()) if x and x.strip()}
    if exclude_audience:
        audience_faces: List[ExtractedFace] = []
    else:
        audience_faces = [
            f
            for f in faces
            if f.is_audience or (f.layer.strip().upper() in extra_layers and abs(float(f.normal[2])) >= 0.95)
        ]
    structural_faces = [f for f in faces if not f.is_audience]
    if not audience_faces and not exclude_audience:
        print(
            "[export_model] NOTE: no AUDIENCE* layers found in model; Focus 3 worksheet has 0 zones.",
            file=sys.stderr,
        )

    def _xform_face_pts(face: ExtractedFace) -> np.ndarray:
        z_off = audience_offset_in if face.is_audience else 0.0
        pts = _rotate_and_scale_pts(
            face.vertices,
            rotate_z_deg=rotate_z_deg,
            scale=scale,
            audience_offset_in=z_off,
        )
        return np.asarray(pts, dtype=float)

    def _scale_canonical_pts(face: ExtractedFace) -> np.ndarray:
        z_off = audience_offset_in if face.is_audience else 0.0
        pts = _rotate_and_scale_pts(
            face.vertices,
            rotate_z_deg=0.0,
            scale=scale,
            audience_offset_in=z_off,
        )
        return np.asarray(pts, dtype=float)

    rot_rad = math.radians(rotate_z_deg)
    rot_cos = math.cos(rot_rad)
    rot_sin = math.sin(rot_rad)

    def _rot_xy(x: float, y: float) -> Tuple[float, float]:
        if abs(rotate_z_deg) <= 1e-9:
            return (x, y)
        return (x * rot_cos - y * rot_sin, x * rot_sin + y * rot_cos)

    audience_faces.sort(
        key=lambda f: (f.layer, round(float(np.mean([v[2] for v in f.vertices])), 2), f.face_index)
    )

    rows: List[Dict[str, Any]] = []
    classified_items: List[Tuple[ExtractedFace, Dict[str, Any]]] = []
    zone_labels_for_plot: List[Tuple[str, float, float]] = []
    zone_polygons: List[Dict[str, Any]] = []

    def _face_center_xy(face: ExtractedFace) -> Tuple[float, float]:
        pts = _scale_canonical_pts(face)
        return _rot_xy(float(pts[:, 0].mean()), float(pts[:, 1].mean()))

    def _ring_pts_rotated(face: ExtractedFace, ring: Optional[Sequence[int]]) -> List[List[float]]:
        if not ring:
            return []
        pts = _xform_face_pts(face)
        return [[float(pts[i, 0]), float(pts[i, 1]), float(pts[i, 2])] for i in ring]

    for f in audience_faces:
        ring_idx = _trace_outer_ring_indices(f)
        if ring_idx is None:
            zid = f"Z{len(rows) + 1:02d}"
            rows.append({
                "Zone ID": zid,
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
            lx, ly = _face_center_xy(f)
            zone_labels_for_plot.append((zid, lx, ly))
            zone_polygons.append({"zone_id": zid, "points": [], "label_xy": [lx, ly]})
            continue

        # Classify in canonical room coordinates so rotating the export never swaps
        # width/depth or flips facing orientation on flat seating rectangles.
        canon_pts = _scale_canonical_pts(f)
        pts_scaled = [
            (float(canon_pts[i, 0]), float(canon_pts[i, 1]), float(canon_pts[i, 2]))
            for i in ring_idx
        ]
        cls = _classify_quad_for_focus3(pts_scaled, tol_len=tol_len)
        if cls is None:
            decomposed = _decompose_polygon_for_focus3(
                pts_scaled, tol_len=tol_len, units=units, layer=f.layer
            )
            if not decomposed:
                zid = f"Z{len(rows) + 1:02d}"
                rows.append({
                    "Zone ID": zid,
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
                lx, ly = _face_center_xy(f)
                zone_labels_for_plot.append((zid, lx, ly))
                zone_polygons.append({
                    "zone_id": zid,
                    "points": _ring_pts_rotated(f, ring_idx),
                    "label_xy": [lx, ly],
                })
                continue

            for piece in decomposed:
                if abs(rotate_z_deg) > 1e-9:
                    rx, ry = _rot_xy(float(piece["front_center_x"]), float(piece["front_center_y"]))
                    ax_r, ay_r = _rot_xy(float(piece["anchor_x"]), float(piece["anchor_y"]))
                    rfx, rfy = _rot_xy(float(piece["facing_vec"][0]), float(piece["facing_vec"][1]))
                    rot_poly = [
                        [*_rot_xy(float(p[0]), float(p[1])), float(p[2])]
                        for p in piece["poly_pts_canon"]
                    ]
                    piece = {
                        **piece,
                        "front_center_x": rx,
                        "front_center_y": ry,
                        "anchor_x": ax_r,
                        "anchor_y": ay_r,
                        "facing_vec": (rfx, rfy),
                        "orientation_deg": _focus3_orientation_deg(rfx, rfy),
                        "poly_pts": rot_poly,
                    }
                else:
                    piece = {**piece, "poly_pts": piece["poly_pts_canon"]}

                px_avg = sum(p[0] for p in piece["poly_pts"]) / len(piece["poly_pts"])
                py_avg = sum(p[1] for p in piece["poly_pts"]) / len(piece["poly_pts"])
                classified_items.append((f, {**piece, "label_xy": (px_avg, py_avg)}))
            continue

        if abs(rotate_z_deg) > 1e-9:
            rx, ry = _rot_xy(float(cls["front_center_x"]), float(cls["front_center_y"]))
            rfx, rfy = _rot_xy(float(cls["facing_vec"][0]), float(cls["facing_vec"][1]))
            cls = {
                **cls,
                "front_center_x": rx,
                "front_center_y": ry,
                "facing_vec": (rfx, rfy),
                "orientation_deg": _focus3_orientation_deg(rfx, rfy),
            }

        cx_plot = float(cls["front_center_x"] - cls["facing_vec"][0] * cls["plan_depth"] * 0.5)
        cy_plot = float(cls["front_center_y"] - cls["facing_vec"][1] * cls["plan_depth"] * 0.5)
        classified_items.append((f, {**cls, "label_xy": (cx_plot, cy_plot), "ring_idx": ring_idx}))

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
            "_anchor_x": c.get("anchor_x"),
            "_anchor_y": c.get("anchor_y"),
            "_right_angle_left": c.get("right_angle_left"),
        }

    if group_tiers and classified_items:
        groups: Dict[Tuple[str, int], List[Tuple[ExtractedFace, Dict[str, Any]]]] = defaultdict(list)
        for f, c in classified_items:
            ori_bucket = int(round((c["orientation_deg"] % 360.0) / 5.0)) % 72
            groups[(f.layer, ori_bucket)].append((f, c))

        u_scale = 1.0 if units == "ft" else 0.3048
        lat_tol = 0.25 * u_scale
        width_tol = 0.20 * u_scale
        overlap_tol = 0.10 * u_scale
        max_gap_tol = 1.0 * u_scale
        z_num = len(rows) + 1
        for (layer, _), members in groups.items():
            fx, fy = members[0][1]["facing_vec"]
            depth_dir = (-fx, -fy)
            lat_dir = (-depth_dir[1], depth_dir[0])

            # Partition into collinear lateral lanes so side-by-side blocks never merge.
            # Keep Right Trapezoid and decomposed pieces standalone so their anchors &
            # RightAngleLeft flags are never dropped by linear tier merging.
            lanes: List[List[Tuple[ExtractedFace, Dict[str, Any]]]] = []
            for item in members:
                _, c = item
                if c["shape"] == "Right Trapezoid" or c["status"] == "decomposed":
                    lanes.append([item])
                    continue
                lat_pos = c["front_center_x"] * lat_dir[0] + c["front_center_y"] * lat_dir[1]
                placed = False
                for lane in lanes:
                    ref = lane[0][1]
                    if ref["shape"] == "Right Trapezoid" or ref["status"] == "decomposed":
                        continue
                    ref_lat = ref["front_center_x"] * lat_dir[0] + ref["front_center_y"] * lat_dir[1]
                    if abs(lat_pos - ref_lat) <= lat_tol and abs(c["front_width"] - ref["front_width"]) <= width_tol:
                        lane.append(item)
                        placed = True
                        break
                if not placed:
                    lanes.append([item])

            for lane in lanes:
                lane.sort(
                    key=lambda item: item[1]["front_center_x"] * depth_dir[0] + item[1]["front_center_y"] * depth_dir[1]
                )
                # Split lanes across depth gaps (aisles/vomitories) so non-contiguous blocks never bridge
                runs: List[List[Tuple[ExtractedFace, Dict[str, Any]]]] = []
                for item in lane:
                    _, c = item
                    if not runs:
                        runs.append([item])
                        continue
                    prev_c = runs[-1][-1][1]
                    prev_end_proj = (
                        prev_c["front_center_x"] * depth_dir[0]
                        + prev_c["front_center_y"] * depth_dir[1]
                        + prev_c["plan_depth"]
                    )
                    cur_start_proj = c["front_center_x"] * depth_dir[0] + c["front_center_y"] * depth_dir[1]
                    if cur_start_proj - prev_end_proj > max_gap_tol:
                        runs.append([item])
                    else:
                        runs[-1].append(item)

                for run in runs:
                    if len(run) == 1:
                        f0, c = run[0]
                        zid = f"Z{z_num:02d}"
                        rows.append(_emit_classified_row(zid, "A01", layer, c, max_err="0.00"))
                        lx, ly = c.get("label_xy", (c["front_center_x"], c["front_center_y"]))
                        zone_labels_for_plot.append((zid, lx, ly))
                        pts_out = c.get("poly_pts") if c.get("poly_pts") else _ring_pts_rotated(f0, c.get("ring_idx"))
                        zone_polygons.append({
                            "zone_id": zid,
                            "points": pts_out,
                            "label_xy": [lx, ly],
                        })
                        z_num += 1
                        continue

                    origin_front = (run[0][1]["front_center_x"], run[0][1]["front_center_y"])

                    d_samples: List[Tuple[float, float]] = []
                    max_w_diff = 0.0
                    overlapping = False
                    prev_d1: Optional[float] = None
                    for _, c in run:
                        d0 = (c["front_center_x"] - origin_front[0]) * depth_dir[0] + (c["front_center_y"] - origin_front[1]) * depth_dir[1]
                        d1 = d0 + c["plan_depth"]
                        if prev_d1 is not None and d0 < prev_d1 - overlap_tol:
                            overlapping = True
                        prev_d1 = d1
                        d_samples.append((d0, c["start_z"]))
                        d_samples.append((d1, c["end_z"]))
                        max_w_diff = max(max_w_diff, abs(c["front_width"] - run[0][1]["front_width"]))

                    total_d = max(d for d, _ in d_samples)
                    if total_d <= 1e-6 or max_w_diff > width_tol or overlapping:
                        for a_i, (fi, c) in enumerate(run, 1):
                            zid = f"Z{z_num:02d}"
                            rows.append(_emit_classified_row(zid, f"A{a_i:02d}", layer, c, max_err="0.00"))
                            lx, ly = c.get("label_xy", (c["front_center_x"], c["front_center_y"]))
                            zone_labels_for_plot.append((zid, lx, ly))
                            pts_out = c.get("poly_pts") if c.get("poly_pts") else _ring_pts_rotated(fi, c.get("ring_idx"))
                            zone_polygons.append({
                                "zone_id": zid,
                                "points": pts_out,
                                "label_xy": [lx, ly],
                            })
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
                        "shape": run[0][1]["shape"],
                        "status": "grouped_simplified",
                        "orientation_deg": run[0][1]["orientation_deg"],
                        "front_center_x": origin_front[0],
                        "front_center_y": origin_front[1],
                        "front_width": run[0][1]["front_width"],
                        "back_width": run[-1][1]["back_width"],
                        "start_d": 0.0,
                        "end_d": total_d,
                        "plan_depth": total_d,
                        "slope_length": math.hypot(total_d, rise),
                        "start_z": start_z,
                        "end_z": end_z,
                        "rake_deg": math.degrees(math.atan2(rise, total_d)),
                        "notes": f"Simplified from {len(run)} stepped tiers on {layer} (max vertical fit error {max_err:.2f} {units}).",
                    }
                    zid = f"Z{z_num:02d}"
                    rows.append(_emit_classified_row(zid, "A01", layer, merged, max_err=f"{max_err:.3f}"))
                    mx_plot = float(origin_front[0] + depth_dir[0] * total_d * 0.5)
                    my_plot = float(origin_front[1] + depth_dir[1] * total_d * 0.5)
                    zone_labels_for_plot.append((zid, mx_plot, my_plot))
                    lat_u = (-depth_dir[1], depth_dir[0])
                    hw_f = merged["front_width"] * 0.5
                    hw_b = merged["back_width"] * 0.5
                    fx0, fy0 = origin_front
                    bx0, by0 = fx0 + depth_dir[0] * total_d, fy0 + depth_dir[1] * total_d
                    merged_poly = [
                        [fx0 - lat_u[0] * hw_f, fy0 - lat_u[1] * hw_f, start_z],
                        [fx0 + lat_u[0] * hw_f, fy0 + lat_u[1] * hw_f, start_z],
                        [bx0 + lat_u[0] * hw_b, by0 + lat_u[1] * hw_b, end_z],
                        [bx0 - lat_u[0] * hw_b, by0 - lat_u[1] * hw_b, end_z],
                    ]
                    zone_polygons.append({"zone_id": zid, "points": merged_poly, "label_xy": [mx_plot, my_plot]})
                    z_num += 1
    else:
        for _, (f, c) in enumerate(classified_items, 1):
            zid = f"Z{len(rows) + 1:02d}"
            rows.append(_emit_classified_row(zid, "A01", f.layer, c, max_err="0.00"))
            lx, ly = c.get("label_xy", (c["front_center_x"], c["front_center_y"]))
            zone_labels_for_plot.append((zid, lx, ly))
            pts_out = c.get("poly_pts") if c.get("poly_pts") else _ring_pts_rotated(f, c.get("ring_idx"))
            zone_polygons.append({
                "zone_id": zid,
                "points": pts_out,
                "label_xy": [lx, ly],
            })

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
    if not fc3_only:
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    plot_faces = list(structural_faces) + list(audience_faces)
    all_pts = [_xform_face_pts(f) for f in plot_faces if f.vertices]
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

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(fig_w, fig_h), dpi=100, facecolor="#FFFFFF")
    ax = fig.add_axes([0.0, 0.0, 1.0, 1.0])
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_axis_off()
    ax.set_facecolor("#FFFFFF")

    grid_step = 10.0 if units == "ft" else 5.0
    gx = math.ceil(x0 / grid_step) * grid_step
    while gx <= x1:
        ax.plot([gx, gx], [y0, y1], color="#E5E7EB", linewidth=0.6, zorder=0)
        gx += grid_step
    gy = math.ceil(y0 / grid_step) * grid_step
    while gy <= y1:
        ax.plot([x0, x1], [gy, gy], color="#E5E7EB", linewidth=0.6, zorder=0)
        gy += grid_step

    for f in structural_faces:
        pts_s = _xform_face_pts(f)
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

    for f in audience_faces:
        pts_s = _xform_face_pts(f)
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

    cross_r = min(world_w, world_h) * 0.03
    ax.plot([-cross_r, cross_r], [0, 0], color="#0284C7", linewidth=1.8, zorder=5)
    ax.plot([0, 0], [-cross_r, cross_r], color="#0284C7", linewidth=1.8, zorder=5)
    ax.text(cross_r * 0.3, cross_r * 0.3, "(0,0)", color="#0284C7", fontsize=9, fontweight="bold", zorder=6)

    for zid, zx, zy in zone_labels_for_plot:
        ax.text(zx, zy, zid, color="#991B1B", fontsize=10, fontweight="bold", ha="center", va="center", zorder=6)

    png_buf = io.BytesIO()
    fig.savefig(png_buf, format="png", dpi=100, facecolor="#FFFFFF")
    plt.close(fig)
    png_bytes = png_buf.getvalue()

    written: List[Path] = []
    if not fc3_only:
        png_path.write_bytes(png_bytes)
        written.extend([csv_path, md_path, png_path])

    if write_fc3_file:
        from PIL import Image

        with Image.open(io.BytesIO(png_bytes)) as _im:
            img_w_px, img_h_px = _im.size

        fc3_zones: List[Dict[str, Any]] = []
        note_lines: List[str] = [f"Exported by venue-modeler from {stem} (internal units: m)."]
        poly_by_id = {p["zone_id"]: p["points"] for p in zone_polygons}
        for r in rows:
            if r["Shape"] in ("Rectangle", "Trapezoid", "Right Trapezoid") and r["Front Center X"] != "":
                z_entry: Dict[str, Any] = {
                    "label": f"{r['Zone ID']} - {r['Layer']}",
                    "shape": r["Shape"],
                    "orientation_deg": float(r["Orientation (deg)"]),
                    "front_x_m": float(r["Front Center X"]) * unit_to_m,
                    "front_y_m": float(r["Front Center Y"]) * unit_to_m,
                    "depth_m": float(r["Plan Depth"]) * unit_to_m,
                    "front_width_m": float(r["Front Width"]) * unit_to_m,
                    "back_width_m": float(r["Back Width"]) * unit_to_m,
                    "start_d_m": float(r["Start D"]) * unit_to_m,
                    "end_d_m": float(r["End D"]) * unit_to_m,
                    "start_z_m": float(r["Start Z (Floor)"]) * unit_to_m,
                    "end_z_m": float(r["End Z (Floor)"]) * unit_to_m,
                }
                if r.get("_anchor_x") is not None and r.get("_anchor_y") is not None:
                    z_entry["anchor_x_m"] = float(r["_anchor_x"]) * unit_to_m
                    z_entry["anchor_y_m"] = float(r["_anchor_y"]) * unit_to_m
                if r.get("_right_angle_left") is not None:
                    z_entry["right_angle_left"] = int(r["_right_angle_left"])
                fc3_zones.append(z_entry)
            elif r["Status"] == "manual_trace_required":
                pts = poly_by_id.get(r["Zone ID"], [])
                pts_txt = ", ".join(f"({pt[0]:.2f}, {pt[1]:.2f}, {pt[2]:.2f})" for pt in pts)
                note_lines.append(
                    f"Manual trace required — {r['Zone ID']} ({r['Layer']}): "
                    f"{r['Notes']}" + (f" Corners [{units}]: {pts_txt}" if pts_txt else "")
                )

        write_fc3(
            fc3_path,
            fc3_zones,
            title=stem,
            notes="\n".join(note_lines),
            layout_png_bytes=png_bytes,
            img_width_px=img_w_px,
            img_height_px=img_h_px,
            world_x0_m=x0 * unit_to_m,
            world_x1_m=x1 * unit_to_m,
            world_y0_m=y0 * unit_to_m,
            world_y1_m=y1 * unit_to_m,
        )
        written.append(fc3_path)

    if fc3_only:
        return written

    if write_html:
        write_focus3_worksheet_html(
            html_path,
            stem=stem,
            units=units,
            rows=rows,
            zone_polygons=zone_polygons,
            png_bytes=png_bytes,
            png_filename=png_path.name,
            csv_filename=csv_path.name,
            fc3_filename=fc3_path.name if write_fc3_file else None,
            world_bounds={"x0": x0, "x1": x1, "y0": y0, "y1": y1},
            seated_ear=seated_ear,
            standing_ear=standing_ear,
        )
        written.append(html_path)

    md_lines = [
        f"# EASE Focus 3 / 2D Basemap Worksheet — {stem}",
        "",
        "> **Manual-entry worksheet:** EASE Focus 3 has no 3D DXF import, and RCF RDShape currently",
        "> accepts 2D basemaps only. Use the calibrated PNG below plus this table to rebuild zones cleanly.",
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

    companions = [f"CSV companion: `{csv_path.name}`"]
    if write_html:
        companions.append(f"Interactive HTML worksheet: `{html_path.name}`")
    if write_fc3_file:
        companions.append(f"Native EASE Focus 3 project: `{fc3_path.name}`")
    md_lines.extend(["", " · ".join(companions), ""])
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return written


# ---------------------------------------------------------------------------
# Public API & CLI
# ---------------------------------------------------------------------------

def export_for_target(
    src_path: Union[str, Path],
    target: str,
    *,
    out_dir: Optional[Union[str, Path]] = None,
    units: Optional[str] = None,
    rotate_z_deg: Optional[float] = None,
    polyface: bool = False,
    force_3dface: bool = False,
    exclude_audience: bool = False,
    audience_offset_ft: float = 0.0,
    group_tiers: bool = False,
    include_layers: Optional[Sequence[str]] = None,
    try_dwg: bool = False,
    extracted: Optional[Tuple[List[ExtractedFace], int, Any]] = None,
) -> Tuple[List[Path], TargetSpec]:
    """Export a canonical EASE 5 DXF/DWG model to a format target or platform preset."""
    src = Path(src_path)
    raw_key = target.strip().lower()
    spec = resolve_target(target)

    if polyface and force_3dface:
        raise ValueError("Cannot pass both --polyface and --3dface.")
    if spec.canonical == "ease5" and force_3dface:
        raise ValueError(
            "Canonical 'ease5' target requires POLYLINE polyface entities; --3dface is incompatible."
        )

    if extracted is not None:
        faces, insunits, _ = extracted
    else:
        faces, insunits, _ = extract_model_faces(src, strict=True)
    if insunits != 1:
        raise ValueError(
            f"Expected canonical EASE 5 input in inches ($INSUNITS=1), got $INSUNITS={insunits}."
        )

    if faces:
        norm_layers = {" ".join(f.layer.upper().split()) for f in faces}
        if norm_layers == {"DEFAULT 100% REFLECTIVE"}:
            print(
                "[export_model] WARNING: all faces are on EASE's collapsed 'DEFAULT  100% REFLECTIVE' layer "
                "(likely an EASE 5 re-export); export from the pre-EASE canonical DXF/DWG to preserve acoustic layers.",
                file=sys.stderr,
            )

    cfg = load_config(start_dir=src.parent)
    if spec.canonical == "ease5":
        # Canonical EASE 5 exports are always inches ($INSUNITS=1), R2018, polyface.
        eff_units = "in"
    elif units is not None:
        eff_units = units.lower()
    elif cfg["configured"]:
        eff_units = cfg["units"]
    else:
        eff_units = spec.default_units
    if eff_units not in UNIT_SCALE_FROM_IN:
        raise ValueError(f"Unsupported units '{eff_units}'. Use ft, m, or in.")
    eff_rot = spec.default_rotate_z_deg if rotate_z_deg is None else float(rotate_z_deg)
    aud_off_in = float(audience_offset_ft) * 12.0

    dest_dir = Path(out_dir) if out_dir is not None else src.parent / "exports"
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = src.stem

    written: List[Path] = []
    if "fc3" in spec.formats and "underlay" not in spec.formats:
        written.extend(
            _export_focus3(
                faces,
                dest_dir,
                stem,
                units=eff_units,
                group_tiers=group_tiers,
                prefix="ease_focus_3",
                rotate_z_deg=eff_rot,
                exclude_audience=exclude_audience,
                audience_offset_in=aud_off_in,
                write_html=False,
                write_fc3_file=True,
                fc3_only=True,
                include_layers=include_layers,
            )
        )
        eff_spec = replace(
            spec,
            import_note=_format_import_note(spec, eff_units=eff_units, eff_rot=eff_rot, use_polyface=False),
        )
        return written, eff_spec

    if "underlay" in spec.formats:
        is_focus3 = ("fc3" in spec.formats) or (raw_key in ("ease-focus-3", "focus3"))
        prefix = "ease_focus_3" if is_focus3 else "underlay"
        f3_rot = eff_rot
        written.extend(
            _export_focus3(
                faces,
                dest_dir,
                stem,
                units=eff_units,
                group_tiers=group_tiers,
                prefix=prefix,
                rotate_z_deg=f3_rot,
                exclude_audience=exclude_audience,
                audience_offset_in=aud_off_in,
                write_html=True,
                write_fc3_file=is_focus3,
                include_layers=include_layers,
            )
        )
        eff_spec = replace(
            spec,
            import_note=_format_import_note(spec, eff_units=eff_units, eff_rot=f3_rot, use_polyface=False),
        )
        return written, eff_spec

    file_stem = f"{stem}_{spec.canonical}"
    use_polyface = spec.dxf_entity == "polyface"
    if polyface:
        use_polyface = True
    if force_3dface:
        use_polyface = False

    if "dxf" in spec.formats:
        dxf_out = dest_dir / f"{file_stem}.dxf"
        _guard_not_source(dxf_out, src)

        if use_polyface:
            _write_dxf_polyface(
                faces,
                dxf_out,
                dxf_version="R2018" if spec.dxf_version == "" else spec.dxf_version,
                units=eff_units,
                rotate_z_deg=eff_rot,
                exclude_audience=exclude_audience,
                audience_offset_in=aud_off_in,
                simplify_quads=False,
            )
        else:
            _write_dxf_3dface(
                faces,
                dxf_out,
                dxf_version="R2013" if spec.dxf_version == "" else spec.dxf_version,
                units=eff_units,
                rotate_z_deg=eff_rot,
                exclude_audience=exclude_audience,
                audience_offset_in=aud_off_in,
                simplify_quads=True,
            )
        written.append(dxf_out)

        if spec.canonical == "ease5" and try_dwg:
            dwg_out = dest_dir / f"{file_stem}.dwg"
            _guard_not_source(dwg_out, src)
            try:
                convert_dxf_to_dwg(dxf_out, dwg_out)
                written.append(dwg_out)
            except (ODANotFoundError, RuntimeError, ValueError) as exc:
                print(f"[export_model] WARNING: {exc}", file=sys.stderr)

    if "obj" in spec.formats:
        obj_out = dest_dir / f"{file_stem}.obj"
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

    if "dae" in spec.formats:
        dae_out = dest_dir / f"{file_stem}.dae"
        _guard_not_source(dae_out, src)
        _write_collada_dae(
            faces,
            dae_out,
            units=eff_units,
            rotate_z_deg=eff_rot,
            exclude_audience=exclude_audience,
            audience_offset_in=aud_off_in,
        )
        written.append(dae_out)

    eff_spec = replace(
        spec,
        import_note=_format_import_note(spec, eff_units=eff_units, eff_rot=eff_rot, use_polyface=use_polyface),
    )
    return written, eff_spec


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export a canonical EASE 5 room model (.dxf/.dwg) by file format or platform preset."
    )
    parser.add_argument("model", help="Path to canonical EASE 5 .dxf or .dwg room model")
    parser.add_argument(
        "--targets",
        default=None,
        help=(
            "Comma-separated formats (ease5, dxf-polyface, dxf-3dface, obj, dae, universal, underlay, fc3) "
            "or presets (fulcrum, jbl, mapp3d, coda, sketchup, ease-focus-3). "
            "Defaults to user config default_targets or 'universal'."
        ),
    )
    parser.add_argument("--out-dir", help="Output directory (default: <model_dir>/exports)")
    parser.add_argument("--units", choices=["in", "ft", "m"], help="Override output units")
    parser.add_argument("--rotate-z", type=float, help="Absolute Z-axis rotation override in degrees (CCW)")
    parser.add_argument("--polyface", action="store_true", help="Force POLYLINE polyface entities on DXF export")
    parser.add_argument("--3dface", dest="force_3dface", action="store_true", help="Force 3DFACE entities on DXF export")
    parser.add_argument("--exclude-audience", action="store_true", help="Omit AUDIENCE* faces from CAD/OBJ/DAE exports")
    parser.add_argument("--audience-offset-ft", type=float, default=0.0, help="Raise AUDIENCE* faces by this offset in feet before export")
    parser.add_argument("--group-tiers", action="store_true", help="For underlay/ease-focus-3, simplify consecutive stepped audience faces into one linear slope")
    parser.add_argument(
        "--include-layers",
        default=None,
        help="Comma-separated non-AUDIENCE layer names whose horizontal faces should also be exported as Focus 3 zones (e.g. FIELD,COURT,STAGE)",
    )
    parser.add_argument("--dwg", action="store_true", help="For ease5 target, also emit .dwg via ODA if available")
    args = parser.parse_args(argv)

    src = Path(args.model)
    if not src.is_file():
        parser.error(f"Input model not found: {src}")

    if args.targets is None:
        cfg = load_config(start_dir=src.parent)
        if cfg["configured"]:
            raw_targets = list(cfg["default_targets"])
            if args.dwg and not any(resolve_target(t).canonical == "ease5" for t in raw_targets):
                raw_targets.append("ease5")
        else:
            raw_targets = ["ease5"] if args.dwg else ["universal"]
    else:
        raw_targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    if not raw_targets:
        parser.error("No export targets specified.")

    try:
        resolved_specs = [resolve_target(t) for t in raw_targets]
        if args.dwg and not any(s.canonical == "ease5" for s in resolved_specs):
            print(
                "ERROR: --dwg requires the 'ease5' target (e.g. --targets ease5 --dwg).",
                file=sys.stderr,
            )
            return 1

        # Extract (and convert DWG via ODA if needed) ONCE across all requested targets.
        extracted = extract_model_faces(src, strict=True)
        dwg_written = False
        extra_layers = [x.strip() for x in args.include_layers.split(",") if x.strip()] if args.include_layers else None
        for t in raw_targets:
            files, spec = export_for_target(
                src,
                t,
                out_dir=args.out_dir,
                units=args.units,
                rotate_z_deg=args.rotate_z,
                polyface=args.polyface,
                force_3dface=args.force_3dface,
                exclude_audience=args.exclude_audience,
                audience_offset_ft=args.audience_offset_ft,
                group_tiers=args.group_tiers,
                include_layers=extra_layers,
                try_dwg=args.dwg,
                extracted=extracted,
            )
            if spec.canonical == "ease5" and any(fp.suffix.lower() == ".dwg" for fp in files):
                dwg_written = True
            print(f"[{spec.canonical}] ({spec.status}) wrote:")
            for fp in files:
                print(f"  - {fp}")
            print(f"  Import note: {spec.import_note}")
        if args.dwg and not dwg_written:
            print(
                "ERROR: --dwg was requested, but DWG conversion failed (DXF outputs were preserved).",
                file=sys.stderr,
            )
            return 1
    except (OSError, ValueError, RuntimeError, ezdxf.DXFError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
