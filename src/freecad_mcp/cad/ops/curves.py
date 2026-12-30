"""Curves: splines through points, helices, split lines, projected and joined curves.

Split lines are imprinted with FreeCAD's boolean fragments, from objects FreeCAD ships,
so they stay linked to the sketch and the part and need nothing of ours to reopen.
"""

from __future__ import annotations

import math

from ...util.result import ToolError, one_of
from .. import selection
from ..session import app, hide, is_type, mark_helper, recompute, require_object, vector
from . import refgeom, sketches

CURVE_TYPES = ("xyz_points", "reference_points", "helix", "spiral", "split_line", "projected", "composite")
HELIX_DEFINED_BY = ("pitch_revolution", "height_revolution", "height_pitch")
SPLIT_KINDS = ("projection", "silhouette", "intersection")
PROJECT_KINDS = ("sketch_on_faces", "sketch_on_sketch")


def _need(settings: dict, what: str, *names: str) -> None:
    missing = [n for n in names if settings.get(n) in (None, [], "")]
    if missing:
        raise ToolError("MISSING_PARAMETER", f"A {what} needs {', '.join(missing)}.")


# ---------------------------------------------------------------------------
# splines, helix, spiral
# ---------------------------------------------------------------------------


def _spline(doc, points: list, closed: bool):
    import Draft

    if len(points) < (3 if closed else 2):
        raise ToolError("INVALID_PARAMETER", "Too few points for this curve.")
    return Draft.make_bspline(points, closed=closed, face=False)


def _circle(doc, name: str):
    """``(centre, axis, start direction, radius)`` of the one circle in a sketch."""
    sketch = sketches.require_sketch_named(doc, name)
    circles = [e for _, e in sketches.segments(sketch) if e.Curve.TypeId == "Part::GeomCircle"]
    if len(circles) != 1:
        raise ToolError(
            "INVALID_PARAMETER",
            f"'{name}' must hold exactly one circle, it has {len(circles)}.",
            hint="Draw one.",
        )
    curve = circles[0].Curve
    frame = sketch.getGlobalPlacement().Rotation
    normal = frame.multVec(app().Vector(0, 0, 1))
    return curve.Center, normal, frame, curve.Radius, sketch


def _helix(doc, s: dict):
    _need(s, "helix", "sketch")
    known = {n: s.get(n) for n in ("pitch", "height", "revolutions")}
    if s["defined_by"]:
        one_of(s["defined_by"], "defined_by", set(HELIX_DEFINED_BY))
    if known["pitch"] is None:
        _need(s, "helix", "height", "revolutions")
        known["pitch"] = known["height"] / known["revolutions"]
    elif known["height"] is None:
        _need(s, "helix", "pitch", "revolutions")
        known["height"] = known["pitch"] * known["revolutions"]
    if known["pitch"] <= 0 or known["height"] <= 0:
        raise ToolError("INVALID_PARAMETER", "A helix needs a positive pitch and height.")
    centre, normal, frame, radius, sketch = _circle(doc, s["sketch"])
    helix = doc.addObject("Part::Helix", "Helix")
    helix.Pitch, helix.Height, helix.Radius = known["pitch"], known["height"], radius
    if s["taper_angle"]:
        helix.Angle = float(s["taper_angle"]) * (1 if s["taper_outward"] else -1)
    if s["clockwise"]:
        helix.LocalCoord = "Left-handed"
    helix.Placement = _turned(centre, frame, s)
    hide(sketch)
    return helix, {
        "pitch_mm": round(known["pitch"], 6),
        "height_mm": round(known["height"], 6),
        "revolutions": round(known["height"] / known["pitch"], 6),
        "radius_mm": round(radius, 6),
    }


def _turned(centre, frame, s: dict):
    """The curve's placement: on the circle, starting at ``start_angle``, up or down."""
    fc = app()
    turn = frame
    if s["reverse"]:
        turn = turn.multiply(fc.Rotation(fc.Vector(1, 0, 0), 180))
    turn = turn.multiply(fc.Rotation(fc.Vector(0, 0, 1), float(s["start_angle"] or 0)))
    return fc.Placement(centre, turn)


