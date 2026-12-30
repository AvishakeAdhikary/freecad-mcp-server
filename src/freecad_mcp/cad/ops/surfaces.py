"""Surfaces: creating surface bodies, editing them, and thickening them into solids.

Faces, edges and bodies are numbers in the ``any_faces`` / ``any_edges`` / ``bodies``
numbering (solids first, then surface bodies). Wherever FreeCAD has a feature for the job
it is used, so the result follows its inputs. The rest (ruled, radiate, flatten, extend,
untrim, knit, face editing) is computed once and reported with ``linked: false``.
"""

from __future__ import annotations

import math
import os

from ...util.result import ToolError, one_of, require_positive
from .. import selection
from ..session import (
    app,
    body_of,
    find_object,
    hide,
    is_type,
    mark_helper,
    recompute,
    require_object,
    set_enum,
    vector,
)
from . import sketches
from .refgeom import _from_object

SURFACE_TYPES = (
    "extrude", "revolve", "sweep", "loft", "boundary", "fill", "planar", "offset", "ruled", "radiate", "mid",
    "flatten", "freeform", "parting", "from_mesh",
)  # fmt: skip
EDIT_TYPES = ("trim", "untrim", "extend", "knit", "delete_face", "replace_face", "delete_hole", "cut")
END_CONDITIONS = ("blind", "mid_plane", "up_to_surface", "up_to_vertex")
RULED_KINDS = ("tangent", "normal", "tapered_to_vector", "perpendicular_to_vector", "sweep")
EXTEND_ENDS = ("distance", "up_to_point", "up_to_surface")
EXTEND_KINDS = ("same_surface", "linear")
TRIM_KINDS = ("standard", "mutual")
THICKEN_SIDES = ("side1", "side2", "both")
CURVATURE_KINDS = ("contact", "tangent", "curvature")

_SAME = 1e-6


def _fail(message: str, hint: str = "") -> ToolError:
    return ToolError("SURFACE_FAILED", message, hint=hint)


def _missing(what: str, name: str) -> ToolError:
    return ToolError("MISSING_PARAMETER", f"{what} needs {name}.")


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def _curve_link(doc, name: str) -> tuple:
    """``(object, [edges])`` of a sketch or curve used as a profile, path or guide."""
    found = require_object(doc, name, "sketch or curve")
    shape = getattr(found, "Shape", None)
    if shape is None or not shape.Edges:
        raise ToolError("INVALID_PARAMETER", f"'{name}' has no curves.")
    hide(found)
    return found, [f"Edge{i}" for i in range(1, len(shape.Edges) + 1)]


def _wire(doc, name: str):
    import Part

    found, _ = _curve_link(doc, name)
    chains = Part.sortEdges(found.Shape.Edges)
    if len(chains) != 1:
        raise ToolError(
            "CURVES_NOT_CONNECTED", f"'{name}' holds {len(chains)} separate curves; it needs one."
        )
    return Part.Wire(chains[0])


def _entities(doc, indices, noun: str) -> list:
    pool = {"face": selection.faces, "edge": selection.edges}[noun](doc, True)
    return [selection.by_index(pool, i, noun) for i in indices or ()]


def _bodies(doc, indices) -> list:
    """The distinct objects behind body numbers, in order."""
    pool = selection.bodies(doc)
    chosen = {}
    for i in indices or ():
        entity = selection.by_index(pool, i, "body")
        chosen.setdefault(entity.obj.Name, entity.obj)
    return list(chosen.values())


def _links(entities: list) -> list:
    grouped: dict = {}
    for entity in entities:
        target, sub = entity.reference
        grouped.setdefault(target.Name, (target, []))[1].append(sub)
    return [(target, tuple(subs)) for target, subs in grouped.values()]


def _binder(doc, entities: list, label: str, *, face: bool = False):
    """A linked copy of the chosen faces or edges."""
    binder = doc.addObject("PartDesign::SubShapeBinder", label)
    binder.Support = _links(entities)
    binder.MakeFace = face
    mark_helper(binder)
    recompute(doc, binder, what="The copy of those faces")
    return binder


def static(doc, label: str, shape, sources=()):
    """A computed result that replaces ``sources`` in the model."""
    if shape is None or shape.isNull() or not shape.Faces:
        raise _fail("The operation produced no surface.")
    result = doc.addObject("Part::Feature", label)
    result.Shape = shape
    if sources:
        result.addProperty("App::PropertyLinkList", "MadeFrom", "Surface", "What this was computed from")
        result.MadeFrom = list(sources)
        for source in sources:
            hide(source)
    return result


def _shell(faces: list, tolerance: float = 1e-5):
    """Faces sewn along their shared edges; a compound of shells when they do not touch."""
    import Part

    if len(faces) == 1:
        return faces[0]
    sewn = Part.makeCompound(faces)
    sewn.sewShape(tolerance)
    return sewn


def _face_beside(edge_entity, faces: list):
    """The face of the same object that ``edge_entity`` borders."""
    for entity in faces:
        if entity.obj is edge_entity.obj and any(e.isSame(edge_entity.shape) for e in entity.shape.Edges):
            return entity
    raise ToolError("INVALID_PARAMETER", f"Edge {edge_entity.index} borders no face.")


# ---------------------------------------------------------------------------
# creating
# ---------------------------------------------------------------------------


def _extrude(doc, o):
    sketch = require_object(doc, o["sketch"], "sketch")
    if o["end"] in ("up_to_surface", "up_to_vertex"):
        raise ToolError(
            "UNSUPPORTED_CAPABILITY", f"end {o['end']!r} is not available for surfaces.", hint="Use depth."
        )
    if not o["depth"]:
        raise _missing("An extrude surface", "depth")
    result = doc.addObject("Part::Extrusion", "Surface_Extrude")
    result.Base, result.DirMode, result.Solid = sketch, "Normal", False
    result.LengthFwd = o["depth"]
    result.Symmetric = o["end"] == "mid_plane"
    if o["both_directions"]:
        result.LengthRev = o["depth"]
    result.Reversed = bool(o["reverse"])
    hide(sketch)
    return result, {}


