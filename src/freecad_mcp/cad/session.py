"""Shared state and document access for the operations in :mod:`freecad_mcp.cad.ops`.

One :class:`CadSession` lives in the FreeCAD process. It replaces two things FreeCAD
only has with a window: the sketch being edited and the active body.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from ..util.result import ToolError

PART, ASSEMBLY, DRAWING = "PART", "ASSEMBLY", "DRAWING"
#: Document metadata key recording what a document was created as.
TYPE_KEY = "freecad_mcp.type"
DEFAULTS = {
    "precision": 6,
    "max_entities": 2000,
    "allow_execute_python": True,
    "template_dir": "",
    "parts_library": "",
    "gmsh_path": "",
    "working_dir": "",
}


def app():
    """The FreeCAD module. Imported here only, never at module level."""
    import FreeCAD

    return FreeCAD


def user_path(text) -> Path:
    """A path the user gave. A relative one starts at the server's folder, not at FreeCAD's."""
    path = Path(os.path.expandvars(os.path.expanduser(str(text))))
    if path.is_absolute():
        return path
    from .host import SESSION

    return Path(SESSION.config.working_dir or os.getcwd()) / path


def gui():
    """FreeCADGui with a window, else ``None``."""
    if not app().GuiUp:
        return None
    import FreeCADGui

    return FreeCADGui


def require_gui(what: str):
    module = gui()
    if module is None:
        raise ToolError(
            "REQUIRES_GUI",
            f"{what} needs a FreeCAD window, and this FreeCAD runs headless.",
            hint="Open FreeCAD with the FreeCAD MCP add-on, or set FREECAD_MCP_MODE=gui, then reconnect.",
        )
    return module


def is_type(obj, *names: str) -> bool:
    return any(obj.isDerivedFrom(name) for name in names)


class CadSession:
    def __init__(self):
        self.config = SimpleNamespace(**DEFAULTS)
        self._sketches: dict[str, str] = {}
        self._bodies: dict[str, str] = {}
        self.foreign: str | None = None  # the active document, when it belongs to another client
        self.chosen: str | None = None  # the document this request put in front itself

    def configure(self, settings: dict) -> None:
        for name in DEFAULTS:
            setattr(self.config, name, settings.get(name, DEFAULTS[name]))

    # -- documents -------------------------------------------------------------

    @property
    def app(self):
        return app()

    def active_doc(self):
        doc = app().ActiveDocument
        if doc is None:
            raise ToolError(
                "NO_ACTIVE_DOCUMENT",
                "No document is open.",
                hint="Call new_document or open_document first.",
            )
        if doc.Name == self.foreign:
            raise ToolError(
                "NO_ACTIVE_DOCUMENT",
                f"Your document was closed; '{doc.Label}' in front was opened by another client.",
                hint="Open yours again with open_document, or take this one with activate_document.",
            )
        return doc

    def doc_type(self, doc) -> str:
        stored = (doc.Meta or {}).get(TYPE_KEY)
        if stored in (PART, ASSEMBLY, DRAWING):
            return stored
        pages = False
        for obj in doc.Objects:
            if is_type(obj, "Assembly::AssemblyObject"):
                return ASSEMBLY
            pages = pages or is_type(obj, "TechDraw::DrawPage")
        if pages and not any(is_type(o, "PartDesign::Body", "Part::Feature") for o in doc.Objects):
            return DRAWING
        return PART

    def require_doc(self, *types: str):
        doc = self.active_doc()
        actual = self.doc_type(doc)
        if types and actual not in types:
            wanted = " or ".join(t.lower() for t in types)
            raise ToolError(
                "WRONG_DOCUMENT_TYPE",
                f"This needs a {wanted}, but '{doc.Label}' is a {actual.lower()}.",
                hint="activate_document switches documents; new_document creates one.",
            )
        return doc

    def activate(self, doc) -> None:
        self.foreign, self.chosen = None, doc.Name
        if app().ActiveDocument is not doc:
            app().setActiveDocument(doc.Name)

    # -- the open sketch ---------------------------------------------------------

    def open_sketch(self, doc):
        """The sketch later calls draw into, or ``None``."""
        name = self._sketches.get(doc.Name)
        found = doc.getObject(name) if name else None
        if found is None and gui() is not None:
            edited = gui().getDocument(doc.Name).getInEdit()
            candidate = getattr(edited, "Object", None)
            if candidate is not None and is_type(candidate, "Sketcher::SketchObject"):
                return candidate
        return found

    def require_sketch(self, doc):
        sketch = self.open_sketch(doc)
        if sketch is None:
            raise ToolError(
                "NO_ACTIVE_SKETCH",
                "No sketch is open.",
                hint="Call create_sketch (new) or edit_sketch (existing) first.",
            )
        return sketch

    def set_open_sketch(self, doc, sketch) -> None:
        if sketch is None:
            self._sketches.pop(doc.Name, None)
        else:
            self._sketches[doc.Name] = sketch.Name

    # -- the active body ---------------------------------------------------------

    def bodies(self, doc) -> list:
        return [o for o in doc.Objects if is_type(o, "PartDesign::Body")]

    def active_body(self, doc, create: bool = True):
        """The body new features go into: the last one used, else the last one made."""
        body = doc.getObject(self._bodies.get(doc.Name, "")) if self._bodies.get(doc.Name) else None
        if body is None:
            bodies = self.bodies(doc)
            body = bodies[-1] if bodies else None
        if body is None and create:
            body = self.new_body(doc)
        if body is not None:
            self._bodies[doc.Name] = body.Name
        return body

    def new_body(self, doc, base=None, label: str = "Body"):
        body = doc.addObject("PartDesign::Body", "Body")
        body.Label = label if doc.getObjectsByLabel(label) == [] else body.Label
        if hasattr(body, "AllowCompound"):
            body.AllowCompound = True  # separate lumps in one body, as other CAD systems allow
        if base is not None:
            body.BaseFeature = base
            doc.recompute()
        self._bodies[doc.Name] = body.Name
        return body

    def set_active_body(self, doc, body) -> None:
        self._bodies[doc.Name] = body.Name

    def forget(self, doc_name: str) -> None:
        self._sketches.pop(doc_name, None)
        self._bodies.pop(doc_name, None)


# ---------------------------------------------------------------------------
# object helpers
# ---------------------------------------------------------------------------


def find_object(doc, name: str | None):
    """An object by tree name (label), then by internal name."""
    if not name:
        return None
    matches = doc.getObjectsByLabel(str(name))
    return matches[0] if matches else doc.getObject(str(name))


def require_object(doc, name: str, what: str = "feature"):
    found = find_object(doc, name)
    if found is None:
        raise ToolError(
            "FEATURE_NOT_FOUND",
            f"There is no {what} named '{name}'.",
            hint="analyze_model(analysis_type='features') lists the tree.",
        )
    return found


def body_of(obj):
    """The PartDesign body an object belongs to, or ``None``."""
    for parent in obj.InList:
        if is_type(parent, "PartDesign::Body") and obj in parent.Group:
            return parent
    return None


def errors_in(doc) -> list[dict]:
    """Objects whose last recompute failed, with FreeCAD's reason."""
    out = []
    for obj in doc.Objects:
        if "Invalid" in obj.State or "Error" in obj.State:
            out.append({"feature": obj.Label, "error": status_text(obj)})
    return out


