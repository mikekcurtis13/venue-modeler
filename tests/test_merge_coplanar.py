"""Tests for merge_coplanar.py triangle-soup consolidation."""

from pathlib import Path
import sys

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from check_model import check_model
from merge_coplanar import merge_coplanar


def test_merge_3dface_box_with_units_origin_and_layer_map(tmp_path: Path):
    # Create a 3DFACE triangle-soup 20x30x12 ft box shifted to (100, 200, 0) ft
    # with inward-pointing normals
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    msp = doc.modelspace()

    ox, oy, oz = 100.0, 200.0, 0.0
    x0, x1 = ox - 10.0, ox + 10.0
    y0, y1 = oy - 30.0, oy + 0.0
    z0, z1 = oz, oz + 12.0

    def add_quad_as_2_tris(pts, layer):
        # 2 coplanar 3DFACE triangles
        msp.add_3dface([pts[0], pts[1], pts[2], pts[2]], dxfattribs={"layer": layer})
        msp.add_3dface([pts[0], pts[2], pts[3], pts[3]], dxfattribs={"layer": layer})

    # Inward-facing quads
    add_quad_as_2_tris([(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)], "Arch_Floor")  # +Z
    add_quad_as_2_tris([(x0, y0, z1), (x0, y1, z1), (x1, y1, z1), (x1, y0, z1)], "Arch_Roof")   # -Z
    add_quad_as_2_tris([(x0, y0, z0), (x0, y0, z1), (x1, y0, z1), (x1, y0, z0)], "Arch_Wall")   # +Y
    add_quad_as_2_tris([(x1, y1, z0), (x1, y1, z1), (x0, y1, z1), (x0, y1, z0)], "Arch_Wall")   # -Y
    add_quad_as_2_tris([(x0, y1, z0), (x0, y1, z1), (x0, y0, z1), (x0, y0, z0)], "Arch_Wall")   # +X
    add_quad_as_2_tris([(x1, y0, z0), (x1, y0, z1), (x1, y1, z1), (x1, y1, z0)], "Arch_Wall")   # -X

    raw_dxf = tmp_path / "raw_soup.dxf"
    clean_dxf = tmp_path / "clean_room.dxf"
    doc.saveas(str(raw_dxf))

    stats = merge_coplanar(
        raw_dxf,
        clean_dxf,
        in_units="ft",
        origin=(ox, oy, oz),
        layer_map={"Arch_Floor": "FLOOR", "Arch_Roof": "CEILING", "Arch_Wall": "WALLS"},
    )
    assert stats["input_triangles"] == 12
    assert stats["output_faces"] == 6

    rep = check_model(clean_dxf)
    assert rep.passed, f"Merged model failed QA: {rep.errors}"
    assert rep.three_d_face_count == 0
    assert rep.face_count == 6
    assert rep.layer_counts == {"CEILING": 1, "FLOOR": 1, "WALLS": 4}
    assert abs(rep.bbox_ft["x"][0] - (-10.0)) < 0.05
    assert abs(rep.bbox_ft["x"][1] - 10.0) < 0.05
    assert rep.volume_ft3 is not None
    assert abs(rep.volume_ft3 - (20 * 30 * 12)) < 2.0


def test_merge_reports_skipped_degenerate_and_blocks_overwrite(tmp_path: Path, capsys):
    """Degenerate/invalid facets are counted separately; overwriting input (incl. extensionless/hardlink) is refused."""
    import os
    import pytest

    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 2  # feet
    msp = doc.modelspace()
    msp.add_3dface([(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)], dxfattribs={"layer": "FLOOR"})
    # Degenerate collinear 3DFACE (zero area)
    msp.add_3dface([(0, 0, 0), (5, 0, 0), (10, 0, 0), (10, 0, 0)], dxfattribs={"layer": "FLOOR"})
    # Malformed polyface with out-of-range vertex index
    bad = msp.add_polyface(dxfattribs={"layer": "WALLS"})
    bad.append_vertices([(0, 0, 0), (10, 0, 0), (10, 10, 0)])
    bad.vertices.append(
        bad._new_compound_entity(
            "VERTEX",
            dxfattribs={"flags": 128, "location": (0, 0, 0), "vtx0": 1, "vtx1": 2, "vtx2": 99, "vtx3": 0},
        )
    )
    src = tmp_path / "with_degen.dxf"
    doc.saveas(str(src))

    # Overwrite guards: direct same path, same-stem DWG, extensionless stem, and hard link
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        merge_coplanar(src, src)
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        merge_coplanar(src, src.with_suffix(".dwg"))
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        merge_coplanar(src, tmp_path / "with_degen")
    hardlink = tmp_path / "alias.dxf"
    os.link(src, hardlink)
    with pytest.raises(ValueError, match="Refusing to overwrite"):
        merge_coplanar(src, hardlink)

    out = tmp_path / "merged_ok.dxf"
    stats = merge_coplanar(src, out)
    err = capsys.readouterr().err
    assert stats["skipped_degenerate"] == 1
    assert stats["skipped_invalid"] == 1
    assert "skipped 1 degenerate" in err
    assert "skipped 1 invalid" in err
    assert stats["output_faces"] == 1

    # All-degenerate input reports skipped counts in the ValueError
    ddoc = ezdxf.new("R2018")
    ddoc.header["$INSUNITS"] = 2
    ddoc.modelspace().add_3dface([(0, 0, 0), (5, 0, 0), (10, 0, 0), (10, 0, 0)])
    all_degen = tmp_path / "all_degen.dxf"
    ddoc.saveas(str(all_degen))
    with pytest.raises(ValueError, match="skipped 1 degenerate"):
        merge_coplanar(all_degen, tmp_path / "should_not_exist.dxf")
