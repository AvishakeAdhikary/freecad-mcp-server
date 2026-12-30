"""Stable face, edge and body numbers, and the geometry behind them.

FreeCAD models are objects that each hold a shape. The *model* here is every result
object: PartDesign bodies, plus Part-type solids and surfaces nothing else consumes.
Faces are numbered from 1 across those objects in tree order, solids first, so in the
usual one-body part number 6 is exactly ``Face6`` on screen.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .session import body_of, is_type

#: Types that never are a model result, whatever shape they carry.
_HELPERS = (
    "Sketcher::SketchObject",
    "Part::Part2DObject",
    "PartDesign::Plane",
    "PartDesign::Line",
    "PartDesign::Point",
    "PartDesign::CoordinateSystem",
    "PartDesign::SubShapeBinder",
    "PartDesign::ShapeBinder",
    "Part::DatumPlane",
    "Part::DatumLine",
    "Part::DatumPoint",
    "Part::LocalCoordinateSystem",
    "App::DatumElement",
    "App::LocalCoordinateSystem",
    "App::GeoFeatureGroupExtension",
    "App::Part",
    "TechDraw::DrawView",
    "TechDraw::DrawPage",
    "Fem::FemMeshObject",
    "Image::ImagePlane",
)
#: Users of an object that do not consume it.
_NON_CONSUMERS = (
    "Part::Section",
    "App::DocumentObjectGroup",
    "App::Part",
    "App::Link",
    "Sketcher::SketchObject",
    "PartDesign::Plane",
    "PartDesign::Line",
    "PartDesign::Point",
    "PartDesign::CoordinateSystem",
    "PartDesign::SubShapeBinder",
    "PartDesign::ShapeBinder",
    "TechDraw::DrawView",
    "TechDraw::DrawPage",
    "Spreadsheet::Sheet",
    "App::DocumentObjectGroupPython",
    "Image::ImagePlane",
)
_TOLERANCE = 1e-4


@dataclass
class Entity:
    """One face, edge or body, with the object and element name FreeCAD tools take."""

    index: int
    obj: object
    sub: str
    shape: object

    @property
    def reference(self) -> tuple:
        """``(feature, 'Face6')``: inside a body this points at its tip, as features need."""
        target = self.obj.Tip if is_type(self.obj, "PartDesign::Body") and self.obj.Tip else self.obj
        return target, self.sub


def _shape(obj):
    shape = getattr(obj, "Shape", None)
    return shape if shape is not None and hasattr(shape, "isNull") and not shape.isNull() else None


def is_result(obj) -> bool:
    """Whether ``obj`` is a final part of the model rather than an input to something."""
    if is_type(obj, *_HELPERS) or not is_type(obj, "Part::Feature"):
        return False
    shape = _shape(obj)
    if shape is None or not shape.Faces:
        return False
    if getattr(obj, "McpHelper", False) or getattr(obj, "SuppressedByMcp", False) or in_cam_job(obj):
        return False
    if is_type(obj, "PartDesign::Body"):
        return not _consumers(obj)
    if body_of(obj) is not None:
        return False
    return not _consumers(obj)


def in_cam_job(obj) -> bool:
    """Whether ``obj`` is a CAM job's own copy of the model, its stock, or a cutting tool."""
    for user in obj.InList:
        if user.TypeId.startswith("Path::"):
            if obj in (getattr(user, "Stock", None), getattr(user, "Tool", None)):
                return True
        elif (
            getattr(user, "BitBody", None) is obj
            or is_type(user, "App::DocumentObjectGroup")
            and any(
                job.TypeId.startswith("Path::") and getattr(job, "Model", None) is user for job in user.InList
            )
        ):
            return True
    return False


def _consumers(obj) -> list:
    out = []
    for user in obj.InList:
        if is_type(user, *_NON_CONSUMERS) or user.TypeId.startswith(
            ("Fem::", "Path::", "TechDraw::", "CAM::")
        ):
            continue
        if in_cam_job(user):
            continue
        if is_type(user, "PartDesign::Body"):
            if getattr(user, "BaseFeature", None) is obj:
                out.append(user)
            continue
        if not is_type(user, "Part::Feature") or getattr(user, "NonConsuming", False):
            continue  # FEM constraints, CAM jobs, comments
        if getattr(user, "McpAnnotation", False):
            continue
        out.append(user)
    return out


def results(doc, sheets: bool = True) -> list:
    """Result objects in number order: those with solids first, then surface-only ones."""
    found = [o for o in doc.Objects if is_result(o)]
    solid = [o for o in found if o.Shape.Solids]
    return solid + [o for o in found if not o.Shape.Solids] if sheets else solid


