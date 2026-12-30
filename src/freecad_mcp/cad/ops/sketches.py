"""Sketches: planes and faces to draw on, entities, constraints and dimensions.

Coordinates are drawn exactly as given. Shapes with an obvious size (rectangles, circles,
slots, polygons) are also dimensioned with named constraints, so a plan parameter can
drive them later (``Constraints.g0_width``); free lines, arcs and splines get only the
relations that already hold (shared endpoints, horizontal, vertical).
"""

from __future__ import annotations

import math

from ...util.result import ToolError
from .. import selection
from ..session import app, body_of, find_object, is_type, vector

STANDARD_PLANES = {
    "front": "XZ_Plane",
    "back": "XZ_Plane",
    "top": "XY_Plane",
    "bottom": "XY_Plane",
    "right": "YZ_Plane",
    "left": "YZ_Plane",
    "xz": "XZ_Plane",
    "zx": "XZ_Plane",
    "xy": "XY_Plane",
    "yx": "XY_Plane",
    "yz": "YZ_Plane",
    "zy": "YZ_Plane",
}
_NORMALS = {"XY_Plane": (0, 0, 1), "XZ_Plane": (0, -1, 0), "YZ_Plane": (1, 0, 0)}
#: Points closer than this (mm) are the same sketch point.
_COINCIDENT = 1e-6
_START, _END, _CENTER = 1, 2, 3
_ORIGIN = (-1, 1)
_H_AXIS, _V_AXIS = -1, -2


# ---------------------------------------------------------------------------
# planes and frames
# ---------------------------------------------------------------------------


def standard_plane(name: str) -> str | None:
    """``"Front Plane"``, ``"front"``, ``"XZ"``, ``"XZ_Plane"`` -> ``"XZ_Plane"``."""
    key = str(name).strip().lower().replace("_", " ").replace("-", " ").removesuffix("plane").strip()
    return STANDARD_PLANES.get(key)


def frame_for(normal, origin=None):
    """The sketch frame on a plane: Z = normal, Y up (or +Y/-Y on horizontal planes).

    A sketch on the top face therefore uses model X and Y, and one on the front face
    model X and Z, whatever FreeCAD's own attachment would choose.
    """
    fc = app()
    z = vector(normal).normalize()
    if abs(z.z) > 1 - 1e-9:
        x = fc.Vector(1, 0, 0)
    else:
        x = fc.Vector(0, 0, 1).cross(z).normalize()
    y = z.cross(x)
    point = vector(origin) if origin is not None else fc.Vector()
    base = z * point.dot(z)  # the model origin projected onto the plane
    return fc.Placement(base, fc.Rotation(x, y, z, "ZXY"))


def origin_plane(body, role: str):
    for feature in body.Origin.OriginFeatures:
        if getattr(feature, "Role", "") == role or feature.Name.startswith(role):
            return feature
    raise ToolError("FEATURE_NOT_FOUND", f"The body '{body.Label}' has no {role}.")


def plane_placement(doc, name: str):
    """``(placement, object or None)`` of a standard plane, datum plane or planar feature."""
    role = standard_plane(name)
    if role:
        return frame_for(_NORMALS[role]), None
    found = find_object(doc, name)
    if found is None:
        raise ToolError(
            "PLANE_NOT_FOUND",
            f"There is no plane named '{name}'.",
            hint="Use front, top, right, or a plane from add_reference_geometry / the plane op.",
        )
    placement = found.getGlobalPlacement() if hasattr(found, "getGlobalPlacement") else found.Placement
    if is_type(found, "Sketcher::SketchObject"):
        return placement, found
    shape = getattr(found, "Shape", None)
    if shape is not None and not shape.isNull() and len(shape.Faces) == 1 and not _is_datum(found):
        face = shape.Faces[0]
        if face.Surface.TypeId != "Part::GeomPlane":
            raise ToolError("PLANE_NOT_FOUND", f"'{name}' is not planar.")
        centre = face.CenterOfMass
        return frame_for(selection.normal_at(face, centre), centre), found
    return placement, found


def _is_datum(obj) -> bool:
    return is_type(obj, "PartDesign::Plane", "Part::DatumPlane", "App::Plane")


