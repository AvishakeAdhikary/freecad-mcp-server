"""3D sketches: curves anywhere in space, kept together as one path object.

FreeCAD has no 3D sketcher, so the curves are stored as a plain shape. It serves
wherever a path or a set of segments is needed (sweeps, weldments, composite curves).
"""

from __future__ import annotations

import math

from ...util.result import ToolError
from ..session import vector
from . import sketches

ENTITY_FIELDS: dict[str, dict[str, str]] = {
    "line": {"start": "xyz", "end": "xyz"},
    "centerline": {"start": "xyz", "end": "xyz"},
    "point": {"at": "xyz"},
    "arc": {"start": "xyz", "mid": "xyz", "end": "xyz"},
    "spline": {"points": "xyz[]"},
    "polyline": {"points": "xyz[]", "closed?": "bool", "fillet?": "length"},
    "fillet": {"at": "xyz", "radius": "length"},
}
_SAME = 1e-6


def _xyz(converter, unit, value, label: str):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ToolError("INVALID_PARAMETER", f"{label} must be [x, y, z].")
    return vector(converter.points_to_mm([float(v) for v in value], unit))


def _points(converter, unit, value, label: str, minimum: int = 2) -> list:
    if not isinstance(value, (list, tuple)) or len(value) < minimum:
        raise ToolError("INVALID_PARAMETER", f"{label} needs at least {minimum} [x, y, z] points.")
    return [_xyz(converter, unit, p, f"{label}[{i}]") for i, p in enumerate(value)]


def spline_through(points: list, closed: bool = False):
    import Part

    curve = Part.BSplineCurve()
    if closed and points[0].distanceToPoint(points[-1]) < _SAME:
        points = points[:-1]
    curve.interpolate(Points=points, PeriodicFlag=closed)
    return curve.toShape()


class _Drawing:
    """The curves drawn so far; ``lines`` stay as point pairs until their corners are rounded."""

    def __init__(self, converter, unit):
        self.converter, self.unit = converter, unit
        self.curves: list = []  # [a, b] for a line, else an edge
        self.points: list = []
        self.construction: list = []
        self.fillets = 0

    def xyz(self, record: dict, name: str):
        return _xyz(self.converter, self.unit, record.get(name), f"{record['type']}.{name}")

    def line(self, a, b, construction: bool) -> None:
        if a.distanceToPoint(b) < _SAME:
            raise ToolError("INVALID_PARAMETER", "A 3D line's two ends are the same point.")
        (self.construction if construction else self.curves).append([a, b])

    def add(self, record: dict) -> None:
        import Part

        kind = record.get("type") or record.get("entity_type")
        if kind not in ENTITY_FIELDS:
            raise ToolError(
                "INVALID_PARAMETER",
                f"Unknown 3D sketch entity {kind!r}.",
                hint=f"Use: {', '.join(ENTITY_FIELDS)}.",
            )
        record = {**record, "type": kind}
        guide = kind == "centerline" or bool(record.get("construction"))
        if kind in ("line", "centerline"):
            self.line(self.xyz(record, "start"), self.xyz(record, "end"), guide)
        elif kind == "point":
            self.points.append(self.xyz(record, "at"))
        elif kind == "arc":
            try:
                arc = Part.Arc(*(self.xyz(record, k) for k in ("start", "mid", "end"))).toShape()
            except Part.OCCError:
                raise ToolError("INVALID_PARAMETER", "The three arc points lie on a straight line.") from None
            self.curves.append(arc)
        elif kind == "spline":
            self.curves.append(
                spline_through(_points(self.converter, self.unit, record.get("points"), "spline.points"))
            )
        elif kind == "polyline":
            self._polyline(record, guide)
        else:
            self.fillet(self.xyz(record, "at"), self.converter.to_mm(record["radius"], self.unit))

    def _polyline(self, record: dict, guide: bool) -> None:
        points = _points(self.converter, self.unit, record.get("points"), "polyline.points")
        closed = bool(record.get("closed")) and len(points) > 2
        chain = points + [points[0]] if closed else points
        for a, b in zip(chain, chain[1:]):
            self.line(a, b, guide)
        if record.get("fillet"):
            radius = self.converter.to_mm(record["fillet"], self.unit)
            for corner in points if closed else points[1:-1]:
                self.fillet(corner, radius)

    def fillet(self, at, radius: float) -> None:
        """Round the corner where two lines meet at ``at``."""
        import Part

        ends = [
            (line, i)
            for line in self.curves
            if isinstance(line, list)
            for i in (0, 1)
            if line[i].distanceToPoint(at) < 1e-4
        ]
        where = f"[{at.x:g}, {at.y:g}, {at.z:g}]"
        if len(ends) != 2:
            raise ToolError(
                "SKETCH_ENTITY_FAILED",
                f"No corner of two lines at {where} to round.",
                hint="Lines must meet there.",
            )
        (first, i), (second, j) = ends
        u, v = (first[1 - i] - first[i]).normalize(), (second[1 - j] - second[j]).normalize()
        angle = u.getAngle(v)
        if angle > math.pi - 1e-6:
            return  # the lines run straight on: nothing to round
        reach = radius / math.tan(angle / 2)
        if reach >= min((line[1] - line[0]).Length for line in (first, second)) - _SAME:
            raise ToolError(
                "SKETCH_ENTITY_FAILED", f"A {radius:g} mm fillet does not fit the corner at {where}."
            )
        corner, bisector = first[i], (u + v).normalize()
        middle = corner + bisector * (radius / math.sin(angle / 2) - radius)
        a, b = corner + u * reach, corner + v * reach
        first[i], second[j] = a, b
        self.curves.insert(self.curves.index(first) + 1, Part.Arc(a, middle, b).toShape())
        self.fillets += 1

    def edges(self) -> list:
        import Part

        return [Part.makeLine(*c) if isinstance(c, list) else c for c in self.curves]


def create_sketch3d(session, entities: list, *, unit=None, converter=None) -> dict:
    """One path object holding ``entities`` (see :data:`ENTITY_FIELDS`)."""
    import Part

    doc = session.require_doc("PART", "ASSEMBLY")
    if not entities:
        raise ToolError("MISSING_PARAMETER", "A 3D sketch needs at least one entity.")
    sketches.exit_sketch(session)
    drawing = _Drawing(converter, unit)
    # Corners are rounded last, so a fillet may be listed before the lines it joins.
    for record in sorted(
        map(dict, entities), key=lambda r: (r.get("type") or r.get("entity_type")) == "fillet"
    ):
        drawing.add(record)
    edges = drawing.edges()
    if not edges and not drawing.points:
        raise ToolError(
            "EMPTY_SKETCH", "The 3D sketch has only construction lines.", hint="Add a real curve."
        )
    path = doc.addObject("Part::Feature", "Sketch3D")
    chains = Part.sortEdges(edges) if edges else []
    if len(chains) == 1 and not drawing.points:
        path.Shape = Part.Wire(chains[0])
    else:
        path.Shape = Part.makeCompound(
            [e for chain in chains for e in chain] + [Part.Vertex(p) for p in drawing.points]
        )
    doc.recompute()
    return {
        "sketch": path.Label,
        "entities": len(entities),
        "segments": len(edges),
        "fillets": drawing.fillets,
        "length_mm": round(sum(e.Length for e in edges), 6),
        "chains": len(chains),
    }


def is_sketch3d(obj) -> bool:
    shape = getattr(obj, "Shape", None)
    return obj.TypeId == "Part::Feature" and shape is not None and not shape.Faces
