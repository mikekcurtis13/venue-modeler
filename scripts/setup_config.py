"""User preferences manager for venue-modeler (stdlib-only).

Stores global defaults at ``~/.config/venue-modeler/config.json``
(respecting ``VENUE_MODELER_CONFIG``, legacy ``ACOUSTIC_VENUE_CONFIG``, and
``XDG_CONFIG_HOME``) and supports optional project-level overrides in
``.venue-modeler.json``.

Effective preference precedence:
  1. Explicit CLI flags / function arguments (always win)
  2. Nearest ancestor ``.venue-modeler.json``
  3. Global ``config.json``
  4. Built-in defaults (``units="ft"``, ``default_targets=["ease5"]``)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

SCHEMA_VERSION = 1
VALID_UNITS: Tuple[str, ...] = ("ft", "m")
DEFAULT_UNITS = "ft"
DEFAULT_TARGETS: Tuple[str, ...] = ("ease5",)
PROJECT_CONFIG_NAME = ".venue-modeler.json"

TARGET_ALIASES: Dict[str, str] = {
    # Primary format targets
    "ease5": "ease5",
    "ease": "ease5",
    "dxf-3dface": "dxf-3dface",
    "3dface": "dxf-3dface",
    "dxf-polyface": "dxf-polyface",
    "polyface": "dxf-polyface",
    "obj": "obj",
    "dae": "dae",
    "collada": "dae",
    "universal": "universal",
    "sketchup": "universal",
    "universal-sketchup": "universal",
    "underlay": "underlay",
    "worksheet": "underlay",
    "ease-focus-3": "ease-focus-3",
    "focus3": "ease-focus-3",
    "fc3": "fc3",
    "ease-focus-fc3": "fc3",
    # Convenience platform presets
    "fulcrum": "fulcrum",
    "fulcrum-one": "fulcrum",
    "jbl": "jbl",
    "venue-synthesis": "jbl",
    "mapp3d": "mapp3d",
    "mapp": "mapp3d",
    "coda": "coda",
    "coda-audio": "coda",
}

CANONICAL_TARGETS: Tuple[str, ...] = (
    "ease5",
    "dxf-3dface",
    "dxf-polyface",
    "obj",
    "dae",
    "universal",
    "underlay",
    "ease-focus-3",
    "fc3",
    "fulcrum",
    "jbl",
    "mapp3d",
    "coda",
)


def normalize_units(units: str) -> str:
    """Validate and normalize unit preference ('ft' or 'm')."""
    if not isinstance(units, str):
        raise ValueError(f"Invalid units {units!r}. Choose one of: {', '.join(VALID_UNITS)}.")
    cleaned = units.strip().lower()
    if cleaned not in VALID_UNITS:
        raise ValueError(f"Invalid units '{units}'. Choose one of: {', '.join(VALID_UNITS)}.")
    return cleaned


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _url_origin(url: str) -> Tuple[str, str, int]:
    """Return normalized (scheme, hostname, effective_port) for origin comparisons."""
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def sanitize_oda_url(url: str) -> str:
    """Return scheme://host[:port] without path, query, or embedded credentials."""
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parsed.port
    if port is None or (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def normalize_oda_url(url: str) -> str:
    """Validate and normalize an ODA converter base URL.

    Requires ``https://`` for remote hosts; permits ``http://`` only for
    loopback development hosts (``localhost``, ``127.0.0.1``, ``::1``).
    Rejects embedded credentials (``user:pass@``) and missing hostnames.
    """
    if not isinstance(url, str):
        raise ValueError(f"Invalid oda_converter_url {url!r}; expected https:// URL.")
    cleaned = url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("oda_converter_url must not contain embedded username/password credentials.")
    if not host or scheme not in ("http", "https"):
        raise ValueError(
            f"Invalid oda_converter_url '{url}'. Must be a valid https:// URL "
            "(or http:// for localhost/127.0.0.1/::1)."
        )
    if scheme == "http" and host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing insecure http:// oda_converter_url '{url}'. "
            "Use https:// for remote hosts (http:// is allowed only for loopback development)."
        )
    if parsed.query or parsed.fragment:
        raise ValueError(f"Invalid oda_converter_url '{url}'. Omit query parameters and fragments.")
    return cleaned