def _spiral(doc, s: dict):
    _need(s, "spiral", "sketch", "pitch", "revolutions")
    centre, _, frame, radius, sketch = _circle(doc, s["sketch"])
    spiral = doc.addObject("Part::Spiral", "Spiral")
    spiral.Growth, spiral.Rotations, spiral.Radius = s["pitch"], s["revolutions"], radius
    turned = {**s, "reverse": bool(s["clockwise"]) != bool(s["reverse"])}
    spiral.Placement = _turned(centre, frame, turned)
    hide(sketch)
    return spiral, {"growth_mm": s["pitch"], "revolutions": s["revolutions"], "radius_mm": round(radius, 6)}


# ---------------------------------------------------------------------------
# projections
# ---------------------------------------------------------------------------


def _sheet(doc, sketch, both: bool, reverse: bool):
    """The sketch swept along its normal, far enough to cross the whole model."""
    box = app().BoundBox()
    for obj in selection.results(doc):
        box.add(obj.Shape.BoundBox)
    box.add(sketch.Shape.BoundBox)
    reach = box.DiagonalLength + 10.0
    sheet = doc.addObject("Part::Extrusion", "Projection_Sheet")
    sheet.Base = sketch
    sheet.DirMode = "Normal"
    sheet.Solid = False
    sheet.LengthFwd = 0.0 if reverse and not both else reach
    sheet.LengthRev = reach if both or reverse else 0.0
    hide(sketch)
    mark_helper(sheet)
    return sheet


def _faces_object(doc, faces: list[int]):
    """A linked copy of the chosen faces."""
    everything = selection.faces(doc, sheets=True)
    chosen = [selection.by_index(everything, i, "face") for i in faces]
    links: dict = {}
    for entity in chosen:
        target, sub = entity.reference
        links.setdefault(target.Name, (target, []))[1].append(sub)
    binder = doc.addObject("PartDesign::SubShapeBinder", "Projection_Faces")
    binder.Support = [(target, tuple(subs)) for target, subs in links.values()]
    mark_helper(binder)
    return binder, chosen


def _section(doc, first, second, label: str):
    section = doc.addObject("Part::Section", label)
    section.Base, section.Tool = first, second
    doc.recompute()
    if not section.isValid() or not section.Shape.Edges:
        raise ToolError(
            "NULL_FEATURE",
            "The curves do not meet the faces.",
            hint="Check the sketch plane, or pick other faces.",
        )
    return section


def _projected(doc, s: dict):
    kind = one_of(s["project_kind"], "project_kind", set(PROJECT_KINDS))
    _need(s, f"projected curve ({kind})", "sketch", "faces" if kind == "sketch_on_faces" else "second_sketch")
    sheet = _sheet(doc, sketches.require_sketch_named(doc, s["sketch"]), not s["reverse"], bool(s["reverse"]))
    if kind == "sketch_on_faces":
        other, _ = _faces_object(doc, s["faces"])
    else:
        other = _sheet(doc, sketches.require_sketch_named(doc, s["second_sketch"]), True, False)
    curve = _section(doc, other, sheet, "Projected_Curve")
    return curve, {"kind": kind, "length_mm": round(curve.Shape.Length, 6)}


def _split_line(session, doc, s: dict):
    kind = one_of(s["split_kind"], "split_kind", set(SPLIT_KINDS))
    if kind == "projection":
        _need(s, "projected split line", "sketch", "faces")
        single = bool(s["single_direction"])
        sheet = _sheet(doc, sketches.require_sketch_named(doc, s["sketch"]), not single, bool(s["reverse"]))
        binder, chosen = _faces_object(doc, s["faces"])
        owner, lines = _owner(chosen), _section(doc, binder, sheet, "Split_Curves")
    elif kind == "silhouette":
        _need(s, "silhouette split line", "faces", "sketch")
        owner, lines = _silhouette(doc, s)
    else:
        owner, lines = _intersection(doc, s)
    split = _imprint(session, doc, owner, lines)
    return split, {"kind": kind, "faces_added": len(split.Shape.Faces) - len(owner.Shape.Faces)}


