"""QA validator, revision diff, and 4-view preview renderer for AFMG EASE 5 room models.

Checks:
  - Units ($INSUNITS == 1, inches)
  - Origin and bounding box in feet
  - Face count and per-layer breakdown
  - 3DFACE count (must be 0) and warnings for unmerged MESH/INSERT/3DSOLID
  - Non-planar faces (> 0.05 in) with worst-vertex 3D coordinates
  - Coplanar overlapping structural faces (e.g. GLASS over WALLS without inset)
  - Open edges (watertight check for indoor rooms; skipped with --outdoor)
  - Non-manifold edges shared by >2 faces
  - Flipped faces (inward normal consistency and signed volume direction)
  - Enclosed volume (flagged unreliable if faces are flipped/open, approximate if
    interior objects rest on room surfaces)
  - Optional revision diff (--diff <baseline.dxf|dwg>) against a previous model
  - Generates a 4-view preview PNG with fixed layer colours + defect overlays

Exits non-zero when any error-level check fails.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import ezdxf
import numpy as np
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

if __package__:
    from .ease_cad import (
        _is_convex_ccw_2d,
        _newell_normal,
        _plane_basis,
        _signed_area_2d,
        convert_dwg_to_temp_dxf,
        triangulate_polygon_2d,
    )
else:
    from ease_cad import (
        _is_convex_ccw_2d,
        _newell_normal,
        _plane_basis,
        _signed_area_2d,
        convert_dwg_to_temp_dxf,
        triangulate_polygon_2d,
    )

# Fixed, visually distinct preview colours per surface role
LAYER_COLORS: Dict[str, str] = {
    "FLOOR": "#C8A878",           # Warm tan
    "WALLS": "#7A8B99",           # Slate gray-blue
    "CEILING": "#B8C7D9",         # Pale steel
    "STAGE": "#D4882A",           # Rich amber
    "BALCONY": "#8E6B9E",         # Muted purple
    "GLASS": "#38BDF8",           # Bright sky cyan (distinct from FLOOR)
    "ACOUSTIC PANEL": "#4CAF50",  # Leaf green
    "OPENING": "#E040FB",         # Magenta
    "FOH": "#E57373",             # Coral red
    "SOFFIT": "#9FA8DA",          # Soft indigo
    "AUDIENCE": "#DC2626",        # Crimson
    "AUDIENCE FLOOR": "#DC2626",  # Crimson
    "AUDIENCE TIERED": "#B91C1C", # Deeper crimson
    "AUDIENCE BALCONY": "#E11D48",# Rose crimson
}

AUDIENCE_SUBLAYER_PALETTE = [
    "#DC2626",
    "#EA580C",
    "#E11D48",
    "#9F1239",
]

FALLBACK_PALETTE = [
    "#14B8A6",
    "#F59E0B",
    "#6366F1",
    "#EC4899",
    "#84CC16",
    "#0EA5E9",
]


def layer_color(layer: str) -> str:
    upper = layer.upper()
    if upper in LAYER_COLORS:
        return LAYER_COLORS[upper]
    if upper.startswith("AUDIENCE"):
        idx = zlib.crc32(upper.encode("utf-8")) % len(AUDIENCE_SUBLAYER_PALETTE)
        return AUDIENCE_SUBLAYER_PALETTE[idx]
    idx = zlib.crc32(upper.encode("utf-8")) % len(FALLBACK_PALETTE)
    return FALLBACK_PALETTE[idx]


@dataclass
class ExtractedFace:
    """Geometry extracted from a single DXF POLYLINE polyface entity."""

    layer: str
    vertices: List[Tuple[float, float, float]]  # inches
    triangles: List[Tuple[int, int, int]]       # indices into vertices
    boundary_edges: List[Tuple[int, int]]       # directed outer/hole boundary half-edges
    normal: np.ndarray
    max_planarity_err_in: float
    worst_planarity_pt_in: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    face_index: int = 0                         # 0-based index among all extracted polyfaces

    @property
    def is_audience(self) -> bool:
        return self.layer.upper().startswith("AUDIENCE")


def _empty_defects() -> Dict[str, List[Dict[str, Any]]]:
    return {
        "non_planar": [],
        "overlaps": [],
        "open_edges": [],
        "flipped_edges": [],
        "non_manifold_edges": [],
    }


@dataclass
class QAReport:
    path: str
    units_code: int
    units_ok: bool
    face_count: int
    structural_face_count: int
    audience_face_count: int
    three_d_face_count: int
    layer_counts: Dict[str, int]
    bbox_ft: Dict[str, Tuple[float, float]]
    non_planar_faces: int
    overlapping_faces: int
    open_edges: int
    resting_contact_edges: int
    non_manifold_edges: int
    flipped_edges: int
    inverted_shell: bool
    volume_ft3: Optional[float]
    volume_note: str
    outdoor: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    volume_status: str = "unreliable"  # "exact" | "approximate" | "unreliable" | "na"
    defects: Dict[str, List[Dict[str, Any]]] = field(default_factory=_empty_defects)
    dimension_checks: List[Dict[str, Any]] = field(default_factory=list)
    measured_dims_ft: Dict[str, Optional[float]] = field(default_factory=dict)
    layer_areas_ft2: Dict[str, float] = field(default_factory=dict)
    layer_bboxes_ft: Dict[str, Dict[str, List[float]]] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return len(self.errors) == 0


def _extract_polyface(entity, *, strict: bool = False) -> Optional[ExtractedFace]:
    """Extract vertices, triangles, true boundary half-edges, normal, and planarity.

    When strict=True, raises ValueError on dropped face records, out-of-range
    vertex indices, malformed quads, or degenerate triangles so exporters never
    silently lose geometry.
    """
    layer = entity.dxf.layer.upper()
    verts: List[Tuple[float, float, float]] = []
    face_records = []

    for v in entity.vertices:
        if v.is_face_record:
            raw = [
                v.dxf.get("vtx0", 0),
                v.dxf.get("vtx1", 0),
                v.dxf.get("vtx2", 0),
                v.dxf.get("vtx3", 0),
            ]
            face_records.append(raw)
        elif v.is_poly_face_mesh_vertex:
            loc = v.dxf.location
            verts.append((float(loc.x), float(loc.y), float(loc.z)))

    if len(verts) < 3 or not face_records:
        if strict:
            raise ValueError(
                f"Polyface on layer '{layer}' has fewer than 3 vertices or no face records."
            )
        return None

    arr = np.asarray(verts, dtype=float)
    triangles: List[Tuple[int, int, int]] = []

    for rec_idx, rec in enumerate(face_records):
        nonzero = [idx for idx in rec if idx != 0]
        if len(nonzero) < 3:
            if strict:
                raise ValueError(
                    f"Polyface on layer '{layer}' face record #{rec_idx} has fewer than 3 vertices."
                )
            continue
        abs_idx = [abs(idx) - 1 for idx in nonzero]
        if any(i < 0 or i >= len(verts) for i in abs_idx):
            if strict:
                raise ValueError(
                    f"Polyface on layer '{layer}' face record #{rec_idx} references out-of-range vertex index."
                )
            continue

        if len(abs_idx) == 3:
            if len(set(abs_idx)) < 3:
                if strict:
                    raise ValueError(
                        f"Polyface on layer '{layer}' face record #{rec_idx} is degenerate (repeated vertex)."
                    )
                continue
            triangles.append((abs_idx[0], abs_idx[1], abs_idx[2]))
        elif len(abs_idx) == 4:
            # Deduplicate repeated vertices (e.g., [1, 2, 3, 3] triangular polyface records)
            dedup: List[int] = []
            for idx_v in abs_idx:
                if not dedup or dedup[-1] != idx_v:
                    dedup.append(idx_v)
            if len(dedup) > 1 and dedup[0] == dedup[-1]:
                dedup.pop()
            if len(dedup) < 3 or len(set(dedup)) < 3:
                if strict:
                    raise ValueError(
                        f"Polyface on layer '{layer}' face record #{rec_idx} is degenerate (repeated vertex)."
                    )
                continue
            if len(dedup) == 3:
                triangles.append((dedup[0], dedup[1], dedup[2]))
                continue

            # Handle both strictly convex and concave/collinear quads cleanly
            q_pts = [verts[i] for i in dedup]
            try:
                qn = _newell_normal(q_pts)
                u, v = _plane_basis(qn)
                q_orig = np.asarray(q_pts, dtype=float).mean(axis=0)
                q_2d = [(float((np.array(p) - q_orig) @ u), float((np.array(p) - q_orig) @ v)) for p in q_pts]
                if _is_convex_ccw_2d(q_2d):
                    triangles.append((dedup[0], dedup[1], dedup[2]))
                    triangles.append((dedup[0], dedup[2], dedup[3]))
                else:
                    if _signed_area_2d(q_2d) < 0:
                        q_2d.reverse()
                        dedup.reverse()
                    for t0, t1, t2 in triangulate_polygon_2d(q_2d):
                        triangles.append((dedup[t0], dedup[t1], dedup[t2]))
            except Exception as exc:
                if strict:
                    raise ValueError(
                        f"Polyface on layer '{layer}' quad record #{rec_idx} could not be triangulated: {exc}"
                    ) from exc
                triangles.append((dedup[0], dedup[1], dedup[2]))
                triangles.append((dedup[0], dedup[2], dedup[3]))

    if not triangles:
        if strict:
            raise ValueError(f"Polyface on layer '{layer}' yielded no valid triangles.")
        return None

    # Compute area-weighted normal
    normal_sum = np.zeros(3, dtype=float)
    for i0, i1, i2 in triangles:
        tri_cross = np.cross(arr[i1] - arr[i0], arr[i2] - arr[i0])
        if strict and float(np.linalg.norm(tri_cross)) < 1e-10:
            raise ValueError(
                f"Polyface on layer '{layer}' contains a degenerate zero-area triangle."
            )
        normal_sum += tri_cross
    n_len = float(np.linalg.norm(normal_sum))
    if n_len < 1e-10:
        if strict:
            raise ValueError(f"Polyface on layer '{layer}' has zero-length aggregate normal.")
        return None
    normal = normal_sum / n_len

    # Derive true boundary half-edges directly from triangle topology (edges whose reverse is absent)
    half_edge_counts: Counter = Counter()
    for i0, i1, i2 in triangles:
        for a, b in ((i0, i1), (i1, i2), (i2, i0)):
            if a != b:
                half_edge_counts[(a, b)] += 1

    boundary_edges: List[Tuple[int, int]] = []
    for (a, b), cnt in half_edge_counts.items():
        rev_cnt = half_edge_counts.get((b, a), 0)
        for _ in range(max(0, cnt - rev_cnt)):
            boundary_edges.append((a, b))

    centroid = arr.mean(axis=0)
    devs = np.abs((arr - centroid) @ normal)
    worst_idx = int(np.argmax(devs))
    max_dev = float(devs[worst_idx])
    worst_pt = (float(arr[worst_idx, 0]), float(arr[worst_idx, 1]), float(arr[worst_idx, 2]))

    return ExtractedFace(
        layer=layer,
        vertices=verts,
        triangles=triangles,
        boundary_edges=boundary_edges,
        normal=normal,
        max_planarity_err_in=max_dev,
        worst_planarity_pt_in=worst_pt,
    )


class _VertexClusterer:
    """Tolerance-based 3D vertex clustering via 27-neighbor spatial hash (no grid aliasing)."""

    def __init__(self, tol: float = 0.05) -> None:
        self.tol = float(tol)
        self.cell_size = max(self.tol * 2.0, 0.05)
        self.grid: Dict[Tuple[int, int, int], List[int]] = defaultdict(list)
        self.coords: List[np.ndarray] = []

    def get_id(self, pt: Tuple[float, float, float]) -> int:
        v = np.array(pt, dtype=float)
        cx = int(math.floor(v[0] / self.cell_size))
        cy = int(math.floor(v[1] / self.cell_size))
        cz = int(math.floor(v[2] / self.cell_size))

        best_id = -1
        best_d = self.tol
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for cid in self.grid.get((cx + dx, cy + dy, cz + dz), ()):
                        d = float(np.linalg.norm(v - self.coords[cid]))
                        if d <= best_d:
                            best_d = d
                            best_id = cid
        if best_id >= 0:
            return best_id

        new_id = len(self.coords)
        self.coords.append(v)
        self.grid[(cx, cy, cz)].append(new_id)
        return new_id


@dataclass
class _FaceCache:
    origin: np.ndarray
    u: np.ndarray
    v: np.ndarray
    normal: np.ndarray
    poly: object
    poly_buf: object


def _build_face_cache(face: ExtractedFace, buf_tol: float = 0.02) -> Optional[_FaceCache]:
    arr = np.asarray(face.vertices, dtype=float)
    origin = arr.mean(axis=0)
    n = face.normal
    u, v = _plane_basis(n)

    tris_2d = []
    for i0, i1, i2 in face.triangles:
        pts2 = []
        for idx in (i0, i1, i2):
            d = arr[idx] - origin
            pts2.append((float(d @ u), float(d @ v)))
        p = Polygon(pts2)
        if p.is_valid and p.area > 1e-6:
            tris_2d.append(p)
    if not tris_2d:
        return None
    poly = unary_union(tris_2d)
    return _FaceCache(origin=origin, u=u, v=v, normal=n, poly=poly, poly_buf=poly.buffer(buf_tol))


def _edge_rests_on_face(
    p0: np.ndarray,
    p1: np.ndarray,
    edge_face_normal: np.ndarray,
    fc: _FaceCache,
    plane_tol: float = 0.05,
) -> bool:
    """Return True if segment (p0, p1) rests cleanly on a non-coplanar supporting face."""
    # Never let coplanar overlapping faces mask each other's open edges
    if abs(float(np.dot(edge_face_normal, fc.normal))) >= 0.99:
        return False
    if abs(float((p0 - fc.origin) @ fc.normal)) > plane_tol:
        return False
    if abs(float((p1 - fc.origin) @ fc.normal)) > plane_tol:
        return False
    d0 = p0 - fc.origin
    d1 = p1 - fc.origin
    seg = LineString([(float(d0 @ fc.u), float(d0 @ fc.v)), (float(d1 @ fc.u), float(d1 @ fc.v))])
    return bool(fc.poly_buf.covers(seg))


def _detect_coplanar_overlaps(
    structural: Sequence[ExtractedFace],
    caches: Sequence[Optional[_FaceCache]],
    plane_tol_in: float = 0.1,
    area_tol_in2: float = 0.05,
) -> List[Tuple[int, int, float, List[float]]]:
    """Return list of (face_i, face_j, overlap_area_in2, point_ft) for coplanar overlapping structural faces."""
    overlaps: List[Tuple[int, int, float, List[float]]] = []
    n = len(structural)
    for i in range(n):
        fi = structural[i]
        ci = caches[i]
        if ci is None:
            continue
        for j in range(i + 1, n):
            fj = structural[j]
            cj = caches[j]
            if cj is None:
                continue
            if abs(float(np.dot(fi.normal, fj.normal))) < 0.999:
                continue
            if abs(float(np.dot(cj.origin - ci.origin, ci.normal))) > plane_tol_in:
                continue
            # Project face j triangles into face i's (u, v) frame
            arr_j = np.asarray(fj.vertices, dtype=float)
            tris_j = []
            for a, b, c in fj.triangles:
                pts2 = [
                    (float((arr_j[idx] - ci.origin) @ ci.u), float((arr_j[idx] - ci.origin) @ ci.v))
                    for idx in (a, b, c)
                ]
                p = Polygon(pts2)
                if p.is_valid and p.area > 1e-6:
                    tris_j.append(p)
            if not tris_j:
                continue
            poly_j_in_i = unary_union(tris_j)
            inter = ci.poly.intersection(poly_j_in_i)
            if inter.area > area_tol_in2:
                # representative_point() stays strictly inside concave/disconnected overlaps
                rp = inter.representative_point()
                pt_in = ci.origin + float(rp.x) * ci.u + float(rp.y) * ci.v
                overlaps.append((i, j, float(inter.area), _pt_in_to_ft(pt_in)))
    return overlaps


def _pt_in_to_ft(pt: Sequence[float]) -> List[float]:
    return [float(pt[0] / 12.0), float(pt[1] / 12.0), float(pt[2] / 12.0)]


def extract_model_faces(
    path: Union[str, Path],
    *,
    strict: bool = False,
) -> Tuple[List[ExtractedFace], int, Dict[str, Any]]:
    """Extract POLYLINE polyfaces from a DXF/DWG model in raw DXF units (inches for EASE 5).

    Returns (faces, insunits_code, meta) where meta records 'three_d_face_count'
    and 'unmerged_other'. When strict=True, raises ValueError on any dropped
    polyface geometry or unmerged 3DFACE/MESH/INSERT/3DSOLID entities.
    """
    src = Path(path)
    tmp_ctx = None
    try:
        if src.suffix.lower() == ".dwg":
            dxf_path, tmp_ctx = convert_dwg_to_temp_dxf(src)
        else:
            dxf_path = src

        doc = ezdxf.readfile(str(dxf_path))
        units_code = int(doc.header.get("$INSUNITS", 0))
        msp = doc.modelspace()

        three_d_face_count = 0
        unmerged_other: Counter = Counter()
        faces: List[ExtractedFace] = []

        for ent in msp:
            dxftype = ent.dxftype()
            if dxftype == "3DFACE":
                three_d_face_count += 1
            elif dxftype == "POLYLINE" and ent.is_poly_face_mesh:
                ef = _extract_polyface(ent, strict=strict)
                if ef is not None:
                    ef.face_index = len(faces)
                    faces.append(ef)
            elif dxftype in ("MESH", "INSERT", "3DSOLID", "SURFACE", "BODY"):
                unmerged_other[dxftype] += 1

        if strict:
            if three_d_face_count > 0:
                raise ValueError(
                    f"Model contains {three_d_face_count} unmerged 3DFACE entities. "
                    "Convert to canonical EASE 5 polyfaces before multi-target export."
                )
            if unmerged_other:
                summary = ", ".join(f"{cnt} {et}" for et, cnt in sorted(unmerged_other.items()))
                raise ValueError(
                    f"Model contains unsupported non-polyface entities: {summary}."
                )
            if not faces:
                raise ValueError("No POLYLINE polyface surfaces found in modelspace.")

        meta = {
            "three_d_face_count": three_d_face_count,
            "unmerged_other": dict(unmerged_other),
        }
        return faces, units_code, meta
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


_EXPECT_CANONICAL_KEYS: Dict[str, str] = {
    "width": "width",
    "depth": "depth",
    "house_depth": "house_depth",
    "stage_depth": "stage_depth",
    "height": "height",
    "ceiling_max": "ceiling_max",
    "ceiling_min": "ceiling_min",
    "stage_height": "stage_height",
    "stage_top": "stage_height",
    "floor_min": "floor_min",
}


def _format_feet_inches(val_ft: float) -> str:
    sign = "-" if val_ft < 0 else ""
    total_in = int(round(abs(val_ft) * 12.0))
    ft, rem_in = divmod(total_in, 12)
    return f"{sign}{ft}'-{rem_in}\""


def _compute_measured_dims_ft(
    structural: Sequence[ExtractedFace],
    audience: Sequence[ExtractedFace],
    *,
    units_ok: bool,
) -> Dict[str, Optional[float]]:
    """Compute non-circular room dimensions in feet from structural faces only."""
    keys = (
        "width",
        "depth",
        "house_depth",
        "stage_depth",
        "floor_min",
        "stage_height",
        "ceiling_min",
        "ceiling_max",
        "height",
    )
    if not units_ok or not structural:
        return {k: None for k in keys}

    struct_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in structural]) / 12.0
    x_min, y_min, z_min = struct_pts.min(axis=0)
    x_max, y_max, z_max = struct_pts.max(axis=0)

    floor_faces = [f for f in structural if f.layer == "FLOOR"]
    floor_min: Optional[float] = None
    if floor_faces:
        f_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in floor_faces]) / 12.0
        floor_min = float(f_pts[:, 2].min())

    stage_faces = [f for f in structural if f.layer == "STAGE"]
    stage_depth: Optional[float] = None
    stage_height: Optional[float] = None
    if stage_faces:
        s_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in stage_faces]) / 12.0
        stage_depth = float(s_pts[:, 1].max() - s_pts[:, 1].min())
        base_z = floor_min if floor_min is not None else 0.0
        stage_height = float(s_pts[:, 2].max() - base_z)

    ceil_faces = [f for f in structural if f.layer == "CEILING"]
    ceiling_min: Optional[float] = None
    ceiling_max: Optional[float] = None
    if ceil_faces:
        c_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in ceil_faces]) / 12.0
        ceiling_min = float(c_pts[:, 2].min())
        ceiling_max = float(c_pts[:, 2].max())

    house_depth: Optional[float] = float(-y_min) if y_min < 0 else None
    if ceiling_max is not None:
        height = float(ceiling_max - (floor_min if floor_min is not None else 0.0))
    else:
        height = float(z_max - z_min)

    return {
        "width": float(x_max - x_min),
        "depth": float(y_max - y_min),
        "house_depth": house_depth,
        "stage_depth": stage_depth,
        "floor_min": floor_min,
        "stage_height": stage_height,
        "ceiling_min": ceiling_min,
        "ceiling_max": ceiling_max,
        "height": height,
    }


def _normalize_expected_dims(expected_dims: Dict[str, Any]) -> Dict[str, float]:
    """Validate expected dimension keys, aliases, and finite float values."""
    normalized: Dict[str, float] = {}
    seen_sources: Dict[str, str] = {}

    for raw_key, raw_val in expected_dims.items():
        key = str(raw_key).strip().lower()
        if key not in _EXPECT_CANONICAL_KEYS:
            allowed = ", ".join(sorted(_EXPECT_CANONICAL_KEYS))
            raise ValueError(f"Unknown expected dimension key '{raw_key}'. Allowed keys: {allowed}.")
        if isinstance(raw_val, bool):
            raise ValueError(f"Expected dimension '{raw_key}' must be a finite number, got {raw_val!r}.")
        try:
            val = float(raw_val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Expected dimension '{raw_key}' must be numeric, got {raw_val!r}.") from exc
        if not math.isfinite(val):
            raise ValueError(f"Expected dimension '{raw_key}' must be finite, got {raw_val!r}.")

        canon = _EXPECT_CANONICAL_KEYS[key]
        if canon in seen_sources and seen_sources[canon] != key:
            raise ValueError(
                f"Conflicting expected dimension aliases '{seen_sources[canon]}' and '{key}'."
            )
        seen_sources[canon] = key
        normalized[key] = val

    return normalized


def _parse_expect_spec(specs: Sequence[str]) -> Dict[str, float]:
    """Parse repeatable comma-separated 'key=val' CLI strings."""
    out: Dict[str, float] = {}
    for spec in specs:
        for part in spec.split(","):
            item = part.strip()
            if not item:
                continue
            if "=" not in item:
                raise ValueError(f"Invalid --expect entry '{item}' (expected key=value).")
            k, v = item.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if not k or not v:
                raise ValueError(f"Invalid --expect entry '{item}' (expected key=value).")
            try:
                fv = float(v)
            except ValueError as exc:
                raise ValueError(f"Non-numeric value for --expect '{k}={v}'.") from exc
            if not math.isfinite(fv):
                raise ValueError(f"Non-finite value for --expect '{k}={v}'.")
            out[k] = fv
    return _normalize_expected_dims(out)


def _evaluate_expected_dims(
    expected_dims: Dict[str, Any],
    measured: Dict[str, Optional[float]],
    *,
    units_ok: bool,
    tol_ft: float,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    if not math.isfinite(tol_ft) or tol_ft < 0.0:
        raise ValueError(f"--expect-tol must be a finite non-negative number, got {tol_ft!r}.")

    norm_expected = _normalize_expected_dims(expected_dims)
    checks: List[Dict[str, Any]] = []
    errors: List[str] = []

    for key, exp_val in norm_expected.items():
        if not units_ok:
            msg = "Cannot verify physical dimension while $INSUNITS != 1 (inches)."
            checks.append({
                "key": key,
                "passed": False,
                "expected_ft": exp_val,
                "actual_ft": None,
                "delta_ft": None,
                "tolerance_ft": tol_ft,
                "message": msg,
            })
            errors.append(f"Dimension check failed [{key}]: {msg}")
            continue

        lookup_key = _EXPECT_CANONICAL_KEYS[key]
        actual = measured.get(lookup_key)
        if actual is None:
            msg = f"Dimension '{key}' is unavailable (missing matching layer or datum)."
            checks.append({
                "key": key,
                "passed": False,
                "expected_ft": exp_val,
                "actual_ft": None,
                "delta_ft": None,
                "tolerance_ft": tol_ft,
                "message": msg,
            })
            errors.append(f"Dimension check failed [{key}]: {msg}")
            continue

        delta = actual - exp_val
        passed = abs(delta) <= tol_ft
        msg = (
            f"expected {exp_val:.2f} ft, got {actual:.2f} ft "
            f"(delta {delta:+.2f} ft, tol +/-{tol_ft:.2f} ft)"
        )
        checks.append({
            "key": key,
            "passed": passed,
            "expected_ft": exp_val,
            "actual_ft": actual,
            "delta_ft": delta,
            "tolerance_ft": tol_ft,
            "message": msg,
        })
        if not passed:
            errors.append(f"Dimension check failed [{key}]: {msg}")

    return checks, errors


def _architectural_sanity_warnings(
    structural: Sequence[ExtractedFace],
    audience: Sequence[ExtractedFace],
    measured: Dict[str, Optional[float]],
    *,
    units_ok: bool,
    outdoor: bool,
) -> List[str]:
    """Return contextual, non-fatal architectural sanity warnings (skipped if units invalid)."""
    if not units_ok or not structural:
        return []

    warns: List[str] = []
    width = measured.get("width")
    depth = measured.get("depth")
    ceil_max = measured.get("ceiling_max")
    stage_h = measured.get("stage_height")

    if not outdoor and ceil_max is not None:
        if ceil_max < 8.0:
            warns.append(
                f"Sanity: indoor ceiling max is {ceil_max:.1f} ft (< 8 ft) — verify drawing scale/units."
            )
        elif ceil_max > 200.0:
            warns.append(
                f"Sanity: indoor ceiling max is {ceil_max:.1f} ft (> 200 ft) — verify drawing scale/units."
            )

    max_span = 1500.0 if outdoor else 600.0
    for label, val in (("width", width), ("depth", depth)):
        if val is None:
            continue
        if val < 10.0:
            warns.append(
                f"Sanity: room {label} is {val:.1f} ft (< 10 ft) — verify drawing scale/units."
            )
        elif val > max_span:
            warns.append(
                f"Sanity: room {label} is {val:.1f} ft (> {max_span:.0f} ft) — verify drawing scale/units."
            )

    if not outdoor and width is not None and depth is not None:
        aspect = max(width, depth) / max(min(width, depth), 0.1)
        if aspect > 10.0:
            warns.append(
                f"Sanity: indoor footprint aspect ratio is {aspect:.1f}:1 (> 10:1) — verify axes/outline."
            )

    if not outdoor and stage_h is not None:
        if stage_h > 10.0:
            warns.append(
                f"Sanity: stage height is {stage_h:.1f} ft (> 10 ft) — verify stage top vs. floor datum."
            )
        elif stage_h < 0.25:
            warns.append(
                f"Sanity: stage height is {stage_h:.2f} ft (< 0.25 ft) — verify stage elevation."
            )

    if audience:
        struct_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in structural]) / 12.0
        s_zmin = float(struct_pts[:, 2].min())
        aud_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in audience]) / 12.0
        a_zmin = float(aud_pts[:, 2].min())
        a_zmax = float(aud_pts[:, 2].max())
        if a_zmin < s_zmin - 0.5:
            warns.append(
                f"Sanity: audience min Z ({a_zmin:.2f} ft) is below structural floor Z ({s_zmin:.2f} ft)."
            )
        if not outdoor and ceil_max is not None and a_zmax > ceil_max + 0.5:
            warns.append(
                f"Sanity: audience max Z ({a_zmax:.2f} ft) exceeds ceiling max Z ({ceil_max:.2f} ft)."
            )

    return warns


def check_model(
    path: Union[str, Path],
    *,
    outdoor: bool = False,
    preview_path: Optional[Union[str, Path]] = None,
    html_path: Optional[Union[str, Path]] = None,
    expected_dims: Optional[Dict[str, float]] = None,
    expect_tol_ft: float = 0.25,
    display_units: Optional[str] = None,
) -> QAReport:
    """Run all QA checks on a DXF or DWG room model and optionally render PNG + HTML views."""
    src = Path(path)
    tmp_ctx = None
    try:
        if src.suffix.lower() == ".dwg":
            dxf_path, tmp_ctx = convert_dwg_to_temp_dxf(src)
        else:
            dxf_path = src

        doc = ezdxf.readfile(str(dxf_path))
        msp = doc.modelspace()

        units_code = int(doc.header.get("$INSUNITS", 0))
        units_ok = units_code == 1

        three_d_face_count = 0
        unmerged_other = Counter()
        faces: List[ExtractedFace] = []
        errors: List[str] = []
        warnings: List[str] = []
        for ent in msp:
            dxftype = ent.dxftype()
            if dxftype == "3DFACE":
                three_d_face_count += 1
            elif dxftype == "POLYLINE" and ent.is_poly_face_mesh:
                try:
                    ef = _extract_polyface(ent, strict=True)
                except ValueError as exc:
                    handle = getattr(ent.dxf, "handle", "?")
                    layer_name = getattr(ent.dxf, "layer", "?")
                    errors.append(
                        f"Malformed POLYLINE polyface (handle={handle}, layer='{layer_name}'): {exc}"
                    )
                    continue
                if ef is not None:
                    ef.face_index = len(faces)
                    faces.append(ef)
            elif dxftype in ("MESH", "INSERT", "3DSOLID", "SURFACE", "BODY"):
                unmerged_other[dxftype] += 1

        structural = [f for f in faces if not f.is_audience]
        audience = [f for f in faces if f.is_audience]
        layer_counts = dict(sorted(Counter(f.layer for f in faces).items()))

        # Per-layer surface areas (ft^2) and XYZ bounding boxes (ft) when units are inches
        layer_areas_ft2: Dict[str, float] = {}
        layer_bboxes_ft: Dict[str, Dict[str, List[float]]] = {}
        if units_ok and faces:
            layer_groups: Dict[str, List[ExtractedFace]] = defaultdict(list)
            for f in faces:
                layer_groups[f.layer].append(f)
            for lyr in sorted(layer_groups):
                grp = layer_groups[lyr]
                area_in2 = 0.0
                pts_list = []
                for f in grp:
                    arr = np.asarray(f.vertices, dtype=float)
                    if arr.size:
                        pts_list.append(arr)
                    for i0, i1, i2 in f.triangles:
                        area_in2 += 0.5 * float(np.linalg.norm(np.cross(arr[i1] - arr[i0], arr[i2] - arr[i0])))
                layer_areas_ft2[lyr] = round(area_in2 / 144.0, 2)
                if pts_list:
                    stacked = np.vstack(pts_list) / 12.0
                    layer_bboxes_ft[lyr] = {
                        "x": [round(float(stacked[:, 0].min()), 3), round(float(stacked[:, 0].max()), 3)],
                        "y": [round(float(stacked[:, 1].min()), 3), round(float(stacked[:, 1].max()), 3)],
                        "z": [round(float(stacked[:, 2].min()), 3), round(float(stacked[:, 2].max()), 3)],
                    }

        if not units_ok:
            errors.append(f"$INSUNITS is {units_code} (expected 1 = inches).")
        if three_d_face_count > 0:
            errors.append(
                f"Found {three_d_face_count} 3DFACE entities. "
                "EASE models must use POLYLINE polyfaces (run 'venue-modeler merge' / merge_coplanar.py)."
            )
        if unmerged_other:
            summary = ", ".join(f"{cnt} {et}" for et, cnt in sorted(unmerged_other.items()))
            warnings.append(f"Modelspace contains unmerged non-polyface entities: {summary}.")
        if not structural:
            errors.append("No structural POLYLINE polyface surfaces found in modelspace.")

        all_pts = [pt for f in faces for pt in f.vertices]
        if all_pts:
            arr_all = np.asarray(all_pts, dtype=float) / 12.0
            bbox_ft = {
                "x": (float(arr_all[:, 0].min()), float(arr_all[:, 0].max())),
                "y": (float(arr_all[:, 1].min()), float(arr_all[:, 1].max())),
                "z": (float(arr_all[:, 2].min()), float(arr_all[:, 2].max())),
            }
            x_mid = 0.5 * (bbox_ft["x"][0] + bbox_ft["x"][1])
            x_span = bbox_ft["x"][1] - bbox_ft["x"][0]
            if x_span > 1.0 and abs(x_mid) > max(5.0, 0.25 * x_span):
                warnings.append(
                    f"Room X center is {x_mid:.1f} ft (expected near X = 0 centerline)."
                )
            if abs(bbox_ft["z"][0]) > 2.0:
                warnings.append(
                    f"Lowest Z is {bbox_ft['z'][0]:.1f} ft (expected main floor near Z = 0)."
                )
        else:
            bbox_ft = {"x": (0.0, 0.0), "y": (0.0, 0.0), "z": (0.0, 0.0)}

        defects = _empty_defects()

        for f in faces:
            if f.max_planarity_err_in > 0.05:
                defects["non_planar"].append(
                    {
                        "face_index": int(f.face_index),
                        "layer": f.layer,
                        "max_err_in": float(f.max_planarity_err_in),
                        "worst_vertex_ft": _pt_in_to_ft(f.worst_planarity_pt_in),
                    }
                )
        non_planar = len(defects["non_planar"])
        if non_planar > 0:
            errors.append(f"{non_planar} face(s) exceed 0.05 in planarity tolerance.")

        # Precompute 2D face caches once
        face_caches = [_build_face_cache(f) for f in structural]

        # Coplanar overlap detection between structural faces
        overlaps = _detect_coplanar_overlaps(structural, face_caches)
        for i, j, area_in2, pt_ft in overlaps:
            defects["overlaps"].append(
                {
                    "face_indices": [int(structural[i].face_index), int(structural[j].face_index)],
                    "layers": [structural[i].layer, structural[j].layer],
                    "area_ft2": float(area_in2 / 144.0),
                    "point_ft": pt_ft,
                }
            )
        if overlaps:
            errors.append(
                f"{len(overlaps)} coplanar overlapping structural face pair(s) found "
                "(use face_with_insets or prism skip_sides)."
            )

        # Edge connectivity & normal consistency via tolerance-based vertex clustering
        clusterer = _VertexClusterer(tol=0.05)
        edge_map: Dict[
            Tuple[int, int],
            List[Tuple[int, int, int, np.ndarray, np.ndarray]],
        ] = defaultdict(list)

        for f_idx, f in enumerate(structural):
            for i0, i1 in f.boundary_edges:
                p0 = np.asarray(f.vertices[i0], dtype=float)
                p1 = np.asarray(f.vertices[i1], dtype=float)
                va = clusterer.get_id(f.vertices[i0])
                vb = clusterer.get_id(f.vertices[i1])
                if va == vb:
                    continue
                key = (va, vb) if va < vb else (vb, va)
                edge_map[key].append((f_idx, va, vb, p0, p1))

        open_edges = 0
        resting_contact_edges = 0
        non_manifold_edges = 0
        flipped_edges = 0
        adj: Dict[int, set] = defaultdict(set)
        open_or_resting_faces: set = set()

        for key, uses in edge_map.items():
            if len(uses) == 1:
                f_idx, _, _, p0, p1 = uses[0]
                open_or_resting_faces.add(f_idx)
                rests = False
                for other_idx, fc in enumerate(face_caches):
                    if other_idx == f_idx or fc is None:
                        continue
                    if _edge_rests_on_face(p0, p1, structural[f_idx].normal, fc):
                        rests = True
                        break
                if rests:
                    resting_contact_edges += 1
                else:
                    open_edges += 1
                    if not outdoor:
                        defects["open_edges"].append(
                            {
                                "face_index": int(structural[f_idx].face_index),
                                "layer": structural[f_idx].layer,
                                "p0_ft": _pt_in_to_ft(p0),
                                "p1_ft": _pt_in_to_ft(p1),
                                "length_ft": float(np.linalg.norm(p1 - p0) / 12.0),
                            }
                        )
            elif len(uses) == 2:
                (f0, va0, vb0, p0, p1), (f1, va1, vb1, _, _) = uses
                adj[f0].add(f1)
                adj[f1].add(f0)
                if va0 == va1 and vb0 == vb1:
                    flipped_edges += 1
                    defects["flipped_edges"].append(
                        {
                            "face_indices": [int(structural[f0].face_index), int(structural[f1].face_index)],
                            "layers": [structural[f0].layer, structural[f1].layer],
                            "p0_ft": _pt_in_to_ft(p0),
                            "p1_ft": _pt_in_to_ft(p1),
                            "length_ft": float(np.linalg.norm(p1 - p0) / 12.0),
                        }
                    )
            else:
                non_manifold_edges += 1
                p0, p1 = uses[0][3], uses[0][4]
                defects["non_manifold_edges"].append(
                    {
                        "face_indices": [int(structural[u[0]].face_index) for u in uses],
                        "layers": [structural[u[0]].layer for u in uses],
                        "face_count": len(uses),
                        "p0_ft": _pt_in_to_ft(p0),
                        "p1_ft": _pt_in_to_ft(p1),
                        "length_ft": float(np.linalg.norm(p1 - p0) / 12.0),
                    }
                )

        if open_edges > 0 and not outdoor:
            errors.append(
                f"{open_edges} open (unmatched) edge(s) found. "
                "Indoor EASE models must be closed (use --outdoor for open-air venues)."
            )
        if non_manifold_edges > 0:
            if outdoor:
                warnings.append(
                    f"{non_manifold_edges} non-manifold edge(s) shared by 3 or more faces "
                    "(advisory in --outdoor mode; review press-box/parapet/scoreboard junctions)."
                )
            else:
                errors.append(
                    f"{non_manifold_edges} non-manifold edge(s) shared by 3 or more faces."
                )
        if flipped_edges > 0:
            errors.append(
                f"{flipped_edges} edge(s) have inconsistent (flipped) face normals."
            )

        # Enclosed volume (inward normals => -sum(v0 . (v1 x v2)) / 6)
        # Shift vertices relative to structural bbox center so approximate volume
        # remains translation-invariant even when interior resting objects exist.
        ref_in = np.zeros(3, dtype=float)
        if structural:
            all_struct_pts = np.vstack([np.asarray(f.vertices, dtype=float) for f in structural])
            ref_in = 0.5 * (all_struct_pts.min(axis=0) + all_struct_pts.max(axis=0))

        face_signed_vol_in3: List[float] = []
        for f in structural:
            arr = np.asarray(f.vertices, dtype=float) - ref_in
            fvol = 0.0
            for i0, i1, i2 in f.triangles:
                fvol += float(np.dot(arr[i0], np.cross(arr[i1], arr[i2]))) / 6.0
            face_signed_vol_in3.append(fvol)

        enclosed_vol_ft3 = -sum(face_signed_vol_in3) / (12.0 ** 3)
        inverted_shell = False

        if structural and not outdoor and flipped_edges == 0 and open_edges == 0 and non_manifold_edges == 0:
            visited: set = set()
            closed_comp_vols_ft3: List[float] = []
            for start in range(len(structural)):
                if start in visited:
                    continue
                stack = [start]
                comp: List[int] = []
                visited.add(start)
                has_open = False
                while stack:
                    cur = stack.pop()
                    comp.append(cur)
                    if cur in open_or_resting_faces:
                        has_open = True
                    for nxt in adj.get(cur, ()):
                        if nxt not in visited:
                            visited.add(nxt)
                            stack.append(nxt)
                if not has_open:
                    comp_vol_ft3 = -sum(face_signed_vol_in3[i] for i in comp) / (12.0 ** 3)
                    closed_comp_vols_ft3.append(comp_vol_ft3)

            if closed_comp_vols_ft3:
                shell_vol_ft3 = max(closed_comp_vols_ft3, key=abs)
            else:
                shell_vol_ft3 = enclosed_vol_ft3

            if shell_vol_ft3 < 0:
                inverted_shell = True
                errors.append(
                    "All shell normals point OUTWARD instead of INTO the room "
                    f"(signed volume {shell_vol_ft3:,.0f} ft^3)."
                )

        if outdoor:
            vol_out: Optional[float] = None
            vol_status = "na"
            vol_note = "N/A (outdoor open venue)"
        elif not structural:
            vol_out = None
            vol_status = "unreliable"
            vol_note = "UNRELIABLE — no structural faces"
        elif flipped_edges > 0 or inverted_shell:
            vol_out = abs(enclosed_vol_ft3)
            vol_status = "unreliable"
            vol_note = "UNRELIABLE — fix flipped/inverted face normals first"
        elif open_edges > 0 or non_manifold_edges > 0:
            vol_out = abs(enclosed_vol_ft3)
            vol_status = "unreliable"
            vol_note = "UNRELIABLE — model has open or non-manifold edges"
        elif overlaps:
            vol_out = abs(enclosed_vol_ft3)
            vol_status = "unreliable"
            vol_note = "UNRELIABLE — model has overlapping coplanar faces"
        elif not units_ok:
            vol_out = enclosed_vol_ft3
            vol_status = "unreliable"
            vol_note = "UNRELIABLE — $INSUNITS is not 1 (inches)"
        elif non_planar > 0:
            vol_out = enclosed_vol_ft3
            vol_status = "unreliable"
            vol_note = "UNRELIABLE — model has non-planar faces"
        elif resting_contact_edges > 0:
            vol_out = enclosed_vol_ft3
            vol_status = "approximate"
            vol_note = "approximate (interior objects rest on surfaces)"
        else:
            vol_out = enclosed_vol_ft3
            vol_status = "exact"
            vol_note = "exact (closed manifold)"

        # Compute non-circular structural dimensions, dimension assertions, and sanity warnings
        measured_dims = _compute_measured_dims_ft(structural, audience, units_ok=units_ok)
        dimension_checks: List[Dict[str, Any]] = []
        if expected_dims:
            dimension_checks, exp_errors = _evaluate_expected_dims(
                expected_dims,
                measured_dims,
                units_ok=units_ok,
                tol_ft=expect_tol_ft,
            )
            errors.extend(exp_errors)

        warnings.extend(
            _architectural_sanity_warnings(
                structural,
                audience,
                measured_dims,
                units_ok=units_ok,
                outdoor=outdoor,
            )
        )

        # Detect EASE 5 re-exports that collapse all surfaces onto one default layer
        if len(layer_counts) == 1:
            only_layer = next(iter(layer_counts.keys()))
            if " ".join(only_layer.upper().split()) == "DEFAULT 100% REFLECTIVE":
                warnings.append(
                    f"All faces are on '{only_layer}' (typical EASE 5 re-export with collapsed acoustic layers); "
                    "validate and export from the pre-EASE canonical DXF/DWG."
                )

        if preview_path is not None and faces:
            render_preview(faces, Path(preview_path), title=src.name, defects=defects)

        report = QAReport(
            path=str(src),
            units_code=units_code,
            units_ok=units_ok,
            face_count=len(faces),
            structural_face_count=len(structural),
            audience_face_count=len(audience),
            three_d_face_count=three_d_face_count,
            layer_counts=layer_counts,
            bbox_ft=bbox_ft,
            non_planar_faces=non_planar,
            overlapping_faces=len(overlaps),
            open_edges=open_edges,
            resting_contact_edges=resting_contact_edges,
            non_manifold_edges=non_manifold_edges,
            flipped_edges=flipped_edges,
            inverted_shell=inverted_shell,
            volume_ft3=vol_out,
            volume_note=vol_note,
            outdoor=outdoor,
            errors=errors,
            warnings=warnings,
            volume_status=vol_status,
            defects=defects,
            dimension_checks=dimension_checks,
            measured_dims_ft=measured_dims,
            layer_areas_ft2=layer_areas_ft2,
            layer_bboxes_ft=layer_bboxes_ft,
        )

        # Render HTML viewer AFTER final QAReport is built so badge & checks match
        if html_path is not None and faces:
            if __package__:
                from .setup_config import load_config
                from .viewer_html import render_html_viewer
            else:
                from setup_config import load_config
                from viewer_html import render_html_viewer

            eff_viewer_units = display_units or load_config(start_dir=src.parent)["units"]
            render_html_viewer(
                faces,
                report,
                Path(html_path),
                title=src.name,
                default_units=eff_viewer_units,
            )

        return report
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def diff_models(baseline: QAReport, current: QAReport) -> Dict[str, Any]:
    """Compare two QAReports (baseline revision vs. current revision)."""
    all_layers = sorted(set(baseline.layer_counts) | set(current.layer_counts))
    layer_count_deltas: Dict[str, Dict[str, int]] = {}
    added_layers: List[str] = []
    removed_layers: List[str] = []
    changed_count_layers: List[str] = []
    unchanged_count_layers: List[str] = []

    for lyr in all_layers:
        b_cnt = int(baseline.layer_counts.get(lyr, 0))
        c_cnt = int(current.layer_counts.get(lyr, 0))
        delta = c_cnt - b_cnt
        layer_count_deltas[lyr] = {"baseline": b_cnt, "current": c_cnt, "delta": delta}
        if b_cnt == 0 and c_cnt > 0:
            added_layers.append(lyr)
        elif b_cnt > 0 and c_cnt == 0:
            removed_layers.append(lyr)
        elif delta != 0:
            changed_count_layers.append(lyr)
        else:
            unchanged_count_layers.append(lyr)

    dims_valid = (
        baseline.units_ok
        and current.units_ok
        and baseline.face_count > 0
        and current.face_count > 0
    )
    bbox_deltas_ft: Optional[Dict[str, float]] = None
    if dims_valid:
        bbox_deltas_ft = {
            "x_min": round(float(current.bbox_ft["x"][0] - baseline.bbox_ft["x"][0]), 3),
            "x_max": round(float(current.bbox_ft["x"][1] - baseline.bbox_ft["x"][1]), 3),
            "y_min": round(float(current.bbox_ft["y"][0] - baseline.bbox_ft["y"][0]), 3),
            "y_max": round(float(current.bbox_ft["y"][1] - baseline.bbox_ft["y"][1]), 3),
            "z_min": round(float(current.bbox_ft["z"][0] - baseline.bbox_ft["z"][0]), 3),
            "z_max": round(float(current.bbox_ft["z"][1] - baseline.bbox_ft["z"][1]), 3),
        }

    vol_delta_ft3: Optional[float] = None
    vol_delta_pct: Optional[float] = None
    if (
        baseline.units_ok
        and current.units_ok
        and baseline.volume_status == "exact"
        and current.volume_status == "exact"
        and baseline.volume_ft3 is not None
        and current.volume_ft3 is not None
    ):
        vol_delta_ft3 = round(float(current.volume_ft3 - baseline.volume_ft3), 1)
        if abs(baseline.volume_ft3) > 1e-6:
            vol_delta_pct = round(float((current.volume_ft3 - baseline.volume_ft3) / baseline.volume_ft3 * 100.0), 2)
        vol_diff_note = "exact"
    elif not (baseline.units_ok and current.units_ok):
        vol_diff_note = "suppressed (invalid units on one or both models)"
    elif baseline.volume_status == "na" or current.volume_status == "na":
        vol_diff_note = "N/A (outdoor)"
    elif "unreliable" in (baseline.volume_status, current.volume_status):
        vol_diff_note = "suppressed (unreliable volume on one or both models)"
    else:
        vol_diff_note = "suppressed (approximate volume — interior objects rest on surfaces)"

    b_status = "PASS" if baseline.passed else "FAIL"
    c_status = "PASS" if current.passed else "FAIL"

    layer_area_deltas_ft2: Dict[str, Dict[str, Optional[float]]] = {}
    layer_bbox_deltas_ft: Dict[str, Dict[str, float]] = {}
    changed_layers_geometry: List[str] = []
    if dims_valid:
        for lyr in all_layers:
            b_area = baseline.layer_areas_ft2.get(lyr)
            c_area = current.layer_areas_ft2.get(lyr)
            if b_area is not None or c_area is not None:
                ba = float(b_area or 0.0)
                ca = float(c_area or 0.0)
                da = round(ca - ba, 2)
                dp = round((da / ba) * 100.0, 2) if ba > 1e-6 else None
                layer_area_deltas_ft2[lyr] = {
                    "baseline": round(ba, 2),
                    "current": round(ca, 2),
                    "delta": da,
                    "delta_pct": dp,
                }
                if abs(da) > 0.1 and lyr not in added_layers and lyr not in removed_layers:
                    changed_layers_geometry.append(lyr)
            b_bb = baseline.layer_bboxes_ft.get(lyr)
            c_bb = current.layer_bboxes_ft.get(lyr)
            if b_bb and c_bb:
                bb_d = {
                    "x_min": round(float(c_bb["x"][0] - b_bb["x"][0]), 3),
                    "x_max": round(float(c_bb["x"][1] - b_bb["x"][1]), 3),
                    "y_min": round(float(c_bb["y"][0] - b_bb["y"][0]), 3),
                    "y_max": round(float(c_bb["y"][1] - b_bb["y"][1]), 3),
                    "z_min": round(float(c_bb["z"][0] - b_bb["z"][0]), 3),
                    "z_max": round(float(c_bb["z"][1] - b_bb["z"][1]), 3),
                }
                layer_bbox_deltas_ft[lyr] = bb_d
                if (
                    any(abs(v) > 0.02 for v in bb_d.values())
                    and lyr not in added_layers
                    and lyr not in removed_layers
                    and lyr not in changed_layers_geometry
                ):
                    changed_layers_geometry.append(lyr)

    return {
        "baseline_path": baseline.path,
        "current_path": current.path,
        "status_transition": f"{b_status} -> {c_status}",
        "face_count_delta": int(current.face_count - baseline.face_count),
        "structural_face_count_delta": int(current.structural_face_count - baseline.structural_face_count),
        "audience_face_count_delta": int(current.audience_face_count - baseline.audience_face_count),
        "added_layers": added_layers,
        "removed_layers": removed_layers,
        "changed_count_layers": changed_count_layers,
        "unchanged_count_layers": unchanged_count_layers,
        "changed_geometry_layers": changed_layers_geometry,
        "layer_count_deltas": layer_count_deltas,
        "layer_area_deltas_ft2": layer_area_deltas_ft2,
        "layer_bbox_deltas_ft": layer_bbox_deltas_ft,
        "bbox_deltas_ft": bbox_deltas_ft,
        "volume_delta_ft3": vol_delta_ft3,
        "volume_delta_pct": vol_delta_pct,
        "volume_diff_note": vol_diff_note,
    }


def _plot_defect_edges(
    ax_plan,
    ax_front,
    ax_side,
    ax_3d,
    edges: Sequence[Dict[str, Any]],
    *,
    color: str,
    linestyle: str,
    marker: str,
    label: str,
    legend_handles: Dict[str, Any],
    zorder: int = 100,
) -> None:
    """Draw highlighted defect edges on all 4 views, marking point-collapsed projections."""
    if not edges:
        return
    import matplotlib.pyplot as plt

    legend_handles[label] = plt.Line2D(
        [0],
        [0],
        color=color,
        linewidth=2.4,
        linestyle=linestyle,
        marker=marker,
        markersize=4.5,
    )
    for e in edges:
        a = e["p0_ft"]
        b = e["p1_ft"]
        for ax, u0, u1, v0, v1 in (
            (ax_plan, a[0], b[0], a[1], b[1]),
            (ax_front, a[0], b[0], a[2], b[2]),
            (ax_side, a[1], b[1], a[2], b[2]),
        ):
            if math.hypot(u1 - u0, v1 - v0) < 1e-3:
                ax.plot([u0], [v0], color=color, marker=marker, markersize=5.5, linestyle="None", zorder=zorder)
            else:
                ax.plot(
                    [u0, u1],
                    [v0, v1],
                    color=color,
                    linewidth=2.4,
                    linestyle=linestyle,
                    marker=marker,
                    markersize=3.5,
                    zorder=zorder,
                )
        ax_3d.plot(
            [a[0], b[0]],
            [a[1], b[1]],
            [a[2], b[2]],
            color=color,
            linewidth=2.2,
            linestyle=linestyle,
            zorder=zorder,
        )


def _paths_same(a: Path, b: Path) -> bool:
    """Return True if two paths refer to the same file on disk or resolve identically."""
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def _poly_to_mpl_path(poly: Polygon):
    from matplotlib.path import Path as MplPath

    def _ring_path(coords):
        pts = list(coords)
        if len(pts) < 4:
            return None
        codes = [MplPath.MOVETO] + [MplPath.LINETO] * (len(pts) - 2) + [MplPath.CLOSEPOLY]
        return MplPath(pts, codes)

    parts = []
    ext = _ring_path(poly.exterior.coords)
    if ext is not None:
        parts.append(ext)
    for interior in poly.interiors:
        hole = _ring_path(interior.coords)
        if hole is not None:
            parts.append(hole)
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return MplPath.make_compound_path(*parts)


def render_preview(
    faces: Sequence[ExtractedFace],
    out_path: Path,
    title: str = "",
    *,
    defects: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Path:
    """Render a 4-view PNG preview (Plan, Front Elevation, Side Section, 3D Isometric)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    from mpl_toolkits.mplot3d.art3d import Line3DCollection, Poly3DCollection

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig = plt.figure(figsize=(14, 10), dpi=140)
    fig.suptitle(f"EASE Room Model Preview — {title}", fontsize=13, fontweight="bold")

    ax_plan = fig.add_subplot(2, 2, 1)
    ax_front = fig.add_subplot(2, 2, 2)
    ax_side = fig.add_subplot(2, 2, 3)
    ax_3d = fig.add_subplot(2, 2, 4, projection="3d")

    legend_handles: Dict[str, Any] = {}

    for f in faces:
        pts_ft = np.asarray(f.vertices, dtype=float) / 12.0
        col = layer_color(f.layer)
        alpha = 0.55 if f.is_audience else (0.28 if f.layer == "CEILING" else 0.45)

        if f.layer not in legend_handles:
            legend_handles[f.layer] = plt.Rectangle((0, 0), 1, 1, facecolor=col, edgecolor="#333333", alpha=0.75)

        tris_3d = []
        plan_tris = []
        for i0, i1, i2 in f.triangles:
            tri = [pts_ft[i0], pts_ft[i1], pts_ft[i2]]
            tris_3d.append(tri)
            if f.layer in ("FLOOR", "STAGE", "BALCONY") or f.is_audience:
                p2 = [(float(p[0]), float(p[1])) for p in tri]
                plan_tris.append(p2)

        if plan_tris:
            fill_alpha = 0.35 if not f.is_audience else 0.55
            drew_dissolved = False
            try:
                polys_2d = []
                for p2 in plan_tris:
                    pg = Polygon(p2)
                    if pg.is_valid and pg.area > 1e-8:
                        polys_2d.append(pg)
                if polys_2d:
                    dissolved = unary_union(polys_2d)
                    if isinstance(dissolved, Polygon):
                        geoms = [dissolved]
                    elif hasattr(dissolved, "geoms"):
                        geoms = [g for g in dissolved.geoms if isinstance(g, Polygon) and g.area > 1e-8]
                    else:
                        geoms = []
                    for pg in geoms:
                        mp = _poly_to_mpl_path(pg)
                        if mp is not None:
                            ax_plan.add_patch(
                                PathPatch(mp, facecolor=col, edgecolor="none", alpha=fill_alpha, linewidth=0)
                            )
                            drew_dissolved = True
            except Exception:
                drew_dissolved = False
            if not drew_dissolved:
                for p2 in plan_tris:
                    ax_plan.fill(
                        [p[0] for p in p2],
                        [p[1] for p in p2],
                        color=col,
                        alpha=fill_alpha,
                        edgecolor="none",
                        linewidth=0,
                        antialiased=False,
                    )

        boundary_segs_3d = []
        for i0, i1 in f.boundary_edges:
            a, b = pts_ft[i0], pts_ft[i1]
            lw = 1.2 if not f.is_audience else 1.5
            ax_plan.plot([a[0], b[0]], [a[1], b[1]], color=col, linewidth=lw)
            ax_front.plot([a[0], b[0]], [a[2], b[2]], color=col, linewidth=lw)
            ax_side.plot([a[1], b[1]], [a[2], b[2]], color=col, linewidth=lw)
            if float(np.linalg.norm(b - a)) > 1e-6:
                boundary_segs_3d.append([a, b])

        poly3d = Poly3DCollection(tris_3d, facecolors=col, edgecolors="none", linewidths=0.0, alpha=alpha)
        ax_3d.add_collection3d(poly3d)
        if boundary_segs_3d:
            edge_col = "#991b1b" if f.is_audience else "#1e293b"
            ax_3d.add_collection3d(
                Line3DCollection(boundary_segs_3d, colors=edge_col, linewidths=0.75, alpha=0.85)
            )

    if defects:
        overlay_zorder = len(faces) + 100
        _plot_defect_edges(
            ax_plan,
            ax_front,
            ax_side,
            ax_3d,
            defects.get("open_edges", []),
            color="#FF1E00",
            linestyle="--",
            marker="o",
            label="DEFECT: OPEN EDGE",
            legend_handles=legend_handles,
            zorder=overlay_zorder,
        )
        _plot_defect_edges(
            ax_plan,
            ax_front,
            ax_side,
            ax_3d,
            list(defects.get("flipped_edges", [])) + list(defects.get("non_manifold_edges", [])),
            color="#111111",
            linestyle=":",
            marker="x",
            label="DEFECT: FLIPPED / NON-MANIFOLD",
            legend_handles=legend_handles,
            zorder=overlay_zorder + 1,
        )

    for ax, ttl, xl, yl in (
        (ax_plan, "Plan (Top: X vs Y, Stage +Y)", "X (ft)", "Y (ft)"),
        (ax_front, "Front Elevation (X vs Z)", "X (ft)", "Z (ft)"),
        (ax_side, "Side Section (Y vs Z)", "Y (ft)", "Z (ft)"),
    ):
        ax.set_title(ttl, fontsize=10)
        ax.set_xlabel(xl, fontsize=9)
        ax.set_ylabel(yl, fontsize=9)
        ax.set_aspect("equal", adjustable="datalim")
        ax.grid(True, linestyle="--", alpha=0.35)
        ax.axhline(0, color="#666666", linewidth=0.6, alpha=0.5)
        ax.axvline(0, color="#666666", linewidth=0.6, alpha=0.5)

    all_ft = np.vstack([np.asarray(f.vertices, dtype=float) / 12.0 for f in faces])
    mins = all_ft.min(axis=0)
    maxs = all_ft.max(axis=0)
    centers = 0.5 * (mins + maxs)
    half = max(float(np.max(maxs - mins)) * 0.55, 1.0)
    ax_3d.set_xlim(centers[0] - half, centers[0] + half)
    ax_3d.set_ylim(centers[1] - half, centers[1] + half)
    ax_3d.set_zlim(max(mins[2] - 1.0, centers[2] - half), centers[2] + half)
    ax_3d.set_title("3D Isometric", fontsize=10)
    ax_3d.set_xlabel("X (ft)", fontsize=8)
    ax_3d.set_ylabel("Y (ft)", fontsize=8)
    ax_3d.set_zlabel("Z (ft)", fontsize=8)
    ax_3d.view_init(elev=24, azim=-55)

    if legend_handles:
        fig.legend(
            legend_handles.values(),
            legend_handles.keys(),
            loc="lower center",
            ncol=min(len(legend_handles), 6),
            fontsize=8,
            frameon=True,
        )

    fig.tight_layout(rect=[0, 0.05, 1, 0.95])
    fig.savefig(str(out_path))
    plt.close(fig)
    return out_path