def _revolve(doc, o):
    import Part

    sketch = require_object(doc, o["sketch"], "sketch")
    if o["axis"]:
        point, along = _from_object(require_object(doc, o["axis"], "axis")).line()
    else:
        lines = [
            g for i, g in enumerate(getattr(sketch, "Geometry", ()))
            if sketch.getConstruction(i) and isinstance(g, Part.LineSegment)
        ]  # fmt: skip
        if len(lines) != 1:
            raise _missing("A revolved surface", "axis, or one centerline in the sketch")
        frame = sketch.getGlobalPlacement()
        point, end = frame.multVec(lines[0].StartPoint), frame.multVec(lines[0].EndPoint)
        along = (end - point).normalize()
    result = doc.addObject("Part::Revolution", "Surface_Revolve")
    result.Source, result.Base, result.Axis, result.Solid = sketch, point, along, False
    result.Angle = float(o["angle"] or 360) * (-1 if o["reverse"] else 1)
    hide(sketch)
    return result, {}


def _sweep(doc, o):
    if not o["profiles"] or not o["path"]:
        raise _missing("A swept surface", "one profile and path")
    if o["guides"]:
        return _guided_sweep(doc, o)
    profile, _ = _curve_link(doc, o["profiles"][0])
    result = doc.addObject("Part::Sweep", "Surface_Sweep")
    result.Sections, result.Spine, result.Solid = [profile], _curve_link(doc, o["path"]), False
    set_enum(result, "Transition", "Right corner")
    return result, {}


def _guided_sweep(doc, o):
    from Part import BRepOffsetAPI

    if len(o["guides"]) > 1:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY", "A swept surface takes one guide curve.", hint="Use a loft."
        )
    pipe = BRepOffsetAPI.MakePipeShell(_wire(doc, o["path"]))
    pipe.setAuxiliarySpine(_wire(doc, o["guides"][0]), True, 0)
    pipe.add(_wire(doc, o["profiles"][0]))
    if not pipe.isReady():
        raise _fail("The profile does not meet the path and guide.")
    pipe.build()
    return static(doc, "Surface_Sweep", pipe.shape()), {"linked": False}


def _loft(doc, o):
    if len(o["profiles"] or ()) < 2:
        raise _missing("A lofted surface", "two or more profiles")
    if o["guides"]:
        return _net(doc, o, "Surface_Loft")
    result = doc.addObject("Part::Loft", "Surface_Loft")
    result.Sections = [_curve_link(doc, name)[0] for name in o["profiles"]]
    result.Solid = False
    return result, {}


def _boundary(doc, o):
    if len(o["profiles"] or ()) < 2:
        raise _missing("A boundary surface", "two or more profiles")
    return _net(doc, o, "Surface_Boundary") if o["guides"] else _loft(doc, o)


def _net(doc, o, label: str):
    """A surface through curves in two directions.

    One guide carries the profiles along it, four curves are the four sides, more are filled.
    """
    links = [_curve_link(doc, n) for n in [*o["profiles"], *o["guides"]]]
    if len(o["guides"]) == 1:
        result = doc.addObject("Part::Sweep", label)
        result.Sections = [obj for obj, _ in links[:-1]]
        result.Spine = (links[-1][0], list(links[-1][1]))
        result.Solid, result.Frenet = False, False
        return result, {}
    if len(o["profiles"]) == 2 and len(o["guides"]) == 2 and all(len(edges) == 1 for _, edges in links):
        result = doc.addObject("Surface::GeomFillSurface", label)
        order = [links[0], links[2], links[1], links[3]]
        result.BoundaryList = [(obj, tuple(edges)) for obj, edges in order]
        doc.recompute()
        if result.isValid() and result.Shape.Faces:
            return result, {}
        doc.removeObject(result.Name)
    result = doc.addObject("Surface::Filling", label)
    count = len(o["profiles"])
    rim = [links[0], links[count], links[count - 1], links[-1]]  # each side meets the next
    unique = {obj.Name: (obj, tuple(edges)) for obj, edges in rim}
    result.BoundaryEdges = list(unique.values())
    inner = [(obj, tuple(edges)) for obj, edges in links if obj.Name not in unique]
    if inner:
        result.UnboundEdges = inner
    return result, {}


def _segment_links(doc, groups) -> list:
    out = []
    for group in groups or ():
        sketch = require_object(doc, group["sketch"], "sketch")
        out.append((sketch, tuple(f"Edge{n}" for n in group["segments"])))
        hide(sketch)
    return out


def _loop_order(entities: list) -> list:
    """Edges in the order they follow each other; a fill boundary must be consecutive."""
    import Part

    if len(entities) < 3:
        return entities
    ordered = [edge for chain in Part.sortEdges([e.shape for e in entities]) for edge in chain]
    rest, out = list(entities), []
    for edge in ordered:
        middle = edge.valueAt(sum(edge.ParameterRange) / 2)
        found = min(
            rest, key=lambda e: e.shape.valueAt(sum(e.shape.ParameterRange) / 2).distanceToPoint(middle)
        )
        out.append(found)
        rest.remove(found)
    return out


def _fill(doc, o):
    chosen = _loop_order(_entities(doc, o["edges"], "edge"))
    sketched = _segment_links(doc, o["segments"])
    if not chosen and not sketched:
        raise _missing("A fill surface", "edges and/or segments")
    order = CURVATURE_KINDS.index(one_of(o["curvature"] or "contact", "curvature", set(CURVATURE_KINDS)))
    result = doc.addObject("Surface::Filling", "Surface_Fill")
    edges = [e.reference for e in chosen] + [(target, sub) for target, subs in sketched for sub in subs]
    result.BoundaryEdges = [(target, (sub,)) for target, sub in edges]
    if order and chosen:
        # Tangency needs the neighbouring face of each edge, in the same order as the edges.
        around = _entities(doc, range(1, len(selection.faces(doc, True)) + 1), "face")
        beside = {e.reference: _face_beside(e, around).sub for e in chosen}
        result.BoundaryFaces = [beside.get(edge, "") for edge in edges]
        result.BoundaryOrder = [order if edge in beside else 0 for edge in edges]
    if o["merge"]:
        recompute(doc, result, what="The fill surface", hint="The boundary must be one closed loop.")
        owners = {e.obj.Name: e.obj for e in chosen}
        if len(owners) == 1 and not next(iter(owners.values())).Shape.Solids:
            owner = next(iter(owners.values()))
            return static(doc, "Surface_Fill_Merged", _shell([*owner.Shape.Faces, *result.Shape.Faces]),
                          [owner, result]), {"linked": False}  # fmt: skip
    return result, {}


