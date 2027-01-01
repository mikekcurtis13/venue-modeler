"""Tests for export_model.py format-first quad-preserving exports, DAE, and Focus 3 worksheets."""

import csv
import math
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

import ezdxf
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "examples"))

from build_example_room import build_example
from check_model import _extract_polyface, check_model, extract_model_faces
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
        if not ent.dxf.vtx2.isclose(ent.dxf.vtx3, abs_tol=1e-6):
            p3 = np.array([ent.dxf.vtx3.x, ent.dxf.vtx3.y, ent.dxf.vtx3.z], dtype=float)
            a += 0.5 * float(np.linalg.norm(np.cross(p2 - p0, p3 - p0)))
        lyr = ent.dxf.layer.upper()
        areas[lyr] = areas.get(lyr, 0.0) + a
    return areas


def _dxf_polyface_area_by_layer(path: Path) -> dict:
    doc = ezdxf.readfile(str(path))
    areas = {}
    for ent in doc.modelspace():
        if ent.dxftype() != "POLYLINE" or not ent.is_poly_face_mesh:
            continue
        ef = _extract_polyface(ent)
        assert ef is not None
        arr = np.asarray(ef.vertices, dtype=float)
        a = sum(
            0.5 * float(np.linalg.norm(np.cross(arr[i1] - arr[i0], arr[i2] - arr[i0])))
            for i0, i1, i2 in ef.triangles
        )
        areas[ef.layer] = areas.get(ef.layer, 0.0) + a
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
            # Fan inside strictly convex triangle or quad
            a = 0.0
            for k in range(1, len(idxs) - 1):
                p0, p1, p2 = verts[idxs[0]], verts[idxs[k]], verts[idxs[k + 1]]
                a += 0.5 * float(np.linalg.norm(np.cross(p1 - p0, p2 - p0)))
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


def test_all_format_targets_and_presets_preserve_two_hole_wall_area_and_units(tmp_path: Path):
    src = _build_two_hole_wall_dxf(tmp_path / "two_holes.dxf")
    out_dir = tmp_path / "exports"

    # ease5 keeps canonical R2018 polyfaces in inches
    files, spec = export_for_target(src, "ease5", out_dir=out_dir)
    assert spec.canonical == "ease5"
    doc = ezdxf.readfile(str(files[0]))
    assert doc.dxfversion == "AC1032"
    assert doc.header["$INSUNITS"] == 1

    # fulcrum preset -> dxf-3dface (R2013, ft, +90 deg Z, clean 4-vertex quads)
    files, spec = export_for_target(src, "fulcrum-one", out_dir=out_dir)
    assert spec.canonical == "fulcrum"
    assert spec.status == "verified"
    doc = ezdxf.readfile(str(files[0]))
    assert doc.dxfversion == "AC1027"
    assert doc.header["$INSUNITS"] == 2
    assert doc.header["$MEASUREMENT"] == 0
    assert {e.dxftype() for e in doc.modelspace()} == {"3DFACE"}
    areas = _dxf_3dface_area_by_layer(files[0])
    assert abs(areas["WALLS"] - 92.0) < 0.05
    assert abs(areas["GLASS"] - 8.0) < 0.05
    mn, mx = _dxf_bounds(files[0])
    assert abs(mn[0]) < 1e-4 and abs(mx[0]) < 1e-4
    assert abs(mn[1]) < 1e-4 and abs(mx[1] - 10.0) < 1e-4
    ful_glass = [e for e in doc.modelspace() if e.dxf.layer == "GLASS"]
    assert len(ful_glass) == 2
    for g in ful_glass:
        assert not g.dxf.vtx2.isclose(g.dxf.vtx3, abs_tol=1e-6)

    # mapp3d preset -> dxf-3dface (R2013 3DFACE only, quads preserved + invisible internal diagonals)
    files, mapp_spec = export_for_target(src, "mapp", out_dir=out_dir)
    assert mapp_spec.status == "verified"
    doc = ezdxf.readfile(str(files[0]))
    assert doc.dxfversion == "AC1027"
    assert {e.dxftype() for e in doc.modelspace()} == {"3DFACE"}
    areas = _dxf_3dface_area_by_layer(files[0])
    assert abs(areas["WALLS"] - 92.0) < 0.05
    assert abs(areas["GLASS"] - 8.0) < 0.05
    # Window panes should each be 1 single quad 3DFACE (vtx2 != vtx3)
    glass_ents = [e for e in doc.modelspace() if e.dxf.layer == "GLASS"]
    assert len(glass_ents) == 2
    for g in glass_ents:
        assert not g.dxf.vtx2.isclose(g.dxf.vtx3, abs_tol=1e-6)
    # At least one internal wall edge should carry invisible bitmask > 0
    wall_invis = [int(e.dxf.get("invisible", 0)) for e in doc.modelspace() if e.dxf.layer == "WALLS"]
    assert any(flag > 0 for flag in wall_invis)

    # jbl preset -> dxf-3dface, 180 deg Z rotation -> X in [-10, 0]
    files, _ = export_for_target(src, "venue-synthesis", out_dir=out_dir)
    mn, mx = _dxf_bounds(files[0])
    assert abs(mn[0] + 10.0) < 1e-4 and abs(mx[0]) < 1e-4

    # coda preset -> meters ($INSUNITS=6, $MEASUREMENT=1) + DXF + OBJ/MTL + DAE
    files, _ = export_for_target(src, "coda", out_dir=out_dir)
    dxf_p, obj_p, mtl_p, dae_p = files
    doc = ezdxf.readfile(str(dxf_p))
    assert doc.header["$INSUNITS"] == 6
    assert doc.header["$MEASUREMENT"] == 1
    m_areas = _dxf_3dface_area_by_layer(dxf_p)
    ft2_to_m2 = 0.3048 ** 2
    assert abs(m_areas["WALLS"] - 92.0 * ft2_to_m2) < 0.01
    assert abs(m_areas["GLASS"] - 8.0 * ft2_to_m2) < 0.01
    assert obj_p.is_file() and mtl_p.is_file() and dae_p.is_file()
    assert "Units: meters" in obj_p.read_text(encoding="utf-8")

    # Verify COLLADA DAE XML structure, unit factor, Z_UP, and quad vcount
    tree = ET.parse(str(dae_p))
    root = tree.getroot()
    ns = {"c": "http://www.collada.org/2005/11/COLLADASchema"}
    unit_el = root.find("c:asset/c:unit", ns)
    assert unit_el is not None and abs(float(unit_el.attrib["meter"]) - 1.0) < 1e-6
    assert root.findtext("c:asset/c:up_axis", default="", namespaces=ns) == "Z_UP"
    vcounts = [vc.text for vc in root.findall(".//c:polylist/c:vcount", ns) if vc.text]
    assert any("4" in vc.split() for vc in vcounts)

    # universal / sketchup bundle -> DXF + OBJ/MTL + DAE (feet -> meter=0.3048)
    files, spec = export_for_target(src, "sketchup", out_dir=out_dir)
    assert spec.canonical == "universal"
    dxf_p, obj_p, mtl_p, dae_p = files
    obj_areas = _obj_area_by_group(obj_p)
    assert abs(obj_areas["WALLS"] - 92.0) < 0.05
    assert abs(obj_areas["GLASS"] - 8.0) < 0.05
    dae_root = ET.parse(str(dae_p)).getroot()
    assert abs(float(dae_root.find("c:asset/c:unit", ns).attrib["meter"]) - 0.3048) < 1e-6

    # Direct format targets: dxf-polyface (triangulated only, never 4-vertex face records),
    # dxf-3dface, obj, dae
    pf_files, pf_spec = export_for_target(src, "dxf-polyface", out_dir=out_dir)
    assert pf_spec.canonical == "dxf-polyface"
    pf_doc = ezdxf.readfile(str(pf_files[0]))
    assert pf_doc.dxfversion == "AC1032"
    assert {e.dxftype() for e in pf_doc.modelspace()} == {"POLYLINE"}
    pf_areas = _dxf_polyface_area_by_layer(pf_files[0])
    assert abs(pf_areas["WALLS"] - 92.0) < 0.05
    assert abs(pf_areas["GLASS"] - 8.0) < 0.05
    for ent in pf_doc.modelspace():
        for v in ent.vertices:
            if v.is_face_record:
                assert v.dxf.get("vtx3") in (None, 0)
    assert export_for_target(src, "dxf-3dface", out_dir=out_dir)[1].canonical == "dxf-3dface"
    assert export_for_target(src, "obj", out_dir=out_dir)[1].canonical == "obj"
    assert export_for_target(src, "collada", out_dir=out_dir)[1].canonical == "dae"