def _flatten(doc, attribute: str, sheets: bool) -> list[Entity]:
    out: list[Entity] = []
    for obj in results(doc, sheets):
        for number, shape in enumerate(getattr(obj.Shape, attribute + "s"), start=1):
            out.append(Entity(len(out) + 1, obj, f"{attribute}{number}", shape))
    return out


def faces(doc, sheets: bool = False) -> list[Entity]:
    return _flatten(doc, "Face", sheets)


def edges(doc, sheets: bool = False) -> list[Entity]:
    return _flatten(doc, "Edge", sheets)


def without_seams(chosen: list[Entity]) -> list[Entity]:
    """Drop the edges where a round face meets itself: they are no corner anybody means."""
    seams: dict[str, list] = {}
    for obj in {e.obj.Name: e.obj for e in chosen}.values():
        seams[obj.Name] = [
            edge
            for face in obj.Shape.Faces
            if len(face.Edges) > 1 and type(face.Surface).__name__ != "Plane"
            for edge in face.Edges
            if edge.isSeam(face)
        ]
    return [e for e in chosen if not any(e.shape.isSame(seam) for seam in seams[e.obj.Name])]


def bodies(doc) -> list[Entity]:
    """Every solid, then every separate surface body."""
    out: list[Entity] = []
    for obj in results(doc):
        shapes = obj.Shape.Solids or obj.Shape.Shells or obj.Shape.Faces
        for number, shape in enumerate(shapes, start=1):
            kind = "Solid" if obj.Shape.Solids else "Shell"
            out.append(Entity(len(out) + 1, obj, f"{kind}{number}" if len(shapes) > 1 else "", shape))
    return out


def by_index(entities: list[Entity], index, noun: str) -> Entity:
    from ..util.result import ToolError

    if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= len(entities):
        raise ToolError(
            "INVALID_INDEX",
            f"There is no {noun} {index!r}.",
            hint=f"Valid numbers run 1..{len(entities)} (6 is {noun.capitalize()}6)."
            if entities
            else f"The model has no {'bodies' if noun == 'body' else noun + 's'} yet.",
        )
    return entities[index - 1]


# ---------------------------------------------------------------------------
# geometry readers
# ---------------------------------------------------------------------------


def rounded(value, precision: int):
    if isinstance(value, (int, float)):
        out = round(float(value), precision)
        return 0.0 if out == 0 else out
    return [rounded(v, precision) for v in value]


def interior_point(face):
    """A point inside the face's boundary (its centre when that is inside)."""
    centre = face.CenterOfMass
    if face.Surface.TypeId == "Part::GeomPlane" and face.isInside(centre, 1e-7, True):
        return centre
    u0, u1, v0, v1 = face.ParameterRange
    for steps in (2, 5, 11):
        for i in range(1, steps):
            for j in range(1, steps):
                u, v = u0 + (u1 - u0) * i / steps, v0 + (v1 - v0) * j / steps
                if face.isPartOfDomain(u, v):
                    return face.valueAt(u, v)
    return face.Vertexes[0].Point if face.Vertexes else centre


def normal_at(face, point):
    u, v = face.Surface.parameter(point)
    return face.normalAt(u, v)


def face_geometry(face, precision: int) -> dict:
    point = interior_point(face)
    surface = face.Surface
    kind = surface.TypeId
    out: dict = {"area": rounded(face.Area, precision), "point": rounded(point, precision)}
    if kind == "Part::GeomPlane":
        out["planar"] = True
        out["normal"] = rounded(normal_at(face, point), precision)
    elif kind == "Part::GeomCylinder":
        out["cylindrical"] = True
        out["radius"] = rounded(surface.Radius, precision)
        out["axis"] = rounded(surface.Axis, precision)
        out["center"] = rounded(surface.Center, precision)
        # Whether the normal points at the axis tells a hole from a boss.
        out["hole"] = (point - surface.Center).dot(normal_at(face, point)) < 0
    else:
        out["surface"] = kind.replace("Part::Geom", "").lower()
        if hasattr(surface, "Radius"):
            out["radius"] = rounded(surface.Radius, precision)
    return out


def edge_geometry(edge, precision: int) -> dict:
    out: dict = {"length": rounded(edge.Length, precision)}
    first, last = edge.ParameterRange
    closed = edge.isClosed()
    if not closed and edge.Vertexes:
        out["start"] = rounded(edge.valueAt(first), precision)
        out["end"] = rounded(edge.valueAt(last), precision)
    out["mid"] = rounded(edge.valueAt((first + last) / 2), precision)
    try:
        curve = edge.Curve
    except TypeError:  # a curve type FreeCAD cannot name
        return {**out, "curve": "other"}
    if curve.TypeId == "Part::GeomCircle":
        out["circle"] = {
            "center": rounded(curve.Center, precision),
            "radius": rounded(curve.Radius, precision),
            "axis": rounded(curve.Axis, precision),
        }
    elif curve.TypeId not in ("Part::GeomLine", "Part::GeomLineSegment"):
        out["curve"] = curve.TypeId.replace("Part::Geom", "").lower()
    return out