def _planar(doc, o):
    if o["sketch"]:
        sketch = require_object(doc, o["sketch"], "sketch")
        result = doc.addObject("Part::Face", "Surface_Planar")
        result.Sources = [sketch]
        result.FaceMakerClass = "Part::FaceMakerBullseye"
        hide(sketch)
        return result, {}
    from Part import OCCError, Wire, makeFace, sortEdges

    chosen = _entities(doc, o["edges"], "edge")
    if not chosen:
        raise _missing("A planar surface", "sketch or edges")
    try:
        wires = [Wire(chain) for chain in sortEdges([e.shape for e in chosen])]
        return static(doc, "Surface_Planar", makeFace(wires, "Part::FaceMakerBullseye")), {"linked": False}
    except (OCCError, ValueError) as exc:
        raise _fail("Those edges do not close a flat loop.", "Pick every edge of one flat boundary.") from exc


def _offset(doc, o):
    chosen = _entities(doc, o["faces"], "face")
    if not chosen:
        raise _missing("An offset surface", "faces")
    distance = (o["distance"] or 0.0) * (-1 if o["reverse"] else 1)
    if not distance:
        return static(doc, "Surface_Copy", _shell([e.shape.copy() for e in chosen])), {"linked": False}
    result = doc.addObject("Part::Offset", "Surface_Offset")
    result.Source, result.Value = _binder(doc, chosen, "Offset_Faces"), distance
    result.Join = "Intersection"
    return result, {}


def _direction_plane(doc, o, what: str):
    if not o["plane"]:
        raise _missing(what, "plane")
    placement, _ = sketches.plane_placement(doc, o["plane"])
    return placement.Rotation.multVec(app().Vector(0, 0, 1))


def _strip(edge, direction, distance: float):
    """The ruled face from ``edge`` out along ``direction(parameter)`` by ``distance``."""
    import Part

    from .sketch3d import spline_through

    first, last = edge.ParameterRange
    straight = edge.Curve.TypeId in ("Part::GeomLine", "Part::GeomLineSegment")
    count = 2 if straight else max(16, int(abs(edge.Length) / max(distance, 1e-3)) * 2 + 1)
    count = min(count, 96)
    params = [first + (last - first) * i / (count - 1) for i in range(count)]
    points = [edge.valueAt(p) + direction(p) * distance for p in params]
    if straight:
        other = Part.makeLine(*points)
    elif edge.isClosed():
        other = spline_through(points, True)
    else:
        other = spline_through(points)
    strip = Part.makeRuledSurface(edge, other)
    return strip if strip.ShapeType == "Face" else strip.Faces[0]


def _outward(edge, face, parameter: float):
    """Unit vector in the face's tangent plane, across the edge, pointing off the face."""
    point = edge.valueAt(parameter)
    u, v = face.Surface.parameter(point)
    normal = face.normalAt(u, v)
    across = normal.cross(edge.tangentAt(parameter)).normalize()
    probe = point + across * 1e-3
    import Part

    if face.distToShape(Part.Vertex(probe))[0] < 5e-4:
        across = across * -1
    return across, normal


def _ruled(doc, o):
    kind = one_of(o["ruled_kind"] or "normal", "ruled_kind", set(RULED_KINDS))
    distance = require_positive(o["distance"], "distance")
    chosen = _entities(doc, o["edges"], "edge")
    around = _entities(doc, range(1, len(selection.faces(doc, True)) + 1), "face")
    flip = -1 if o["reverse"] else 1
    angle = math.radians(float(o["angle"] or 0))
    axis = _direction_plane(doc, o, f"A {kind} ruled surface") if kind.endswith("to_vector") else None

    def field_for(entity):
        edge, face = entity.shape, _face_beside(entity, around).shape
        middle = sum(edge.ParameterRange) / 2
        side = 1 if _outward(edge, face, middle)[0].dot(_across(edge, face, middle)) > 0 else -1

        def direction(p):
            across, normal = _across(edge, face, p) * side, _normal(edge, face, p)
            if kind == "tangent":
                return across * flip
            if kind == "normal":
                return normal * flip
            if kind == "sweep":
                return (across * math.cos(angle) + normal * math.sin(angle)) * flip
            level = edge.tangentAt(p).cross(axis).normalize()
            if kind == "perpendicular_to_vector":
                return level * flip
            return (axis * math.cos(angle) + level * math.sin(angle)) * flip

        return direction

    faces = [_strip(e.shape, field_for(e), distance) for e in chosen]
    return static(doc, "Surface_Ruled", _shell(faces)), {"kind": kind, "linked": False}


def _normal(edge, face, parameter: float):
    u, v = face.Surface.parameter(edge.valueAt(parameter))
    return face.normalAt(u, v)


def _across(edge, face, parameter: float):
    return _normal(edge, face, parameter).cross(edge.tangentAt(parameter)).normalize()


def _radiate(doc, o):
    distance = require_positive(o["distance"], "distance")
    axis = _direction_plane(doc, o, "A radiate surface")
    chosen = _entities(doc, o["edges"], "edge")
    centre = _centre([e.shape for e in chosen])
    faces = []
    for entity in chosen:
        edge = entity.shape
        middle = sum(edge.ParameterRange) / 2
        level = edge.tangentAt(middle).cross(axis)
        if level.Length < _SAME:
            raise ToolError("INVALID_PARAMETER", f"Edge {entity.index} is perpendicular to the plane.")
        side = 1 if level.dot(edge.valueAt(middle) - centre) >= 0 else -1
        side *= -1 if o["reverse"] else 1
        faces.append(
            _strip(edge, lambda p, e=edge, s=side: e.tangentAt(p).cross(axis).normalize() * s, distance)
        )
    return static(doc, "Surface_Radiate", _shell(faces)), {"linked": False}


