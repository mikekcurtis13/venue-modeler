"""Tests for export_model.py multi-target exports and EASE Focus 3 worksheets."""

import csv
import math
from pathlib import Path
import re
import sys

import ezdxf
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "examples"))

from build_example_room import build_example
from check_model import check_model, extract_model_faces
from ease_cad import RoomModel
from export_model import export_for_target, main as export_main


def _dxf_3dface_area_by_layer(path: Path) -> dict:
    doc = ezdxf.readfile(str(path))
    areas = {}
    for ent in doc.modelspace():
        if ent.dxftype() != "3DFACE":
            continue
        p0 = np.array([ent.dxf.vtx0.x, ent.dxf.vtx0.y, ent.dxf.vtx0.z], dtype=float)
        p1 = np.array([ent.dxf.vtx1.x, ent.dxf.vtx1.y, ent.dxf.vtx1.z], dtype=float)
        p2 = np.array([ent.dxf.vtx2.x, ent.dxf.vtx2.y, ent.dxf.vtx2.z], dtype=float)
        a = 0.5 * float(np.linalg.norm(np.cross(p1 - p0, p2 - p0)))
        lyr = ent.dxf.layer.upper()
        areas[lyr] = areas.get(lyr, 0.0) + a
    return areas


def _dxf_bounds(path: Path) -> tuple:
    doc = ezdxf.readfile(str(path))
    pts = []
    for ent in doc.modelspace():
        if ent.dxftype() == "3DFACE":
            pts.extend([
                (ent.dxf.vtx0.x, ent.dxf.vtx0.y, ent.dxf.vtx0.z),
                (ent.dxf.vtx1.x, ent.dxf.vtx1.y, ent.dxf.vtx1.z),
                (ent.dxf.vtx2.x, ent.dxf.vtx2.y, ent.dxf.vtx2.z),
                (ent.dxf.vtx3.x, ent.dxf.vtx3.y, ent.dxf.vtx3.z),
            ])
        elif ent.dxftype() == "POLYLINE" and ent.is_poly_face_mesh:
            for v in ent.vertices:
                if v.is_poly_face_mesh_vertex:
                    loc = v.dxf.location
                    pts.append((float(loc.x), float(loc.y), float(loc.z)))
    arr = np.asarray(pts, dtype=float)
    return arr.min(axis=0), arr.max(axis=0)


def _obj_area_by_group(obj_path: Path) -> dict:
    verts = []
    cur_group = "DEFAULT"
    areas = {}
    for line in obj_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("v "):
            _, x, y, z = line.split()[:4]
            verts.append(np.array([float(x), float(y), float(z)], dtype=float))
        elif line.startswith("g "):
            cur_group = line[2:].strip()
        elif line.startswith("f "):
            idxs = [int(tok.split("/")[0]) - 1 for tok in line.split()[1:]]
            p0, p1, p2 = verts[idxs[0]], verts[idxs[1]], verts[idxs[2]]
            a = 0.5 * float(np.linalg.norm(np.cross(p1 - p0, p2 - p0)))
            areas[cur_group] = areas.get(cur_group, 0.0) + a
    return areas


def _build_two_hole_wall_dxf(path: Path) -> Path:
    m = RoomModel(units="ft")
    wall_outer = [(0, 0, 0), (10, 0, 0), (10, 0, 10), (0, 0, 10)]
    win1 = [(3, 0, 1), (7, 0, 1), (7, 0, 2), (3, 0, 2)]
    win2 = [(3, 0, 3), (7, 0, 3), (7, 0, 4), (3, 0, 4)]
    m.face_with_insets(wall_outer, "WALLS", [(win1, "GLASS"), (win2, "GLASS")], normal=(0, -1, 0))
    m.save_dxf(path)
    return path


