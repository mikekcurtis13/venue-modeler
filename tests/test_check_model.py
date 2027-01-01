"""Tests for check_model.py QA diagnostics and preview colour rules."""

from pathlib import Path
import sys

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from check_model import check_model, diff_models, layer_color, main as check_model_main
from ease_cad import RoomModel


def test_exact_box_volume_and_pass(tmp_path: Path):
    m = RoomModel(units="ft")
    outline = [(-20, -40), (20, -40), (20, 10), (-20, 10)]  # 40 x 50 ft
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=20.0)
    m.walls_around(outline, z_bottom=0.0, z_top=20.0)
    p = tmp_path / "box.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert rep.passed
    assert rep.volume_ft3 is not None
    assert abs(rep.volume_ft3 - 40000.0) < 2.0
    assert "exact" in rep.volume_note


def test_open_roof_fails_indoor_passes_outdoor(tmp_path: Path):
    m = RoomModel(units="ft")
    outline = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m.floor(outline, z=0.0)
    m.walls_around(outline, z_bottom=0.0, z_top=20.0)
    p = tmp_path / "open.dxf"
    m.save_dxf(p)

    indoor = check_model(p, outdoor=False)
    assert not indoor.passed
    assert indoor.open_edges > 0
    assert len(indoor.defects["open_edges"]) == indoor.open_edges

    outdoor = check_model(p, outdoor=True)
    assert outdoor.passed
    # Outdoor venues intentionally allow open edges -> suppress open-edge defect list
    assert outdoor.defects["open_edges"] == []
    assert outdoor.volume_status == "na"


def test_flipped_wall_detected_and_volume_flagged_unreliable(tmp_path: Path):
    m = RoomModel(units="ft")
    outline = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=10.0)
    # 3 walls inward, 1 wall intentionally flipped outward
    m.wall((-10, -10), (10, -10), 0.0, 10.0, normal=(0, 1, 0))
    m.wall((10, -10), (10, 10), 0.0, 10.0, normal=(-1, 0, 0))
    m.wall((10, 10), (-10, 10), 0.0, 10.0, normal=(0, -1, 0))
    m.wall((-10, 10), (-10, -10), 0.0, 10.0, normal=(-1, 0, 0))  # FLIPPED!
    p = tmp_path / "flipped.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert not rep.passed
    assert rep.flipped_edges == 4
    assert len(rep.defects["flipped_edges"]) == 4
    assert rep.volume_status == "unreliable"
    assert "UNRELIABLE" in rep.volume_note


def test_3dface_rejected(tmp_path: Path):
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    doc.modelspace().add_3dface([(0, 0, 0), (120, 0, 0), (120, 120, 0), (0, 120, 0)], dxfattribs={"layer": "FLOOR"})
    p = tmp_path / "soup.dxf"
    doc.saveas(str(p))

    rep = check_model(p)
    assert not rep.passed
    assert rep.three_d_face_count == 1


def test_floor_and_glass_colors_are_distinct():
    assert layer_color("FLOOR") != layer_color("GLASS")


def test_seam_crack_of_012_in_is_rejected(tmp_path: Path):
    """A wall raised 0.01 ft (0.12 in) off the floor must fail QA as open edges."""
    m = RoomModel(units="ft")
    outline = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=10.0)
    m.walls_around(outline, z_bottom=0.01, z_top=10.0)  # 0.12 in gap at floor
    p = tmp_path / "crack.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert not rep.passed
    assert rep.open_edges > 0


def test_coplanar_glass_over_solid_wall_is_rejected(tmp_path: Path):
    """Placing GLASS directly on top of a solid WALLS face must fail overlap detection."""
    m = RoomModel(units="ft")
    outline = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=10.0)
    m.walls_around(outline, z_bottom=0.0, z_top=10.0)
    # Duplicate coplanar glass overlapping right wall (x=10)
    m.face([(10, -5, 2), (10, 5, 2), (10, 5, 8), (10, -5, 8)], layer="GLASS", normal=(-1, 0, 0))
    p = tmp_path / "overlap.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert not rep.passed
    assert rep.overlapping_faces >= 1
    assert len(rep.defects["overlaps"]) == rep.overlapping_faces
    assert rep.volume_status == "unreliable"
    ov = rep.defects["overlaps"][0]
    assert abs(ov["area_ft2"] - 60.0) < 0.1
    # representative_point() must lie strictly inside the glass window on x = 10
    assert abs(ov["point_ft"][0] - 10.0) < 1e-4
    assert -5.0 <= ov["point_ft"][1] <= 5.0
    assert 2.0 <= ov["point_ft"][2] <= 8.0