def normalize_oda_token(token: str) -> str:
    """Validate and normalize a remote ODA bearer token."""
    if not isinstance(token, str) or not token.strip():
        raise ValueError("oda_converter_token must be a non-empty string.")
    return token.strip()


def normalize_targets(targets: Union[str, Sequence[str]]) -> List[str]:
    """Resolve, validate, and deduplicate export target names preserving order."""
    if isinstance(targets, str):
        raw_items = [t.strip() for t in targets.split(",")]
    else:
        raw_items = []
        for item in targets:
            if not isinstance(item, str):
                raise ValueError(f"Invalid target entry {item!r}; expected string.")
            raw_items.extend(t.strip() for t in item.split(","))

    resolved: List[str] = []
    seen = set()
    for item in raw_items:
        if not item:
            continue
        key = item.lower()
        if key not in TARGET_ALIASES:
            valid = ", ".join(CANONICAL_TARGETS)
            raise ValueError(f"Unknown target '{item}'. Valid targets: {valid}.")
        canon = TARGET_ALIASES[key]
        if canon not in seen:
            seen.add(canon)
            resolved.append(canon)

    if not resolved:
        valid = ", ".join(CANONICAL_TARGETS)
        raise ValueError(f"At least one default target is required. Valid targets: {valid}.")
    return resolved


def get_global_config_path() -> Path:
    """Return the global user config path, respecting env overrides."""
    explicit = (
        os.environ.get("VENUE_MODELER_CONFIG", "").strip()
        or os.environ.get("ACOUSTIC_VENUE_CONFIG", "").strip()
    )
    if explicit:
        return Path(explicit).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "venue-modeler" / "config.json"
    return Path.home() / ".config" / "venue-modeler" / "config.json"


def find_project_config_path(start_dir: Optional[Union[str, Path]] = None) -> Optional[Path]:
    """Walk upward from start_dir for the nearest ``.venue-modeler.json``."""
    base = Path(start_dir).expanduser() if start_dir is not None else Path.cwd()
    try:
        resolved = base.resolve()
    except OSError:
        resolved = base
    if resolved.is_file():
        resolved = resolved.parent
    for directory in (resolved, *resolved.parents):
        candidate = directory / PROJECT_CONFIG_NAME
        if candidate.is_file():
            return candidate
    return None