def _fmt_pt(pt: Sequence[float]) -> str:
    return f"({pt[0]:.2f}, {pt[1]:.2f}, {pt[2]:.2f})"


def _print_defects(defects: Dict[str, List[Dict[str, Any]]], max_items: int = 10) -> None:
    specs = (
        (
            "non_planar",
            "Non-planar faces",
            lambda d: f"face #{d['face_index']} [{d['layer']}] err={d['max_err_in']:.3f} in at {_fmt_pt(d['worst_vertex_ft'])} ft",
        ),
        (
            "overlaps",
            "Coplanar overlaps",
            lambda d: f"faces #{d['face_indices'][0]}/#{d['face_indices'][1]} [{'/'.join(d['layers'])}] {d['area_ft2']:.2f} ft^2 at {_fmt_pt(d['point_ft'])} ft",
        ),
        (
            "open_edges",
            "Open edges",
            lambda d: f"[{d['layer']}] {_fmt_pt(d['p0_ft'])} -> {_fmt_pt(d['p1_ft'])} ft (len {d['length_ft']:.2f} ft)",
        ),
        (
            "flipped_edges",
            "Flipped edges",
            lambda d: f"[{'/'.join(d['layers'])}] {_fmt_pt(d['p0_ft'])} -> {_fmt_pt(d['p1_ft'])} ft (len {d['length_ft']:.2f} ft)",
        ),
        (
            "non_manifold_edges",
            "Non-manifold edges",
            lambda d: f"[{'/'.join(d['layers'])}] ({d['face_count']} faces) {_fmt_pt(d['p0_ft'])} -> {_fmt_pt(d['p1_ft'])} ft",
        ),
    )

    sections: List[Tuple[str, List[str]]] = []
    for key, title, fmt in specs:
        items = defects.get(key) or []
        if not items:
            continue
        lines = [fmt(item) for item in items[:max_items]]
        if len(items) > max_items:
            lines.append(f"... and {len(items) - max_items} more (use --json for full list)")
        sections.append((title, lines))

    if not sections:
        return

    print("Defect locations (ft):")
    for title, lines in sections:
        print(f"  {title}:")
        for ln in lines:
            print(f"    - {ln}")