def attach(sketch, support, placement) -> None:
    """Attach ``sketch`` to ``support`` so that it ends up exactly at ``placement``."""
    sketch.AttachmentSupport = [support]
    sketch.MapMode = "FlatFace"
    sketch.AttachmentOffset = app().Placement()
    sketch.recompute()
    sketch.AttachmentOffset = sketch.Placement.inverse().multiply(placement)
    sketch.recompute()


def claim(session, doc, sketch, body) -> None:
    """Put a sketch into ``body``, so a PartDesign feature there may use it."""
    owner = body_of(sketch)
    if owner is body:
        return
    placement = sketch.Placement.copy()
    if owner is not None:
        support = list(sketch.AttachmentSupport or [])
        owner.removeObject(sketch)
        body.addObject(sketch)
        if support and is_type(support[0][0], "App::Plane"):
            _attach_to_origin(sketch, body, placement)
        return
    body.addObject(sketch)
    if not sketch.AttachmentSupport:
        _attach_to_origin(sketch, body, placement)


def _attach_to_origin(sketch, body, placement) -> None:
    role = "XY_Plane"
    for candidate, normal in _NORMALS.items():
        if frame_for(normal).isSame(placement, 1e-9):
            role = candidate
    attach(sketch, (origin_plane(body, role), ""), placement)


# ---------------------------------------------------------------------------
# sketch lifecycle
# ---------------------------------------------------------------------------


def create_sketch(
    session, plane=None, face_index=None, face_point=None, unit=None, converter=None, *, component=None
) -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    exit_sketch(session)
    if face_index is None and face_point is None:
        placement, support = plane_placement(doc, plane or "front")
        body = session.active_body(doc, create=False)
        sketch = _new_sketch(doc)
        if body is not None:
            body.addObject(sketch)
        role = standard_plane(plane or "front")
        if support is not None and not is_type(support, "Sketcher::SketchObject"):
            attach(sketch, (support, "" if _is_datum(support) else "Face1"), placement)
        elif support is None and body is not None:
            attach(sketch, (origin_plane(body, role), ""), placement)
        else:
            sketch.Placement = placement
        where = support.Label if support is not None else f"{role[:2]} plane"
    else:
        entity = _pick_face(doc, face_index, face_point, unit, converter)
        face = entity.shape
        if face.Surface.TypeId != "Part::GeomPlane":
            raise ToolError(
                "FACE_NOT_PLANAR",
                f"Face {entity.index} is not flat, so it cannot hold a sketch.",
                hint="Pick a planar face, or add a reference plane.",
            )
        placement = frame_for(selection.normal_at(face, face.CenterOfMass), face.CenterOfMass)
        sketch = _new_sketch(doc)
        if is_type(entity.obj, "PartDesign::Body"):
            entity.obj.addObject(sketch)
            session.set_active_body(doc, entity.obj)
        attach(sketch, entity.reference, placement)
        where = f"face {entity.index}"
    session.set_open_sketch(doc, sketch)
    return {"sketch": sketch.Label, "on": where, "frame": _frame(sketch, session.config.precision)}


def _new_sketch(doc):
    return doc.addObject("Sketcher::SketchObject", "Sketch")


def _pick_face(doc, face_index, face_point, unit, converter):
    everything = selection.faces(doc, sheets=True)
    if face_index is not None:
        return selection.by_index(everything, face_index, "face")
    import Part

    vertex = Part.Vertex(vector(converter.points_to_mm(face_point, unit)))
    near = [(e.shape.distToShape(vertex)[0], e) for e in everything]
    distance, best = min(near, key=lambda pair: pair[0], default=(math.inf, None))
    if best is None or distance > 1e-3:
        raise ToolError(
            "SELECTION_FAILED",
            f"No face passes through {face_point}.",
            hint="Use face_index from analyze_model(analysis_type='faces').",
        )
    return best


def _frame(sketch, precision: int) -> dict:
    placement = sketch.getGlobalPlacement()
    turn = placement.Rotation
    fc = app()
    return {
        "origin": selection.rounded(placement.Base, precision),
        "x": selection.rounded(turn.multVec(fc.Vector(1, 0, 0)), precision),
        "y": selection.rounded(turn.multVec(fc.Vector(0, 1, 0)), precision),
        "normal": selection.rounded(turn.multVec(fc.Vector(0, 0, 1)), precision),
    }


