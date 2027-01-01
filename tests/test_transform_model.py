"""Tests for scripts/transform_model.py (lossless origin shift, rotate, mirror/flip, and .xld sync)."""

from pathlib import Path
import sys

import ezdxf
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "examples"))

from build_example_room import build_example
from check_model import _extract_polyface, check_model
from cli import main as cli_main
from transform_model import _reverse_face_record, main as transform_main, transform_model
from xld import FT_TO_M, Speaker, analyze_speakers, read_xld, write_xld


def test_reverse_face_record_preserves_hidden_edge_visibility():
    """Reversing 3- and 4-vertex DXF face records must preserve exact hidden-edge signs."""
    # Triangle [1, -2, 3]: edges 1->2 (vis), 2->3 (hidden), 3->1 (vis)
    # Reversed [3, 2, 1]: edges 3->2 (hidden -> -3), 2->1 (vis -> +2), 1->3 (vis -> +1)
    assert _reverse_face_record([1, -2, 3, 0]) == [-3, 2, 1]
    # Reversing twice restores the exact same cyclic edge visibility
    rev2 = _reverse_face_record(_reverse_face_record([1, -2, 3, 0]))
    assert rev2 == [1, -2, 3]

    # Quad [1, 2, -3, 4]: edges 1->2 (T), 2->3 (T), 3->4 (F), 4->1 (T)
    # Reversed [4, 3, 2, 1]: 4->3 (F -> -4), 3->2 (T -> +3), 2->1 (T -> +2), 1->4 (T -> +1)
    assert _reverse_face_record([1, 2, -3, 4]) == [-4, 3, 2, 1]
    assert _reverse_face_record(_reverse_face_record([1, 2, -3, 4])) == [1, 2, -3, 4]

    # Repeated-vertex triangular record [1, 2, 3, 3] deduplicates cleanly
    assert _reverse_face_record([1, 2, 3, 3]) == [3, 2, 1]
    # Closing-edge sign preserved on slot 3, degenerate slot 2 ignored, non-trailing repeats handled
    assert _reverse_face_record([1, 2, 3, -3]) == [3, 2, -1]
    assert _reverse_face_record([1, 2, -3, 3]) == [3, 2, 1]
    assert _reverse_face_record([1, 2, 3, 1]) == [3, 2, 1]
    assert _reverse_face_record([1, 1, 2, 3]) == [3, 2, 1]


def test_origin_translate_and_presets_preserve_topology_and_qa(tmp_path: Path):
    """Origin shifts and semantic presets preserve polyface count, volume, and pass check_model."""
    src = build_example(tmp_path)
    base_rep = check_model(src)
    assert base_rep.passed

    # 1. Explicit --translate (+10, +25, +5) ft
    shifted = tmp_path / "shifted.dxf"
    stats = transform_model(src, shifted, translate=(10.0, 25.0, 5.0))
    assert stats["polyfaces"] == base_rep.face_count
    assert stats["winding_reversed"] is False
    rep_s = check_model(shifted)
    assert rep_s.passed, rep_s.errors
    assert rep_s.face_count == base_rep.face_count
    assert abs(rep_s.bbox_ft["x"][0] - (base_rep.bbox_ft["x"][0] + 10.0)) < 1e-3
    assert abs(rep_s.bbox_ft["y"][0] - (base_rep.bbox_ft["y"][0] + 25.0)) < 1e-3
    assert abs(rep_s.bbox_ft["z"][0] - (base_rep.bbox_ft["z"][0] + 5.0)) < 1e-3

    # 2. --origin-preset downstage-center restores canonical origin and signed volume exactly!
    restored = tmp_path / "restored.dxf"
    transform_model(shifted, restored, origin_preset="downstage-center")
    rep_r = check_model(restored)
    assert rep_r.passed, rep_r.errors
    assert abs(rep_r.volume_ft3 - base_rep.volume_ft3) < 1.0
    for axis in ("x", "y", "z"):
        assert abs(rep_r.bbox_ft[axis][0] - base_rep.bbox_ft[axis][0]) < 1e-3
        assert abs(rep_r.bbox_ft[axis][1] - base_rep.bbox_ft[axis][1]) < 1e-3

    # 3. --origin-preset center-floor centers X and Y around 0 with min_z == 0
    centered = tmp_path / "centered.dxf"
    transform_model(shifted, centered, origin_preset="center-floor")
    rep_c = check_model(centered)
    assert rep_c.passed, rep_c.errors
    assert abs(rep_c.bbox_ft["x"][0] + rep_c.bbox_ft["x"][1]) < 1e-3
    assert abs(rep_c.bbox_ft["y"][0] + rep_c.bbox_ft["y"][1]) < 1e-3
    assert abs(rep_c.bbox_ft["z"][0]) < 1e-3

    # 4. --origin-preset min-z shifts only Z to 0, leaving X and Y unchanged
    minz = tmp_path / "minz.dxf"
    transform_model(shifted, minz, origin_preset="min-z")
    rep_z = check_model(minz)
    assert rep_z.passed, rep_z.errors
    assert abs(rep_z.bbox_ft["x"][0] - rep_s.bbox_ft["x"][0]) < 1e-3
    assert abs(rep_z.bbox_ft["y"][0] - rep_s.bbox_ft["y"][0]) < 1e-3
    assert abs(rep_z.bbox_ft["z"][0]) < 1e-3