def _owner(chosen: list):
    owners = {e.obj.Name: e.obj for e in chosen}
    if len(owners) != 1:
        raise ToolError(
            "SELECTION_SPANS_BODIES", "The faces belong to several bodies.", hint="Split one at a time."
        )
    return next(iter(owners.values()))


def _silhouette(doc, s: dict):
    """Where the faces turn away from a viewer looking along the plane's normal."""
    import Part

    fc = app()
    placement, _ = sketches.plane_placement(doc, s["sketch"])
    view = placement.Rotation.multVec(fc.Vector(0, 0, 1))
    up = placement.Rotation.multVec(fc.Vector(0, 1, 0))
    _, chosen = _faces_object(doc, s["faces"])
    edges = []
    for entity in chosen:
        edges += _outline(entity.shape, view, up)
    if not edges:
        raise ToolError(
            "NULL_FEATURE", "Those faces have no silhouette from that plane.", hint="Pick curved faces."
        )
    lines = doc.addObject("Part::Feature", "Split_Curves")
    lines.Shape = Part.makeCompound(edges)
    return _owner(chosen), lines


def _outline(face, view, up) -> list:
    import Part

    surface = face.Surface
    if surface.TypeId == "Part::GeomCylinder":
        side = surface.Axis.cross(view)
        if side.Length < 1e-6:
            return []
        side = side.normalize() * surface.Radius
        reach = face.BoundBox.DiagonalLength
        middle = face.CenterOfMass
        foot = surface.Center + surface.Axis * (middle - surface.Center).dot(surface.Axis)
        found = []
        for sign in (1, -1):
            start = foot + side * sign
            line = Part.makeLine(start - surface.Axis * reach, start + surface.Axis * reach)
            found += line.common(face).Edges
        return found
    lines = face.reflectLines(
        view, face.CenterOfMass, up, EdgeType="OutLines", Visible=True, OnShape=True
    ).Edges
    return [e for e in lines if e.Length > 1e-6]


def _intersection(doc, s: dict):
    found = selection.bodies(doc)
    chosen = [selection.by_index(found, i, "body") for i in s["bodies"] or ()]
    if s["faces"]:
        binder, faces = _faces_object(doc, s["faces"])
        owner = _owner(faces)
        tools = [b for b in chosen if b.obj is not owner] or [b for b in found if b.obj is not owner]
        base = binder
    else:
        if len(chosen) < 2:
            raise ToolError("MISSING_PARAMETER", "Name two bodies (the first is split), or faces and a body.")
        owner, tools, base = chosen[0].obj, chosen[1:], chosen[0].obj
    if not tools:
        raise ToolError("NO_SOLID_BODY", "There is no other body to split with.")
    return owner, _section(doc, base, tools[0].obj, "Split_Curves")


def _imprint(session, doc, owner, lines):
    """The owner with ``lines`` imprinted on its faces, as the new result object."""
    import BOPTools.SplitFeatures as split_features
    from CompoundTools import CompoundFilter

    fragments = split_features.makeBooleanFragments(name="Split_Fragments")
    fragments.Objects = [owner, lines]
    fragments.Mode = "Standard"
    doc.recompute()
    result = CompoundFilter.makeCompoundFilter("Split_Line")
    result.Base = fragments
    result.FilterType = "specific items"
    result.items = "0"
    result.addProperty("App::PropertyBool", "KeepSplits", "Split_Line", "Later features keep the split faces")
    hide(owner), hide(lines), hide(fragments)
    recompute(doc, result, what="The split line")
    solid = result.Shape
    if len(solid.Faces) <= len(owner.Shape.Faces):
        raise ToolError(
            "NULL_FEATURE", "The split line divides no face.", hint="It must cross the face edge to edge."
        )
    return result


