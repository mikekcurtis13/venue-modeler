"""Tests for inspect_cad.py, skp_to_dxf.py, and merge_coplanar.py edge cases."""

from pathlib import Path
import sys

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from inspect_cad import _extract_2d_segments, _format_dimension_text
from merge_coplanar import merge_coplanar
from skp_to_dxf import convert_obj_to_dxf


def test_inspect_cad_mirrored_lwpolyline_wcs():
    """Mirrored LWPOLYLINE (extrusion=(0,0,-1)) must extract WCS X coordinates."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    msp = doc.modelspace()
    msp.add_lwpolyline([(10, 0), (20, 0)], dxfattribs={"layer": "A-WALL", "extrusion": (0, 0, -1)})
    segs = _extract_2d_segments(msp, scale_ft=1.0)
    assert len(segs) == 1
    _, a, b = segs[0]
    # Under extrusion=(0,0,-1), OCS +X maps to WCS -X
    assert abs(a[0] - (-10.0)) < 1e-4
    assert abs(b[0] - (-20.0)) < 1e-4


def test_inspect_cad_dimension_placeholder_expansion():
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    dim = msp.add_linear_dim(base=(0, 5), p1=(0, 0), p2=(240, 0), text="<> CLEAR")
    dim.render()
    formatted = _format_dimension_text(dim.dimension, scale_ft=1.0 / 12.0)
    assert "<>" not in formatted
    assert "20.00 ft" in formatted


def test_obj_multiword_layer_and_concave_face(tmp_path: Path):
    obj = tmp_path / "l_shape.obj"
    obj.write_text(
        "usemtl Acoustic Panel\n"
        "v 0 0 0\n"
        "v 10 0 0\n"
        "v 10 5 0\n"
        "v 5 5 0\n"
        "v 5 10 0\n"
        "v 0 10 0\n"
        "f 1 2 3 4 5 6\n",
        encoding="utf-8",
    )
    out_dxf = tmp_path / "out.dxf"
    n_tris = convert_obj_to_dxf(obj, out_dxf, scale_to_in=12.0)
    assert n_tris == 4
    doc = ezdxf.readfile(str(out_dxf))
    layers = {e.dxf.layer for e in doc.modelspace()}
    assert "ACOUSTIC PANEL" in layers


def test_merge_coplanar_explodes_insert_and_large_offset(tmp_path: Path):
    """INSERT blocks at large offsets (500 ft) must merge cleanly without shattering."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    blk = doc.blocks.new("WALL_BLK")
    blk.add_3dface([(0, 0, 0), (10, 0, 0), (10, 0, 10), (0, 0, 0)], dxfattribs={"layer": "WALLS"})
    blk.add_3dface([(0, 0, 0), (10, 0, 10), (0, 0, 10), (0, 0, 0)], dxfattribs={"layer": "WALLS"})
    doc.modelspace().add_blockref("WALL_BLK", (500, 500, 0))

    raw = tmp_path / "blk.dxf"
    out = tmp_path / "merged.dxf"
    doc.saveas(str(raw))

    stats = merge_coplanar(raw, out, in_units="ft", origin=(500, 500, 0))
    assert stats["input_triangles"] == 2
    assert stats["output_faces"] == 1


def _extract_skill_template() -> str:
    import re

    skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r"#### Starter Template.*?```python\n(.*?)```", skill_md, re.DOTALL)
    assert m is not None, "Starter Template python block not found in SKILL.md"
    return m.group(1)


def test_skill_frontmatter_description_length():
    import re

    skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---", skill_md, re.DOTALL)
    assert m is not None
    fm = m.group(1)
    dm = re.search(r"description:\s*>\n((?:  .*\n)+)", fm)
    assert dm is not None
    desc = " ".join(line.strip() for line in dm.group(1).splitlines())
    assert len(desc) < 1024, f"SKILL.md description is {len(desc)} chars (limit 1024)"
    assert "triangle soup" in desc
    assert "acoustic simulation" in desc