def test_non_manifold_three_face_edge_is_rejected(tmp_path: Path):
    """An edge shared by 3 faces must be flagged as non-manifold."""
    m = RoomModel(units="ft")
    outline = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=10.0)
    m.walls_around(outline, z_bottom=0.0, z_top=10.0)
    # Add an extra internal baffle sharing the exact top/bottom edges of x=10 wall
    m.wall((-10, -10), (10, -10), 0.0, 10.0, layer="WALLS", normal=(0, 1, 0))
    p = tmp_path / "nonmanifold.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert not rep.passed
    assert rep.non_manifold_edges > 0
    assert len(rep.defects["non_manifold_edges"]) == rep.non_manifold_edges
    assert all(d["face_count"] >= 3 for d in rep.defects["non_manifold_edges"])


def test_non_planar_reports_worst_vertex_and_consistent_face_index(tmp_path: Path):
    """Non-planar defect reports worst warped vertex and shares face_index space with audience faces."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    msp = doc.modelspace()

    # Face #0: audience face first so structural index != extracted face index
    pf0 = msp.add_polyface(dxfattribs={"layer": "AUDIENCE"})
    pf0.append_face([(0, 0, 0), (120, 0, 0), (120, 120, 0), (0, 120, 0)])

    # Face #1: warped structural wall with corner (120, 0, 12) raised 12 in (1 ft) out of plane
    pf1 = msp.add_polyface(dxfattribs={"layer": "WALLS"})
    pf1.append_face([(0, 0, 0), (120, 0, 12), (120, 120, 0), (0, 120, 0)])

    p = tmp_path / "warped.dxf"
    doc.saveas(str(p))

    rep = check_model(p)
    assert not rep.passed
    assert rep.non_planar_faces == 1
    d = rep.defects["non_planar"][0]
    assert d["face_index"] == 1
    assert d["layer"] == "WALLS"
    assert d["max_err_in"] > 1.0
    # Worst vertex must be one of the 4 quad corners in feet
    corners_ft = {(0.0, 0.0, 0.0), (10.0, 0.0, 1.0), (10.0, 10.0, 0.0), (0.0, 10.0, 0.0)}
    wv = tuple(round(c, 4) for c in d["worst_vertex_ft"])
    assert wv in corners_ft


def test_overlapping_closed_shells_mark_volume_unreliable_and_suppress_diff(tmp_path: Path):
    """Two closed overlapping boxes must not report exact volume or produce a volume diff."""
    m1 = RoomModel(units="ft")
    o1 = [(0, 0), (10, 0), (10, 10), (0, 10)]
    m1.floor(o1, z=0.0)
    m1.ceiling(o1, z=10.0)
    m1.walls_around(o1, z_bottom=0.0, z_top=10.0)
    p_clean = tmp_path / "clean.dxf"
    m1.save_dxf(p_clean)

    # Second box overlaps first along x=[5,10] (coplanar floor/ceiling/side walls)
    o2 = [(5, 0), (15, 0), (15, 10), (5, 10)]
    m1.floor(o2, z=0.0)
    m1.ceiling(o2, z=10.0)
    m1.walls_around(o2, z_bottom=0.0, z_top=10.0)
    p_overlap = tmp_path / "overlap_boxes.dxf"
    m1.save_dxf(p_overlap)

    r_clean = check_model(p_clean)
    r_ov = check_model(p_overlap)
    assert r_ov.overlapping_faces >= 1
    assert r_ov.volume_status == "unreliable"
    assert "UNRELIABLE" in r_ov.volume_note
    d = diff_models(r_clean, r_ov)
    assert d["status_transition"] == "PASS -> FAIL"
    assert d["volume_delta_ft3"] is None
    assert "unreliable" in d["volume_diff_note"]


def test_concave_l_shaped_overlap_point_lies_inside_overlap(tmp_path: Path):
    """For a concave L-shaped overlap, representative_point must stay inside the L, not in its cutout."""
    from shapely.geometry import Point, Polygon

    m = RoomModel(units="ft")
    # Wall at x=0 spanning y=[0,10], z=[0,10]
    m.face([(0, 0, 0), (0, 10, 0), (0, 10, 10), (0, 0, 10)], layer="WALLS", normal=(1, 0, 0))
    # Concave L-shaped glass on x=0: cutout is y=[2,10], z=[2,10] so centroid (3.67, 3.67) is OUTSIDE the L
    l_pts = [(0, 0, 0), (0, 10, 0), (0, 10, 2), (0, 2, 2), (0, 2, 10), (0, 0, 10)]
    m.face(l_pts, layer="GLASS", normal=(1, 0, 0))
    p = tmp_path / "l_overlap.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert rep.overlapping_faces == 1
    pt = rep.defects["overlaps"][0]["point_ft"]
    l_poly = Polygon([(0, 0), (10, 0), (10, 2), (2, 2), (2, 10), (0, 10)])
    assert abs(pt[0]) < 1e-4
    assert l_poly.contains(Point(pt[1], pt[2]))


def test_preview_renders_with_vertical_and_horizontal_defect_overlays(tmp_path: Path):
    """Preview PNG renders cleanly when open and flipped edges (including vertical edges) are present."""
    m = RoomModel(units="ft")
    outline = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(outline, z=0.0)
    # Missing ceiling (horizontal open edges) + one flipped wall (vertical flipped edges)
    m.wall((-10, -10), (10, -10), 0.0, 10.0, normal=(0, 1, 0))
    m.wall((10, -10), (10, 10), 0.0, 10.0, normal=(-1, 0, 0))
    m.wall((10, 10), (-10, 10), 0.0, 10.0, normal=(0, -1, 0))
    m.wall((-10, 10), (-10, -10), 0.0, 10.0, normal=(-1, 0, 0))  # flipped
    p = tmp_path / "defective.dxf"
    preview = tmp_path / "defective_preview.png"
    m.save_dxf(p)

    rep = check_model(p, preview_path=preview)
    assert not rep.passed
    assert preview.is_file() and preview.stat().st_size > 1000


def test_diff_models_exact_layers_bbox_and_status(tmp_path: Path):
    """diff_models reports layer count deltas, bbox shifts, exact volume delta, and status transitions."""
    # R1: 40 x 50 x 20 box (40,000 ft^3)
    m1 = RoomModel(units="ft")
    o1 = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m1.floor(o1, z=0.0)
    m1.ceiling(o1, z=20.0)
    m1.walls_around(o1, z_bottom=0.0, z_top=20.0)
    p1 = tmp_path / "r1.dxf"
    m1.save_dxf(p1)

    # R2: same layer counts for shell, raised ceiling +5 ft (50,000 ft^3), plus AUDIENCE face
    m2 = RoomModel(units="ft")
    o2 = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m2.floor(o2, z=0.0)
    m2.ceiling(o2, z=25.0)
    m2.walls_around(o2, z_bottom=0.0, z_top=25.0)
    m2.audience([(-18, -38), (18, -38), (18, 0), (-18, 0)], z=0.0)
    p2 = tmp_path / "r2.dxf"
    m2.save_dxf(p2)

    d = diff_models(check_model(p1), check_model(p2))
    assert d["status_transition"] == "PASS -> PASS"
    assert d["added_layers"] == ["AUDIENCE"]
    assert d["removed_layers"] == []
    assert "WALLS" in d["unchanged_count_layers"]
    assert abs(d["bbox_deltas_ft"]["z_max"] - 5.0) < 1e-3
    assert abs(d["volume_delta_ft3"] - 10000.0) < 5.0
    assert abs(d["volume_delta_pct"] - 25.0) < 0.1


def test_diff_models_suppresses_approximate_and_invalid_units(tmp_path: Path):
    """Approximate (resting stage) and invalid-unit models suppress unreliable deltas."""
    # Exact box vs box with resting stage (approximate volume)
    m1 = RoomModel(units="ft")
    outline = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m1.floor(outline, z=0.0)
    m1.ceiling(outline, z=20.0)
    m1.walls_around(outline, z_bottom=0.0, z_top=20.0)
    p1 = tmp_path / "exact.dxf"
    m1.save_dxf(p1)

    m2 = RoomModel(units="ft")
    m2.floor(outline, z=0.0)
    m2.ceiling(outline, z=20.0)
    m2.walls_around(outline, z_bottom=0.0, z_top=20.0)
    m2.prism([(-15, 0), (15, 0), (15, 10), (-15, 10)], z_bottom=0.0, z_top=3.0, layer="STAGE", skip_sides=[2])
    p2 = tmp_path / "with_stage.dxf"
    m2.save_dxf(p2)

    r1 = check_model(p1)
    r2 = check_model(p2)
    assert r2.volume_status == "approximate"
    d_approx = diff_models(r1, r2)
    assert d_approx["volume_delta_ft3"] is None
    assert "approximate" in d_approx["volume_diff_note"]

    # Bad units suppresses bbox & volume deltas
    doc = ezdxf.readfile(str(p1))
    doc.header["$INSUNITS"] = 6  # meters (invalid for EASE)
    p_bad = tmp_path / "bad_units.dxf"
    doc.saveas(str(p_bad))
    d_bad = diff_models(check_model(p_bad), r1)
    assert d_bad["status_transition"] == "FAIL -> PASS"
    assert d_bad["bbox_deltas_ft"] is None
    assert d_bad["volume_delta_ft3"] is None


def test_cli_json_with_diff_and_missing_baseline_exits_2(tmp_path: Path, capsys):
    import json
    import pytest

    m = RoomModel(units="ft")
    outline = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=12.0)
    m.walls_around(outline, z_bottom=0.0, z_top=12.0)
    p1 = tmp_path / "v1.dxf"
    p2 = tmp_path / "v2.dxf"
    m.save_dxf(p1)
    m.save_dxf(p2)

    rc = check_model_main([str(p2), "--diff", str(p1), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True
    assert payload["units_ok"] is True
    assert "defects" in payload
    assert payload["diff"]["status_transition"] == "PASS -> PASS"
    assert payload["diff"]["volume_delta_ft3"] == 0.0

    # Invalid $INSUNITS must emit units_ok=False in JSON output
    bad_units = ezdxf.readfile(str(p2))
    bad_units.header["$INSUNITS"] = 6
    p_bad_u = tmp_path / "bad_u_json.dxf"
    bad_units.saveas(str(p_bad_u))
    assert check_model_main([str(p_bad_u), "--json"]) == 1
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["units_ok"] is False

    # Missing baseline triggers parser.error -> SystemExit(2)
    with pytest.raises(SystemExit) as exc:
        check_model_main([str(p2), "--diff", str(tmp_path / "does_not_exist.dxf"), "--no-preview"])
    assert exc.value.code == 2

    # Failing current model returns exit code 1 and prints text-mode Defect locations + Revision Diff
    m_open = RoomModel(units="ft")
    m_open.floor(outline, z=0.0)
    m_open.walls_around(outline, z_bottom=0.0, z_top=12.0)
    p_open = tmp_path / "open.dxf"
    m_open.save_dxf(p_open)

    rc_fail = check_model_main([str(p_open), "--diff", str(p1), "--no-preview"])
    assert rc_fail == 1
    txt = capsys.readouterr().out
    assert "Defect locations (ft):" in txt
    assert "Open edges:" in txt
    assert "=== Revision Diff ===" in txt
    assert "PASS -> FAIL" in txt

    # Outdoor diff reports N/A (outdoor) volume note
    d_out = diff_models(check_model(p_open, outdoor=True), check_model(p_open, outdoor=True))
    assert d_out["volume_delta_ft3"] is None
    assert "outdoor" in d_out["volume_diff_note"]

    # Empty DXF suppresses bbox deltas
    empty_doc = ezdxf.new("R2018")
    empty_doc.header["$INSUNITS"] = 1
    p_empty = tmp_path / "empty.dxf"
    empty_doc.saveas(str(p_empty))
    d_empty = diff_models(check_model(p_empty), check_model(p1))
    assert d_empty["bbox_deltas_ft"] is None
    assert d_empty["volume_delta_ft3"] is None


def test_expect_dimensions_sanity_receipt_and_errors(tmp_path: Path, capsys):
    import json
    import pytest

    m = RoomModel(units="ft")
    outline = [(-25, -60), (25, -60), (25, 18), (-25, 18)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=20.0)
    m.walls_around(outline, z_bottom=0.0, z_top=20.0)
    m.prism([(-20, 0), (20, 0), (20, 18), (-20, 18)], z_bottom=0.0, z_top=3.0, layer="STAGE", skip_sides=[2])
    m.audience([(-22, -56), (22, -56), (22, -4), (-22, -4)], z=0.0)
    p = tmp_path / "hall.dxf"
    m.save_dxf(p)

    # Matching expectations PASS + print Sanity Receipt
    rc = check_model_main([
        str(p),
        "--expect", "width=50,depth=78,house_depth=60,stage_depth=18,stage_height=3,ceiling_max=20",
        "--no-preview",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "=== Sanity Receipt ===" in out
    assert "6/6 PASSED" in out

    # Mismatch FAILS with exit code 1 and appears in JSON
    rc_bad = check_model_main([str(p), "--expect", "width=40", "--json"])
    assert rc_bad == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is False
    assert payload["measured_dims_ft"]["width"] == pytest.approx(50.0, abs=0.05)
    assert payload["dimension_checks"][0]["passed"] is False

    # Conflicting aliases, unknown keys, negative tol, NaN -> exit code 2
    for bad_args in (
        ["--expect", "stage_height=3,stage_top=3"],
        ["--expect", "bogus_dim=10"],
        ["--expect", "width=nan"],
        ["--expect-tol", "-0.5"],
        ["--no-preview", "--html", ""],
    ):
        with pytest.raises(SystemExit) as exc:
            check_model_main([str(p), *bad_args, "--no-preview"])
        assert exc.value.code == 2

    # height and ceiling_max can be checked simultaneously when floor is elevated
    m_elev = RoomModel(units="ft")
    m_elev.floor(outline, z=5.0)
    m_elev.ceiling(outline, z=29.0)
    m_elev.walls_around(outline, z_bottom=5.0, z_top=29.0)
    p_elev = tmp_path / "elevated.dxf"
    m_elev.save_dxf(p_elev)
    assert check_model_main([str(p_elev), "--expect", "height=24,ceiling_max=29", "--no-preview"]) == 0
    capsys.readouterr()

    # Missing STAGE layer requested via --expect fails cleanly
    m_nostage = RoomModel(units="ft")
    m_nostage.floor(outline, z=0.0)
    m_nostage.ceiling(outline, z=20.0)
    m_nostage.walls_around(outline, z_bottom=0.0, z_top=20.0)
    p_ns = tmp_path / "nostage.dxf"
    m_nostage.save_dxf(p_ns)
    rep_ns = check_model(p_ns, expected_dims={"stage_height": 3.0})
    assert not rep_ns.passed
    assert "unavailable" in rep_ns.dimension_checks[0]["message"]

    # Invalid $INSUNITS suppresses measured_dims_ft and fails --expect
    bad_doc = ezdxf.readfile(str(p))
    bad_doc.header["$INSUNITS"] = 6
    p_badu = tmp_path / "meters.dxf"
    bad_doc.saveas(str(p_badu))
    rep_bu = check_model(p_badu, expected_dims={"width": 50.0})
    assert not rep_bu.passed
    assert rep_bu.measured_dims_ft["width"] is None


def test_contextual_sanity_warnings_and_outdoor(tmp_path: Path):
    # Tiny indoor room + audience above ceiling triggers warnings
    m = RoomModel(units="ft")
    o = [(-3, -3), (3, -3), (3, 3), (-3, 3)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=6.0)
    m.walls_around(o, z_bottom=0.0, z_top=6.0)
    m.audience([(-2, -2), (2, -2), (2, 2), (-2, 2)], z=8.0)
    p = tmp_path / "tiny.dxf"
    m.save_dxf(p)

    rep = check_model(p)
    assert rep.passed  # heuristic warnings never fail QA
    joined = "\n".join(rep.warnings)
    assert "ceiling max" in joined
    assert "room width" in joined
    assert "exceeds ceiling" in joined

    # Outdoor venue skips indoor ceiling and aspect-ratio warnings
    m_out = RoomModel(units="ft")
    oo = [(-10, -200), (10, -200), (10, 0), (-10, 0)]  # 10:1 aspect ratio
    m_out.floor(oo, z=0.0)
    m_out.walls_around(oo, z_bottom=0.0, z_top=20.0)
    p_out = tmp_path / "outdoor_strip.dxf"
    m_out.save_dxf(p_out)
    rep_out = check_model(p_out, outdoor=True)
    assert rep_out.passed
    assert all("aspect ratio" not in w and "ceiling" not in w for w in rep_out.warnings)


def test_cli_flag_precedence_and_html_viewer_safety(tmp_path: Path):
    import json
    import re

    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=12.0)
    m.walls_around(o, z_bottom=0.0, z_top=12.0)
    import os

    # Filename with special/HTML characters via CLI (Windows forbids '<' and '>' in filenames)
    evil_name = "room'&_alert(1).dxf" if os.name == "nt" else "room<img onerror=alert(1)>.dxf"
    p_evil = tmp_path / evil_name
    m.save_dxf(p_evil)

    html_out = tmp_path / "evil_viewer.html"
    rc = check_model_main([str(p_evil), "--json", "--html", str(html_out), "--expect", "width=99"])
    assert rc == 1
    assert html_out.is_file()
    raw_html = html_out.read_text(encoding="utf-8")

    # Zero external CDN URLs in <script> or <link>
    assert not re.search(r"<(script|link)[^>]+https?://", raw_html, re.IGNORECASE)
    # Raw HTML tags must NOT appear unescaped inside JSON block
    jm = re.search(r'<script id="model-data" type="application/json">(.*?)</script>', raw_html, re.DOTALL)
    assert jm is not None
    payload = json.loads(jm.group(1))
    assert payload["title"] == evil_name
    assert payload["qa"]["passed"] is False  # badge matches final --expect failure!
    assert "<img" not in jm.group(1).lower()
    assert "&" not in jm.group(1)

    # Also test literal </script> breakout via render_html_viewer(title=...)
    from check_model import extract_model_faces
    from viewer_html import render_html_viewer
    faces, _, _ = extract_model_faces(p_evil)
    rep_evil = check_model(p_evil, expected_dims={"width": 99.0})
    xss_title = "room</script><script>alert(1)</script>"
    xss_html_path = render_html_viewer(faces, rep_evil, tmp_path / "xss.html", title=xss_title)
    xss_raw = xss_html_path.read_text(encoding="utf-8")
    jm2 = re.search(r'<script id="model-data" type="application/json">(.*?)</script>', xss_raw, re.DOTALL)
    assert jm2 is not None
    assert "</script>" not in jm2.group(1).lower()
    assert json.loads(jm2.group(1))["title"] == xss_title

    # Check flag precedence: default creates both, --no-html skips HTML, --no-preview skips both
    p_std = tmp_path / "std.dxf"
    m.save_dxf(p_std)
    check_model_main([str(p_std)])
    assert (tmp_path / "std_preview.png").is_file()
    assert (tmp_path / "std_viewer.html").is_file()

    (tmp_path / "std_preview.png").unlink()
    (tmp_path / "std_viewer.html").unlink()
    check_model_main([str(p_std), "--no-html"])
    assert (tmp_path / "std_preview.png").is_file()
    assert not (tmp_path / "std_viewer.html").is_file()

    (tmp_path / "std_preview.png").unlink()
    check_model_main([str(p_std), "--no-preview"])
    assert not (tmp_path / "std_preview.png").is_file()
    assert not (tmp_path / "std_viewer.html").is_file()


def test_diff_reports_layer_area_and_bbox_when_face_counts_match(tmp_path: Path):
    """Changing panel inset size without changing face count must appear in diff_models."""
    from check_model import diff_models

    def build_room(panel_w: float, out_path: Path):
        m = RoomModel(units="ft")
        outline = [(-20, -20), (20, -20), (20, 20), (-20, 20)]
        m.floor(outline, z=0.0, layer="FLOOR")
        m.ceiling(outline, z=15.0, layer="CEILING")
        m.wall_with_bands(
            (20, -20), (20, 20), 0.0, 15.0,
            bands=[(5.0, 5.0 + panel_w, 4.0, 8.0, "ACOUSTIC PANEL")],
            layer="WALLS",
            normal=(-1, 0, 0),
        )
        m.walls_around([(-20, -20), (20, -20), (20, 20), (-20, 20)], 0.0, 15.0, layer="WALLS", skip_edges=[1])
        m.save_dxf(out_path)

    p1 = tmp_path / "r1.dxf"
    p2 = tmp_path / "r2.dxf"
    build_room(10.0, p1)
    build_room(20.0, p2)

    r1 = check_model(p1)
    r2 = check_model(p2)
    diff = diff_models(r1, r2)
    assert diff["face_count_delta"] == 0
    assert diff["layer_count_deltas"]["ACOUSTIC PANEL"]["delta"] == 0
    assert "ACOUSTIC PANEL" in diff["changed_geometry_layers"]
    ad = diff["layer_area_deltas_ft2"]["ACOUSTIC PANEL"]
    assert abs(ad["baseline"] - 40.0) < 0.1
    assert abs(ad["current"] - 80.0) < 0.1
    assert abs(ad["delta"] - 40.0) < 0.1


def test_malformed_polyface_fails_qa_strictly(tmp_path: Path):
    """A corrupt polyface with out-of-range face index must fail QA with handle/layer error."""
    import ezdxf

    m = RoomModel(units="ft")
    outline = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=20.0)
    m.walls_around(outline, z_bottom=0.0, z_top=20.0)
    p = tmp_path / "corrupt.dxf"
    m.save_dxf(p)

    doc = ezdxf.readfile(str(p))
    msp = doc.modelspace()
    bad = msp.add_polyface(dxfattribs={"layer": "BAD_PANEL"})
    bad.append_vertices([(0, 0, 0), (12, 0, 0), (12, 12, 0)])
    # Corrupt face record referencing out-of-range vertex index 99
    rec = bad._new_compound_entity(
        "VERTEX",
        dxfattribs={
            "flags": 128,
            "location": (0, 0, 0),
            "vtx0": 1,
            "vtx1": 2,
            "vtx2": 99,
            "vtx3": 0,
        },
    )
    bad.vertices.append(rec)
    doc.saveas(str(p))

    rep = check_model(p)
    assert not rep.passed
    assert any("BAD_PANEL" in e and "handle=" in e for e in rep.errors)


def test_viewer_normal_arrow_interior_and_safe_title_substitution(tmp_path: Path):
    """Normal arrow on concave U-shape starts inside polygon; __MODEL_JSON__ in title is safe."""
    from shapely.geometry import Point, Polygon
    from viewer_html import _build_viewer_payload, render_html_viewer
    from check_model import extract_model_faces

    m = RoomModel(units="ft")
    # U-shaped cap whose arithmetic mean lies in the empty notch!
    u_pts = [(-10, 0), (-6, 0), (-6, 8), (6, 8), (6, 0), (10, 0), (10, 10), (-10, 10)]
    m.floor(u_pts, z=0.0, layer="FOH")
    p = tmp_path / "ushape.dxf"
    m.save_dxf(p)

    faces, _, _ = extract_model_faces(p)
    rep = check_model(p, outdoor=True)
    payload = _build_viewer_payload(faces, rep, "Test __MODEL_JSON__ Venue")
    normals = payload["layers"][0]["normals"]
    origin_xy = (normals[0], normals[1])
    assert Polygon(u_pts).covers(Point(origin_xy)), f"Arrow origin {origin_xy} outside U-shape!"

    html_out = tmp_path / "safe.html"
    render_html_viewer(faces, rep, html_out, title="Test __MODEL_JSON__ Venue")
    txt = html_out.read_text(encoding="utf-8")
    assert "<title>Test __MODEL_JSON__ Venue</title>" in txt
    assert 'id="btn-toggle-layers"' in txt
    assert 'id="btn-toggle-qa"' in txt
    assert 'id="btn-external"' in txt


def test_single_file_viewer_server_isolates_html_only(tmp_path: Path):
    """_create_single_file_server serves only target HTML, 404s siblings, and safely handles /open-external."""
    import json
    import threading
    import urllib.error
    import urllib.request
    from viewer_html import _create_single_file_server

    html_file = tmp_path / "Room Model_viewer.html"
    sibling_file = tmp_path / "secret.txt"
    html_bytes = b"<!DOCTYPE html><html><title>OK</title></html>"
    html_file.write_bytes(html_bytes)
    sibling_file.write_text("do not expose", encoding="utf-8")

    opened = []
    server, url = _create_single_file_server(
        html_file,
        host="127.0.0.1",
        port=0,
        open_fn=lambda u: opened.append(u),
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            assert resp.status == 200
            assert "text/html" in resp.headers.get("Content-Type", "")
            assert resp.read() == html_bytes

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == html_bytes

        for bad_path in ("/secret.txt", "/../secret.txt", "/favicon.ico"):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{bad_path}", timeout=5)
                raise AssertionError(f"Expected 404 for {bad_path}")
            except urllib.error.HTTPError as exc:
                assert exc.code == 404

        # Valid POST /open-external invokes open_fn with viewer URL
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/open-external",
            data=b"",
            headers={"Origin": f"http://127.0.0.1:{port}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read())["ok"] is True
        assert opened == [url]

        # Foreign Origin rejected with 403
        bad_origin = urllib.request.Request(
            f"http://127.0.0.1:{port}/open-external",
            data=b"",
            headers={"Origin": "https://evil.example"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_origin, timeout=5)
            raise AssertionError("Expected 403 for foreign Origin")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        # Missing Origin header must also be rejected with 403
        no_origin = urllib.request.Request(
            f"http://127.0.0.1:{port}/open-external",
            data=b"",
            method="POST",
        )
        try:
            urllib.request.urlopen(no_origin, timeout=5)
            raise AssertionError("Expected 403 when Origin header is omitted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        # Unknown POST path -> 404
        bad_post = urllib.request.Request(f"http://127.0.0.1:{port}/other", data=b"", method="POST")
        try:
            urllib.request.urlopen(bad_post, timeout=5)
            raise AssertionError("Expected 404 for /other")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_translated_room_preserves_volume_and_orientation(tmp_path: Path):
    """Large translations must not distort volume or cause false outward-normal errors."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_example_room", ROOT / "examples" / "build_example_room.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    build_example = mod.build_example
    from transform_model import transform_model

    src = build_example(tmp_path)
    base = check_model(src)
    assert base.passed and not base.inverted_shell

    for shift in ((0.0, 0.0, 400.0), (1000.0, -500.0, 400.0)):
        out = tmp_path / f"shifted_{int(shift[0])}_{int(shift[2])}.dxf"
        transform_model(src, out, translate=shift)
        rep = check_model(out)
        assert rep.passed, f"Failed for shift {shift}: {rep.errors}"
        assert not rep.inverted_shell
        assert rep.volume_ft3 is not None and base.volume_ft3 is not None
        assert abs(rep.volume_ft3 - base.volume_ft3) < 1.0

    # Flipping normals on the translated room must still be caught as inverted
    flipped = tmp_path / "flipped_high.dxf"
    transform_model(src, flipped, translate=(0.0, 0.0, 400.0), flip_normals=True)
    rep_flip = check_model(flipped)
    assert not rep_flip.passed
    assert rep_flip.inverted_shell