def _print_diff(diff: Dict[str, Any]) -> None:
    print("=== Revision Diff ===")
    print(f"Baseline:   {diff['baseline_path']}")
    print(f"QA status:  {diff['status_transition']}")
    print(
        f"Faces:      {diff['face_count_delta']:+d} total "
        f"({diff['structural_face_count_delta']:+d} structural, {diff['audience_face_count_delta']:+d} audience)"
    )
    if diff["bbox_deltas_ft"] is not None:
        bd = diff["bbox_deltas_ft"]
        print(
            f"Extents delta: X [{bd['x_min']:+.2f}, {bd['x_max']:+.2f}] ft | "
            f"Y [{bd['y_min']:+.2f}, {bd['y_max']:+.2f}] ft | "
            f"Z [{bd['z_min']:+.2f}, {bd['z_max']:+.2f}] ft"
        )
    else:
        print("Extents delta: suppressed (empty model or invalid units)")
    if diff["volume_delta_ft3"] is not None:
        pct = f" ({diff['volume_delta_pct']:+.2f}%)" if diff["volume_delta_pct"] is not None else ""
        print(f"Volume delta:  {diff['volume_delta_ft3']:+,.1f} ft^3{pct}")
    else:
        print(f"Volume delta:  {diff['volume_diff_note']}")
    area_deltas = diff.get("layer_area_deltas_ft2") or {}
    bbox_deltas = diff.get("layer_bbox_deltas_ft") or {}
    geom_changed = set(diff.get("changed_geometry_layers") or [])
    print("Layer breakdown:")
    for lyr, info in diff["layer_count_deltas"].items():
        tag = ""
        if lyr in diff["added_layers"]:
            tag = " [ADDED]"
        elif lyr in diff["removed_layers"]:
            tag = " [REMOVED]"
        elif lyr in geom_changed and info["delta"] == 0:
            tag = " [GEOMETRY CHANGED]"
        elif info["delta"] == 0:
            tag = " [unchanged]"
        extra = ""
        a_info = area_deltas.get(lyr)
        if a_info is not None:
            pct = f" ({a_info['delta_pct']:+.2f}%)" if a_info.get("delta_pct") is not None else ""
            extra = f" | area {a_info['baseline']:.1f} -> {a_info['current']:.1f} ft^2{pct}"
        print(f"  - {lyr}: {info['baseline']} -> {info['current']} ({info['delta']:+d}){extra}{tag}")
        bb = bbox_deltas.get(lyr)
        if bb and any(abs(v) > 0.02 for v in bb.values()):
            print(
                f"      bbox delta: X [{bb['x_min']:+.2f}, {bb['x_max']:+.2f}] "
                f"Y [{bb['y_min']:+.2f}, {bb['y_max']:+.2f}] "
                f"Z [{bb['z_min']:+.2f}, {bb['z_max']:+.2f}] ft"
            )