def status_text(obj) -> str:
    text = obj.getStatusString()
    return text if text not in ("Valid", "Touched", "") else "could not be computed"


def recompute(doc, *created, what: str = "The feature", hint: str = "") -> None:
    """Recompute and raise ``FEATURE_FAILED`` if any of ``created`` is invalid."""
    doc.recompute()
    for obj in created:
        if not obj.isValid():
            raise ToolError(
                "FEATURE_FAILED",
                f"{what} could not be built: {status_text(obj)}.",
                hint=hint or "Check the profile and sizes; nothing was added to the model.",
                details={"object_type": obj.TypeId},
            )


def set_enum(obj, prop: str, *choices: str) -> str:
    """Set an enumeration to the first of ``choices`` this FreeCAD version knows."""
    known = obj.getEnumerationsOfProperty(prop) or []
    for choice in choices:
        if choice in known:
            setattr(obj, prop, choice)
            return choice
    raise ToolError(
        "UNSUPPORTED_CAPABILITY",
        f"This FreeCAD has no '{choices[0]}' option for {obj.TypeId}.{prop}.",
        details={"available": list(known)},
    )


def hide(obj) -> None:
    if hasattr(obj, "Visibility"):
        obj.Visibility = False


def mark_helper(obj) -> None:
    """Keep a construction object out of the model's faces, edges and bodies."""
    if "McpHelper" not in obj.PropertiesList:
        obj.addProperty(
            "App::PropertyBool", "McpHelper", "MCP", "Construction geometry, not part of the model"
        )
    obj.McpHelper = True
    hide(obj)


def vector(values):
    return app().Vector(*[float(v) for v in values])
