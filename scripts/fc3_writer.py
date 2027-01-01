"""Native AFMG EASE Focus 3 (.fc3) writer and round-trip parser.

Produces .fc3 project files matching the verified EASE Focus 3 v3.1.310
format:
  1. 7-bit length-prefixed Base64 .NET SoapFormatter Hashtable metadata header
     (``EASEFocusVersion``, ``AdditionalS4Data59333950``,
     ``EASEFocusProjectVersion = "4.0"``).
  2. Tag byte ``0x02`` + little-endian uint32 ``(compressed_len, raw_len)`` +
     GZIP-compressed .NET SoapFormatter Hashtable containing all project keys.
  3. Zero or more raw GZIP-compressed attachment chunks appended in order
     (e.g., ``Project.LayoutBitmap.RawImage``).

All lengths and coordinates stored inside ``.fc3`` are **meters** and all
angles are **degrees** (EASE Focus 3 convention: ``Orientation = 0°`` faces
``-X``; ``Zone.X`` / ``Zone.Y`` is the zone geometric center, NOT Front Center).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import math
import struct
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape as xml_escape

EASE_FOCUS_VERSION = "EASE Focus 3, Version 3.1.310.3249 "
EASE_FOCUS_PROJECT_VERSION = "4.0"
DEFAULT_NOISE_LEVEL_DB = "35.2287874528034"
_EMPTY_S4_DATA_B64 = "AAAAAA=="

_SOAP_ENVELOPE_OPEN = (
    '<SOAP-ENV:Envelope '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
    'xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/" '
    'xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" '
    'xmlns:clr="http://schemas.microsoft.com/soap/encoding/clr/1.0" '
    'SOAP-ENV:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
)


def _encode_7bit_int(value: int) -> bytes:
    """Encode a non-negative integer using .NET BinaryWriter 7-bit encoding."""
    if value < 0:
        raise ValueError(f"7-bit length must be non-negative, got {value}")
    out = bytearray()
    v = int(value)
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def _decode_7bit_int(data: bytes, pos: int = 0) -> Tuple[int, int]:
    """Decode a .NET BinaryWriter 7-bit integer starting at ``pos``."""
    val = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise ValueError("Truncated 7-bit length prefix in .fc3 file")
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
        if shift > 35:
            raise ValueError("Invalid 7-bit length prefix in .fc3 file")


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    d = 3
    while d * d <= n:
        if n % d == 0:
            return False
        d += 2
    return True


def _next_prime(n: int) -> int:
    cand = max(3, int(n))
    if cand % 2 == 0:
        cand += 1
    while not _is_prime(cand):
        cand += 2
    return cand


def _fmt_float(val: float, digits: int = 6) -> str:
    v = float(val)
    if not math.isfinite(v):
        raise ValueError(f"Non-finite value in .fc3 export: {val!r}")
    if abs(v) < 1e-12:
        return "0"
    s = f"{v:.{digits}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _uuid_to_b64_le(u: uuid.UUID) -> str:
    return base64.b64encode(u.bytes_le).decode("ascii")


def _serialize_soap_hashtable(entries: Sequence[Tuple[str, str, str]]) -> bytes:
    """Serialize ``(key, kind, value)`` tuples into .NET SoapFormatter XML.

    ``kind`` is either ``"string"`` or ``"base64"``.
    """
    count = len(entries)
    hash_size = _next_prime(math.ceil(max(count, 1) / 0.72))

    ref_id = 4
    key_lines: List[str] = []
    val_lines: List[str] = []
    b64_defs: List[str] = []

    for key, kind, val in entries:
        key_id = ref_id
        ref_id += 1
        key_lines.append(f'<item id="ref-{key_id}" xsi:type="SOAP-ENC:string">{xml_escape(key)}</item>')

        if kind == "string":
            val_id = ref_id
            ref_id += 1
            val_lines.append(f'<item id="ref-{val_id}" xsi:type="SOAP-ENC:string">{xml_escape(val)}</item>')
        elif kind == "base64":
            val_id = ref_id
            ref_id += 1
            val_lines.append(f'<item href="#ref-{val_id}"/>')
            b64_defs.append(
                f'<SOAP-ENC:Array id="ref-{val_id}" xsi:type="SOAP-ENC:base64">{val}</SOAP-ENC:Array>'
            )
        else:
            raise ValueError(f"Unsupported SoapFormatter value kind: {kind!r}")

    parts = [
        _SOAP_ENVELOPE_OPEN,
        "<SOAP-ENV:Body>",
        '<a1:Hashtable id="ref-1" xmlns:a1="http://schemas.microsoft.com/clr/ns/System.Collections">',
        "<LoadFactor>0.72</LoadFactor>",
        f"<Version>{count}</Version>",
        '<Comparer xsi:null="1"/>',
        '<HashCodeProvider xsi:null="1"/>',
        f"<HashSize>{hash_size}</HashSize>",
        '<Keys href="#ref-2"/>',
        '<Values href="#ref-3"/>',
        "</a1:Hashtable>",
        f'<SOAP-ENC:Array id="ref-2" SOAP-ENC:arrayType="xsd:anyType[{count}]">',
        *key_lines,
        "</SOAP-ENC:Array>",
        f'<SOAP-ENC:Array id="ref-3" SOAP-ENC:arrayType="xsd:anyType[{count}]">',
        *val_lines,
        "</SOAP-ENC:Array>",
        *b64_defs,
        "</SOAP-ENV:Body>",
        "</SOAP-ENV:Envelope>",
        "",
    ]
    return "\r\n".join(parts).encode("utf-8")


def _zone_center_m(
    front_x_m: float,
    front_y_m: float,
    depth_m: float,
    orientation_deg: float,
) -> Tuple[float, float]:
    """Compute EASE Focus 3 geometric zone center from Front Center + Orientation.

    Per EASE Focus 3 User's Guide §2.4:
      - ``0°`` faces ``-X`` (so the zone extends behind Front Center toward ``+X``).
      - ``-90°`` faces ``+Y`` (so the zone extends toward ``-Y``).
    Thus the depth vector from Front Center to Back Center is
    ``(+cos(ori), +sin(ori))``.
    """
    rad = math.radians(orientation_deg)
    cx = front_x_m + 0.5 * depth_m * math.cos(rad)
    cy = front_y_m + 0.5 * depth_m * math.sin(rad)
    return cx, cy


def write_fc3(
    out_path: Path,
    zones: Sequence[Dict[str, Any]],
    *,
    title: str = "New EASE Focus Project",
    notes: str = "",
    layout_png_bytes: Optional[bytes] = None,
    img_width_px: Optional[int] = None,
    img_height_px: Optional[int] = None,
    world_x0_m: Optional[float] = None,
    world_x1_m: Optional[float] = None,
    world_y0_m: Optional[float] = None,
    world_y1_m: Optional[float] = None,
) -> Path:
    """Write a native AFMG EASE Focus 3 ``.fc3`` project file.

    Each item in ``zones`` expects keys in **meters** and **degrees**:
      - ``label`` (str)
      - ``shape`` (``"Rectangle"`` or ``"Trapezoid"``)
      - ``orientation_deg`` (float)
      - ``front_x_m``, ``front_y_m`` (float)
      - ``depth_m`` (float)
      - ``front_width_m``, ``back_width_m`` (float)
      - ``start_d_m``, ``end_d_m``, ``start_z_m``, ``end_z_m`` (float)
      - optional ``area_label`` (str, default ``"Audience Area 1"``)
      - optional ``ear_height_value`` (int/str, default ``"0"`` = Sitting)
    """
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    header_entries: List[Tuple[str, str, str]] = [
        ("EASEFocusVersion", "string", EASE_FOCUS_VERSION),
        ("AdditionalS4Data59333950", "base64", _EMPTY_S4_DATA_B64),
        ("EASEFocusProjectVersion", "string", EASE_FOCUS_PROJECT_VERSION),
    ]
    header_xml = _serialize_soap_hashtable(header_entries)
    header_b64 = base64.b64encode(header_xml)

    entries: List[Tuple[str, str, str]] = [
        ("EASEFocusVersion", "string", EASE_FOCUS_VERSION),
        ("EASEFocusProjectVersion", "string", EASE_FOCUS_PROJECT_VERSION),
        ("AdditionalS4Data59333950", "base64", _EMPTY_S4_DATA_B64),
        ("Project.Title", "string", title),
        ("Project.Author", "string", ""),
        ("Project.Company", "string", ""),
        ("Project.Notes", "string", notes),
        ("Project.Origin.X", "string", "0"),
        ("Project.Origin.Y", "string", "0"),
        ("Project.Temperature", "string", "20"),
        ("Project.Humidity", "string", "60"),
        ("Project.Pressure", "string", "101000"),
        ("Project.EarHeightSitting", "string", "1.2"),
        ("Project.EarHeightStanding", "string", "1.7"),
        ("Project.EarHeightCustom", "string", "1.2"),
        ("Project.SoundSourcesManager.Count", "string", "0"),
        ("Project.MappingSoundsources.Count", "string", "0"),
        ("Project.ReceiverManager.FreeReceiversCount", "string", "0"),
        ("Project.SectionPlaneManager.Count", "string", "0"),
        ("Project.AudienceZoneManager.AudienceAreaGroups.Count", "string", "0"),
    ]
    for i in range(30):
        entries.append((f"Project.NoiseLevel.N[{i}]", "string", DEFAULT_NOISE_LEVEL_DB))

    attachments: List[Tuple[str, bytes]] = []
    if (
        layout_png_bytes is not None
        and img_width_px is not None
        and img_height_px is not None
        and world_x0_m is not None
        and world_x1_m is not None
        and world_y0_m is not None
        and world_y1_m is not None
    ):
        md5_b64 = base64.b64encode(hashlib.md5(layout_png_bytes).digest()).decode("ascii")
        world_w_m = float(world_x1_m) - float(world_x0_m)
        entries.extend([
            ("Project.LayoutBitmap.IsEmpty", "string", "0"),
            ("Project.LayoutBitmap.Opacity", "string", "80"),
            ("Project.LayoutBitmap.PointA.X", "string", "0"),
            ("Project.LayoutBitmap.PointA.Y", "string", "0"),
            ("Project.LayoutBitmap.PointB.X", "string", str(int(img_width_px))),
            ("Project.LayoutBitmap.PointB.Y", "string", "0"),
            ("Project.LayoutBitmap.Distance", "string", _fmt_float(world_w_m)),
            ("Project.LayoutBitmap.RealPositionPointA.X", "string", _fmt_float(world_x0_m)),
            ("Project.LayoutBitmap.RealPositionPointA.Y", "string", _fmt_float(world_y0_m)),
            ("Project.LayoutBitmap.RawImage.EnclosureMD5", "string", md5_b64),
        ])
        attachments.append(("Project.LayoutBitmap.RawImage", layout_png_bytes))
    else:
        entries.append(("Project.LayoutBitmap.IsEmpty", "string", "1"))

    area_uuids: List[uuid.UUID] = []
    supported_zones: List[Dict[str, Any]] = []
    for z in zones:
        shape = str(z.get("shape", ""))
        if shape not in ("Rectangle", "Trapezoid", "Right Trapezoid"):
            continue
        supported_zones.append(z)

    entries.append(("Project.AudienceZoneManager.Count", "string", str(len(supported_zones))))
    for zi, z in enumerate(supported_zones):
        shape = str(z["shape"])
        ori_deg = float(z["orientation_deg"])
        depth_m = float(z["depth_m"])
        if z.get("anchor_x_m") is not None and z.get("anchor_y_m") is not None:
            cx_m = float(z["anchor_x_m"])
            cy_m = float(z["anchor_y_m"])
        else:
            cx_m, cy_m = _zone_center_m(float(z["front_x_m"]), float(z["front_y_m"]), depth_m, ori_deg)
        zone_uuid = uuid.uuid4()
        area_uuid = uuid.uuid4()
        area_uuids.append(area_uuid)

        zp = f"Project.AudienceZoneManager.Zone[{zi}]"
        entries.extend([
            (f"{zp}.Type", "string", shape),
            (f"{zp}.Label", "string", str(z["label"])),
            (f"{zp}.Guid", "base64", _uuid_to_b64_le(zone_uuid)),
            (f"{zp}.Orientation", "string", f"{ori_deg:.6g}"),
            (f"{zp}.X", "string", _fmt_float(cx_m)),
            (f"{zp}.Y", "string", _fmt_float(cy_m)),
            (f"{zp}.Depth", "string", _fmt_float(depth_m)),
        ])
        if shape == "Rectangle":
            entries.append((f"{zp}.Width", "string", _fmt_float(float(z["front_width_m"]))))
        elif shape == "Right Trapezoid":
            ral = "1" if int(z.get("right_angle_left", 0)) else "0"
            entries.append((f"{zp}.FrontEdge", "string", _fmt_float(max(float(z["front_width_m"]), 0.05))))
            entries.append((f"{zp}.BackEdge", "string", _fmt_float(max(float(z["back_width_m"]), 0.05))))
            entries.append((f"{zp}.RightAngleLeft", "string", ral))
        else:
            entries.append((f"{zp}.FrontEdge", "string", _fmt_float(max(float(z["front_width_m"]), 0.05))))
            entries.append((f"{zp}.BackEdge", "string", _fmt_float(max(float(z["back_width_m"]), 0.05))))

        entries.extend([
            (f"{zp}.LayoutBitmapSide.IsEmpty", "string", "1"),
            (f"{zp}.ReferencePoint.DisplayCoordinatesRelativeToReference", "string", "0"),
            (f"{zp}.ReferencePoint.Z", "string", "0"),
            (f"{zp}.AreaCount", "string", "1"),
            (f"{zp}.Area[0].Label", "string", str(z.get("area_label", "Audience Area 1"))),
            (f"{zp}.Area[0].Guid", "base64", _uuid_to_b64_le(area_uuid)),
            (f"{zp}.Area[0].D1", "string", _fmt_float(float(z["start_d_m"]))),
            (f"{zp}.Area[0].D2", "string", _fmt_float(float(z["end_d_m"]))),
            (f"{zp}.Area[0].Z1", "string", _fmt_float(float(z["start_z_m"]))),
            (f"{zp}.Area[0].Z2", "string", _fmt_float(float(z["end_z_m"]))),
            (f"{zp}.Area[0].EarHeightValue", "string", str(z.get("ear_height_value", "0"))),
            (f"{zp}.Area[0].AnchoredReceiversCount", "string", "0"),
        ])

    entries.append(("Project.MappingAudienceAreas.Count", "string", str(len(area_uuids))))
    for k, au in enumerate(area_uuids):
        entries.append((f"Project.MappingAudienceAreas[{k}].Guid", "string", str(au)))

    gz_attachments: List[Tuple[str, int, bytes]] = []
    if attachments:
        entries.append(("__AttachmentCount", "string", str(len(attachments))))
        for ai, (att_name, raw_bytes) in enumerate(attachments):
            gz_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
            gz_attachments.append((att_name, len(raw_bytes), gz_bytes))
            entries.extend([
                (f"__Attachment[{ai}].Name", "string", att_name),
                (f"__Attachment[{ai}].OrgBytes", "string", str(len(raw_bytes))),
                (f"__Attachment[{ai}].Size", "string", str(len(gz_bytes))),
            ])

    body_bytes = _serialize_soap_hashtable(entries)
    comp_body = gzip.compress(body_bytes, compresslevel=6, mtime=0)

    buf = bytearray()
    buf.extend(_encode_7bit_int(len(header_b64)))
    buf.extend(header_b64)
    buf.append(0x02)
    buf.extend(struct.pack("<II", len(comp_body), len(body_bytes)))
    buf.extend(comp_body)
    for _, _, gz_bytes in gz_attachments:
        buf.extend(gz_bytes)

    out.write_bytes(bytes(buf))
    return out


def read_fc3(path: Path) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, bytes]]:
    """Parse an ``.fc3`` project file into ``(kv_map, attachments)``.

    ``kv_map`` maps each hashtable key to ``(xsi_type, text_value)``.
    ``attachments`` maps each ``__Attachment[i].Name`` to its decompressed bytes.
    """
    data = Path(path).read_bytes()
    hdr_len, pos = _decode_7bit_int(data, 0)
    # Validate header decodes as Base64 XML
    _ = base64.b64decode(data[pos : pos + hdr_len]).decode("utf-8")
    pos += hdr_len

    if pos + 9 > len(data):
        raise ValueError("Truncated .fc3 body header")
    tag = data[pos]
    if tag != 0x02:
        raise ValueError(f"Unsupported .fc3 body chunk tag: {tag:#x}")
    comp_len, decomp_len = struct.unpack("<II", data[pos + 1 : pos + 9])
    gz_start = pos + 9
    gz_end = gz_start + comp_len
    if gz_end > len(data):
        raise ValueError("Truncated .fc3 compressed body")

    xml_bytes = gzip.decompress(data[gz_start:gz_end])
    if len(xml_bytes) != decomp_len:
        raise ValueError(
            f".fc3 decompressed length mismatch: expected {decomp_len}, got {len(xml_bytes)}"
        )

    root = ET.fromstring(xml_bytes.decode("utf-8"))
    by_id = {el.attrib["id"]: el for el in root.iter() if "id" in el.attrib}
    ht = next((el for el in root.iter() if el.tag.endswith("Hashtable")), None)
    if ht is None:
        raise ValueError("No Hashtable found in .fc3 XML body")

    keys_ref = ht.find("Keys").attrib["href"].lstrip("#")  # type: ignore[union-attr]
    vals_ref = ht.find("Values").attrib["href"].lstrip("#")  # type: ignore[union-attr]
    keys = [it.text or "" for it in by_id[keys_ref]]

    xsi_type_attr = "{http://www.w3.org/2001/XMLSchema-instance}type"
    kv: Dict[str, Tuple[str, str]] = {}
    for k, it in zip(keys, by_id[vals_ref]):
        el = by_id[it.attrib["href"].lstrip("#")] if "href" in it.attrib else it
        kv[k] = (el.attrib.get(xsi_type_attr, ""), el.text or "")

    attachments: Dict[str, bytes] = {}
    att_count = int(kv.get("__AttachmentCount", ("", "0"))[1] or "0")
    off = gz_end
    for ai in range(att_count):
        aname = kv[f"__Attachment[{ai}].Name"][1]
        asize = int(kv[f"__Attachment[{ai}].Size"][1])
        aorg = int(kv[f"__Attachment[{ai}].OrgBytes"][1])
        chunk = data[off : off + asize]
        if len(chunk) != asize:
            raise ValueError(f"Truncated .fc3 attachment '{aname}'")
        raw = gzip.decompress(chunk)
        if len(raw) != aorg:
            raise ValueError(
                f".fc3 attachment '{aname}' size mismatch: expected {aorg}, got {len(raw)}"
            )
        attachments[aname] = raw
        off += asize

    return kv, attachments