def test_gabled_room_quad_simplification_dramatically_reduces_triangles(tmp_path: Path):
    """Canonical gabled room collapses collinear T-junctions & emits clean quads."""
    gabled = build_example(tmp_path)
    out_dir = tmp_path / "exp_gabled"

    # JBL (dxf-3dface): FLOOR/CEILING/STAGE/GLASS/AUDIENCE each become 1 clean quad!
    jbl_files, _ = export_for_target(gabled, "jbl", out_dir=out_dir)
    doc = ezdxf.readfile(str(jbl_files[0]))
    faces = list(doc.modelspace())
    # 1 floor + 2 ceilings + 4 stage + 1 glass + 1 audience + 2*(2 gable) + ~4-6 wall-with-hole <= 20
    assert len(faces) <= 20, f"Expected <= 20 3DFACE entities after quad merging, got {len(faces)}"
    floor_faces = [e for e in faces if e.dxf.layer == "FLOOR"]
    assert len(floor_faces) == 1
    assert not floor_faces[0].dxf.vtx2.isclose(floor_faces[0].dxf.vtx3, abs_tol=1e-6)

    # Fulcrum (dxf-3dface): FLOOR/CEILING/STAGE/GLASS/AUDIENCE each become 1 clean quad!
    ful_files, _ = export_for_target(gabled, "fulcrum", out_dir=out_dir)
    fdoc = ezdxf.readfile(str(ful_files[0]))
    ffaces = list(fdoc.modelspace())
    assert {e.dxftype() for e in ffaces} == {"3DFACE"}
    assert len(ffaces) <= 20, f"Expected <= 20 3DFACE entities for Fulcrum, got {len(ffaces)}"
    ful_floor = [e for e in ffaces if e.dxf.layer == "FLOOR"]
    assert len(ful_floor) == 1
    assert not ful_floor[0].dxf.vtx2.isclose(ful_floor[0].dxf.vtx3, abs_tol=1e-6)

    # Verify --exclude-audience works on universal bundle
    uni_files, _ = export_for_target(gabled, "universal", out_dir=out_dir, exclude_audience=True)
    udoc = ezdxf.readfile(str(uni_files[0]))
    assert "AUDIENCE" not in {e.dxf.layer.upper() for e in udoc.modelspace()}


def test_concave_pinch_outdoor_and_overwrite_guard(tmp_path: Path):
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
    files, _ = export_for_target(p_pinch, "fulcrum", out_dir=tmp_path / "exp_p")
    p_areas = _dxf_3dface_area_by_layer(files[0])
    assert abs(p_areas["WALLS"] - 750.0) < 0.2
    assert abs(p_areas["ACOUSTIC PANEL"] - 250.0) < 0.2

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

    # Strict rejects unmerged 3DFACE input
    bad = tmp_path / "soup.dxf"
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    doc.modelspace().add_3dface([(0, 0, 0), (12, 0, 0), (12, 12, 0), (0, 12, 0)])
    doc.saveas(str(bad))
    with pytest.raises(ValueError, match="3DFACE"):
        export_for_target(bad, "mapp3d", out_dir=tmp_path / "out")

    from export_model import _guard_not_source
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        _guard_not_source(p_out, p_out)