def _centre(shapes: list):
    total = app().Vector()
    for shape in shapes:
        total = total + shape.BoundBox.Center
    return total * (1.0 / len(shapes))


def _mid(doc, o):
    """One offset sheet halfway to the opposite wall, per pair of opposed faces."""
    import Part

    chosen = _entities(doc, o["faces"], "face")
    if not chosen:
        raise _missing("A mid surface", "faces")
    made, used, walls = [], set(), []
    for entity in chosen:
        if entity.index in used:
            continue
        point = selection.interior_point(entity.shape)
        inward = selection.normal_at(entity.shape, point) * -1
        reach = entity.obj.Shape.BoundBox.DiagonalLength + 1
        ray = Part.makeLine(point, point + inward * reach).common(entity.obj.Shape)
        ends = [max((v.Point - point).dot(inward) for v in e.Vertexes) for e in ray.Edges]
        if not ends:
            raise _fail(
                f"Face {entity.index} has no wall behind it.", "Mid surfaces need the faces of a solid."
            )
        wall = min(ends)
        opposite = Part.Vertex(point + inward * wall)
        used |= {entity.index, *(e.index for e in chosen if e.shape.distToShape(opposite)[0] < 1e-5)}
        sheet = doc.addObject("Part::Offset", "Mid_Surface")
        sheet.Source, sheet.Value = _binder(doc, [entity], "Mid_Faces"), -wall / 2
        made.append(sheet)
        walls.append(round(wall, 6))
    if len(made) == 1:
        return made[0], {"wall_mm": walls}
    joined = doc.addObject("Part::Compound", "Mid_Surfaces")
    joined.Links = made
    for sheet in made:
        hide(sheet)
    return joined, {"wall_mm": walls}


def _flatten(doc, o):
    chosen = _entities(doc, o["faces"], "face")
    if not chosen:
        raise _missing("A flattened surface", "faces")
    if len(chosen) > 1:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY", "One face is flattened at a time.", hint="Use one op per face."
        )
    face = chosen[0].shape
    flat, exact = _unroll(face)
    result = static(doc, "Surface_Flat", flat)
    return result, {
        "linked": False,
        "exact": exact,
        "area_mm2": round(flat.Area, 6),
        "source_area_mm2": round(face.Area, 6),
    }


def _unroll(face):
    """The face laid flat on the XY plane, and whether that is exact."""
    import Part

    fc = app()
    kind = face.Surface.TypeId
    if kind == "Part::GeomPlane":
        flat = face.copy()
        frame = sketches.frame_for(selection.normal_at(face, face.CenterOfMass), face.CenterOfMass)
        flat.transformShape(frame.inverse().toMatrix(), True)
        return flat, True
    if kind not in ("Part::GeomCylinder", "Part::GeomCone"):
        return _unwrap(face), False
    surface = face.Surface

    def lay(point):
        u, v = surface.parameter(point)
        while u < face.ParameterRange[0] - 1e-9:
            u += 2 * math.pi
        while u > face.ParameterRange[1] + 1e-9:
            u -= 2 * math.pi
        if kind == "Part::GeomCylinder":
            return fc.Vector(u * surface.Radius, v, 0)
        slope = math.sin(surface.SemiAngle)
        radius = surface.Radius / slope + v
        return fc.Vector(radius * math.cos(u * slope), radius * math.sin(u * slope), 0)

    wires = []
    for wire in face.Wires:
        edges, seams = [], 0
        for edge in wire.OrderedEdges:
            first, last = edge.ParameterRange
            points = [edge.valueAt(first + (last - first) * i / 24) for i in range(25)]
            on_seam = edge.isSeam(face)
            laid = [lay(p) for p in points]
            if on_seam:
                shift = seams * 2 * math.pi
                seams += 1
                laid = [_at_seam(surface, kind, p, face.ParameterRange[0] + shift) for p in points]
            elif edge.isClosed():
                laid = _open_loop(surface, kind, points, face.ParameterRange)
            straight = all(
                abs((p - laid[0]).cross(laid[-1] - laid[0]).z) < 1e-7 * max(1.0, (laid[-1] - laid[0]).Length)
                for p in laid
            )
            if straight:
                edges.append(Part.makeLine(laid[0], laid[-1]))
            else:
                curve = Part.BSplineCurve()
                curve.interpolate(Points=laid)
                edges.append(curve.toShape())
        wires.append(Part.Wire(Part.sortEdges(edges, 1e-4)[0]))
    return Part.makeFace(wires, "Part::FaceMakerBullseye"), True


def _at_seam(surface, kind: str, point, u: float):
    fc = app()
    v = surface.parameter(point)[1]
    if kind == "Part::GeomCylinder":
        return fc.Vector(u * surface.Radius, v, 0)
    slope = math.sin(surface.SemiAngle)
    radius = surface.Radius / slope + v
    return fc.Vector(radius * math.cos(u * slope), radius * math.sin(u * slope), 0)


def _open_loop(surface, kind: str, points: list, bounds) -> list:
    """A curve once around the axis, from the seam to the seam."""
    ordered, previous = [], None
    for point in points:
        u = surface.parameter(point)[0]
        if previous is not None:
            while u - previous > math.pi:
                u -= 2 * math.pi
            while u - previous < -math.pi:
                u += 2 * math.pi
        previous = u
        ordered.append(u)
    low = min(ordered)
    return [_at_seam(surface, kind, p, u - low + bounds[0]) for p, u in zip(points, ordered)]


def _unwrap(face):
    """Doubly curved faces: FreeCAD's least-distortion unwrapping of a mesh of the face."""
    import Part

    try:
        import flatmesh
        import numpy
    except ImportError:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY", "This FreeCAD can only flatten planar, cylindrical and conical faces."
        ) from None
    nodes, triangles = face.tessellate(max(0.05, face.BoundBox.DiagonalLength / 400))
    unwrapper = flatmesh.FaceUnwrapper(numpy.array([[p.x, p.y, p.z] for p in nodes]), numpy.array(triangles))
    unwrapper.findFlatNodes(5, 0.95)
    loops = unwrapper.getFlatBoundaryNodes()
    wires = [Part.makePolygon([app().Vector(*node) for node in loop]) for loop in loops]
    return Part.makeFace(wires, "Part::FaceMakerBullseye")