def test_all_cad_targets_preserve_two_hole_wall_area_and_units(tmp_path: Path):
    src = _build_two_hole_wall_dxf(tmp_path / "two_holes.dxf")
    out_dir = tmp_path / "exports"

    # ease5 keeps polyfaces in inches and passes
    files, spec = export_for_target(src, "ease5", out_dir=out_dir)
    assert spec.canonical == "ease5"
    doc = ezdxf.readfile(str(files[0]))
    assert doc.dxfversion == "AC1032"  # R2018
    assert doc.header["$INSUNITS"] == 1

    # fulcrum: R2013 3DFACE in feet, +90 deg Z rotation
    files, spec = export_for_target(src, "fulcrum-one", out_dir=out_dir)
    assert spec.canonical == "fulcrum"
    doc = ezdxf.readfile(str(files[0]))
    assert doc.dxfversion == "AC1027"  # R2013
    assert doc.header["$INSUNITS"] == 2  # feet
    assert doc.header["$MEASUREMENT"] == 0
    areas = _dxf_3dface_area_by_layer(files[0])
    assert abs(areas["WALLS"] - 92.0) < 0.05
    assert abs(areas["GLASS"] - 8.0) < 0.05
    mn, mx = _dxf_bounds(files[0])
    # (0..10, 0, 0..10) rotated +90 deg CCW -> (0, 0..10, 0..10)
    assert abs(mn[0]) < 1e-4 and abs(mx[0]) < 1e-4
    assert abs(mn[1]) < 1e-4 and abs(mx[1] - 10.0) < 1e-4

    # mapp3d: R2013 3DFACE ONLY, vtx3 == vtx2 for triangles
    files, _ = export_for_target(src, "mapp", out_dir=out_dir)
    doc = ezdxf.readfile(str(files[0]))
    assert doc.dxfversion == "AC1027"
    ent_types = {e.dxftype() for e in doc.modelspace()}
    assert ent_types == {"3DFACE"}
    for ent in doc.modelspace():
        assert ent.dxf.vtx2.isclose(ent.dxf.vtx3, abs_tol=1e-6)
    areas = _dxf_3dface_area_by_layer(files[0])
    assert abs(areas["WALLS"] - 92.0) < 0.05
    assert abs(areas["GLASS"] - 8.0) < 0.05

    # jbl: 180 deg Z rotation -> X in [-10, 0]
    files, _ = export_for_target(src, "venue-synthesis", out_dir=out_dir)
    mn, mx = _dxf_bounds(files[0])
    assert abs(mn[0] + 10.0) < 1e-4 and abs(mx[0]) < 1e-4

    # coda: meters default ($INSUNITS=6, $MEASUREMENT=1) + OBJ/MTL
    files, _ = export_for_target(src, "coda", out_dir=out_dir)
    dxf_p, obj_p, mtl_p = files
    doc = ezdxf.readfile(str(dxf_p))
    assert doc.header["$INSUNITS"] == 6
    assert doc.header["$MEASUREMENT"] == 1
    m_areas = _dxf_3dface_area_by_layer(dxf_p)
    ft2_to_m2 = 0.3048 ** 2
    assert abs(m_areas["WALLS"] - 92.0 * ft2_to_m2) < 0.01
    assert abs(m_areas["GLASS"] - 8.0 * ft2_to_m2) < 0.01
    assert obj_p.is_file() and mtl_p.is_file()
    obj_text = obj_p.read_text(encoding="utf-8")
    assert "Units: meters" in obj_text and "Z-up" in obj_text

    # universal / sketchup: feet default DXF + OBJ/MTL
    files, spec = export_for_target(src, "sketchup", out_dir=out_dir)
    assert spec.canonical == "universal"
    dxf_p, obj_p, mtl_p = files
    obj_areas = _obj_area_by_group(obj_p)
    assert abs(obj_areas["WALLS"] - 92.0) < 0.05
    assert abs(obj_areas["GLASS"] - 8.0) < 0.05