def test_skill_template_project_level_install_and_missing_hint(tmp_path: Path):
    """Template must find project-level .claude/skills/... without env vars and fail cleanly when missing."""
    import os
    import shutil
    import subprocess

    template = _extract_skill_template()

    # Case 1: Project-level install at <project>/.claude/skills/venue-modeler/scripts
    proj = tmp_path / "client_proj"
    skill_scripts = proj / ".claude" / "skills" / "venue-modeler" / "scripts"
    skill_scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "ease_cad.py", skill_scripts / "ease_cad.py")

    work_dir = proj / "Working Files" / "EASE Model"
    work_dir.mkdir(parents=True)
    build_script = work_dir / "build_ease_model.py"
    build_script.write_text(template, encoding="utf-8")

    empty_home = str(tmp_path / "empty_home")
    clean_env = {
        k: v for k, v in os.environ.items()
        if k not in ("EASE_SKILL_DIR", "PYTHONPATH", "HOMEDRIVE", "HOMEPATH")
    }
    clean_env["HOME"] = empty_home
    clean_env["USERPROFILE"] = empty_home

    # Strip editable-install finders/paths so both cases exercise the template's
    # own discovery logic even when venue-modeler is installed via `pip install -e .`.
    runner = (
        "import importlib, os, runpy, sys\n"
        "script_path, repo_scripts = sys.argv[1], os.path.realpath(sys.argv[2])\n"
        "repo_root = os.path.dirname(repo_scripts)\n"
        "sys.path[:] = [\n"
        "    p for p in sys.path\n"
        "    if not p or os.path.realpath(p) not in (repo_scripts, repo_root)\n"
        "]\n"
        "sys.meta_path[:] = [\n"
        "    f for f in sys.meta_path\n"
        "    if not any(\n"
        "        tok in (getattr(f, '__module__', '') + ' ' + type(f).__name__).lower()\n"
        "        for tok in ('editable', 'venue_modeler', 'acoustic_venue_model', 'ease_room_model')\n"
        "    )\n"
        "]\n"
        "for k in list(sys.modules):\n"
        "    if k == 'ease_cad' or k == 'venue_modeler' or k.startswith('venue_modeler.'):\n"
        "        sys.modules.pop(k, None)\n"
        "importlib.invalidate_caches()\n"
        "sys.argv = [script_path]\n"
        "runpy.run_path(script_path, run_name='__main__')\n"
    )

    def _run_template_without_editable(script_path: Path, cwd: Path):
        return subprocess.run(
            [sys.executable, "-c", runner, str(script_path), str(ROOT / "scripts")],
            cwd=str(cwd),
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )

    res_ok = _run_template_without_editable(build_script, work_dir)
    assert res_ok.returncode == 0, f"Template failed in project install:\n{res_ok.stderr}\n{res_ok.stdout}"
    assert (work_dir / "EASE_Model" / "Venue_R1.dxf").is_file()
    assert "m.save_dxf(" in template and 'm.save("EASE_Model/Venue_R1.dwg")' not in template

    # Case 2: Isolated directory with no skill anywhere above it -> clean error, no traceback
    isolated = tmp_path / "nowhere"
    isolated.mkdir()
    iso_script = isolated / "build_ease_model.py"
    iso_script.write_text(template, encoding="utf-8")
    res_fail = _run_template_without_editable(iso_script, isolated)
    assert res_fail.returncode != 0
    assert "Could not find ease_cad.py" in res_fail.stderr
    assert "EASE_SKILL_DIR" in res_fail.stderr
    assert "Traceback" not in res_fail.stderr


