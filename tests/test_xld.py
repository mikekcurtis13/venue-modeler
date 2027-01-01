"""Tests for xld.py loudspeaker writer, reader, aiming math, validation, and room hit check."""

from pathlib import Path
import math
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "examples"))

from build_example_room import build_example
from xld import (
    Speaker,
    aim_point_to_angles,
    analyze_speakers,
    angles_to_direction,
    read_speakers_csv,
    read_xld,
    validate_speakers,
    write_calibration_xld,
    write_xld,
)


def test_angle_direction_roundtrip():
    test_cases = [
        (0.0, 0.0, (0.0, -1.0, 0.0)),      # House (-Y)
        (0.0, 90.0, (1.0, 0.0, 0.0)),      # House right (+X)
        (0.0, -90.0, (-1.0, 0.0, 0.0)),    # House left (-X)
        (-30.0, 0.0, (0.0, -math.cos(math.radians(30)), -0.5)),
        (20.0, 45.0, None),
        (-15.0, -135.0, None),
    ]
    for ver, hor, expected_dir in test_cases:
        d = angles_to_direction(ver, hor)
        if expected_dir is not None:
            for a, b in zip(d, expected_dir):
                assert abs(a - b) < 1e-6
        pos = (0.0, 0.0, 10.0)
        aim = (pos[0] + 10.0 * d[0], pos[1] + 10.0 * d[1], pos[2] + 10.0 * d[2])
        ver2, hor2 = aim_point_to_angles(pos, aim)
        assert abs(ver2 - ver) < 1e-2
        assert abs(hor2 - hor) < 1e-2


def test_xld_roundtrip(tmp_path: Path):
    speakers = [
        Speaker(
            label="MAIN_L",
            speaker="LineArray-10",
            x_m=-4.5,
            y_m=0.0,
            z_m=6.2,
            ver_deg=-12.5,
            hor_deg=5.0,
            rot_deg=0.0,
            delay_ms=1.25,
            alignment_ms=0.0,
            gains_db=[-1.5] * 21,
        ),
        Speaker(
            label="MAIN_R",
            speaker="LineArray-10",
            x_m=4.5,
            y_m=0.0,
            z_m=6.2,
            ver_deg=-12.5,
            hor_deg=-5.0,
            rot_deg=0.0,
            delay_ms=1.25,
            alignment_ms=0.0,
            gains_db=[0.0] * 21,
        ),
    ]
    xld_path = tmp_path / "test.xld"
    write_xld(speakers, xld_path)
    parsed = read_xld(xld_path)

    assert len(parsed) == 2
    for orig, got in zip(speakers, parsed):
        assert got.label == orig.label
        assert got.speaker == orig.speaker
        assert abs(got.x_m - orig.x_m) < 1e-4
        assert abs(got.y_m - orig.y_m) < 1e-4
        assert abs(got.z_m - orig.z_m) < 1e-4
        assert abs(got.ver_deg - orig.ver_deg) < 1e-3
        assert abs(got.hor_deg - orig.hor_deg) < 1e-3
        assert abs(got.delay_ms - orig.delay_ms) < 1e-3
        assert got.gains_db == orig.gains_db


def test_csv_aiming_and_model_hit_check(tmp_path: Path):
    room_dxf = build_example(tmp_path)
    csv_path = tmp_path / "speakers.csv"
    csv_path.write_text(
        "label,speaker,x,y,z,aim_x,aim_y,aim_z,gain\n"
        "MAIN_C,PointSource-12,0,0,16,0,-30,0,-2.0\n"
        "OUTSIDE_BOX,PointSource-12,0,0,40,0,-30,0,0\n",
        encoding="utf-8",
    )
    speakers = read_speakers_csv(csv_path)
    assert len(speakers) == 2
    rows = analyze_speakers(speakers, model_path=room_dxf)

    assert rows[0]["label"] == "MAIN_C"
    assert rows[0]["inside_room"] == "YES"
    assert rows[0]["audience_hit"] == "AUDIENCE"

    assert rows[1]["label"] == "OUTSIDE_BOX"
    assert rows[1]["inside_room"] == "NO"


def test_validation_rejects_bad_rows():
    # Duplicate label
    with pytest.raises(ValueError, match="Duplicate"):
        validate_speakers([
            Speaker("SPK1", "Box-8", 0, 0, 3),
            Speaker("SPK1", "Box-8", 1, 0, 3),
        ])
    # Quotes in GLL name
    with pytest.raises(ValueError, match="quotes"):
        validate_speakers([Speaker("SPK1", 'Box "8"', 0, 0, 3)])
    # Non-ASCII
    with pytest.raises(ValueError, match="non-ASCII"):
        validate_speakers([Speaker("SPK_é", "Box-8", 0, 0, 3)])
    # Positive relative gain
    with pytest.raises(ValueError, match="<= 0.0"):
        validate_speakers([Speaker("SPK1", "Box-8", 0, 0, 3, gains_db=[1.0] * 21)])