def _freeform(doc, o):
    raise ToolError(
        "UNSUPPORTED_CAPABILITY",
        "FreeCAD has no push-and-pull freeform surface tool.",
        hint="Shape it with a fill surface through curves, or a loft or boundary with guides.",
    )


def _parting(doc, o):
    """A flat sheet on the parting plane, with the part's outline cut out."""
    normal = _direction_plane(doc, o, "A parting surface")
    placement, _ = sketches.plane_placement(doc, o["plane"])
    owners = _bodies(doc, o["bodies"]) or [e.obj for e in _entities(doc, o["faces"], "face")[:1]]
    owners = owners or selection.results(doc, sheets=False)[-1:]
    if not owners:
        raise ToolError("NO_SOLID_BODY", "There is no part to make a parting surface for.")
    box = owners[0].Shape.BoundBox
    size = box.DiagonalLength * 2
    sheet = doc.addObject("Part::Plane", "Parting_Plane")
    sheet.Length = sheet.Width = size
    centre = box.Center - normal * (box.Center - placement.Base).dot(normal)
    frame = sketches.frame_for(normal, centre)
    sheet.Placement = (
        app()
        .Placement(centre, frame.Rotation)
        .multiply(app().Placement(vector((-size / 2, -size / 2, 0)), app().Rotation()))
    )
    result = doc.addObject("Part::Feature", "Parting_Surface")
    doc.recompute()
    shape = sheet.Shape.cut(owners[0].Shape)
    outside = [f for f in shape.Faces if f.BoundBox.DiagonalLength > size]
    if not outside or len(outside[0].Wires) < 2:
        raise _fail("The parting plane does not cross the part.", "Move the plane into the part.")
    result.Shape = outside[0]
    doc.removeObject(sheet.Name)
    return result, {"linked": False}


def _from_mesh(doc, o):
    import Mesh
    import Part

    path = str(o["file_path"] or "")
    if not os.path.isfile(path):
        raise ToolError("FILE_NOT_FOUND", f"No mesh file at '{path}'.")
    mesh = Mesh.Mesh(path)
    if mesh.CountFacets == 0:
        raise _fail("The mesh file holds no triangles.")
    shape = Part.Shape()
    shape.makeShapeFromMesh(mesh.Topology, 0.05)
    shape = shape.removeSplitter()
    result = static(doc, os.path.splitext(os.path.basename(path))[0], shape)
    return result, {"triangles": mesh.CountFacets, "closed": mesh.isSolid(), "linked": False}


_CREATE = {
    "extrude": _extrude,
    "revolve": _revolve,
    "sweep": _sweep,
    "loft": _loft,
    "boundary": _boundary,
    "fill": _fill,
    "planar": _planar,
    "offset": _offset,
    "ruled": _ruled,
    "radiate": _radiate,
    "mid": _mid,
    "flatten": _flatten,
    "freeform": _freeform,
    "parting": _parting,
    "from_mesh": _from_mesh,
}


def _finish(doc, feature, kind: str, details: dict, hint: str = "") -> dict:
    recompute(doc, feature, what=f"The {kind} surface", hint=hint)
    if not feature.Shape.Faces:
        raise _fail(f"The {kind} produced no surface.", hint)
    return {
        "feature": feature.Label,
        "type": kind,
        **details,
        "area_mm2": details.get("area_mm2", round(feature.Shape.Area, 6)),
        "body": selection.body_summary(doc),
    }