def test_toolkit_cli_validation_and_edge_cases(tmp_path: Path, capsys):
    """Cover inspect_cad survey --units / mirrored TEXT, merge_coplanar layer-map, skp_to_dxf, check_model CLI."""
    import json
    import pytest
    from check_model import main as check_model_main
    from ease_cad import RoomModel
    from inspect_cad import main as inspect_main
    from merge_coplanar import _parse_layer_map
    from skp_to_dxf import main as skp_main

    # 1. inspect_cad: survey --units + mirrored TEXT WCS + invalid regex caught cleanly
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 0  # unitless
    msp = doc.modelspace()
    msp.add_line((0, 0), (10, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_text("CLG 18FT", dxfattribs={"layer": "A-ANNO", "insert": (10, 5, 0), "extrusion": (0, 0, -1)})
    dxf_in = tmp_path / "plan.dxf"
    doc.saveas(str(dxf_in))

    assert inspect_main(["survey", str(dxf_in), "--units", "ft"]) == 0
    out_survey = capsys.readouterr().out
    assert "X [0.00, 10.00]" in out_survey

    # Bulged closed LWPOLYLINE with mirrored OCS extrusion=(0,0,-1) must flatten cleanly without AttributeError
    bdoc = ezdxf.new("R2018")
    bdoc.header["$INSUNITS"] = 2  # feet
    bdoc.modelspace().add_lwpolyline(
        [(0, 0, 0, 0, 1.0), (10, 0, 0, 0, 0.0), (10, 10, 0, 0, 0.0)],
        close=True,
        dxfattribs={"layer": "A-WALL", "extrusion": (0, 0, -1)},
    )
    bulged_dxf = tmp_path / "bulged.dxf"
    bdoc.saveas(str(bulged_dxf))
    assert inspect_main(["survey", str(bulged_dxf)]) == 0
    b_survey = capsys.readouterr().out
    assert "X [-10.00, 0.00]" in b_survey
    assert "Y [-5.00, 10.00]" in b_survey
    assert inspect_main(["walls", str(bulged_dxf)]) == 0
    capsys.readouterr()

    assert inspect_main(["text", str(dxf_in), "--units", "ft", "--pattern", "CLG"]) == 0
    out_text = capsys.readouterr().out
    assert "(-10.00, 5.00)" in out_text

    with pytest.raises(SystemExit):
        inspect_main(["text", str(dxf_in), "--pattern", "[invalid"])

    # 2. merge_coplanar: missing JSON layer map & empty RHS must raise ValueError
    with pytest.raises(ValueError, match="not found"):
        _parse_layer_map(str(tmp_path / "missing.json"))
    with pytest.raises(ValueError, match="non-empty"):
        _parse_layer_map("Wall=")
    assert _parse_layer_map("Wall=WALLS,Roof=CEILING") == {"Wall": "WALLS", "Roof": "CEILING"}

    # 3. skp_to_dxf: clean error on missing file, cm/mm --obj-units support, and quoted follow-up command
    assert skp_main([str(tmp_path / "nope.obj"), str(tmp_path / "out.dxf")]) == 1
    obj_cm = tmp_path / "tri.obj"
    obj_cm.write_text("v 0 0 0\nv 100 0 0\nv 0 100 0\nf 1 2 3\n", encoding="utf-8")
    out_spaced = tmp_path / "Raw Venue.dxf"
    assert skp_main([str(obj_cm), str(out_spaced), "--obj-units", "cm"]) == 0
    skp_out = capsys.readouterr().out
    assert f"'{out_spaced}'" in skp_out or f'"{out_spaced}"' in skp_out
    assert "merge_coplanar.py" in skp_out or "venue-modeler merge" in skp_out

    # 4. check_model CLI: --no-preview --html writes HTML-only, and --expect-file alias override works
    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=12.0)
    m.walls_around(o, z_bottom=0.0, z_top=12.0)
    m.prism([(-5, 0), (5, 0), (5, 10), (-5, 10)], z_bottom=0.0, z_top=3.0, layer="STAGE", skip_sides=[2])
    room_p = tmp_path / "cli_room.dxf"
    m.save_dxf(room_p)

    ef = tmp_path / "exp.json"
    ef.write_text(json.dumps({"stage_top": 99.0}), encoding="utf-8")
    html_only = tmp_path / "only.html"
    rc = check_model_main([
        "--no-preview",
        "--html", str(html_only),
        "--expect-file", str(ef),
        "--expect", "stage_height=3.0",
        str(room_p),
    ])
    assert rc == 0
    assert html_only.is_file()
    assert not (tmp_path / "cli_room_preview.png").exists()
    html_text = html_only.read_text(encoding="utf-8")
    assert "cam.pitch = 0.05;" in html_text
    assert 'unitMode === "m" ? " (" + d.toFixed(2) + " ft)"' in html_text


def test_inspect_cad_plot_walls_arc_circle_and_explode_blocks(tmp_path: Path, capsys):
    """Cover inspect_cad plot, walls, --explode-blocks, and ARC/CIRCLE tessellation."""
    from inspect_cad import main as inspect_main

    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    blk = doc.blocks.new("ROOM_VIEW")
    blk.add_line((0, 0), (40, 0), dxfattribs={"layer": "A-WALL"})
    blk.add_arc((20, 0), radius=10.0, start_angle=0.0, end_angle=180.0, dxfattribs={"layer": "A-WALL"})
    blk.add_circle((20, 15), radius=5.0, dxfattribs={"layer": "A-COLS"})
    doc.modelspace().add_blockref("ROOM_VIEW", (10, 5, 0))
    dxf_path = tmp_path / "revit_view.dxf"
    doc.saveas(str(dxf_path))

    # walls with --explode-blocks and layer filter emits CSV header + wall/arc segments
    assert inspect_main(["walls", str(dxf_path), "--explode-blocks", "--layers", "A-WALL"]) == 0
    wall_lines = capsys.readouterr().out.strip().splitlines()
    assert wall_lines[0] == "layer,x0_ft,y0_ft,x1_ft,y1_ft,length_ft"
    assert len(wall_lines) > 5  # line + tessellated arc segments
    assert all(ln.startswith("A-WALL,") for ln in wall_lines[1:])

    # plot writes PNG cleanly with --explode-blocks (includes ARC + CIRCLE)
    out_png = tmp_path / "plan.png"
    assert inspect_main(["plot", str(dxf_path), str(out_png), "--explode-blocks"]) == 0
    assert out_png.is_file() and out_png.stat().st_size > 1000

    # plot returns 1 when no segments match layer filter
    assert inspect_main(["plot", str(dxf_path), str(tmp_path / "empty.png"), "--layers", "NONEXISTENT"]) == 1


def test_merge_coplanar_cli_mesh_polyface_rotate_flip_and_hole(tmp_path: Path, capsys):
    """Cover merge_coplanar main(), MESH/POLYLINE input, --rotate-z, --flip-normals, and holed faces."""
    import numpy as np
    from check_model import _extract_polyface
    from merge_coplanar import main as merge_main

    # 1. MESH + POLYLINE polyface input with --rotate-z 90, --flip-normals, and --layer-map
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    msp = doc.modelspace()
    mesh = msp.add_mesh(dxfattribs={"layer": "RawFloor"})
    with mesh.edit_data() as md:
        md.vertices = [(0, 0, 0), (10, 0, 0), (10, 20, 0), (0, 20, 0)]
        md.faces = [[0, 1, 2, 3]]
    pf = msp.add_polyface(dxfattribs={"layer": "RawWall"})
    pf.append_face([(0, 0, 0), (10, 0, 0), (10, 0, 8), (0, 0, 8)])

    raw_dxf = tmp_path / "raw_mesh.dxf"
    out_dxf = tmp_path / "merged_rot.dxf"
    doc.saveas(str(raw_dxf))

    rc = merge_main([
        str(raw_dxf),
        str(out_dxf),
        "--in-units", "ft",
        "--rotate-z", "90",
        "--flip-normals",
        "--layer-map", "RawFloor=FLOOR,RawWall=WALLS",
    ])
    assert rc == 0
    assert out_dxf.is_file()
    out_doc = ezdxf.readfile(str(out_dxf))
    layers = {e.dxf.layer for e in out_doc.modelspace() if e.dxftype() == "POLYLINE"}
    assert layers == {"FLOOR", "WALLS"}
    # After 90 deg CCW rotation, +X (10 ft = 120 in) maps to +Y (120 in), +Y (20 ft = 240 in) maps to -X (-240 in)
    floor_pf = next(e for e in out_doc.modelspace() if e.dxftype() == "POLYLINE" and e.dxf.layer == "FLOOR")
    ef = _extract_polyface(floor_pf)
    assert ef is not None
    xs = [v[0] for v in ef.vertices]
    ys = [v[1] for v in ef.vertices]
    assert abs(min(xs) - (-240.0)) < 1e-3 and abs(max(xs) - 0.0) < 1e-3
    assert abs(min(ys) - 0.0) < 1e-3 and abs(max(ys) - 120.0) < 1e-3
    # --flip-normals flipped the +Z floor normal to -Z
    assert float(ef.normal[2]) < 0.0

    # 2. Wall with a square interior cutout (holed face) merges into a single polyface with exact net area
    hdoc = ezdxf.new("R2018")
    hdoc.header["$INSUNITS"] = 2
    hmsp = hdoc.modelspace()
    # 10x10 wall on Z=0 with a 4x4 hole from (3,3) to (7,7) decomposed into 4 strips of triangles
    strips = [
        [(0, 0), (10, 0), (10, 3), (0, 3)],
        [(0, 7), (10, 7), (10, 10), (0, 10)],
        [(0, 3), (3, 3), (3, 7), (0, 7)],
        [(7, 3), (10, 3), (10, 7), (7, 7)],
    ]
    for q in strips:
        p0, p1, p2, p3 = [(x, y, 0.0) for x, y in q]
        hmsp.add_3dface([p0, p1, p2, p2], dxfattribs={"layer": "WALLS"})
        hmsp.add_3dface([p0, p2, p3, p3], dxfattribs={"layer": "WALLS"})
    hole_in = tmp_path / "hole_in.dxf"
    hole_out = tmp_path / "hole_out.dxf"
    hdoc.saveas(str(hole_in))
    assert merge_main([str(hole_in), str(hole_out), "--in-units", "ft"]) == 0
    holed_doc = ezdxf.readfile(str(hole_out))
    pfs = [e for e in holed_doc.modelspace() if e.dxftype() == "POLYLINE"]
    assert len(pfs) == 1
    hef = _extract_polyface(pfs[0])
    assert hef is not None
    hv, htris = hef.vertices, hef.triangles
    area_in2 = sum(
        0.5 * float(np.linalg.norm(np.cross(np.array(hv[b]) - np.array(hv[a]), np.array(hv[c]) - np.array(hv[a]))))
        for a, b, c in htris
    )
    # (10*10 - 4*4) ft^2 = 84 ft^2 = 12096 in^2
    assert abs(area_in2 - 84.0 * 144.0) < 1e-2


def test_skp_to_dxf_missing_sdk_and_mirrored_group_winding(tmp_path: Path, monkeypatch):
    """Cover missing SketchUp SDK error and mirrored-group negative-determinant winding flip."""
    import ctypes
    import numpy as np
    import skp_to_dxf

    fake_skp = tmp_path / "venue.skp"
    fake_skp.write_bytes(b"SKP")
    out_dxf = tmp_path / "out.dxf"

    # 1. Missing SDK returns clean exit code 1
    monkeypatch.setattr(skp_to_dxf, "find_sketchup_api", lambda: None)
    assert skp_to_dxf.main([str(fake_skp), str(out_dxf)]) == 1

    # 2. Mocked SketchUp C API with a mirrored group (scale X = -1 -> det = -1) must flip winding
    class _FakeLib:
        def __init__(self):
            for name in (
                "SUInitialize", "SUTerminate", "SUModelCreateFromFile", "SUModelRelease",
                "SUModelGetEntities", "SUEntitiesGetNumFaces", "SUEntitiesGetFaces",
                "SUEntitiesGetNumGroups", "SUEntitiesGetGroups", "SUGroupGetEntities",
                "SUGroupGetTransform", "SUEntitiesGetNumInstances", "SUEntitiesGetInstances",
                "SUComponentInstanceGetDefinition", "SUComponentInstanceGetTransform",
                "SUComponentDefinitionGetEntities", "SUMeshHelperCreate", "SUMeshHelperRelease",
                "SUMeshHelperGetNumVertices", "SUMeshHelperGetNumTriangles",
                "SUMeshHelperGetVertices", "SUMeshHelperGetVertexIndices",
            ):
                setattr(self, name, getattr(self, f"_fn_{name}", self._noop))

        def _noop(self, *args):
            return 0

        def _fn_SUModelCreateFromFile(self, model_ptr, path_bytes):
            model_ptr._obj.value = 100
            return 0

        def _fn_SUModelGetEntities(self, model, ents_ptr):
            ents_ptr._obj.value = 200  # root entities
            return 0

        def _fn_SUEntitiesGetNumFaces(self, ents, count_ptr):
            count_ptr._obj.value = 1 if ents.value == 300 else 0  # face inside mirrored group
            return 0

        def _fn_SUEntitiesGetFaces(self, ents, n, arr, got_ptr):
            arr[0] = 400
            got_ptr._obj.value = 1
            return 0

        def _fn_SUEntitiesGetNumGroups(self, ents, count_ptr):
            count_ptr._obj.value = 1 if ents.value == 200 else 0
            return 0

        def _fn_SUEntitiesGetGroups(self, ents, n, arr, got_ptr):
            arr[0] = 250
            got_ptr._obj.value = 1
            return 0

        def _fn_SUGroupGetEntities(self, grp, ents_ptr):
            ents_ptr._obj.value = 300
            return 0

        def _fn_SUGroupGetTransform(self, grp, tr_ptr):
            # Mirror across X: diag(-1, 1, 1, 1) in column-major order
            mat = [-1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
            for i, v in enumerate(mat):
                tr_ptr._obj.values[i] = v
            return 0

        def _fn_SUEntitiesGetNumInstances(self, ents, count_ptr):
            count_ptr._obj.value = 0
            return 0

        def _fn_SUMeshHelperCreate(self, mesh_ptr, face):
            mesh_ptr._obj.value = 500
            return 0

        def _fn_SUMeshHelperGetNumVertices(self, mesh, nv_ptr):
            nv_ptr._obj.value = 3
            return 0

        def _fn_SUMeshHelperGetNumTriangles(self, mesh, nt_ptr):
            nt_ptr._obj.value = 1
            return 0

        def _fn_SUMeshHelperGetVertices(self, mesh, nv, pts, got_ptr):
            # CCW triangle in XY plane -> +Z normal before mirroring
            coords = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0)]
            for i, (x, y, z) in enumerate(coords):
                pts[i].x, pts[i].y, pts[i].z = x, y, z
            got_ptr._obj.value = 3
            return 0

        def _fn_SUMeshHelperGetVertexIndices(self, mesh, n, idx, got_ptr):
            idx[0], idx[1], idx[2] = 0, 1, 2
            got_ptr._obj.value = 3
            return 0

    fake_api = tmp_path / "SketchUpAPI.so"
    fake_api.write_bytes(b"")
    monkeypatch.setattr(skp_to_dxf, "find_sketchup_api", lambda: fake_api)
    monkeypatch.setattr(skp_to_dxf, "_configure_su_prototypes", lambda lib: None)
    monkeypatch.setattr(ctypes, "CDLL", lambda p: _FakeLib())

    assert skp_to_dxf.main([str(fake_skp), str(out_dxf)]) == 0
    doc = ezdxf.readfile(str(out_dxf))
    faces = list(doc.modelspace().query("3DFACE"))
    assert len(faces) == 1
    p0 = np.array([faces[0].dxf.vtx0.x, faces[0].dxf.vtx0.y, faces[0].dxf.vtx0.z])
    p1 = np.array([faces[0].dxf.vtx1.x, faces[0].dxf.vtx1.y, faces[0].dxf.vtx1.z])
    p2 = np.array([faces[0].dxf.vtx2.x, faces[0].dxf.vtx2.y, faces[0].dxf.vtx2.z])
    # Because winding was flipped for det < 0, the mirrored triangle preserves +Z normal instead of inverting to -Z
    assert np.cross(p1 - p0, p2 - p0)[2] > 0.0