def test_calibrate_writes_six_boxes(tmp_path: Path):
    out = write_calibration_xld(tmp_path / "cal.xld", "TestBox-12")
    text = out.read_text(encoding="ascii")
    assert '"FileType","Loudspeakers"' in text
    assert '"Format",4.1' in text
    boxes = read_xld(out)
    assert len(boxes) == 6
    assert len({b.label for b in boxes}) == 6
    assert all(b.speaker == "TestBox-12" for b in boxes)
    rot_boxes = [b for b in boxes if abs(b.rot_deg) > 1e-6]
    assert len(rot_boxes) == 1
    assert rot_boxes[0].label == "CAL_R90_ROLL"
    assert abs(rot_boxes[0].rot_deg - 90.0) < 1e-3


def test_schedule_csv_roundtrip_and_cli(tmp_path: Path):
    """read --csv -> write -> read must round-trip positions, angles, delays, and per-band EQ."""
    import subprocess

    eq_gains = [-float(i % 5) for i in range(21)]
    orig = [
        Speaker(
            label="MAIN_L",
            speaker="LineArray-10",
            x_m=-4.5,
            y_m=-1.2,
            z_m=6.2,
            ver_deg=-12.5,
            hor_deg=5.25,
            rot_deg=0.0,
            delay_ms=1.25,
            gains_db=eq_gains,
        ),
        Speaker(
            label="FILL_R",
            speaker="PointSource-8",
            x_m=6.1,
            y_m=-8.0,
            z_m=3.5,
            ver_deg=-18.0,
            hor_deg=-22.5,
            rot_deg=90.0,
            delay_ms=14.75,
            gains_db=[-3.0] * 21,
        ),
    ]
    v1_xld = tmp_path / "venue_v1.xld"
    sched_csv = tmp_path / "schedule.csv"
    v2_xld = tmp_path / "venue_v2.xld"
    write_xld(orig, v1_xld)

    script = ROOT / "scripts" / "xld.py"
    r1 = subprocess.run(
        [sys.executable, str(script), "read", str(v1_xld), "--csv", str(sched_csv)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r1.returncode == 0, r1.stderr

    r2 = subprocess.run(
        [sys.executable, str(script), "write", str(sched_csv), str(v2_xld)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r2.returncode == 0, r2.stderr

    roundtripped = read_xld(v2_xld)
    assert len(roundtripped) == len(orig)
    for a, b in zip(orig, roundtripped):
        assert b.label == a.label
        assert b.speaker == a.speaker
        assert abs(b.x_ft - a.x_ft) <= 0.01
        assert abs(b.y_ft - a.y_ft) <= 0.01
        assert abs(b.z_ft - a.z_ft) <= 0.01
        assert abs(b.ver_deg - a.ver_deg) <= 0.05
        assert abs(b.hor_deg - a.hor_deg) <= 0.05
        assert abs(b.rot_deg - a.rot_deg) <= 0.05
        assert abs(b.delay_ms - a.delay_ms) <= 0.005
        assert b.gains_db == a.gains_db


def test_official_afmg_xld_v41_fixture_and_units(tmp_path: Path):
    """Parse an authentic AFMG XLD v4.1 file with feet units and ';' comments."""
    xld_file = tmp_path / "afmg_fixture.xld"
    gains = ",".join(["-6"] * 21)
    xld_file.write_text(
        '; Exported from AFMG EASE 5\n'
        '"FileType","Loudspeakers"\n'
        '"Format",4.1\n'
        '"LengthUnit","ft"\n\n'
        '"Label","Delay L"\n'
        '"Position",-10.0,-25.0,15.0\n'
        '"Ver/Hor/Rot",-12.5,5.0,0\n'
        '"Speaker","AL-4"\n'
        '"Delay/Align",12,500\n'
        f'"dB 1m",{gains}\n'
        '"Watts",0\n'
        '"Phase",0\n',
        encoding="utf-8",
    )
    boxes = read_xld(xld_file)
    assert len(boxes) == 1
    sp = boxes[0]
    assert sp.label == "Delay L"
    assert sp.speaker == "AL-4"
    assert abs(sp.x_ft - (-10.0)) < 1e-4
    assert abs(sp.y_ft - (-25.0)) < 1e-4
    assert abs(sp.z_ft - 15.0) < 1e-4
    assert abs(sp.delay_ms - 12.5) < 1e-4
    assert sp.gains_db == [-6.0] * 21


def test_write_xld_field_order_matches_ease(tmp_path: Path):
    """EASE 5 rejects a speaker whose fields are out of order (Watts must precede Phase)."""
    expected = [
        "Label", "Position", "Ver/Hor/Rot", "Speaker",
        "Delay/Align", "dB 1m", "Watts", "Phase",
    ]
    boxes = [
        Speaker("Main L", "TEST-1", -3.0, 0.6, 5.5, ver_deg=-12.0),
        Speaker("Main R", "TEST-1", 3.0, 0.6, 5.5, ver_deg=-12.0),
    ]
    out = write_xld(boxes, tmp_path / "order.xld")
    keys = [ln.split('"')[1] for ln in out.read_text(encoding="ascii").splitlines() if ln.startswith('"')]
    assert keys == ["FileType", "Format", "LengthUnit"] + expected * len(boxes)


def test_structural_occlusion_blocks_audience_hit(tmp_path: Path):
    """A speaker aiming through a solid wall at an audience area must report OCCLUDED."""
    from ease_cad import RoomModel

    m = RoomModel(units="ft")
    outline = [(-20, -40), (20, -40), (20, 10), (-20, 10)]
    m.floor(outline, z=0.0)
    m.ceiling(outline, z=20.0)
    m.walls_around(outline, z_bottom=0.0, z_top=20.0)
    # Partition wall at y = -15 blocking speaker at y = 0 from audience at y = -30
    m.wall((-20, -15), (20, -15), 0.0, 20.0, layer="SOFFIT", normal=(0, 1, 0))
    m.audience([(-15, -35), (15, -35), (15, -20), (-15, -20)], z=0.0, layer="AUDIENCE")
    room_dxf = tmp_path / "occluded.dxf"
    m.save_dxf(room_dxf)

    ver, hor = aim_point_to_angles((0.0, 0.0, 10.0), (0.0, -30.0, 0.0))
    sp = Speaker("BLOCKED_1", "Box-10", 0.0, 0.0, 10.0 * 0.3048, ver_deg=ver, hor_deg=hor)
    rows = analyze_speakers([sp], model_path=room_dxf)
    assert rows[0]["audience_hit"] == "OCCLUDED (SOFFIT)"


def test_xld_roundtrip_phase_watts_and_input_validation(tmp_path: Path):
    """read --csv -> write must preserve phase=180 and watts, and invalid inputs must raise cleanly."""
    from xld import main as xld_main, read_speakers_csv, read_xld, validate_speakers

    sp = Speaker("SUB_L", "SUB-18", -2.0, 0.0, 0.5, ver_deg=0.0, hor_deg=0.0, phase=180, watts=125.5)
    xld1 = write_xld([sp], tmp_path / "in.xld")
    csv_sched = tmp_path / "sched.csv"
    assert xld_main(["read", str(xld1), "--csv", str(csv_sched)]) == 0
    xld2 = tmp_path / "out.xld"
    assert xld_main(["write", str(csv_sched), str(xld2)]) == 0
    roundtripped = read_xld(xld2)
    assert len(roundtripped) == 1
    assert roundtripped[0].phase == 180
    assert abs(roundtripped[0].watts - 125.5) < 1e-2

    # Reject newlines, NaN, and invalid phase
    with pytest.raises(ValueError, match="newline"):
        validate_speakers([Speaker("BAD\nNAME", "Box-10", 0, 0, 1)])
    with pytest.raises(ValueError, match="finite"):
        validate_speakers([Speaker("NAN_BOX", "Box-10", float("nan"), 0, 1)])
    with pytest.raises(ValueError, match="phase"):
        validate_speakers([Speaker("BAD_PHASE", "Box-10", 0, 0, 1, phase=90)])

    # Partial aim_x / aim_y without aim_z must fail loudly
    partial_csv = tmp_path / "partial.csv"
    partial_csv.write_text("label,speaker,x,y,z,aim_x,aim_y,aim_z\nL1,Box-10,0,0,10,0,-20,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="partial aiming"):
        read_speakers_csv(partial_csv)

    # Malformed Position line raises ValueError instead of IndexError
    bad_xld = tmp_path / "bad.xld"
    bad_xld.write_text('"Label","S1"\n"Position",1.0,2.0\n"Speaker","Box-10"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Position"):
        read_xld(bad_xld)

    # Interior empty CSV slots must preserve column positions (no 1000x delay shift)
    sparse_xld = tmp_path / "sparse.xld"
    sparse_xld.write_text(
        '"FileType","Loudspeakers"\n'
        '"Format",4.1\n'
        '"LengthUnit","m"\n'
        '"Label","S1"\n'
        '"Position",1.0,2.0,3.0\n'
        '"Ver/Hor/Rot",-15,,30\n'
        '"Speaker","Box-10"\n'
        '"Delay/Align",,500\n',
        encoding="utf-8",
    )
    sp_sparse = read_xld(sparse_xld)[0]
    assert abs(sp_sparse.ver_deg - (-15.0)) < 1e-4
    assert abs(sp_sparse.hor_deg - 0.0) < 1e-4
    assert abs(sp_sparse.rot_deg - 30.0) < 1e-4
    assert abs(sp_sparse.delay_ms - 0.5) < 1e-6  # 500 us = 0.5 ms, NOT 500 ms

    blank_pos_xld = tmp_path / "blank_pos.xld"
    blank_pos_xld.write_text('"Label","S1"\n"Position",1.0,,3.0\n"Speaker","Box-10"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Position"):
        read_xld(blank_pos_xld)


def test_floor_aim_uses_model_floor_elevation_not_world_zero(tmp_path: Path):
    """When --model is shifted to Z=+400 ft, floor_aim_xy_ft must intersect Z=400 ft, not Z=0."""
    import math
    from ease_cad import RoomModel
    from transform_model import transform_model

    m = RoomModel(units="ft")
    o = [(-20, -80), (20, -80), (20, 20), (-20, 20)]
    m.floor(o, z=0.0, layer="FLOOR")
    m.ceiling(o, z=25.0, layer="CEILING")
    m.walls_around(o, z_bottom=0.0, z_top=25.0, layer="WALLS")
    base_dxf = tmp_path / "base.dxf"
    m.save_dxf(base_dxf)

    high_dxf = tmp_path / "high.dxf"
    transform_model(base_dxf, high_dxf, translate=(100.0, -200.0, 400.0))

    sp_above = Speaker("MAIN", "Box-10", 100.0 * 0.3048, -200.0 * 0.3048, 415.0 * 0.3048, ver_deg=-15.0, hor_deg=0.0)
    sp_below = Speaker("PIT", "Box-10", 100.0 * 0.3048, -200.0 * 0.3048, 399.0 * 0.3048, ver_deg=-15.0, hor_deg=0.0)
    rows = analyze_speakers([sp_above, sp_below], model_path=high_dxf)

    expected_y = -200.0 - 15.0 / math.tan(math.radians(15.0))
    assert rows[0]["floor_aim_xy_ft"] == f"(100.0, {expected_y:.1f})"
    assert rows[0]["inside_room"] == "YES"
    assert rows[1]["floor_aim_xy_ft"] == "below_floor"

    # A deeper FLOOR PIT must not pull floor_z_ft down below the dominant main FLOOR
    m_pit = RoomModel(units="ft")
    m_pit.floor(o, z=0.0, layer="FLOOR")
    m_pit.floor([(-5, 0), (5, 0), (5, 10), (-5, 10)], z=-10.0, layer="FLOOR PIT")
    pit_dxf = tmp_path / "with_pit.dxf"
    m_pit.save_dxf(pit_dxf)
    sp_main = Speaker("MAIN", "Box-10", 0.0, 0.0, 15.0 * 0.3048, ver_deg=-15.0, hor_deg=0.0)
    pit_rows = analyze_speakers([sp_main], model_path=pit_dxf)
    assert pit_rows[0]["floor_aim_xy_ft"] == f"(0.0, {-15.0 / math.tan(math.radians(15.0)):.1f})"


def test_xld_double_spaced_db_1m_missing_position_and_overwrite_guard(tmp_path: Path, capsys):
    """Normalize whitespace in 'dB  1m', reject missing Position, and guard CSV/XLD overwrites."""
    # Double-spaced "dB  1m" must parse all 21 bands, never silently zero to 0.0
    gains_str = ",".join(["-12"] * 21)
    xld_p = tmp_path / "double_space.xld"
    xld_p.write_text(
        f'"LengthUnit","Meter"\n"Label","M1"\n"Speaker","Box-10"\n"Position",0,0,5\n"dB  1m",{gains_str}\n',
        encoding="utf-8",
    )
    spks = read_xld(xld_p)
    assert len(spks) == 1
    assert spks[0].gains_db == [-12.0] * 21

    # Missing Position record raises ValueError instead of defaulting to (0, 0, 0)
    no_pos = tmp_path / "no_pos.xld"
    no_pos.write_text('"LengthUnit","Meter"\n"Label","M1"\n"Speaker","Box-10"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="missing required Position"):
        read_xld(no_pos)

    # Overwrite guards
    from xld import main as xld_main
    assert xld_main(["read", str(xld_p), "--csv", str(xld_p)]) == 1
    assert "Refusing to overwrite" in capsys.readouterr().err
    assert xld_main(["write", str(xld_p), str(xld_p)]) == 1
    assert "Refusing to overwrite" in capsys.readouterr().err