def require_sketch_named(doc, name: str):
    found = find_object(doc, name)
    if found is None or not is_type(found, "Sketcher::SketchObject"):
        names = [o.Label for o in doc.Objects if is_type(o, "Sketcher::SketchObject")]
        raise ToolError(
            "SKETCH_NOT_FOUND",
            f"There is no sketch named '{name}'.",
            hint=f"Sketches: {', '.join(names) or 'none'}.",
        )
    return found


def edit_sketch(session, sketch_name: str) -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    sketch = require_sketch_named(doc, sketch_name)
    session.set_open_sketch(doc, sketch)
    return {
        "sketch": sketch.Label,
        "segments": sketch.GeometryCount,
        "frame": _frame(sketch, session.config.precision),
    }


def exit_sketch(session) -> dict:
    doc = session.active_doc()
    sketch = session.open_sketch(doc)
    session.set_open_sketch(doc, None)
    if sketch is None:
        return {"was_open": False, "sketch": None}
    doc.recompute()
    return {"was_open": True, "sketch": sketch.Label}


# ---------------------------------------------------------------------------
# entities
# ---------------------------------------------------------------------------


class _Builder:
    """Adds entities to one sketch and the constraints that describe them."""

    def __init__(self, sketch, scale: float):
        import Part
        import Sketcher

        self.sketch, self.scale = sketch, scale
        self.part, self.constraint = Part, Sketcher.Constraint
        self.pending: list = []
        self.free: list[int] = []  # curves whose shared endpoints should be joined
        self.named: dict[str, str] = {}

    # -- helpers

    def length(self, record: dict, name: str) -> float:
        try:
            return float(record[name]) * self.scale
        except KeyError:
            raise ToolError("MISSING_PARAMETER", f"A {record.get('entity_type')} needs '{name}'.") from None
        except (TypeError, ValueError):
            raise ToolError("INVALID_PARAMETER", f"{name} must be a number, got {record[name]!r}.") from None

    def positive(self, record: dict, name: str) -> float:
        value = self.length(record, name)
        if value <= 0:
            raise ToolError("INVALID_PARAMETER", f"{name} must be greater than 0, got {record[name]}.")
        return value

    def point(self, record: dict, x: str, y: str):
        return app().Vector(self.length(record, x), self.length(record, y), 0)

    def line(self, a, b, construction: bool) -> int:
        if a.distanceToPoint(b) < 1e-7:
            raise ToolError("INVALID_PARAMETER", "A line's two ends are the same point.")
        return self.sketch.addGeometry(self.part.LineSegment(a, b), construction)

    def arc_through(self, a, middle, b, construction: bool) -> int:
        try:
            arc = self.part.Arc(a, middle, b)
        except Exception:
            raise ToolError("INVALID_PARAMETER", "The three arc points lie on a straight line.") from None
        return self.sketch.addGeometry(arc, construction)

    def relate(self, *args) -> None:
        self.pending.append(self.constraint(*args))

    def size(self, name: str, *args) -> None:
        constraint = self.constraint(*args)
        constraint.Name = name
        self.pending.append(constraint)

    def locate(self, geo: int, pos: int, point, prefix: str) -> None:
        """Fix a sketch point to the origin with two dimensions (or axis relations)."""
        on_v, on_h = abs(point.x) < _COINCIDENT, abs(point.y) < _COINCIDENT
        if on_v and on_h:
            self.relate("Coincident", geo, pos, *_ORIGIN)
            return
        for value, on_axis, kind, axis, name in (
            (point.x, on_v, "DistanceX", _V_AXIS, "x"),
            (point.y, on_h, "DistanceY", _H_AXIS, "y"),
        ):
            if on_axis:
                self.relate("PointOnObject", geo, pos, axis)
            elif value > 0:
                self.size(f"{prefix}_{name}", kind, *_ORIGIN, geo, pos, value)
            else:
                self.size(f"{prefix}_{name}", kind, geo, pos, *_ORIGIN, -value)

    def apply(self) -> None:
        """Add the collected constraints; drop any the solver calls redundant."""
        if self.free:
            self._join_free_curves()
        for constraint in self.pending:
            index = self.sketch.addConstraint(constraint)
            if self.sketch.solve() != 0:
                self.sketch.delConstraint(index)
                self.sketch.solve()

    def _join_free_curves(self) -> None:
        ends = []
        for geo in self.free:
            curve = self.sketch.Geometry[geo]
            if isinstance(curve, self.part.LineSegment):
                a, b = curve.StartPoint, curve.EndPoint
                if abs(a.y - b.y) < _COINCIDENT:
                    self.relate("Horizontal", geo)
                elif abs(a.x - b.x) < _COINCIDENT:
                    self.relate("Vertical", geo)
            for pos in (_START, _END):
                try:
                    ends.append((geo, pos, self.sketch.getPoint(geo, pos)))
                except Exception:  # noqa: BLE001 - closed curves have no ends
                    continue
        others = self._existing_ends()
        for i, (geo, pos, point) in enumerate(ends):
            for other_geo, other_pos, other in others + ends[:i]:
                if other_geo != geo and point.distanceToPoint(other) < _COINCIDENT:
                    self.relate("Coincident", geo, pos, other_geo, other_pos)
                    break

    def _existing_ends(self) -> list:
        out = []
        for geo, curve in enumerate(self.sketch.Geometry):
            if geo in self.free or not isinstance(curve, (self.part.LineSegment, self.part.ArcOfCircle)):
                continue
            out += [(geo, pos, self.sketch.getPoint(geo, pos)) for pos in (_START, _END)]
        return out

    # -- one method per entity type

    def add_line(self, r, construction):
        geo = self.line(self.point(r, "x1", "y1"), self.point(r, "x2", "y2"), construction)
        self.free.append(geo)
        return geo

    def add_centerline(self, r, construction):
        return self.add_line(r, True)

    def add_rectangle(self, r, construction):
        a, c = self.point(r, "x1", "y1"), self.point(r, "x2", "y2")
        geo, prefix = self._box(a, c, construction)
        self.locate(geo, _START, a, prefix)
        return geo

    def add_center_rectangle(self, r, construction):
        centre, corner = self.point(r, "cx", "cy"), self.point(r, "x1", "y1")
        geo, prefix = self._box(centre * 2 - corner, corner, construction)
        middle = self.sketch.addGeometry(self.part.Point(centre), True)
        self.relate("Symmetric", geo, _START, geo + 1, _END, middle, _START)
        self.locate(middle, _START, centre, prefix)
        return geo

    def _box(self, a, c, construction):
        if abs(a.x - c.x) < 1e-7 or abs(a.y - c.y) < 1e-7:
            raise ToolError("INVALID_PARAMETER", "A rectangle needs corners that differ in x and in y.")
        fc = app()
        corners = [a, fc.Vector(c.x, a.y, 0), c, fc.Vector(a.x, c.y, 0)]
        first = [self.line(p, q, construction) for p, q in zip(corners, corners[1:] + corners[:1])][0]
        for i in range(4):
            self.relate("Coincident", first + i, _END, first + (i + 1) % 4, _START)
        for geo, kind in ((0, "Horizontal"), (2, "Horizontal"), (1, "Vertical"), (3, "Vertical")):
            self.relate(kind, first + geo)
        prefix = f"g{first}"
        wide = (first, _START, first, _END) if c.x > a.x else (first, _END, first, _START)
        tall = (first + 1, _START, first + 1, _END) if c.y > a.y else (first + 1, _END, first + 1, _START)
        self.size(f"{prefix}_width", "DistanceX", *wide, abs(c.x - a.x))
        self.size(f"{prefix}_height", "DistanceY", *tall, abs(c.y - a.y))
        return first, prefix

    def add_circle(self, r, construction):
        centre, radius = self.point(r, "cx", "cy"), self.positive(r, "radius")
        geo = self.sketch.addGeometry(self.part.Circle(centre, app().Vector(0, 0, 1), radius), construction)
        self.size(f"g{geo}_radius", "Radius", geo, radius)
        self.locate(geo, _CENTER, centre, f"g{geo}")
        return geo

    def add_arc(self, r, construction):
        a, b, middle = self.point(r, "x1", "y1"), self.point(r, "x2", "y2"), self.point(r, "xm", "ym")
        geo = self.arc_through(a, middle, b, construction)
        self.free.append(geo)
        return geo

    def add_arc_center(self, r, construction):
        centre, a, b = self.point(r, "cx", "cy"), self.point(r, "x1", "y1"), self.point(r, "x2", "y2")
        radius = a.distanceToPoint(centre)
        if radius < 1e-7:
            raise ToolError("INVALID_PARAMETER", "The arc's start is its centre.")
        start, end = (math.atan2(p.y - centre.y, p.x - centre.x) for p in (a, b))
        if float(r.get("direction", 1)) < 0:
            start, end = end, start
        if end <= start:
            end += 2 * math.pi
        circle = self.part.Circle(centre, app().Vector(0, 0, 1), radius)
        geo = self.sketch.addGeometry(self.part.ArcOfCircle(circle, start, end), construction)
        self.free.append(geo)
        return geo

    def add_ellipse(self, r, construction):
        centre = self.point(r, "cx", "cy")
        major, minor = self.point(r, "x1", "y1"), self.point(r, "x2", "y2")
        if major.distanceToPoint(centre) < minor.distanceToPoint(centre):
            major, minor = minor, major
        return self.sketch.addGeometry(self.part.Ellipse(major, minor, centre), construction)

    def add_spline(self, r, construction):
        flat = [float(v) * self.scale for v in r.get("points") or ()]
        if len(flat) < 4 or len(flat) % 2:
            raise ToolError("INVALID_PARAMETER", "points must be [x1, y1, x2, y2, ...], two points or more.")
        points = [app().Vector(x, y, 0) for x, y in zip(flat[::2], flat[1::2])]
        curve = self.part.BSplineCurve()
        if len(points) > 3 and points[0].distanceToPoint(points[-1]) < _COINCIDENT:
            curve.interpolate(Points=points[:-1], PeriodicFlag=True)
        else:
            curve.interpolate(Points=points)
        return self.sketch.addGeometry(curve, construction)

    def add_polygon(self, r, construction):
        centre, radius = self.point(r, "cx", "cy"), self.positive(r, "radius")
        sides = int(r.get("sides", 0))
        if sides < 3:
            raise ToolError("INVALID_PARAMETER", "A polygon needs sides: 3 or more.")
        if not r.get("inscribed", True):
            radius /= math.cos(math.pi / sides)  # radius is to the flats
        corners = [
            centre + app().Vector(radius * math.cos(t), radius * math.sin(t), 0)
            for t in (2 * math.pi * i / sides for i in range(sides))
        ]
        first = [self.line(p, q, construction) for p, q in zip(corners, corners[1:] + corners[:1])][0]
        circle = self.sketch.addGeometry(self.part.Circle(centre, app().Vector(0, 0, 1), radius), True)
        for i in range(sides):
            self.relate("Coincident", first + i, _END, first + (i + 1) % sides, _START)
            self.relate("PointOnObject", first + i, _START, circle)
            if i:
                self.relate("Equal", first, first + i)
        self.size(f"g{first}_radius", "Radius", circle, radius)
        self.locate(circle, _CENTER, centre, f"g{first}")
        return first

    def add_slot(self, r, construction):
        a, b, radius = self.point(r, "x1", "y1"), self.point(r, "x2", "y2"), self.positive(r, "radius")
        along = b - a
        if along.Length < 1e-7:
            raise ToolError("INVALID_PARAMETER", "A slot's two centres are the same point.")
        angle = math.atan2(along.y, along.x)
        side = app().Vector(-along.y, along.x, 0).normalize() * radius
        up = app().Vector(0, 0, 1)
        half = math.pi / 2
        left = self.sketch.addGeometry(
            self.part.ArcOfCircle(self.part.Circle(a, up, radius), angle + half, angle + 3 * half),
            construction,
        )
        right = self.sketch.addGeometry(
            self.part.ArcOfCircle(self.part.Circle(b, up, radius), angle - half, angle + half), construction
        )
        low = self.line(a - side, b - side, construction)
        high = self.line(b + side, a + side, construction)
        for first, second in (((left, _END), (low, _START)), ((low, _END), (right, _START))):
            self.relate("Tangent", *first, *second)
        for first, second in (((right, _END), (high, _START)), ((high, _END), (left, _START))):
            self.relate("Tangent", *first, *second)
        self.size(f"g{left}_radius", "Radius", left, radius)
        self.locate(left, _CENTER, a, f"g{left}")
        self.locate(right, _CENTER, b, f"g{right}")
        return left

    def add_point(self, r, construction):
        point = self.point(r, "x", "y")
        geo = self.sketch.addGeometry(self.part.Point(point), construction)
        self.locate(geo, _START, point, f"g{geo}")
        return geo

    def _corner(self, r, size: float, chamfer: bool) -> int:
        self.apply()
        self.pending, self.free = [], []
        vertex = self.point(r, "vx", "vy")
        for geo in range(self.sketch.GeometryCount):
            if self.sketch.getConstruction(geo):
                continue
            for pos in (_START, _END):
                try:
                    here = self.sketch.getPoint(geo, pos)
                except Exception:  # noqa: BLE001 - closed curves have no ends
                    continue
                if here.distanceToPoint(vertex) < 1e-3:
                    before = self.sketch.GeometryCount
                    self.sketch.fillet(geo, pos, size, True, True, chamfer)
                    if self.sketch.GeometryCount > before:
                        return before
        what = "chamfer" if chamfer else "fillet"
        raise ToolError(
            "SELECTION_FAILED",
            f"No corner to {what} at [{r.get('vx')}, {r.get('vy')}] with that size.",
            hint="vx, vy must be a corner where two lines meet, and the size must fit both.",
        )

    def add_fillet(self, r, construction):
        return self._corner(r, self.positive(r, "radius"), False)

    def add_chamfer(self, r, construction):
        # FreeCAD sizes a sketch chamfer by the fillet radius that touches the same points.
        return self._corner(r, self.positive(r, "distance"), True)