@pytest.mark.parametrize(
    "kwargs,expect_rev",
    [
        ({"rotate_z_deg": 90.0}, False),
        ({"rotate_z_deg": 180.0}, False),
        ({"mirror_x": True}, True),
        ({"mirror_y": True}, True),
        ({"swap_xy": True}, True),
        ({"mirror_x": True, "mirror_y": True}, False),  # double reflection -> det = +1
        ({"mirror_x": True, "rotate_z_deg": 90.0}, True),
    ],
)
def test_rotation_and_reflections_pass_closed_shell_qa(tmp_path: Path, kwargs, expect_rev: bool):
    """Rotations and single/double reflections preserve closed-shell inward normals and volume."""
    src = build_example(tmp_path)
    base_rep = check_model(src)
    assert base_rep.passed

    out = tmp_path / "xformed.dxf"
    stats = transform_model(src, out, **kwargs)
    assert stats["winding_reversed"] is expect_rev
    assert stats["polyfaces"] == base_rep.face_count

    rep = check_model(out)
    assert rep.passed, f"QA failed for {kwargs}: {rep.errors}"
    assert rep.open_edges == 0
    assert rep.flipped_edges == 0
    assert rep.overlapping_faces == 0
    assert rep.face_count == base_rep.face_count
    assert abs(rep.volume_ft3 - base_rep.volume_ft3) < 1.0


