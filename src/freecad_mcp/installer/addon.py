"""Put the bridge add-on into FreeCAD's ``Mod`` folder, so the server can join an open window.

FreeCAD itself is asked where that folder is: its place differs by version and platform.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from ..bridge import launcher
from .clients import Result

NAME = "FreeCADMCP"
LOCATION = "server_location.json"
_MARK = "FREECAD_MCP_DATA="


def user_data(exe: Path) -> Path | None:
    """The data folder of the current user, as that FreeCAD reports it."""
    command_line = launcher.find_command_line(exe)
    if command_line is None:
        return None
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV")}
    code = f"import FreeCAD; print('{_MARK}' + FreeCAD.getUserAppDataDir())"
    try:
        done = subprocess.run(  # noqa: S603 - FreeCAD's own executable, fixed arguments
            [str(command_line), "-c", code],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90, env=env,
            stdin=subprocess.DEVNULL,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    line = next((x for x in done.stdout.splitlines() if _MARK in x), "")
    return Path(line.split(_MARK, 1)[1].strip()) if line else None


def installed(data: Path) -> dict | None:
    """What an installed add-on points to, or ``None``."""
    try:
        return json.loads((data / "Mod" / NAME / LOCATION).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def install(data: Path) -> Result:
    package = Path(__file__).resolve().parent.parent
    target = data / "Mod" / NAME
    if target.exists() and not (target / LOCATION).is_file():
        return Result(
            "freecad", "global", "skipped", str(target), "not written by this installer, left alone"
        )
    source = package / "addon" / NAME
    shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    (target / LOCATION).write_text(json.dumps({"package": str(package)}, indent=1), encoding="utf-8")
    return Result("freecad", "global", "added", str(target), "active from FreeCAD's next start")


def uninstall(data: Path) -> Result:
    target = data / "Mod" / NAME
    if not (target / LOCATION).is_file():
        return Result("freecad", "global", "unchanged", str(target), "not installed")
    shutil.rmtree(target)
    return Result("freecad", "global", "removed", str(target))
