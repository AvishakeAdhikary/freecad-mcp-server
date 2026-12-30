"""Solid features: PartDesign bodies, with Part-type solids wrapped into one on demand.

Every modelling call ends the same way: recompute, refuse an invalid or empty result, and
report what the body looks like now. A failed call is rolled back by the dispatcher.
"""

from __future__ import annotations

import json
import math

from ...util.result import ToolError, one_of, require, require_positive
from .. import selection
from ..references import rebuild
from ..session import (
    app,
    body_of,
    errors_in,
    find_object,
    hide,
    is_type,
    recompute,
    require_object,
    set_enum,
    status_text,
    vector,
)
from . import sketches

#: Outlines closer than this are in contact.
_CONTACT = 1e-6
_VOLUME_EPS = 1e-6


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def _report(doc, feature, **extra) -> dict:
    return {"feature": feature.Label, **extra, "body": selection.body_summary(doc)}


def wrap(session, doc, obj):
    """The body to build on for a result object: itself, or a new body around a Part shape."""
    if is_type(obj, "PartDesign::Body"):
        session.set_active_body(doc, obj)
        return obj
    body = session.new_body(doc, base=obj, label=f"{obj.Label}_Body")
    hide(obj)
    return body


def _has_material(body) -> bool:
    return body.Tip is not None and not body.Shape.isNull() and bool(body.Shape.Solids)


def _target_body(session, doc, sketch, *, needs_material: bool):
    """The body a sketch-based feature belongs to."""
    owner = body_of(sketch)
    if owner is not None and (_has_material(owner) or not needs_material):
        others = [o for o in selection.results(doc, sheets=False) if o is not owner]
        if _has_material(owner) or not others or is_type(others[-1], "PartDesign::Body"):
            return owner
    support = [s[0] for s in sketch.AttachmentSupport or []]
    solids = selection.results(doc, sheets=False)
    chosen = next((o for o in solids if o in support), None)
    if chosen is None:
        active = session.active_body(doc, create=False)
        chosen = active if active in solids else (solids[-1] if solids else None)
    if chosen is not None:
        return wrap(session, doc, chosen)
    if needs_material:
        raise ToolError(
            "NO_SOLID_BODY",
            "There is no solid to work on yet.",
            hint="Create a boss first (extrude_feature).",
        )
    return owner or session.active_body(doc)


def _profile(session, doc):
    sketch = session.require_sketch(doc)
    if sketch.GeometryCount == 0:
        raise ToolError(
            "EMPTY_SKETCH",
            f"'{sketch.Label}' has no geometry.",
            hint="Draw a profile with add_sketch_entities.",
        )
    doc.recompute()
    return sketch


def _check_closed(sketch) -> None:
    wires = sketch.Shape.Wires
    if wires and not all(w.isClosed() for w in wires):
        ends = _open_ends(sketch)
        raise ToolError(
            "PROFILE_NOT_CLOSED",
            f"The profile '{sketch.Label}' is not closed.",
            hint="Join the ends listed in details, or use feature_type='thin' for an open wall profile.",
            details={"open_ends": ends},
        )


def _open_ends(sketch) -> list:
    out = []
    for wire in sketch.Shape.Wires:
        if not wire.isClosed():
            ordered = wire.OrderedVertexes
            inverse = sketch.Placement.inverse()
            for vertex in (ordered[0], ordered[-1]):
                point = inverse.multVec(vertex.Point)
                out.append([round(point.x, 6), round(point.y, 6)])
    return out


def _volume(body) -> float:
    return body.Shape.Volume if not body.Shape.isNull() else 0.0


def _add(body, type_id: str, name: str):
    feature = body.newObject(type_id, name)
    if body.Tip is not feature and hasattr(feature, "BaseFeature"):
        body.Tip = feature  # patterns are not made the tip by themselves
    if "Refine" in feature.PropertiesList and any(
        "KeepSplits" in o.PropertiesList for o in body.OutListRecursive
    ):
        feature.Refine = False  # refining would merge the faces a split line made
    return feature


def finish(doc, feature, what: str, hint: str = "") -> None:
    recompute(doc, feature, what=what, hint=hint)


# ---------------------------------------------------------------------------
# extrude / cut / revolve / sweep / loft / thin
# ---------------------------------------------------------------------------

FEATURE_TYPES = ("boss", "cut", "revolve", "revolve_cut", "sweep", "sweep_cut", "loft", "loft_cut", "thin")


