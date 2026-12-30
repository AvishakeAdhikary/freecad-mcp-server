"""What a FreeCAD window needs that a file made without one lacks.

A headless FreeCAD saves no view data: no colours, no drawing style, no camera, and no
Python objects that draw joints or sheet-metal features. The first window that opens such
a file gets them here, once; after it saves the file, everything is stored the normal way.
"""

from __future__ import annotations

import contextlib
import importlib
import zipfile

from .drawing_style import style
from .looks import show_all
from .session import DRAWING, TYPE_KEY, app, gui, hide

PROPERTY = "McpView"
_bare: set[str] = set()  # names of restored documents still to be dressed
_seen: set[str] = set()  # names of open documents that were looked at


def provide(obj, module: str, name: str) -> None:
    """Give a scripted object its view class: now with a window, else when one opens it."""
    if app().GuiUp:
        getattr(importlib.import_module(module), name)(obj.ViewObject)
        return
    if PROPERTY not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", PROPERTY, "MCP", "The class that shows this in a window", 4)
        obj.setEditorMode(PROPERTY, 2)
    setattr(obj, PROPERTY, f"{module}:{name}")


def restored(doc) -> None:
    """Remember a document that was just opened, if it has no view data."""
    if doc.Name in _seen or TYPE_KEY not in doc.Meta or getattr(doc, "Temporary", False):
        return
    _seen.add(doc.Name)
    try:
        with zipfile.ZipFile(doc.FileName) as package:
            if "GuiDocument.xml" not in package.namelist():
                _bare.add(doc.Name)
    except (OSError, zipfile.BadZipFile):
        return


class Watcher:
    """Dresses the files the user opens, as ``open_document`` does for agents."""

    def slotCreatedDocument(self, doc):
        self._look(doc.Name)

    def slotDeletedDocument(self, doc):
        _seen.discard(doc.Name)
        _bare.discard(doc.Name)

    def _look(self, name: str, wait: int = 0) -> None:
        from PySide import QtCore

        def look() -> None:
            doc = app().listDocuments().get(name)
            if doc is None:
                return
            if doc.Restoring:
                self._look(name, 200)
            elif doc.FileName:
                restored(doc)
                dress()

        QtCore.QTimer.singleShot(wait, look)


def dress() -> None:
    """Dress every document waiting for it, without marking it as changed."""
    window = gui()
    if window is None:
        return
    for name in list(_bare):
        _bare.discard(name)
        doc = app().listDocuments().get(name)
        if doc is None:
            continue
        _show(doc)
        _later_unmodified(window, doc)


def _show(doc) -> None:
    for obj in doc.Objects:
        view = getattr(obj, "ViewObject", None)
        if view is None:
            continue
        source = getattr(obj, PROPERTY, "")
        if source and not hasattr(view.Proxy, "attach") and not hasattr(view.Proxy, "getIcon"):
            module, _, name = source.partition(":")
            try:
                getattr(importlib.import_module(module), name)(view)
                # FreeCAD attached the empty view already, so it will not do it for this one.
                view.Proxy.attach(view)
            except Exception as exc:  # an add-on that is missing now; the shape still shows
                app().Console.PrintWarning(f"{obj.Label}: {exc}\n")
        if view.Visibility != obj.Visibility:
            view.Visibility = obj.Visibility
        if obj.TypeId in ("App::Origin", "App::Point", "App::Plane", "App::Line") and view.Visibility:
            hide(obj)
    show_all(doc)
    style(doc)
    fit(doc)


def fit(doc) -> None:
    """Show all of the document: a model in an isometric view, a drawing's sheet."""
    window = gui()
    if window is None or getattr(doc, "Temporary", False):
        return
    if doc.Meta.get(TYPE_KEY) == DRAWING.lower() or doc.Meta.get(TYPE_KEY) == DRAWING:
        page = next((o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawPage")), None)
        if page is not None:
            page.ViewObject.show()
        return
    views = window.getDocument(doc.Name).mdiViewsOfType("Gui::View3DInventor")
    if views:
        views[0].viewIsometric()
        views[0].fitAll()


def extent(doc) -> float:
    """The size in millimetres of the model, or of its sketches while there is none; 0 for nothing."""
    from .selection import results

    if doc is None or gui() is None or getattr(doc, "Temporary", False):
        return 0.0
    box = app().BoundBox()
    shown = results(doc) or [
        o for o in doc.Objects if o.isDerivedFrom("Sketcher::SketchObject") and o.Shape.Edges
    ]
    for obj in shown:
        box.add(obj.Shape.BoundBox)
    return box.DiagonalLength if box.isValid() else 0.0


def follow(doc, before: float) -> None:
    """Keep a growing model in sight, and leave a camera the user has set alone otherwise."""
    after = extent(doc)
    if after and not before:
        fit(doc)
    elif after > 1.5 * before > 0:
        for view in gui().getDocument(doc.Name).mdiViewsOfType("Gui::View3DInventor")[:1]:
            view.fitAll()


def _later_unmodified(window, doc) -> None:
    """FreeCAD marks the document as changed on its next event; undo that, but not a real change."""
    from PySide import QtCore

    name, steps, objects = doc.Name, doc.UndoCount, len(doc.Objects)

    def clear() -> None:
        now = app().listDocuments().get(name)
        if now is not None and now.UndoCount == steps and len(now.Objects) == objects:
            window.getDocument(name).Modified = False

    window.getDocument(name).Modified = False
    QtCore.QTimer.singleShot(0, clear)
    QtCore.QTimer.singleShot(300, clear)


@contextlib.contextmanager
def still():
    """Without camera animations: FreeCAD waits for each one, which can take seconds."""
    if not app().GuiUp:
        yield
        return
    settings = app().ParamGet("User parameter:BaseApp/Preferences/View")
    wanted = settings.GetBool("UseNavigationAnimations", True)
    if wanted:
        settings.SetBool("UseNavigationAnimations", False)
    try:
        yield
    finally:
        if wanted:
            settings.SetBool("UseNavigationAnimations", True)