def test_outdoor_non_manifold_advisory_ease_reexport_and_empty_bbox(tmp_path: Path, capsys):
    """Outdoor mode treats non-manifold edges as warnings; EASE re-exports warn; 3DFACE-only bbox_ft is null."""
    import json

    # 1. Non-manifold edge (exterior parapet rising off wall/roof seam) fails indoor, warns outdoor
    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=10.0)
    m.walls_around(o, z_bottom=0.0, z_top=10.0)
    m.wall((-10, -10), (10, -10), 10.0, 15.0, layer="PARAPET", normal=(0, 1, 0))
    p_nm = tmp_path / "nm.dxf"
    m.save_dxf(p_nm)

    rep_in = check_model(p_nm, outdoor=False)
    assert not rep_in.passed
    assert rep_in.non_manifold_edges > 0
    assert any("non-manifold" in e for e in rep_in.errors)

    rep_out = check_model(p_nm, outdoor=True)
    assert rep_out.passed, rep_out.errors
    assert rep_out.non_manifold_edges > 0
    assert len(rep_out.defects["non_manifold_edges"]) == rep_out.non_manifold_edges
    assert any("non-manifold" in w and "--outdoor" in w for w in rep_out.warnings)

    # 2. Single-layer EASE 5 re-export warning
    me = RoomModel(units="ft")
    me.floor(o, z=0.0, layer="DEFAULT  100% REFLECTIVE")
    me.ceiling(o, z=10.0, layer="DEFAULT  100% REFLECTIVE")
    me.walls_around(o, z_bottom=0.0, z_top=10.0, layer="DEFAULT  100% REFLECTIVE")
    p_ease = tmp_path / "ease_reexport.dxf"
    me.save_dxf(p_ease)
    rep_e = check_model(p_ease)
    assert any("pre-EASE canonical" in w for w in rep_e.warnings)

    # 3. 3DFACE-only DXF -> JSON bbox_ft=null and 'venue-modeler merge' hint
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    doc.modelspace().add_3dface([(0, 0, 0), (12, 0, 0), (12, 12, 0), (0, 12, 0)])
    p_3df = tmp_path / "only_3dface.dxf"
    doc.saveas(str(p_3df))
    assert check_model_main([str(p_3df), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["bbox_ft"] is None
    assert any("venue-modeler merge" in e for e in payload["errors"])
    assert check_model_main([str(p_3df), "--no-preview"]) == 1
    assert "Extents:    N/A (no polyface surfaces)" in capsys.readouterr().out


def test_check_overwrite_guards_stale_preview_corrupt_dxf_and_viewer_touch(tmp_path: Path, capsys):
    """Guard against overwriting inputs, stale previews on 0-face FAIL, corrupt DXF tracebacks, and verify viewer touch/framing."""
    import shutil
    import subprocess
    import re
    from viewer_html import render_html_viewer, main as viewer_main

    m = RoomModel(units="ft")
    o = [(-10, -10), (10, -10), (10, 10), (-10, 10)]
    m.floor(o, z=0.0)
    m.ceiling(o, z=12.0)
    m.walls_around(o, z_bottom=0.0, z_top=12.0)
    room_dxf = tmp_path / "room.dxf"
    m.save_dxf(room_dxf)
    orig_bytes = room_dxf.read_bytes()

    # Overwrite guards
    assert check_model_main([str(room_dxf), "--html", str(room_dxf), "--no-preview"]) == 1
    assert "Refusing to overwrite" in capsys.readouterr().err
    assert room_dxf.read_bytes() == orig_bytes

    same_out = tmp_path / "out.png"
    assert check_model_main([str(room_dxf), "--preview", str(same_out), "--html", str(same_out)]) == 1
    assert "same path" in capsys.readouterr().err

    # Stale preview/HTML files must NOT be printed on a 0-face FAIL run
    stale_png = tmp_path / "empty_preview.png"
    stale_html = tmp_path / "empty_viewer.html"
    stale_png.write_bytes(b"stale")
    stale_html.write_text("stale", encoding="utf-8")
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    doc.modelspace().add_3dface([(0, 0, 0), (12, 0, 0), (12, 12, 0), (0, 12, 0)])
    empty_dxf = tmp_path / "empty.dxf"
    doc.saveas(str(empty_dxf))
    assert check_model_main([str(empty_dxf)]) == 1
    out_txt = capsys.readouterr().out
    assert "Preview:" not in out_txt
    assert "HTML view:" not in out_txt

    # Corrupt DXF exits 1 cleanly without traceback
    bad_dxf = tmp_path / "corrupt.dxf"
    bad_dxf.write_text("NOT A VALID DXF FILE", encoding="utf-8")
    assert check_model_main([str(bad_dxf), "--no-preview"]) == 1
    assert "ERROR:" in capsys.readouterr().err

    # Viewer HTML includes touch controls, Pointer Events, aspect-aware framing, dblclick guard, and valid JS
    html_out = tmp_path / "room_viewer.html"
    rep = check_model(room_dxf, preview_path=tmp_path / "room_preview.png", html_path=html_out)
    assert rep.passed
    html_text = html_out.read_text(encoding="utf-8")
    assert "touch-action: none" in html_text
    assert 'addEventListener("pointerdown"' in html_text
    assert "aspectScale" in html_text
    assert "if (!measureMode) setPreset" in html_text
    node = shutil.which("node")
    if node:
        scripts = re.findall(r"<script(?![^>]*application/json)[^>]*>(.*?)</script>", html_text, re.DOTALL)
        assert scripts
        js_file = tmp_path / "viewer_touch.js"
        js_file.write_text(scripts[0], encoding="utf-8")
        res = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"Viewer JS syntax error:\n{res.stderr}"

    # Positional argument accepted by viewer CLI (and conflicting --serve rejected)
    import pytest
    with pytest.raises(SystemExit):
        viewer_main([str(html_out), "--serve", str(stale_html)])
    assert viewer_main([str(tmp_path / "nonexistent_viewer.html")]) == 1
    assert "ERROR:" in capsys.readouterr().err

