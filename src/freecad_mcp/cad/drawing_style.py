"""Window-only looks of a drawing: black hatching, level text on leaders.

FreeCAD keeps these on view providers, which a headless FreeCAD does not have. They are
applied when a drawing made here is exported or opened in a window. Loaded by file path in
the export process, so it imports nothing from this package.
"""


def settle(patience: float = 120.0) -> None:
    """Wait until the views are drawn: with a window, FreeCAD projects them in the background.

    A view's cut, its lines and its faces are separate jobs, each started when the one before
    is reported back, so one empty queue is not the end yet.
    """
    import time

    import FreeCAD

    if not FreeCAD.GuiUp:
        return
    from PySide import QtCore

    jobs = QtCore.QThreadPool.globalInstance()
    deadline, idle = time.monotonic() + patience, 0
    while idle < 2 and time.monotonic() < deadline:
        jobs.waitForDone(200)
        QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents)
        idle = 0 if jobs.activeThreadCount() else idle + 1


def style(doc) -> None:
    for obj in doc.Objects:
        shown = getattr(obj, "ViewObject", None)
        if shown is None or not (hasattr(obj, "McpViewType") or hasattr(obj, "McpSource")):
            continue
        if obj.isDerivedFrom("TechDraw::DrawViewSection"):
            for name in ("HatchColor", "GeomHatchColor"):
                if hasattr(shown, name):
                    setattr(shown, name, (0.0, 0.0, 0.0))
        elif obj.isDerivedFrom("TechDraw::DrawViewDimension"):
            shown.Fontsize = 3.5
            shown.Arrowsize = 2.5
            if obj.Type in ("Diameter", "Radius"):
                shown.StandardAndStyle = "ISO Referencing"


def write_page(page, path: str) -> None:
    """One sheet as PDF, SVG or PNG. Needs FreeCAD's window layer."""
    import TechDrawGui

    settle()
    kind = path.lower().rsplit(".", 1)[-1]
    if kind == "pdf":
        TechDrawGui.exportPageAsPdf(page, path)
    elif kind == "svg":
        TechDrawGui.exportPageAsSvg(page, path)
    else:
        _write_png(page, path)


def _write_png(page, path: str, width: int = 2400) -> None:
    import os

    import TechDrawGui
    from PySide import QtCore, QtGui, QtSvg

    drawn = path + ".svg"
    TechDrawGui.exportPageAsSvg(page, drawn)
    try:
        renderer = QtSvg.QSvgRenderer(drawn)
        size = renderer.defaultSize()
        image = QtGui.QImage(
            width, max(1, round(width * size.height() / max(1, size.width()))), QtGui.QImage.Format_ARGB32
        )
        image.fill(QtCore.Qt.white)
        painter = QtGui.QPainter(image)
        renderer.render(painter)
        painter.end()
        image.save(path)
    finally:
        os.remove(drawn)