def _read_config_file(path: Path) -> Dict[str, Any]:
    """Read and validate a single JSON config file."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read config file {path}: {exc}") from exc
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in config file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a JSON object.")

    parsed: Dict[str, Any] = {}
    if "units" in data:
        parsed["units"] = normalize_units(data["units"])
    if "default_targets" in data:
        dt = data["default_targets"]
        if not isinstance(dt, (str, list, tuple)):
            raise ValueError(
                f"Invalid 'default_targets' in {path}: expected list of strings or comma-separated string."
            )
        parsed["default_targets"] = normalize_targets(dt)
    if "oda_converter_url" in data and data["oda_converter_url"] is not None:
        parsed["oda_converter_url"] = normalize_oda_url(data["oda_converter_url"])
    if "oda_converter_token" in data and data["oda_converter_token"] is not None:
        parsed["oda_converter_token"] = normalize_oda_token(data["oda_converter_token"])
    return parsed


def load_config(
    start_dir: Optional[Union[str, Path]] = None,
    *,
    include_secrets: bool = False,
) -> Dict[str, Any]:
    """Load merged effective configuration (defaults <- global <- project)."""
    units = DEFAULT_UNITS
    default_targets = list(DEFAULT_TARGETS)
    oda_url: Optional[str] = None
    oda_token: Optional[str] = None
    sources: List[Path] = []
    has_units_or_targets = False

    global_path = get_global_config_path()
    if global_path.is_file():
        g_data = _read_config_file(global_path)
        if "units" in g_data:
            units = g_data["units"]
            has_units_or_targets = True
        if "default_targets" in g_data:
            default_targets = g_data["default_targets"]
            has_units_or_targets = True
        if "oda_converter_url" in g_data:
            oda_url = g_data["oda_converter_url"]
        if "oda_converter_token" in g_data:
            oda_token = g_data["oda_converter_token"]
        sources.append(global_path)

    proj_path = find_project_config_path(start_dir)
    if proj_path is not None:
        # Avoid double-counting if VENUE_MODELER_CONFIG points directly at the project file
        try:
            same_file = global_path.is_file() and proj_path.resolve() == global_path.resolve()
        except OSError:
            same_file = proj_path == global_path
        if not same_file:
            p_data = _read_config_file(proj_path)
            if "units" in p_data:
                units = p_data["units"]
                has_units_or_targets = True
            if "default_targets" in p_data:
                default_targets = p_data["default_targets"]
                has_units_or_targets = True
            if "oda_converter_url" in p_data:
                print(
                    f"[setup_config] WARNING: ignoring oda_converter_url in project-local config {proj_path}; "
                    "remote ODA endpoints must be set in user-global config or ODA_CONVERTER_URL.",
                    file=sys.stderr,
                )
            sources.append(proj_path)

    result: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "units": units,
        "default_targets": default_targets,
        "oda_converter_url": oda_url,
        "oda_converter_token_set": bool(oda_token),
        "configured": has_units_or_targets,
        "sources": [str(p) for p in sources],
        "global_path": str(global_path),
        "project_path": str(proj_path) if proj_path is not None else None,
    }
    if oda_token is not None:
        result["oda_converter_token"] = oda_token if include_secrets else "***"
    return result


def config_exists(start_dir: Optional[Union[str, Path]] = None) -> bool:
    """Return True if a global or project config file is present."""
    return bool(load_config(start_dir)["configured"])


def _resolve_target_path(
    *,
    project: bool = False,
    path: Optional[Union[str, Path]] = None,
    start_dir: Optional[Union[str, Path]] = None,
) -> Path:
    if path is not None:
        return Path(path).expanduser()
    if project:
        base = Path(start_dir).expanduser() if start_dir is not None else Path.cwd()
        return base / PROJECT_CONFIG_NAME
    return get_global_config_path()


def save_config(
    *,
    units: Optional[str] = None,
    default_targets: Optional[Union[str, Sequence[str]]] = None,
    oda_url: Optional[str] = None,
    oda_token: Optional[str] = None,
    clear_oda: bool = False,
    project: bool = False,
    path: Optional[Union[str, Path]] = None,
    start_dir: Optional[Union[str, Path]] = None,
) -> Path:
    """Persist user or project defaults to JSON, preserving unset existing keys."""
    if project and oda_token is not None:
        raise ValueError(
            "Refusing to save oda_converter_token into a project-local file that could be "
            "committed to git; store it in global config or ODA_CONVERTER_TOKEN instead."
        )
    if project and oda_url is not None:
        raise ValueError(
            "Refusing to save oda_converter_url into a project-local file; "
            "store remote converter URLs in user-global config or ODA_CONVERTER_URL instead."
        )

    target = _resolve_target_path(project=project, path=path, start_dir=start_dir)
    existing: Dict[str, Any] = {}
    if target.is_file():
        existing = _read_config_file(target)

    payload: Dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if project:
        # Only persist keys explicitly provided or already present in the project file,
        # so unset keys continue to inherit from the global config.
        if units is not None:
            payload["units"] = normalize_units(units)
        elif "units" in existing:
            payload["units"] = existing["units"]
        if default_targets is not None:
            payload["default_targets"] = normalize_targets(default_targets)
        elif "default_targets" in existing:
            payload["default_targets"] = existing["default_targets"]
    else:
        if units is not None:
            payload["units"] = normalize_units(units)
        elif "units" in existing:
            payload["units"] = existing["units"]
        if default_targets is not None:
            payload["default_targets"] = normalize_targets(default_targets)
        elif "default_targets" in existing:
            payload["default_targets"] = existing["default_targets"]

    if not clear_oda:
        prev_oda_url = existing.get("oda_converter_url")
        eff_oda_url = normalize_oda_url(oda_url) if oda_url is not None else prev_oda_url
        origin_changed = (
            oda_url is not None
            and prev_oda_url is not None
            and _url_origin(eff_oda_url) != _url_origin(prev_oda_url)
        )
        if eff_oda_url is not None:
            payload["oda_converter_url"] = eff_oda_url
        if not project:
            if oda_token is not None:
                eff_oda_token = normalize_oda_token(oda_token)
            elif origin_changed:
                # Clear stale token when switching the saved endpoint origin without a new token.
                eff_oda_token = None
            else:
                eff_oda_token = existing.get("oda_converter_token")
            if eff_oda_token is not None:
                payload["oda_converter_token"] = eff_oda_token

    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    needs_private_mode = "oda_converter_token" in payload
    # tempfile.mkstemp creates the temp file with mode 0600 on POSIX (no world-readable window).
    fd, tmp_name = tempfile.mkstemp(prefix=".cfg_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            if needs_private_mode and hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def reset_config(
    *,
    project: bool = False,
    path: Optional[Union[str, Path]] = None,
    start_dir: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    """Remove the target config file if it exists; return its path or None."""
    target = _resolve_target_path(project=project, path=path, start_dir=start_dir)
    if target.is_file():
        target.unlink()
        return target
    return None


def _find_local_oda_stdlib() -> Optional[Path]:
    """Locate local ODA File Converter across Windows, macOS, and Linux (stdlib-only)."""
    import glob
    import platform
    import re
    import shutil

    def _ver_key(p: Path) -> Tuple[int, ...]:
        nums = [int(m) for m in re.findall(r"\d+", p.parent.name)]
        return tuple(nums) if nums else (0,)

    env_path = os.environ.get("ODA_FILE_CONVERTER", "").strip()
    if env_path:
        p = Path(env_path).expanduser()
        if p.is_file():
            return p

    system = platform.system()
    candidates: List[Path] = []
    if system == "Windows":
        for root in (
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        ):
            if not root:
                continue
            pattern = os.path.join(root, "ODA", "ODAFileConverter*", "ODAFileConverter.exe")
            for match in glob.glob(pattern):
                candidates.append(Path(match))
        candidates.sort(key=_ver_key, reverse=True)
        which = shutil.which("ODAFileConverter")
        if which:
            candidates.append(Path(which))
    elif system == "Darwin":
        mac_paths = [
            Path("/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter"),
            Path.home() / "Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter",
        ]
        candidates.extend(p for p in mac_paths if p.is_file())
        which = shutil.which("ODAFileConverter")
        if which:
            candidates.append(Path(which))
    else:
        which = shutil.which("ODAFileConverter")
        if which:
            candidates.append(Path(which))
        for p in (Path("/usr/bin/ODAFileConverter"), Path("/usr/local/bin/ODAFileConverter")):
            if p.is_file():
                candidates.append(p)
        versioned: List[Path] = []
        for pattern in (
            "/usr/bin/ODAFileConverter*/ODAFileConverter",
            "/opt/ODAFileConverter*/ODAFileConverter",
        ):
            for match in glob.glob(pattern):
                p = Path(match)
                if p.is_file():
                    versioned.append(p)
        versioned.sort(key=_ver_key, reverse=True)
        candidates.extend(versioned)

    return candidates[0] if candidates else None


def check_oda_status(timeout_s: float = 5.0, start_dir: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """Inspect effective ODA backend configuration, local binary, and remote /health."""
    raw_mode = os.environ.get("ODA_MODE", "auto").strip().lower() or "auto"
    if raw_mode not in ("auto", "remote", "local"):
        raise ValueError(f"Invalid ODA_MODE '{raw_mode}'. Expected auto, remote, or local.")

    env_url_present = "ODA_CONVERTER_URL" in os.environ
    env_url = os.environ.get("ODA_CONVERTER_URL", "").strip().rstrip("/")
    env_tok = os.environ.get("ODA_CONVERTER_TOKEN", "").strip()

    cfg_url = ""
    cfg_tok = ""
    cfg_source = "global_config"
    cfg_error: Optional[str] = None
    try:
        merged = load_config(start_dir=start_dir, include_secrets=True)
        cfg_url = str(merged.get("oda_converter_url") or "").strip().rstrip("/")
        cfg_tok = str(merged.get("oda_converter_token") or "").strip()
    except ValueError as exc:
        cfg_error = str(exc)

    remote_url = ""
    remote_tok = ""
    remote_source = "none"
    if raw_mode != "local":
        if env_url_present:
            if env_url:
                remote_url = normalize_oda_url(env_url)
                remote_tok = env_tok or (cfg_tok if cfg_url and _url_origin(cfg_url) == _url_origin(remote_url) else "")
                remote_source = "env"
            else:
                remote_source = "disabled (ODA_CONVERTER_URL='')"
        elif cfg_url:
            remote_url = cfg_url
            remote_tok = env_tok or cfg_tok
            remote_source = cfg_source

    remote_health = "not_checked"
    remote_error: Optional[str] = cfg_error
    remote_ok = False
    if remote_url and raw_mode != "local":
        health_url = f"{remote_url.rstrip('/')}/health"
        req = urllib.request.Request(health_url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                code = getattr(resp, "status", 200)
                if code == 200:
                    remote_health = "ok"
                    remote_ok = True
                else:
                    remote_health = f"http_{code}"
        except urllib.error.HTTPError as exc:
            remote_health = f"http_{exc.code}"
            remote_error = exc.read(65536).decode("utf-8", errors="replace").strip() or str(exc.reason)
        except urllib.error.URLError as exc:
            remote_health = "unreachable"
            remote_error = str(exc.reason)
        except OSError as exc:
            remote_health = "error"
            remote_error = str(exc)

    found_local = _find_local_oda_stdlib()
    local_bin: Optional[str] = str(found_local) if found_local is not None else None

    if raw_mode == "local":
        active_backend = "local" if local_bin else "none"
        ok = bool(local_bin)
    elif raw_mode == "remote":
        active_backend = "remote" if remote_url else "none"
        ok = bool(remote_url and remote_ok)
    else:
        if remote_url:
            active_backend = "remote"
            ok = remote_ok
        elif local_bin:
            active_backend = "local"
            ok = True
        else:
            active_backend = "none"
            ok = False

    return {
        "ok": ok,
        "oda_mode": raw_mode,
        "active_backend": active_backend,
        "remote_url": sanitize_oda_url(remote_url) if remote_url else None,
        "remote_source": remote_source,
        "remote_token_set": bool(remote_tok),
        "remote_health": remote_health,
        "remote_error": remote_error,
        "local_binary": local_bin,
    }


def _print_human_config(
    cfg: Dict[str, Any],
    header: str = "Effective venue-modeler config",
    *,
    reveal_secrets: bool = False,
) -> None:
    print(f"=== {header} ===")
    print(f"Configured:      {'yes' if cfg['configured'] else 'no (using built-in defaults)'}")
    print(f"Units:           {cfg['units']}")
    print(f"Default targets: {', '.join(cfg['default_targets'])}")
    if cfg.get("oda_converter_url") or cfg.get("oda_converter_token_set"):
        tok_disp = cfg.get("oda_converter_token", "not set") if reveal_secrets else ("set (***)" if cfg.get("oda_converter_token_set") else "not set")
        if cfg.get("oda_converter_url"):
            print(f"ODA URL:         {cfg['oda_converter_url']}")
        print(f"ODA Token:       {tok_disp}")
    print(f"Global file:     {cfg['global_path']}")
    if cfg["project_path"]:
        print(f"Project file:    {cfg['project_path']}")
    if cfg["sources"]:
        print(f"Loaded from:     {', '.join(cfg['sources'])}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Configure default units, export targets, and optional remote ODA converter for venue-modeler."
    )
    parser.add_argument("--units", choices=list(VALID_UNITS), help="Default working/display/export units (ft or m)")
    parser.add_argument(
        "--targets",
        help="Comma-separated default export targets (e.g. ease5,fulcrum,jbl)",
    )
    parser.add_argument("--oda-url", help="Remote headless ODA converter base URL (e.g. https://...up.railway.app)")
    parser.add_argument("--oda-token", help="Bearer token for remote ODA converter (stored in global config with mode 0600)")
    parser.add_argument("--oda-token-stdin", action="store_true", help="Read remote ODA bearer token from stdin (avoids shell history / ps exposure)")
    parser.add_argument("--oda-token-prompt", action="store_true", help="Prompt securely via getpass for remote ODA bearer token")
    parser.add_argument("--clear-oda", action="store_true", help="Remove oda_converter_url and oda_converter_token from config")
    parser.add_argument("--reveal-secrets", action="store_true", help="Show unmasked oda_converter_token in --show / --json output")
    parser.add_argument(
        "--project",
        action="store_true",
        help=f"Read/write ./{PROJECT_CONFIG_NAME} instead of global config",
    )
    parser.add_argument("--show", action="store_true", help="Show effective merged configuration")
    parser.add_argument("--check-oda", action="store_true", help="Check effective ODA backend, local binary, and remote /health status")
    parser.add_argument("--json", action="store_true", help="Output result as JSON")
    parser.add_argument("--reset", action="store_true", help="Remove global (or --project) config file")
    args = parser.parse_args(argv)

    try:
        token_sources = sum(bool(x) for x in (args.oda_token is not None, args.oda_token_stdin, args.oda_token_prompt))
        if token_sources > 1:
            raise ValueError("Pass only one of --oda-token, --oda-token-stdin, or --oda-token-prompt.")
        eff_oda_token = args.oda_token
        if args.oda_token_stdin:
            eff_oda_token = sys.stdin.read().strip()
            if not eff_oda_token:
                raise ValueError("No token received on stdin for --oda-token-stdin.")
        elif args.oda_token_prompt:
            import getpass

            eff_oda_token = getpass.getpass("Remote ODA bearer token: ").strip()
            if not eff_oda_token:
                raise ValueError("Empty token entered for --oda-token-prompt.")

        if args.check_oda:
            info = check_oda_status()
            if args.json:
                print(json.dumps(info, indent=2))
            else:
                print("=== ODA Converter Status ===")
                print(f"ODA_MODE:        {info['oda_mode']}")
                print(f"Active backend:  {info['active_backend']}")
                if info["remote_url"]:
                    print(f"Remote URL:      {info['remote_url']} (source: {info['remote_source']})")
                    print(f"Remote token:    {'set' if info['remote_token_set'] else 'not set'}")
                    print(f"Remote health:   {info['remote_health']}")
                    if info["remote_error"]:
                        print(f"Remote detail:   {info['remote_error']}")
                else:
                    print("Remote URL:      not configured")
                print(f"Local binary:    {info['local_binary'] or 'not found'}")
            return 0 if info["ok"] else 1

        if args.reset:
            removed = reset_config(project=args.project)
            if args.json:
                print(json.dumps({"reset": True, "removed": str(removed) if removed else None}, indent=2))
            elif removed is not None:
                print(f"Removed config: {removed}")
            else:
                print("No config file found to remove.")
            return 0

        if (
            args.units is not None
            or args.targets is not None
            or args.oda_url is not None
            or eff_oda_token is not None
            or args.clear_oda
        ):
            saved = save_config(
                units=args.units,
                default_targets=args.targets,
                oda_url=args.oda_url,
                oda_token=eff_oda_token,
                clear_oda=args.clear_oda,
                project=args.project,
            )
            cfg = load_config(include_secrets=args.reveal_secrets)
            if args.json:
                print(json.dumps(cfg, indent=2))
            else:
                print(f"Saved config -> {saved}")
                _print_human_config(cfg, reveal_secrets=args.reveal_secrets)
            return 0

        if args.show or args.json:
            cfg = load_config(include_secrets=args.reveal_secrets)
            if args.json:
                print(json.dumps(cfg, indent=2))
            else:
                _print_human_config(cfg, reveal_secrets=args.reveal_secrets)
            return 0

        if sys.stdin.isatty():
            cur = load_config()
            try:
                u_in = input(f"Preferred units [ft/m] ({cur['units']}): ").strip()
                t_default = ",".join(cur["default_targets"])
                t_in = input(f"Default export targets (comma-separated) ({t_default}): ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nCancelled.", file=sys.stderr)
                return 130
            eff_u = u_in if u_in else cur["units"]
            eff_t = t_in if t_in else t_default
            saved = save_config(units=eff_u, default_targets=eff_t, project=args.project)
            print(f"Saved config -> {saved}")
            _print_human_config(load_config())
            return 0

        cfg = load_config()
        _print_human_config(cfg)
        print("\nExample:")
        print("  python scripts/setup_config.py --units ft --targets ease5,fulcrum,jbl")
        return 0
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