def create_surface(
    session,
    surface_type: str,
    *,
    sketch=None,
    profiles=None,
    path=None,
    guides=None,
    axis=None,
    angle=None,
    depth=None,
    end=None,
    both_directions=None,
    reverse=None,
    faces=None,
    edges=None,
    segments=None,
    bodies=None,
    distance=None,
    plane=None,
    ruled_kind=None,
    curvature=None,
    merge=None,
    file_path=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    kind = one_of(surface_type, "surface_type", set(SURFACE_TYPES))
    sketches.exit_sketch(session)
    doc.recompute()
    if kind in ("extrude", "revolve") and not sketch:
        raise _missing(f"A {kind} surface", "sketch")
    options = {
        "sketch": sketch, "profiles": profiles, "path": path, "guides": guides, "axis": axis, "angle": angle,
        "depth": converter.to_mm(depth, unit) if depth is not None else None,
        "end": end, "both_directions": both_directions, "reverse": reverse, "faces": faces, "edges": edges,
        "segments": segments, "bodies": bodies,
        "distance": converter.to_mm(distance, unit) if distance is not None else None,
        "plane": plane, "ruled_kind": ruled_kind, "curvature": curvature, "merge": merge, "file_path": file_path,
    }  # fmt: skip
    feature, details = _CREATE[kind](doc, options)
    return _finish(doc, feature, kind, details)


# ---------------------------------------------------------------------------
# editing
# ---------------------------------------------------------------------------


def _tool_object(doc, o, reach_of, what: str):
    """A sheet to cut with: a surface, a plane made finite, or a sketch extruded both ways."""
    if o["tool_bodies"]:
        return _bodies(doc, o["tool_bodies"])[0]
    if not o["tool"]:
        raise _missing(what, "tool or tool_bodies")
    size = reach_of.Shape.BoundBox.DiagonalLength * 3 + 10
    found = find_object(doc, o["tool"])
    if found is not None and is_type(found, "Sketcher::SketchObject"):
        sheet = doc.addObject("Part::Extrusion", "Cutting_Sheet")
        sheet.Base, sheet.DirMode, sheet.Solid, sheet.LengthFwd = found, "Normal", False, size
        sheet.Symmetric = True
        sheet.LengthFwd = 2 * size
        hide(found)
        mark_helper(sheet)
        return sheet
    if found is not None and not sketches._is_datum(found):
        owner = body_of(found) or found
        if getattr(owner, "Shape", None) is None or not owner.Shape.Faces:
            raise ToolError("INVALID_PARAMETER", f"'{o['tool']}' is not a surface, plane or sketch.")
        return owner
    placement, _ = sketches.plane_placement(doc, o["tool"])
    normal = placement.Rotation.multVec(app().Vector(0, 0, 1))
    centre = reach_of.Shape.BoundBox.Center
    centre = centre - normal * (centre - placement.Base).dot(normal)
    sheet = doc.addObject("Part::Plane", "Cutting_Plane")
    sheet.Length = sheet.Width = size
    sheet.Placement = (
        app()
        .Placement(centre, sketches.frame_for(normal).Rotation)
        .multiply(app().Placement(vector((-size / 2, -size / 2, 0)), app().Rotation()))
    )
    mark_helper(sheet)
    return sheet


def _slice(doc, target, tools: list, keep, label: str):
    """``target`` cut into pieces by ``tools``, keeping the ones ``keep(pieces)`` returns."""
    import BOPTools.SplitFeatures as split_features
    from CompoundTools import CompoundFilter

    pieces = split_features.makeSlice(name="Slices")
    pieces.Base, pieces.Tools, pieces.Mode = target, tools, "Standard"
    doc.recompute()
    children = pieces.Shape.childShapes() if not pieces.Shape.isNull() else []
    if len(children) < 2:
        raise ToolError(
            "NULL_FEATURE", "The tool does not cut all the way through.", hint="Use a larger tool."
        )
    chosen = keep(children)
    numbers = [i for i, piece in enumerate(children) if any(piece is c for c in chosen)]
    if not numbers or len(numbers) == len(children):
        raise ToolError(
            "NULL_FEATURE",
            f"Of {len(children)} pieces of '{target.Label}', {len(numbers)} would be kept.",
            hint="Say which side stays, e.g. keep_faces: {near: [x, y, z]} with a point beside that piece "
            "and nearer to it than to the others.",
        )
    result = CompoundFilter.makeCompoundFilter(label)
    result.Base, result.FilterType = pieces, "specific items"
    result.items = ";".join(map(str, numbers))
    hide(target), hide(pieces)
    for tool in tools:
        hide(tool)
    return result


def _trim(doc, o):
    import Part

    if not o["keep_faces"]:
        raise _missing("A trim", "keep_faces")
    kept = _entities(doc, o["keep_faces"], "face")
    points = [Part.Vertex(selection.interior_point(e.shape)) for e in kept]
    # Before the trim a surface is one face, so the point the caller gave says which side stays.
    beside = Part.Vertex(app().Vector(*o["keep_near"])) if o["keep_near"] else None

    def keep(pieces) -> list:
        if beside is None:
            return [p for p in pieces if any(p.distToShape(point)[0] < 1e-5 for point in points)]
        gaps = [p.distToShape(beside)[0] for p in pieces]
        return [p for p, gap in zip(pieces, gaps) if gap - min(gaps) < 1e-5]

    if o["trim_kind"] == "mutual":
        owners = _bodies(doc, o["bodies"])
        if len(owners) < 2:
            raise _missing("A mutual trim", "two or more bodies")
        parts = [_slice(doc, a, [b for b in owners if b is not a], keep, "Trimmed") for a in owners]
        joined = doc.addObject("Part::Compound", "Surface_Trim")
        joined.Links = parts
        for part in parts:
            hide(part)
        return joined, {}
    owner = kept[0].obj
    if owner.Shape.Solids:
        raise ToolError(
            "INVALID_PARAMETER", "Trim works on surface bodies.", hint="Use surface_edit cut for a solid."
        )
    return _slice(doc, owner, [_tool_object(doc, o, owner, "A standard trim")], keep, "Surface_Trim"), {}


def _natural(face, extend: tuple = (0, 0, 0, 0)):
    """The face's underlying surface over its full parameter range, widened by lengths in mm."""
    surface = face.Surface
    u0, u1, v0, v1 = face.ParameterRange
    middle = (u0 + u1) / 2, (v0 + v1) / 2
    du, dv = surface.getDN(*middle, 1, 0).Length, surface.getDN(*middle, 0, 1).Length
    low_u, high_u = u0 - extend[0] / du, u1 + extend[1] / du
    if surface.isUPeriodic() and high_u - low_u > surface.UPeriod():
        low_u, high_u = u0, u0 + surface.UPeriod()
    return surface.toShape(low_u, high_u, v0 - extend[2] / dv, v1 + extend[3] / dv)


def _replace_in_owner(doc, entity, new_faces: list, label: str):
    owner = entity.obj
    others = [f for f in owner.Shape.Faces if not f.isSame(entity.shape)]
    return static(doc, label, _shell([*others, *new_faces]), [owner])


def _only(doc, o, what: str):
    """The one face an untrim or extend works on, from faces or from an edge of it."""
    if o["faces"]:
        return _entities(doc, o["faces"], "face")[0]
    edges = _entities(doc, o["edges"], "edge")
    if not edges:
        raise _missing(what, "faces or edges")
    return _face_beside(edges[0], _entities(doc, range(1, len(selection.faces(doc, True)) + 1), "face"))


def _sheet_only(entity) -> None:
    if entity.obj.Shape.Solids:
        raise ToolError("INVALID_PARAMETER", "That face belongs to a solid; this edits surface bodies.")


def _untrim(doc, o):
    entity = _only(doc, o, "An untrim")
    _sheet_only(entity)
    grow = o["distance"] or 0.0
    if entity.shape.Surface.TypeId.startswith("Part::GeomBSpline") and grow:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "A spline surface can be untrimmed but not grown.",
            hint="Drop distance.",
        )
    full = _natural(entity.shape, (grow,) * 4)
    return _replace_in_owner(doc, entity, [full], "Surface_Untrim"), {"linked": False}


