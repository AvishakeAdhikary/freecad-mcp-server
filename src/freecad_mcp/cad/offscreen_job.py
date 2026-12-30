"""Runs inside the invisible FreeCAD that :mod:`.offscreen` starts. Never imported."""

import faulthandler
import json
import os
import runpy
import time

#: Before the 150 s after which the FreeCAD that asked gives up.
_STUCK = 100


def main() -> None:
    with open(os.environ["FREECAD_MCP_EXPORT_JOB"], encoding="utf-8") as handle:
        job = json.load(handle)
    stack = open(os.path.join(os.path.dirname(job["log"]), "stack.txt"), "w")  # noqa: SIM115 - open to the end
    faulthandler.dump_traceback_later(_STUCK, file=stack)
    report = {}
    try:
        import FreeCAD
        from PySide import QtCore, QtWidgets

        # FreeCAD logs Qt's warnings in its notification popup. Showing that popup makes the offscreen
        # display warn, and FreeCAD then waits for ever for a lock it holds. Send them to stderr.
        QtCore.qInstallMessageHandler(None)
        doc = FreeCAD.openDocument(job["document"])
        tools = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "drawing_style.py"))
        tools["style"](doc)
        doc.recompute()
        tools["settle"]()
        for _ in range(10):  # let the page scene lay itself out
            QtWidgets.QApplication.processEvents()
            time.sleep(0.02)
        for name, path in job["pages"]:
            page = doc.getObject(name)
            page.ViewObject.doubleClicked()  # unopened, a PDF crashes FreeCAD and an SVG has no frame
            tools["write_page"](page, path)
    except BaseException as exc:  # noqa: BLE001 - reported to the FreeCAD that asked
        report["error"] = f"{type(exc).__name__}: {exc}"
    with open(job["log"], "w", encoding="utf-8") as handle:
        json.dump(report, handle)
    os._exit(0)  # no save prompts, no window to close


main()
