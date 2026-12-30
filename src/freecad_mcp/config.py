"""
Server configuration.

Resolution order, lowest priority first: built-in defaults, then
``freecad_mcp.json`` (next to the package, or ``$FREECAD_MCP_CONFIG``),
then ``FREECAD_MCP_*`` environment variables. Environment wins so an MCP client
can override settings per-launch without editing files.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_NAME = "freecad_mcp.json"


@dataclass
class Config:
    """Runtime settings for the FreeCAD MCP server."""

    #: Full path to FreeCAD's executable. Empty means find it.
    exe_path: str = ""

    #: ``auto`` (a running FreeCAD, else a window, else headless), ``gui`` or ``headless``.
    mode: str = "auto"

    #: Start FreeCAD when no running instance is found.
    auto_launch: bool = True

    #: Seconds to wait for a freshly launched FreeCAD to answer.
    startup_timeout: float = 180.0

    #: Seconds one request may take. A geometry operation that is still running then
    #: carries on in FreeCAD and is reported as ``TASK_RUNNING``, never sent twice.
    call_timeout: float = 300.0

    #: Default length unit for tool arguments. FreeCAD itself always gets millimetres;
    #: this only governs the tool boundary.
    default_unit: str = "mm"

    #: Allow the ``execute_python`` escape hatch. Disable for shared/untrusted
    #: deployments -- it grants arbitrary code execution inside FreeCAD.
    allow_execute_python: bool = True

    #: Log file path. Empty disables file logging.
    log_file: str = "freecad_mcp.log"

    #: Logging level name.
    log_level: str = "INFO"

    #: Folder of reusable parts for ``browse_parts_library``. Empty: only add-on libraries.
    parts_library: str = ""

    #: Gmsh program for ``fem_analysis``. Empty: the one FreeCAD uses, else its built-in mesher.
    gmsh_path: str = ""

    #: Decimal places for coordinates reported by the analysis tools.
    precision: int = 6

    #: Cap on entities returned by an unfiltered ``analyze_model`` faces/edges
    #: dump, to keep a 50k-face import from flooding the context window.
    max_entities: int = 2000

    #: Where ``execute_cad_plan`` keeps execution checkpoints (JSON). Empty means
    #: ``%LOCALAPPDATA%/freecad-mcp/executions`` (``~/.freecad-mcp/executions``
    #: off Windows).
    state_dir: str = ""

    # -- memory guard (see memory.py) -----------------------------------------

    #: Watch free system memory and close idle, saved documents when it runs low.
    memory_guard: bool = True

    #: Below this much free physical memory (or free commit), act.
    memory_min_free_mb: int = 1024

    #: ... or below this share of total physical memory.
    memory_min_free_percent: float = 10.0

    #: Below this, refuse operations that load more data (open, new, insert,
    #: plans) instead of letting FreeCAD or the OS run out of memory.
    memory_critical_free_mb: int = 384

    #: Documents with unsaved changes when memory is low: ``ask`` (report them for
    #: the user to confirm), ``auto`` (save the ones with a path, then close) or
    #: ``never`` (report only, never offer).
    memory_save_policy: str = "ask"

    #: A document another agent's server process used this recently is never
    #: closed by this one.
    memory_lease_seconds: float = 900.0

    #: Close idle, saved documents beyond this many open ones. 0 disables.
    memory_max_open_documents: int = 0

    _source: str = field(default="defaults", repr=False)

    def numeric_log_level(self) -> int:
        return getattr(logging, str(self.log_level).upper(), logging.INFO)

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload.pop("_source", None)
        payload["config_source"] = self._source
        return payload


def _config_path() -> Path:
    override = os.environ.get("FREECAD_MCP_CONFIG")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / DEFAULT_CONFIG_NAME


_ENV_MAP = {
    "exe_path": ("FREECAD_MCP_EXE", str),
    "mode": ("FREECAD_MCP_MODE", str),
    "auto_launch": ("FREECAD_MCP_AUTO_LAUNCH", "bool"),
    "startup_timeout": ("FREECAD_MCP_STARTUP_TIMEOUT", float),
    "call_timeout": ("FREECAD_MCP_CALL_TIMEOUT", float),
    "default_unit": ("FREECAD_MCP_DEFAULT_UNIT", str),
    "allow_execute_python": ("FREECAD_MCP_ALLOW_EXEC", "bool"),
    "log_level": ("FREECAD_MCP_LOG_LEVEL", str),
    "log_file": ("FREECAD_MCP_LOG_FILE", str),
    "parts_library": ("FREECAD_MCP_PARTS_LIBRARY", str),
    "gmsh_path": ("FREECAD_MCP_GMSH", str),
    "precision": ("FREECAD_MCP_PRECISION", int),
    "max_entities": ("FREECAD_MCP_MAX_ENTITIES", int),
    "state_dir": ("FREECAD_MCP_STATE_DIR", str),
    "memory_guard": ("FREECAD_MCP_MEMORY_GUARD", "bool"),
    "memory_min_free_mb": ("FREECAD_MCP_MEMORY_MIN_FREE_MB", int),
    "memory_min_free_percent": ("FREECAD_MCP_MEMORY_MIN_FREE_PERCENT", float),
    "memory_critical_free_mb": ("FREECAD_MCP_MEMORY_CRITICAL_FREE_MB", int),
    "memory_save_policy": ("FREECAD_MCP_MEMORY_SAVE_POLICY", str),
    "memory_lease_seconds": ("FREECAD_MCP_MEMORY_LEASE_SECONDS", float),
    "memory_max_open_documents": ("FREECAD_MCP_MEMORY_MAX_OPEN_DOCUMENTS", int),
}

_TRUTHY = {"1", "true", "yes", "on"}
_FALSY = {"0", "false", "no", "off"}


def _coerce(raw: str, kind):
    if kind == "bool":
        lowered = raw.strip().lower()
        if lowered in _TRUTHY:
            return True
        if lowered in _FALSY:
            return False
        raise ValueError(f"expected a boolean, got {raw!r}")
    return kind(raw)


def load_config() -> Config:
    """Build the effective configuration from file plus environment."""
    values: dict = {}
    source = "defaults"

    path = _config_path()
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            known = {f.name for f in fields(Config)} - {"_source"}
            values.update({k: v for k, v in loaded.items() if k in known})
            source = str(path)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Ignoring unreadable config %s: %s", path, exc)

    env_overrides = []
    for name, (env_var, kind) in _ENV_MAP.items():
        raw = os.environ.get(env_var)
        if raw is None:
            continue
        try:
            values[name] = _coerce(raw, kind)
            env_overrides.append(env_var)
        except (TypeError, ValueError) as exc:
            logger.warning("Ignoring %s=%r: %s", env_var, raw, exc)

    if env_overrides:
        source = f"{source} + env({', '.join(env_overrides)})"

    config = Config(**values)
    config._source = source
    return config


def save_config(config: Config, path: Path | None = None) -> Path:
    """Persist ``config`` as JSON and return the path written."""
    target = path or _config_path()
    payload = {k: v for k, v in asdict(config).items() if k != "_source"}
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target