def _extend(doc, o):
    if o["extend_end"] not in (None, "distance"):
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"extend_end {o['extend_end']!r} is not available.",
            hint="Use distance.",
        )
    distance = require_positive(o["distance"], "distance")
    entity = _only(doc, o, "An extend")
    _sheet_only(entity)
    face = entity.shape
    chosen = [e.shape for e in _entities(doc, o["edges"], "edge")] or face.OuterWire.Edges
    if o["extend_kind"] != "linear":
        sides = [_side_of(edge, face) for edge in chosen]
        if None not in sides and _is_rectangle(face):
            grow = [distance if side in sides else 0.0 for side in range(4)]
            return _replace_in_owner(doc, entity, [_natural(face, tuple(grow))], "Surface_Extend"), {
                "kind": "same_surface", "linked": False,
            }  # fmt: skip
    strips = []
    for edge in chosen:
        middle = sum(edge.ParameterRange) / 2
        side = 1 if _outward(edge, face, middle)[0].dot(_across(edge, face, middle)) > 0 else -1
        strips.append(_strip(edge, lambda p, e=edge, s=side: _across(e, face, p) * s, distance))
    result = _replace_in_owner(doc, entity, [face, *strips], "Surface_Extend")
    return result, {"kind": "linear", "linked": False}


def _side_of(edge, face) -> int | None:
    """Which parameter border (u low, u high, v low, v high) an edge runs along."""
    if face.Surface.TypeId.startswith("Part::GeomBSpline"):
        return None
    first, last = edge.ParameterRange
    points = [face.Surface.parameter(edge.valueAt(first + (last - first) * t)) for t in (0.1, 0.5, 0.9)]
    u0, u1, v0, v1 = face.ParameterRange
    for side, (axis, bound) in enumerate(((0, u0), (0, u1), (1, v0), (1, v1))):
        if all(abs(p[axis] - bound) < 1e-6 for p in points):
            return side
    return None


def _is_rectangle(face) -> bool:
    return abs(_natural(face).Area - face.Area) <= 1e-6 * max(1.0, face.Area)


def _knit(doc, o):
    import Part

    owners = _bodies(doc, o["bodies"])
    if len(owners) < 2:
        raise _missing("A knit", "two or more bodies")
    gap = o["gap"] or 1e-4
    shape = Part.makeCompound([f for owner in owners for f in owner.Shape.Faces])
    shape.sewShape(max(gap, 1e-6))
    shells = shape.Shells
    if len(shells) != 1:
        raise _fail(
            f"The surfaces join into {len(shells)} pieces, not one.",
            "Their edges must meet; raise gap to close small openings.",
        )
    shell = shells[0]
    closed = shell.isClosed()
    solid = closed and o["try_solid"] is not False and bool(o["try_solid"])
    result = static(doc, "Surface_Knit", _solid_of(shell) if solid else shell, owners)
    return result, {"closed": closed, "solid": solid, "linked": False}


def _solid_of(shell):
    import Part

    solid = Part.Solid(shell)
    if solid.Volume < 0:
        solid.reverse()
    return solid


def _delete_face(doc, o):
    chosen = _entities(doc, o["faces"], "face")
    if not chosen:
        raise _missing("Deleting faces", "faces")
    owner = chosen[0].obj
    if any(e.obj is not owner for e in chosen):
        raise ToolError("SELECTION_SPANS_BODIES", "The faces belong to several bodies.")
    shapes = [e.shape for e in chosen]
    if o["fill"]:
        try:
            healed = owner.Shape.defeaturing(shapes)
        except Exception as exc:
            raise _fail(
                "The neighbouring faces cannot grow over the gap.", "Delete whole features' faces."
            ) from exc
        if len(healed.Faces) >= len(owner.Shape.Faces):
            raise _fail(
                "The neighbouring faces cannot grow over the gap.", "Delete every face of the detail."
            )
        return static(doc, "Face_Deleted", healed, [owner]), {"linked": False}
    rest = [f for f in owner.Shape.Faces if not any(f.isSame(s) for s in shapes)]
    if not rest:
        raise ToolError("INVALID_PARAMETER", "That would delete every face.")
    return static(doc, "Face_Deleted", _shell(rest), [owner]), {"linked": False}


def _replace_face(doc, o):
    """Grow the solid past the face, then cut it off at the replacement surface."""
    import Part

    old, new = _entities(doc, o["faces"], "face"), _entities(doc, o["replacement_faces"], "face")
    if not old or not new:
        raise _missing("Replacing faces", "faces and replacement_faces")
    owner = old[0].obj
    if not owner.Shape.Solids or old[0].shape.Surface.TypeId != "Part::GeomPlane":
        raise ToolError("UNSUPPORTED_CAPABILITY", "Only flat faces of a solid can be replaced.")
    normal = selection.normal_at(old[0].shape, old[0].shape.CenterOfMass)
    reach = owner.Shape.BoundBox.DiagonalLength + new[0].obj.Shape.BoundBox.DiagonalLength
    grown = owner.Shape.multiFuse([e.shape.extrude(normal * reach) for e in old])
    pieces, _ = grown.generalFuse([_shell([e.shape for e in new])], 1e-6)
    if len(pieces.Solids) < 2:
        raise _fail(
            "The replacement surface does not span the face.", "Extend it past the face's edges first."
        )
    # The part's side is the one holding the end away from the replaced face.
    kept = min(pieces.Solids, key=lambda s: s.CenterOfMass.dot(normal))
    if not kept.isValid() or kept.Volume <= 0:
        raise _fail("The replaced face leaves no valid solid.")
    sheets = {e.obj.Name: e.obj for e in new}
    shape = kept.removeSplitter() if isinstance(kept, Part.Shape) else kept
    return static(doc, "Face_Replaced", shape, [owner, *sheets.values()]), {"linked": False}


def _delete_hole(doc, o):
    import Part

    chosen = _entities(doc, o["edges"], "edge")
    if not chosen:
        raise _missing("Deleting holes", "edges")
    around = _entities(doc, range(1, len(selection.faces(doc, True)) + 1), "face")
    entity = _face_beside(chosen[0], around)
    face = entity.shape
    outer = face.OuterWire
    rest, removed = [], 0
    for wire in face.Wires:
        if wire.isSame(outer):
            continue
        if any(e.isSame(c.shape) for e in wire.Edges for c in chosen):
            removed += 1
        else:
            rest.append(wire)
    if not removed:
        raise ToolError("INVALID_PARAMETER", "Those edges are not the rim of a hole inside a face.")
    if face.Surface.TypeId == "Part::GeomPlane":
        filled = Part.makeFace([outer, *rest], "Part::FaceMakerBullseye")
    else:
        filled = Part.Face(face.Surface, outer)
        for wire in rest:
            filled = filled.cut(Part.Face(face.Surface, wire)).Faces[0]
    return _replace_in_owner(doc, entity, [filled], "Hole_Deleted"), {
        "holes_removed": removed,
        "linked": False,
    }


