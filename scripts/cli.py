"""Unified CLI entry point (`venue-modeler <command> [args...]`)."""

from __future__ import annotations

import importlib
import sys
from typing import Dict, Optional, Sequence, Tuple

try:
    from . import __version__
except ImportError:
    __version__ = "0.1.0"

# subcommand -> (module_name, short_description)
_COMMANDS: Dict[str, Tuple[str, str]] = {
    "setup": ("setup_config", "Configure default units, export targets, and optional ODA endpoint"),
    "check": ("check_model", "Validate a DXF/DWG room model, generate 4-view PNG and 3D HTML viewer"),
    "export": ("export_model", "Export canonical EASE 5 model to Fulcrum, JBL, MAPP 3D, OBJ, DAE, Focus 3"),
    "view": ("viewer_html", "Serve a generated _viewer.html file locally on 127.0.0.1"),
    "inspect": ("inspect_cad", "Survey, plot, extract walls, or extract text/dimensions from client CAD"),
    "merge": ("merge_coplanar", "Collapse triangle-soup 3DFACE/MESH CAD exports into clean polyfaces"),
    "transform": ("transform_model", "Losslessly shift origin, rotate, mirror/flip a model (+ optional .xld sync)"),
    "pdf": ("pdf_tools", "Index, render, crop, calibrate, or extract vectors/text from PDF sets"),
    "skp": ("skp_to_dxf", "Convert SketchUp (.skp) or Wavefront (.obj) meshes to raw DXF"),
    "xld": ("xld", "Write, read, validate, or calibrate AFMG .xld loudspeaker files"),
}


def _print_help() -> None:
    lines = [
        f"venue-modeler {__version__}",
        "",
        "Usage: venue-modeler <command> [args...]",
        "",
        "Commands:",
    ]
    width = max(len(k) for k in _COMMANDS) + 2
    for name, (_, desc) in _COMMANDS.items():
        lines.append(f"  {name:<{width}}{desc}")
    lines.extend([
        "",
        "Run `venue-modeler <command> --help` for command-specific options.",
    ])
    print("\n".join(lines))


def _load_subcommand_main(module_name: str):
    if __package__:
        mod = importlib.import_module(f".{module_name}", package=__package__)
    else:
        mod = importlib.import_module(module_name)
    return mod.main


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        _print_help()
        return 0
    if args[0] in ("-V", "--version"):
        print(f"venue-modeler {__version__}")
        return 0

    cmd = args[0].strip().lower()
    if cmd not in _COMMANDS:
        print(
            f"ERROR: Unknown command {args[0]!r}. Available: {', '.join(_COMMANDS)}",
            file=sys.stderr,
        )
        return 2

    module_name, _ = _COMMANDS[cmd]
    fn = _load_subcommand_main(module_name)
    try:
        return int(fn(args[1:]))
    except Exception as exc:
        handled: Tuple[type, ...] = (OSError, ValueError, RuntimeError)
        try:
            import ezdxf

            handled = handled + (ezdxf.DXFError,)
        except ImportError:
            pass
        if isinstance(exc, handled):
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