def test_flip_normals_and_unit_conversion(tmp_path: Path):
    """--flip-normals inverts face normals and --in-units ft scales cleanly to canonical inches."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    pf = doc.modelspace().add_polyface(dxfattribs={"layer": "FLOOR"})
    pf.append_face([(0, 0, 0), (10, 0, 0), (10, 20, 0), (0, 20, 0)])  # +Z normal
    src_ft = tmp_path / "floor_ft.dxf"
    doc.saveas(str(src_ft))

    out_in = tmp_path / "floor_in.dxf"
    stats = transform_model(src_ft, out_in, flip_normals=True)
    assert stats["winding_reversed"] is True

    out_doc = ezdxf.readfile(str(out_in))
    assert out_doc.header["$INSUNITS"] == 1  # canonical inches
    out_pf = next(e for e in out_doc.modelspace() if e.dxftype() == "POLYLINE")
    ef = _extract_polyface(out_pf)
    assert ef is not None
    xs = [v[0] for v in ef.vertices]
    ys = [v[1] for v in ef.vertices]
    assert abs(max(xs) - 120.0) < 1e-3
    assert abs(max(ys) - 240.0) < 1e-3
    assert float(ef.normal[2]) < 0.0  # flipped from +Z to -Z


def test_xld_lockstep_sync_origin_rotate_and_mirror(tmp_path: Path):
    """Loudspeakers in .xld stay inside room and hit AUDIENCE face after shift, rotate, and mirror."""
    src_room = build_example(tmp_path)

    # Create two speakers inside the example room (x in [-25,25], y in [-60,18], z in [0,18..24]):
    # 1. House-right main aimed toward audience at (0, -30, 0) with roll +15 deg, phase=180, watts=500
    # 2. Straight-down fill over audience at (0, -25, 16)
    spks = [
        Speaker(
            label="MAIN_R",
            speaker="TEST_BOX",
            x_m=10.0 * FT_TO_M,
            y_m=-2.0 * FT_TO_M,
            z_m=14.0 * FT_TO_M,
            ver_deg=-25.0,
            hor_deg=-15.0,
            rot_deg=15.0,
            delay_ms=1.5,
            gains_db=[-3.0] * 21,
            phase=180,
            watts=500.0,
        ),
        Speaker(
            label="DOWNFILL",
            speaker="TEST_CEIL",
            x_m=0.0,
            y_m=-25.0 * FT_TO_M,
            z_m=16.0 * FT_TO_M,
            ver_deg=-90.0,
            hor_deg=30.0,
            rot_deg=0.0,
        ),
    ]
    xld_in = tmp_path / "speakers.xld"
    write_xld(spks, xld_in)

    # Sanity: both speakers are inside the original room and hit AUDIENCE
    base_analysis = analyze_speakers(read_xld(xld_in), model_path=src_room)
    assert all(r["inside_room"] == "YES" for r in base_analysis), base_analysis
    assert all(r["audience_hit"] == "AUDIENCE" for r in base_analysis), base_analysis

    # Transform BOTH room and speakers: shift origin + mirror X + rotate Z +90 deg
    room_out = tmp_path / "room_xformed.dxf"
    xld_out = tmp_path / "speakers_xformed.xld"
    rc = cli_main([
        "transform",
        str(src_room),
        str(room_out),
        "--origin", "5,-10,0",
        "--mirror-x",
        "--rotate-z", "90",
        "--xld", str(xld_in),
        "--xld-out", str(xld_out),
    ])
    assert rc == 0
    assert room_out.is_file() and xld_out.is_file()
    assert check_model(room_out).passed

    spks_new = read_xld(xld_out)
    assert len(spks_new) == 2
    main_r = next(s for s in spks_new if s.label == "MAIN_R")
    down = next(s for s in spks_new if s.label == "DOWNFILL")

    # Verify exact transformed coordinates for MAIN_R:
    # orig = (10, -2, 14) ft -> shift by (-5, +10, 0) -> (5, 8, 14)
    # -> mirror_x -> (-5, 8, 14) -> rotate_z(+90): (x'=-y, y'=x) -> (-8, -5, 14) ft
    assert abs(main_r.x_ft - (-8.0)) < 1e-2
    assert abs(main_r.y_ft - (-5.0)) < 1e-2
    assert abs(main_r.z_ft - 14.0) < 1e-2
    # Odd reflection flips roll sign (+15 -> -15) and preserves metadata
    assert abs(main_r.rot_deg - (-15.0)) < 1e-2
    assert main_r.phase == 180
    assert abs(main_r.watts - 500.0) < 1e-3
    assert abs(main_r.gains_db[0] - (-3.0)) < 1e-3
    # Straight-down speaker stays ver=-90
    assert abs(down.ver_deg - (-90.0)) < 1e-2

    # Critical lockstep check: transformed speakers MUST still be inside transformed room & hit AUDIENCE!
    new_analysis = analyze_speakers(spks_new, model_path=room_out)
    assert all(r["inside_room"] == "YES" for r in new_analysis), new_analysis
    assert all(r["audience_hit"] == "AUDIENCE" for r in new_analysis), new_analysis


def test_transform_cli_error_handling(tmp_path: Path):
    """Conflicting shift options and missing files return clean non-zero exit codes."""
    src = build_example(tmp_path)
    out = tmp_path / "out.dxf"

    # Combining --origin and --translate fails cleanly
    assert transform_main([str(src), str(out), "--origin", "1,2,3", "--translate", "1,2,3"]) == 1
    # Missing input file fails cleanly
    assert transform_main([str(tmp_path / "missing.dxf"), str(out)]) == 1
    # Missing .xld file fails cleanly AND writes zero output files
    assert transform_main([str(src), str(out), "--xld", str(tmp_path / "missing.xld")]) == 1
    assert not out.exists()

    # Refusing to overwrite input model (direct or same-stem DWG)
    assert transform_main([str(src), str(src)]) == 1
    assert transform_main([str(src), str(src.with_suffix(".dwg"))]) == 1

    # Cross-output collision: --xld-out colliding with model input or model output is rejected
    xld_in = tmp_path / "spk.xld"
    xld_in.write_text('"LengthUnit","Meter"\n"Label","M1"\n"Speaker","Box-10"\n"Position",0,0,5\n', encoding="utf-8")
    assert transform_main([str(src), str(out), "--xld", str(xld_in), "--xld-out", str(src)]) == 1
    assert transform_main([str(src), str(out), "--xld", str(xld_in), "--xld-out", str(out)]) == 1


def test_transform_remote_oda_failure_preserves_dxf(tmp_path: Path, monkeypatch):
    """When DWG conversion fails with RuntimeError and require_dwg=False, transformed DXF is still saved."""
    import transform_model as tm

    src = build_example(tmp_path)
    out_dwg = tmp_path / "shifted.dwg"
    monkeypatch.setattr(tm, "convert_dxf_to_dwg", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("remote boom")))
    res = transform_model(src, out_dwg, translate=(1.0, 2.0, 0.0))
    assert res["dwg_path"] is None
    assert Path(res["dxf_path"]).is_file()



def test_transform_3dface_bit3_large_coords_r2018_presets_and_mixed_entities(tmp_path: Path):
    """Cover 3DFACE bit-3 closing edge, large-coord quad preservation, R2010->R2018, presets, and mixed rejection."""
    # 1. Triangular 3DFACE with invisible=8 (closing edge p2->p0), plus 1|8 and 2|8
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 1
    msp = doc.modelspace()
    msp.add_3dface([(0, 0, 0), (10, 0, 0), (0, 10, 0), (0, 10, 0)], dxfattribs={"layer": "WALLS", "invisible": 8})
    msp.add_3dface([(20, 0, 0), (30, 0, 0), (20, 10, 0), (20, 10, 0)], dxfattribs={"layer": "WALLS", "invisible": 1 | 8})
    msp.add_3dface([(40, 0, 0), (50, 0, 0), (40, 10, 0), (40, 10, 0)], dxfattribs={"layer": "WALLS", "invisible": 2 | 8})
    tri_src = tmp_path / "tri_r2010.dxf"
    doc.saveas(str(tri_src))

    tri_out = tmp_path / "tri_mir.dxf"
    transform_model(tri_src, tri_out, mirror_x=True)
    reloaded = ezdxf.readfile(str(tri_out))
    assert reloaded.dxfversion == "AC1032"  # upgraded R2010 -> R2018
    flags = [int(e.dxf.get("invisible", 0)) for e in reloaded.modelspace()]
    # bit 0 (1) and bit 1 (2) swap; bit 3 (8) stays bit 3 (8)
    assert flags == [8, 2 | 8, 1 | 8]

    # Double mirror restores original flags
    tri_out2 = tmp_path / "tri_mir2.dxf"
    transform_model(tri_out, tri_out2, mirror_x=True)
    flags2 = [int(e.dxf.get("invisible", 0)) for e in ezdxf.readfile(str(tri_out2)).modelspace()]
    assert flags2 == [8, 1 | 8, 2 | 8]

    # 2. Large-coordinate 1-inch-wide quad at X=1,000,000 in must not collapse under mirror_x
    qdoc = ezdxf.new("R2018")
    qdoc.header["$INSUNITS"] = 1
    x0 = 1_000_000.0
    qdoc.modelspace().add_3dface(
        [(x0, 0, 0), (x0 + 1.0, 0, 0), (x0 + 1.0, 10.0, 0), (x0, 10.0, 0)],
        dxfattribs={"layer": "FLOOR"},
    )
    qsrc = tmp_path / "large_quad.dxf"
    qdoc.saveas(str(qsrc))
    qout = tmp_path / "large_quad_mir.dxf"
    transform_model(qsrc, qout, mirror_x=True)
    qf = next(iter(ezdxf.readfile(str(qout)).modelspace()))
    assert not qf.dxf.vtx2.isclose(qf.dxf.vtx3, abs_tol=1e-6)
    p0 = np.array([qf.dxf.vtx0.x, qf.dxf.vtx0.y, qf.dxf.vtx0.z])
    p1 = np.array([qf.dxf.vtx1.x, qf.dxf.vtx1.y, qf.dxf.vtx1.z])
    p2 = np.array([qf.dxf.vtx2.x, qf.dxf.vtx2.y, qf.dxf.vtx2.z])
    p3 = np.array([qf.dxf.vtx3.x, qf.dxf.vtx3.y, qf.dxf.vtx3.z])
    area = 0.5 * (np.linalg.norm(np.cross(p1 - p0, p2 - p0)) + np.linalg.norm(np.cross(p2 - p0, p3 - p0)))
    assert abs(area - 10.0) < 1e-4

    # 3. Mixed-entity model rejected cleanly
    mdoc = ezdxf.new("R2018")
    mdoc.header["$INSUNITS"] = 2
    pf = mdoc.modelspace().add_polyface(dxfattribs={"layer": "FLOOR"})
    pf.append_face([(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)])
    mdoc.modelspace().add_line((0, 0, 0), (10, 0, 0))
    msrc = tmp_path / "mixed.dxf"
    mdoc.saveas(str(msrc))
    with pytest.raises(ValueError, match="unsupported non-mesh entities"):
        transform_model(msrc, tmp_path / "mixed_out.dxf")

    # 4. Offset stage (downstage-center uses stage midpoint X) & pit below FLOOR (min-z uses global min Z)
    pdoc = ezdxf.new("R2018")
    pdoc.header["$INSUNITS"] = 2  # feet
    pf_floor = pdoc.modelspace().add_polyface(dxfattribs={"layer": "FLOOR"})
    pf_floor.append_face([(-30, -20, 0), (30, -20, 0), (30, 20, 0), (-30, 20, 0)])
    pf_stage = pdoc.modelspace().add_polyface(dxfattribs={"layer": "STAGE"})
    pf_stage.append_face([(0, 10, 3), (20, 10, 3), (20, 20, 3), (0, 20, 3)])
    pf_pit = pdoc.modelspace().add_polyface(dxfattribs={"layer": "PIT"})
    pf_pit.append_face([(-5, 0, -6), (5, 0, -6), (5, 8, -6), (-5, 8, -6)])
    psrc = tmp_path / "offset_pit.dxf"
    pdoc.saveas(str(psrc))

    ds_stats = transform_model(psrc, tmp_path / "ds_out.dxf", origin_preset="downstage-center")
    # Stage X spans [0, 20] ft -> midpoint X = 10 ft -> shift_ft[0] = -10 ft
    assert abs(ds_stats["shift_ft"][0] - (-10.0)) < 1e-4

    mz_stats = transform_model(psrc, tmp_path / "mz_out.dxf", origin_preset="min-z")
    # Orchestra pit min Z is -6 ft -> shift_ft[2] = +6 ft
    assert abs(mz_stats["shift_ft"][2] - 6.0) < 1e-4