def test_gabled_concave_pinch_outdoor_and_exclude_audience(tmp_path: Path):
    # Gabled room (resting stage)
    gabled = build_example(tmp_path)
    out_dir = tmp_path / "exp_gabled"
    files, _ = export_for_target(gabled, "universal", out_dir=out_dir, exclude_audience=True)
    doc = ezdxf.readfile(str(files[0]))
    layers = {e.dxf.layer.upper() for e in doc.modelspace()}
    assert "AUDIENCE" not in layers
    assert "WALLS" in layers and "STAGE" in layers

    # Concave L-shaped room
    m_l = RoomModel(units="ft")
    l_outline = [(-30, -40), (30, -40), (30, -20), (0, -20), (0, 0), (-30, 0)]
    m_l.floor(l_outline, z=0.0)
    m_l.ceiling(l_outline, z=16.0)
    m_l.walls_around(l_outline, z_bottom=0.0, z_top=16.0)
    p_l = tmp_path / "l_room.dxf"
    m_l.save_dxf(p_l)
    files, _ = export_for_target(p_l, "mapp3d", out_dir=tmp_path / "exp_l")
    areas = _dxf_3dface_area_by_layer(files[0])
    assert abs(areas["FLOOR"] - 1800.0) < 0.2

    # Pinch-point inset touching boundary
    m_p = RoomModel(units="ft")
    outer = [(0, 0, 0), (40, 0, 0), (40, 0, 25), (0, 0, 25)]
    diamond = [(20, 0, 0), (32.5, 0, 10), (20, 0, 20), (7.5, 0, 10)]
    m_p.face_with_insets(outer, "WALLS", [(diamond, "ACOUSTIC PANEL")], normal=(0, -1, 0))
    p_pinch = tmp_path / "pinch.dxf"
    m_p.save_dxf(p_pinch)
    files, _ = export_for_target(p_pinch, "fulcrum", out_dir=tmp_path / "exp_p", polyface=True)
    rep_faces, ins, _ = extract_model_faces(files[0], strict=True)
    assert ins == 2
    assert len(rep_faces) >= 2

    # Outdoor open room
    m_out = RoomModel(units="ft")
    o = [(-20, -40), (20, -40), (20, 0), (-20, 0)]
    m_out.floor(o, z=0.0)
    m_out.walls_around(o, z_bottom=0.0, z_top=15.0)
    p_out = tmp_path / "outdoor.dxf"
    m_out.save_dxf(p_out)
    assert check_model(p_out, outdoor=True).passed
    files, _ = export_for_target(p_out, "jbl", out_dir=tmp_path / "exp_out")
    assert files[0].is_file()


def test_refuses_to_overwrite_source_and_strict_rejects_3dface(tmp_path: Path):
    src = tmp_path / "venue_fulcrum.dxf"
    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=12.0)
    m.walls_around(o, z_bottom=0.0, z_top=12.0)
    m.save_dxf(src)

    # Strict rejects unmerged 3DFACE input
    bad = tmp_path / "soup.dxf"
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    doc.modelspace().add_3dface([(0, 0, 0), (12, 0, 0), (12, 12, 0), (0, 12, 0)])
    doc.saveas(str(bad))
    with pytest.raises(ValueError, match="3DFACE"):
        export_for_target(bad, "mapp3d", out_dir=tmp_path / "out")

    # Source overwrite guard: write ease5 into same directory with matching stem_target
    base = tmp_path / "room.dxf"
    m.save_dxf(base)
    # Create room_fulcrum.dxf as source with target stem check
    same = tmp_path / "room_fulcrum.dxf"
    m.save_dxf(same)
    # Target output for same would be room_fulcrum_fulcrum.dxf (safe)
    # Check direct guard helper
    from export_model import _guard_not_source
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        _guard_not_source(same, same)


