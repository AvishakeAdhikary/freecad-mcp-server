"""Find FreeCAD on this machine and start it with the bridge running."""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parent.parent


def candidates() -> list[Path]:
    """Every windowed FreeCAD executable found, newest version first."""
    patterns: list[str] = []
    if sys.platform == "win32":
        for variable, sub in (("LOCALAPPDATA", "Programs"), ("ProgramFiles", ""), ("ProgramW6432", "")):
            base = os.environ.get(variable)
            if base:
                patterns.append(os.path.join(base, sub, "FreeCAD*", "bin", "freecad.exe"))
    elif sys.platform == "darwin":
        patterns += ["/Applications/FreeCAD*.app/Contents/MacOS/FreeCAD"]
        patterns += [str(Path.home() / "Applications/FreeCAD*.app/Contents/MacOS/FreeCAD")]
    else:
        patterns += ["/opt/freecad*/bin/freecad", "/usr/lib/freecad*/bin/freecad", "/snap/bin/freecad"]
        patterns += ["/opt/freecad*/bin/FreeCAD", "/usr/lib/freecad*/bin/FreeCAD"]
    found = [Path(p) for pattern in patterns for p in glob.glob(pattern)]
    for name in ("freecad", "FreeCAD"):
        on_path = shutil.which(name)
        if on_path:
            found.append(Path(on_path))
    unique = {os.path.normcase(str(p.resolve())): p for p in found}
    return sorted(unique.values(), key=_version_key, reverse=True)


def _version_key(path: Path) -> tuple[int, ...]:
    match = re.search(r"freecad[^0-9]*([0-9]+(?:\.[0-9]+)*)", str(path), re.IGNORECASE)
    return tuple(int(n) for n in match.group(1).split(".")) if match else (0,)


def find_freecad(configured: str = "") -> Path | None:
    if configured:
        path = Path(os.path.expandvars(os.path.expanduser(configured)))
        return path if path.is_file() else None
    found = candidates()
    return found[0] if found else None


def find_command_line(gui_exe: Path) -> Path | None:
    """The headless twin of a FreeCAD executable (``freecadcmd``)."""
    if "cmd" in gui_exe.stem.lower():
        return gui_exe
    for name in ("freecadcmd", "FreeCADCmd", "freecad.cmd"):
        twin = gui_exe.with_name(name + gui_exe.suffix)
        if twin.is_file():
            return twin
    on_path = shutil.which("freecadcmd") or shutil.which("FreeCADCmd")
    return Path(on_path) if on_path else None


def has_display() -> bool:
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def launch(exe: Path, *, gui: bool, log_path: Path | None = None) -> subprocess.Popen:
    """Start FreeCAD with the bridge. Its output never reaches our stdout (the MCP transport)."""
    env = {**os.environ, "FREECAD_MCP_PACKAGE": str(_PACKAGE), "FREECAD_MCP_OWNER": str(os.getpid())}
    # The server runs in its own virtual environment; FreeCAD must use its own Python.
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"):
        env.pop(name, None)
    options: dict = {"stdin": subprocess.DEVNULL, "env": env, "close_fds": True}
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        options["creationflags"] = flags if gui else flags | subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    command = [str(exe), str(_PACKAGE / "bridge" / "startup.py")]
    if gui:  # the menu entries, also where the add-on is not installed
        command[1:1] = ["-M", str(_PACKAGE / "addon" / "FreeCADMCP")]
    if log_path is None:
        return subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, **options)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log:
        return subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **options)