ENTITY_TYPES = tuple(name.removeprefix("add_") for name in dir(_Builder) if name.startswith("add_"))


def unrolled(record) -> list:
    """The record as the builder takes it: a polyline becomes its lines, ``[[x, y], ...]`` a flat list."""
    if not isinstance(record, dict) or not isinstance(record.get("points"), list):
        return [record]
    points = record["points"]
    if points and all(isinstance(p, list) and len(p) == 2 for p in points):
        points = [v for p in points for v in p]
    key = "entity_type" if "entity_type" in record else "type"
    if record.get(key) != "polyline" or len(points) < 4 or len(points) % 2:
        return [{**record, "points": points}]
    pairs = list(zip(points[::2], points[1::2]))
    if record.get("closed") is True:
        pairs.append(pairs[0])
    extra = {k: v for k, v in record.items() if k not in (key, "points", "closed")}
    return [
        {key: "line", "x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1], **extra}
        for a, b in zip(pairs, pairs[1:])
    ]


def add_entities(session, entities: list, unit=None, converter=None) -> dict:
    doc = session.active_doc()
    sketch = session.require_sketch(doc)
    scale = converter.to_mm(1.0, unit) if converter is not None else 1.0
    counts: dict[str, int] = {}
    ids: list[int] = []
    builder = _Builder(sketch, scale)
    for position, record in enumerate(line for entity in entities for line in unrolled(entity)):
        kind = str((record or {}).get("entity_type") or (record or {}).get("type") or "").lower()
        if kind not in ENTITY_TYPES:
            raise ToolError(
                "INVALID_PARAMETER",
                f"entities[{position}] has entity_type {kind!r}.",
                hint=f"One of: {', '.join(ENTITY_TYPES)}, polyline.",
            )
        try:
            ids.append(getattr(builder, "add_" + kind)(record, bool(record.get("construction", False))))
        except ToolError as exc:
            raise ToolError(exc.code, f"entities[{position}]: {exc.message}", exc.hint, exc.details) from None
        counts[kind] = counts.get(kind, 0) + 1
    builder.apply()
    doc.recompute()
    return {
        "sketch": sketch.Label,
        "counts": counts,
        "geometry_ids": ids,
        "fully_defined": _defined(sketch),
        "closed_regions": _region_count(sketch),
    }


def _region_count(sketch) -> int:
    return sum(1 for wire in sketch.Shape.Wires if wire.isClosed()) if not sketch.Shape.isNull() else 0


def _defined(sketch) -> str:
    dof = sketch.solve()
    if dof != 0:
        return "over-constrained"
    free = getattr(sketch, "DoF", None)
    if free is None:
        return "fully defined" if getattr(sketch, "FullyConstrained", False) else "under-defined"
    return "fully defined" if free == 0 else f"under-defined ({free} degrees of freedom)"


def segments(obj) -> list[tuple[int, object]]:
    """``(number, edge)`` for each non-construction curve, in model coordinates."""
    if not is_type(obj, "Sketcher::SketchObject"):
        shape = getattr(obj, "Shape", None)
        return list(enumerate(shape.Edges, start=1)) if shape is not None and not shape.isNull() else []
    matrix = obj.getGlobalPlacement().toMatrix()
    out = []
    for i, geometry in enumerate(obj.Geometry):
        if obj.getConstruction(i) or geometry.TypeId == "Part::GeomPoint":
            continue
        shape = geometry.toShape()
        shape.transformShape(matrix, True)
        out.append((i + 1, shape))
    return out


# ---------------------------------------------------------------------------
# picking, constraints, dimensions
# ---------------------------------------------------------------------------


def _pick_curve(sketch, point) -> int:
    import Part

    vertex = Part.Vertex(point)
    best, distance = None, math.inf
    for i, geometry in enumerate(sketch.Geometry):
        gap = geometry.toShape().distToShape(vertex)[0]
        if gap < distance:
            best, distance = i, gap
    if best is None or distance > 1.0:
        raise ToolError(
            "SELECTION_FAILED",
            f"No sketch curve passes near [{point.x:g}, {point.y:g}] (mm).",
            hint="Give a point on the curve: a line's midpoint, or a point on a circle's edge.",
        )
    return best


def _pick_point(sketch, point) -> tuple[int, int]:
    best, distance = None, math.inf
    if point.Length < 1e-6:
        return _ORIGIN
    for geo in range(sketch.GeometryCount):
        for pos in (_START, _END, _CENTER):
            try:
                gap = sketch.getPoint(geo, pos).distanceToPoint(point)
            except Exception:  # noqa: BLE001 - this curve lacks that point
                continue
            if gap < distance:
                best, distance = (geo, pos), gap
    if best is None or distance > 1.0:
        raise ToolError("SELECTION_FAILED", f"No sketch point near [{point.x:g}, {point.y:g}] (mm).")
    return best


_ONE = {"horizontal": "Horizontal", "vertical": "Vertical", "fix": "Block"}
_TWO = {"parallel": "Parallel", "perpendicular": "Perpendicular", "tangent": "Tangent", "equal": "Equal"}
CONSTRAINT_TYPES = (*_ONE, *_TWO, "coincident", "concentric", "collinear", "midpoint", "symmetric")


def add_constraint(session, constraint_type, points, entity_types=None, unit=None, converter=None) -> dict:
    import Sketcher

    doc = session.active_doc()
    sketch = session.require_sketch(doc)
    kind = str(constraint_type).strip().lower()
    needed = 1 if kind in _ONE else 3 if kind == "symmetric" else 2
    if kind not in CONSTRAINT_TYPES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"constraint_type {constraint_type!r} is not supported.",
            hint=f"One of: {', '.join(CONSTRAINT_TYPES)}.",
        )
    if len(points) != needed:
        raise ToolError("INVALID_PARAMETER", f"{kind} needs {needed} point(s), got {len(points)}.")
    picks = [vector([*converter.points_to_mm(p, unit), 0]) for p in points]
    wants_point = [str(t).upper().endswith("POINT") for t in entity_types or ()] + [False] * needed

    def pick(i: int, as_point: bool) -> tuple:
        return _pick_point(sketch, picks[i]) if as_point else (_pick_curve(sketch, picks[i]),)

    if kind in _ONE:
        specs = [(_ONE[kind], *pick(0, False))]
    elif kind in _TWO:
        specs = [(_TWO[kind], *pick(0, False), *pick(1, False))]
    elif kind == "collinear":
        a, b = pick(0, False)[0], pick(1, False)[0]
        specs = [("Tangent", a, b)]
    elif kind == "concentric":
        a, b = pick(0, False)[0], pick(1, False)[0]
        specs = [("Coincident", a, _CENTER, b, _CENTER)]
    elif kind == "coincident":
        a, b = pick(0, wants_point[0] or not wants_point[1]), pick(1, wants_point[1])
        if len(a) == 1:
            a, b = b, a
        specs = [("Coincident" if len(b) == 2 else "PointOnObject", *a, *b)]
    elif kind == "midpoint":
        point = pick(0, True) if wants_point[0] or not wants_point[1] else pick(1, True)
        line = pick(1, False)[0] if wants_point[0] or not wants_point[1] else pick(0, False)[0]
        specs = [("Symmetric", line, _START, line, _END, *point)]
    else:
        a, b = (pick(i, True) for i in (0, 1))
        specs = [("Symmetric", *a, *b, pick(2, False)[0])]

    for spec in specs:
        index = sketch.addConstraint(Sketcher.Constraint(*spec))
        if sketch.solve() != 0:
            sketch.delConstraint(index)
            sketch.solve()
            raise ToolError(
                "CONSTRAINT_FAILED",
                f"The {kind} relation conflicts with the sketch's other constraints, or is already implied.",
                hint="Remove a dimension or relation first, or leave this one out.",
            )
    doc.recompute()
    return {"constraint": kind, "entities": needed, "fully_defined": _defined(sketch)}


