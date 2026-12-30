"""Runs inside the invisible FreeCAD that :mod:`.offscreen` starts. Never imported."""

import json
import os
import runpy
import time


def main() -> None:
    with open(os.environ["FREECAD_MCP_EXPORT_JOB"], encoding="utf-8") as handle:
        job = json.load(handle)
    report = {}
    try:
        import FreeCAD
        from PySide import QtWidgets

        doc = FreeCAD.openDocument(job["document"])
        tools = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "drawing_style.py"))
        tools["style"](doc)
        doc.recompute()
        tools["settle"]()
        for _ in range(10):  # let the page scene lay itself out
            QtWidgets.QApplication.processEvents()
            time.sleep(0.02)
        for name, path in job["pages"]:
            tools["write_page"](doc.getObject(name), path)
    except BaseException as exc:  # noqa: BLE001 - reported to the FreeCAD that asked
        report["error"] = f"{type(exc).__name__}: {exc}"
    with open(job["log"], "w", encoding="utf-8") as handle:
        json.dump(report, handle)
    os._exit(0)  # no save prompts, no window to close


main()
