"""Review comments pinned to the model: what a person wants changed, and where.

A comment is a FreeCAD text label with a leader line, so it is saved in the file, shows in
any window, and can be edited or deleted there by hand. People add them from the MCP menu or
the right-click menu; agents read, answer and add them here.
"""

from __future__ import annotations

import json
import textwrap

from ...util.result import ToolError, one_of
from .. import components, selection
from ..session import app, find_object, is_type, require_object

ACTIONS = ("list", "add", "resolve", "reopen", "delete")
OPEN, DONE = "open", "done"
_COLORS = {OPEN: (0.80, 0.15, 0.10), DONE: (0.10, 0.50, 0.20)}
_WIDTH = 42


def review_comments(
    session,
    action: str = "list",
    *,
    comment: str | None = None,
    text: str | None = None,
    reply: str | None = None,
    on=None,
    at=None,
    include_done: bool = False,
    unit=None,
    converter=None,
) -> dict:
    doc = session.active_doc()
    action = one_of(action, "action", ACTIONS)
    if action == "list":
        everything = comments(doc)
        shown = [c for c in everything if include_done or c.McpStatus == OPEN]
        out = {"comments": [describe(session, c) for c in shown]}
        if len(shown) < len(everything):
            out["done"] = len(everything) - len(shown)
        return out
    if action == "add":
        if not text or not str(text).strip():
            raise ToolError("MISSING_PARAMETER", "text is what the comment says.")
        point = app().Vector(*[converter.to_mm(float(v), unit) for v in at]) if at is not None else None
        made = create(session, doc, str(text), "agent", _target(session, doc, on), point)
        return {"action": action, **describe(session, made)}
    found = _require(doc, comment)
    if action == "delete":
        label = found.Label
        doc.removeObject(found.Name)
        return {"action": action, "comment": label}
    found.McpStatus = DONE if action == "resolve" else OPEN
    if reply is not None:
        found.McpReply = str(reply)
    paint(found)
    return {"action": action, **describe(session, found)}


def comments(doc) -> list:
    return [o for o in doc.Objects if is_type(o, "App::AnnotationLabel") and hasattr(o, "McpStatus")]


def _require(doc, name):
    known = comments(doc)
    found = next((c for c in known if name in (c.Label, c.Name)), None)
    if found is None:
        raise ToolError(
            "ENTITY_NOT_FOUND", f"No comment '{name}'." if name else "comment says which one.",
            hint=f"Comments: {', '.join(c.Label for c in known) or 'none'}.",
        )  # fmt: skip
    return found


# ---------------------------------------------------------------------------
# what a comment is about
# ---------------------------------------------------------------------------


class Target:
    """An object, or one of its faces or edges, with a point on it."""

    def __init__(self, obj, sub: str = "", shape=None, point=None):
        self.obj, self.sub, self.shape = obj, sub, shape
        self.point = point or _point_on(shape, obj)

    @property
    def normal(self):
        if self.shape is None or self.shape.ShapeType != "Face":
            return None
        return selection.normal_at(self.shape, selection.interior_point(self.shape))


def _point_on(shape, obj):
    if shape is not None and shape.ShapeType == "Face":
        return selection.interior_point(shape)
    if shape is not None and shape.ShapeType == "Edge":
        return shape.valueAt((shape.FirstParameter + shape.LastParameter) / 2)
    own = shape if shape is not None else getattr(obj, "Shape", None)
    if own is not None and not own.isNull():
        return own.BoundBox.Center
    return obj.Placement.Base if hasattr(obj, "Placement") else app().Vector()


def _target(session, doc, on) -> Target | None:
    """``on``: a face number, a tree name, a selector, or a component with a face or edge."""
    if on is None:
        return None
    assembly = components.root(doc)
    if isinstance(on, str):
        found = components.find(assembly, on) if assembly else None
        return Target(found or require_object(doc, on))
    if assembly is not None:
        if not isinstance(on, dict) or not on.get("component"):
            raise ToolError(
                "INVALID_PARAMETER",
                "In an assembly name the component.",
                hint='Example: on={"component": "Shaft-1", "index": 3}.',
            )
        if on.get("index") is None and not on.get("select"):
            return Target(components.require(assembly, on["component"]))
        return _component_target(components.pick(assembly, on, session.config.precision))
    if isinstance(on, dict):
        from ..resolve import resolve
        from .analysis import selector_from

        chosen = selector_from(on)
        number = resolve(session, chosen, {}, label="on")[0]
        noun = chosen.kind.removeprefix("any_")[:-1]
    else:
        number, noun = on, "face"
    entity = selection.by_index(
        (selection.faces if noun == "face" else selection.edges)(doc, True), number, noun
    )
    return Target(entity.obj, entity.sub, entity.shape)


def _component_target(entity) -> Target:
    shape = entity.shape.copy()
    shape.Placement = entity.component.Placement * shape.Placement
    return Target(entity.component, entity.sub, shape)