def test_focus3_worksheet_shapes_rake_balcony_lshape_and_underlay(tmp_path: Path):
    m = RoomModel(units="ft")
    o = [(-30, -60), (30, -60), (30, 10), (-30, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=30.0)
    m.walls_around(o, z_bottom=0.0, z_top=30.0)

    def rake(x, y):
        return (abs(y) - 4.0) * 0.1
    m.audience([(-20, -44), (20, -44), (20, -4), (-20, -4)], z=rake, layer="AUDIENCE MAIN")

    def balc_z(x, y):
        return 12.0 + ((-35.0 - y) / 20.0) * 4.0
    m.audience([(-25, -55), (25, -55), (15, -35), (-15, -35)], z=balc_z, layer="AUDIENCE BALCONY")

    m.audience([(10, -30), (28, -30), (28, -20), (20, -20), (20, -10), (10, -10)], z=0.0, layer="AUDIENCE LSHAPE")

    src = tmp_path / "theater.dxf"
    m.save_dxf(src)

    rc = export_main([str(src), "--targets", "ease-focus-3", "--out-dir", str(tmp_path / "f3")])
    assert rc == 0

    csv_p = tmp_path / "f3" / "theater_ease_focus_3_zones.csv"
    md_p = tmp_path / "f3" / "theater_ease_focus_3_zones.md"
    html_p = tmp_path / "f3" / "theater_ease_focus_3_worksheet.html"
    png_p = tmp_path / "f3" / "theater_ease_focus_3_plan.png"
    fc3_p = tmp_path / "f3" / "theater_ease_focus_3.fc3"
    assert csv_p.is_file() and md_p.is_file() and html_p.is_file() and png_p.is_file() and fc3_p.is_file()

    # Also verify `underlay` target alias writes underlay-prefixed outputs (0 deg Z, HTML, no .fc3)
    u_files, u_spec = export_for_target(src, "underlay", out_dir=tmp_path / "ul")
    assert u_spec.canonical == "underlay"
    assert any(p.name == "theater_underlay_plan.png" for p in u_files)
    assert any(p.name == "theater_underlay_worksheet.html" for p in u_files)
    assert not any(p.suffix == ".fc3" for p in u_files)
    u_csv = next(p for p in u_files if p.suffix == ".csv")
    u_main = {r["Layer"]: r for r in csv.DictReader(u_csv.open(encoding="utf-8"))}["AUDIENCE MAIN"]
    assert abs(float(u_main["Orientation (deg)"]) - (-90.0)) < 0.5

    rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
    by_layer = {r["Layer"]: r for r in rows}

    main_r = by_layer["AUDIENCE MAIN"]
    assert main_r["Shape"] == "Rectangle"
    assert main_r["Status"] == "ok"
    assert abs(float(main_r["Front Width"]) - 40.0) < 0.05
    assert abs(float(main_r["Plan Depth"]) - 40.0) < 0.05
    assert abs(float(main_r["Start Z (Floor)"]) - 0.0) < 0.05
    assert abs(float(main_r["End Z (Floor)"]) - 4.0) < 0.05
    assert abs(float(main_r["Slope Length"]) - math.hypot(40.0, 4.0)) < 0.05
    assert abs(float(main_r["Rake Angle (deg)"]) - math.degrees(math.atan2(4.0, 40.0))) < 0.05
    # ease-focus-3 defaults to +90 deg Z CCW (stage left/-X, audience right/+X East => Ori 0.0)
    assert abs(float(main_r["Orientation (deg)"])) < 0.5

    balc_r = by_layer["AUDIENCE BALCONY"]
    assert balc_r["Shape"] == "Trapezoid"
    assert abs(float(balc_r["Front Width"]) - 30.0) < 0.05
    assert abs(float(balc_r["Back Width"]) - 50.0) < 0.05
    assert abs(float(balc_r["Start Z (Floor)"]) - 12.0) < 0.05
    assert abs(float(balc_r["End Z (Floor)"]) - 16.0) < 0.05

    l_rows = [r for r in rows if r["Layer"] == "AUDIENCE LSHAPE"]
    assert len(l_rows) == 2
    assert all(r["Shape"] == "Rectangle" and r["Status"] == "decomposed" for r in l_rows)
    l_area = sum(float(r["Front Width"]) * float(r["Plan Depth"]) for r in l_rows)
    assert abs(l_area - 280.0) < 0.1

    md_text = md_p.read_text(encoding="utf-8")
    wm = re.search(r"Image Width:\*\*\s*`([\d.]+)", md_text)
    hm = re.search(r"Image Height:\*\*\s*`([\d.]+)", md_text)
    assert wm and hm
    world_aspect = float(wm.group(1)) / float(hm.group(1))
    import matplotlib.image as mpimg
    img = mpimg.imread(str(png_p))
    px_aspect = img.shape[1] / img.shape[0]
    assert abs(world_aspect - px_aspect) < 0.02


def test_canonical_ease5_invariants_focus_ids_and_single_pass(tmp_path: Path, monkeypatch):
    """Canonical ease5 stays inches+polyface under --units m, Focus IDs stay unique, multi-target extracts once."""
    import ezdxf
    import export_model

    m = RoomModel(units="ft")
    outline = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m.floor(outline, z=0.0, layer="FLOOR")
    m.walls_around(outline, z_bottom=0.0, z_top=20.0, layer="WALLS")
    m.ceiling(outline, z=20.0, layer="CEILING")
    # Put rectangles BEFORE pentagons to reproduce the old Z03/Z04 collision bug
    m.audience([(-15, -35), (15, -35), (15, -20), (-15, -20)], z=0.0, layer="AUDIENCE FLOOR")
    m.audience([(-15, -18), (15, -18), (15, -5), (-15, -5)], z=0.0, layer="AUDIENCE FLOOR")
    m.audience([(-18, -18), (-16, -18), (-16, -5), (-17, -2), (-18, -5)], z=0.0, layer="AUDIENCE FLOOR")
    m.audience([(16, -18), (18, -18), (18, -5), (17, -2), (16, -5)], z=0.0, layer="AUDIENCE FLOOR")

    src = tmp_path / "canon.dxf"
    m.save_dxf(src)

    # --targets ease5 --3dface rejected
    with pytest.raises(ValueError, match="polyface"):
        export_for_target(src, "ease5", out_dir=tmp_path / "bad", force_3dface=True)

    # Mixed export with --units m keeps ease5 in inches ($INSUNITS=1) while secondary target uses m ($INSUNITS=6)
    rc = export_main([str(src), "--targets", "ease5,dxf-3dface", "--units", "m", "--out-dir", str(tmp_path / "mix")])
    assert rc == 0
    ease_doc = ezdxf.readfile(str(tmp_path / "mix" / "canon_ease5.dxf"))
    face_doc = ezdxf.readfile(str(tmp_path / "mix" / "canon_dxf-3dface.dxf"))
    assert int(ease_doc.header.get("$INSUNITS", 0)) == 1
    assert all(e.dxftype() == "POLYLINE" for e in ease_doc.modelspace())
    assert int(face_doc.header.get("$INSUNITS", 0)) == 6

    # Focus 3 IDs must be strictly unique even with mixed rects + decomposed pentagons
    f3_dir = tmp_path / "f3_ids"
    assert export_main([str(src), "--targets", "ease-focus-3", "--out-dir", str(f3_dir)]) == 0
    rows = list(csv.DictReader((f3_dir / "canon_ease_focus_3_zones.csv").open(encoding="utf-8")))
    ids = [r["Zone ID"] for r in rows]
    assert len(ids) == 8  # 2 rects + 2 pentagons x (1 rect + 2 Right Trapezoids)
    assert len(set(ids)) == len(ids)
    assert ids == [f"Z{i:02d}" for i in range(1, 9)]

    # Multi-target CLI calls extract_model_faces exactly ONCE
    calls = {"n": 0}
    orig_extract = export_model.extract_model_faces

    def counting_extract(*args, **kwargs):
        calls["n"] += 1
        return orig_extract(*args, **kwargs)

    monkeypatch.setattr(export_model, "extract_model_faces", counting_extract)
    assert export_main([str(src), "--targets", "fulcrum,jbl,obj,dae", "--out-dir", str(tmp_path / "once")]) == 0
    assert calls["n"] == 1


def test_collada_unique_ids_asset_timestamps_and_focus3_side_balcony_lanes(tmp_path: Path):
    """Verify COLLADA XML validity (unique xs:ID, NCName, created/modified) and Focus 3 side-raked + lateral lanes."""
    m = RoomModel(units="ft")
    o = [(-30, -50), (30, -50), (30, 10), (-30, 10)]
    m.floor(o, z=0.0, layer="0")  # numeric-leading AutoCAD layer name
    m.ceiling(o, z=28.0, layer="CEILING")
    m.walls_around(o, z_bottom=0.0, z_top=28.0, layer="WALLS")

    # Side-facing balcony on house-right (x: 20 -> 30, y: -40 -> -10), raked upward from z=10 at x=20 to z=16 at x=30
    def side_balc_z(x, y):
        return 10.0 + ((x - 20.0) / 10.0) * 6.0

    m.audience([(20, -40), (30, -40), (30, -10), (20, -10)], z=side_balc_z, layer="AUDIENCE SIDE")

    # Two side-by-side main seating blocks + one stepped tier behind house-left block
    m.audience([(-20, -25), (-4, -25), (-4, -10), (-20, -10)], z=0.0, layer="AUDIENCE MAIN")
    m.audience([(-20, -40), (-4, -40), (-4, -25), (-20, -25)], z=2.0, layer="AUDIENCE MAIN")
    m.audience([(4, -25), (20, -25), (20, -10), (4, -10)], z=0.0, layer="AUDIENCE MAIN")

    src = tmp_path / "hall.dxf"
    m.save_dxf(src)

    # 1. COLLADA XML schema checks
    dae_files, _ = export_for_target(src, "dae", out_dir=tmp_path / "dae_out")
    root = ET.parse(str(dae_files[0])).getroot()
    ns = {"c": "http://www.collada.org/2005/11/COLLADASchema"}
    assert root.findtext("c:asset/c:created", default="", namespaces=ns)
    assert root.findtext("c:asset/c:modified", default="", namespaces=ns)
    all_ids = [el.attrib["id"] for el in root.iter() if "id" in el.attrib]
    assert len(all_ids) == len(set(all_ids)), f"Duplicate xs:ID attributes in DAE: {all_ids}"
    for id_val in all_ids:
        assert not id_val[0].isdigit(), f"Invalid XML NCName/xs:ID starting with digit: {id_val!r}"

    # 2. Focus 3 --group-tiers: side-raked balcony + 2 lateral lanes (left 2 tiers merged, right block preserved!)
    f3_dir = tmp_path / "f3_grouped"
    files, _ = export_for_target(src, "ease-focus-3", out_dir=f3_dir, group_tiers=True)
    csv_p = next(p for p in files if p.suffix == ".csv")
    rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))

    side_rows = [r for r in rows if r["Layer"] == "AUDIENCE SIDE"]
    assert len(side_rows) == 1
    assert abs(float(side_rows[0]["Start Z (Floor)"]) - 10.0) < 0.05
    assert abs(float(side_rows[0]["End Z (Floor)"]) - 16.0) < 0.05
    assert float(side_rows[0]["Rake Angle (deg)"]) > 25.0
    assert abs(float(side_rows[0]["Orientation (deg)"]) - 90.0) < 1.0  # -X rotated +90 deg CCW => facing -Y => 90 deg

    main_rows = [r for r in rows if r["Layer"] == "AUDIENCE MAIN"]
    assert len(main_rows) == 2, f"Side-by-side blocks must remain 2 distinct zones, got {main_rows}"
    statuses = sorted(r["Status"] for r in main_rows)
    assert statuses == ["grouped_simplified", "ok"]

    # 3. Focus 3 honors --exclude-audience and --audience-offset-ft
    f3_no_aud = tmp_path / "f3_no_aud"
    files_no_aud, _ = export_for_target(src, "underlay", out_dir=f3_no_aud, exclude_audience=True)
    csv_no_aud = next(p for p in files_no_aud if p.suffix == ".csv")
    assert list(csv.DictReader(csv_no_aud.open(encoding="utf-8"))) == []

    f3_off = tmp_path / "f3_off"
    files_off, _ = export_for_target(src, "underlay", out_dir=f3_off, audience_offset_ft=4.0)
    csv_off = next(p for p in files_off if p.suffix == ".csv")
    off_side = [r for r in csv.DictReader(csv_off.open(encoding="utf-8")) if r["Layer"] == "AUDIENCE SIDE"][0]
    assert abs(float(off_side["Start Z (Floor)"]) - 14.0) < 0.05
    assert abs(float(off_side["End Z (Floor)"]) - 20.0) < 0.05