# ---------------------------------------------------------------------------
# composite
# ---------------------------------------------------------------------------


def _composite(doc, s: dict):
    import Part

    support: list = []
    for group in s["segments"] or ():
        sketch = require_object(doc, group["sketch"], "sketch")
        known = [n for n, _ in sketches.segments(sketch)]
        numbers = group["segments"]
        if is_type(sketch, "Sketcher::SketchObject"):
            # Sub-elements of a sketch are numbered over all geometry, as segments are.
            subs = [f"Edge{n}" for n in numbers]
        else:
            subs = [f"Edge{known.index(n) + 1}" for n in numbers]
        support.append((sketch, tuple(subs)))
    pool = selection.edges(doc, sheets=True)
    for index in s["edges"] or ():
        target, sub = selection.by_index(pool, index, "edge").reference
        support.append((target, (sub,)))
    if not support:
        raise ToolError("MISSING_PARAMETER", "A composite curve needs segments and/or edges.")
    curve = doc.addObject("PartDesign::SubShapeBinder", "Composite_Curve")
    curve.Support = support
    curve.MakeFace = False
    recompute(doc, curve, what="The composite curve")
    chains = Part.sortEdges(curve.Shape.Edges)
    if len(chains) != 1:
        raise ToolError(
            "CURVES_NOT_CONNECTED",
            f"The pieces form {len(chains)} separate chains, not one curve.",
            hint="Pick pieces that touch end to end.",
        )
    return curve, {"pieces": len(curve.Shape.Edges), "length_mm": round(curve.Shape.Length, 6)}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def create_curve(
    session,
    curve_type: str,
    *,
    points=None,
    closed=None,
    reference_points=None,
    sketch=None,
    defined_by=None,
    pitch=None,
    height=None,
    revolutions=None,
    start_angle=None,
    clockwise=None,
    reverse=None,
    taper_angle=None,
    taper_outward=None,
    split_kind=None,
    faces=None,
    second_sketch=None,
    project_kind=None,
    bodies=None,
    segments=None,
    edges=None,
    single_direction=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    kind = one_of(curve_type, "curve_type", set(CURVE_TYPES))
    sketches.exit_sketch(session)
    doc.recompute()
    s = {
        "sketch": sketch, "defined_by": defined_by, "revolutions": revolutions, "start_angle": start_angle,
        "clockwise": clockwise, "reverse": reverse, "taper_angle": taper_angle, "taper_outward": taper_outward,
        "split_kind": split_kind, "faces": faces, "second_sketch": second_sketch, "project_kind": project_kind,
        "bodies": bodies, "segments": segments, "edges": edges, "single_direction": single_direction,
        "pitch": converter.to_mm(pitch, unit) if pitch is not None else None,
        "height": converter.to_mm(height, unit) if height is not None else None,
    }  # fmt: skip
    details: dict = {}
    if kind == "xyz_points":
        if not points:
            raise ToolError("MISSING_PARAMETER", "An xyz_points curve needs points.")
        curve = _spline(doc, [vector(converter.points_to_mm(p, unit)) for p in points], bool(closed))
    elif kind == "reference_points":
        if not reference_points:
            raise ToolError("MISSING_PARAMETER", "A reference_points curve needs reference_points.")
        found = [refgeom.resolve(session, doc, n, converter, unit).point() for n in reference_points]
        curve = _spline(doc, found, bool(closed))
    elif kind == "split_line":
        curve, details = _split_line(session, doc, s)
        details["body"] = selection.body_summary(doc)
    else:
        make = {"helix": _helix, "spiral": _spiral, "projected": _projected, "composite": _composite}[kind]
        curve, details = make(doc, s)
    recompute(doc, curve, what=f"The {kind} curve")
    if "length_mm" not in details and kind != "split_line":
        details["length_mm"] = round(math.fsum(e.Length for e in curve.Shape.Edges), 6)
    return {"feature": curve.Label, "curve_type": kind, **details}