def extrude_feature(
    session,
    feature_type: str = "boss",
    depth=None,
    *,
    angle: float = 360.0,
    axis=None,
    path_sketch=None,
    profiles=None,
    reverse: bool = False,
    through_all: bool = False,
    mid_plane: bool = False,
    up_to_face_index=None,
    draft_angle: float = 0.0,
    draft_outward: bool = False,
    thickness=None,
    merge_result: bool = True,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    kind = one_of(feature_type, "feature_type", set(FEATURE_TYPES))
    if kind.startswith("loft"):
        feature = _loft(session, doc, profiles, kind == "loft_cut", merge_result)
    elif kind.startswith("sweep"):
        feature = _sweep(session, doc, path_sketch, kind == "sweep_cut", merge_result)
    elif kind.startswith("revolve"):
        feature = _revolve(
            session,
            doc,
            angle,
            axis,
            reverse,
            mid_plane,
            kind == "revolve_cut",
            merge_result,
            unit,
            converter,
        )
    else:
        end = {
            "depth": converter.to_mm(depth, unit) if depth is not None else None,
            "through_all": through_all,
            "mid_plane": mid_plane,
            "face": up_to_face_index,
            "reverse": reverse,
            "draft": float(draft_angle) if draft_outward else -float(draft_angle),
        }
        _check_end(end, kind)
        if kind == "thin":
            wall = converter.to_mm(require_positive(thickness, "thickness"), unit)
            _thin_profile(session, doc, wall)
        feature = _extrude(session, doc, kind == "cut", end, merge_result)
    session.set_open_sketch(doc, None)
    out = _report(doc, feature, feature_type=kind)
    used = getattr(feature, "Profile", None)
    if used and used[0].Label.startswith(_UNITED):
        out["warnings"] = [
            "The outlines in the sketch overlap, so their union was built. Its size no longer follows the sketch: "
            "draw one outline, or one sketch per shape, if it should."
        ]
    return out


def _check_end(end: dict, kind: str) -> None:
    if end["through_all"] or end["face"] is not None:
        return
    if end["depth"] is None:
        raise ToolError(
            "MISSING_PARAMETER", f"A {kind} needs depth, through_all or up_to_face_index.", hint="Pass depth."
        )
    if end["depth"] <= 0:
        raise ToolError(
            "INVALID_PARAMETER",
            "depth must be greater than 0.",
            hint="Use reverse=true for the other direction.",
        )


def _start(session, doc, sketch, cut: bool, merge: bool):
    if not merge and not cut:
        body = session.new_body(doc)
    else:
        body = _target_body(session, doc, sketch, needs_material=cut)
    sketches.claim(session, doc, sketch, body)
    session.set_active_body(doc, body)
    return body


def _extrude(session, doc, cut: bool, end: dict, merge: bool):
    sketch = _profile(session, doc)
    _check_closed(sketch)
    # Read the end face before the body changes under it.
    face = None
    if end["face"] is not None:
        face = selection.by_index(selection.faces(doc, True), end["face"], "face").reference
    body = _start(session, doc, sketch, cut, merge)
    feature = _extrude_in(doc, body, sketch, cut, end, face)
    united = _united_outline(sketch)
    if united is not None and (feature is None or _section_differs(feature, sketch, united, end)):
        if feature is not None:
            _drop(doc, body, feature)
        outlines = [w for f in united.Faces for w in f.Wires]
        sketch = replace_profile(session, doc, sketch, outlines, _UNITED)
        sketches.claim(session, doc, sketch, body)
        feature = _extrude_in(doc, body, sketch, cut, end, face)
    elif _branches(sketch) and (feature is None or not feature.Shape.isValid()):
        if feature is not None:
            _drop(doc, body, feature)
        raise ToolError(
            "PROFILE_OVERLAPS",
            f"Outlines in '{sketch.Label}' share an edge or meet in one corner, and FreeCAD cannot build that.",
            hint="Draw one outline around the whole shape, or use a sketch and a feature for each part.",
        )
    if cut and feature is None:
        # The profile misses this body; the cut belongs to whichever body it does reach.
        for other in selection.results(doc, sheets=False):
            if other is body:
                continue
            candidate = wrap(session, doc, other)
            sketches.claim(session, doc, sketch, candidate)
            feature = _extrude_in(doc, candidate, sketch, cut, end, face)
            if feature is not None:
                break
    if feature is None:
        raise ToolError(
            "NULL_FEATURE",
            f"The {'cut' if cut else 'extrusion'} changes nothing: the profile does not "
            + ("meet any material in either direction." if cut else "add any material."),
            hint="Check the sketch's plane and position with analyze_model(analysis_type='sketch').",
        )
    hide(sketch)
    return feature


def _extrude_in(doc, body, sketch, cut: bool, end: dict, face):
    """The pad or pocket in ``body``, trying both directions; ``None`` if it changes nothing."""
    before = _volume(body)
    feature = _add(body, "PartDesign::Pocket" if cut else "PartDesign::Pad", "Pocket" if cut else "Pad")
    feature.Profile = sketch
    _set_end(feature, end, face, cut)
    doc.recompute()
    if _no_change(feature, body, before):
        # Material on the other side is the usual reason; try it before giving up.
        feature.Reversed = not feature.Reversed
        doc.recompute()
        if _no_change(feature, body, before):
            feature.Reversed = not feature.Reversed
            doc.recompute()
    missed = cut and "No material" in feature.getStatusString()
    if not missed:
        finish(
            doc,
            feature,
            "The cut" if cut else "The extrusion",
            "Check the profile, the direction (reverse) and the depth.",
        )
    if not missed and not _no_change(feature, body, before):
        return feature
    _drop(doc, body, feature)
    return None


def _drop(doc, body, feature) -> None:
    body.removeObject(feature)
    doc.removeObject(feature.Name)
    doc.recompute()


#: Label of the sketch that replaces one with overlapping outlines.
_UNITED = "United_Profile"


def _united_outline(sketch):
    """What a sketch whose outlines touch or cross means, in its own frame; ``None`` for a clean one.

    FreeCAD builds many of these correctly, but some come out with the wrong shape and no
    error, such as two rectangles that share an edge. Outlines in contact are united; a group
    inside another one is a hole.
    """
    import Part

    wires = sketch.Shape.Wires
    if len(wires) < 2:
        return None
    groups: list[list[int]] = []
    for i, wire in enumerate(wires):
        box = wire.BoundBox
        box.enlarge(_CONTACT)
        touching = [
            g
            for g in groups
            if any(box.intersect(wires[j].BoundBox) and wires[j].distToShape(wire)[0] < _CONTACT for j in g)
        ]
        groups = [g for g in groups if g not in touching] + [[*(j for g in touching for j in g), i]]
    if len(groups) == len(wires):
        return None
    inverse = sketch.getGlobalPlacement().inverse().toMatrix()
    united = []
    for group in groups:
        faces = [Part.Face(wires[j].transformed(inverse, True)) for j in group]
        united.append(faces[0].fuse(faces[1:]).removeSplitter() if len(faces) > 1 else faces[0])

    def depth(shape) -> int:
        point = shape.Vertexes[0].Point
        return sum(any(f.isInside(point, _CONTACT, True) for f in o.Faces) for o in united if o is not shape)

    result = None
    for level, shape in sorted(((depth(s), s) for s in united), key=lambda pair: pair[0]):
        if result is None:
            result = shape
        else:
            result = result.cut(shape) if level % 2 else result.fuse(shape)
    return result


def _branches(sketch) -> bool:
    """Whether more than two edges meet somewhere, so the outline is not a simple loop."""
    return any(len(w.Vertexes) < len(w.Edges) for w in sketch.Shape.Wires)


def _section_differs(feature, sketch, united, end: dict) -> bool:
    """Whether the feature's cross-section is not the wanted outline."""
    solid = feature.AddSubShape
    if not solid.isValid():
        return True
    if end["draft"]:
        return False  # the section changes along the way
    flat = solid.copy()
    flat.Placement = sketch.getGlobalPlacement().inverse() * feature.getGlobalPlacement() * flat.Placement
    box = flat.BoundBox
    return abs(flat.Volume - united.Area * box.ZLength) > 1e-4 * abs(flat.Volume)


def _set_end(feature, end: dict, face, cut: bool) -> None:
    if hasattr(feature, "TaperAngle") and end["draft"]:
        feature.TaperAngle = end["draft"]
    if end["mid_plane"]:
        if hasattr(feature, "SideType"):
            set_enum(feature, "SideType", "Symmetric")
        else:
            feature.Midplane = True
    if face is not None:
        set_enum(feature, "Type", "UpToFace")
        feature.UpToFace = (face[0], [face[1]])
    elif end["through_all"]:
        set_enum(feature, "Type", "ThroughAll" if cut else "UpToLast")
    else:
        set_enum(feature, "Type", "Length")
        feature.Length = end["depth"]
    feature.Reversed = bool(end["reverse"])


def _no_change(feature, body, before: float) -> bool:
    return not feature.isValid() or abs(_volume(body) - before) < _VOLUME_EPS


def _thin_profile(session, doc, wall: float) -> None:
    """Replace the open sketch with one holding the closed outline of a wall along it."""
    sketch = _profile(session, doc)
    inverse = sketch.getGlobalPlacement().inverse()
    outlines = []
    for wire in sketch.Shape.Wires:
        flat = wire.copy()
        flat.transformShape(inverse.toMatrix(), True)
        try:
            if flat.isClosed():
                outlines += [flat.makeOffset2D(side * wall / 2, 2, False, False, True) for side in (1, -1)]
            else:
                halves = [flat.makeOffset2D(side * wall / 2, 2, True, True, True) for side in (1, -1)]
                band = halves[0].fuse(halves[1]).removeSplitter()
                outlines += [w for face in band.Faces for w in face.Wires]
        except Exception:
            try:
                outlines += _straight_band(flat, wall)
            except Exception:
                raise ToolError(
                    "FEATURE_FAILED",
                    "The wall could not be offset from the sketch.",
                    hint="The wall is probably thicker than the profile's tightest corner.",
                ) from None
    replace_profile(session, doc, sketch, outlines, "Thin_Profile")


def replace_profile(session, doc, sketch, outlines: list, label: str):
    """Put flat outlines (in ``sketch`` coordinates) in a new sketch and open that instead."""
    outline = _new_like(session, doc, sketch, label)
    for shape in outlines:
        for edge in shape.Edges:
            outline.addGeometry(_curve_2d(edge), False)
    _join(outline)
    doc.recompute()
    if not all(w.isClosed() for w in outline.Shape.Wires):
        raise ToolError("FEATURE_FAILED", "The computed outline did not close.", hint="Simplify the profile.")
    hide(sketch)
    session.set_open_sketch(doc, outline)
    return outline


def _straight_band(wire, wall: float) -> list:
    """The rectangle around a single straight segment (which has no plane to offset in)."""
    import Part

    edge = wire.Edges[0]
    if len(wire.Edges) != 1:
        raise ValueError("not a single segment")
    a, b = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
    side = app().Vector(0, 0, 1).cross(b - a).normalize() * (wall / 2)
    return [Part.makePolygon([a + side, b + side, b - side, a - side, a + side])]


def _new_like(session, doc, sketch, label: str):
    """An empty sketch with the same body, support and frame as ``sketch``."""
    copy = doc.addObject("Sketcher::SketchObject", "Sketch")
    copy.Label = label
    body = body_of(sketch)
    if body is not None:
        body.addObject(copy)
    if sketch.AttachmentSupport:
        copy.AttachmentSupport = sketch.AttachmentSupport
        copy.MapMode = sketch.MapMode
        copy.AttachmentOffset = sketch.AttachmentOffset
    else:
        copy.Placement = sketch.Placement
    return copy


def _curve_2d(edge):
    """The sketch geometry for a flat edge in sketch coordinates."""
    import Part

    curve = edge.Curve
    first, last = edge.ParameterRange
    if isinstance(curve, Part.Line):
        return Part.LineSegment(edge.valueAt(first), edge.valueAt(last))
    if isinstance(curve, Part.Circle):
        if edge.isClosed():
            return Part.Circle(curve.Center, app().Vector(0, 0, 1), curve.Radius)
        return Part.Arc(edge.valueAt(first), edge.valueAt((first + last) / 2), edge.valueAt(last))
    spline = curve.toBSpline(first, last)
    return spline


def _join(sketch) -> None:
    builder = sketches._Builder(sketch, 1.0)
    builder.free = list(range(sketch.GeometryCount))
    builder.apply()


def _revolve(session, doc, angle, axis, reverse, mid_plane, cut, merge, unit, converter):
    sketch = _profile(session, doc)
    _check_closed(sketch)
    reference = _revolve_axis(sketch, axis, unit, converter)
    body = _start(session, doc, sketch, cut, merge)
    before = _volume(body)
    feature = _add(
        body, "PartDesign::Groove" if cut else "PartDesign::Revolution", "Groove" if cut else "Revolution"
    )
    feature.Profile = sketch
    feature.ReferenceAxis = (sketch, [reference])
    turn = abs(float(angle))
    if not 0 < turn <= 360.0 + 1e-6:
        raise ToolError("INVALID_PARAMETER", f"angle must be between 0 and 360 degrees, got {angle}.")
    feature.Angle = min(turn, 360.0)
    feature.Reversed = bool(reverse) != (float(angle) < 0)
    if mid_plane:
        if hasattr(feature, "SideType"):
            set_enum(feature, "SideType", "Symmetric")
        else:
            feature.Midplane = True
    hide(sketch)
    finish(doc, feature, "The revolve", "The profile must lie on one side of the axis and may only touch it.")
    if _no_change(feature, body, before):
        raise ToolError(
            "NULL_FEATURE", "The revolve changes nothing.", hint="Check the axis and the profile."
        )
    return feature


def _revolve_axis(sketch, axis, unit, converter) -> str:
    """The sketch reference for the axis, adding a construction line when needed."""
    import Part

    lines = [
        g
        for i, g in enumerate(sketch.Geometry)
        if sketch.getConstruction(i) and isinstance(g, Part.LineSegment)
    ]
    if axis is None:
        if len(lines) == 1:
            return "Axis0"
        raise ToolError(
            "MISSING_PARAMETER",
            "A revolve needs its axis.",
            hint="Pass axis=[x1, y1, x2, y2] in sketch coordinates, or draw one centerline.",
        )
    values = converter.points_to_mm(axis, unit)
    if len(values) != 4:
        raise ToolError("INVALID_PARAMETER", "axis is [x1, y1, x2, y2].")
    a, b = vector([*values[:2], 0]), vector([*values[2:], 0])
    if a.distanceToPoint(b) < 1e-7:
        raise ToolError("INVALID_PARAMETER", "The axis' two ends are the same point.")
    if abs(a.y) < 1e-9 and abs(b.y) < 1e-9:
        return "H_Axis" if b.x > a.x else _axis_line(sketch, lines, a, b)
    if abs(a.x) < 1e-9 and abs(b.x) < 1e-9 and b.y > a.y:
        return "V_Axis"
    return _axis_line(sketch, lines, a, b)


def _axis_line(sketch, lines: list, a, b) -> str:
    import Part

    for i, line in enumerate(lines):
        if line.StartPoint.distanceToPoint(a) < 1e-6 and line.EndPoint.distanceToPoint(b) < 1e-6:
            return f"Axis{i}"
    index = sketch.addGeometry(Part.LineSegment(a, b), True)
    import Sketcher

    sketch.addConstraint(Sketcher.Constraint("Block", index))
    return f"Axis{len(lines)}"


def _path_reference(doc, name: str):
    """``(object, [edges])`` for a sweep path: a sketch, 3D sketch, curve or helix."""
    path = require_object(doc, name, "path")
    shape = getattr(path, "Shape", None)
    if shape is None or not shape.Edges:
        raise ToolError("PATH_NOT_FOUND", f"'{name}' has no curve to follow.")
    return path, [f"Edge{i}" for i in range(1, len(shape.Edges) + 1)]


def _sweep(session, doc, path_sketch, cut: bool, merge: bool):
    require(path_sketch, "path_sketch", "Name the path sketch; the open sketch is the profile.")
    sketch = _profile(session, doc)
    _check_closed(sketch)
    path, edges = _path_reference(doc, path_sketch)
    if path is sketch:
        raise ToolError(
            "INVALID_PARAMETER",
            "The path and the profile are the same sketch.",
            hint="Create the profile last.",
        )
    body = _start(session, doc, sketch, cut, merge)
    if is_type(path, "Sketcher::SketchObject"):
        sketches.claim(session, doc, path, body)
    before = _volume(body)
    feature = _add(body, "PartDesign::SubtractivePipe" if cut else "PartDesign::AdditivePipe", "Sweep")
    feature.Profile = sketch
    feature.Spine = (path, edges)
    set_enum(feature, "Transition", "Right corner")
    if is_type(path, "Part::Helix"):
        set_enum(feature, "Mode", "Frenet")  # keeps the profile upright along the thread
    hide(sketch)
    hide(path)
    doc.recompute()
    if not feature.isValid():
        for mode, transition in (
            ("Frenet", "Transformed"),
            ("Standard", "Transformed"),
            ("Standard", "Round corner"),
        ):
            set_enum(feature, "Mode", mode)
            set_enum(feature, "Transition", transition)
            doc.recompute()
            if feature.isValid():
                break
    finish(
        doc,
        feature,
        "The sweep",
        "The profile must sit at the start of the path, across it, and fit its bends.",
    )
    if _no_change(feature, body, before):
        raise ToolError("NULL_FEATURE", "The sweep changes nothing.")
    return feature


def _loft(session, doc, profiles, cut: bool, merge: bool):
    if not profiles or len(profiles) < 2:
        raise ToolError("MISSING_PARAMETER", "A loft needs profiles: two or more sketch names, in order.")
    chosen = [sketches.require_sketch_named(doc, name) for name in profiles]
    doc.recompute()
    for sketch in chosen:
        _check_closed(sketch)
    body = _start(session, doc, chosen[0], cut, merge)
    for sketch in chosen[1:]:
        sketches.claim(session, doc, sketch, body)
    before = _volume(body)
    feature = _add(body, "PartDesign::SubtractiveLoft" if cut else "PartDesign::AdditiveLoft", "Loft")
    feature.Profile = chosen[0]
    feature.Sections = chosen[1:]
    for sketch in chosen:
        hide(sketch)
    finish(doc, feature, "The loft", "Profiles need the same number of loops, in order, without crossing.")
    if _no_change(feature, body, before):
        raise ToolError("NULL_FEATURE", "The loft changes nothing.")
    return feature


# ---------------------------------------------------------------------------
# fillet / chamfer / shell / rib / hole
# ---------------------------------------------------------------------------


def _picked_edges(doc, edge_indices, edge_points, face_indices, unit, converter) -> tuple[list, str]:
    all_edges = selection.edges(doc, sheets=True)
    if edge_indices:
        return [
            selection.by_index(all_edges, i, "edge") for i in edge_indices
        ], f"{len(edge_indices)} edge(s)"
    if face_indices:
        everything = selection.faces(doc, sheets=True)
        chosen = [selection.by_index(everything, i, "face") for i in face_indices]
        found = selection.edges_of_faces(chosen, all_edges)
        return found, f"{len(found)} edge(s) of {len(chosen)} face(s)"
    if edge_points:
        import Part

        found = []
        for point in edge_points:
            vertex = Part.Vertex(vector(converter.points_to_mm(point, unit)))
            gap, best = min(
                ((e.shape.distToShape(vertex)[0], e) for e in all_edges),
                key=lambda pair: pair[0],
                default=(math.inf, None),
            )
            if best is None or gap > 0.01:
                raise ToolError(
                    "SELECTION_FAILED",
                    f"No edge passes through {point}.",
                    hint="Use edge_indices from analyze_model(analysis_type='edges').",
                )
            found.append(best)
        return found, f"{len(found)} edge(s)"
    raise ToolError("MISSING_PARAMETER", "Give edge_indices, face_indices or edge_points.")


def _one_object(entities: list, noun: str):
    owners = {e.obj.Name: e.obj for e in entities}
    if len(owners) > 1:
        raise ToolError(
            "SELECTION_SPANS_BODIES",
            f"The {noun}s belong to {len(owners)} different bodies.",
            hint="Make one call per body.",
            details={"bodies": [o.Label for o in owners.values()]},
        )
    return next(iter(owners.values()))


def _dress(session, doc, entities: list, type_id: str, name: str, noun: str):
    """A dress-up feature on the body that owns ``entities`` (wrapping a Part solid if needed)."""
    owner = _one_object(entities, noun)
    body = wrap(session, doc, owner)
    feature = _add(body, type_id, name)
    base = feature.BaseFeature or body.Tip
    feature.Base = (base, [e.sub for e in entities])
    return feature, body


def add_edge_feature(
    session,
    feature_type: str,
    size: float,
    *,
    edge_indices=None,
    edge_points=None,
    face_indices=None,
    chamfer_type: str = "distance_angle",
    angle: float = 45.0,
    distance2=None,
    flip: bool = False,
    propagate: bool = True,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    kind = one_of(feature_type, "feature_type", {"fillet", "chamfer"})
    value = converter.to_mm(require_positive(size, "size"), unit)
    entities, described = _picked_edges(doc, edge_indices, edge_points, face_indices, unit, converter)
    if not entities:
        raise ToolError("SELECTION_FAILED", "No edges to work on.")
    if not entities[0].obj.Shape.Solids:
        return _surface_fillet(doc, kind, value, entities, described)
    feature, _ = _dress(session, doc, entities, "PartDesign::" + kind.capitalize(), kind.capitalize(), "edge")
    if kind == "fillet":
        feature.Radius = value
    else:
        _set_chamfer(feature, value, chamfer_type, angle, distance2, flip, unit, converter)
    doc.recompute()
    if not feature.isValid():
        raise ToolError(
            "FEATURE_FAILED",
            f"The {kind} of {value:g} mm does not fit these edges: {status_text(feature)}.",
            hint=f"Use a smaller {'radius' if kind == 'fillet' else 'distance'}, or fewer edges.",
            details={"edges": [e.index for e in entities], "size_mm": value},
        )
    return _report(doc, feature, selected=described, propagated=propagate)


def _set_chamfer(feature, value, chamfer_type, angle, distance2, flip, unit, converter) -> None:
    mode = one_of(chamfer_type, "chamfer_type", {"distance_angle", "distance_distance", "equal_distance"})
    feature.Size = value
    if mode == "distance_distance":
        set_enum(feature, "ChamferType", "Two distances")
        feature.Size2 = converter.to_mm(require_positive(distance2, "distance2"), unit)
    elif mode == "equal_distance" or abs(float(angle) - 45.0) < 1e-9:
        set_enum(feature, "ChamferType", "Equal distance")
    else:
        set_enum(feature, "ChamferType", "Distance and Angle")
        feature.Angle = float(angle)
    feature.FlipDirection = bool(flip)


def _surface_fillet(doc, kind: str, value: float, entities: list, described: str) -> dict:
    owner = _one_object(entities, "edge")
    feature = doc.addObject("Part::Fillet" if kind == "fillet" else "Part::Chamfer", kind.capitalize())
    feature.Base = owner
    feature.Edges = [(int(e.sub[4:]), value, value) for e in entities]
    hide(owner)
    finish(doc, feature, f"The surface {kind}", "Knit the surfaces first: the edge must join two faces.")
    return _report(doc, feature, selected=described)


def create_shell(
    session, thickness: float, *, face_indices=None, outward=False, unit=None, converter=None
) -> dict:
    doc = session.require_doc("PART")
    wall = converter.to_mm(require_positive(thickness, "thickness"), unit)
    if not face_indices:
        return _closed_shell(session, doc, wall, outward)
    everything = selection.faces(doc)
    chosen = [selection.by_index(everything, i, "face") for i in face_indices]
    feature, body = _dress(session, doc, chosen, "PartDesign::Thickness", "Shell", "face")
    before = _volume(body)
    feature.Value = wall
    feature.Reversed = not outward
    for join in ("Intersection", "Arc"):
        set_enum(feature, "Join", join)
        doc.recompute()
        if feature.isValid():
            break
    finish(
        doc,
        feature,
        "The shell",
        "The wall must be thinner than half the thinnest section and any fillet radius.",
    )
    if not outward and _volume(body) >= before - _VOLUME_EPS:
        raise ToolError(
            "NULL_FEATURE",
            "The shell removed no material.",
            hint="Use a thinner wall; the part has no room for it.",
        )
    return _report(doc, feature, faces_removed=len(chosen))


def _closed_shell(session, doc, wall: float, outward: bool) -> dict:
    owners = selection.results(doc, sheets=False)
    if not owners:
        raise ToolError("NO_SOLID_BODY", "There is no solid to hollow.")
    active = session.active_body(doc, create=False)
    source = active if active in owners else owners[-1]
    offset = doc.addObject("Part::Offset", "Shell_Offset")
    offset.Source = source
    offset.Value = wall if outward else -wall
    offset.Join = "Intersection"
    finish(doc, offset, "The hollow", "The wall must be thinner than half the thinnest section.")
    if not offset.Shape.Solids:
        raise ToolError("FEATURE_FAILED", "The wall leaves no hollow inside.", hint="Use a thinner wall.")
    cut = doc.addObject("Part::Cut", "Shell")
    cut.Base, cut.Tool = (offset, source) if outward else (source, offset)
    hide(source)
    hide(offset)
    finish(doc, cut, "The hollow")
    return _report(doc, cut, faces_removed=0)


def create_rib(
    session,
    thickness: float,
    *,
    two_sided: bool = True,
    reverse_thickness: bool = False,
    reverse_material: bool = False,
    normal_to_sketch: bool = False,
    draft_angle: float = 0.0,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    wall = converter.to_mm(require_positive(thickness, "thickness"), unit)
    sketch = _profile(session, doc)
    body = _target_body(session, doc, sketch, needs_material=True)
    sketches.claim(session, doc, sketch, body)
    before = _volume(body)
    if normal_to_sketch:
        _thin_profile(session, doc, wall)
        profile = session.require_sketch(doc)
        feature = _add(body, "PartDesign::Pad", "Rib")
        feature.Profile = profile
        set_enum(feature, "Type", "UpToFirst")
        feature.Reversed = not reverse_material
        doc.recompute()
        if _no_change(feature, body, before):
            feature.Reversed = reverse_material
    else:
        profile = _rib_profile(session, doc, sketch, body, reverse_material)
        feature = _add(body, "PartDesign::Pad", "Rib")
        feature.Profile = profile
        set_enum(feature, "Type", "Length")
        feature.Length = wall
        if two_sided and hasattr(feature, "SideType"):
            set_enum(feature, "SideType", "Symmetric")
        elif two_sided:
            feature.Midplane = True
        feature.Reversed = bool(reverse_thickness) and not two_sided
    if draft_angle:
        feature.TaperAngle = -abs(float(draft_angle))
    hide(sketch)
    hide(profile)
    finish(doc, feature, "The rib", "The open profile must face walls it can grow into.")
    if _no_change(feature, body, before):
        raise ToolError("NULL_FEATURE", "The rib adds no material.", hint="Check the profile's plane.")
    session.set_open_sketch(doc, None)
    return _report(doc, feature)


def _rib_profile(session, doc, sketch, body, reverse_material: bool):
    """The region between an open profile and the walls it faces, as a closed sketch."""
    import Part

    inverse = sketch.getGlobalPlacement().inverse()
    wire = sketch.Shape.Wires[0].copy() if sketch.Shape.Wires else None
    if wire is None or wire.isClosed():
        raise ToolError(
            "PROFILE_NOT_OPEN", "A rib profile is an open line or curve.", hint="Draw one open chain."
        )
    wire.transformShape(inverse.toMatrix(), True)
    solid = body.Shape.copy()
    solid.transformShape(inverse.toMatrix(), True)
    reach = solid.BoundBox.DiagonalLength * 2 + wire.BoundBox.DiagonalLength
    edges = wire.OrderedEdges
    first, last = edges[0], edges[-1]
    points = [v.Point for v in wire.OrderedVertexes]
    head = _inward(first, points[0]) * -reach
    tail = _inward(last, points[-1]) * -reach
    chain = [Part.makeLine(points[0] + head, points[0]), *edges, Part.makeLine(points[-1], points[-1] + tail)]
    up = app().Vector(0, 0, 1)
    slab = Part.makePlane(4 * reach, 4 * reach, solid.BoundBox.Center - app().Vector(2 * reach, 2 * reach, 0))
    slab.translate(app().Vector(0, 0, -slab.BoundBox.ZMin))
    pieces, _ = slab.generalFuse([Part.Wire(Part.__sortEdges__(chain))], 1e-6)
    middle = edges[len(edges) // 2]
    centre = middle.valueAt(sum(middle.ParameterRange) / 2)
    normal = up.cross(middle.tangentAt(sum(middle.ParameterRange) / 2)).normalize()
    region = None
    for sign in (-1, 1) if reverse_material else (1, -1):
        probe = centre + normal * sign * min(0.01, wire.Length / 1000)
        half = next((f for f in pieces.Faces if f.isInside(probe, 1e-7, True)), None)
        if half is None:
            continue
        void = half.cut(solid)
        for face in void.Faces:
            box = face.BoundBox
            bounded = max(box.XLength, box.YLength) < reach
            if bounded and face.distToShape(Part.Vertex(probe))[0] < 1e-6:
                region = face
        if region is not None:
            break
    if region is None:
        raise ToolError(
            "FEATURE_FAILED",
            "The rib profile does not close off a pocket against the walls on either side.",
            hint="Extend the profile towards two walls of the part, on a plane that cuts through them.",
        )
    outline = _new_like(session, doc, sketch, f"{sketch.Label}_Region")
    for edge in region.OuterWire.Edges:
        outline.addGeometry(_curve_2d(edge), False)
    _join(outline)
    doc.recompute()
    return outline


def _inward(edge, point):
    """The unit tangent at the end of ``edge`` at ``point``, pointing along the edge."""
    first, last = edge.ParameterRange
    if edge.valueAt(first).distanceToPoint(point) <= edge.valueAt(last).distanceToPoint(point):
        return edge.tangentAt(first)
    return edge.tangentAt(last) * -1


def create_hole(
    session,
    face_index: int,
    position,
    diameter: float,
    *,
    depth=None,
    through_all=False,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    size = converter.to_mm(require_positive(diameter, "diameter"), unit)
    if not through_all and depth is None:
        raise ToolError("MISSING_PARAMETER", "Give depth or through_all=true.")
    face = selection.by_index(selection.faces(doc), face_index, "face")
    sketch, body = hole_sketch(session, doc, face, [converter.points_to_mm(position, unit)], size)
    feature = _add(body, "PartDesign::Hole", "Hole")
    feature.Profile = sketch
    feature.Diameter = size
    set_enum(feature, "DepthType", "ThroughAll" if through_all else "Dimension")
    if not through_all:
        feature.Depth = converter.to_mm(require_positive(depth, "depth"), unit)
    set_enum(feature, "DrillPoint", "Flat")
    finish_hole(doc, feature, body)
    return _report(doc, feature, diameter_mm=size)


def hole_sketch(session, doc, face, points: list, diameter: float):
    """A sketch with one circle per hole centre on ``face``; returns ``(sketch, body)``."""
    import Part

    shape = face.shape
    if shape.Surface.TypeId != "Part::GeomPlane":
        raise ToolError(
            "FACE_NOT_PLANAR", f"Face {face.index} is not flat.", hint="Pick a planar face for the hole."
        )
    body = wrap(session, doc, face.obj)
    support = (body.Tip, face.sub)
    placement = sketches.frame_for(selection.normal_at(shape, shape.CenterOfMass), shape.CenterOfMass)
    sketch = doc.addObject("Sketcher::SketchObject", "Hole_Positions")
    body.addObject(sketch)
    sketches.attach(sketch, support, placement)
    inverse = placement.inverse()
    builder = sketches._Builder(sketch, 1.0)
    for point in points:
        world = vector(point)
        if shape.distToShape(Part.Vertex(world))[0] > max(1.0, diameter):
            raise ToolError(
                "POSITION_OFF_FACE",
                f"[{world.x:g}, {world.y:g}, {world.z:g}] mm is not on face {face.index}.",
                hint="Positions are model coordinates on the face; analyze_model(faces) shows a point on it.",
            )
        local = inverse.multVec(world)
        builder.add_circle({"cx": local.x, "cy": local.y, "radius": diameter / 2}, False)
    builder.apply()
    hide(sketch)
    return sketch, body


def finish_hole(doc, feature, body) -> None:
    before = _volume(feature.BaseFeature) if feature.BaseFeature is not None else math.inf
    doc.recompute()
    if feature.isValid() and _volume(body) >= before - _VOLUME_EPS:
        feature.Reversed = not feature.Reversed
    finish(doc, feature, "The hole", "Check the position, size and depth.")
    if _volume(body) >= before - _VOLUME_EPS:
        raise ToolError(
            "NULL_FEATURE", "The hole removes no material.", hint="Check the face and the position."
        )


# ---------------------------------------------------------------------------
# patterns
# ---------------------------------------------------------------------------


def _axis_reference(doc, body, name: str):
    key = str(name).strip().upper().lstrip("+-")
    if key in ("X", "Y", "Z"):
        return (sketches.origin_plane(body, f"{key}_Axis"), [""])
    found = require_object(doc, name, "axis")
    if is_type(found, "PartDesign::Line", "Part::DatumLine", "App::Line"):
        return (found, [""])
    shape = getattr(found, "Shape", None)
    if shape is not None and len(shape.Edges) == 1:
        return (found, ["Edge1"])
    raise ToolError(
        "AXIS_NOT_FOUND", f"'{name}' is not an axis.", hint="Create one with add_reference_geometry."
    )


def create_pattern(
    session,
    pattern_type: str,
    *,
    features: list,
    count: int = 2,
    spacing=None,
    direction: str = "X",
    flip: bool = False,
    count2: int = 1,
    spacing2=None,
    axis=None,
    angle: float = 90.0,
    equal_spacing: bool = True,
    plane: str = "right",
    geometry_pattern: bool = False,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    kind = one_of(pattern_type, "pattern_type", {"linear", "circular", "mirror"})
    if not features:
        raise ToolError("MISSING_PARAMETER", "features_list needs at least one feature name.")
    seeds = [require_object(doc, name) for name in features]
    step = converter.to_mm(spacing, unit) if spacing is not None else None
    step2 = converter.to_mm(spacing2, unit) if spacing2 is not None else None
    if kind != "mirror" and int(count) < 2 and int(count2) < 2:
        raise ToolError("INVALID_PARAMETER", "count includes the original, so it must be 2 or more.")
    if kind == "linear" and not step:
        raise ToolError("MISSING_PARAMETER", "A linear pattern needs spacing.")
    settings = {
        "kind": kind, "count": int(count), "step": step, "direction": direction, "flip": flip,
        "count2": int(count2), "step2": step2 or step, "axis": axis, "angle": float(angle),
        "equal": equal_spacing, "plane": plane,
    }  # fmt: skip
    body = body_of(seeds[0])
    if body is None or not all(is_type(s, "PartDesign::Feature") for s in seeds):
        feature = _part_pattern(doc, seeds, settings)
    else:
        feature = _body_pattern(session, doc, body, seeds, settings)
    return _report(doc, feature, pattern_type=kind, instances=settings["count"] * max(1, settings["count2"]))


def _body_pattern(session, doc, body, seeds: list, s: dict):
    if any(body_of(seed) is not body for seed in seeds):
        raise ToolError(
            "SELECTION_SPANS_BODIES", "The features are in different bodies.", hint="Pattern per body."
        )
    patterns = [seed for seed in seeds if is_type(seed, "PartDesign::Transformed") and seed.Originals]
    if patterns and len(seeds) > 1:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"'{patterns[0].Label}' is a pattern itself, so it cannot be patterned together with other features.",
            hint="Pattern it on its own, or pattern the original features instead.",
        )
    before = _volume(body)
    if patterns:
        feature = _pattern_of_pattern(doc, body, patterns[0], s)
    else:
        feature = _add(body, "PartDesign::" + _PATTERNS[s["kind"]], _PATTERNS[s["kind"]])
        whole = any(is_type(seed, "PartDesign::DressUp", "PartDesign::Transformed") for seed in seeds)
        if whole and hasattr(feature, "TransformMode"):
            set_enum(feature, "TransformMode", "Whole shape")
        else:
            feature.Originals = seeds
        _set_pattern(doc, body, feature, s)
    finish(doc, feature, "The pattern", "Copies must touch the body; check count, spacing and direction.")
    if _no_change(feature, body, before):
        raise ToolError("NULL_FEATURE", "The pattern changes nothing.", hint="Its copies land off the part.")
    return feature


_PATTERNS = {"linear": "LinearPattern", "circular": "PolarPattern", "mirror": "Mirrored"}
#: Settings of a pattern: links and choices are copied, numbers stay linked by expression.
_PATTERN_LINKS = ("Direction", "Direction2", "Axis", "MirrorPlane", "Mode", "Mode2", "Reversed", "Reversed2")
_PATTERN_NUMBERS = (
    "Length",
    "Offset",
    "Occurrences",
    "Length2",
    "Offset2",
    "Occurrences2",
    "Angle",
    "Factor",
)


def _set_pattern(doc, body, feature, s: dict) -> None:
    if s["kind"] == "linear":
        _linear(doc, body, feature, s)
    elif s["kind"] == "circular":
        _circular(doc, body, feature, s)
    else:
        feature.MirrorPlane = _mirror_plane(doc, body, s["plane"])


def _pattern_of_pattern(doc, body, seed, s: dict):
    """FreeCAD repeats only features with a tool shape, so the seed's own steps come first."""
    steps = list(seed.Transformations) if is_type(seed, "PartDesign::MultiTransform") else [seed]
    copies = []
    for step in steps:
        copy = doc.addObject(step.TypeId, f"{step.Name}_Step")
        body.addObject(copy)
        for name in _PATTERN_LINKS:
            if name in step.PropertiesList:
                setattr(copy, name, getattr(step, name))
        for name in _PATTERN_NUMBERS:
            if name in step.PropertiesList:
                setattr(copy, name, getattr(step, name))
                copy.setExpression(name, f"{step.Name}.{name}")
        copies.append(copy)
    new = doc.addObject("PartDesign::" + _PATTERNS[s["kind"]], _PATTERNS[s["kind"]] + "_Step")
    body.addObject(new)
    _set_pattern(doc, body, new, s)
    feature = _add(body, "PartDesign::MultiTransform", "MultiTransform")
    feature.Originals = seed.Originals
    feature.Transformations = [*copies, new]
    for helper in [*copies, new]:
        hide(helper)
    return feature


def _linear(doc, body, feature, s: dict) -> None:
    feature.Direction = _axis_reference(doc, body, s["direction"])
    feature.Reversed = bool(s["flip"]) != str(s["direction"]).startswith("-")
    feature.Occurrences = max(1, s["count"])
    feature.Length = s["step"] * max(1, s["count"] - 1)
    if s["count2"] > 1:
        if not hasattr(feature, "Direction2"):
            raise ToolError("UNSUPPORTED_CAPABILITY", "Two-direction patterns need FreeCAD 1.1 or later.")
        second = {"X": "Y", "Y": "X", "Z": "X"}.get(str(s["direction"]).upper().lstrip("+-"), "Y")
        feature.Direction2 = _axis_reference(doc, body, second)
        feature.Occurrences2 = s["count2"]
        feature.Length2 = s["step2"] * (s["count2"] - 1)


def _circular(doc, body, feature, s: dict) -> None:
    if not s["axis"]:
        raise ToolError(
            "MISSING_PARAMETER",
            "A circular pattern needs axis.",
            hint="Use X, Y, Z or a reference axis' name.",
        )
    feature.Axis = _axis_reference(doc, body, s["axis"])
    feature.Occurrences = s["count"]
    total = s["angle"] if s["equal"] else s["angle"] * (s["count"] - 1)
    feature.Reversed = bool(s["flip"]) != (total < 0)
    total = abs(total)
    if s["equal"] or total < 360:
        feature.Angle = min(total, 360.0)
    else:
        set_enum(feature, "Mode", "Spacing")
        feature.Offset = abs(s["angle"])


def _mirror_plane(doc, body, name: str):
    role = sketches.standard_plane(name)
    if role:
        return (sketches.origin_plane(body, role), [""])
    found = require_object(doc, name, "plane")
    if sketches._is_datum(found):
        return (found, [""])
    return (found, ["Face1"])


def _part_pattern(doc, seeds: list, s: dict):
    """Patterns of whole objects outside a body: weldment members, surfaces, imports."""
    fc = app()
    seed = seeds[0]
    if len(seeds) > 1:
        fused = doc.addObject("Part::Compound", "Pattern_Seed")
        fused.Links = seeds
        doc.recompute()
        seed = fused
    if s["kind"] == "mirror":
        placement, _ = sketches.plane_placement(doc, s["plane"])
        mirror = doc.addObject("Part::Mirroring", "Mirrored")
        mirror.Source = seed
        mirror.Base = placement.Base
        mirror.Normal = placement.Rotation.multVec(fc.Vector(0, 0, 1))
        both = doc.addObject("Part::Compound", "Mirror")
        doc.recompute()
        both.Links = [seed, mirror]
        hide(seed), hide(mirror)
        finish(doc, both, "The mirror")
        return both
    import Draft

    if s["kind"] == "linear":
        step, step2 = _direction(s["direction"]) * s["step"], fc.Vector()
        if s["flip"]:
            step = step * -1
        if s["count2"] > 1:
            step2 = (fc.Vector(0, 1, 0) if abs(step.x) > 0 else fc.Vector(1, 0, 0)) * s["step2"]
        array = Draft.make_ortho_array(
            seed, v_x=step, v_y=step2, v_z=fc.Vector(0, 0, 1), n_x=s["count"], n_y=max(1, s["count2"]), n_z=1,
            use_link=False,
        )  # fmt: skip
    else:
        centre, along = _axis_line_of(doc, s["axis"])
        total = s["angle"] if s["equal"] else s["angle"] * (s["count"] - 1)
        array = Draft.make_polar_array(seed, number=s["count"], angle=total, center=centre, use_link=False)
        array.Axis = along
    hide(seed)
    finish(doc, array, "The pattern")
    return array


def _direction(name: str):
    fc = app()
    axes = {"X": fc.Vector(1, 0, 0), "Y": fc.Vector(0, 1, 0), "Z": fc.Vector(0, 0, 1)}
    text = str(name).strip().upper()
    if text.lstrip("+-") not in axes:
        raise ToolError("INVALID_PARAMETER", f"direction {name!r} is not X, Y or Z.")
    return axes[text.lstrip("+-")] * (-1 if text.startswith("-") else 1)


def _axis_line_of(doc, name):
    """``(point, direction)`` of a named axis, or X/Y/Z through the origin."""
    fc = app()
    if str(name or "").strip().upper().lstrip("+-") in ("X", "Y", "Z"):
        return fc.Vector(), _direction(name)
    found = require_object(doc, require(name, "axis"), "axis")
    if is_type(found, "PartDesign::Line", "Part::DatumLine", "App::Line"):
        placement = found.getGlobalPlacement()
        return placement.Base, placement.Rotation.multVec(fc.Vector(0, 0, 1))
    edge = found.Shape.Edges[0]
    a, b = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
    return a, (b - a).normalize()


# ---------------------------------------------------------------------------
# material
# ---------------------------------------------------------------------------


def materials() -> dict:
    import Materials

    return {m.Name: m for m in Materials.MaterialManager().Materials.values()}


def find_material(material: str, library: str = ""):
    """A material card by name, whatever the case."""
    known = materials()
    wanted = str(material).strip()
    found = known.get(wanted) or next((m for n, m in known.items() if n.lower() == wanted.lower()), None)
    if found is None:
        import difflib

        words = wanted.lower().replace("-", " ").split()
        near = [n for n in known if n.lower().startswith(wanted.lower())]
        near += difflib.get_close_matches(wanted, list(known), 6, 0.6)
        near += [n for n in known if any(w in n.lower() for w in words if len(w) > 2)]
        raise ToolError(
            "MATERIAL_NOT_FOUND",
            f"There is no material named '{material}'.",
            hint="Use an exact FreeCAD material name; details lists the closest.",
            details={"suggestions": list(dict.fromkeys(near))[:10]},
        )
    if library and found.LibraryName.lower() != library.lower():
        raise ToolError(
            "MATERIAL_NOT_FOUND", f"'{found.Name}' is in library '{found.LibraryName}', not '{library}'."
        )
    return found


def set_material(session, material: str, library: str = "", configuration: str = "") -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    found = find_material(material, library)
    targets = selection.results(doc)
    if not targets:
        raise ToolError("NO_SOLID_BODY", "There is no body to give a material.")
    for obj in targets:
        obj.ShapeMaterial = found
    doc.recompute()
    out = {"material": found.Name, "library": found.LibraryName, "bodies": [o.Label for o in targets]}
    density = density_of(targets[0])
    if density:
        out["density_kg_m3"] = density
        out["mass_kg"] = round(sum(o.Shape.Volume for o in targets) * 1e-9 * density, 9)
    return out


def density_of(obj) -> float | None:
    """Density in kg/m3, when the object's material defines one."""
    material = getattr(obj, "ShapeMaterial", None)
    try:
        if material is None or material.Name == "Default" or not material.hasPhysicalProperty("Density"):
            return None
        quantity = material.getPhysicalValue("Density")
        return round(float(quantity.getValueAs("kg/m^3")), 6) if quantity is not None else None
    except Exception:  # noqa: BLE001 - a material without a usable density
        return None


# ---------------------------------------------------------------------------
# dimensions
# ---------------------------------------------------------------------------

#: Properties that are a feature's driving dimensions, in the order D1, D2, ... counts them.
DIMENSION_PROPERTIES = (
    "Length", "Length2", "Angle", "Angle2", "Radius", "Size", "Size2", "Value", "Diameter", "Depth", "HoleCutDiameter",
    "HoleCutDepth", "HoleCutCountersinkAngle", "Offset", "Offset2", "TaperAngle", "Occurrences", "Occurrences2",
    "Radius1", "Radius2", "Height", "Width", "Pitch", "Turns", "thickness", "radius", "length", "angle", "gap1", "gap2",
    "Distance", "Thickness", "Circumradius", "Polygon", "NumberOfTeeth", "Modules", "PressureAngle", "RollerDiameter",
)  # fmt: skip


#: Only meaningful when a feature grows both ways.
_SECOND_SIDE = {"Length2", "Angle2", "Offset2"}


def dimension_host(obj):
    """The object that carries a feature's dimensions. A pattern of a pattern keeps them on its last step."""
    if is_type(obj, "PartDesign::MultiTransform") and obj.Transformations:
        return obj.Transformations[-1]
    return obj


def dimensions_of(obj) -> list[dict]:
    """Every driving dimension: ``name`` (``Length@Base``), alias (``D1@Base``), value, unit."""
    host = dimension_host(obj)
    if host is not obj:
        label = f"@{obj.Label}"
        return [
            {**e, "name": e["name"].split("@")[0] + label, "alias": e["alias"].split("@")[0] + label}
            for e in dimensions_of(host)
        ]
    out = []
    if getattr(obj, "McpMate", ""):
        from .mates import given_value

        record = json.loads(obj.McpMate)
        if record["type"] in ("distance", "angle"):
            name, value = record["type"].capitalize(), given_value(record)
            out.append(_dimension_entry(obj, name, value, name == "Angle", "McpMate"))
    elif is_type(obj, "Sketcher::SketchObject"):
        for i, constraint in enumerate(obj.Constraints):
            if constraint.Type not in (
                "Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle",
            ) or not constraint.Driving:  # fmt: skip
                continue
            angular = constraint.Type == "Angle"
            value = math.degrees(constraint.Value) if angular else constraint.Value
            name = constraint.Name or f"Constraint{i + 1}"
            out.append(_dimension_entry(obj, name, value, angular, f"Constraints[{i}]"))
    else:
        out = _property_dimensions(obj)
    for i, entry in enumerate(out, start=1):
        entry["alias"] = f"D{i}@{obj.Label}"
    expressions = {p.lstrip("."): e for p, e in obj.ExpressionEngine}
    for entry in out:
        key = entry["path"] if entry["path"] in expressions else f"Constraints.{entry['name'].split('@')[0]}"
        if key in expressions:
            entry["expression"] = expressions[key]
    return out


def _property_dimensions(obj) -> list[dict]:
    out = []
    for name in DIMENSION_PROPERTIES:
        if name not in obj.PropertiesList or "Hidden" in obj.getEditorMode(name):
            continue
        if name in _SECOND_SIDE and getattr(obj, "SideType", "Two sides") != "Two sides":
            continue
        kind = obj.getTypeIdOfProperty(name)
        value = getattr(obj, name)
        if not getattr(value, "Value", value):
            continue  # an unused option, such as a zero offset or taper
        if kind.endswith(("Integer", "IntegerConstraint")):
            out.append({"name": f"{name}@{obj.Label}", "value": int(value), "unit": "count", "path": name})
        elif hasattr(value, "Value"):
            angular = kind.endswith("Angle")
            out.append(_dimension_entry(obj, name, value.Value, angular, name))
        elif isinstance(value, float):
            out.append(_dimension_entry(obj, name, value, False, name))
    return out


def _dimension_entry(obj, name: str, value: float, angular: bool, path: str) -> dict:
    return {
        "name": f"{name}@{obj.Label}",
        "value": round(value, 9),
        "unit": "deg" if angular else "mm",
        "path": path,
    }


def modify_dimension(
    session, name: str, value: float, *, is_angle: bool = False, unit=None, converter=None
) -> dict:
    doc = session.active_doc()
    dimension, _, owner = str(name).partition("@")
    if not owner:
        raise ToolError(
            "INVALID_PARAMETER",
            f"'{name}' is not a dimension name.",
            hint="Names look like Length@Base_Plate or D1@Base_Sketch; analyze_model(features) lists them.",
        )
    owner = owner.split("@")[0]
    obj = require_object(doc, owner)
    entries = dimensions_of(obj)
    entry = next(
        (e for e in entries if dimension in (e["name"].split("@")[0], e["alias"].split("@")[0])), None
    )
    if entry is None:
        raise ToolError(
            "DIMENSION_NOT_FOUND",
            f"'{obj.Label}' has no dimension '{dimension}'.",
            hint="Its dimensions: " + (", ".join(e["name"] for e in entries) or "none") + ".",
        )
    angular = is_angle or entry["unit"] == "deg"
    wanted = float(value) if angular or entry["unit"] == "count" else converter.to_mm(value, unit)
    old = entry["value"]
    if entry.get("expression"):
        raise ToolError(
            "DIMENSION_DRIVEN",
            f"{entry['name']} is driven by the expression {entry['expression']}.",
            hint="Change the parameter instead: parameters(action='set', values={...}).",
        )
    if entry["path"] == "McpMate":
        from .mates import modify

        obj = require_object(doc, modify(session, obj, {"value": wanted}, "mm", converter)["mate"])
    else:
        _write_dimension(dimension_host(obj), entry, wanted, angular)
    rebuild(doc)
    problems = errors_in(doc)
    if problems:
        raise ToolError(
            "REBUILD_FAILED",
            f"{entry['name']} = {value} breaks {', '.join(p['feature'] for p in problems[:5])}.",
            hint="The value was rolled back. Try one closer to the old value.",
            details={"errors": problems, "previous": old},
        )
    effective = next(e["value"] for e in dimensions_of(obj) if e["name"] == entry["name"])
    out = {
        "dimension": entry["name"],
        "value": effective,
        "unit": entry["unit"],
        "previous": old,
        "clamped": abs(effective - wanted) > 1e-6 * max(1.0, abs(wanted)),
    }
    if session.doc_type(doc) == "PART":
        out["body"] = selection.body_summary(doc)
    return out


def _write_dimension(obj, entry: dict, wanted: float, angular: bool) -> None:
    path = entry["path"]
    if not path.startswith("Constraints["):
        setattr(obj, path, int(wanted) if entry["unit"] == "count" else wanted)
        return
    index = int(path[len("Constraints[") : -1])
    try:
        obj.setDatum(index, math.radians(wanted) if angular else wanted)
    except ValueError as exc:
        raise ToolError(
            "CONSTRAINT_FAILED",
            f"{entry['name']} cannot be {wanted:g}: {exc}.",
            hint="Other dimensions conflict.",
        ) from None


# ---------------------------------------------------------------------------
# edit
# ---------------------------------------------------------------------------

ACTIONS = ("suppress", "unsuppress", "delete", "rename", "rollback_to", "rollback_end", "inspect", "modify")


def edit_feature(
    session, action: str, *, feature=None, new_name=None, parameters=None, unit=None, converter=None
) -> dict:
    from . import definitions

    doc = session.active_doc()
    kind = one_of(action, "action", set(ACTIONS))
    if kind == "rollback_end":
        for body in session.bodies(doc):
            solids = [o for o in body.Group if is_type(o, "PartDesign::Feature")]
            if solids:
                body.Tip = solids[-1]
        rebuild(doc)
        return {"action": kind, "body": selection.body_summary(doc)}
    obj = require_object(doc, require(feature, "feature"))
    if session.doc_type(doc) == "ASSEMBLY" and kind in (
        "inspect",
        "modify",
        "delete",
        "suppress",
        "unsuppress",
    ):
        from .assemblies import edit

        done = edit(session, kind, obj, parameters, unit, converter)
        if done is not None:
            return done
    if kind == "inspect":
        return {"action": kind, **definitions.inspect(session, obj)}
    if kind == "modify":
        require(parameters, "parameters", "Pass the names edit_feature(action='inspect') reports.")
        changed = definitions.modify(session, obj, parameters, unit, converter)
        return {"action": kind, "feature": obj.Label, "changed": changed, "body": selection.body_summary(doc)}
    if kind == "rename":
        require(new_name, "new_name")
        if find_object(doc, new_name) not in (None, obj):
            raise ToolError(
                "FEATURE_NAME_COLLISION", f"'{new_name}' already exists.", hint="Choose another name."
            )
        old, obj.Label = obj.Label, str(new_name)
        return {"action": kind, "feature": obj.Label, "previous": old}
    if kind == "delete":
        label = obj.Label
        _delete(doc, obj)
        return _after_edit(doc, kind, label)
    if kind == "rollback_to":
        return _rollback(doc, obj)
    _suppress(doc, obj, kind == "suppress")
    return _after_edit(doc, kind, obj.Label)


def _after_edit(doc, action: str, label: str) -> dict:
    rebuild(doc)
    out = {"action": action, "feature": label, "body": selection.body_summary(doc)}
    problems = errors_in(doc)
    if problems:
        out["feature_errors"] = problems
    return out


def _delete(doc, obj) -> None:
    body = body_of(obj)
    if is_type(obj, "PartDesign::Body", "Assembly::AssemblyObject"):
        obj.removeObjectsFromDocument()
    elif body is not None:
        body.removeObject(obj)  # reconnects the features around it
    steps = list(obj.Transformations) if is_type(obj, "PartDesign::MultiTransform") else []
    doc.removeObject(obj.Name)
    for step in steps:
        doc.removeObject(step.Name)


def _suppress(doc, obj, state: bool) -> None:
    if "Suppressed" in obj.PropertiesList:
        obj.Suppressed = state
        return
    if (
        is_type(obj, "PartDesign::Body", "App::Link", "Part::Feature")
        and "SuppressedByMcp" not in obj.PropertiesList
    ):
        obj.addProperty(
            "App::PropertyBool", "SuppressedByMcp", "MCP", "Left out of the model by edit_feature"
        )
    if "SuppressedByMcp" not in obj.PropertiesList:
        raise ToolError("UNSUPPORTED_CAPABILITY", f"FreeCAD cannot suppress a {obj.TypeId}.")
    consumers = [u for u in obj.InList if is_type(u, "Part::Feature") and body_of(u) is None]
    if consumers and state:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"'{obj.Label}' is an input to {consumers[0].Label}, and FreeCAD can only suppress body features.",
            hint="Suppress the feature that uses it, or delete it.",
        )
    obj.SuppressedByMcp = state
    obj.Visibility = not state


def _rollback(doc, obj) -> dict:
    body = body_of(obj)
    if body is None:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "Only features inside a body can be rolled back to.",
            hint="Suppress it instead.",
        )
    solids = [o for o in body.Group if is_type(o, "PartDesign::Feature")]
    earlier = solids[: solids.index(obj)] if obj in solids else []
    if not earlier:
        raise ToolError("INVALID_PARAMETER", f"Nothing comes before '{obj.Label}' in {body.Label}.")
    body.Tip = earlier[-1]
    rebuild(doc)
    return {
        "action": "rollback_to",
        "feature": obj.Label,
        "tip": body.Tip.Label,
        "body": selection.body_summary(doc),
    }


def add_reference_geometry(session, geometry_type: str, *, converter=None, **kwargs) -> dict:
    from . import refgeom

    return refgeom.add_reference_geometry(session, geometry_type, converter=converter, **kwargs)