def test_focus3_rotation_invariance_and_tier_gap_splitting(tmp_path: Path):
    """Focus 3 rotation must preserve width/depth and rotate orientation; group-tiers must split across aisles."""
    m = RoomModel(units="ft")
    o = [(-30, -60), (30, -60), (30, 10), (-30, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=25.0)
    m.walls_around(o, z_bottom=0.0, z_top=25.0)
    # Flat 20 x 40 ft rectangle facing +Y (-90 deg in Focus 3)
    m.audience([(-10, -50), (10, -50), (10, -10), (-10, -10)], z=0.0, layer="AUDIENCE MAIN")
    src = tmp_path / "rot_room.dxf"
    m.save_dxf(src)

    for rot, exp_ori in ((0.0, -90.0), (90.0, 0.0), (180.0, 90.0), (37.0, -53.0)):
        files, _ = export_for_target(
            src, "ease-focus-3", out_dir=tmp_path / f"rot_{int(rot)}", rotate_z_deg=rot
        )
        csv_p = next(p for p in files if p.suffix == ".csv")
        rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
        assert len(rows) == 1
        r = rows[0]
        assert abs(float(r["Front Width"]) - 20.0) < 0.05
        assert abs(float(r["Plan Depth"]) - 40.0) < 0.05
        assert abs(float(r["Orientation (deg)"]) - exp_ori) < 0.5

    # Two same-width seating blocks separated by a 20 ft aisle must stay 2 zones in both ft and m
    mg = RoomModel(units="ft")
    mg.floor(o, z=0.0)
    mg.ceiling(o, z=25.0)
    mg.walls_around(o, z_bottom=0.0, z_top=25.0)
    mg.audience([(-10, -20), (10, -20), (10, -10), (-10, -10)], z=0.0, layer="AUDIENCE MAIN")
    mg.audience([(-10, -50), (10, -50), (10, -40), (-10, -40)], z=0.0, layer="AUDIENCE MAIN")
    gsrc = tmp_path / "gap_room.dxf"
    mg.save_dxf(gsrc)
    for unit in ("ft", "m"):
        files, _ = export_for_target(
            gsrc, "ease-focus-3", out_dir=tmp_path / f"gap_{unit}", units=unit, group_tiers=True
        )
        csv_p = next(p for p in files if p.suffix == ".csv")
        rows = list(csv.DictReader(csv_p.open(encoding="utf-8")))
        assert len(rows) == 2, f"Expected 2 zones split across 20 ft aisle ({unit}), got {rows}"


def test_export_warns_on_ease_reexport_and_notes_missing_audience(tmp_path: Path, capsys):
    """Single-layer EASE re-exports emit a warning; Focus 3 without AUDIENCE* emits a note."""
    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0, layer="DEFAULT  100% REFLECTIVE")
    m.ceiling(o, z=12.0, layer="DEFAULT  100% REFLECTIVE")
    m.walls_around(o, z_bottom=0.0, z_top=12.0, layer="DEFAULT  100% REFLECTIVE")
    src = tmp_path / "ease_reexport.dxf"
    m.save_dxf(src)

    export_for_target(src, "fulcrum", out_dir=tmp_path / "exp_f")
    err1 = capsys.readouterr().err
    assert "pre-EASE canonical" in err1

    export_for_target(src, "ease-focus-3", out_dir=tmp_path / "exp_f3")
    err2 = capsys.readouterr().err
    assert "no AUDIENCE* layers found" in err2