def _print_sanity_receipt(report: QAReport) -> None:
    m = report.measured_dims_ft or {}
    print("=== Sanity Receipt ===")
    w = m.get("width")
    d = m.get("depth")
    if w is not None and d is not None:
        fp = f"{w:.1f} x {d:.1f} ft ({_format_feet_inches(w)} x {_format_feet_inches(d)})"
        parts = []
        if m.get("house_depth") is not None:
            parts.append(f"house {m['house_depth']:.1f} ft")
        if m.get("stage_depth") is not None:
            parts.append(f"stage {m['stage_depth']:.1f} ft")
        if parts:
            fp += " [" + ", ".join(parts) + "]"
        print(f"Footprint:  {fp}")
    else:
        print("Footprint:  n/a")

    h_parts = []
    if m.get("floor_min") is not None:
        h_parts.append(f"floor {m['floor_min']:.2f} ft")
    if m.get("stage_height") is not None:
        h_parts.append(f"stage {m['stage_height']:.2f} ft")
    if m.get("ceiling_min") is not None and m.get("ceiling_max") is not None:
        if abs(m["ceiling_max"] - m["ceiling_min"]) < 0.05:
            h_parts.append(f"ceiling {m['ceiling_max']:.2f} ft")
        else:
            h_parts.append(f"ceiling {m['ceiling_min']:.2f}-{m['ceiling_max']:.2f} ft")
    elif m.get("height") is not None:
        h_parts.append(f"height {m['height']:.2f} ft")
    print(f"Heights:    {', '.join(h_parts) if h_parts else 'n/a'}")

    if report.volume_ft3 is not None:
        print(f"Volume:     {report.volume_ft3:,.1f} ft^3 ({report.volume_note})")
    else:
        print(f"Volume:     {report.volume_note}")

    if report.dimension_checks:
        n_ok = sum(1 for c in report.dimension_checks if c["passed"])
        n_fail = len(report.dimension_checks) - n_ok
        summary = f"{n_ok}/{len(report.dimension_checks)} PASSED" if n_fail == 0 else f"{n_fail} FAILED ({n_ok}/{len(report.dimension_checks)} passed)"
        print(f"Dim checks: {summary}")
        for c in report.dimension_checks:
            tag = "OK" if c["passed"] else "FAIL"
            print(f"  [{tag}] {c['key']}: {c['message']}")