def body_geometry(entity: Entity, precision: int) -> dict:
    shape = entity.shape
    solid = shape.ShapeType == "Solid"
    centre = getattr(shape, "CenterOfGravity", None) or getattr(shape, "CenterOfMass", None)
    out = {
        "body": entity.obj.Label,
        "body_type": "solid" if solid else "sheet",
        "faces": len(shape.Faces),
        "edges": len(shape.Edges),
        "area": rounded(shape.Area, precision),
    }
    if solid:
        out["volume"] = rounded(shape.Volume, precision)
    if centre is not None:
        out["point"] = rounded(centre, precision)
    return out


def body_summary(doc) -> dict:
    found = bodies(doc)
    solids = [b for b in found if b.shape.ShapeType == "Solid"]
    out = {
        "bodies": len(solids),
        "faces": len(faces(doc)),
        "edges": len(edges(doc)),
        "volume_mm3": round(math.fsum(b.shape.Volume for b in solids), 6),
    }
    if len(found) > len(solids):
        out["surface_bodies"] = len(found) - len(solids)
    return out


# ---------------------------------------------------------------------------
# which faces belong to a feature
# ---------------------------------------------------------------------------


def _same_surface(a, b, point) -> bool:
    """Whether face ``a`` lies on face ``b`` around ``point`` (a point inside ``a``)."""
    if a.Surface.TypeId != b.Surface.TypeId:
        return False
    if not b.BoundBox.isInside(point) and not _near_box(b.BoundBox, point):
        return False
    if b.distToShape(_vertex(point))[0] > _TOLERANCE:
        return False
    return abs(abs(normal_at(a, point).dot(normal_at(b, point))) - 1.0) < 1e-4


def _near_box(box, point) -> bool:
    return (
        box.XMin - _TOLERANCE <= point.x <= box.XMax + _TOLERANCE
        and box.YMin - _TOLERANCE <= point.y <= box.YMax + _TOLERANCE
        and box.ZMin - _TOLERANCE <= point.z <= box.ZMax + _TOLERANCE
    )


def _vertex(point):
    import Part

    return Part.Vertex(point)


def feature_faces(feature) -> list:
    """The faces a feature itself made, before later features changed them."""
    shape = _shape(feature)
    if shape is None:
        return []
    if not is_type(feature, "PartDesign::Feature"):
        return shape.Faces
    transform = _is_transform(feature)
    tool = None if transform else getattr(feature, "AddSubShape", None)
    if tool is not None and not tool.isNull() and tool.Faces and not is_type(feature, "PartDesign::DressUp"):
        return list(_placed(tool, feature).Faces)
    base = getattr(feature, "BaseFeature", None)
    before = _shape(base) if base is not None else None
    if before is None:
        return shape.Faces
    old = before.Faces
    fresh = []
    for face in shape.Faces:
        point = interior_point(face)
        if not any(_same_surface(face, other, point) for other in old):
            fresh.append(face)
    return fresh


def _is_transform(feature) -> bool:
    return is_type(feature, "PartDesign::Transformed")


def _placed(tool, feature):
    # AddSubShape is stored in the feature's own frame.
    copy = tool.copy()
    copy.Placement = feature.Placement.multiply(copy.Placement)
    return copy


def of_feature(feature, everything: list[Entity]) -> list[Entity]:
    """The model faces (from ``everything``) that came from ``feature``."""
    if is_type(feature, "PartDesign::Body"):
        return [e for e in everything if e.obj is feature]
    owner = body_of(feature)
    own = [e for e in everything if e.obj is feature]
    if own:
        return own
    made = feature_faces(feature)
    pool = [e for e in everything if owner is None or e.obj is owner or _descends(e.obj, feature)]
    out = []
    for entity in pool:
        point = interior_point(entity.shape)
        if any(_same_surface(entity.shape, face, point) for face in made):
            out.append(entity)
    return out


def _descends(obj, feature) -> bool:
    return feature in obj.OutListRecursive


def edges_of_faces(chosen: list[Entity], all_edges: list[Entity]) -> list[Entity]:
    by_object: dict[str, list[Entity]] = {}
    for edge in all_edges:
        by_object.setdefault(edge.obj.Name, []).append(edge)
    found: dict[int, Entity] = {}
    for face in chosen:
        for edge in face.shape.Edges:
            for candidate in by_object.get(face.obj.Name, ()):
                if candidate.index not in found and candidate.shape.isSame(edge):
                    found[candidate.index] = candidate
                    break
    return [found[i] for i in sorted(found)]
