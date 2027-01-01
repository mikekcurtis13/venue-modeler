"""Lossless coordinate transform for canonical EASE 5 room models (DXF/DWG) and .xld speakers.

Transforms POLYLINE polyface meshes (and optional 3DFACE entities) in place
without re-triangulating or re-merging faces, preserving exact face topology,
layers, hidden internal edges, and R2018 inches output ($INSUNITS = 1).

Capabilities:
  - Shift origin via explicit `--origin x,y,z`, `--translate dx,dy,dz`, or
    semantic `--origin-preset {center-floor, downstage-center, min-z}`
  - Rotate around Z (`--rotate-z <deg>`, CCW)
  - Mirror / flip axes (`--mirror-x`, `--mirror-y`, `--swap-xy`) with automatic
    vertex winding reversal on odd reflections so inward normals stay valid
  - Explicit normal inversion (`--flip-normals`) and unit conversion (`--in-units`)
  - Optional lockstep `.xld` loudspeaker synchronization (`--xld` / `--xld-out`)
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import ezdxf
import numpy as np

if __package__:
    from .ease_cad import (
        ODANotFoundError,
        UNIT_TO_INCHES,
        convert_dwg_to_temp_dxf,
        convert_dxf_to_dwg,
    )
    from .xld import (
        Speaker,
        _wrap_angle_180,
        aim_point_to_angles,
        angles_to_direction,
        read_xld,
        write_xld,
    )
else:
    from ease_cad import (
        ODANotFoundError,
        UNIT_TO_INCHES,
        convert_dwg_to_temp_dxf,
        convert_dxf_to_dwg,
    )
    from xld import (
        Speaker,
        _wrap_angle_180,
        aim_point_to_angles,
        angles_to_direction,
        read_xld,
        write_xld,
    )

INSUNITS_TO_UNIT: Dict[int, str] = {
    1: "in",
    2: "ft",
    4: "mm",
    5: "cm",
    6: "m",
    21: "ft",  # US Survey Feet
}

INCHES_TO_METERS = 0.0254
METERS_TO_INCHES = 1.0 / INCHES_TO_METERS


def _build_linear_matrix(
    *,
    mirror_x: bool = False,
    mirror_y: bool = False,
    swap_xy: bool = False,
    rotate_z_deg: float = 0.0,
) -> Tuple[np.ndarray, float]:
    """Build 3x3 orthogonal matrix M = Rz @ (swap_xy) @ (mirror_y) @ (mirror_x) and its determinant."""
    if not math.isfinite(rotate_z_deg):
        raise ValueError(f"--rotate-z must be finite (got {rotate_z_deg!r}).")
    mat = np.eye(3, dtype=float)
    if mirror_x:
        mat = np.diag([-1.0, 1.0, 1.0]) @ mat
    if mirror_y:
        mat = np.diag([1.0, -1.0, 1.0]) @ mat
    if swap_xy:
        swap = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]], dtype=float)
        mat = swap @ mat
    if abs(rotate_z_deg) > 1e-12:
        rad = math.radians(rotate_z_deg)
        c, s = math.cos(rad), math.sin(rad)
        rz = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)
        mat = rz @ mat
    det = float(np.linalg.det(mat))
    return mat, det


def _reverse_face_record(raw_indices: Sequence[int]) -> List[int]:
    """Reverse a DXF polyface face record's winding while preserving hidden-edge signs.

    In DXF polyface face records, a negative 1-based vertex index `-k` marks the
    edge starting at that slot (slot j -> slot (j+1) % m) as invisible.
    Repeated vertices (trailing, leading, or wraparound) represent degenerate
    zero-length edges and are removed while preserving visibility of each real edge.
    """
    active = [int(i) for i in raw_indices if int(i) != 0]
    if len(active) < 3:
        return active

    # Drop degenerate zero-length edges (e.g. [1,2,3,-3], [1,2,-3,3], [1,2,3,1], [1,1,2,3])
    # while preserving the visibility flag of each non-degenerate edge.
    clean: List[Tuple[int, bool]] = []
    n_act = len(active)
    for j in range(n_act):
        v_cur = active[j]
        v_nxt = active[(j + 1) % n_act]
        if abs(v_cur) == abs(v_nxt):
            continue
        clean.append((abs(v_cur), v_cur > 0))

    m = len(clean)
    if m < 3:
        return [v if vis else -v for v, vis in clean]

    verts = [v for v, _ in clean]
    edge_vis = [vis for _, vis in clean]
    out: List[int] = []
    for i in range(m):
        v_id = verts[m - 1 - i]
        # Reversed edge connects verts[m-1-i] -> verts[(m-2-i) % m],
        # which is the reverse of original edge starting at (m-2-i) % m.
        vis = edge_vis[(m - 2 - i) % m]
        out.append(v_id if vis else -v_id)
    return out


def _collect_vertices_by_layer_in(
    doc: ezdxf.document.Drawing,
    scale_to_in: float,
) -> Tuple[List[np.ndarray], Dict[str, List[np.ndarray]]]:
    """Collect all POLYLINE polyface and 3DFACE vertex coordinates in inches grouped by layer."""
    all_pts: List[np.ndarray] = []
    by_layer: Dict[str, List[np.ndarray]] = {}

    for ent in doc.modelspace():
        t = ent.dxftype()
        layer = (ent.dxf.layer or "").strip().upper()
        pts: List[np.ndarray] = []
        if t == "POLYLINE" and ent.is_poly_face_mesh:
            for v in ent.vertices:
                if v.is_face_record:
                    continue
                if v.is_poly_face_mesh_vertex:
                    loc = v.dxf.location
                    pts.append(np.array([loc.x, loc.y, loc.z], dtype=float) * scale_to_in)
        elif t == "3DFACE":
            for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
                p = getattr(ent.dxf, attr)
                pts.append(np.array([p.x, p.y, p.z], dtype=float) * scale_to_in)
        if pts:
            all_pts.extend(pts)
            by_layer.setdefault(layer, []).extend(pts)
    return all_pts, by_layer


def _compute_preset_origin_in(
    preset: str,
    all_pts: List[np.ndarray],
    by_layer: Dict[str, List[np.ndarray]],
) -> np.ndarray:
    """Compute new origin point (in inches) for a semantic preset."""
    if not all_pts:
        raise ValueError("Input model contains no POLYLINE polyface or 3DFACE geometry.")
    arr_all = np.vstack(all_pts)
    cx = 0.5 * float(arr_all[:, 0].min() + arr_all[:, 0].max())
    cy = 0.5 * float(arr_all[:, 1].min() + arr_all[:, 1].max())
    global_min_z = float(arr_all[:, 2].min())

    floor_pts = [p for lyr, pts in by_layer.items() if lyr == "FLOOR" or lyr.startswith("FLOOR ") for p in pts]
    arr_floor = np.vstack(floor_pts) if floor_pts else arr_all
    floor_min_z = float(arr_floor[:, 2].min())

    key = preset.strip().lower()
    if key == "center-floor":
        return np.array([cx, cy, floor_min_z], dtype=float)
    if key == "min-z":
        return np.array([0.0, 0.0, global_min_z], dtype=float)
    if key == "downstage-center":
        stage_pts = [p for lyr, pts in by_layer.items() if lyr == "STAGE" or lyr.startswith("STAGE ") for p in pts]
        if stage_pts:
            arr_stage = np.vstack(stage_pts)
            stage_cx = 0.5 * float(arr_stage[:, 0].min() + arr_stage[:, 0].max())
            y_ref = float(arr_stage[:, 1].min())
            return np.array([stage_cx, y_ref, floor_min_z], dtype=float)
        aud_pts = [p for lyr, pts in by_layer.items() if lyr == "AUDIENCE" or lyr.startswith("AUDIENCE ") for p in pts]
        y_ref = float(np.vstack(aud_pts)[:, 1].max()) if aud_pts else cy
        return np.array([cx, y_ref, floor_min_z], dtype=float)
    raise ValueError(f"Unknown --origin-preset {preset!r}. Expected: center-floor, downstage-center, min-z.")


def transform_speakers(
    speakers: Sequence[Speaker],
    *,
    shift_in: np.ndarray,
    linear_mat: np.ndarray,
    det: float,
) -> List[Speaker]:
    """Apply the room coordinate transform (in inches) to a list of AFMG .xld Speakers."""
    out: List[Speaker] = []
    for sp in speakers:
        p_in = np.array([sp.x_m, sp.y_m, sp.z_m], dtype=float) * METERS_TO_INCHES
        p_new_m = (linear_mat @ (p_in + shift_in)) * INCHES_TO_METERS

        d = np.array(angles_to_direction(sp.ver_deg, sp.hor_deg), dtype=float)
        d_new = linear_mat @ d
        d_norm = float(np.linalg.norm(d_new))
        if d_norm > 1e-12:
            d_new = d_new / d_norm

        if math.hypot(float(d_new[0]), float(d_new[1])) >= 1e-7:
            new_ver, new_hor = aim_point_to_angles(
                (0.0, 0.0, 0.0),
                (float(d_new[0]), float(d_new[1]), float(d_new[2])),
            )
        else:
            # Straight up or straight down: preserve cabinet horizontal heading via horizontal ref vector
            uz = max(-1.0, min(1.0, float(d_new[2])))
            new_ver = round(math.degrees(math.asin(uz)), 3)
            h_ref = np.array(angles_to_direction(0.0, sp.hor_deg), dtype=float)
            h_new = linear_mat @ h_ref
            if math.hypot(float(h_new[0]), float(h_new[1])) >= 1e-9:
                _, new_hor = aim_point_to_angles((0.0, 0.0, 0.0), (float(h_new[0]), float(h_new[1]), 0.0))
            else:
                new_hor = round(sp.hor_deg, 3)

        new_rot = round(_wrap_angle_180(-sp.rot_deg if det < 0.0 else sp.rot_deg), 3)

        out.append(
            Speaker(
                label=sp.label,
                speaker=sp.speaker,
                x_m=float(p_new_m[0]),
                y_m=float(p_new_m[1]),
                z_m=float(p_new_m[2]),
                ver_deg=new_ver,
                hor_deg=new_hor,
                rot_deg=new_rot,
                delay_ms=sp.delay_ms,
                alignment_ms=sp.alignment_ms,
                gains_db=list(sp.gains_db),
                phase=sp.phase,
                watts=sp.watts,
            )
        )
    return out


def _paths_same(a: Path, b: Path) -> bool:
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def transform_model(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    *,
    in_units: Optional[str] = None,
    shift_units: str = "ft",
    origin: Optional[Tuple[float, float, float]] = None,
    translate: Optional[Tuple[float, float, float]] = None,
    origin_preset: Optional[str] = None,
    rotate_z_deg: float = 0.0,
    mirror_x: bool = False,
    mirror_y: bool = False,
    swap_xy: bool = False,
    flip_normals: bool = False,
    xld_in: Optional[Union[str, Path]] = None,
    xld_out: Optional[Union[str, Path]] = None,
    require_dwg: bool = False,
) -> Dict[str, object]:
    """Losslessly transform a canonical DXF/DWG room model (and optional .xld speaker file)."""
    shift_specs = sum(x is not None for x in (origin, translate, origin_preset))
    if shift_specs > 1:
        raise ValueError("Specify at most one of --origin, --translate, or --origin-preset.")

    su = shift_units.strip().lower()
    if su not in UNIT_TO_INCHES:
        raise ValueError(f"Unsupported shift units {shift_units!r}. Expected: {', '.join(UNIT_TO_INCHES)}.")
    shift_scale_in = UNIT_TO_INCHES[su]

    if origin is not None:
        if len(origin) != 3 or not all(math.isfinite(float(v)) for v in origin):
            raise ValueError(f"origin must contain 3 finite numbers (got {origin!r}).")
    if translate is not None:
        if len(translate) != 3 or not all(math.isfinite(float(v)) for v in translate):
            raise ValueError(f"translate must contain 3 finite numbers (got {translate!r}).")

    linear_mat, det = _build_linear_matrix(
        mirror_x=mirror_x,
        mirror_y=mirror_y,
        swap_xy=swap_xy,
        rotate_z_deg=rotate_z_deg,
    )
    reverse_winding = (det < 0.0) ^ bool(flip_normals)

    src = Path(input_path)
    if not src.is_file():
        raise FileNotFoundError(f"Input model not found: {src}")

    out_p = Path(output_path)
    want_dwg = out_p.suffix.lower() == ".dwg"
    dxf_out = out_p.with_suffix(".dxf") if want_dwg else (out_p if out_p.suffix.lower() == ".dxf" else Path(f"{out_p}.dxf"))

    x_src: Optional[Path] = None
    x_dst: Optional[Path] = None
    spks_in: Optional[List[Speaker]] = None
    if xld_in is not None:
        x_src = Path(xld_in)
        if not x_src.is_file():
            raise FileNotFoundError(f"Input .xld file not found: {x_src}")
        if xld_out is not None:
            x_dst = Path(xld_out)
        else:
            x_dst = x_src.with_name(f"{x_src.stem}_transformed{x_src.suffix or '.xld'}")
        spks_in = read_xld(x_src)

    # Check ALL planned outputs against ALL inputs and against each other
    in_paths: List[Tuple[str, Path]] = [("input model", src)]
    if x_src is not None:
        in_paths.append(("input .xld file", x_src))
    out_paths: List[Tuple[str, Path]] = [("DXF output", dxf_out)]
    if want_dwg:
        out_paths.append(("DWG output", out_p))
    if x_dst is not None:
        out_paths.append((".xld output", x_dst))

    for out_lbl, op in out_paths:
        for in_lbl, ip in in_paths:
            if _paths_same(op, ip):
                raise ValueError(
                    f"Refusing to overwrite {in_lbl} {ip} with {out_lbl} {op}; choose a different output path."
                )
    for i in range(len(out_paths)):
        for j in range(i + 1, len(out_paths)):
            lbl_a, pa = out_paths[i]
            lbl_b, pb = out_paths[j]
            if _paths_same(pa, pb):
                raise ValueError(
                    f"{lbl_a} and {lbl_b} cannot write to the same path ({pa})."
                )

    tmp_ctx = None
    staged_tmps: List[Path] = []
    try:
        if src.suffix.lower() == ".dwg":
            dxf_src, tmp_ctx = convert_dwg_to_temp_dxf(src)
        else:
            dxf_src = src

        doc = ezdxf.readfile(str(dxf_src))

        unsupported: Counter[str] = Counter()
        for ent in doc.modelspace():
            t = ent.dxftype()
            if (t == "POLYLINE" and ent.is_poly_face_mesh) or t == "3DFACE":
                continue
            unsupported[t] += 1
        if unsupported:
            summary = ", ".join(f"{cnt} {et}" for et, cnt in sorted(unsupported.items()))
            raise ValueError(
                f"Input model contains unsupported non-mesh entities that would not be transformed: {summary}."
            )

        if in_units is None:
            ins = int(doc.header.get("$INSUNITS", 0))
            if ins not in INSUNITS_TO_UNIT:
                print(
                    f"[transform_model] WARNING: $INSUNITS={ins} (unitless/unknown); "
                    "assuming inches. Pass --in-units to override.",
                    file=sys.stderr,
                )
                eff_in_units = "in"
            else:
                eff_in_units = INSUNITS_TO_UNIT[ins]
        else:
            eff_in_units = in_units.strip().lower()
            if eff_in_units not in UNIT_TO_INCHES:
                raise ValueError(f"Unsupported --in-units {in_units!r}.")
        scale_to_in = UNIT_TO_INCHES[eff_in_units]

        all_pts, by_layer = _collect_vertices_by_layer_in(doc, scale_to_in)
        if not all_pts:
            raise ValueError(f"No POLYLINE polyface or 3DFACE geometry found in {src}")

        if origin_preset is not None:
            preset_origin_in = _compute_preset_origin_in(origin_preset, all_pts, by_layer)
            shift_in = -preset_origin_in
        elif origin is not None:
            shift_in = -np.array([float(origin[0]), float(origin[1]), float(origin[2])], dtype=float) * shift_scale_in
        elif translate is not None:
            shift_in = np.array([float(translate[0]), float(translate[1]), float(translate[2])], dtype=float) * shift_scale_in
        else:
            shift_in = np.zeros(3, dtype=float)

        spks_new: List[Speaker] = []
        if spks_in is not None:
            spks_new = transform_speakers(spks_in, shift_in=shift_in, linear_mat=linear_mat, det=det)

        polyface_count = 0
        face3d_count = 0
        vertex_count = 0

        for ent in doc.modelspace():
            t = ent.dxftype()
            if t == "POLYLINE" and ent.is_poly_face_mesh:
                polyface_count += 1
                for v in ent.vertices:
                    if v.is_face_record:
                        if reverse_winding:
                            raw = [
                                v.dxf.get("vtx0", 0),
                                v.dxf.get("vtx1", 0),
                                v.dxf.get("vtx2", 0),
                                v.dxf.get("vtx3", 0),
                            ]
                            rev = _reverse_face_record(raw)
                            for idx_slot, attr in enumerate(("vtx0", "vtx1", "vtx2", "vtx3")):
                                if idx_slot < len(rev):
                                    v.dxf.set(attr, rev[idx_slot])
                                else:
                                    v.dxf.discard(attr)
                    elif v.is_poly_face_mesh_vertex:
                        loc = v.dxf.location
                        p_in = np.array([loc.x, loc.y, loc.z], dtype=float) * scale_to_in
                        p_new = linear_mat @ (p_in + shift_in)
                        v.dxf.location = (float(p_new[0]), float(p_new[1]), float(p_new[2]))
                        vertex_count += 1
            elif t == "3DFACE":
                face3d_count += 1
                orig_in: List[np.ndarray] = []
                pts_new: List[Tuple[float, float, float]] = []
                for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
                    p = getattr(ent.dxf, attr)
                    p_in = np.array([p.x, p.y, p.z], dtype=float) * scale_to_in
                    orig_in.append(p_in)
                    p_new = linear_mat @ (p_in + shift_in)
                    pts_new.append((float(p_new[0]), float(p_new[1]), float(p_new[2])))
                    vertex_count += 1
                if reverse_winding:
                    # Strictly absolute tolerance on original coords so large survey coordinates
                    # never collapse narrow valid quads into triangles.
                    is_tri = bool(np.allclose(orig_in[2], orig_in[3], rtol=0.0, atol=1e-9))
                    old_flags = int(ent.dxf.get("invisible", 0))
                    new_flags = 0
                    if is_tri:
                        # Triangular 3DFACE stores [p0, p1, p2, p2]:
                        # bit 0 (1): p0->p1, bit 1 (2): p1->p2, bit 2 (4): p2->p2, bit 3 (8): p2->p0
                        rev_pts = [pts_new[2], pts_new[1], pts_new[0], pts_new[0]]
                        if old_flags & 2:
                            new_flags |= 1  # old p1->p2 becomes new p2->p1
                        if old_flags & 1:
                            new_flags |= 2  # old p0->p1 becomes new p1->p0
                        if old_flags & 4:
                            new_flags |= 4  # degenerate edge
                        if old_flags & 8:
                            new_flags |= 8  # old closing p2->p0 becomes new closing p0->p2
                    else:
                        # Quad 3DFACE: bit j (1<<j) marks edge j -> (j+1)%4 as invisible
                        for i in range(4):
                            orig_edge = (4 - 2 - i) % 4
                            if old_flags & (1 << orig_edge):
                                new_flags |= 1 << i
                        rev_pts = list(reversed(pts_new))
                    ent.dxf.vtx0, ent.dxf.vtx1, ent.dxf.vtx2, ent.dxf.vtx3 = rev_pts
                    ent.dxf.invisible = new_flags
                else:
                    ent.dxf.vtx0, ent.dxf.vtx1, ent.dxf.vtx2, ent.dxf.vtx3 = pts_new

        # Canonical EASE 5 output metadata: R2018 (AC1032) inches
        if doc.dxfversion != "AC1032":
            from ezdxf.addons import Importer

            out_doc = ezdxf.new("R2018")
            for lyr in doc.layers:
                name = lyr.dxf.name
                if name not in out_doc.layers:
                    out_doc.layers.add(
                        name,
                        color=lyr.dxf.color,
                        linetype=lyr.dxf.linetype if lyr.dxf.linetype in out_doc.linetypes else "Continuous",
                    )
            imp = Importer(doc, out_doc)
            imp.import_modelspace()
            imp.finalize()
            save_doc = out_doc
        else:
            save_doc = doc
        save_doc.header["$INSUNITS"] = 1
        save_doc.header["$MEASUREMENT"] = 0

        # Stage all outputs to temp files and atomically publish only after all succeed.
        dxf_out.parent.mkdir(parents=True, exist_ok=True)
        fd_dxf, dxf_tmp_name = tempfile.mkstemp(prefix=".xform_", suffix=".dxf", dir=str(dxf_out.parent))
        os.close(fd_dxf)
        dxf_tmp = Path(dxf_tmp_name)
        staged_tmps.append(dxf_tmp)
        save_doc.saveas(str(dxf_tmp))

        dwg_tmp: Optional[Path] = None
        if want_dwg:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            fd_dwg, dwg_tmp_name = tempfile.mkstemp(prefix=".xform_", suffix=".dwg", dir=str(out_p.parent))
            os.close(fd_dwg)
            dwg_tmp = Path(dwg_tmp_name)
            staged_tmps.append(dwg_tmp)
            try:
                convert_dxf_to_dwg(dxf_tmp, dwg_tmp)
            except (ODANotFoundError, RuntimeError, ValueError) as exc:
                if require_dwg:
                    raise
                print(f"[transform_model] WARNING: {exc}", file=sys.stderr)
                dwg_tmp.unlink(missing_ok=True)
                staged_tmps.remove(dwg_tmp)
                dwg_tmp = None

        xld_tmp: Optional[Path] = None
        speakers_transformed = 0
        if x_dst is not None:
            x_dst.parent.mkdir(parents=True, exist_ok=True)
            fd_xld, xld_tmp_name = tempfile.mkstemp(prefix=".xform_", suffix=x_dst.suffix or ".xld", dir=str(x_dst.parent))
            os.close(fd_xld)
            xld_tmp = Path(xld_tmp_name)
            staged_tmps.append(xld_tmp)
            write_xld(spks_new, xld_tmp)
            speakers_transformed = len(spks_new)

        os.replace(dxf_tmp, dxf_out)
        staged_tmps.remove(dxf_tmp)

        dwg_out: Optional[Path] = None
        if dwg_tmp is not None:
            os.replace(dwg_tmp, out_p)
            staged_tmps.remove(dwg_tmp)
            dwg_out = out_p

        xld_written: Optional[Path] = None
        if xld_tmp is not None and x_dst is not None:
            os.replace(xld_tmp, x_dst)
            staged_tmps.remove(xld_tmp)
            xld_written = x_dst

        return {
            "dxf_path": str(dxf_out),
            "dwg_path": str(dwg_out) if dwg_out else None,
            "xld_path": str(xld_written) if xld_written else None,
            "speakers_transformed": speakers_transformed,
            "polyfaces": polyface_count,
            "faces_3d": face3d_count,
            "vertices": vertex_count,
            "shift_in": tuple(float(v) for v in shift_in),
            "shift_ft": tuple(float(v) / 12.0 for v in shift_in),
            "rotate_z_deg": float(rotate_z_deg),
            "determinant": det,
            "winding_reversed": reverse_winding,
        }
    except Exception:
        for tmp_p in staged_tmps:
            tmp_p.unlink(missing_ok=True)
        raise
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _parse_vec3(spec: str) -> Tuple[float, float, float]:
    parts = [p.strip() for p in spec.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(f"Expected 'x,y,z' (got {spec!r})")
    try:
        vals = (float(parts[0]), float(parts[1]), float(parts[2]))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Coordinates must be numeric (got {spec!r})") from exc
    if not all(math.isfinite(v) for v in vals):
        raise argparse.ArgumentTypeError(f"Coordinates must be finite (got {spec!r})")
    return vals


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Losslessly transform a canonical EASE 5 room model (DXF/DWG) and optional .xld speaker file."
    )
    parser.add_argument("input", help="Input .dxf or .dwg room model")
    parser.add_argument("output", help="Output .dxf or .dwg path (written in canonical R2018 inches)")
    parser.add_argument(
        "--in-units",
        choices=["in", "ft", "m", "cm", "mm"],
        help="Override input file units (default: auto-detect from $INSUNITS)",
    )
    parser.add_argument(
        "--shift-units",
        choices=["ft", "in", "m", "cm", "mm"],
        default="ft",
        help="Units for --origin and --translate values (default: ft)",
    )
    parser.add_argument(
        "--origin",
        type=_parse_vec3,
        help="Point x,y,z (in --shift-units) that becomes the new (0,0,0) origin",
    )
    parser.add_argument(
        "--translate",
        type=_parse_vec3,
        help="Translation vector dx,dy,dz (in --shift-units) added to all vertices",
    )
    parser.add_argument(
        "--origin-preset",
        choices=["center-floor", "downstage-center", "min-z"],
        help="Compute origin shift automatically from room geometry",
    )
    parser.add_argument(
        "--rotate-z",
        type=float,
        default=0.0,
        help="Rotate model around Z axis in degrees (CCW, applied after shift/mirror)",
    )
    parser.add_argument("--mirror-x", action="store_true", help="Mirror across YZ plane (negate X); auto-reverses winding")
    parser.add_argument("--mirror-y", action="store_true", help="Mirror across XZ plane (negate Y); auto-reverses winding")
    parser.add_argument("--swap-xy", action="store_true", help="Swap X and Y axes; auto-reverses winding")
    parser.add_argument("--flip-normals", action="store_true", help="Invert all face normals")
    parser.add_argument("--xld", help="Optional AFMG .xld speaker file to transform in lockstep")
    parser.add_argument("--xld-out", help="Output path for transformed .xld (default: <xld>_transformed.xld)")
    parser.add_argument("--require-dwg", action="store_true", help="Fail if .dwg output was requested and ODA is missing")
    args = parser.parse_args(argv)

    try:
        stats = transform_model(
            args.input,
            args.output,
            in_units=args.in_units,
            shift_units=args.shift_units,
            origin=args.origin,
            translate=args.translate,
            origin_preset=args.origin_preset,
            rotate_z_deg=args.rotate_z,
            mirror_x=args.mirror_x,
            mirror_y=args.mirror_y,
            swap_xy=args.swap_xy,
            flip_normals=args.flip_normals,
            xld_in=args.xld,
            xld_out=args.xld_out,
            require_dwg=args.require_dwg,
        )
    except (ValueError, FileNotFoundError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    sx, sy, sz = stats["shift_ft"]
    written = stats["dwg_path"] or stats["dxf_path"]
    print(
        f"Transformed {stats['polyfaces']} polyfaces ({stats['faces_3d']} 3DFACEs, {stats['vertices']} vertices) "
        f"| shift=({sx:+.2f}, {sy:+.2f}, {sz:+.2f}) ft | rotZ={stats['rotate_z_deg']:+.1f} deg "
        f"| winding_reversed={stats['winding_reversed']} -> {written}"
    )
    if stats["xld_path"]:
        print(f"Synced {stats['speakers_transformed']} loudspeakers -> {stats['xld_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
