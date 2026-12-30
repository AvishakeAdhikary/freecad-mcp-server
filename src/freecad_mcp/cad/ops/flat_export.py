"""DXF of a part: its flat pattern with bend lines on their own layers, or a flat profile."""

from __future__ import annotations

import math
from pathlib import Path

from ...util.result import ToolError
from .. import selection
from ..session import PART, is_type

#: layer -> DXF colour number
_LAYERS = {"CUT": 7, "BEND_UP": 5, "BEND_DOWN": 1}


def write_flat_dxf(session, doc, target: Path) -> None:
    session.require_doc(PART)
    outline, bends, frame = _outline(session, doc)
    local = frame.inverse().toMatrix()
    records = []
    for edge in outline:
        records += _records(edge.transformed(local, True), "CUT")
    for edge, layer in bends:
        records += _records(edge.transformed(local, True), layer)
    target.write_text(_dxf(records), encoding="ascii")


def _outline(session, doc):
    """``(edges, [(bend edge, layer)], frame)`` of what the file shows."""
    import Part

    from .sheetmetal import bend_lines, find_flat_pattern
    from .sketches import frame_for

    flat = find_flat_pattern(doc)
    if flat is None and any("SheetMetal" in str(type(getattr(o, "Proxy", None))) for o in doc.Objects):
        from .sheetmetal import sheet_metal_feature

        sheet_metal_feature(session, "flat_pattern")
        sheet_metal_feature(session, "fold")
        flat = find_flat_pattern(doc)
    if flat is not None:
        body, subs = flat.baseObject
        fixed = body.Shape.getElement(subs[0])
        normal = selection.normal_at(fixed, selection.interior_point(fixed))
        level = fixed.CenterOfMass.dot(normal)
        edges = _boundary([f for f in flat.Shape.Faces if _on_level(f, normal, level)])
        bends = [
            (Part.LineSegment(a, b).toShape(), "BEND_UP" if up else "BEND_DOWN")
            for a, b, up in bend_lines(flat)
            if a.distanceToPoint(b) > 1e-6
        ]
        return edges, bends, frame_for(normal, fixed.CenterOfMass)
    sketch = session.open_sketch(doc)
    if sketch is not None:
        return sketch.Shape.Edges, [], sketch.getGlobalPlacement()
    faces = [e.shape for e in selection.faces(doc) if e.shape.Surface.TypeId == "Part::GeomPlane"]
    if faces:
        face = max(faces, key=lambda f: f.Area)
        return face.Edges, [], frame_for(selection.normal_at(face, face.CenterOfMass), face.CenterOfMass)
    sketches = [o for o in doc.Objects if is_type(o, "Sketcher::SketchObject")]
    if not sketches:
        raise ToolError(
            "NOTHING_TO_EXPORT",
            "A part's DXF needs a flat pattern, a sketch or a flat face, and it has none.",
        )
    return sketches[-1].Shape.Edges, [], sketches[-1].getGlobalPlacement()


def _on_level(face, normal, level: float) -> bool:
    if face.Surface.TypeId != "Part::GeomPlane":
        return False
    return (
        abs(abs(face.Surface.Axis.dot(normal)) - 1) < 1e-6
        and abs(face.CenterOfMass.dot(normal) - level) < 1e-4
    )


def _boundary(faces: list) -> list:
    """Edges on only one of the faces: the outline without the seams at bends."""
    if len(faces) == 1:
        return faces[0].Edges
    import Part

    joined = Part.makeCompound(faces)
    shell = faces[0].multiFuse(faces[1:]).removeSplitter() if len(faces) > 1 else joined
    return [e for f in shell.Faces for e in f.Edges]


def _records(edge, layer: str) -> list[tuple]:
    kind = edge.Curve.TypeId
    if kind == "Part::GeomLine":
        a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
        return [("LINE", layer, (a.x, a.y, b.x, b.y))]
    if kind == "Part::GeomCircle":
        c, r = edge.Curve.Center, edge.Curve.Radius
        if len(edge.Vertexes) < 2:
            return [("CIRCLE", layer, (c.x, c.y, r))]
        first, last, middle = (edge.valueAt(p) for p in (*edge.ParameterRange, sum(edge.ParameterRange) / 2))
        a, b, m = (math.degrees(math.atan2(p.y - c.y, p.x - c.x)) % 360 for p in (first, last, middle))
        if (m - a) % 360 > (b - a) % 360:  # DXF arcs run counter-clockwise
            a, b = b, a
        return [("ARC", layer, (c.x, c.y, r, a, b))]
    points = edge.discretize(Deflection=0.01)
    return [("LINE", layer, (a.x, a.y, b.x, b.y)) for a, b in zip(points, points[1:], strict=False)]


_CODES = {"LINE": (10, 20, 11, 21), "CIRCLE": (10, 20, 40), "ARC": (10, 20, 40, 50, 51)}


def _dxf(records: list[tuple]) -> str:
    """An R12 file, which every CAM program reads."""
    out = [
        "0",
        "SECTION",
        "2",
        "HEADER",
        "9",
        "$ACADVER",
        "1",
        "AC1009",
        "9",
        "$INSUNITS",
        "70",
        "4",
        "0",
        "ENDSEC",
    ]
    out += ["0", "SECTION", "2", "TABLES", "0", "TABLE", "2", "LAYER", "70", str(len(_LAYERS))]
    for name, colour in _LAYERS.items():
        out += ["0", "LAYER", "2", name, "70", "0", "62", str(colour), "6", "CONTINUOUS"]
    out += ["0", "ENDTAB", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
    for kind, layer, values in records:
        out += ["0", kind, "8", layer]
        for code, value in zip(_CODES[kind], values, strict=True):
            out += [str(code), f"{value + 0.0:.6f}"]
    out += ["0", "ENDSEC", "0", "EOF"]
    return "\n".join(out) + "\n"