def add_dimension(
    session, point, value, label_offset=None, unit=None, is_angle=False, converter=None
) -> dict:
    import Part
    import Sketcher

    doc = session.active_doc()
    sketch = session.require_sketch(doc)
    pick = vector([*converter.points_to_mm(point, unit), 0])
    geo = _pick_curve(sketch, pick)
    curve = sketch.Geometry[geo]
    if is_angle:
        kind, args, wanted = "Angle", (geo,), math.radians(float(value))
    elif isinstance(curve, Part.Circle):
        kind, args, wanted = "Diameter", (geo,), converter.to_mm(value, unit)
    elif isinstance(curve, Part.ArcOfCircle):
        kind, args, wanted = "Radius", (geo,), converter.to_mm(value, unit)
    else:
        kind, args, wanted = "Distance", (geo,), converter.to_mm(value, unit)
    if wanted <= 0 and not is_angle:
        raise ToolError("INVALID_PARAMETER", f"value must be greater than 0, got {value}.")

    existing = _dimension_on(sketch, geo, kind, curve)
    if existing is not None:
        index, factor = existing
        old = sketch.Constraints[index].Value
        sketch.setDatum(index, wanted * factor)
        if sketch.solve() != 0:
            sketch.setDatum(index, old)
            raise _dimension_conflict(value)
    else:
        index = sketch.addConstraint(Sketcher.Constraint(kind, *args, wanted))
        if sketch.solve() != 0:
            sketch.delConstraint(index)
            sketch.solve()
            index = None if is_angle else _drive_through_another(sketch, geo, wanted)
            if index is None:
                raise _dimension_conflict(value)
    if label_offset:
        sketch.setLabelDistance(index, float(converter.points_to_mm(label_offset, unit)[1]))
    doc.recompute()
    name = sketch.Constraints[index].Name or f"Constraint{index + 1}"
    return {"dimension": f"{name}@{sketch.Label}", "fully_defined": _defined(sketch)}