def test_export_dwg_flag_dynamic_import_note_and_remote_failure(tmp_path: Path, monkeypatch, capsys):
    """--dwg implies ease5, rejects incompatible explicit targets, updates import notes, and keeps DXF on ODA error."""
    import export_model as em

    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=12.0)
    m.walls_around(o, z_bottom=0.0, z_top=12.0)
    src = tmp_path / "room.dxf"
    m.save_dxf(src)

    # Incompatible explicit target with --dwg exits 1
    assert export_main([str(src), "--targets", "fulcrum", "--dwg", "--out-dir", str(tmp_path / "bad")]) == 1
    assert "requires the 'ease5' target" in capsys.readouterr().err

    # Dynamic import note reflects overridden units & rotation
    _, jbl_spec = export_for_target(
        src, "jbl", out_dir=tmp_path / "jbl_m", units="m", rotate_z_deg=0.0
    )
    assert "meters" in jbl_spec.import_note
    assert "0 deg Z" in jbl_spec.import_note
    assert "180 deg Z" not in jbl_spec.import_note

    # --dwg without --targets picks ease5; remote ODA RuntimeError keeps DXF and exits 1
    monkeypatch.setattr(em, "convert_dxf_to_dwg", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("remote 503")))
    out_dwg = tmp_path / "dwg_fail"
    assert export_main([str(src), "--dwg", "--out-dir", str(out_dwg)]) == 1
    assert (out_dwg / "room_ease5.dxf").is_file()
    err = capsys.readouterr().err
    assert "remote 503" in err
    assert "DWG conversion failed" in err