def test_cli_dispatcher_and_no_sys_path_side_effects(tmp_path: Path, capsys):
    """Unified CLI dispatches subcommands cleanly and scripts avoid import-time sys.path.insert."""
    import json
    from cli import main as cli_main
    from ease_cad import RoomModel

    # Help, version, and unknown command handling
    assert cli_main(["--help"]) == 0
    assert "Usage: venue-modeler <command>" in capsys.readouterr().out

    assert cli_main(["--version"]) == 0
    assert "venue-modeler " in capsys.readouterr().out

    assert cli_main(["no-such-cmd"]) == 2
    assert "Unknown command" in capsys.readouterr().err

    # Dispatch `setup --show --json` and `check --no-preview`
    assert cli_main(["setup", "--show", "--json"]) == 0
    cfg = json.loads(capsys.readouterr().out)
    assert "units" in cfg and "default_targets" in cfg

    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=12.0)
    m.walls_around(o, z_bottom=0.0, z_top=12.0)
    room_dxf = tmp_path / "cli_dispatch.dxf"
    m.save_dxf(room_dxf)
    assert cli_main(["check", "--no-preview", str(room_dxf)]) == 0

    # Verify no script under scripts/ mutates sys.path at import time
    for py_file in (ROOT / "scripts").glob("*.py"):
        assert "sys.path.insert" not in py_file.read_text(encoding="utf-8"), (
            f"{py_file.name} still contains sys.path.insert"
        )