def _cut(doc, o):
    import Part

    solids = selection.results(doc, sheets=False)
    if not solids:
        raise ToolError("NO_SOLID_BODY", "There is no solid to cut.")
    tool = _tool_object(doc, o, solids[-1], "A surface cut")
    doc.recompute()
    touching = [s for s in solids if s is not tool and s.Shape.common(tool.Shape).Faces]
    if not touching:
        raise ToolError("NULL_FEATURE", "The surface does not pass through a solid.")
    sign = 1 if o["reverse"] else -1

    def beyond(piece) -> bool:
        point = piece.CenterOfMass
        _, pairs, _ = tool.Shape.distToShape(Part.Vertex(point))
        near = pairs[0][0]
        face = min(tool.Shape.Faces, key=lambda f: f.distToShape(Part.Vertex(near))[0])
        return (point - near).dot(selection.normal_at(face, near)) * sign > 0

    return _slice(doc, touching[-1], [tool], lambda pieces: list(filter(beyond, pieces)), "Surface_Cut"), {}


_EDIT = {
    "trim": _trim,
    "untrim": _untrim,
    "extend": _extend,
    "knit": _knit,
    "delete_face": _delete_face,
    "replace_face": _replace_face,
    "delete_hole": _delete_hole,
    "cut": _cut,
}


def edit_surface(
    session,
    edit_type: str,
    *,
    bodies=None,
    faces=None,
    edges=None,
    tool=None,
    tool_bodies=None,
    keep_faces=None,
    keep_near=None,
    trim_kind=None,
    distance=None,
    extend_end=None,
    extend_kind=None,
    replacement_faces=None,
    try_solid=None,
    gap=None,
    fill=None,
    reverse=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    kind = one_of(edit_type, "edit_type", set(EDIT_TYPES))
    sketches.exit_sketch(session)
    doc.recompute()
    options = {
        "bodies": bodies, "faces": faces, "edges": edges, "tool": tool, "tool_bodies": tool_bodies,
        "keep_faces": keep_faces, "keep_near": keep_near, "trim_kind": trim_kind or "standard",
        "distance": converter.to_mm(distance, unit) if distance is not None else None,
        "extend_end": extend_end, "extend_kind": extend_kind, "replacement_faces": replacement_faces,
        "try_solid": try_solid, "gap": converter.to_mm(gap, unit) if gap is not None else None, "fill": fill,
        "reverse": reverse,
    }  # fmt: skip
    feature, details = _EDIT[kind](doc, options)
    return _finish(doc, feature, kind, details)


# ---------------------------------------------------------------------------
# thicken
# ---------------------------------------------------------------------------


def thicken(
    session,
    *,
    bodies=None,
    faces=None,
    thickness=None,
    side: str = "side1",
    cut: bool = False,
    fill_volume=None,
    merge=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    wall = converter.to_mm(require_positive(thickness, "thickness"), unit)
    one_of(side, "side", set(THICKEN_SIDES))
    sketches.exit_sketch(session)
    doc.recompute()
    if faces:
        source = _binder(doc, _entities(doc, faces, "face"), "Thicken_Faces")
    else:
        owners = _bodies(doc, bodies)
        if not owners:
            raise _missing("Thicken", "bodies or faces")
        if len(owners) > 1:
            raise ToolError("INVALID_PARAMETER", "Thicken takes one surface body.", hint="Knit them first.")
        source = owners[0]
        if fill_volume:
            return _fill_volume(doc, source)
        if source.Shape.Solids:
            raise ToolError(
                "INVALID_PARAMETER", f"'{source.Label}' is already solid.", hint="Pass faces instead."
            )
    solids = selection.results(doc, sheets=False)
    if side == "both":
        start = doc.addObject("Part::Offset", "Thicken_Start")
        start.Source, start.Value, start.Join = source, -wall / 2, "Intersection"
        hide(source)
        source = start
    slab = doc.addObject("Part::Offset", "Thicken")
    slab.Source, slab.Value, slab.Fill = source, -wall if side == "side2" else wall, True
    slab.Join = "Intersection"
    hide(source)
    recompute(
        doc,
        slab,
        what="The thickened surface",
        hint="The thickness must be below the tightest curvature radius.",
    )
    if not slab.Shape.Solids:
        raise _fail("The thickened surface is not a solid.", "Use a smaller thickness.")
    result = _combine(doc, slab, solids, cut, merge)
    return {"feature": result.Label, "thickness_mm": wall, "side": side, "body": selection.body_summary(doc)}


def _combine(doc, slab, solids: list, cut: bool, merge):
    near = [s for s in solids if s.Shape.distToShape(slab.Shape)[0] < 1e-6]
    if cut:
        if not near:
            raise ToolError("NULL_FEATURE", "The thickened cut meets no solid.")
        result = doc.addObject("Part::Cut", "Thicken_Cut")
        result.Base, result.Tool = near[-1], slab
    elif near and merge is not False:
        result = doc.addObject("Part::Fuse", "Thicken_Merged")
        result.Base, result.Tool = near[-1], slab
        result.Refine = True
    else:
        return slab
    hide(near[-1]), hide(slab)
    recompute(doc, result, what="The thickened result")
    return result


def _fill_volume(doc, source) -> dict:
    shells = source.Shape.Shells
    if len(shells) != 1 or not shells[0].isClosed():
        raise _fail("The surface body is not closed, so it encloses no volume.", "Knit it closed first.")
    result = static(doc, "Filled_Volume", _solid_of(shells[0]), [source])
    recompute(doc, result, what="The filled volume")
    return {"feature": result.Label, "filled": True, "body": selection.body_summary(doc)}
