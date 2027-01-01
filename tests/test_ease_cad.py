"""Tests for ease_cad.py room builder (gabled room, L-shaped room, insets, welding)."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "examples"))

from check_model import check_model
from ease_cad import RoomModel
from build_example_room import build_example


def test_gabled_room_with_stage_glass_inset_and_audience(tmp_path: Path):
    dxf_path = build_example(tmp_path)
    preview = tmp_path / "preview.png"
    report = check_model(dxf_path, preview_path=preview)

    assert report.passed, f"Expected PASS, got errors: {report.errors}"
    assert report.units_ok
    assert report.three_d_face_count == 0
    assert report.non_planar_faces == 0
    assert report.open_edges == 0
    assert report.flipped_edges == 0
    assert "GLASS" in report.layer_counts
    assert "STAGE" in report.layer_counts
    assert "AUDIENCE" in report.layer_counts
    assert "approximate" in report.volume_note
    assert preview.is_file() and preview.stat().st_size > 1000


def test_l_shaped_concave_room_walls_around(tmp_path: Path):
    """Concave L-shaped room must orient every wall inward without flipped edges."""
    m = RoomModel(units="ft")
    # L-shaped room: 60x40 minus a 30x20 notch
    l_outline = [
        (-30.0, -40.0),
        (30.0, -40.0),
        (30.0, -20.0),
        (0.0, -20.0),
        (0.0, 0.0),
        (-30.0, 0.0),
    ]
    height = 16.0
    m.floor(l_outline, z=0.0, layer="FLOOR")
    m.ceiling(l_outline, z=height, layer="CEILING")
    m.walls_around(l_outline, z_bottom=0.0, z_top=height, layer="WALLS")

    dxf_path = tmp_path / "l_room.dxf"
    m.save_dxf(dxf_path)

    report = check_model(dxf_path)
    assert report.passed, f"L-shaped room failed: {report.errors}"
    assert report.flipped_edges == 0
    assert report.open_edges == 0
    assert not report.inverted_shell
    # Exact area = (60*20) + (30*20) = 1800 ft^2; volume = 1800 * 16 = 28,800 ft^3
    assert report.volume_ft3 is not None
    assert abs(report.volume_ft3 - 28800.0) < 5.0


def test_skill_md_template_builds_closed_passing_model(tmp_path: Path):
    m = RoomModel(units="ft")
    outline = [(-25, -60), (25, -60), (25, 18), (-25, 18)]

    def roof_z(x, y):
        return 24.0 - (6.0 / 25.0) * abs(x)

    m.floor(outline, z=0.0, layer="FLOOR")
    m.walls_around(outline, z_bottom=0.0, z_top=roof_z, layer="WALLS", ridge_x=0.0)
    m.ceiling([(-25, -60), (0, -60), (0, 18), (-25, 18)], z=roof_z, layer="CEILING")
    m.ceiling([(0, -60), (25, -60), (25, 18), (0, 18)], z=roof_z, layer="CEILING")
    m.prism([(-20, 0), (20, 0), (20, 18), (-20, 18)], z_bottom=0.0, z_top=3.0, layer="STAGE", skip_sides=[2])
    m.audience([(-22, -56), (22, -56), (22, -4), (-22, -4)], z=0.0, layer="AUDIENCE")

    dxf_path = tmp_path / "template.dxf"
    m.save_dxf(dxf_path)

    report = check_model(dxf_path)
    assert report.passed, f"Template failed: {report.errors}"
    assert report.open_edges == 0
    assert report.flipped_edges == 0
    assert report.overlapping_faces == 0
    assert report.non_manifold_edges == 0


def _polyface_area_ft2(entity) -> float:
    import numpy as np
    from check_model import _extract_polyface

    ef = _extract_polyface(entity)
    assert ef is not None
    arr = np.asarray(ef.vertices, dtype=float) / 12.0
    area = 0.0
    for i0, i1, i2 in ef.triangles:
        area += 0.5 * float(np.linalg.norm(np.cross(arr[i1] - arr[i0], arr[i2] - arr[i0])))
    return area


def test_multi_hole_stacked_windows_exact_area_and_audit(tmp_path: Path):
    """Two stacked 4x1 ft windows in a 10x10 ft wall must yield exactly 92 ft^2 WALLS + 8 ft^2 GLASS."""
    import ezdxf

    m = RoomModel(units="ft")
    wall_outer = [(0, 0, 0), (10, 0, 0), (10, 0, 10), (0, 0, 10)]
    win1 = [(3, 0, 1), (7, 0, 1), (7, 0, 2), (3, 0, 2)]
    win2 = [(3, 0, 3), (7, 0, 3), (7, 0, 4), (3, 0, 4)]
    m.face_with_insets(wall_outer, "WALLS", [(win1, "GLASS"), (win2, "GLASS")], normal=(0, -1, 0))

    dxf_path = tmp_path / "two_windows.dxf"
    doc = m.to_dxf()
    auditor = doc.audit()
    assert len(auditor.errors) == 0
    doc.saveas(str(dxf_path))

    reloaded = ezdxf.readfile(str(dxf_path))
    walls_area = 0.0
    glass_area = 0.0
    for ent in reloaded.modelspace():
        if ent.dxftype() == "POLYLINE" and ent.is_poly_face_mesh:
            assert ent.dxf.m_count > 0
            assert ent.dxf.n_count > 0
            a = _polyface_area_ft2(ent)
            if ent.dxf.layer == "WALLS":
                walls_area += a
            elif ent.dxf.layer == "GLASS":
                glass_area += a

    assert abs(walls_area - 92.0) < 0.05
    assert abs(glass_area - 8.0) < 0.05


def test_pinch_point_inset_touching_boundary_exact_area():
    """Diamond inset touching bottom edge at a single vertex must conserve area (1000 - 250 = 750 ft^2)."""
    m = RoomModel(units="ft")
    outer = [(0, 0, 0), (40, 0, 0), (40, 0, 25), (0, 0, 25)]
    # Diamond of diagonals 25 x 20 -> area = 250 ft^2, touching (20, 0, 0)
    diamond = [(20, 0, 0), (32.5, 0, 10), (20, 0, 20), (7.5, 0, 10)]
    m.face_with_insets(outer, "WALLS", [(diamond, "ACOUSTIC PANEL")], normal=(0, -1, 0))

    doc = m.to_dxf()
    walls_area = sum(
        _polyface_area_ft2(e)
        for e in doc.modelspace()
        if e.dxftype() == "POLYLINE" and e.dxf.layer == "WALLS"
    )
    assert abs(walls_area - 750.0) < 0.1


def test_concave_quad_triangulated_correctly():
    """Concave boomerang quad must not be fan-triangulated across exterior diagonal."""
    m = RoomModel(units="ft")
    # Boomerang: (0,0), (10,0), (3,3), (0,10) -> area = 0.5*(10*3 + 10*3) = 30 ft^2
    m.floor([(0, 0), (10, 0), (3, 3), (0, 10)], z=0.0, layer="FLOOR")
    doc = m.to_dxf()
    ent = list(doc.modelspace())[0]
    assert abs(_polyface_area_ft2(ent) - 30.0) < 0.05


def test_remote_oda_converter_env_and_error_handling(tmp_path: Path, monkeypatch):
    """ODA_CONVERTER_URL bypasses local ODA, validates payloads, blocks redirects, and honors opt-out."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import pytest
    from ease_cad import _convert_via_remote_oda, convert_dxf_to_dwg, convert_dwg_to_temp_dxf

    valid_dwg = b"AC1032_FAKE_DWG_BODY"
    valid_dxf = b"0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n"
    seen = {"mode": "ok"}

    class MockHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization")
            seen["body"] = self.rfile.read(length)
            if seen["mode"] == "redirect":
                self.send_response(302)
                self.send_header("Location", "https://evil.example/steal")
                self.end_headers()
                return
            if seen["mode"] == "html":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<html><body>Login</body></html>")
                return
            if seen["auth"] != "Bearer secret-tok":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b"unauthorized")
                return
            body = valid_dxf if "to=dxf" in self.path else valid_dwg
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), MockHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        src = tmp_path / "sample.dxf"
        src.write_bytes(b"RAW_DXF")
        # Unset -> returns None (zero network call)
        monkeypatch.delenv("ODA_CONVERTER_URL", raising=False)
        assert _convert_via_remote_oda(src, "dwg") is None

        # Valid token -> succeeds for both dxf->dwg and dwg->dxf
        monkeypatch.setenv("ODA_CONVERTER_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("ODA_CONVERTER_TOKEN", "secret-tok")
        dwg_out = convert_dxf_to_dwg(src, tmp_path / "sample.dwg")
        assert dwg_out.read_bytes() == valid_dwg
        assert "from=dxf" in seen["path"] and "to=dwg" in seen["path"]
        assert seen["body"] == b"RAW_DXF"

        tmp_dxf, tmp_ctx = convert_dwg_to_temp_dxf(dwg_out)
        try:
            assert tmp_dxf.read_bytes() == valid_dxf
            assert "from=dwg" in seen["path"] and "to=dxf" in seen["path"]
        finally:
            tmp_ctx.cleanup()

        # Non-ASCII filename must be sanitized to ASCII in X-Filename header (no UnicodeEncodeError)
        unicode_src = tmp_path / "St. Mary\u2019s Hall.dxf"
        unicode_src.write_bytes(b"RAW_DXF")
        dwg_uni = convert_dxf_to_dwg(unicode_src, tmp_path / "uni.dwg")
        assert dwg_uni.read_bytes() == valid_dwg

        # Oversized remote response must be rejected cleanly
        with pytest.raises(RuntimeError, match="exceeded maximum allowed size"):
            _convert_via_remote_oda(src, "dwg", max_response_bytes=4)

        # Reject invalid HTML 200 payload (proxy/login page)
        seen["mode"] = "html"
        with pytest.raises(RuntimeError, match="invalid DWG payload"):
            convert_dxf_to_dwg(src, tmp_path / "bad.dwg")

        # Reject HTTP redirects so bearer tokens are never leaked cross-origin
        seen["mode"] = "redirect"
        with pytest.raises(RuntimeError, match="HTTP 302"):
            convert_dxf_to_dwg(src, tmp_path / "redir.dwg")
        seen["mode"] = "ok"

        # Wrong token -> raises RuntimeError
        monkeypatch.setenv("ODA_CONVERTER_TOKEN", "wrong")
        with pytest.raises(RuntimeError, match="HTTP 401"):
            convert_dxf_to_dwg(src, tmp_path / "fail.dwg")

        # Insecure non-loopback http:// rejected
        monkeypatch.setenv("ODA_CONVERTER_URL", "http://remote.example.test")
        with pytest.raises(ValueError, match="insecure http://"):
            convert_dxf_to_dwg(src, tmp_path / "insecure.dwg")

        # Config fallback when env vars are unset
        monkeypatch.delenv("ODA_CONVERTER_URL", raising=False)
        monkeypatch.delenv("ODA_CONVERTER_TOKEN", raising=False)
        cfg_file = tmp_path / "oda_cfg.json"
        cfg_file.write_text(
            json.dumps({
                "oda_converter_url": f"http://127.0.0.1:{port}",
                "oda_converter_token": "secret-tok",
            }),
            encoding="utf-8",
        )
        monkeypatch.setenv("VENUE_MODELER_CONFIG", str(cfg_file))
        dwg_cfg = convert_dxf_to_dwg(src, tmp_path / "sample_cfg.dwg")
        assert dwg_cfg.read_bytes() == valid_dwg

        # Empty ODA_CONVERTER_URL explicitly disables remote ODA (does not fall through to config)
        monkeypatch.setenv("ODA_CONVERTER_URL", "")
        assert _convert_via_remote_oda(src, "dwg") is None

        # ODA_MODE=remote fails cleanly when disabled
        monkeypatch.setenv("ODA_MODE", "remote")
        with pytest.raises(RuntimeError, match="ODA_MODE=remote"):
            _convert_via_remote_oda(src, "dwg")

        # ODA_MODE=local bypasses remote config completely
        monkeypatch.delenv("ODA_CONVERTER_URL", raising=False)
        monkeypatch.setenv("ODA_MODE", "local")
        assert _convert_via_remote_oda(src, "dwg") is None
        monkeypatch.delenv("ODA_MODE", raising=False)

        # Env var overrides config URL (pointing at unreachable port -> fails even though config is valid)
        monkeypatch.setenv("ODA_CONVERTER_URL", "http://127.0.0.1:1")
        with pytest.raises(RuntimeError, match="unreachable"):
            convert_dxf_to_dwg(src, tmp_path / "override.dwg")
    finally:
        server.shutdown()
        server.server_close()


def test_wall_with_bands_and_gable_ceiling(tmp_path: Path):
    """wall_with_bands and gable_ceiling produce clean closed geometry on concave footprint."""
    from check_model import check_model

    m = RoomModel(units="ft")
    # Stepped/notched footprint symmetric across X = 0
    outline = [(-20, -30), (20, -30), (20, 0), (12, 0), (12, 10), (-12, 10), (-12, 0), (-20, 0)]
    slope = 0.25  # 3:12
    z_ridge = 25.0

    def z_roof(x, y=0.0):
        return z_ridge - slope * abs(x)

    m.floor(outline, z=0.0, layer="FLOOR")
    m.gable_ceiling(outline, ridge_x=0.0, z_ridge=z_ridge, slope=slope, layer="CEILING")

    # Build right side wall (edge 1: (20,-30)->(20,0)) with two flush acoustic panel bands
    m.walls_around(outline, z_bottom=0.0, z_top=z_roof, layer="WALLS", ridge_x=0.0, skip_edges=[1])
    m.wall_with_bands(
        (20, -30), (20, 0), 0.0, z_roof,
        bands=[(4.0, 26.0, 6.0, 10.0, "ACOUSTIC PANEL"), (4.0, 26.0, 12.0, 16.0, "ACOUSTIC PANEL")],
        layer="WALLS",
        normal=(-1, 0, 0),
    )

    out = tmp_path / "concave_gable.dxf"
    m.save_dxf(out)
    rep = check_model(out)
    assert rep.passed, rep.errors
    assert rep.layer_counts["ACOUSTIC PANEL"] == 2
    assert rep.layer_counts["CEILING"] == 2
    assert rep.open_edges == 0
    assert rep.flipped_edges == 0
    assert rep.overlapping_faces == 0


def test_welded_triangle_t_junction_ensure_planar_false_and_dotted_save(tmp_path: Path):
    """Welded triangle with collinear midpoint must not emit a degenerate 4-vertex polyface."""
    import ezdxf
    from check_model import _extract_polyface, check_model
    from export_model import export_for_target

    m = RoomModel(units="ft")
    # Triangular gable face resting on two side-by-side lower wall panels -> midpoint (0, 0, 10) welds onto base
    m.face([(-10, 0, 10), (10, 0, 10), (0, 0, 16)], layer="WALLS", normal=(0, -1, 0))
    m.face([(-10, 0, 0), (0, 0, 0), (0, 0, 10), (-10, 0, 10)], layer="WALLS", normal=(0, -1, 0))
    m.face([(0, 0, 0), (10, 0, 0), (10, 0, 10), (0, 0, 10)], layer="WALLS", normal=(0, -1, 0))

    dxf_path = tmp_path / "welded_tri.dxf"
    m.save_dxf(dxf_path, weld=True)

    rep = check_model(dxf_path, outdoor=True)
    assert rep.passed, rep.errors
    assert rep.face_count == 3

    # Export must also succeed without crashing on degenerate zero-area triangles
    files, _ = export_for_target(dxf_path, "fulcrum", out_dir=tmp_path / "exp")
    assert files[0].is_file()

    # ensure_planar=False must survive through to_dxf() / save_dxf()
    m_np = RoomModel(units="ft")
    m_np.face([(0, 0, 0), (10, 0, 0), (10, 10, 0.25), (0, 10, 0)], layer="FLOOR", ensure_planar=False)
    np_out = tmp_path / "nonplanar.dxf"
    m_np.save_dxf(np_out)
    assert np_out.is_file()

    # Extensionless path containing dots must not truncate at the dot
    dxf_dotted, _ = m_np.save(tmp_path / "St. Marys R1")
    assert dxf_dotted.name == "St. Marys R1.dxf"
    assert dxf_dotted.is_file()

    # Repeated 4th vertex in polyface record ([1, 2, 3, 3]) must extract cleanly in strict mode
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 1
    pf = doc.modelspace().add_polyface(dxfattribs={"layer": "WALLS"})
    vflags = ezdxf.const.VTX_3D_POLYFACE_MESH_VERTEX | ezdxf.const.VTX_3D_POLYGON_MESH_VERTEX
    for pt in [(0, 0, 0), (120, 0, 0), (60, 0, 120)]:
        pf.append_vertex(pt, dxfattribs={"layer": "WALLS", "flags": vflags})
    pf.append_vertex((0, 0, 0), dxfattribs={"layer": "WALLS", "vtx0": 1, "vtx1": 2, "vtx2": 3, "vtx3": 3})
    pf.vertices[-1].dxf.flags = ezdxf.const.VTX_3D_POLYFACE_MESH_VERTEX
    ef = _extract_polyface(pf, strict=True)
    assert ef is not None
    assert len(ef.triangles) == 1


def test_remote_oda_rejects_truncated_response_and_preserves_existing_dwg(tmp_path: Path, monkeypatch):
    """Truncated Content-Length response must raise and never overwrite an existing DWG."""
    import socket
    import threading
    import pytest
    from ease_cad import convert_dxf_to_dwg

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def _serve_once():
        conn, _ = srv.accept()
        try:
            # Drain full HTTP request headers and body so closing sends TCP FIN, not RST, on Linux.
            req_buf = b""
            while b"\r\n\r\n" not in req_buf:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                req_buf += chunk
            if b"\r\n\r\n" in req_buf:
                hdr_bytes, body_so_far = req_buf.split(b"\r\n\r\n", 1)
                cl = 0
                for line in hdr_bytes.decode("latin-1").split("\r\n")[1:]:
                    if line.lower().startswith("content-length:"):
                        cl = int(line.split(":", 1)[1].strip())
                        break
                while len(body_so_far) < cl:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    body_so_far += chunk
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/octet-stream\r\n"
                b"Content-Length: 400\r\n"
                b"Connection: close\r\n\r\n"
                b"AC1032"
            )
            conn.sendall(resp)
            try:
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        finally:
            conn.close()
            srv.close()

    t = threading.Thread(target=_serve_once, daemon=True)
    t.start()

    src = tmp_path / "in.dxf"
    src.write_bytes(b"RAW_DXF")
    existing_dwg = tmp_path / "out.dwg"
    sentinel = b"AC1032_EXISTING_VALID_DWG"
    existing_dwg.write_bytes(sentinel)

    monkeypatch.setenv("ODA_CONVERTER_URL", f"http://127.0.0.1:{port}")
    monkeypatch.delenv("ODA_CONVERTER_TOKEN", raising=False)
    monkeypatch.setenv("ODA_MODE", "remote")

    with pytest.raises(RuntimeError, match="truncated"):
        convert_dxf_to_dwg(src, existing_dwg)
    assert existing_dwg.read_bytes() == sentinel

