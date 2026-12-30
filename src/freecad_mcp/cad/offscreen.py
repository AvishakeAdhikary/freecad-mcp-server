"""Export drawing sheets from a FreeCAD without a window.

TechDraw lays out dimensions and text only in FreeCAD's window process. A headless
FreeCAD therefore starts a second, invisible one (Qt's ``offscreen`` platform) on
temporary copies of the drawing and the models it shows, and that one writes the files.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from ..util.result import ToolError
from .session import app

_TIMEOUT = 150
_OUTPUT = "output.txt"


def export_pages(doc, jobs: list[tuple[str, Path]]) -> None:
    program = _window_program()
    folder = Path(tempfile.mkdtemp(prefix="freecad-mcp-export-"))
    try:
        order = {
            "document": str(snapshot(doc, folder)),
            "pages": [[n, str(p)] for n, p in jobs],
            "log": str(folder / "log.json"),
        }
        (folder / "job.json").write_text(json.dumps(order), encoding="utf-8")
        _run(program, folder)
        log = folder / "log.json"
        result = (
            json.loads(log.read_text(encoding="utf-8"))
            if log.is_file()
            else {"error": "it stopped without a report"}
        )
        if result.get("error"):
            raise ToolError(
                "EXPORT_FAILED",
                f"The invisible FreeCAD could not export the sheet: {result['error']}.",
                details=_said(folder),
            )
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _window_program() -> str:
    here = Path(app().getHomePath()) / "bin"
    suffix = ".exe" if sys.platform == "win32" else ""
    for name in ("freecad", "FreeCAD"):
        if (here / f"{name}{suffix}").is_file():
            return str(here / f"{name}{suffix}")
    from ..bridge.launcher import candidates

    found = candidates()
    if not found:
        raise ToolError(
            "REQUIRES_GUI",
            "Exporting a sheet needs the windowed FreeCAD program, and only the command-line one was found.",
            hint="Install the full FreeCAD package, or export DXF.",
        )
    return str(found[0])


def _check_plugin(program: str) -> None:
    """Qt reports a missing platform plugin in a message box on Windows, so look first."""
    if sys.platform != "win32":
        return
    home = Path(program).resolve().parent.parent
    places = ("lib/qt6/plugins", "bin", "plugins", "bin/plugins", "lib/qt6", "Library/lib/qt6/plugins")
    if not any((home / place / "platforms" / "qoffscreen.dll").is_file() for place in places):
        raise ToolError(
            "REQUIRES_GUI",
            "This FreeCAD has no 'offscreen' display plugin, so a headless FreeCAD cannot export the sheet.",
            hint="Open FreeCAD's window (FREECAD_MCP_MODE=gui) and export again, or export DXF.",
        )


def _said(folder: Path) -> dict:
    """The end of what the invisible FreeCAD wrote, and where it was if it got stuck."""
    out = {}
    for key, name in (("log", _OUTPUT), ("stuck_at", "stack.txt")):
        path = folder / name
        text = path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""
        if text:
            out[key] = text[-1500:]
    return out


def _run(program: str, folder: Path) -> None:
    _check_plugin(program)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "FREECAD_MCP_EXPORT_JOB": str(folder / "job.json")}
    # With a display at hand Qt's offscreen platform still tries GLX there, and FreeCAD ends at once.
    for name in ("FREECAD_MCP_PACKAGE", "DISPLAY", "WAYLAND_DISPLAY"):
        env.pop(name, None)
    if sys.platform == "win32":  # the offscreen display knows no Windows fonts by itself
        env.setdefault("QT_QPA_FONTDIR", str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"))
    options: dict = {
        "stdin": subprocess.DEVNULL,
        "stderr": subprocess.STDOUT,
        "env": env,
    }
    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    script = Path(__file__).with_name("offscreen_job.py")
    try:
        with open(folder / _OUTPUT, "wb") as output:
            subprocess.run([program, str(script)], timeout=_TIMEOUT, check=False, stdout=output, **options)
    except subprocess.TimeoutExpired:  # run() has already ended the process it started
        raise ToolError(
            "EXPORT_FAILED",
            f"The invisible FreeCAD did not finish within {_TIMEOUT} s.",
            hint="Try DXF, or a FreeCAD window.",
            details=_said(folder),
        ) from None


def snapshot(doc, folder: Path) -> Path:
    """Copies of ``doc`` and every document it links to, linked to each other by full path."""
    copies = {}
    for number, each in enumerate(doc.getDependentDocuments()):
        copies[each.Name] = folder / f"{number}_{each.Name}.FCStd"
    copies.setdefault(doc.Name, folder / f"main_{doc.Name}.FCStd")
    targets = {}
    for name, path in copies.items():
        source = app().getDocument(name)
        if source.FileName:
            targets[os.path.normcase(os.path.realpath(source.FileName))] = path
    for name, path in copies.items():
        source = app().getDocument(name)
        source.saveCopy(str(path))
        _relink(path, Path(source.FileName).parent if source.FileName else folder, targets)
    return copies[doc.Name]


def _by_tail(written: str, targets: dict[str, Path]) -> Path | None:
    """In a never-saved document the path is relative to a folder FreeCAD does not tell."""
    tail = os.path.normcase(re.sub(r"^(\.\.[\\/])+", "", written))
    found = [copy for original, copy in targets.items() if tail and original.endswith(os.sep + tail)]
    return found[0] if len(found) == 1 else None


def _relink(path: Path, home: Path, targets: dict[str, Path]) -> None:
    def swap(match):
        written = _unescape(match[2])
        found = targets.get(os.path.normcase(os.path.realpath(home / written))) or _by_tail(written, targets)
        return f'{match[1]}"{_escape(found.as_posix())}"' if found else match[0]

    temporary = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as old, zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.infolist():
            data = old.read(item)
            if item.filename == "Document.xml":
                text = re.sub(r'(<XLink\w*\b[^>]*?\bfile=)"([^"]*)"', swap, data.decode("utf-8"))
                text = re.sub(r'(<XLink\w*\b[^>]*?)\bstamp="[^"]*"', r"\1", text)
                data = text.encode("utf-8")
            new.writestr(item.filename, data)
    os.replace(temporary, path)


def _unescape(text: str) -> str:
    return (
        text.replace("&quot;", '"')
        .replace("&apos;", "'")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&amp;", "&")
    )


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