def test_focus3_worksheet_shapes_rake_balcony_lshape_and_underlay(tmp_path: Path):
    m = RoomModel(units="ft")
    o = [(-30, -60), (30, -60), (30, 10), (-30, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=30.0)
    m.walls_around(o, z_bottom=0.0, z_top=30.0)

    # 1. Raked rectangular audience: depth 40 ft (y: -4 -> -44), rise 4 ft (z: 0 -> 4)
    def rake(x, y):
        return (abs(y) - 4.0) * 0.1
    m.audience([(-20, -44), (20, -44), (20, -4), (-20, -4)], z=rake, layer="AUDIENCE MAIN")

    # 2. Symmetric trapezoid balcony: front width 30 ft, back width 50 ft, depth 20 ft, z=12..16
    def balc_z(x, y):
        return 12.0 + ((-35.0 - y) / 20.0) * 4.0
    m.audience([(-25, -55), (25, -55), (15, -35), (-15, -35)], z=balc_z, layer="AUDIENCE BALCONY")

    # 3. Non-rectangular L-shaped audience -> MUST be flagged Custom/Unsupported
    m.audience([(10, -30), (28, -30), (28, -20), (20, -20), (20, -10), (10, -10)], z=0.0, layer="AUDIENCE LSHAPE")

    src = tmp_path / "theater.dxf"
    m.save_dxf(src)

    rc = export_main([str(src), "--targets", "ease-focus-3", "--out-dir", str(tmp_path / "f3")])
    assert rc == 0

    csv_p = tmp_path / "f3" / "theater_ease_focus_3_zones.csv"
    md_p = tmp_path / "f3" / "theater_ease_focus_3_zones.md"
    png_p = tmp_path / "f3" / "theater_ease_focus_3_plan.png"
    assert csv_p.is_file() and md_p.is_file() and png_p.is_file()

    rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
    by_layer = {r["Layer"]: r for r in rows}

    # Main raked rectangle
    main_r = by_layer["AUDIENCE MAIN"]
    assert main_r["Shape"] == "Rectangle"
    assert main_r["Status"] == "ok"
    assert abs(float(main_r["Front Width"]) - 40.0) < 0.05
    assert abs(float(main_r["Plan Depth"]) - 40.0) < 0.05
    assert abs(float(main_r["Start Z (Floor)"]) - 0.0) < 0.05
    assert abs(float(main_r["End Z (Floor)"]) - 4.0) < 0.05
    assert abs(float(main_r["Slope Length"]) - math.hypot(40.0, 4.0)) < 0.05
    assert abs(float(main_r["Rake Angle (deg)"]) - math.degrees(math.atan2(4.0, 40.0))) < 0.05
    assert abs(float(main_r["Orientation (deg)"]) - (-90.0)) < 0.5  # facing +Y toward stage

    # Balcony trapezoid (separate from main floor!)
    balc_r = by_layer["AUDIENCE BALCONY"]
    assert balc_r["Shape"] == "Trapezoid"
    assert abs(float(balc_r["Front Width"]) - 30.0) < 0.05
    assert abs(float(balc_r["Back Width"]) - 50.0) < 0.05
    assert abs(float(balc_r["Start Z (Floor)"]) - 12.0) < 0.05
    assert abs(float(balc_r["End Z (Floor)"]) - 16.0) < 0.05

    # L-shaped audience MUST NOT be silently boxed
    l_r = by_layer["AUDIENCE LSHAPE"]
    assert l_r["Shape"] == "Custom/Unsupported"
    assert l_r["Status"] == "manual_trace_required"

    # Markdown underlay calibration matches actual PNG aspect ratio
    md_text = md_p.read_text(encoding="utf-8")
    wm = re.search(r"Image Width:\*\*\s*`([\d.]+)", md_text)
    hm = re.search(r"Image Height:\*\*\s*`([\d.]+)", md_text)
    assert wm and hm
    world_aspect = float(wm.group(1)) / float(hm.group(1))
    import matplotlib.image as mpimg
    img = mpimg.imread(str(png_p))
    px_aspect = img.shape[1] / img.shape[0]
    assert abs(world_aspect - px_aspect) < 0.02