def test_angular_dim_obj_up_axis_y_overwrite_and_cli_error_wrapping(tmp_path: Path, capsys):
    """Angular dimensions format as degrees; OBJ --up-axis y rotates Z-up; CLI catches DXFError cleanly."""
    from cli import main as cli_main
    from skp_to_dxf import convert_obj_to_dxf, main as skp_main

    # Angular dimension (dimtype=2) in inch drawing must format in degrees, not feet
    doc = ezdxf.new("R2018")
    msp = doc.modelspace()
    ang = msp.add_angular_dim_2l(
        base=(50, 50),
        line1=((0, 0), (100, 0)),
        line2=((0, 0), (0, 100)),
    )
    ang.render()
    fmt = _format_dimension_text(ang.dimension, scale_ft=1.0 / 12.0)
    assert "90.0°" in fmt
    assert "ft" not in fmt

    # OBJ --up-axis y maps (x, y, z) -> (x, -z, y)
    obj = tmp_path / "yup.obj"
    obj.write_text(
        "o WALL\nv 0 0 0\nv 10 0 0\nv 0 20 0\nf 1 2 3\n",
        encoding="utf-8",
    )
    out_dxf = tmp_path / "yup.dxf"
    assert convert_obj_to_dxf(obj, out_dxf, scale_to_in=1.0, up_axis="y") == 1
    face = next(iter(ezdxf.readfile(str(out_dxf)).modelspace()))
    pts = [tuple(round(v, 3) for v in (p.x, p.y, p.z)) for p in (face.dxf.vtx0, face.dxf.vtx1, face.dxf.vtx2)]
    assert pts == [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 0.0, 20.0)]

    # skp_to_dxf refuses to overwrite its input
    assert skp_main([str(obj), str(obj)]) == 1
    assert "Refusing to overwrite" in capsys.readouterr().err

    # CLI wrapper catches corrupt DXF cleanly with exit 1 and no traceback
    bad_dxf = tmp_path / "bad.dxf"
    bad_dxf.write_text("NOT DXF", encoding="utf-8")
    assert cli_main(["inspect", "survey", str(bad_dxf)]) == 1
    assert "ERROR:" in capsys.readouterr().err