def _print_report(report: QAReport) -> None:
    status = "PASS" if report.passed else "FAIL"
    print(f"=== EASE Model QA: {status} ===")
    print(f"File:       {report.path}")
    print(f"Units:      $INSUNITS={report.units_code} ({'OK: inches' if report.units_ok else 'ERROR'})")
    print(
        f"Faces:      {report.face_count} total "
        f"({report.structural_face_count} structural, {report.audience_face_count} audience)"
    )
    print(f"3DFACEs:    {report.three_d_face_count}")
    if report.face_count > 0:
        print(
            f"Extents:    X [{report.bbox_ft['x'][0]:.2f}, {report.bbox_ft['x'][1]:.2f}] ft | "
            f"Y [{report.bbox_ft['y'][0]:.2f}, {report.bbox_ft['y'][1]:.2f}] ft | "
            f"Z [{report.bbox_ft['z'][0]:.2f}, {report.bbox_ft['z'][1]:.2f}] ft"
        )
    else:
        print("Extents:    N/A (no polyface surfaces)")
    print(f"Non-planar: {report.non_planar_faces} | Overlaps: {report.overlapping_faces}")
    print(
        f"Edges:      {report.open_edges} open, "
        f"{report.resting_contact_edges} resting-on-surface, "
        f"{report.non_manifold_edges} non-manifold, "
        f"{report.flipped_edges} flipped"
    )
    if report.volume_ft3 is not None:
        print(f"Volume:     {report.volume_ft3:,.1f} ft^3 ({report.volume_note})")
    else:
        print(f"Volume:     {report.volume_note}")
    print("Layers:")
    for layer, count in report.layer_counts.items():
        print(f"  - {layer}: {count}")
    if report.warnings:
        print("Warnings:")
        for w in report.warnings:
            print(f"  [WARN] {w}")
    if report.errors:
        print("Errors:")
        for e in report.errors:
            print(f"  [ERROR] {e}")
    _print_defects(report.defects)
    _print_sanity_receipt(report)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate an EASE 5 room model (DXF/DWG) and render 4-view PNG + interactive HTML previews.")
    parser.add_argument("model", help="Path to .dxf or .dwg room model")
    parser.add_argument("--preview", help="Output path for 4-view preview PNG (default: <model>_preview.png unless --json)")
    parser.add_argument("--no-preview", action="store_true", help="Skip rendering default preview PNG and HTML viewer (explicit --html still writes HTML)")
    parser.add_argument("--html", metavar="PATH", default=None, help="Output path for interactive 3D HTML viewer (default: <model>_viewer.html unless --json/--no-preview/--no-html)")
    parser.add_argument("--no-html", action="store_true", help="Skip rendering the interactive HTML viewer")
    parser.add_argument("--outdoor", action="store_true", help="Allow open shell (for outdoor venues/stadiums)")
    parser.add_argument("--diff", metavar="BASELINE", help="Compare against a baseline .dxf or .dwg revision")
    parser.add_argument("--expect", action="append", default=[], metavar="KEY=VAL[,...]", help="Expected control dimensions in feet (e.g. width=50,depth=78,stage_height=3)")
    parser.add_argument("--expect-file", metavar="JSON", help="Path to JSON file mapping expected dimension keys to values in feet")
    parser.add_argument("--expect-tol", type=float, default=0.25, metavar="FT", help="Tolerance in feet for --expect checks (default: 0.25)")
    parser.add_argument("--units", choices=["ft", "m"], default=None, help="Override HTML viewer default display units (default: user config or ft)")
    parser.add_argument("--json", action="store_true", help="Print QA report as JSON")
    args = parser.parse_args(argv)

    model_path = Path(args.model)
    if not model_path.is_file():
        parser.error(f"Model file not found: {model_path}")
    baseline_path: Optional[Path] = None
    if args.diff:
        baseline_path = Path(args.diff)
        if not baseline_path.is_file():
            parser.error(f"--diff baseline file not found: {baseline_path}")

    if args.html is not None and not args.html.strip():
        parser.error("--html requires a non-empty file path.")

    if not math.isfinite(args.expect_tol) or args.expect_tol < 0.0:
        parser.error(f"--expect-tol must be a finite non-negative number (got {args.expect_tol!r}).")

    expected_dims: Dict[str, float] = {}
    try:
        if args.expect_file:
            ef = Path(args.expect_file)
            if not ef.is_file():
                parser.error(f"--expect-file not found: {ef}")
            loaded = json.loads(ef.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                parser.error("--expect-file must contain a JSON object mapping dimension keys to numbers.")
            expected_dims.update(_normalize_expected_dims(loaded))
        if args.expect:
            cli_dims = _normalize_expected_dims(_parse_expect_spec(args.expect))
            for k, v in cli_dims.items():
                canon = _EXPECT_CANONICAL_KEYS[k]
                for existing_k in list(expected_dims.keys()):
                    existing_canon = _EXPECT_CANONICAL_KEYS[existing_k]
                    if existing_canon == canon:
                        del expected_dims[existing_k]
                expected_dims[k] = v
    except (ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))

    # Flag precedence matrix:
    # Default: PNG=Yes, HTML=Yes
    # --no-preview: PNG=No, HTML=No (unless explicit --html PATH)
    # --no-html: PNG=Yes, HTML=No
    # --json: PNG=No, HTML=No (unless explicit --preview / --html)
    if args.no_preview:
        preview = None
        html_out = None if args.no_html or args.html is None else Path(args.html)
    else:
        if args.preview:
            preview = Path(args.preview)
        elif args.json:
            preview = None
        else:
            preview = model_path.with_name(model_path.stem + "_preview.png")

        if args.no_html:
            html_out = None
        elif args.html is not None:
            html_out = Path(args.html) if args.html else model_path.with_name(model_path.stem + "_viewer.html")
        elif args.json:
            html_out = None
        else:
            html_out = model_path.with_name(model_path.stem + "_viewer.html")

    # Guard against overwriting input/baseline models or colliding preview/HTML outputs
    inputs: List[Tuple[str, Path]] = [("input model", model_path)]
    if baseline_path is not None:
        inputs.append(("baseline model", baseline_path))
    outputs: List[Tuple[str, Path]] = []
    if preview is not None:
        outputs.append(("--preview", preview))
    if html_out is not None:
        outputs.append(("--html", html_out))
    for out_lbl, out_p in outputs:
        for in_lbl, in_p in inputs:
            if _paths_same(out_p, in_p):
                print(
                    f"ERROR: Refusing to overwrite {in_lbl} '{in_p}' with {out_lbl} output '{out_p}'.",
                    file=sys.stderr,
                )
                return 1
    if preview is not None and html_out is not None and _paths_same(preview, html_out):
        print(
            f"ERROR: --preview and --html cannot write to the same path '{preview}'.",
            file=sys.stderr,
        )
        return 1

    try:
        report = check_model(
            model_path,
            outdoor=args.outdoor,
            preview_path=preview,
            html_path=html_out,
            expected_dims=expected_dims or None,
            expect_tol_ft=args.expect_tol,
            display_units=args.units,
        )
        diff_result: Optional[Dict[str, Any]] = None
        if baseline_path is not None:
            # Expectations apply to the current revision only, never baseline
            baseline_report = check_model(baseline_path, outdoor=args.outdoor, preview_path=None, html_path=None)
            diff_result = diff_models(baseline_report, report)
    except (OSError, ValueError, RuntimeError, ezdxf.DXFError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload: Dict[str, Any] = {
            "passed": report.passed,
            "path": report.path,
            "units_code": report.units_code,
            "units_ok": report.units_ok,
            "face_count": report.face_count,
            "structural_face_count": report.structural_face_count,
            "audience_face_count": report.audience_face_count,
            "three_d_face_count": report.three_d_face_count,
            "layer_counts": report.layer_counts,
            "bbox_ft": report.bbox_ft if report.face_count > 0 else None,
            "non_planar_faces": report.non_planar_faces,
            "overlapping_faces": report.overlapping_faces,
            "open_edges": report.open_edges,
            "resting_contact_edges": report.resting_contact_edges,
            "non_manifold_edges": report.non_manifold_edges,
            "flipped_edges": report.flipped_edges,
            "inverted_shell": report.inverted_shell,
            "volume_ft3": report.volume_ft3,
            "volume_status": report.volume_status,
            "volume_note": report.volume_note,
            "errors": report.errors,
            "warnings": report.warnings,
            "defects": report.defects,
            "measured_dims_ft": report.measured_dims_ft,
            "dimension_checks": report.dimension_checks,
        }
        if diff_result is not None:
            payload["diff"] = diff_result
        print(json.dumps(payload, indent=2))
    else:
        _print_report(report)
        if diff_result is not None:
            _print_diff(diff_result)
        if preview is not None and report.face_count > 0 and preview.is_file():
            print(f"Preview:    {preview}")
        if html_out is not None and report.face_count > 0 and html_out.is_file():
            print(f"HTML view:  {html_out}")

    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
