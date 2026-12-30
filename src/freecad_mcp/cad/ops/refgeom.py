"""Reference geometry: planes, axes, points and coordinate systems.

A *reference* names one entity, in any of these forms:

* ``"front"``, ``"X"``, ``"origin"``, ``"Axis1"`` or ``{"name": "Axis1"}``: a plane, axis,
  point, sketch or any other feature by tree name;
* ``{"face": i}``, ``{"edge": i}``, ``{"any_face": i}``, ``{"any_edge": i}``: a number
  from ``analyze_model``;
* ``{"segment": i, "sketch": "Path"}``: a segment of a sketch;
* ``{"vertex": [x, y, z]}``: the vertex at those coordinates.

The position is worked out here, then the datum is attached to its references with an
offset that lands it exactly there. It therefore follows them when the model changes,
and its frame (X to the right, Y up) does not depend on FreeCAD's attachment modes.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ...util.result import ToolError, one_of
from .. import selection
from ..session import app, find_object, gui, is_type, vector
from ..session import hide as hide_object
from . import sketches

#: Plane type -> the default constraint for each reference, in order.
PLANE_TYPES: dict[str, tuple[str, ...]] = {
    "offset": ("distance",),
    "angle": ("angle", "coincident"),
    "parallel": ("parallel", "coincident"),
    "perpendicular": ("perpendicular", "coincident"),
    "normal_to_curve": ("perpendicular", "coincident"),
    "midplane": ("midplane", "midplane"),
    "three_point": ("coincident", "coincident", "coincident"),
    "tangent": ("tangent", "parallel"),
    "coincident": ("coincident",),
    "live_section": (),
}
CONSTRAINTS = (
    "parallel",
    "perpendicular",
    "coincident",
    "distance",
    "angle",
    "tangent",
    "project",
    "midplane",
)
AXIS_TYPES = ("two_planes", "edge", "cylinder", "two_points", "point_face")
POINT_TYPES = ("vertex", "arc_center", "face_center", "on_edge", "projection", "intersection", "coordinates")
KINDS = ("plane", "axis", "point", "coordinate_system")

_PARALLEL = 1e-7
_VERTEX_TOLERANCE = 1e-4


@dataclass
class Ref:
    """One resolved reference: what it is, where it is, and how FreeCAD points at it."""

    label: str
    #: (object, sub-element) for an attachment; ``None`` when there is nothing to attach to.
    support: tuple | None = None
    #: The face, edge or vertex behind it, in model coordinates.
    shape: object = None
    #: Any of ``point``, ``line`` (point, direction), ``plane`` (point, normal).
    geometry: dict = field(default_factory=dict)
    role: str = ""

    def need(self, *kinds: str):
        for kind in kinds:
            if kind in self.geometry:
                return kind, self.geometry[kind]
        words = {"plane": "a plane or flat face", "line": "an axis or straight edge", "point": "a point"}
        raise ToolError(
            "INVALID_PARAMETER",
            f"{self.label} is not {' or '.join(words[k] for k in kinds)}.",
            hint=f"It can only serve as: {', '.join(self.geometry) or 'nothing here'}.",
        )

    def plane(self):
        return self.need("plane")[1]

    def line(self):
        return self.need("line")[1]

    def point(self):
        return self.need("point")[1]


# ---------------------------------------------------------------------------
# reading references
# ---------------------------------------------------------------------------


def resolve(session, doc, raw, converter, unit) -> Ref:
    spec = {"name": raw} if isinstance(raw, str) else dict(raw)
    role = spec.pop("role", "")
    ref = _resolve(session, doc, spec, converter, unit)
    ref.role = role
    return ref


def _resolve(session, doc, spec: dict, converter, unit) -> Ref:
    if "name" in spec:
        return _named(session, doc, str(spec["name"]))
    for key, noun in (("any_face", "face"), ("face", "face"), ("any_edge", "edge"), ("edge", "edge")):
        if key in spec:
            pool = (selection.faces if noun == "face" else selection.edges)(doc, key.startswith("any_"))
            entity = selection.by_index(pool, spec[key], noun)
            return _from_shape(f"{noun} {spec[key]}", entity.reference, entity.shape)
    if "segment" in spec:
        sketch = sketches.require_sketch_named(doc, str(spec.get("sketch") or ""))
        found = dict(sketches.segments(sketch)).get(spec["segment"])
        if found is None:
            raise ToolError("INVALID_INDEX", f"'{sketch.Label}' has no segment {spec['segment']}.")
        return _from_shape(f"segment {spec['segment']}", (sketch, f"Edge{spec['segment']}"), found)
    if "vertex" in spec:
        return _vertex(doc, vector(converter.points_to_mm(list(spec["vertex"])[:3], unit)))
    raise ToolError(
        "INVALID_PARAMETER",
        f"{spec!r} is not a reference.",
        hint="Use a name, or one of {face|edge|any_face|any_edge: number}, "
        "{segment: number, sketch: name}, {vertex: [x, y, z]}.",
    )


def _origin_feature(session, doc, role: str):
    body = session.active_body(doc, create=session.doc_type(doc) == "PART")
    return sketches.origin_plane(body, role) if body is not None else None


def _named(session, doc, name: str) -> Ref:
    fc = app()
    role = sketches.standard_plane(name)
    if role and find_object(doc, name) is None:
        placement, _ = sketches.plane_placement(doc, name)
        support = _origin_feature(session, doc, role)
        normal = placement.Rotation.multVec(fc.Vector(0, 0, 1))
        return Ref(name, (support, "") if support else None, None, {"plane": (placement.Base, normal)})
    key = name.strip().upper().removesuffix("AXIS").strip(" _-+")
    if key in ("X", "Y", "Z") and find_object(doc, name) is None:
        support = _origin_feature(session, doc, f"{key}_Axis")
        direction = fc.Vector(*(1.0 if key == axis else 0.0 for axis in "XYZ"))
        return Ref(name, (support, "") if support else None, None, {"line": (fc.Vector(), direction)})
    if key == "ORIGIN" and find_object(doc, name) is None:
        support = _origin_feature(session, doc, "XY_Plane")
        return Ref("origin", (support, "") if support else None, None, {"point": fc.Vector()})
    found = find_object(doc, name)
    if found is None:
        raise ToolError(
            "FEATURE_NOT_FOUND",
            f"There is no plane, axis, point or feature named '{name}'.",
            hint="analyze_model(analysis_type='features') lists the tree.",
        )
    return _from_object(found)


def _from_object(obj) -> Ref:
    placement = obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement
    along = placement.Rotation.multVec(app().Vector(0, 0, 1))
    where = placement.Base
    if is_type(obj, "PartDesign::Plane", "Part::DatumPlane", "App::Plane"):
        return Ref(obj.Label, (obj, ""), None, {"plane": (where, along)})
    if is_type(obj, "PartDesign::Line", "Part::DatumLine", "App::Line"):
        return Ref(obj.Label, (obj, ""), None, {"line": (where, along)})
    if is_type(obj, "PartDesign::Point", "Part::DatumPoint", "App::Point"):
        return Ref(obj.Label, (obj, ""), None, {"point": where})
    if is_type(
        obj, "PartDesign::CoordinateSystem", "Part::LocalCoordinateSystem", "App::LocalCoordinateSystem"
    ):
        return Ref(
            obj.Label, (obj, ""), None, {"point": where, "plane": (where, along), "line": (where, along)}
        )
    shape = getattr(obj, "Shape", None)
    geometry: dict = {}
    if is_type(obj, "Sketcher::SketchObject"):
        geometry["plane"] = (where, along)
        if shape is not None and len(shape.Edges) == 1:
            geometry.update({k: v for k, v in _edge_geometry(shape.Edges[0]).items() if k != "plane"})
            return Ref(obj.Label, (obj, "Edge1"), shape.Edges[0], geometry)
        if not shape.Edges and len(shape.Vertexes) == 1:
            geometry["point"] = shape.Vertexes[0].Point
        return Ref(obj.Label, (obj, ""), None, geometry)
    if shape is None or shape.isNull():
        raise ToolError("INVALID_PARAMETER", f"'{obj.Label}' has no geometry to refer to.")
    if len(shape.Faces) == 1:
        return _from_shape(obj.Label, (obj, "Face1"), shape.Faces[0])
    if len(shape.Edges) == 1:
        return _from_shape(obj.Label, (obj, "Edge1"), shape.Edges[0])
    if not shape.Edges and len(shape.Vertexes) == 1:
        return _from_shape(obj.Label, (obj, "Vertex1"), shape.Vertexes[0])
    raise ToolError(
        "INVALID_PARAMETER",
        f"'{obj.Label}' has many faces and edges; say which one.",
        hint="Use {face: number} or {edge: number} (in a plan: {face: {of: id, normal: top}}).",
    )


def _from_shape(label: str, support: tuple, shape) -> Ref:
    if shape.ShapeType == "Vertex":
        return Ref(label, support, shape, {"point": shape.Point})
    if shape.ShapeType == "Edge":
        return Ref(label, support, shape, _edge_geometry(shape))
    surface = shape.Surface
    if surface.TypeId == "Part::GeomPlane":
        centre = shape.CenterOfMass
        return Ref(label, support, shape, {"plane": (centre, selection.normal_at(shape, centre))})
    if hasattr(surface, "Axis"):
        middle = shape.CenterOfMass
        base = getattr(surface, "Center", None) or getattr(surface, "Apex", middle)
        axis = surface.Axis
        return Ref(label, support, shape, {"line": (base + axis * (middle - base).dot(axis), axis)})
    if hasattr(surface, "Center"):
        return Ref(label, support, shape, {"point": surface.Center})
    return Ref(label, support, shape, {})


def _edge_geometry(edge) -> dict:
    first, last = edge.ParameterRange
    curve = edge.Curve
    if curve.TypeId in ("Part::GeomLine", "Part::GeomLineSegment"):
        a, b = edge.valueAt(first), edge.valueAt(last)
        return {"line": (a, (b - a).normalize())}
    if hasattr(curve, "Center"):
        return {"point": curve.Center, "plane": (curve.Center, curve.Axis)}
    return {}


def _vertex(doc, point) -> Ref:
    label = f"vertex [{point.x:g}, {point.y:g}, {point.z:g}]"
    for obj in selection.results(doc) + [o for o in doc.Objects if is_type(o, "Sketcher::SketchObject")]:
        for number, vertex in enumerate(obj.Shape.Vertexes, start=1):
            if vertex.Point.distanceToPoint(point) <= _VERTEX_TOLERANCE:
                target = obj.Tip if is_type(obj, "PartDesign::Body") and obj.Tip else obj
                return Ref(label, (target, f"Vertex{number}"), vertex, {"point": vertex.Point})
    raise ToolError(
        "SELECTION_FAILED",
        f"There is no vertex at [{point.x:g}, {point.y:g}, {point.z:g}] mm.",
        hint="analyze_model(analysis_type='edges') lists edge ends. "
        "For a point anywhere in space use a point of type coordinates.",
    )


# ---------------------------------------------------------------------------
# creating and attaching datums
# ---------------------------------------------------------------------------

_TYPES = {
    "plane": ("PartDesign::Plane", "Part::DatumPlane", "Plane"),
    "axis": ("PartDesign::Line", "Part::DatumLine", "Axis"),
    "point": ("PartDesign::Point", "Part::DatumPoint", "Point"),
    "coordinate_system": ("PartDesign::CoordinateSystem", "Part::LocalCoordinateSystem", "Coordinate_System"),
}
#: Attachment modes to try, by datum kind and the type of the reference's sub-element.
_FRAMES = {
    "Face": ("FlatFace", "MidPoint", "InertialCS"),
    "Edge": ("NormalToEdge", "Concentric", "MidPoint"),
    "Vertex": ("Translate", "MidPoint"),
    "": ("FlatFace", "ObjectXY", "Translate"),
}
_MODES = {
    "plane": _FRAMES,
    "coordinate_system": _FRAMES,
    "axis": {
        "Face": ("AxisOfCurvature", "FaceNormal", "AxisOfInertia1"),
        "Edge": ("TwoPointLine", "AxisOfCurvature", "Tangent"),
        "Vertex": (),
        "": ("ObjectZ",),
    },
    "point": {
        "Face": ("CenterOfMass", "Vertex"),
        "Edge": ("OnEdge", "CenterOfCurvature", "CenterOfMass"),
        "Vertex": ("Vertex",),
        "": ("ObjectOrigin",),
    },
}
#: Modes that take several vertices at once.
_BY_POINTS = {"plane": ("ThreePointsPlane", 3), "axis": ("TwoPointLine", 2)}


def _datum(session, doc, kind: str):
    inside, outside, label = _TYPES[kind]
    if session.doc_type(doc) == "PART":
        datum = session.active_body(doc).newObject(inside, label)
    else:
        datum = doc.addObject(outside, label)
    if kind == "plane" and "ResizeMode" in datum.PropertiesList:
        _size(doc, datum)
    return datum


def _size(doc, plane) -> None:
    box = app().BoundBox()
    for obj in selection.results(doc):
        box.add(obj.Shape.BoundBox)
    if box.isValid() and box.DiagonalLength > 0:
        plane.ResizeMode = "Manual"
        plane.Length = plane.Width = max(10.0, box.DiagonalLength * 1.2)


def place(datum, kind: str, refs: list[Ref], placement) -> bool:
    """Put ``datum`` at ``placement``, attached to its references if possible; tells whether it is."""
    supports = [r.support for r in refs if r.support is not None]
    if kind in _BY_POINTS:
        mode, needed = _BY_POINTS[kind]
        vertices = [s for s in supports if s[1].startswith("Vertex")]
        if len(vertices) == needed and _try_mode(datum, vertices, mode, placement):
            return True
    for obj, sub in supports:
        for mode in _MODES[kind].get(sub.rstrip("0123456789"), ()):
            if _try_mode(datum, [(obj, sub)], mode, placement):
                return True
    datum.AttachmentSupport = None
    datum.MapMode = "Deactivated"
    datum.Placement = placement
    return False


def _try_mode(datum, support: list, mode: str, placement) -> bool:
    try:
        datum.AttachmentSupport = support
        datum.MapMode = mode
        datum.AttachmentOffset = app().Placement()
        if not datum.recompute() or not datum.isValid():
            return False
        datum.AttachmentOffset = datum.Placement.inverse().multiply(placement)
        datum.recompute()
        return datum.isValid() and datum.Placement.isSame(placement, 1e-6)
    except Exception:  # noqa: BLE001 - this mode does not take this support
        return False


# ---------------------------------------------------------------------------
# planes
# ---------------------------------------------------------------------------


def _plane_kind(kind: str, constraints, refs: list[Ref]) -> str:
    """The plane type a list of per-reference constraints asks for."""
    if not constraints or tuple(constraints) == PLANE_TYPES[kind][: len(constraints)]:
        return kind
    given = ["coincident" if c == "project" else c for c in constraints]
    first, rest = given[0], given[1:]
    if first == "perpendicular":
        return "normal_to_curve" if refs[0].shape is not None and refs[0].shape.ShapeType == "Edge" else first
    if first in ("angle", "parallel", "tangent", "midplane"):
        return first
    if first == "distance":
        return "offset"
    return {0: "coincident", 1: "three_point", 2: "three_point"}[len(rest)]


def _through_line(kind: str, refs: list[Ref]):
    """Point and direction of the line a plane turns about: an axis, or two points."""
    if len(refs) > 1 and "line" in refs[1].geometry:
        return refs[1].line()
    if len(refs) > 2:
        a, b = refs[1].point(), refs[2].point()
        return a, (b - a).normalize()
    raise ToolError(
        "INVALID_PARAMETER",
        f"A plane of type {kind} needs a plane, then an axis or straight edge to pass through.",
        hint="references: [front, {edge: ...}] or [front, Axis1].",
    )


def _need_refs(kind: str, refs: list[Ref], count: int) -> None:
    if len(refs) < count:
        raise ToolError("MISSING_PARAMETER", f"A {kind} needs {count} references, got {len(refs)}.")


def _plane_offset(refs, distance, angle):
    point, normal = refs[0].plane()
    return point + normal * distance, normal


def _plane_angle(refs, distance, angle):
    if angle is None:
        raise ToolError("MISSING_PARAMETER", "An angle plane needs angle.")
    _, normal = refs[0].plane()
    point, axis = _through_line("angle", refs)
    if abs(normal.dot(axis)) > 1e-4:
        raise ToolError(
            "INVALID_PARAMETER",
            "The axis must lie parallel to the plane it turns from.",
            hint="Pick another edge.",
        )
    return point, app().Rotation(axis, angle).multVec(normal)


def _plane_parallel(refs, distance, angle):
    _need_refs("parallel plane", refs, 2)
    return _base(refs[1]), refs[0].plane()[1]


def _base(ref: Ref):
    kind, value = ref.need("point", "line", "plane")
    return value if kind == "point" else value[0]


def _plane_perpendicular(refs, distance, angle):
    if "plane" not in refs[0].geometry or refs[0].shape is not None and refs[0].shape.ShapeType == "Edge":
        return _plane_normal(refs, distance, angle)
    _, normal = refs[0].plane()
    point, axis = _through_line("perpendicular", refs)
    across = normal.cross(axis)
    if across.Length < _PARALLEL:
        raise ToolError(
            "INVALID_PARAMETER",
            "The axis is already perpendicular to that plane, so any plane through it would do.",
            hint="Use an axis that is not at a right angle to the plane, or type: angle.",
        )
    return point, across.normalize()


def _plane_normal(refs, distance, angle):
    ref = refs[0]
    if ref.shape is None or ref.shape.ShapeType != "Edge":
        point, direction = ref.line()
        return (_base(refs[1]) if len(refs) > 1 else point), direction
    edge = ref.shape
    first, last = edge.ParameterRange
    at = first
    if len(refs) > 1:
        at = edge.Curve.parameter(_base(refs[1]))
        at = min(max(at, first), last)
    return edge.valueAt(at), edge.tangentAt(at)


def _plane_midplane(refs, distance, angle):
    _need_refs("midplane", refs, 2)
    (p1, n1), (p2, n2) = refs[0].plane(), refs[1].plane()
    if n1.cross(n2).Length < _PARALLEL:
        middle = p1 + n1 * ((p2 - p1).dot(n1) / 2)
        return middle, n1
    line = _intersect_planes(p1, n1, p2, n2)
    return line[0], (n1 + n2 if n1.dot(n2) >= 0 else n1 - n2).normalize()


def _plane_three_point(refs, distance, angle):
    if len(refs) == 2:  # a line and a point
        lines = [r for r in refs if "line" in r.geometry]
        points = [r for r in refs if "point" in r.geometry]
        if not lines or not points:
            raise ToolError("INVALID_PARAMETER", "Give three points, or an axis and a point off it.")
        (a, along), c = lines[0].line(), points[0].point()
        b = a + along
    else:
        _need_refs("three-point plane", refs, 3)
        a, b, c = (r.point() for r in refs[:3])
    normal = (b - a).cross(c - a)
    if normal.Length < _PARALLEL:
        raise ToolError("INVALID_PARAMETER", "The three points lie on one line.")
    return a, normal.normalize()


def _plane_tangent(refs, distance, angle):
    shape = refs[0].shape
    if shape is None or shape.ShapeType != "Face" or not hasattr(shape.Surface, "Radius"):
        raise ToolError("INVALID_PARAMETER", "A tangent plane needs a cylindrical face first.")
    surface = shape.Surface
    centre, axis = surface.Center, getattr(surface, "Axis", None)
    if len(refs) < 2:
        raise ToolError("MISSING_PARAMETER", "Also give the plane it is parallel to, or a point on the face.")
    if "plane" in refs[1].geometry:
        outward = refs[1].plane()[1]
    else:
        outward = _base(refs[1]) - centre
    if axis is not None:
        outward = outward - axis * outward.dot(axis)
    if outward.Length < _PARALLEL:
        raise ToolError(
            "INVALID_PARAMETER", "The plane must be parallel to the cylinder's axis to touch its side."
        )
    outward = outward.normalize()
    return centre + outward * surface.Radius, outward


def _plane_coincident(refs, distance, angle):
    return refs[0].plane()


_PLANES = {
    "offset": _plane_offset,
    "angle": _plane_angle,
    "parallel": _plane_parallel,
    "perpendicular": _plane_perpendicular,
    "normal_to_curve": _plane_normal,
    "midplane": _plane_midplane,
    "three_point": _plane_three_point,
    "tangent": _plane_tangent,
    "coincident": _plane_coincident,
    "live_section": _plane_coincident,
}


def _create_plane(session, doc, refs, s: dict) -> tuple:
    kind = one_of(s["reference_type"] or "offset", "reference_type", set(PLANE_TYPES))
    if not refs:
        raise ToolError("MISSING_PARAMETER", f"A {kind} plane needs references.")
    kind = _plane_kind(kind, s["constraints"], refs)
    distance = -s["distance"] if s["flip"] and kind == "offset" else s["distance"]
    angle = -float(s["angle"]) if s["flip"] and s["angle"] is not None else s["angle"]
    point, normal = _PLANES[kind](refs, distance, angle)
    if s["flip"] and kind not in ("offset", "angle"):
        normal = normal * -1
        if kind == "tangent":  # the opposite side of the cylinder
            centre = refs[0].shape.Surface.Center
            point = centre * 2 - point
    datum = _datum(session, doc, "plane")
    linked = place(datum, "plane", refs, sketches.frame_for(normal, point))
    out = {"type": kind, "linked": linked, "normal": selection.rounded(normal, session.config.precision)}
    if kind == "live_section":
        out["section_shown"] = _show_section(doc, datum)
    return datum, out


def _show_section(doc, plane) -> bool:
    """Clip the 3D view at the plane; there is nothing to clip without a window."""
    window = gui()
    if window is None or window.getDocument(doc.Name).activeView() is None:
        return False
    view = window.getDocument(doc.Name).activeView()
    if view.hasClippingPlane():
        view.toggleClippingPlane(toggle=0)
    # The clipped half is the one the plane's normal points into.
    view.toggleClippingPlane(toggle=1, noManip=True, pla=plane.getGlobalPlacement())
    return True


# ---------------------------------------------------------------------------
# axes
# ---------------------------------------------------------------------------


def _intersect_planes(p1, n1, p2, n2):
    along = n1.cross(n2)
    if along.Length < _PARALLEL:
        raise ToolError("INVALID_PARAMETER", "The two planes are parallel, so they meet in no axis.")
    d1, d2 = p1.dot(n1), p2.dot(n2)
    point = (n2.cross(along) * d1 + along.cross(n1) * d2) * (1.0 / along.dot(along))
    return point, along.normalize()


def _axis_of(kind: str, refs: list[Ref]):
    if kind in ("edge", "cylinder"):
        _need_refs(f"{kind} axis", refs, 1)
        if "line" not in refs[0].geometry and "plane" in refs[0].geometry and "point" in refs[0].geometry:
            return refs[0].plane()  # a circle: the line through its centre
        return refs[0].line()
    _need_refs(f"{kind} axis", refs, 2)
    if kind == "two_points":
        a, b = refs[0].point(), refs[1].point()
        if a.distanceToPoint(b) < _PARALLEL:
            raise ToolError("INVALID_PARAMETER", "The two points coincide.")
        return a, (b - a).normalize()
    if kind == "point_face":
        first, second = refs if "point" in refs[0].geometry else refs[::-1]
        if second.shape is not None and second.shape.ShapeType == "Face":
            return first.point(), selection.normal_at(second.shape, first.point())
        return first.point(), second.plane()[1]
    lines = [r for r in refs[:2] if "plane" not in r.geometry and "line" in r.geometry]
    if lines:
        return lines[0].line()
    return _intersect_planes(*refs[0].plane(), *refs[1].plane())


def _create_axis(session, doc, refs, s: dict) -> tuple:
    kind = one_of(s["reference_type"] or "two_planes", "reference_type", set(AXIS_TYPES))
    point, along = _axis_of(kind, refs)
    if s["flip"]:
        along = along * -1
    precision = session.config.precision
    datum = _datum(session, doc, "axis")
    turn = app().Rotation(app().Vector(0, 0, 1), along)
    linked = place(datum, "axis", refs, app().Placement(point, turn))
    return datum, {
        "type": kind,
        "linked": linked,
        "point": selection.rounded(point, precision),
        "direction": selection.rounded(along, precision),
    }


# ---------------------------------------------------------------------------
# points
# ---------------------------------------------------------------------------


def _edge_of(ref: Ref):
    if ref.shape is None or ref.shape.ShapeType != "Edge":
        raise ToolError("INVALID_PARAMETER", f"{ref.label} is not an edge or sketch segment.")
    return ref.shape


def _as_shape(ref: Ref):
    """A shape to intersect or project with; planes and axes become very large ones."""
    import Part

    if ref.shape is not None:
        return ref.shape
    if "plane" in ref.geometry:
        point, normal = ref.plane()
        size = 1e5
        face = Part.makePlane(size, size, app().Vector(-size / 2, -size / 2, 0))
        face.Placement = sketches.frame_for(normal, point)
        return face
    if "line" in ref.geometry:
        point, along = ref.line()
        return Part.makeLine(point - along * 1e5, point + along * 1e5)
    return Part.Vertex(ref.point())


def _along(edge, s: dict) -> list:
    if s["count"]:
        number = int(s["count"])
        if number < 1:
            raise ToolError("INVALID_PARAMETER", "count must be 1 or more.")
        gaps = number if edge.isClosed() else number + 1
        lengths = [edge.Length * i / gaps for i in range(0 if edge.isClosed() else 1, gaps)]
    elif s["percent"] is not None:
        lengths = [edge.Length * float(s["percent"]) / 100]
    elif s["distance"] is not None:
        lengths = [s["distance"]]
    else:
        raise ToolError("MISSING_PARAMETER", "A point on an edge needs distance, percent or count.")
    if any(not -1e-9 <= at <= edge.Length + 1e-9 for at in lengths):
        raise ToolError("INVALID_PARAMETER", f"The edge is only {edge.Length:g} mm long.")
    return [edge.valueAt(edge.getParameterByLength(at)) for at in lengths]


def _points_of(kind: str, refs: list[Ref], s: dict) -> list:
    if kind in ("vertex", "coordinates"):
        if s["point"] is None:
            raise ToolError("MISSING_PARAMETER", f"A {kind} point needs point: [x, y, z].")
        return [s["point"]]
    _need_refs(f"{kind} point", refs, 2 if kind in ("projection", "intersection") else 1)
    first = refs[0]
    if kind == "arc_center":
        return [first.point()]
    if kind == "face_center":
        if first.shape is None or first.shape.ShapeType != "Face":
            raise ToolError("INVALID_PARAMETER", f"{first.label} is not a face.")
        return [first.shape.CenterOfMass]
    if kind == "on_edge":
        return _along(_edge_of(first), s)
    if kind == "projection":
        target = refs[1]
        if "plane" in target.geometry:
            base, normal = target.plane()
            return [first.point() - normal * (first.point() - base).dot(normal)]
        import Part

        return [_as_shape(target).distToShape(Part.Vertex(first.point()))[1][0][0]]
    gap, pairs, _ = _as_shape(first).distToShape(_as_shape(refs[1]))
    if gap > 1e-6:
        raise ToolError("INVALID_PARAMETER", f"Those references do not meet; they are {gap:g} mm apart.")
    return [pairs[0][0]]


def _create_point(session, doc, refs, s: dict) -> tuple:
    kind = one_of(s["reference_type"] or "vertex", "reference_type", set(POINT_TYPES))
    if kind == "vertex" and s["point"] is not None:
        refs = [_vertex(doc, s["point"])]
    found = _points_of(kind, refs, s)
    made, linked = [], True
    for point in found:
        datum = _datum(session, doc, "point")
        linked = place(datum, "point", refs, app().Placement(point, app().Rotation())) and linked
        made.append(datum)
    out = {
        "type": kind,
        "linked": linked,
        "points": [selection.rounded(p, session.config.precision) for p in found],
    }
    if len(made) > 1:
        out["features"] = [d.Label for d in made]
    return made, out


# ---------------------------------------------------------------------------
# coordinate systems
# ---------------------------------------------------------------------------


def _direction_of(ref: Ref):
    kind, value = ref.need("line", "plane")
    return value[1]


def _create_coordinate_system(session, doc, refs, s: dict) -> tuple:
    fc = app()
    roles = {r.role or "origin": r for r in refs}
    origin = fc.Vector()
    if "origin" in roles:
        origin = _base(roles["origin"])
    elif s["point"] is not None:
        origin = s["point"]
    if s["rotation"] is not None:
        turn = fc.Rotation()
        for axis, angle in zip(((1, 0, 0), (0, 1, 0), (0, 0, 1)), s["rotation"]):
            turn = fc.Rotation(fc.Vector(*axis), float(angle)).multiply(turn)
    else:
        turn = _axes_rotation({k: _direction_of(roles[k]) for k in "xyz" if k in roles}, s["axis_flip"])
    datum = _datum(session, doc, "coordinate_system")
    linked = place(datum, "coordinate_system", refs, fc.Placement(origin, turn))
    precision = session.config.precision
    axes = {k: selection.rounded(turn.multVec(fc.Vector(*v)), precision) for k, v in
            (("x", (1, 0, 0)), ("y", (0, 1, 0)), ("z", (0, 0, 1)))}  # fmt: skip
    return datum, {"origin": selection.rounded(origin, precision), "axes": axes, "linked": linked}


def _axes_rotation(given: dict, flips):
    """A right-handed frame from up to three directions; the first one given is exact."""
    fc = app()
    for name, flip in zip("xyz", flips or ()):
        if flip:
            standard = fc.Vector(*(1.0 if name == a else 0.0 for a in "xyz"))
            given = {**given, name: given.get(name, standard) * -1}
    order = [k for k in "zxy" if k in given]
    if not order:
        return fc.Rotation()
    primary = given[order[0]]
    helper = next((given[k] for k in order[1:] if primary.cross(given[k]).Length > 1e-6), None)
    if len(order) == 1 or helper is None:
        standard = fc.Vector(*(1.0 if order[0] == a else 0.0 for a in "xyz"))
        return fc.Rotation(standard, primary)
    vectors = {k: given.get(k, fc.Vector()) for k in "xyz"}
    second = next(k for k in order[1:] if given[k] is helper)
    third = ({"x", "y", "z"} - {order[0], second}).pop()
    vectors[third] = fc.Vector()
    return fc.Rotation(vectors["x"], vectors["y"], vectors["z"], (order[0] + second + third).upper())


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------

_CREATE = {
    "plane": _create_plane,
    "axis": _create_axis,
    "point": _create_point,
    "coordinate_system": _create_coordinate_system,
}


def create(
    session,
    kind: str,
    references=None,
    *,
    reference_type=None,
    constraints=None,
    distance=None,
    angle=None,
    flip: bool = False,
    axis_flip=None,
    rotation=None,
    point=None,
    percent=None,
    count=None,
    hide: bool = True,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    kind = one_of(kind, "geometry_type", set(KINDS))
    unknown = [c for c in constraints or () if c not in CONSTRAINTS]
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown constraint {unknown[0]!r}.", hint=", ".join(CONSTRAINTS)
        )
    doc.recompute()
    refs = [resolve(session, doc, raw, converter, unit) for raw in references or ()]
    settings = {
        "reference_type": reference_type,
        "constraints": constraints,
        "distance": converter.to_mm(distance, unit)
        if distance is not None
        else (0.0 if kind == "plane" else None),
        "angle": angle,
        "flip": flip,
        "axis_flip": axis_flip,
        "rotation": rotation,
        "point": vector(converter.points_to_mm(point, unit)) if point is not None else None,
        "percent": percent,
        "count": count,
    }
    made, details = _CREATE[kind](session, doc, refs, settings)
    datums = made if isinstance(made, list) else [made]
    doc.recompute()
    for datum in datums:
        if not datum.isValid():
            raise ToolError("FEATURE_FAILED", f"The {kind} could not be built: {datum.getStatusString()}.")
        if hide:
            hide_object(datum)
    return {"feature": datums[0].Label, "geometry_type": kind, **details}


def add_reference_geometry(
    session,
    geometry_type: str,
    *,
    base_plane=None,
    offset=None,
    entity1=None,
    entity1_type: str = "PLANE",
    entity2=None,
    entity2_type: str = "PLANE",
    point=None,
    references=None,
    reference_type=None,
    **options,
) -> dict:
    """The flat form of :func:`create`: an offset plane, an axis of two names, a vertex point."""
    kind = one_of(geometry_type, "geometry_type", set(KINDS))
    if references is None and reference_type is None:
        if kind == "plane":
            references = [base_plane or "front"]
            options["distance"] = offset or 0
        elif kind == "axis":
            if not entity1:
                raise ToolError("MISSING_PARAMETER", "An axis needs entity1 and entity2, or references.")
            references = [entity1, *([entity2] if entity2 else [])]
            if not entity2:
                reference_type = "edge"
    elif kind == "plane" and options.get("distance") is None:
        options["distance"] = offset
    return create(session, kind, references, reference_type=reference_type, point=point, **options)
