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
        "sys.modules.pop('ease_cad', None)\n"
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

    # 3. skp_to_dxf: clean error on missing file and cm/mm --obj-units support
    assert skp_main([str(tmp_path / "nope.obj"), str(tmp_path / "out.dxf")]) == 1
    obj_cm = tmp_path / "tri.obj"
    obj_cm.write_text("v 0 0 0\nv 100 0 0\nv 0 100 0\nf 1 2 3\n", encoding="utf-8")
    assert skp_main([str(obj_cm), str(tmp_path / "tri.dxf"), "--obj-units", "cm"]) == 0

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

