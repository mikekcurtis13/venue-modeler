"""Read architectural PDF drawing sets for EASE 5 room modeling.

Requires PyMuPDF (`pip install pymupdf`).

Subcommands:
    index <set.pdf> [--thumbs out_dir] [--pages 1-20,35]
          [--contact-sheet out.png] [--title-block] [--cols 4]
          [--max-per-sheet 20] [--tile-dpi 72]
        List every sheet with page number, dimensions, raster/vector counts,
        and title-block text, plus optional thumbnails or paginated contact
        sheets for quick visual triage.

    render <set.pdf> <page> <out.png> [--scale-in-per-ft 0.125] [--dpi 200]
           [--grid-ft 10] [--crop x0,y0,x1,y1] [--crop-norm u0,v0,u1,v1]
        Render a single sheet (or a high-DPI cropped region in sheet feet or
        normalized 0..1 coordinates) with a calibrated feet ruler grid aligned
        to the displayed sheet origin (bottom-left = (0, 0) ft).

    vectors <set.pdf> <page> [--scale-in-per-ft 0.125] [--min-len-ft 2.0]
        Extract vector line, rectangle, and quad edges from a vector PDF in
        displayed sheet feet (handles rotated pages).

    text <set.pdf> <page> [--scale-in-per-ft 0.125] [--pattern "CLG|AFF|EL\\.|TOS"]
        Extract text callouts with bottom-left (x, y) coordinates in displayed
        sheet feet, optionally filtered by a case-insensitive regex.

    calibrate [--pdf-pts <pts> --known-ft <ft>]
              [--x-pts <pts> --x-ft <ft> --y-pts <pts> --y-ft <ft>]
              [--nominal-in-per-ft 0.125] [--skew-deg 0] [--span-ft 100]
        Compute exact inches-per-foot scale and points-per-foot factor from
        single- or dual-axis dimensioned references, including skew/drift checks.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np


def _require_pymupdf():
    try:
        import pymupdf  # type: ignore

        return pymupdf
    except ImportError:
        try:
            import fitz  # type: ignore

            return fitz
        except ImportError as exc:
            raise SystemExit(
                "PyMuPDF is required for pdf_tools.py. Install it with:\n"
                "    pip install pymupdf"
            ) from exc


def _unrotated_pt_to_sheet_ft(page, pt, scale_in_per_ft: float) -> Tuple[float, float]:
    """Convert an unrotated PDF point (from get_drawings/get_text) to displayed sheet feet.

    Displayed sheet feet put (0, 0) at the bottom-left of the displayed page
    (`page.rect`), matching `render`'s ruler axes even on rotated pages.
    """
    pymupdf = _require_pymupdf()
    p = pymupdf.Point(pt) * page.rotation_matrix
    r = page.rect
    ppf = 72.0 * scale_in_per_ft
    return ((float(p.x) - float(r.x0)) / ppf, (float(r.y1) - float(p.y)) / ppf)


def _display_pt_to_sheet_ft(page_rect, x_pt: float, y_pt: float, scale_in_per_ft: float) -> Tuple[float, float]:
    """Convert displayed-page PDF points (`page.rect` frame) to bottom-left sheet feet."""
    ppf = 72.0 * scale_in_per_ft
    return ((float(x_pt) - float(page_rect.x0)) / ppf, (float(page_rect.y1) - float(y_pt)) / ppf)


def _parse_crop_ft(crop_str: str) -> Tuple[float, float, float, float]:
    """Parse 'x0,y0,x1,y1' in sheet feet, validating finiteness and non-zero span."""
    parts = [s.strip() for s in crop_str.split(",")]
    if len(parts) != 4:
        raise ValueError("--crop must have 4 comma-separated numbers: x0,y0,x1,y1 (in feet).")
    try:
        vals = [float(p) for p in parts]
    except ValueError as exc:
        raise ValueError(f"Invalid --crop values '{crop_str}': expected numeric x0,y0,x1,y1.") from exc
    if not all(math.isfinite(v) for v in vals):
        raise ValueError(f"--crop values must be finite: '{crop_str}'.")
    x0, y0, x1, y1 = vals
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"--crop requires x1 > x0 and y1 > y0 (got '{crop_str}').")
    return (x0, y0, x1, y1)


def _crop_ft_to_clip_rect(
    page_rect,
    crop_ft: Tuple[float, float, float, float],
    scale_in_per_ft: float,
):
    """Map a bottom-left sheet-feet crop (x0, y0, x1, y1) to a clamped PyMuPDF display clip Rect."""
    pymupdf = _require_pymupdf()
    x0_ft, y0_ft, x1_ft, y1_ft = crop_ft
    ppf = 72.0 * scale_in_per_ft
    req = pymupdf.Rect(
        float(page_rect.x0) + x0_ft * ppf,
        float(page_rect.y1) - y1_ft * ppf,
        float(page_rect.x0) + x1_ft * ppf,
        float(page_rect.y1) - y0_ft * ppf,
    )
    clamped = req & page_rect
    if clamped.is_empty or clamped.width <= 0 or clamped.height <= 0:
        w_ft = float(page_rect.width) / ppf
        h_ft = float(page_rect.height) / ppf
        raise ValueError(
            f"--crop {crop_ft} does not intersect the sheet (sheet bounds: X [0, {w_ft:.2f}] ft, Y [0, {h_ft:.2f}] ft)."
        )
    return clamped


def _pixmap_extent_ft(page_rect, pix, dpi: int, scale_in_per_ft: float) -> Tuple[float, float, float, float]:
    """Compute exact [x_min_ft, x_max_ft, y_min_ft, y_max_ft] covered by a rendered pixmap."""
    pts_per_px = 72.0 / float(dpi)
    x0_pt = float(pix.x) * pts_per_px
    y0_pt = float(pix.y) * pts_per_px
    x1_pt = float(pix.x + pix.width) * pts_per_px
    y1_pt = float(pix.y + pix.height) * pts_per_px
    x_min_ft, y_max_ft = _display_pt_to_sheet_ft(page_rect, x0_pt, y0_pt, scale_in_per_ft)
    x_max_ft, y_min_ft = _display_pt_to_sheet_ft(page_rect, x1_pt, y1_pt, scale_in_per_ft)
    return (x_min_ft, x_max_ft, y_min_ft, y_max_ft)


def _global_ticks(lo: float, hi: float, step: float) -> np.ndarray:
    """Return grid ticks aligned to global multiples of `step` inside [lo, hi]."""
    start = math.ceil((lo - 1e-9) / step) * step
    end = math.floor((hi + 1e-9) / step) * step
    if end < start:
        return np.array([], dtype=float)
    n = int(round((end - start) / step)) + 1
    return start + np.arange(n, dtype=float) * step


_TITLE_BLOCK_PRESETS = {
    # Normalized bottom-left displayed-sheet coords: (rx0, ry0, rx1, ry1)
    "bottom-right": (0.86, 0.0, 1.0, 0.24),
    "bottom-left": (0.0, 0.0, 0.14, 0.24),
    "top-right": (0.86, 0.76, 1.0, 1.0),
    "top-left": (0.0, 0.76, 0.14, 1.0),
}

_STANDARD_ARCH_SCALES = [
    ('1/16" = 1\'-0"', 1.0 / 16.0),
    ('3/32" = 1\'-0"', 3.0 / 32.0),
    ('1/8" = 1\'-0"', 1.0 / 8.0),
    ('3/16" = 1\'-0"', 3.0 / 16.0),
    ('1/4" = 1\'-0"', 1.0 / 4.0),
    ('3/8" = 1\'-0"', 3.0 / 8.0),
    ('1/2" = 1\'-0"', 1.0 / 2.0),
    ('3/4" = 1\'-0"', 3.0 / 4.0),
    ('1" = 1\'-0"', 1.0),
]


def _parse_page_spec(spec: Optional[str], total_pages: int) -> List[int]:
    """Parse 1-based page range spec like '1-5,40-55,71'."""
    if not spec:
        return list(range(1, total_pages + 1))
    pages: List[int] = []
    seen = set()
    for part in spec.split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            a_s, b_s = tok.split("-", 1)
            try:
                a, b = int(a_s.strip()), int(b_s.strip())
            except ValueError as exc:
                raise ValueError(f"Invalid --pages token '{tok}'.") from exc
            if a < 1 or b < a or b > total_pages:
                raise ValueError(f"Page range '{tok}' out of bounds (1..{total_pages}).")
            for p in range(a, b + 1):
                if p not in seen:
                    seen.add(p)
                    pages.append(p)
        else:
            try:
                p = int(tok)
            except ValueError as exc:
                raise ValueError(f"Invalid --pages token '{tok}'.") from exc
            if p < 1 or p > total_pages:
                raise ValueError(f"Page {p} out of bounds (1..{total_pages}).")
            if p not in seen:
                seen.add(p)
                pages.append(p)
    if not pages:
        raise ValueError(f"No valid pages in --pages '{spec}'.")
    return pages


def _parse_norm_rect(spec: str, flag_name: str) -> Tuple[float, float, float, float]:
    """Parse preset name or normalized bottom-left 'rx0,ry0,rx1,ry1' in [0, 1]."""
    key = spec.strip().lower()
    if key in _TITLE_BLOCK_PRESETS:
        return _TITLE_BLOCK_PRESETS[key]
    parts = [s.strip() for s in spec.split(",")]
    if len(parts) != 4:
        raise ValueError(
            f"{flag_name} must be 'rx0,ry0,rx1,ry1' (normalized 0..1 bottom-left coords)"
            + (f" or a preset ({', '.join(_TITLE_BLOCK_PRESETS)})." if flag_name == "--title-block" else ".")
        )
    try:
        vals = tuple(float(p) for p in parts)
    except ValueError as exc:
        raise ValueError(f"Invalid {flag_name} value '{spec}'.") from exc
    rx0, ry0, rx1, ry1 = vals
    if not all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in vals) or rx1 <= rx0 or ry1 <= ry0:
        raise ValueError(f"{flag_name} requires 0 <= rx0 < rx1 <= 1 and 0 <= ry0 < ry1 <= 1 (got '{spec}').")
    return (rx0, ry0, rx1, ry1)


def _norm_rect_to_clip(page_rect, norm_rect: Tuple[float, float, float, float]):
    """Convert normalized bottom-left [rx0, ry0, rx1, ry1] to a PyMuPDF display clip Rect."""
    pymupdf = _require_pymupdf()
    rx0, ry0, rx1, ry1 = norm_rect
    w = float(page_rect.width)
    h = float(page_rect.height)
    return pymupdf.Rect(
        float(page_rect.x0) + rx0 * w,
        float(page_rect.y1) - ry1 * h,
        float(page_rect.x0) + rx1 * w,
        float(page_rect.y1) - ry0 * h,
    )


def _nearest_arch_scale(in_per_ft: float) -> Tuple[str, float]:
    best_label, best_val = min(_STANDARD_ARCH_SCALES, key=lambda item: abs(item[1] - in_per_ft))
    pct_diff = ((in_per_ft - best_val) / best_val) * 100.0
    return best_label, pct_diff


def _write_contact_sheets(
    doc,
    page_nums: Sequence[int],
    out_path: Path,
    norm_rect: Tuple[float, float, float, float],
    *,
    cols: int = 6,
    max_per_sheet: int = 36,
    tile_dpi: int = 60,
) -> List[Path]:
    """Composite labeled title-block crops into one or more contact-sheet PNGs."""
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise SystemExit("Pillow is required for --contact-sheet (installed with matplotlib).") from exc

    pymupdf = _require_pymupdf()
    if int(tile_dpi) <= 0:
        raise SystemExit("--tile-dpi must be positive.")
    cols = max(1, int(cols))
    max_per_sheet = max(1, int(max_per_sheet))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    chunks = [list(page_nums[i : i + max_per_sheet]) for i in range(0, len(page_nums), max_per_sheet)]
    written: List[Path] = []

    for c_idx, chunk in enumerate(chunks, start=1):
        tiles = []
        for pno in chunk:
            page = doc[pno - 1]
            clip = _norm_rect_to_clip(page.rect, norm_rect)
            max_tile_px = 2000
            eff_tile_dpi = int(tile_dpi)
            tile_max_pt = max(float(clip.width), float(clip.height))
            if tile_max_pt > 0 and (tile_max_pt / 72.0) * eff_tile_dpi > max_tile_px:
                capped_tile = math.floor(max_tile_px * 72.0 / tile_max_pt)
                if capped_tile < 1:
                    raise SystemExit(
                        f"Page {pno} crop ({tile_max_pt / 72.0:.1f} in) is too large to fit within {max_tile_px} px."
                    )
                eff_tile_dpi = capped_tile
            pix = page.get_pixmap(dpi=eff_tile_dpi, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            draw = ImageDraw.Draw(img)
            label = f"p{pno}"
            box_w = max(36, 9 * len(label) + 10)
            draw.rectangle([0, 0, box_w, 20], fill="#FDE047")
            draw.text((5, 4), label, fill="#000000")
            tiles.append(img)

        tw = max(im.width for im in tiles)
        th = max(im.height for im in tiles)
        rows = math.ceil(len(tiles) / cols)
        sheet = Image.new("RGB", (cols * tw, rows * th), "#FFFFFF")
        for idx, im in enumerate(tiles):
            sheet.paste(im, ((idx % cols) * tw, (idx // cols) * th))

        if len(chunks) == 1:
            dest = out_path
        else:
            dest = out_path.with_name(f"{out_path.stem}_p{c_idx:02d}{out_path.suffix or '.png'}")
        sheet.save(str(dest))
        written.append(dest)
    return written


def cmd_index(
    pdf_path: Path,
    thumbs_dir: Optional[Path],
    *,
    pages_spec: Optional[str] = None,
    contact_sheet: Optional[Path] = None,
    title_block: str = "bottom-right",
    cols: int = 6,
    max_per_sheet: int = 36,
    tile_dpi: int = 60,
) -> int:
    pymupdf = _require_pymupdf()
    with pymupdf.open(str(pdf_path)) as doc:
        try:
            page_nums = _parse_page_spec(pages_spec, len(doc))
            norm_rect = _parse_norm_rect(title_block, "--title-block")
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

        if thumbs_dir:
            thumbs_dir.mkdir(parents=True, exist_ok=True)

        raster_count = 0
        print(f"=== PDF Sheet Index: {pdf_path.name} ({len(doc)} pages) ===")
        for i in page_nums:
            page = doc[i - 1]
            rect = page.rect
            w_in, h_in = rect.width / 72.0, rect.height / 72.0
            words = [w.strip() for w in page.get_text("text").splitlines() if w.strip()]
            if words:
                summary = " | ".join(words)[:140]
            else:
                n_imgs = len(page.get_images(full=False))
                n_drawings = len(page.get_drawings())
                if n_imgs > 0:
                    if n_drawings > 0:
                        summary = f"[raster: {n_imgs} img, {n_drawings} paths, 0 text]"
                    else:
                        raster_count += 1
                        summary = f"[raster: {n_imgs} img, 0 text]"
                elif n_drawings > 0:
                    summary = f"[vector: {n_drawings} paths, 0 text, 0 img]"
                else:
                    summary = "[empty: 0 text, 0 img]"
            print(f"Page {i:3d} ({w_in:4.1f}x{h_in:4.1f} in): {summary}")
            if thumbs_dir:
                pix = page.get_pixmap(dpi=60, colorspace=pymupdf.csRGB, alpha=False)
                pix.save(str(thumbs_dir / f"page_{i:03d}.png"))

        if thumbs_dir:
            print(f"Saved thumbnails -> {thumbs_dir}")
        if contact_sheet is not None:
            sheets = _write_contact_sheets(
                doc,
                page_nums,
                contact_sheet,
                norm_rect,
                cols=cols,
                max_per_sheet=max_per_sheet,
                tile_dpi=tile_dpi,
            )
            for s in sheets:
                print(f"Saved title-block contact sheet -> {s}")
        if raster_count > 0 and raster_count >= len(page_nums) * 0.5 and contact_sheet is None:
            print(
                f"NOTE: {raster_count}/{len(page_nums)} listed pages are image-only raster scans. "
                "Re-run with --contact-sheet sheets.png --title-block bottom-right to triage sheet numbers quickly."
            )
    return 0


def cmd_render(
    pdf_path: Path,
    page_num: int,
    out_png: Path,
    scale_in_per_ft: float,
    dpi: int,
    grid_step_ft: float,
    crop_str: Optional[str] = None,
    crop_norm_str: Optional[str] = None,
) -> int:
    if (
        not math.isfinite(scale_in_per_ft)
        or scale_in_per_ft <= 0
        or not math.isfinite(grid_step_ft)
        or grid_step_ft <= 0
    ):
        raise SystemExit("--scale-in-per-ft and --grid-ft must be finite positive numbers.")
    if dpi <= 0:
        raise SystemExit("--dpi must be positive.")
    if crop_str is not None and crop_norm_str is not None:
        raise SystemExit("Pass either --crop or --crop-norm, not both.")

    crop_ft: Optional[Tuple[float, float, float, float]] = None
    crop_norm: Optional[Tuple[float, float, float, float]] = None
    try:
        if crop_str is not None:
            crop_ft = _parse_crop_ft(crop_str)
        if crop_norm_str is not None:
            crop_norm = _parse_norm_rect(crop_norm_str, "--crop-norm")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    pymupdf = _require_pymupdf()
    with pymupdf.open(str(pdf_path)) as doc:
        if page_num < 1 or page_num > len(doc):
            raise SystemExit(f"Page {page_num} out of range (1..{len(doc)}).")

        page = doc[page_num - 1]
        page_rect = page.rect
        clip = None
        if crop_ft is not None:
            try:
                clip = _crop_ft_to_clip_rect(page_rect, crop_ft, scale_in_per_ft)
            except ValueError as exc:
                raise SystemExit(str(exc)) from exc
        elif crop_norm is not None:
            clip = _norm_rect_to_clip(page_rect, crop_norm)

        # Memory guard: strictly cap DPI for both full-page and cropped renders at 6000 px.
        max_plot_px = 6000
        render_dpi = max(1, int(round(float(dpi))))
        target_rect = clip if clip is not None else page_rect
        max_pt = max(float(target_rect.width), float(target_rect.height))
        est_long_px = (max_pt / 72.0) * render_dpi
        if max_pt > 0 and est_long_px > max_plot_px:
            capped_dpi = math.floor(max_plot_px * 72.0 / max_pt)
            if capped_dpi < 1:
                raise SystemExit(
                    f"Target region ({max_pt / 72.0:.1f} in) exceeds {max_plot_px} px even at 1 DPI."
                )
            kind = "cropped" if clip is not None else "full-page"
            print(
                f"NOTE: Capping {kind} render DPI {render_dpi} -> {capped_dpi} to stay within {max_plot_px} px.",
                file=sys.stderr,
            )
            render_dpi = capped_dpi

        pix = page.get_pixmap(dpi=render_dpi, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        x0_ft, x1_ft, y0_ft, y1_ft = _pixmap_extent_ft(page_rect, pix, render_dpi, scale_in_per_ft)

        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        out_dpi = 150
        scale_px = min(1.0, max_plot_px / max(pix.width, pix.height, 1))
        plot_w_in = max(pix.width * scale_px / out_dpi, 6.0)
        plot_h_in = max(pix.height * scale_px / out_dpi, 4.5)
        fig, ax = plt.subplots(figsize=(plot_w_in + 1.4, plot_h_in + 1.2), dpi=out_dpi)

        ax.imshow(img, extent=[x0_ft, x1_ft, y0_ft, y1_ft], origin="upper", interpolation="none")
        ax.set_xticks(_global_ticks(x0_ft, x1_ft, grid_step_ft))
        ax.set_yticks(_global_ticks(y0_ft, y1_ft, grid_step_ft))
        ax.set_xlim(x0_ft, x1_ft)
        ax.set_ylim(y0_ft, y1_ft)
        ax.grid(True, color="#0EA5E9", linestyle="--", linewidth=0.5, alpha=0.55)
        ax.set_xlabel("X (ft)")
        ax.set_ylabel("Y (ft)")
        crop_tag = f" | crop [{x0_ft:.1f}, {y0_ft:.1f}]–[{x1_ft:.1f}, {y1_ft:.1f}] ft" if clip is not None else ""
        ax.set_title(f"{pdf_path.name} — Page {page_num} (scale {scale_in_per_ft}\" = 1'-0\"{crop_tag})")

        out_png.parent.mkdir(parents=True, exist_ok=True)
        fig.tight_layout()
        fig.savefig(str(out_png), dpi=out_dpi)
        plt.close(fig)
        print(f"Rendered page {page_num} ({pix.width}x{pix.height} px, {grid_step_ft} ft grid) -> {out_png}")
    return 0


def cmd_vectors(
    pdf_path: Path,
    page_num: int,
    scale_in_per_ft: float,
    min_len_ft: float,
) -> int:
    if not math.isfinite(scale_in_per_ft) or scale_in_per_ft <= 0:
        raise SystemExit("--scale-in-per-ft must be a finite positive number.")
    if not math.isfinite(min_len_ft) or min_len_ft < 0:
        raise SystemExit("--min-len-ft must be a finite non-negative number.")

    pymupdf = _require_pymupdf()
    with pymupdf.open(str(pdf_path)) as doc:
        if page_num < 1 or page_num > len(doc):
            raise SystemExit(f"Page {page_num} out of range (1..{len(doc)}).")

        page = doc[page_num - 1]

        def emit_seg(p1, p2) -> Optional[Tuple[float, float, float, float, float]]:
            x0, y0 = _unrotated_pt_to_sheet_ft(page, p1, scale_in_per_ft)
            x1, y1 = _unrotated_pt_to_sheet_ft(page, p2, scale_in_per_ft)
            length = math.hypot(x1 - x0, y1 - y0)
            return (x0, y0, x1, y1, length) if length >= min_len_ft else None

        print("x0_ft,y0_ft,x1_ft,y1_ft,length_ft")
        count = 0
        for drawing in page.get_drawings():
            for item in drawing.get("items", []):
                kind = item[0]
                pairs: List[Tuple] = []
                if kind == "l":
                    pairs.append((item[1], item[2]))
                elif kind == "re":
                    r = item[1]
                    corners = [r.tl, r.tr, r.br, r.bl]
                    pairs.extend((corners[i], corners[(i + 1) % 4]) for i in range(4))
                elif kind == "qu":
                    q = item[1]
                    corners = [q.ul, q.ur, q.lr, q.ll]
                    pairs.extend((corners[i], corners[(i + 1) % 4]) for i in range(4))

                for p1, p2 in pairs:
                    seg = emit_seg(p1, p2)
                    if seg is not None:
                        print(f"{seg[0]:.3f},{seg[1]:.3f},{seg[2]:.3f},{seg[3]:.3f},{seg[4]:.3f}")
                        count += 1

        print(f"# Extracted {count} vector segments >= {min_len_ft} ft", file=sys.stderr)
    return 0


def extract_page_text(
    pdf_path: Path,
    page_num: int,
    scale_in_per_ft: float = 0.125,
    pattern: Optional[str] = None,
) -> List[Tuple[float, float, str]]:
    """Extract normalized text lines with displayed-sheet bottom-left (x_ft, y_ft)."""
    if not math.isfinite(scale_in_per_ft) or scale_in_per_ft <= 0:
        raise ValueError("--scale-in-per-ft must be a finite positive number.")

    try:
        rx = re.compile(pattern, re.IGNORECASE) if pattern else None
    except re.error as exc:
        raise ValueError(f"Invalid --pattern regex '{pattern}': {exc}") from exc
    pymupdf = _require_pymupdf()
    rows: List[Tuple[float, float, str]] = []

    with pymupdf.open(str(pdf_path)) as doc:
        if page_num < 1 or page_num > len(doc):
            raise ValueError(f"Page {page_num} out of range (1..{len(doc)}).")

        page = doc[page_num - 1]
        data = page.get_text("dict")
        for block in data.get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                clean = " ".join("".join(s.get("text", "") for s in spans).split())
                if not clean:
                    continue
                if rx and not rx.search(clean):
                    continue
                bbox = line.get("bbox")
                if not bbox or len(bbox) != 4:
                    continue
                # Transform all 4 corners through rotation_matrix so bottom-left is
                # always true displayed bottom-left regardless of /Rotate.
                corners = [
                    _unrotated_pt_to_sheet_ft(page, (bbox[0], bbox[1]), scale_in_per_ft),
                    _unrotated_pt_to_sheet_ft(page, (bbox[2], bbox[1]), scale_in_per_ft),
                    _unrotated_pt_to_sheet_ft(page, (bbox[2], bbox[3]), scale_in_per_ft),
                    _unrotated_pt_to_sheet_ft(page, (bbox[0], bbox[3]), scale_in_per_ft),
                ]
                x_ft = min(c[0] for c in corners)
                y_ft = min(c[1] for c in corners)
                rows.append((x_ft, y_ft, clean))

    return rows


def cmd_text(
    pdf_path: Path,
    page_num: int,
    scale_in_per_ft: float,
    pattern: Optional[str],
) -> int:
    try:
        rows = extract_page_text(pdf_path, page_num, scale_in_per_ft=scale_in_per_ft, pattern=pattern)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    for x_ft, y_ft, clean in rows:
        print(f"({x_ft:.2f}, {y_ft:.2f}) ft : {clean}")
    print(f"--- {len(rows)} matching text lines ---")
    return 0


def cmd_calibrate(
    pdf_pts: Optional[float] = None,
    known_ft: Optional[float] = None,
    *,
    x_pts: Optional[float] = None,
    x_ft: Optional[float] = None,
    y_pts: Optional[float] = None,
    y_ft: Optional[float] = None,
    nominal_in_per_ft: Optional[float] = None,
    skew_deg: Optional[float] = None,
    span_ft: float = 100.0,
) -> int:
    if not math.isfinite(span_ft) or span_ft <= 0:
        raise SystemExit("--span-ft must be a finite positive number.")
    if nominal_in_per_ft is not None and (not math.isfinite(nominal_in_per_ft) or nominal_in_per_ft <= 0):
        raise SystemExit("--nominal-in-per-ft must be a finite positive number.")
    if skew_deg is not None and (not math.isfinite(skew_deg) or abs(skew_deg) >= 89.0):
        raise SystemExit("--skew-deg must be a finite angle strictly between -89 and 89 degrees.")

    dual_any = any(v is not None for v in (x_pts, x_ft, y_pts, y_ft))
    if dual_any:
        if any(v is None or not math.isfinite(float(v)) or float(v) <= 0 for v in (x_pts, x_ft, y_pts, y_ft)):
            raise SystemExit("Dual-axis mode requires finite positive --x-pts, --x-ft, --y-pts, and --y-ft.")
        px = float(x_pts) / float(x_ft)
        py = float(y_pts) / float(y_ft)
        ix = px / 72.0
        iy = py / 72.0
        nx_label, nx_pct = _nearest_arch_scale(ix)
        ny_label, ny_pct = _nearest_arch_scale(iy)
        disagree_pct = abs(px - py) / max(px, py) * 100.0
        span_err_ft = span_ft * (disagree_pct / 100.0)
        print(f"X axis: {px:.4f} pt/ft | {ix:.6f} in/ft (nearest {nx_label}, {nx_pct:+.2f}%)")
        print(f"Y axis: {py:.4f} pt/ft | {iy:.6f} in/ft (nearest {ny_label}, {ny_pct:+.2f}%)")
        if nominal_in_per_ft is not None:
            sx_pct = (ix / nominal_in_per_ft - 1.0) * 100.0
            sy_pct = (iy / nominal_in_per_ft - 1.0) * 100.0
            print(f"Vs nominal {nominal_in_per_ft:.4f} in/ft: X {sx_pct:+.2f}%, Y {sy_pct:+.2f}%")
        print(
            f"Perpendicular disagreement: {disagree_pct:.2f}% "
            f"(~{span_err_ft:.2f} ft / {span_err_ft * 12.0:.1f} in over {span_ft:.0f} ft)"
        )
        if skew_deg is not None:
            elev_err_ft = span_ft * math.tan(math.radians(abs(skew_deg)))
            print(
                f"Scan skew ({skew_deg:.2f} deg): ~{elev_err_ft:.2f} ft "
                f"({elev_err_ft * 12.0:.1f} in) apparent drift over {span_ft:.0f} ft"
            )
        if disagree_pct > 3.0:
            print("ERROR: X/Y scales disagree by >3.0% — stop and verify reference dimensions.")
            return 1
        if disagree_pct > 0.5:
            print("WARN: X/Y scales disagree by >0.5% — apply separate X/Y scale factors on large spans.")
        return 0

    if (
        known_ft is None
        or pdf_pts is None
        or not math.isfinite(float(known_ft))
        or not math.isfinite(float(pdf_pts))
        or float(known_ft) <= 0
        or float(pdf_pts) <= 0
    ):
        raise SystemExit("Pass finite positive --pdf-pts and --known-ft (or --x-pts/--x-ft/--y-pts/--y-ft).")
    pts_per_ft = pdf_pts / known_ft
    in_per_ft = pts_per_ft / 72.0
    near_label, near_pct = _nearest_arch_scale(in_per_ft)
    print(f"Points per foot: {pts_per_ft:.4f} pt/ft")
    print(f"Inches per foot: {in_per_ft:.6f} in/ft  (nearest standard {near_label}, {near_pct:+.2f}%)")
    if nominal_in_per_ft is not None and nominal_in_per_ft > 0:
        s_pct = (in_per_ft / nominal_in_per_ft - 1.0) * 100.0
        print(f"Vs nominal {nominal_in_per_ft:.4f} in/ft: {s_pct:+.2f}%")
    if skew_deg is not None:
        elev_err_ft = span_ft * math.tan(math.radians(abs(skew_deg)))
        print(
            f"Scan skew ({skew_deg:.2f} deg): ~{elev_err_ft:.2f} ft "
            f"({elev_err_ft * 12.0:.1f} in) apparent drift over {span_ft:.0f} ft"
        )
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and measure architectural PDF drawing sets.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_idx = sub.add_parser("index", help="List PDF sheets and optionally save thumbnails or title-block contact sheets")
    p_idx.add_argument("pdf", help="Path to PDF drawing set")
    p_idx.add_argument("--thumbs", help="Directory to write thumbnail PNGs")
    p_idx.add_argument("--pages", help="1-based page subset, e.g. '1-5,40-55,71'")
    p_idx.add_argument("--contact-sheet", help="Output PNG path for labeled title-block contact sheet (auto-paginates)")
    p_idx.add_argument(
        "--title-block",
        default="bottom-right",
        help="Title-block crop preset (bottom-right, bottom-left, top-right, top-left) or normalized rx0,ry0,rx1,ry1",
    )
    p_idx.add_argument("--cols", type=int, default=6, help="Columns per contact sheet (default 6)")
    p_idx.add_argument("--max-per-sheet", type=int, default=36, help="Max tiles per contact sheet page (default 36)")
    p_idx.add_argument("--tile-dpi", type=int, default=60, help="DPI for contact-sheet title-block crops (default 60)")

    p_ren = sub.add_parser("render", help="Render a PDF page (or cropped region) with a calibrated feet ruler grid")
    p_ren.add_argument("pdf", help="Path to PDF drawing set")
    p_ren.add_argument("page", type=int, help="1-based page number")
    p_ren.add_argument("output", help="Output PNG path")
    p_ren.add_argument("--scale-in-per-ft", type=float, default=0.125, help='Scale in inches per foot (default 0.125 = 1/8"=1\')')
    p_ren.add_argument("--dpi", type=int, default=200, help="Render DPI (default 200)")
    p_ren.add_argument("--grid-ft", type=float, default=10.0, help="Ruler grid spacing in feet (default 10)")
    p_ren.add_argument("--crop", help="Optional crop window in sheet feet: x0,y0,x1,y1 (bottom-left origin)")
    p_ren.add_argument("--crop-norm", help="Optional normalized crop window (0..1 bottom-left): rx0,ry0,rx1,ry1")

    p_vec = sub.add_parser("vectors", help="Extract vector line/rect/quad segments in feet")
    p_vec.add_argument("pdf", help="Path to PDF drawing set")
    p_vec.add_argument("page", type=int, help="1-based page number")
    p_vec.add_argument("--scale-in-per-ft", type=float, default=0.125, help="Scale in inches per foot")
    p_vec.add_argument("--min-len-ft", type=float, default=2.0, help="Minimum segment length in feet")

    p_txt = sub.add_parser("text", help="Extract text callouts with (x, y) sheet coordinates in feet")
    p_txt.add_argument("pdf", help="Path to PDF drawing set")
    p_txt.add_argument("page", type=int, help="1-based page number")
    p_txt.add_argument("--scale-in-per-ft", type=float, default=0.125, help="Scale in inches per foot")
    p_txt.add_argument("--pattern", help="Case-insensitive regex filter (e.g. 'CLG|AFF|EL\\.|TOS|STAGE')")

    p_cal = sub.add_parser("calibrate", help="Compute single- or dual-axis scale from measured PDF distances")
    p_cal.add_argument("--pdf-pts", type=float, help="Measured distance in PDF points (1/72 in) for single-axis mode")
    p_cal.add_argument("--known-ft", type=float, help="Known architectural dimension in feet for single-axis mode")
    p_cal.add_argument("--x-pts", type=float, help="Measured X-axis distance in PDF points (dual-axis mode)")
    p_cal.add_argument("--x-ft", type=float, help="Known X-axis architectural dimension in feet")
    p_cal.add_argument("--y-pts", type=float, help="Measured Y-axis distance in PDF points (dual-axis mode)")
    p_cal.add_argument("--y-ft", type=float, help="Known Y-axis architectural dimension in feet")
    p_cal.add_argument("--nominal-in-per-ft", type=float, help="Nominal sheet scale (in/ft) to report scan shrink %")
    p_cal.add_argument("--skew-deg", type=float, help="Measured scan skew angle in degrees to report drift")
    p_cal.add_argument("--span-ft", type=float, default=100.0, help="Room span in feet for error projection (default 100)")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "index":
            return cmd_index(
                Path(args.pdf),
                Path(args.thumbs) if args.thumbs else None,
                pages_spec=args.pages,
                contact_sheet=Path(args.contact_sheet) if args.contact_sheet else None,
                title_block=args.title_block,
                cols=args.cols,
                max_per_sheet=args.max_per_sheet,
                tile_dpi=args.tile_dpi,
            )
        if args.cmd == "render":
            return cmd_render(
                Path(args.pdf),
                args.page,
                Path(args.output),
                args.scale_in_per_ft,
                args.dpi,
                args.grid_ft,
                crop_str=args.crop,
                crop_norm_str=args.crop_norm,
            )
        if args.cmd == "vectors":
            return cmd_vectors(Path(args.pdf), args.page, args.scale_in_per_ft, args.min_len_ft)
        if args.cmd == "text":
            return cmd_text(Path(args.pdf), args.page, args.scale_in_per_ft, args.pattern)
        if args.cmd == "calibrate":
            return cmd_calibrate(
                args.pdf_pts,
                args.known_ft,
                x_pts=args.x_pts,
                x_ft=args.x_ft,
                y_pts=args.y_pts,
                y_ft=args.y_ft,
                nominal_in_per_ft=args.nominal_in_per_ft,
                skew_deg=args.skew_deg,
                span_ft=args.span_ft,
            )
    except Exception as exc:
        handled: Tuple[type, ...] = (OSError, ValueError, RuntimeError)
        try:
            import fitz

            if hasattr(fitz, "FileDataError"):
                handled = handled + (fitz.FileDataError,)
        except ImportError:
            pass
        if isinstance(exc, handled):
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        raise
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
