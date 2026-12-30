"""Coordinates of a TechDraw view: model space <-> view space <-> the sheet.

View space here is unscaled model millimetres, centred on the view, y up. TechDraw itself
mixes conventions: ``getVertexByIndex``/``getEdgeByIndex`` are unscaled with y up, while
``getVisibleEdges``/``getHiddenEdges`` are scaled with y down.
"""

from __future__ import annotations

import math

from .drawing_style import settle
from .session import is_type


class ViewFrame:
    def __init__(self, view):
        settle()
        self.view = view
        self.scale = float(view.getScale())
        section = is_type(view, "TechDraw::DrawViewSection")
        self.centre = view.SectionOrigin if section else view.getGeometricCenter()
        self.normal = _unit(view.Direction)
        self.x_axis = _unit(view.XDirection)
        self.y_axis = self.normal.cross(self.x_axis)

    # -- conversions -----------------------------------------------------------

    def to_view(self, point) -> tuple[float, float]:
        offset = point - self.centre
        return offset.dot(self.x_axis), offset.dot(self.y_axis)

    def to_sheet(self, x: float, y: float) -> tuple[float, float]:
        return self.view.X.Value + x * self.scale, self.view.Y.Value + y * self.scale

    def from_sheet(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.view.X.Value) / self.scale, (y - self.view.Y.Value) / self.scale

    def to_model(self, x: float, y: float):
        """The model point at view position ``x, y`` on the plane through the centre."""
        return self.centre + self.x_axis * x + self.y_axis * y

    # -- projected geometry ----------------------------------------------------

    def vertices(self) -> list[tuple[int, float, float]]:
        out = []
        for index in range(100_000):
            try:
                point = self.view.getVertexByIndex(index).Point
            except Exception:
                break
            out.append((index, point.x, point.y))
        return out

    def edges(self) -> list[ViewEdge]:
        visible = len(self.view.getVisibleEdges())
        out = []
        for index in range(100_000):
            try:
                edge = self.view.getEdgeByIndex(index)
            except Exception:
                break
            out.append(ViewEdge(index, edge, index < visible))
        return out

    def box(self) -> tuple[float, float, float, float]:
        """``x0, y0, x1, y1`` of the drawn lines, unscaled."""
        edges = [*self.view.getVisibleEdges(), *self.view.getHiddenEdges()]
        boxes = [e.BoundBox for e in edges if e.BoundBox.isValid()]
        if not boxes:
            return 0.0, 0.0, 0.0, 0.0
        s = self.scale
        return (
            min(b.XMin for b in boxes) / s,
            -max(b.YMax for b in boxes) / s,
            max(b.XMax for b in boxes) / s,
            -min(b.YMin for b in boxes) / s,
        )

    def sheet_box(self) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = self.box()
        return (*self.to_sheet(x0, y0), *self.to_sheet(x1, y1))


class ViewEdge:
    """One projected edge, y up."""

    def __init__(self, index: int, edge, visible: bool):
        self.index, self.visible = index, visible
        self.name = f"Edge{index}"
        ends = [(v.Point.x, v.Point.y) for v in edge.Vertexes]
        self.start, self.end = ends[0], ends[-1]
        self.length = edge.Length
        self.centre = self.radius = None
        self.sweep = 0.0
        kind = edge.Curve.TypeId
        if kind == "Part::GeomCircle":
            self.kind = "circle"
            centre = edge.Curve.Center
            self.centre, self.radius = (centre.x, centre.y), edge.Curve.Radius
            self.sweep = math.degrees(edge.LastParameter - edge.FirstParameter)
            if self.sweep < 359.9:
                self.kind = "arc"
        else:
            self.kind = "line" if kind == "Part::GeomLine" else "curve"
        self._shape = edge

    def distance(self, x: float, y: float) -> float:
        import Part

        from .session import app

        return self._shape.distToShape(Part.Vertex(app().Vector(x, y, 0)))[0]

    def points(self, count: int = 24) -> list[tuple[float, float]]:
        if self.kind == "line":
            return [self.start, self.end]
        return [(p.x, p.y) for p in self._shape.discretize(count)]


def _unit(vector):
    from .session import app

    out = app().Vector(vector)
    out.normalize()
    return out
