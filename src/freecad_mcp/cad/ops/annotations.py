"""Annotate a drawing: model dimensions, centre marks, hole callouts, dimensions, notes.

``model_dimensions`` reads the model's own driving dimensions and attaches a drawing
dimension to the matching projected geometry. A dimension is kept only when TechDraw
measures the same value the model has, so a wrong match never reaches the paper.
"""

from __future__ import annotations

import json
import math

from ...util.result import ToolError, one_of, require
from .. import hole_reading, selection
from ..drawing_style import style
from ..session import ASSEMBLY, DRAWING, is_type, vector
from ..view_frame import ViewFrame
from . import drawings, sheets

ACTIONS = ("model_dimensions", "center_marks", "hole_callout", "dimension", "note")
_SOURCE = "McpSource"
_MARKS = "McpCenterMarks"
_STEP = 8.0  # mm of paper between stacked dimension lines
_NEAR = 1e-3


def annotate(
    session,
    action: str,
    *,
    all_views: bool = True,
    include_unmarked: bool = False,
    eliminate_duplicates: bool = True,
    include_slots: bool = True,
    extended_lines: bool = True,
    point=None,
    value=None,
    label_offset=None,
    text=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc(DRAWING)
    verb = one_of(action, "action", ACTIONS)
    page = sheets.active_page(doc)
    if verb in ("model_dimensions", "center_marks"):
        views = drawings.model_views(page)
        if not views:
            raise ToolError(
                "NO_VIEW", "The sheet has no model view.", hint="Add one with create_drawing_view first."
            )
        if verb == "center_marks":
            return _center_marks(doc, views, include_slots, extended_lines)
        return _model_dimensions(
            session, doc, page, views if all_views else views[:1], include_unmarked, eliminate_duplicates
        )
    if not point or len(point) < 2:
        raise ToolError("MISSING_PARAMETER", f"action='{verb}' needs point=[x, y] on the sheet.")
    at = [converter.to_mm(v, unit) for v in point]
    offset = [converter.to_mm(v, unit) for v in label_offset[:2]] if label_offset else None
    if verb == "note":
        return _note(doc, page, require(text, "text", hint="The note text to place."), at, converter)
    if verb == "hole_callout":
        return _hole_callout(doc, page, at, offset, converter)
    wanted = None if value is None else float(value)
    return _dimension(session, doc, page, at, wanted, offset, unit, converter)


# ---------------------------------------------------------------------------
# placing one dimension
# ---------------------------------------------------------------------------


class _Layout:
    """Rows of dimension lines around one view, short ones closest to it."""

    def __init__(self, frame: ViewFrame, page):
        self.frame = frame
        x0, y0, x1, y1 = (v * frame.scale for v in frame.box())
        self.box = (x0, y0, x1, y1)
        self.rows: dict[str, list[list[tuple]]] = {"below": [], "above": [], "left": [], "right": []}
        self.taken: list[tuple] = []  # paper boxes, from the view centre, no label may cover
        ox, oy = frame.view.X.Value, frame.view.Y.Value
        for other in drawings.model_views(page):
            if other is not frame.view:
                a, b, c, d = ViewFrame(other).sheet_box()
                self.taken.append((a - ox - 2, b - oy - 2, c - ox + 2, d - oy + 2))
        w, h = sheets.page_size(page)
        far = 1e6
        for edge in (
            (-far, -far, 22, far),
            (w - 12, -far, far, far),
            (-far, -far, far, 12),
            (-far, h - 12, far, far),
        ):
            self.taken.append((edge[0] - ox, edge[1] - oy, edge[2] - ox, edge[3] - oy))
        for item in sheets.views_on(page):
            if (
                is_type(item, "TechDraw::DrawViewDimension")
                and item.References2D
                and item.References2D[0][0] is frame.view
            ):
                self._occupy(item)

    def _occupy(self, item) -> None:
        x, y = item.X.Value, item.Y.Value
        half = 1.2 * len(item.FormatSpec) if item.Arbitrary else 6.0
        self.taken.append((x - half, y - 3, x + half, y + 3))
        if item.Type in ("Radius", "Diameter", "Angle"):
            return
        x0, y0, x1, y1 = self.box
        for side, beyond in (("below", y0 - y), ("above", y - y1), ("left", x0 - x), ("right", x - x1)):
            row = round((beyond - _STEP - 2) / _STEP)
            if beyond > 0:
                while len(self.rows[side]) <= row:
                    self.rows[side].append([])
                if row >= 0:
                    self.rows[side][row].append((-1e9, 1e9))

    def linear(self, a: tuple, b: tuple, direction: str) -> tuple[float, float]:
        """Label position (paper mm from the view centre) for a distance between ``a`` and ``b``."""
        s = self.frame.scale
        (ax, ay), (bx, by) = (a[0] * s, a[1] * s), (b[0] * s, b[1] * s)
        mx, my = (ax + bx) / 2, (ay + by) / 2
        x0, y0, x1, y1 = self.box
        if direction == "x":
            side = "below" if my <= (y0 + y1) / 2 + 1e-6 else "above"
            row = self._row(side, min(ax, bx), max(ax, bx))
            reach = _STEP + 2 + row * _STEP
            return mx, (y0 - reach if side == "below" else y1 + reach)
        if direction == "y":
            side = "left" if mx < (x0 + x1) / 2 - 1e-6 else "right"
            row = self._row(side, min(ay, by), max(ay, by))
            reach = _STEP + 2 + row * _STEP
            return (x0 - reach if side == "left" else x1 + reach), my
        length = math.hypot(bx - ax, by - ay) or 1.0
        nx, ny = -(by - ay) / length, (bx - ax) / length
        if nx * mx + ny * my < 0:
            nx, ny = -nx, -ny
        return mx + nx * _STEP, my + ny * _STEP

    def _row(self, side: str, low: float, high: float) -> int:
        rows = self.rows[side]
        for number, taken in enumerate(rows):
            if all(high <= a + 1e-6 or low >= b - 1e-6 for a, b in taken):
                taken.append((low, high))
                return number
        rows.append([(low, high)])
        return len(rows) - 1

    def radial(self, centre: tuple, radius: float, width: float = 12.0) -> tuple[float, float]:
        """A label spot outside the part for a leader from a circle: close, and clear of other text."""
        s = self.frame.scale
        cx, cy, r = centre[0] * s, centre[1] * s, radius * s
        x0, y0, x1, y1 = self.box
        half = width / 2
        spots = []
        for step in range(6):
            away = 9 + 7 * step
            for x in (cx + r + 6 + half, cx - r - 6 - half, cx + r + 20 + half, cx - r - 20 - half):
                spots += [(x, y1 + away), (x, y0 - away)]
            spots += [(x1 + away + half, cy + 6), (x0 - away - half, cy + 6)]
            spots += [(x1 + away + half, y1 + 4), (x0 - away - half, y1 + 4)]

        def cost(spot):
            x, y = spot
            box = (x - half, y - 3, x + half, y + 3)
            hits = sum(_overlap(box, other) for other in (*self.taken, *self._lines()))
            return hits * 1000 + math.hypot(x - cx, y - cy)

        x, y = min(spots, key=cost)
        self.taken.append((x - half, y - 3, x + half, y + 3))
        return x, y

    def _lines(self) -> list[tuple]:
        """Paper strips used by the rows of linear dimensions."""
        x0, y0, x1, y1 = self.box
        out = []
        for side, rows in self.rows.items():
            for number, spans in enumerate(rows):
                reach = _STEP + 2 + number * _STEP
                for low, high in spans:
                    if side in ("below", "above"):
                        y = y0 - reach if side == "below" else y1 + reach
                        out.append((low, y - 1, high, y + 5))
                    else:
                        x = x0 - reach if side == "left" else x1 + reach
                        out.append((x - 5, low, x + 1, high))
        return out


def _overlap(a: tuple, b: tuple) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _add_dimension(doc, page, view, kind: str, references: list[str], spot, label: str, source: str = ""):
    item = doc.addObject("TechDraw::DrawViewDimension", "Dimension")
    item.addProperty("App::PropertyString", _SOURCE, "MCP", "Model dimension this one shows", 4)
    setattr(item, _SOURCE, source)
    item.Type = kind
    item.References2D = [(view, name) for name in references]
    page.addView(item)
    item.FormatSpec = {"Radius": "R%.2w", "Diameter": "⌀%.2w", "Angle": "%.2w°"}.get(kind, "%.2w")
    item.X, item.Y = spot
    style(doc)
    if source:
        item.Label = source
    elif label:
        item.Label = label
    item.recompute()
    return item


# ---------------------------------------------------------------------------
# model dimensions
# ---------------------------------------------------------------------------


def _model_dimensions(session, doc, page, views: list, include_reference: bool, unique: bool) -> dict:
    present = {getattr(v, _SOURCE, "") for v in sheets.views_on(page)} - {""}
    layouts = {v.Name: _Layout(ViewFrame(v), page) for v in views}
    inserted, missing, seen = [], [], set()
    models = []
    for view in views:
        model = drawings.source_document(view)
        if model is not None and model not in models:
            models.append(model)
    for model in models:
        mine = [
            v for v in views if drawings.source_document(v) is model and drawings.view_kind(v) != "section"
        ]
        wanted = _model_items(session, model, include_reference)
        wanted.sort(key=lambda item: item["value"])
        for item in wanted:
            if unique and item["name"] in present:
                seen |= {(v.Name, *item["key"](layouts[v.Name].frame)) for v in _best_views(item, mine)}
                continue
            placed = 0
            for view in _best_views(item, mine):
                layout = layouts[view.Name]
                key = (view.Name, *item["key"](layout.frame))
                if key in seen:
                    placed += 1
                    break
                if _place(doc, page, layout, item):
                    seen.add(key)
                    placed += 1
                    inserted.append(
                        {"name": item["name"], "view": view.Label, "value": round(item["value"], 6)}
                    )
                    if unique:
                        break
            if not placed:
                missing.append(item["name"])
    inserted += _overall(doc, page, views, layouts)
    out: dict = {"action": "model_dimensions", "inserted": len(inserted), "dimensions": inserted}
    if missing:
        out["not_shown"] = missing
        out["warnings"] = [
            "Some dimensions are not shown: no view shows their geometry face on, or a later feature removed it."
        ]
    return out


def _best_views(item: dict, views: list) -> list:
    """Views that show the dimension at true size, face-on views of its sketch first."""
    out = []
    for view in views:
        frame = ViewFrame(view)
        facing = abs(frame.normal.dot(item["normal"])) if item.get("normal") is not None else 0.0
        if item["kind"] == "linear":
            if abs(frame.normal.dot(item["along"])) > 1e-4:
                continue
        elif facing < 0.9999:
            continue
        out.append((-facing, len(out), view))
    return [v for _f, _n, v in sorted(out, key=lambda e: e[:2])]


def _place(doc, page, layout: _Layout, item: dict) -> bool:
    frame, view = layout.frame, layout.frame.view
    if item["kind"] == "linear":
        a, b = (frame.to_view(p) for p in item["points"])
        names = [_vertex_at(frame, p) for p in (a, b)]
        if None in names:
            if not item.get("may_add_points"):
                return False
            names = [n or _add_vertex(frame, p) for n, p in zip(names, item["points"], strict=True)]
            if None in names:
                return False
        flat = _flat_direction(frame, item["along"])
        kind = {"x": "DistanceX", "y": "DistanceY"}.get(flat, "Distance")
        made = _add_dimension(doc, page, view, kind, names, layout.linear(a, b, flat), "", item["name"])
    elif item["kind"] in ("Radius", "Diameter"):
        # Of several equal holes, the uppermost gets the leader: it crosses the least.
        centres = sorted(
            (frame.to_view(c) for c in item.get("centres", [item["centre"]])), key=lambda c: (-c[1], -c[0])
        )
        found = ((c, e) for c in centres if (e := _round_edge(frame, c, item["radius"])) is not None)
        centre, edge = next(found, (None, None))
        if edge is None:
            return False
        words = _callout_at(view, centre) if "centres" in item else None
        spot = layout.radial(centre, item["radius"], width=2.4 * len(words[0]) if words else 12.0)
        made = _add_dimension(doc, page, view, item["kind"], [edge.name], spot, "", item["name"])
        if words and abs(made.getRawValue() - item["value"]) <= 0.005:
            made.Arbitrary, made.FormatSpec = True, words[0]
    else:
        edges = [_line_edge(frame, *(frame.to_view(p) for p in line)) for line in item["lines"]]
        if None in edges:
            return False
        middle = [sum(p[i] for e in edges for p in (e.start, e.end)) / 4 for i in (0, 1)]
        made = _add_dimension(
            doc,
            page,
            view,
            "Angle",
            [e.name for e in edges],
            layout.radial(middle, 4 / frame.scale),
            "",
            item["name"],
        )
    if abs(made.getRawValue() - item["value"]) > 0.005:
        doc.removeObject(made.Name)
        return False
    return True


def _vertex_at(frame: ViewFrame, point) -> str | None:
    for index, x, y in frame.vertices():
        if abs(x - point[0]) < _NEAR and abs(y - point[1]) < _NEAR:
            return f"Vertex{index}"
    return None


def _add_vertex(frame: ViewFrame, point) -> str | None:
    frame.view.makeCosmeticVertex3d(point)
    frame.view.recompute()
    return _vertex_at(frame, frame.to_view(point))


def _round_edge(frame: ViewFrame, centre, radius: float):
    for edge in frame.edges():
        if (
            edge.radius is not None
            and abs(edge.radius - radius) < _NEAR
            and abs(edge.centre[0] - centre[0]) < _NEAR
            and abs(edge.centre[1] - centre[1]) < _NEAR
        ):
            return edge
    return None


def _line_edge(frame: ViewFrame, a, b):
    """The projected line lying on the infinite line through ``a`` and ``b``."""
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    if length < _NEAR:
        return None
    for edge in frame.edges():
        if edge.kind != "line":
            continue
        off = [
            abs((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) / length
            for p in (edge.start, edge.end)
        ]
        if max(off) < _NEAR:
            return edge
    return None


def _model_items(session, model, include_reference: bool) -> list[dict]:
    """The model's driving dimensions with the geometry each one measures."""
    if session.doc_type(model) == ASSEMBLY:
        return []
    shown = selection.results(model)
    items = []
    for obj in model.Objects:
        if getattr(obj, "McpHelper", False) or getattr(obj, "Suppressed", False):
            continue
        if is_type(obj, "Sketcher::SketchObject"):
            if obj.InList and not _drives_hole(obj):
                items += _sketch_items(obj, include_reference)
        elif is_type(obj, "PartDesign::Pad", "PartDesign::Pocket"):
            items += _length_item(obj, shown)
        elif is_type(obj, "PartDesign::Fillet"):
            items += _fillet_item(obj, shown)
        elif is_type(obj, "PartDesign::Hole"):
            items += _hole_item(obj)
    return items


def _drives_hole(sketch) -> bool:
    return any(is_type(o, "PartDesign::Hole") for o in sketch.InList)


def _sketch_items(sketch, include_reference: bool) -> list[dict]:
    place = sketch.getGlobalPlacement()
    normal = place.Rotation.multVec(vector((0, 0, 1)))
    out = []
    for index, constraint in enumerate(sketch.Constraints):
        if not (constraint.Driving or include_reference) or not constraint.IsActive:
            continue
        name = f"{constraint.Name or f'Constraint{index + 1}'}@{sketch.Label}"
        base = {"name": name, "normal": normal}
        if constraint.Type in ("Distance", "DistanceX", "DistanceY"):
            ends = _constraint_points(sketch, constraint)
            if ends is None:
                continue
            a, b = (place.multVec(p) for p in ends)
            axis = {"DistanceX": (1, 0, 0), "DistanceY": (0, 1, 0)}.get(constraint.Type)
            along = place.Rotation.multVec(vector(axis)) if axis else None
            item = _linear_item(base, a, b, along, may_add_points=True)
            if item is not None and abs(item["value"] - abs(constraint.Value)) < 1e-6:
                out.append(item)
        elif constraint.Type in ("Radius", "Diameter"):
            curve = sketch.Geometry[constraint.First]
            if sketch.getConstruction(constraint.First) or not hasattr(curve, "Center"):
                continue
            out.append(_round_item(base, constraint.Type, place.multVec(curve.Center), curve.Radius))
        elif constraint.Type == "Angle" and constraint.Second >= 0 and constraint.First >= 0:
            curves = [sketch.Geometry[i] for i in (constraint.First, constraint.Second)]
            if all(c.TypeId == "Part::GeomLineSegment" for c in curves):
                lines = [(place.multVec(c.StartPoint), place.multVec(c.EndPoint)) for c in curves]
                value = math.degrees(abs(constraint.Value))
                out.append(
                    {**base, "kind": "angle", "lines": lines, "value": value, "key": lambda f, n=name: (n,)}
                )
    return out


def _constraint_points(sketch, constraint):
    """The two sketch points a distance constraint measures between."""
    first, second = constraint.First, constraint.Second
    if second == -2000 or second is None:  # one curve or one point
        if constraint.FirstPos == 0:
            curve = sketch.Geometry[first]
            if curve.TypeId != "Part::GeomLineSegment":
                return None
            a, b = curve.StartPoint, curve.EndPoint
        else:
            a, b = vector((0, 0, 0)), sketch.getPoint(first, constraint.FirstPos)
    elif constraint.FirstPos and constraint.SecondPos:
        a, b = sketch.getPoint(first, constraint.FirstPos), sketch.getPoint(second, constraint.SecondPos)
    elif constraint.FirstPos and second >= 0 and sketch.Geometry[second].TypeId == "Part::GeomLineSegment":
        a, line = sketch.getPoint(first, constraint.FirstPos), sketch.Geometry[second]
        along = (line.EndPoint - line.StartPoint).normalize()
        b = line.StartPoint + along * (a - line.StartPoint).dot(along)
    else:
        return None
    return a, b


def _linear_item(base: dict, a, b, along=None, **extra) -> dict | None:
    """A distance between two model points, measured along ``along`` (default: straight)."""
    if a.distanceToPoint(b) < _NEAR:
        return None
    along = along if along is not None else (b - a).normalize()
    value = abs((b - a).dot(along))
    if value < _NEAR:
        return None

    def key(frame):
        ends = sorted(tuple(round(c, 3) + 0.0 for c in frame.to_view(p)) for p in (a, b))
        flat = _flat_direction(frame, along)
        if not flat:
            return ("linear", *ends)
        # Two parallel dimensions over the same span say the same thing.
        return ("linear", flat, *sorted(end["xy".index(flat)] for end in ends))

    return {**base, "kind": "linear", "points": (a, b), "along": along, "value": value, "key": key, **extra}


def _flat_direction(frame: ViewFrame, along) -> str:
    """``x`` or ``y`` when a model direction runs along the paper's axes, else empty."""
    if abs(along.dot(frame.x_axis)) > 0.999999:
        return "x"
    return "y" if abs(along.dot(frame.y_axis)) > 0.999999 else ""


def _round_item(base: dict, kind: str, centre, radius: float) -> dict:
    def key(frame):
        return ("round", *(round(c, 3) + 0.0 for c in frame.to_view(centre)), round(radius, 4))

    value = radius if kind == "Radius" else 2 * radius
    return {**base, "kind": kind, "centre": centre, "radius": radius, "value": value, "key": key}


def _length_item(feature, shown: list) -> list[dict]:
    """The extrusion length, measured on a straight edge of the finished part."""
    if str(getattr(feature, "Type", "Length")) != "Length":
        return []
    length = feature.Length.Value + (feature.Length2.Value if str(feature.SideType) == "Two sides" else 0)
    profile = feature.Profile[0] if isinstance(feature.Profile, tuple) else feature.Profile
    place = profile.getGlobalPlacement() if hasattr(profile, "getGlobalPlacement") else profile.Placement
    normal = place.Rotation.multVec(vector((0, 0, 1)))
    level = place.Base.dot(normal)
    options = []
    for obj in shown:
        for edge in obj.Shape.Edges:
            if (
                len(edge.Vertexes) != 2
                or abs(edge.Length - length) > 1e-6
                or edge.Curve.TypeId != "Part::GeomLine"
            ):
                continue
            a, b = (v.Point for v in edge.Vertexes)
            if abs(abs((b - a).dot(normal)) - length) < 1e-6:
                starts = min(abs(a.dot(normal) - level), abs(b.dot(normal) - level))
                options.append((starts, len(options), a, b))
    if not options:
        return []
    _gap, _n, a, b = min(options, key=lambda o: o[:2])
    item = _linear_item({"name": f"Length@{feature.Label}", "normal": None}, a, b)
    return [item] if item else []


def _fillet_item(feature, shown: list) -> list[dict]:
    radius = feature.Radius.Value
    for obj in shown:
        for edge in obj.Shape.Edges:
            curve = edge.Curve
            if (
                curve.TypeId == "Part::GeomCircle"
                and abs(curve.Radius - radius) < 1e-6
                and len(edge.Vertexes) == 2
            ):
                base = {"name": f"Radius@{feature.Label}", "normal": curve.Axis}
                return [_round_item(base, "Radius", curve.Center, radius)]
    return []


def _hole_item(feature) -> list[dict]:
    sketch = feature.Profile[0] if isinstance(feature.Profile, tuple) else feature.Profile
    place = sketch.getGlobalPlacement()
    normal = place.Rotation.multVec(vector((0, 0, 1)))
    centres = [place.multVec(g.Center) for g in sketch.Geometry if g.TypeId == "Part::GeomCircle"]
    if not centres:
        return []
    base = {"name": f"Diameter@{feature.Label}", "normal": normal}
    return [{**_round_item(base, "Diameter", centres[0], feature.Diameter.Value / 2), "centres": centres}]


def _overall(doc, page, views: list, layouts: dict) -> list[dict]:
    """Overall width, height and depth where no dimension on the sheet gives them yet."""
    out, seen = [], set()
    given = [
        (v.References2D[0][0].Name, v.Type, v.getRawValue())
        for v in sheets.views_on(page)
        if is_type(v, "TechDraw::DrawViewDimension")
        and v.References2D
        and v.Type in ("DistanceX", "DistanceY")
    ]
    for view in views:
        frame = layouts[view.Name].frame
        x0, y0, x1, y1 = frame.box()
        for axis, kind, size in ((frame.x_axis, "DistanceX", x1 - x0), (frame.y_axis, "DistanceY", y1 - y0)):
            if any(n == view.Name and k == kind and abs(value - size) < 0.005 for n, k, value in given):
                seen.add(_world_axis(axis))
    for view in views:
        if drawings.view_kind(view) not in drawings._STANDARD and drawings.view_kind(view) != "flat_pattern":
            continue
        layout = layouts[view.Name]
        frame = layout.frame
        x0, y0, x1, y1 = frame.box()
        points = frame.vertices()
        for axis, flat, low, high in ((frame.x_axis, "x", x0, x1), (frame.y_axis, "y", y0, y1)):
            world = _world_axis(axis)
            index = 1 if flat == "x" else 2
            ends = [next((p for p in points if abs(p[index] - level) < _NEAR), None) for level in (low, high)]
            if world in seen or None in ends:
                continue
            seen.add(world)
            a, b = ((p[1], p[2]) for p in ends)
            kind = "DistanceX" if flat == "x" else "DistanceY"
            names = [f"Vertex{p[0]}" for p in ends]
            made = _add_dimension(
                doc, page, view, kind, names, layout.linear(a, b, flat), "", f"Overall_{'XYZ'[world]}"
            )
            out.append({"name": made.Label, "view": view.Label, "value": round(made.getRawValue(), 6)})
    return out


def _world_axis(axis) -> int:
    return max(range(3), key=lambda i: abs((axis.x, axis.y, axis.z)[i]))


# ---------------------------------------------------------------------------
# centre marks
# ---------------------------------------------------------------------------


def _center_marks(doc, views: list, include_slots: bool, extended: bool) -> dict:
    total, processed = 0, 0
    for view in views:
        if drawings.view_kind(view) in drawings._PICTORIAL:
            continue
        processed += 1
        if _MARKS not in view.PropertiesList:
            view.addProperty("App::PropertyString", _MARKS, "MCP", "Centres already marked", 4)
        done = set(map(tuple, json.loads(getattr(view, _MARKS) or "[]")))
        frame = ViewFrame(view)
        centres: dict[tuple, float] = {}
        for edge in frame.edges():
            slot_end = include_slots and edge.kind == "arc" and abs(edge.sweep - 180) < 0.5
            if edge.visible and (edge.kind == "circle" or slot_end):
                key = tuple(round(c, 3) + 0.0 for c in edge.centre)
                centres[key] = max(centres.get(key, 0.0), edge.radius)
        for (x, y), radius in centres.items():
            if (x, y) in done:
                continue
            reach = radius + 2.5 / frame.scale if extended else min(radius * 0.4, 2.0 / frame.scale)
            for dx, dy in ((reach, 0), (0, reach)):
                style = 4 if extended else 1
                view.makeCosmeticLine(vector((x - dx, y - dy, 0)), vector((x + dx, y + dy, 0)), style, 0.18)
            done.add((x, y))
            total += 1
        setattr(view, _MARKS, json.dumps(sorted(done)))
        view.requestPaint()
    doc.recompute()
    out = {
        "action": "center_marks",
        "center_marks": total,
        "views_processed": processed,
        "views_total": len(views),
    }
    if not total:
        out["note"] = "No new centre marks: the views show no unmarked hole or slot."
    return out


# ---------------------------------------------------------------------------
# picked annotations
# ---------------------------------------------------------------------------


def holes_of_view(view) -> list:
    """The model's holes whose axis points at the viewer, with their view position."""
    frame = ViewFrame(view)
    found = hole_reading.holes_in(drawings.source_shape(view), drawings.source_document(view))
    return [(hole, frame.to_view(hole.centre)) for hole in found if abs(hole.axis.dot(frame.normal)) > 0.9999]


def _callout_at(view, centre) -> tuple[str, int] | None:
    """``(text, number of equal holes)`` for the hole at a view position."""
    holes = holes_of_view(view)
    hole = next((h for h, c in holes if abs(c[0] - centre[0]) < 0.01 and abs(c[1] - centre[1]) < 0.01), None)
    if hole is None:
        return None
    alike = sum(1 for h, _c in holes if h.key == hole.key)
    return hole.callout(alike), alike


def _hole_callout(doc, page, at, offset, converter) -> dict:
    view = drawings._view_at(drawings.model_views(page) or [drawings.find_view(doc, None)], at[0], at[1])
    frame = ViewFrame(view)
    edge = drawings.nearest_edge(frame, at[0], at[1], kinds=("circle",))
    found = _callout_at(view, edge.centre)
    if found is None:
        raise ToolError(
            "CALLOUT_FAILED", "The circle nearest that point is not a hole.", hint="Point at a hole's edge."
        )
    words, alike = found
    layout = _Layout(frame, page)
    spot = offset or layout.radial(edge.centre, edge.radius, width=2.4 * len(words))
    item = _add_dimension(doc, page, view, "Diameter", [edge.name], spot, "Hole_Callout")
    item.Arbitrary = True
    item.FormatSpec = words
    doc.recompute()
    return {
        "action": "hole_callout",
        "callout": words,
        "count": alike,
        "view": view.Label,
        "point": [round(converter.from_mm(v), 4) for v in frame.to_sheet(*edge.centre)],
    }


def _note(doc, page, text: str, at, converter) -> dict:
    note = doc.addObject("TechDraw::DrawViewAnnotation", "Note")
    page.addView(note)
    note.Text = str(text).splitlines() or [""]
    note.X, note.Y = at[:2]
    note.ScaleType = "Custom"
    note.Scale = 1.0
    if hasattr(note, "TextSize"):
        note.TextSize = 3.5
    doc.recompute()
    return {
        "action": "note",
        "name": note.Label,
        "text": text,
        "point": [round(converter.from_mm(v), 4) for v in at[:2]],
    }


def _dimension(session, doc, page, at, wanted, offset, unit, converter) -> dict:
    views = drawings.model_views(page)
    if not views:
        raise ToolError(
            "NO_VIEW", "The sheet has no model view.", hint="Add one with create_drawing_view first."
        )
    view = drawings._view_at(views, at[0], at[1])
    frame = ViewFrame(view)
    layout = _Layout(frame, page)
    if len(at) >= 4:
        kind, names, spot = _between(frame, layout, at)
    else:
        edge = drawings.nearest_edge(frame, at[0], at[1], kinds=("line", "circle", "arc"))
        names = [edge.name]
        if edge.kind == "line":
            dx, dy = edge.end[0] - edge.start[0], edge.end[1] - edge.start[1]
            flat = "x" if abs(dy) < _NEAR else "y" if abs(dx) < _NEAR else ""
            kind = {"x": "DistanceX", "y": "DistanceY"}.get(flat, "Distance")
            spot = layout.linear(edge.start, edge.end, flat)
        else:
            kind = "Diameter" if edge.kind == "circle" else "Radius"
            spot = layout.radial(edge.centre, edge.radius)
    item = _add_dimension(doc, page, view, kind, names, spot, "Dimension")
    if offset:
        item.X, item.Y = item.X.Value + offset[0], item.Y.Value + offset[1]
    measured = item.getRawValue()
    doc.recompute()
    out = {
        "action": "dimension",
        "dimension": item.Label,
        "type": kind,
        "view": view.Label,
        "value": round(converter.from_mm(measured, unit), 6),
        "position": [
            round(converter.from_mm(v), 3)
            for v in frame.to_sheet(item.X.Value / frame.scale, item.Y.Value / frame.scale)
        ],
    }
    if wanted is not None and abs(converter.to_mm(wanted, unit) - measured) > 1e-3:
        out["note"] = (
            f"The model measures {out['value']:g}, not {wanted:g}. A drawing dimension reports the model; "
            "change the model with modify_dimension and the drawing follows."
        )
        out["matches"] = False
    return out


def _between(frame: ViewFrame, layout: _Layout, at):
    """A distance between the projected corners nearest two sheet points."""
    corners = frame.vertices()
    picked = []
    for x, y in (at[:2], at[2:4]):
        px, py = frame.from_sheet(x, y)
        index, vx, vy = min(corners, key=lambda c: math.hypot(c[1] - px, c[2] - py))
        if math.hypot(vx - px, vy - py) * frame.scale > 5:
            raise ToolError("EDGE_NOT_FOUND", f"No corner within 5 mm of [{x:g}, {y:g}] on the sheet.")
        picked.append((f"Vertex{index}", (vx, vy)))
    (first, a), (second, b) = picked
    if math.dist(a, b) < _NEAR:
        raise ToolError("INVALID_PARAMETER", "Both points pick the same corner.")
    flat = "x" if abs(a[1] - b[1]) < _NEAR else "y" if abs(a[0] - b[0]) < _NEAR else ""
    kind = {"x": "DistanceX", "y": "DistanceY"}.get(flat, "Distance")
    return kind, [first, second], layout.linear(a, b, flat)
