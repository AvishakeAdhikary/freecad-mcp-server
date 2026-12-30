"""Reusable part files: the user's own folder, and FreeCAD's parts library add-on."""

from __future__ import annotations

import os
from pathlib import Path

from ...util.result import ToolError
from ..session import app

_FILES = {".fcstd": 0, ".step": 1, ".stp": 1}


def roots(session) -> list[Path]:
    """Library folders in order: the configured one first."""
    out = []
    if session.config.parts_library:
        folder = Path(session.config.parts_library).expanduser()
        if not folder.is_dir():
            raise ToolError(
                "FILE_NOT_FOUND",
                f"The parts library folder {folder} does not exist.",
                hint="Check FREECAD_MCP_PARTS_LIBRARY.",
            )
        out.append(folder)
    addon = Path(app().getUserAppDataDir()) / "Mod" / "parts_library"
    if addon.is_dir():
        out.append(addon)
    if not out:
        raise ToolError(
            "REQUIRES_ADDON", "There is no parts library.",
            hint="Set FREECAD_MCP_PARTS_LIBRARY to a folder of part files, or ask the user before installing FreeCAD's "
            "own library (a large download) with add_addin('parts_library'). Standard fasteners: browse_fasteners.",
        )  # fmt: skip
    return out


def browse(session, folder: str | None = None, query: str | None = None, *, limit: int = 50) -> dict:
    """Folders and parts at one level, or parts anywhere below it whose path has every query word."""
    places = roots(session)
    here = [base / folder for base in places] if folder else places
    here = [p for p in here if p.is_dir() and any(_inside(p, base) for base in places)]
    if not here:
        raise ToolError(
            "ENTITY_NOT_FOUND",
            f"The library has no folder '{folder}'.",
            hint="Call without folder to see the first level.",
        )
    words = (query or "").lower().split()
    folders: dict[str, int] = {}
    parts: list[dict] = []
    for start in here:
        found = _parts(start)
        for path in found:
            below = path.relative_to(start)
            if words:
                if all(w in below.as_posix().lower() for w in words):
                    parts.append({"name": path.stem, "file": path.as_posix()})
            elif len(below.parts) > 1:
                folders[below.parts[0]] = folders.get(below.parts[0], 0) + 1
            else:
                parts.append({"name": path.stem, "file": path.as_posix()})
    out: dict = {"part_count": len(parts)}
    if folders:
        out["folders"] = dict(sorted(folders.items()))
    out["parts"] = parts[:limit]
    if len(parts) > limit:
        out["more"] = len(parts) - limit
    if parts:
        out["use"] = {"op": "component", "file": parts[0]["file"]}
    return out


def _inside(path: Path, base: Path) -> bool:
    return path.resolve().is_relative_to(base.resolve())


def _parts(start: Path) -> list[Path]:
    """Part files below ``start``, one per name: the native file wins over its STEP twin."""
    best: dict[tuple[str, str], tuple[int, Path]] = {}
    for folder, names, files in os.walk(start):
        names[:] = sorted(n for n in names if not n.startswith("."))
        for file in files:
            stem, suffix = os.path.splitext(file)
            rank = _FILES.get(suffix.lower())
            if rank is not None and rank < best.get((folder, stem), (9,))[0]:
                best[(folder, stem)] = (rank, Path(folder) / file)
    return sorted((path for _rank, path in best.values()), key=lambda p: p.as_posix().lower())