def _drive_through_another(sketch, geo: int, wanted: float) -> int | None:
    """Size a curve through the dimension that already sets it: a rectangle's opposite side."""

    def size() -> float:
        curve = sketch.Geometry[geo]
        return curve.Radius if hasattr(curve, "Radius") else curve.length()

    present = size()
    for index, constraint in enumerate(sketch.Constraints):
        if constraint.Type not in ("Distance", "DistanceX", "DistanceY", "Radius"):
            continue
        old = constraint.Value
        if abs(abs(old) - present) > 1e-7:
            continue
        sketch.setDatum(index, math.copysign(wanted, old))
        if sketch.solve() == 0 and abs(size() - wanted) < 1e-7:
            return index
        sketch.setDatum(index, old)
        sketch.solve()
    return None


def _dimension_conflict(value) -> ToolError:
    return ToolError(
        "CONSTRAINT_FAILED",
        f"The sketch cannot be solved with that dimension at {value}.",
        hint="It conflicts with other dimensions. Change those first.",
    )


def _dimension_on(sketch, geo: int, kind: str, curve) -> tuple[int, float] | None:
    """An existing size on this curve: ``(constraint index, factor on the new value)``."""
    for i, constraint in enumerate(sketch.Constraints):
        if constraint.First != geo:
            continue
        if kind in ("Diameter", "Radius") and constraint.Type in ("Diameter", "Radius"):
            if constraint.Type == kind:
                return i, 1.0
            return (i, 0.5) if constraint.Type == "Radius" else (i, 2.0)
        if kind == "Distance" and constraint.Second in (geo, -2000):
            along = {
                "DistanceX": curve.StartPoint.x != curve.EndPoint.x,
                "DistanceY": curve.StartPoint.y != curve.EndPoint.y,
            }
            straight = curve.StartPoint.x == curve.EndPoint.x or curve.StartPoint.y == curve.EndPoint.y
            if constraint.Type == "Distance" or (straight and along.get(constraint.Type)):
                return i, 1.0
    return None