def picked(doc, root, path: str, point=None) -> Target:
    """The target of a click in the window: FreeCAD gives the outermost object and a path below it."""
    names = [p for p in path.split(".")[:-1] if p and not p.startswith(";")]
    last = path.split(".")[-1]
    element = last if last[:4] in ("Face", "Edge", "Vert") else ""
    chain = [root, *(o for o in map(doc.getObject, names) if o is not None)]
    assembly = components.root(doc)
    if assembly is not None:
        inside = components.children(assembly)
        component = next((o for o in chain if o in inside), None)
        if component is None:
            return Target(root, point=point)
        noun = {"Face": "face", "Edge": "edge"}.get(element[:4])
        below = names[names.index(component.Name) + 1 :] if component.Name in names else names
        for entity in components.entities(component, noun) if noun else ():
            *way, name = entity.sub.split(".")
            if name == element and below[: len(way)] == way:
                found = _component_target(entity)
                found.point = point or found.point
                return found
        return Target(component, point=point)
    obj = chain[-1]
    pool = (
        selection.faces(doc, True)
        if element.startswith("Face")
        else selection.edges(doc, True)
        if element.startswith("Edge")
        else []
    )
    for entity in pool:
        body_tip = is_type(entity.obj, "PartDesign::Body") and entity.obj.Tip is obj
        if entity.sub == element and (entity.obj is obj or body_tip):
            return Target(entity.obj, entity.sub, entity.shape, point)
    return Target(obj, point=point)


# ---------------------------------------------------------------------------
# the label
# ---------------------------------------------------------------------------


def create(session, doc, text: str, author: str, target: Target | None, point=None):
    label = doc.addObject("App::AnnotationLabel", "Comment")
    taken = {o.Label for o in doc.Objects if o is not label}
    label.Label = next(f"Comment{n}" for n in range(1, len(taken) + 2) if f"Comment{n}" not in taken)
    for kind, name, note in (
        ("App::PropertyString", "McpStatus", "open or done"),
        ("App::PropertyString", "McpReply", "The agent's answer"),
        ("App::PropertyString", "McpAuthor", "Who wrote it"),
        ("App::PropertyString", "McpAnchor", "Where it was placed"),
        ("App::PropertyLinkSubHidden", "Anchor", "What it is about"),
    ):
        label.addProperty(kind, name, "Comment", note)
    label.setEditorMode("McpAnchor", 2)
    label.McpStatus, label.McpAuthor = OPEN, author
    label.LabelText = textwrap.wrap(" ".join(text.split()), _WIDTH) or [text]
    spot = point or (target.point if target else _middle(doc))
    label.BasePosition = spot
    if target is not None:
        label.Anchor = (target.obj, [target.sub] if target.sub else [])
        normal = target.normal
        label.McpAnchor = json.dumps(
            {
                "point": selection.rounded(target.point, 6),
                "normal": selection.rounded(normal, 6) if normal else None,
            }
        )
    size = _size(doc)
    out = target.normal if target is not None and target.normal is not None else app().Vector(0.4, -0.4, 0.8)
    # Labels at the same place would hide each other.
    label.TextPosition = out * (size * 0.18) + app().Vector(0, 0, size * 0.06 * (len(comments(doc)) % 4))
    paint(label)
    return label


def paint(label) -> None:
    view = getattr(label, "ViewObject", None)
    if view is None:
        return
    view.BackgroundColor = _COLORS.get(label.McpStatus, _COLORS[OPEN])
    view.TextColor = (1.0, 1.0, 1.0)


def _size(doc) -> float:
    box = _box(doc)
    return box.DiagonalLength if box.isValid() else 50.0


def _middle(doc):
    box = _box(doc)
    return app().Vector(box.Center.x, box.Center.y, box.ZMax) if box.isValid() else app().Vector()


def _box(doc):
    box = app().BoundBox()
    assembly = components.root(doc)
    if assembly is not None:
        for component in components.children(assembly):
            box.add(components.global_shape(component).BoundBox)
        return box
    for obj in selection.results(doc):
        box.add(obj.Shape.BoundBox)
    return box


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------


def describe(session, label) -> dict:
    out = {
        "comment": label.Label,
        "text": " ".join(label.LabelText),
        "status": label.McpStatus,
        "by": label.McpAuthor,
    }
    if label.McpReply:
        out["reply"] = label.McpReply
    out["at"] = selection.rounded(label.BasePosition, session.config.precision)
    if label.Anchor is not None:
        out["on"] = _where(session, label)
    return out


def _where(session, label) -> dict:
    obj, subs = label.Anchor
    doc = label.Document
    if obj is None or find_object(doc, obj.Name) is None:
        return {"gone": True}
    in_assembly = components.root(doc) is not None
    out = {"component" if in_assembly and components.is_component(obj) else "object": obj.Label}
    sub = subs[0] if subs else ""
    if not sub:
        return out
    noun = "edge" if "Edge" in sub else "face"
    pool = _pool(doc, obj, noun, in_assembly)
    found = next((e for e in pool if e.sub == sub), None) or _again(
        pool, json.loads(label.McpAnchor or "{}"), obj, in_assembly
    )
    out["kind"] = noun
    if found is None:
        out["gone"] = True  # the face no longer exists; ``at`` still tells where it was
        return out
    reader = selection.face_geometry if noun == "face" else selection.edge_geometry
    return {**out, "i": found.index, **reader(found.shape, session.config.precision)}


def _pool(doc, obj, noun: str, in_assembly: bool) -> list:
    if in_assembly:
        return components.entities(obj, noun)
    return [e for e in (selection.faces if noun == "face" else selection.edges)(doc, True) if e.obj is obj]


def _again(pool: list, anchor: dict, obj, in_assembly: bool):
    """The face or edge that lies where the comment was put, after FreeCAD lost track of it."""
    if not pool or not anchor.get("point"):
        return None
    import Part

    point = app().Vector(*anchor["point"])
    if in_assembly:
        point = obj.Placement.inverse().multVec(point)
    vertex, best = Part.Vertex(point), None
    for entity in pool:
        distance = entity.shape.distToShape(vertex)[0]
        if distance < 1e-3 and (best is None or distance < best[0]):
            best = (distance, entity)
    return best[1] if best else None