def test_fc3_native_export_and_html_worksheet(tmp_path: Path):
    """Native --targets fc3 round-trips cleanly in meters, embeds calibrated PNG, and HTML is offline self-contained."""
    import base64
    import hashlib
    import io
    import uuid

    from PIL import Image

    from fc3_writer import read_fc3

    m = RoomModel(units="ft")
    o = [(-30, -60), (30, -60), (30, 10), (-30, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=30.0)
    m.walls_around(o, z_bottom=0.0, z_top=30.0)

    def rake(x, y):
        return (abs(y) - 4.0) * 0.1

    m.audience([(-20, -44), (20, -44), (20, -4), (-20, -4)], z=rake, layer="AUDIENCE MAIN")

    def balc_z(x, y):
        return 12.0 + ((-35.0 - y) / 20.0) * 4.0

    m.audience([(-25, -55), (25, -55), (15, -35), (-15, -35)], z=balc_z, layer="AUDIENCE BALCONY")
    m.audience([(10, -30), (28, -30), (28, -20), (20, -20), (20, -10), (10, -10)], z=0.0, layer="AUDIENCE LSHAPE")

    src = tmp_path / "hall.dxf"
    m.save_dxf(src)

    # --targets fc3 writes ONLY the .fc3 file
    fc3_dir = tmp_path / "fc3_only"
    assert export_main([str(src), "--targets", "fc3", "--out-dir", str(fc3_dir)]) == 0
    written_files = sorted(p.name for p in fc3_dir.iterdir())
    assert written_files == ["hall_ease_focus_3.fc3"]

    fc3_path = fc3_dir / "hall_ease_focus_3.fc3"
    kv, attachments = read_fc3(fc3_path)

    assert kv["EASEFocusProjectVersion"][1] == "4.0"
    assert kv["Project.SoundSourcesManager.Count"][1] == "0"
    # Main Rectangle + Balcony Trapezoid + 2 decomposed L-shape Rectangles = 4 zones
    assert kv["Project.AudienceZoneManager.Count"][1] == "4"
    assert kv["Project.MappingAudienceAreas.Count"][1] == "4"

    # Collect zones by label prefix / type
    zones = []
    mapped_guids = {
        kv[f"Project.MappingAudienceAreas[{k}].Guid"][1]
        for k in range(int(kv["Project.MappingAudienceAreas.Count"][1]))
    }
    for i in range(4):
        zp = f"Project.AudienceZoneManager.Zone[{i}]"
        zones.append({
            k[len(zp) + 1 :]: v[1] for k, v in kv.items() if k.startswith(zp + ".")
        })
        area_guid_b64 = kv[f"{zp}.Area[0].Guid"][1]
        assert str(uuid.UUID(bytes_le=base64.b64decode(area_guid_b64))) in mapped_guids

    ft_to_m = 0.3048
    rect = next(z for z in zones if "AUDIENCE MAIN" in z["Label"])
    assert rect["Type"] == "Rectangle"
    assert abs(float(rect["Orientation"]) - 0.0) < 1e-4
    assert abs(float(rect["Width"]) - 40.0 * ft_to_m) < 0.02
    assert abs(float(rect["Depth"]) - 40.0 * ft_to_m) < 0.02
    # Rotated +90 deg CCW: canonical (0, -24 ft) -> (+24 ft, 0)
    assert abs(float(rect["X"]) - (24.0 * ft_to_m)) < 0.02
    assert abs(float(rect["Y"]) - 0.0) < 0.02
    assert abs(float(rect["Area[0].Z1"]) - 0.0) < 0.02
    assert abs(float(rect["Area[0].Z2"]) - 4.0 * ft_to_m) < 0.02

    trap = next(z for z in zones if "AUDIENCE BALCONY" in z["Label"])
    assert trap["Type"] == "Trapezoid"
    assert abs(float(trap["Orientation"]) - 0.0) < 1e-4
    assert abs(float(trap["FrontEdge"]) - 30.0 * ft_to_m) < 0.02
    assert abs(float(trap["BackEdge"]) - 50.0 * ft_to_m) < 0.02
    assert abs(float(trap["Depth"]) - 20.0 * ft_to_m) < 0.02
    # Rotated +90 deg CCW: canonical (0, -45 ft) -> (+45 ft, 0)
    assert abs(float(trap["X"]) - (45.0 * ft_to_m)) < 0.02
    assert abs(float(trap["Y"]) - 0.0) < 0.02
    assert abs(float(trap["Area[0].Z1"]) - 12.0 * ft_to_m) < 0.02
    assert abs(float(trap["Area[0].Z2"]) - 16.0 * ft_to_m) < 0.02

    l_zones = [z for z in zones if "AUDIENCE LSHAPE" in z["Label"]]
    assert len(l_zones) == 2
    assert all(z["Type"] == "Rectangle" and abs(float(z["Orientation"])) < 1e-4 for z in l_zones)

    # Verify embedded calibrated PNG attachment & MD5
    assert "Project.LayoutBitmap.RawImage" in attachments
    raw_png = attachments["Project.LayoutBitmap.RawImage"]
    md5_b64 = base64.b64encode(hashlib.md5(raw_png).digest()).decode("ascii")
    assert kv["Project.LayoutBitmap.RawImage.EnclosureMD5"][1] == md5_b64
    with Image.open(io.BytesIO(raw_png)) as im:
        img_w, img_h = im.size
    assert kv["Project.LayoutBitmap.PointA.X"][1] == "0"
    assert kv["Project.LayoutBitmap.PointA.Y"][1] == "0"
    assert kv["Project.LayoutBitmap.PointB.X"][1] == str(img_w)
    assert kv["Project.LayoutBitmap.PointB.Y"][1] == "0"
    assert img_w > 0 and img_h > 0
    assert float(kv["Project.LayoutBitmap.Distance"][1]) > 15.0

    # Verify self-contained interactive HTML worksheet
    ws_dir = tmp_path / "ws"
    assert export_main([str(src), "--targets", "ease-focus-3", "--out-dir", str(ws_dir)]) == 0
    html_text = (ws_dir / "hall_ease_focus_3_worksheet.html").read_text(encoding="utf-8")
    assert "data:image/png;base64," in html_text
    html_no_svg_ns = html_text.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in html_no_svg_ns and "https://" not in html_no_svg_ns
    for zid in ("Z01", "Z02", "Z03", "Z04"):
        assert zid in html_text
    assert "hall_ease_focus_3.fc3" in html_text
    # L-shape corner (28, -30) rotated +90 deg CCW -> (30.0, 28.0)
    assert "30.0" in html_text and "28.0" in html_text


def test_fc3_five_vertex_wing_decomposition_exact_geometry(tmp_path: Path):
    """5-vertex asymmetric wing polygons decompose into non-overlapping Right Trapezoids matching 100% area."""
    from shapely.geometry import Polygon as ShpPolygon
    from shapely.ops import unary_union
    from fc3_writer import read_fc3

    def reconstruct_poly_m(z):
        t = z["Type"]
        ori = math.radians(float(z["Orientation"]))
        d_hat = (math.cos(ori), math.sin(ori))
        l_hat = (-math.sin(ori), math.cos(ori))
        x, y = float(z["X"]), float(z["Y"])
        d = float(z["Depth"])
        if t == "Rectangle":
            w = float(z["Width"])
            pts = [
                (-0.5 * d, -0.5 * w),
                (-0.5 * d, 0.5 * w),
                (0.5 * d, 0.5 * w),
                (0.5 * d, -0.5 * w),
            ]
        elif t == "Right Trapezoid":
            f, b = float(z["FrontEdge"]), float(z["BackEdge"])
            ral = int(z["RightAngleLeft"])
            if ral == 1:
                pts = [(-0.5 * d, 0.0), (-0.5 * d, f), (0.5 * d, b), (0.5 * d, 0.0)]
            else:
                pts = [(-0.5 * d, -f), (-0.5 * d, 0.0), (0.5 * d, 0.0), (0.5 * d, -b)]
        else:
            f, b = float(z["FrontEdge"]), float(z["BackEdge"])
            pts = [(-0.5 * d, -0.5 * f), (-0.5 * d, 0.5 * f), (0.5 * d, 0.5 * b), (0.5 * d, -0.5 * b)]
        return ShpPolygon([(x + u * d_hat[0] + v * l_hat[0], y + u * d_hat[1] + v * l_hat[1]) for u, v in pts])

    left_wing = [(-47.5, -3.5), (-47.5, -24.0), (-30.0, -24.0), (-26.0, -4.0), (-39.0, 5.0)]
    right_wing = [(26.0, -4.0), (30.0, -24.0), (47.5, -24.0), (47.5, -3.5), (39.0, 5.0)]

    m = RoomModel(units="ft")
    o = [(-55, -30), (55, -30), (55, 10), (-55, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=24.0)
    m.walls_around(o, z_bottom=0.0, z_top=24.0)
    m.audience(left_wing, z=0.0, layer="AUDIENCE LEFT")
    m.audience(right_wing, z=0.0, layer="AUDIENCE RIGHT")

    src = tmp_path / "wings.dxf"
    m.save_dxf(src)
    out_dir = tmp_path / "wings_fc3"
    assert export_main([str(src), "--targets", "fc3", "--out-dir", str(out_dir)]) == 0
    kv, _ = read_fc3(out_dir / "wings_ease_focus_3.fc3")

    cnt = int(kv["Project.AudienceZoneManager.Count"][1])
    assert cnt >= 4
    ft_to_m = 0.3048
    reconstructed = []
    for i in range(cnt):
        zp = f"Project.AudienceZoneManager.Zone[{i}]"
        zd = {k[len(zp) + 1 :]: v[1] for k, v in kv.items() if k.startswith(zp + ".")}
        assert abs(float(zd["Orientation"])) < 1e-4
        if zd["Type"] == "Right Trapezoid":
            assert zd["RightAngleLeft"] in ("0", "1")
        reconstructed.append(reconstruct_poly_m(zd))

    # Pairwise zero overlap
    for i in range(len(reconstructed)):
        for j in range(i + 1, len(reconstructed)):
            assert reconstructed[i].intersection(reconstructed[j]).area < 0.01

    # Exact rotated union matches original 2 wings within 0.5%
    target_l = ShpPolygon([(-y * ft_to_m, x * ft_to_m) for x, y in left_wing])
    target_r = ShpPolygon([(-y * ft_to_m, x * ft_to_m) for x, y in right_wing])
    target_union = unary_union([target_l, target_r])
    got_union = unary_union(reconstructed)
    area_err = abs(got_union.area - target_union.area) / target_union.area
    assert area_err < 0.005, f"Wing area error too high: {area_err:.4%}"
    assert got_union.symmetric_difference(target_union).area / target_union.area < 0.01


def test_fc3_wide_right_trapezoid_and_sloped_corner_triangle(tmp_path: Path):
    """Wide asymmetric Right Trapezoid grandstands must not misclassify as tilted symmetric Trapezoids."""
    from shapely.geometry import Polygon as ShpPolygon
    from shapely.ops import unary_union
    from fc3_writer import read_fc3

    def reconstruct_poly_m(z):
        t = z["Type"]
        ori = math.radians(float(z["Orientation"]))
        d_hat = (math.cos(ori), math.sin(ori))
        l_hat = (-math.sin(ori), math.cos(ori))
        x, y = float(z["X"]), float(z["Y"])
        d = float(z["Depth"])
        if t == "Rectangle":
            w = float(z["Width"])
            pts = [(-0.5 * d, -0.5 * w), (-0.5 * d, 0.5 * w), (0.5 * d, 0.5 * w), (0.5 * d, -0.5 * w)]
        elif t == "Right Trapezoid":
            f, b = float(z["FrontEdge"]), float(z["BackEdge"])
            ral = int(z["RightAngleLeft"])
            if ral == 1:
                pts = [(-0.5 * d, 0.0), (-0.5 * d, f), (0.5 * d, b), (0.5 * d, 0.0)]
            else:
                pts = [(-0.5 * d, -f), (-0.5 * d, 0.0), (0.5 * d, 0.0), (0.5 * d, -b)]
        else:
            f, b = float(z["FrontEdge"]), float(z["BackEdge"])
            pts = [(-0.5 * d, -0.5 * f), (-0.5 * d, 0.5 * f), (0.5 * d, 0.5 * b), (0.5 * d, -0.5 * b)]
        return ShpPolygon([(x + u * d_hat[0] + v * l_hat[0], y + u * d_hat[1] + v * l_hat[1]) for u, v in pts])

    # Matches FIU west stand (-205..-125 X, 408 ft front -> 405 ft back, one-sided 3 ft taper) + NW corner triangle
    stand = [(-205.0, 200.0), (-205.0, -205.0), (-125.0, -205.0), (-125.0, 203.0)]
    corner = [(-125.0, 203.0), (-125.0, 280.0), (-205.0, 200.0)]

    def stand_z(x, _y):
        return 6.0 + ((-125.0 - x) / 80.0) * 31.0

    def corner_z(x, y):
        # Plane passing through (-125, 203, 6), (-125, 280, 37), (-205, 200, 37)
        return 6.0 + (31.0 / 77.0) * (y - 203.0) + (31.0 * (1.0 / 80.0 + 3.0 / (77.0 * 80.0))) * (-125.0 - x)

    m = RoomModel(units="ft")
    m.floor([(-220, -220), (0, -220), (0, 300), (-220, 300)], z=0.0, layer="GROUND")
    m.audience(stand, z=stand_z, layer="AUDIENCE STAND")
    m.audience(corner, z=corner_z, layer="AUDIENCE CORNER")

    src = tmp_path / "stadium.dxf"
    m.save_dxf(src)
    out_dir = tmp_path / "stadium_f3"
    assert export_main([str(src), "--targets", "ease-focus-3", "--out-dir", str(out_dir)]) == 0

    rows = list(csv.DictReader((out_dir / "stadium_ease_focus_3_zones.csv").open(encoding="utf-8")))
    stand_rows = [r for r in rows if r["Layer"] == "AUDIENCE STAND"]
    assert len(stand_rows) == 1
    assert stand_rows[0]["Shape"] == "Right Trapezoid"
    assert stand_rows[0]["Status"] == "ok"
    # Canonical stand faces +X (ori=180); rotated +90 CCW faces +Y => ori=-90.0 exactly (no 1.1 deg tilt!)
    assert abs(float(stand_rows[0]["Orientation (deg)"]) - (-90.0)) < 0.05

    corner_rows = [r for r in rows if r["Layer"] == "AUDIENCE CORNER"]
    assert len(corner_rows) == 2
    assert all(r["Shape"] == "Right Trapezoid" for r in corner_rows)

    kv, _ = read_fc3(out_dir / "stadium_ease_focus_3.fc3")
    cnt = int(kv["Project.AudienceZoneManager.Count"][1])
    assert cnt == 3
    polys = []
    for i in range(cnt):
        zp = f"Project.AudienceZoneManager.Zone[{i}]"
        zd = {k[len(zp) + 1 :]: v[1] for k, v in kv.items() if k.startswith(zp + ".")}
        polys.append(reconstruct_poly_m(zd))

    for i in range(len(polys)):
        for j in range(i + 1, len(polys)):
            assert polys[i].intersection(polys[j]).area < 0.5  # <= 0.05m apex clamp on 24m seam

    ft_to_m = 0.3048
    target_union = unary_union([
        ShpPolygon([(-y * ft_to_m, x * ft_to_m) for x, y in stand]),
        ShpPolygon([(-y * ft_to_m, x * ft_to_m) for x, y in corner]),
    ])
    got_union = unary_union(polys)
    sym_diff_ratio = got_union.symmetric_difference(target_union).area / target_union.area
    assert sym_diff_ratio < 0.005, f"Stadium symmetric diff too high: {sym_diff_ratio:.4%}"


def test_focus3_include_layers_horizontal_only(tmp_path: Path):
    """--include-layers adds near-horizontal faces (e.g. FIELD) while skipping vertical and 45-deg inclined faces."""
    from fc3_writer import read_fc3

    m = RoomModel(units="ft")
    m.floor([(-80, -180), (80, -180), (80, 180), (-80, 180)], z=0.0, layer="FIELD")
    # Vertical face on the same layer must be skipped
    m.wall((-80, 180), (80, 180), z_bottom=0.0, z_top=10.0, layer="FIELD", normal=(0.0, -1.0, 0.0))
    # 45-degree sloped fascia on the same layer must also be skipped
    m.face([(-80, 180, 0.0), (80, 180, 0.0), (80, 190, 10.0), (-80, 190, 10.0)], layer="FIELD", normal=(0.0, -1.0, 1.0))
    m.audience([(-140, -150), (-90, -150), (-90, 150), (-140, 150)], z=0.0, layer="AUDIENCE BLEACHERS")

    src = tmp_path / "field_test.dxf"
    m.save_dxf(src)
    out_dir = tmp_path / "out"
    assert export_main([str(src), "--targets", "ease-focus-3", "--include-layers", "field", "--out-dir", str(out_dir)]) == 0

    rows = list(csv.DictReader((out_dir / "field_test_ease_focus_3_zones.csv").open(encoding="utf-8")))
    assert len(rows) == 2
    assert sorted(r["Layer"] for r in rows) == ["AUDIENCE BLEACHERS", "FIELD"]

    kv, _ = read_fc3(out_dir / "field_test_ease_focus_3.fc3")
    assert kv["Project.AudienceZoneManager.Count"][1] == "2"
    labels = [kv[f"Project.AudienceZoneManager.Zone[{i}].Label"][1] for i in range(2)]
    assert any("FIELD" in lbl for lbl in labels)


def test_codex_review_regressions_incomplete_decomp_group_tiers_and_worksheet(tmp_path: Path):
    """Regressions: obtuse slanted triangle falls back honestly, --group-tiers preserves Right Trapezoid anchors, and worksheet exposes anchor + fingerprint."""
    from shapely.geometry import Polygon as ShpPolygon
    from shapely.ops import unary_union
    from fc3_writer import read_fc3

    # 1. Obtuse slanted triangle (0, 0), (10, -10), (20, -10) must never silently lose area
    m1 = RoomModel(units="ft")
    tri = [(0.0, 0.0), (10.0, -10.0), (20.0, -10.0)]
    m1.floor([(-10, -20), (30, -20), (30, 10), (-10, 10)], z=0.0)
    m1.audience(tri, z=0.0, layer="AUDIENCE OBTUSE")
    s1 = tmp_path / "obtuse.dxf"
    m1.save_dxf(s1)
    d1 = tmp_path / "obtuse_out"
    assert export_main([str(s1), "--targets", "ease-focus-3", "--out-dir", str(d1)]) == 0
    rows1 = list(csv.DictReader((d1 / "obtuse_ease_focus_3_zones.csv").open(encoding="utf-8")))
    if any(r["Status"] == "manual_trace_required" for r in rows1):
        # Honest fallback to manual trace!
        assert len(rows1) == 1
        assert rows1[0]["Shape"] == "Custom/Unsupported"
    else:
        # If decomposed, total area must match exact triangle within 2%
        tri_area = ShpPolygon(tri).area
        got_area = sum(
            0.5 * (float(r["Front Width"]) + float(r["Back Width"])) * float(r["Plan Depth"])
            for r in rows1
        )
        assert abs(got_area - tri_area) / tri_area < 0.02

    # 2. Two consecutive Right Trapezoid tiers with --group-tiers must remain standalone with intact anchors & RAL
    m2 = RoomModel(units="ft")
    m2.floor([(-40, -40), (40, -40), (40, 10), (-40, 10)], z=0.0)
    m2.audience([(-20, 0), (0, 0), (5, -10), (-20, -10)], z=0.0, layer="AUDIENCE TIER")
    m2.audience([(-20, -10), (0, -10), (5, -20), (-20, -20)], z=2.0, layer="AUDIENCE TIER")
    s2 = tmp_path / "rt_group.dxf"
    m2.save_dxf(s2)
    d2 = tmp_path / "rt_group_out"
    assert export_main([str(s2), "--targets", "ease-focus-3", "--group-tiers", "--out-dir", str(d2)]) == 0
    kv2, _ = read_fc3(d2 / "rt_group_ease_focus_3.fc3")
    cnt2 = int(kv2["Project.AudienceZoneManager.Count"][1])
    assert cnt2 == 2
    for i in range(cnt2):
        zp = f"Project.AudienceZoneManager.Zone[{i}]"
        assert kv2[f"{zp}.Type"][1] == "Right Trapezoid"
        assert kv2[f"{zp}.RightAngleLeft"][1] == "1"  # canonical X=-20 -> +90 CCW Y=-20 (l_min)
        # Anchor must stay at right-angle edge (Y=-20 ft -> -6.096 m), NOT shift to width center!
        assert abs(float(kv2[f"{zp}.Y"][1]) - (-20.0 * 0.3048)) < 0.05

    # 3. Worksheet HTML includes geometry-scoped storage key fingerprint + Right-Angle Edge Anchor labels
    html_txt = (d2 / "rt_group_ease_focus_3_worksheet.html").read_text(encoding="utf-8")
    assert '"fingerprint":"' in html_txt
    assert "DATA.fingerprint" in html_txt
    assert "Right-Angle Edge Anchor" in html_txt


