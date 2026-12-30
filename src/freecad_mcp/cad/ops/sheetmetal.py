"""Sheet metal, built with the SheetMetal add-on's own features.

Every wall is one add-on feature with editable length, angle and radius, and the add-on's
unfolder makes the flat pattern. A flange rises on the side of the edge that is picked:
an edge of the top face bends up, one of the bottom face bends down; ``flip`` reverses it.
"""

from __future__ import annotations

import json
import math
import os

from ...util.result import ToolError, one_of, require_positive
from .. import selection
from ..options import parse_options
from ..session import app, body_of, find_object, hide, is_type, mark_helper, vector
from ..window import provide
from . import features, sketches
from .addins import require_addon
from .profiles import solid_from_file

FEATURE_TYPES = (
    "base_flange", "edge_flange", "edge_flange_sketch", "edge_flange_finish", "sketched_bend", "flat_pattern",
    "fold", "hem", "miter_flange", "swept_flange", "tab_and_slot", "forming_tool", "vent",
)  # fmt: skip
POSITIONS = (
    "material_inside",
    "material_outside",
    "bend_outside",
    "centerline",
    "bend_sharp",
    "bend_tangent",
)
HEM_TYPES = ("open", "closed", "tear_drop", "rolled", "double")

ADDON = "sheetmetal"
#: Air between the layers of a closed hem. Layers that touch would merge into one solid.
_CLOSED_GAP = 0.05
_FLANGE = "McpFlange"


def _module(name: str):
    return require_addon(ADDON, name, "Sheet metal")


def _fail(message: str, hint: str = "", **details) -> ToolError:
    return ToolError("SHEET_METAL_FAILED", message, hint=hint, details=details)


# ---------------------------------------------------------------------------
# shared: the sheet, its edges, and creating a feature
# ---------------------------------------------------------------------------


def _sheet(body) -> dict:
    """Thickness, bend radius and K-factor the body was started with (empty if unknown)."""
    for obj in body.Group:
        if "SheetKFactor" in obj.PropertiesList:
            return {"thickness": obj.Thickness.Value, "radius": obj.Radius.Value, "k": obj.SheetKFactor}
    return {}


class _Edge:
    """A sheet edge to bend at, with the directions that matter there."""

    def __init__(self, entity):
        tools = _module("SheetMetalTools")
        shape, edge = entity.obj.Shape, entity.shape
        try:
            face, self.thickness, into = tools.smGetFaceByEdge(edge, shape)
        except Exception:
            face = into = None
        if face is None or not into or edge.Curve.TypeId != "Part::GeomLine":
            raise _fail(
                f"Edge {entity.index} cannot carry a bend.",
                "Pick a straight outer edge of the sheet's large face, not an edge across its thickness.",
            )
        self.entity = entity
        self.start, self.end = (edge.valueAt(p) for p in edge.ParameterRange)
        self.middle = (self.start + self.end) * 0.5
        self.along = (self.end - self.start).normalize()
        self.outward = selection.normal_at(face, selection.interior_point(face))
        self.up = app().Vector(into).normalize() * -1  # away from the sheet, on the picked side
        self.length = edge.Length

    def at(self, outward: float, up: float):
        return self.middle + self.outward * outward + self.up * up


def _edges(session, doc, edge_indices, edge_index, edge_point, converter, unit) -> tuple[list[_Edge], object]:
    """The picked edges and the body that owns them."""
    everything = selection.edges(doc)
    numbers = list(edge_indices or []) or ([edge_index] if edge_index is not None else [])
    if not numbers and edge_point:
        import Part

        vertex = Part.Vertex(vector(converter.points_to_mm(edge_point, unit)))
        near = [e.index for e in everything if e.shape.distToShape(vertex)[0] < 1e-3]
        if len(near) != 1:
            raise ToolError(
                "EDGE_NOT_FOUND",
                f"{len(near)} edges pass through {edge_point}; exactly one is needed.",
                hint="Use edge_index from analyze_model(analysis_type='edges').",
            )
        numbers = near
    if not numbers:
        raise ToolError(
            "MISSING_PARAMETER",
            "This needs the sheet edge(s): edge_index, edge_indices or edge_point.",
            hint="analyze_model(analysis_type='edges') lists them.",
        )
    chosen = [selection.by_index(everything, n, "edge") for n in numbers]
    owner = features._one_object(chosen, "edge")
    return [_Edge(e) for e in chosen], features.wrap(session, doc, owner)


def _create(doc, body, module_name: str, view: str, name: str, build):
    """An add-on feature in ``body``; ``build(module, obj)`` sets it up."""
    module = _module(module_name)
    obj = doc.addObject("PartDesign::FeaturePython", name)
    build(module, obj)
    provide(obj, module_name, view)
    body.addObject(obj)
    body.Tip = obj
    return obj


def _finish(doc, obj, what: str, hint: str = "") -> None:
    features.finish(doc, obj, what, hint)
    shape = obj.Shape
    if shape.isNull() or not shape.Solids or not shape.isValid():
        raise _fail(f"{what} does not give a valid sheet.", hint or "Check the sizes against the sheet.")
    base = getattr(obj, "baseObject", None)
    if base and "UnfoldSketches" not in obj.PropertiesList and len(shape.Solids) > len(base[0].Shape.Solids):
        raise _fail(f"{what} leaves loose pieces that do not touch the sheet.", hint)


def _setback(radius: float, thickness: float, angle: float) -> float:
    return (radius + thickness) * math.tan(math.radians(min(angle, 179.0) / 2))


def _offset(
    position: str, angle: float, radius: float, thickness: float, k: float, outer: bool = True
) -> str:
    """Where the bend starts, as an expression of the wall's own radius and angle.

    ``outer`` says whether the reference line is the wall's outer or its inner face.
    """
    reach = f"(radius + {thickness:.9g} mm)" if outer else "radius"
    if position == "bend_outside":
        return ""
    if position == "bend_sharp" or (position == "material_inside" and angle <= 90):
        return f"-{reach} * tan(angle / 2)"
    if position == "material_outside":
        return "-radius * tan(angle / 2)" if angle <= 90 else "-radius"
    if position == "centerline":
        return f"-(radius + {k * thickness:.9g} mm) * angle / 1 rad / 2"
    return f"-{reach}"


def _wall(doc, body, edges: list, s: dict, name: str):
    """One bend and wall on ``edges`` (``(object, sub-names)``)."""

    def build(module, obj):
        module.SMBendWall(obj, *edges)
        obj.radius, obj.angle, obj.length = s["radius"], s["angle"], s["length"]
        obj.invert, obj.kfactor = s["invert"], s["k"]
        obj.gap1, obj.gap2 = s.get("gaps", (0.0, 0.0))
        obj.extend1, obj.extend2 = s.get("extends", (0.0, 0.0))
        obj.AutoMiter, obj.unfold = True, False
        if s.get("miter_gap"):
            obj.minGap = s["miter_gap"]
        obj.LengthSpec = s["spec"] if 0 < s["angle"] < 175 else "Leg"
        expression = _offset(
            s["position"], s["angle"], s["radius"], s["thickness"], s["k"], s.get("outer", True)
        )
        obj.BendType = "Offset" if expression else "Material Outside"
        if expression and s["angle"] > 0:
            obj.setExpression("offset", expression)

    return _create(doc, body, "SheetMetalCmd", "SMViewProviderTree", name, build)


def _bend_settings(body, edges: list[_Edge], bend_radius, use_default, converter, unit) -> dict:
    sheet = _sheet(body)
    thickness = edges[0].thickness if edges else sheet.get("thickness")
    radius = converter.to_mm(bend_radius, unit) if bend_radius and not use_default else None
    return {
        "thickness": thickness,
        "radius": radius or sheet.get("radius") or thickness,
        "k": sheet.get("k", 0.5),
    }


# ---------------------------------------------------------------------------
# base flange
# ---------------------------------------------------------------------------


def _base_flange(session, doc, a: dict) -> dict:
    sketch = features._profile(session, doc)
    owner = body_of(sketch)
    if owner is not None and _sheet(owner) and features._has_material(owner) and _extends(sketch, owner):
        return _tab(session, doc, sketch, owner)
    thickness = a["length"](
        require_positive(a["thickness"], "thickness", hint="The sheet thickness, e.g. 2.")
    )
    radius = a["length"](a["bend_radius"]) if a["bend_radius"] else thickness
    k_factor = float(a["k_factor"])
    if not 0 < k_factor <= 1:
        raise ToolError("INVALID_PARAMETER", f"k_factor={k_factor:g} must lie between 0 and 1.")
    wires = sketch.Shape.Wires
    closed = all(w.isClosed() for w in wires)
    if not closed and (len(wires) != 1 or not a["flange_length"]):
        raise ToolError(
            "PROFILE_NOT_CLOSED",
            "A base flange needs a closed blank outline, or one open section plus flange_length (its width).",
            hint="Close the outline, or pass flange_length.",
        )
    if owner is None or features._has_material(owner):
        owner = session.new_body(doc)
    sketches.claim(session, doc, sketch, owner)
    session.set_active_body(doc, owner)

    def build(module, obj):
        module.SMBaseBend(obj, sketch)
        obj.Thickness, obj.Radius = thickness, radius
        obj.Length = a["length"](a["flange_length"]) if a["flange_length"] else 100.0
        obj.MidPlane, obj.Reverse = bool(a["symmetric_thickness"]), bool(a["reverse_thickness"])
        obj.addProperty("App::PropertyFloat", "SheetKFactor", "Parameters", "K-factor of the sheet's bends")
        obj.SheetKFactor = k_factor

    obj = _create(doc, owner, "SheetMetalBaseCmd", "SMBaseViewProvider", "Base_Flange", build)
    hide(sketch)
    _finish(
        doc, obj, "The base flange", "Corners of an open section need straight legs longer than the bend."
    )
    if closed and not a["symmetric_thickness"]:
        # The outline's own direction decides the add-on's side; make it follow the sketch plane.
        normal = sketch.getGlobalPlacement().Rotation.multVec(app().Vector(0, 0, 1))
        side = (obj.Shape.CenterOfMass - sketch.getGlobalPlacement().Base).dot(normal)
        if (side < 0) != bool(a["reverse_thickness"]):
            obj.Reverse = not obj.Reverse
            _finish(doc, obj, "The base flange")
    return features._report(
        doc, obj, feature_type="base_flange", profile_sketch=sketch.Label, thickness_mm=thickness,
        bend_radius_mm=radius, k_factor=k_factor,
    )  # fmt: skip


def _extends(sketch, body) -> bool:
    """Whether the outline lies on one of the sheet's large faces and touches the sheet."""
    frame, thickness = sketch.getGlobalPlacement(), _sheet(body)["thickness"]
    normal = frame.Rotation.multVec(app().Vector(0, 0, 1))
    if sketch.Shape.distToShape(body.Shape)[0] > 1e-6:
        return False
    for face in body.Shape.Faces:
        if face.Surface.TypeId != "Part::GeomPlane":
            continue
        point = selection.interior_point(face)
        if abs((point - frame.Base).dot(normal)) > 1e-6:
            continue
        across = selection.normal_at(face, point)
        if abs(abs(across.dot(normal)) - 1) < 1e-6 and not any(
            solid.isInside(point - across * (thickness * 1.01), 1e-6, True) for solid in body.Shape.Solids
        ):
            return True
    return False


def _tab(session, doc, sketch, body) -> dict:
    """A second closed outline on an existing sheet: a tab of the same thickness."""
    features._check_closed(sketch)
    end = {"face": None, "draft": 0, "mid_plane": False, "through_all": False, "reverse": True}
    pad = features._extrude_in(doc, body, sketch, False, {**end, "depth": _sheet(body)["thickness"]}, None)
    if pad is None:
        raise ToolError(
            "NULL_FEATURE", "The tab adds no material.", hint="Draw it over the edge of the sheet."
        )
    hide(sketch)
    return features._report(doc, pad, feature_type="base_flange", kind="tab on the existing sheet")


# ---------------------------------------------------------------------------
# edge flange
# ---------------------------------------------------------------------------


def _edge_flange(session, doc, a: dict) -> dict:
    edges, body = a["edges"]()
    s = _bend_settings(body, edges, a["bend_radius"], a["use_default_radius"], a["converter"], a["unit"])
    length = a["length"](a["flange_length"]) if a["flange_length"] else 20.0
    angle = _angle(a["angle"])
    _check_length(length, s, angle)
    s.update(angle=angle, length=length, spec="Outer Sharp", position=a["position"], invert=a["flip"])
    if len({e.thickness for e in edges}) > 1:
        raise _fail("The edges belong to sheets of different thickness.")
    subs = [e.entity.sub for e in edges]
    obj = _wall(doc, body, (body.Tip, subs), s, "Edge_Flange")
    _finish(doc, obj, "The edge flange", "Check the length, and that nothing is in the way of the bend.")
    return features._report(
        doc, obj, feature_type="edge_flange", edge_count=len(edges), length_mm=length, angle=angle,
        bend_radius_mm=s["radius"], bend_position=a["position"],
    )  # fmt: skip


def _angle(value) -> float:
    angle = float(value)
    if not 0 < angle <= 180:
        raise ToolError(
            "INVALID_PARAMETER", f"angle={angle:g} must lie between 0 and 180.", hint="90 is square."
        )
    return angle


def _check_length(length: float, s: dict, angle: float) -> None:
    bend = _setback(s["radius"], s["thickness"], angle) if angle < 175 else 0.0
    if length <= bend:
        raise ToolError(
            "INVALID_PARAMETER",
            f"A {length:g} mm flange is all bend: the bend alone takes {bend:.4g} mm.",
            hint="Lengths run from the outer sharp corner. Use a longer flange or a smaller bend_radius.",
        )


def _flange_frame(edge: _Edge, angle: float, flip: bool):
    """The sketch frame on the outer face of a flange: X along the edge, Y up the flange."""
    fc = app()
    up = edge.up * (-1 if flip else 1)
    turn = math.radians(angle)
    y = edge.outward * math.cos(turn) + up * math.sin(turn)
    origin = edge.start if flip else edge.start - edge.up * edge.thickness
    z = edge.outward * math.sin(turn) - up * math.cos(turn)
    x = y.cross(z)
    if x.dot(edge.along) < 0:
        origin = origin + edge.along * edge.length
    return fc.Placement(origin, fc.Rotation(x, y, z, "ZXY"))


def _edge_flange_sketch(session, doc, a: dict) -> dict:
    edges, body = a["edges"]()
    if len(edges) != 1:
        raise ToolError("INVALID_PARAMETER", "A custom-profile flange sits on one edge.")
    edge, angle = edges[0], _angle(a["angle"])
    s = _bend_settings(body, edges, a["bend_radius"], a["use_default_radius"], a["converter"], a["unit"])
    sketches.exit_sketch(session)
    placement = _flange_frame(edge, angle, a["flip"])
    sketch = doc.addObject("Sketcher::SketchObject", "Flange_Profile")
    body.addObject(sketch)
    sketch.Placement = placement
    sketch.addProperty("App::PropertyString", _FLANGE, "MCP", "The edge this flange profile belongs to")
    setattr(sketch, _FLANGE, json.dumps({"edge": edge.entity.index, "angle": angle, "flip": a["flip"]}))
    session.set_open_sketch(doc, sketch)
    bend = round(_setback(s["radius"], s["thickness"], angle), 6)
    if not a["clear_profile"]:
        sketches.add_entities(
            session,
            [{"entity_type": "rectangle", "x1": 0, "y1": 0, "x2": edge.length, "y2": bend + 20.0}],
            "mm",
            a["converter"],
        )
    return {
        "feature_type": "edge_flange_sketch",
        "sketch": sketch.Label,
        "frame": sketches._frame(sketch, session.config.precision),
        "edge_length_mm": round(edge.length, 6),
        "bend_height_mm": bend,
        "next_step": "Draw one closed outline with add_sketch_entities: x runs along the edge from 0 to "
        "edge_length_mm, y up the flange from its outer sharp corner (start at y=0; above bend_height_mm it is "
        "flat). Then call sheet_metal_feature(feature_type='edge_flange_finish').",
    }


def _edge_flange_finish(session, doc, a: dict) -> dict:
    import Part

    sketch = features._profile(session, doc)
    if _FLANGE not in sketch.PropertiesList:
        raise ToolError(
            "SKETCH_NOT_ACTIVE",
            f"'{sketch.Label}' was not started with edge_flange_sketch.",
            hint="Run sheet_metal_feature(feature_type='edge_flange_sketch') first, then draw in that sketch.",
        )
    features._check_closed(sketch)
    stored = json.loads(getattr(sketch, _FLANGE))
    a["edges"].default = stored["edge"]
    edges, body = a["edges"]()
    edge, angle = edges[0], stored["angle"]
    s = _bend_settings(body, edges, a["bend_radius"], a["use_default_radius"], a["converter"], a["unit"])
    frame = sketch.Placement.copy()
    flat = sketch.Shape.copy()
    flat.transformShape(frame.inverse().toMatrix(), True)
    outline = Part.makeFace(flat.Wires, "Part::FaceMakerBullseye")
    box, bend = outline.BoundBox, _setback(s["radius"], s["thickness"], angle)
    _check_length(box.YMax, s, angle)
    row = outline.common(
        Part.makeLine(vector((box.XMin - 1, bend, 0)), vector((box.XMax + 1, bend, 0)))
    ).BoundBox
    if row.XLength <= 0:
        raise _fail(f"The outline does not reach the bend (y = {bend:.4g} mm).", "Draw it from y=0 upwards.")
    # The add-on counts gaps from the edge's own start, which the frame's X may run against.
    same = frame.Rotation.multVec(app().Vector(1, 0, 0)).dot(edge.along) > 0
    sides = [(row.XMin, row.XMin - box.XMin), (edge.length - row.XMax, box.XMax - row.XMax)]
    if not same:
        sides.reverse()
    s.update(
        angle=angle, length=box.YMax, spec="Outer Sharp", position=a["position"], invert=stored["flip"],
        gaps=tuple(max(g, 0.0) for g, _ in sides), extends=tuple(e for _, e in sides),
    )  # fmt: skip
    session.set_open_sketch(doc, None)
    hide(sketch)
    obj = _wall(doc, body, (body.Tip, [edge.entity.sub]), s, "Edge_Flange")
    _finish(doc, obj, "The edge flange", "Check the outline against the edge length.")
    margin = 0.01
    around = Part.makePlane(
        box.XLength + 2 * margin, box.YMax - bend + margin, vector((box.XMin - margin, bend, 0))
    ).cut(outline)  # fmt: skip
    if around.Area > 1.01 * 2 * margin * (box.YMax - bend + box.XLength):
        shift = {"material_outside": s["thickness"], "bend_outside": bend}.get(a["position"], 0.0)
        cut = doc.addObject("Sketcher::SketchObject", "Flange_Outline")
        body.addObject(cut)
        cut.Placement = app().Placement(edge.outward * shift, app().Rotation()).multiply(frame)
        for face in around.Faces:
            for one in face.Edges:
                cut.addGeometry(features._curve_2d(one), False)
        features._join(cut)
        end = {"face": None, "draft": 0, "mid_plane": False, "through_all": False, "reverse": False}
        if features._extrude_in(doc, body, cut, True, {**end, "depth": s["thickness"]}, None) is None:
            raise _fail("The flange could not be trimmed to the outline.")
        hide(cut)
        body.Tip.Label = unique_label(doc, "Flange_Trim")
    return features._report(
        doc, obj, feature_type="edge_flange_finish", profile_sketch=sketch.Label, angle=angle,
        bend_position=a["position"],
    )  # fmt: skip


# ---------------------------------------------------------------------------
# hem
# ---------------------------------------------------------------------------

_HEM_OPTIONS = {
    "type": "str", "position": "str", "reverse": "bool", "length": "length", "gap": "length", "angle": "angle",
    "radius": "length", "miter_gap": "length",
}  # fmt: skip
_HEM_NEEDS = {
    "open": ("length", "gap"),
    "closed": ("length",),
    "double": ("length",),
    "tear_drop": ("radius",),
    "rolled": ("radius",),
}


def _hem_settings(kind: str, opts: dict, thickness: float) -> dict:
    """The add-on's hem properties for one of our hem types."""
    if kind in ("open", "closed", "double"):
        gap = max(opts.get("gap", 0.0), _CLOSED_GAP) if kind != "open" else opts["gap"]
        opening = thickness + 2 * gap if kind == "double" else gap
        return {
            "HemType": "Open",
            "opening": opening,
            "width": opts["length"],
            "IncludeBend": True,
            "gap": gap,
        }
    radius = opts["radius"]
    if kind == "rolled":
        limit = 270 + math.degrees(math.asin(radius / (radius + thickness)))
        roll = opts.get("angle", limit)
        if not 0 < roll <= limit + 1e-6:
            raise ToolError(
                "INVALID_PARAMETER", f"A rolled hem of this radius takes angles up to {limit:.4g}."
            )
        return {"HemType": "Rolled", "radius": radius, "opened": True, "RollAngle": min(roll, limit)}
    if "length" in opts:
        width = opts["length"]
    else:
        angle = opts.get("angle", 225.0)
        if not 180 < angle < 270:
            raise ToolError(
                "INVALID_PARAMETER", f"A tear-drop hem's angle lies between 180 and 270, not {angle:g}."
            )
        half = math.radians(angle - 180) / 2
        width = radius / math.tan(half) + radius + thickness + thickness * math.sin(2 * half)
    return {"HemType": "Teardrop", "radius": radius, "opened": False, "width": width, "IncludeBend": True}


def _hem(session, doc, a: dict) -> dict:
    opts = parse_options(a["options"], _HEM_OPTIONS, "hem", a["converter"], a["unit"])
    kind = one_of(opts.get("type", "closed"), "options.type", set(HEM_TYPES))
    position = one_of(opts.get("position", "inside"), "options.position", {"inside", "outside"})
    missing = [key for key in _HEM_NEEDS[kind] if not opts.get(key)]
    if missing:
        raise ToolError("MISSING_PARAMETER", f"Hem type {kind} needs options {', '.join(missing)}.")
    edges, body = a["edges"]()
    thickness = edges[0].thickness
    k = _sheet(body).get("k", 0.5)
    settings = _hem_settings(kind, opts, thickness)
    gap = settings.pop("gap", None)
    sign = -1 if opts.get("reverse", False) else 1

    def fold(chosen: tuple, values: dict, inside: bool, invert: bool):
        def build(module, obj):
            module.SMHem(obj, *chosen)
            for key, value in values.items():
                setattr(obj, key, value)
            obj.BendType = "Material Inside" if inside else "Material Outside"
            obj.invert, obj.kfactor, obj.AutoMiter = invert, k, True
            if opts.get("miter_gap"):
                obj.minGap = opts["miter_gap"]

        obj = _create(doc, body, "SheetMetalHem", "SMViewProviderTree", "Hem", build)
        _finish(doc, obj, "The hem", "Check its length, gap and radius against the sheet thickness.")
        return obj

    obj = fold((body.Tip, [e.entity.sub for e in edges]), settings, position == "inside", sign < 0)
    if kind == "double":
        bulge = 0.0 if position == "inside" else settings["opening"] / 2 + thickness
        height = settings["opening"] if sign > 0 else -settings["opening"] - thickness
        ends = [_edge_at(body, e.at(bulge - settings["width"], height)) for e in edges]
        inner = settings["width"] - thickness - settings["opening"] / 2
        if inner <= thickness + gap:
            raise ToolError("INVALID_PARAMETER", "options.length is too short for a double hem.")
        obj = fold((body.Tip, ends), {**settings, "opening": gap, "width": inner}, True, False)
    return features._report(
        doc, obj, feature_type="hem", hem_type=kind, position=position, edge_count=len(edges),
        **({"gap_mm": gap} if gap is not None else {}),
    )  # fmt: skip


def _edge_at(body, point) -> str:
    """The name of the body's edge through ``point``."""
    import Part

    vertex = Part.Vertex(point)
    near = [(e.distToShape(vertex)[0], n) for n, e in enumerate(body.Shape.Edges, start=1)]
    distance, number = min(near)
    if distance > 1e-3:
        raise _fail(
            "The end of the previous wall was not found.", "Build the walls one at a time with edge_flange."
        )
    return f"Edge{number}"


# ---------------------------------------------------------------------------
# miter flange and swept flange
# ---------------------------------------------------------------------------


def _named_profile(session, doc, name: str | None, what: str):
    if name:
        sketches.exit_sketch(session)
        return sketches.require_sketch_named(doc, name)
    sketch = session.open_sketch(doc)
    if sketch is None:
        raise ToolError(
            "SKETCH_NOT_ACTIVE",
            f"{what} needs a profile sketch: leave it open, or name it in options.sketch.",
        )
    sketches.exit_sketch(session)
    return sketch


def _section_points(sketch, edge: _Edge) -> list[tuple[float, float]]:
    """The open profile as ``(outward, up)`` points at ``edge``, starting at the sheet."""
    shape = sketch.Shape
    if len(shape.Wires) != 1 or shape.Wires[0].isClosed():
        raise ToolError("INVALID_PROFILE", "The profile must be one open chain of lines.")
    if any(e.Curve.TypeId != "Part::GeomLine" for e in shape.Edges):
        raise ToolError("INVALID_PROFILE", "Draw the profile with sharp corners; bend_radius rounds them.")
    points = [v.Point for v in shape.Wires[0].OrderedVertexes]
    flat = []
    for point in points:
        away = point - edge.start
        flat.append((away.dot(edge.outward), away.dot(edge.up)))
    normal = sketch.getGlobalPlacement().Rotation.multVec(app().Vector(0, 0, 1))
    if abs(abs(normal.dot(edge.along)) - 1) > 1e-6:
        raise ToolError(
            "INVALID_PROFILE",
            "The profile's plane must be square to the first edge.",
            hint="Sketch on the standard plane, or a reference plane, that the edge crosses at a right angle.",
        )
    if math.hypot(*flat[0]) > math.hypot(*flat[-1]):
        flat.reverse()
    if abs(flat[0][0]) > 1e-3 or not -edge.thickness - 1e-3 <= flat[0][1] <= 1e-3:
        raise ToolError(
            "INVALID_PROFILE",
            "The profile does not start at the sheet's edge.",
            hint="Start the first line on the edge's corner, seen in the sketch plane.",
            details={"start_off_edge_mm": [round(v, 6) for v in flat[0]]},
        )
    return flat


def _miter_flange(session, doc, a: dict) -> dict:
    opts = parse_options(
        a["options"],
        {
            "sketch": "str",
            "gap": "length",
            "trim_side_bends": "bool",
            "start_offset": "length",
            "end_offset": "length",
        },
        "miter_flange",
        a["converter"],
        a["unit"],
    )
    sketch = _named_profile(session, doc, opts.get("sketch"), "miter_flange")
    edges, body = a["edges"]()
    points = _section_points(sketch, edges[0])
    s = _bend_settings(body, edges, a["bend_radius"], a["use_default_radius"], a["converter"], a["unit"])
    t = s["thickness"]
    headings = [
        math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) for p, q in zip(points, points[1:], strict=False)
    ]
    turns = [_turn(b - a_) for a_, b in zip([0.0, *headings], headings, strict=False)]
    first = next((turn for turn in turns if abs(turn) > 1e-6), 1.0)
    # The drawn line is the outer face of the first bend.
    side = 1 if first > 0 else -1
    points[0] = (0.0, -t if side > 0 else 0.0)
    walls = []
    subs = [e.entity.sub for e in edges]
    for number, turn in enumerate(turns):
        start, end = points[number], points[number + 1]
        length = math.dist(start, end)
        same = turn * side >= 0
        # The first wall is picked on the sheet's face, later ones on the drawn face of the wall before.
        invert = (side < 0) if number == 0 else same
        wall = {
            **s, "angle": abs(turn), "length": length, "invert": invert, "outer": same,
            "spec": "Outer Sharp" if same else "Inner Sharp",
            "position": ("bend_sharp" if number else a["position"]) if abs(turn) > 1e-6 else "bend_outside",
            "miter_gap": opts.get("gap"),
            "gaps": (opts.get("start_offset", 0.0), opts.get("end_offset", 0.0)) if number == 0 else (0.0, 0.0),
        }  # fmt: skip
        _check_length(length, s, abs(turn))
        obj = _wall(doc, body, (body.Tip, subs), wall, "Miter_Flange")
        _finish(
            doc, obj, f"Wall {number + 1} of the miter flange", "Its bends may collide; use a smaller radius."
        )
        walls.append(obj.Label)
        if number + 1 < len(turns):
            subs = [_edge_at(body, e.at(*_shifted(end, a["position"], s, abs(first)))) for e in edges]
    hide(sketch)
    out = features._report(
        doc, body.Tip, feature_type="miter_flange", walls=walls, profile=sketch.Label, edge_count=len(edges)
    )
    if "trim_side_bends" in opts:
        out["note"] = "FreeCAD always trims neighbouring bends; trim_side_bends has no effect."
    return out


def _turn(angle: float) -> float:
    return (angle + 180) % 360 - 180


def _shifted(point: tuple, position: str, s: dict, angle: float) -> tuple:
    """A profile point after ``position`` moved the whole flange outwards."""
    move = {"material_outside": s["thickness"], "bend_outside": _setback(s["radius"], s["thickness"], angle)}
    return point[0] + move.get(position, 0.0), point[1]


def _swept_flange(session, doc, a: dict) -> dict:
    import DraftGeomUtils

    opts = parse_options(
        a["options"],
        {"sketch": "str", "reverse": "bool", "material_inside": "bool", "flatten_along_path": "bool"},
        "swept_flange",
        a["converter"],
        a["unit"],
    )
    sketch = _named_profile(session, doc, opts.get("sketch"), "swept_flange")
    if len(sketch.Shape.Wires) != 1 or sketch.Shape.Wires[0].isClosed():
        raise ToolError("INVALID_PROFILE", "The profile must be one open chain.")
    numbers = a["edges"].numbers()
    if not numbers:
        raise ToolError("MISSING_PARAMETER", "swept_flange needs the path: edge_indices of connected edges.")
    owner = features._one_object(
        [selection.by_index(selection.edges(doc), n, "edge") for n in numbers], "edge"
    )
    sheet = _sheet(owner) if is_type(owner, "PartDesign::Body") else {}
    thickness = a["length"](a["thickness"]) if a["thickness"] else sheet.get("thickness")
    if not thickness:
        raise ToolError("MISSING_PARAMETER", "This body is not a sheet yet, so swept_flange needs thickness.")
    radius = a["length"](a["bend_radius"]) if a["bend_radius"] else sheet.get("radius", thickness)
    from .curves import _composite

    path, _ = _composite(doc, {"segments": None, "edges": numbers})
    mark_helper(path)
    flat = sketch.Shape.Wires[0].copy()
    flat.transformShape(sketch.getGlobalPlacement().inverse().toMatrix(), True)
    outer = opts.get("reverse", False) != opts.get("material_inside", False)
    band = _band(DraftGeomUtils.filletWire(flat, radius) if len(flat.Edges) > 1 else flat, thickness, outer)
    outline = features.replace_profile(session, doc, sketch, [band], "Swept_Profile")
    outline.recompute()
    result = features._sweep(session, doc, path.Label, False, True)
    result.Label = unique_label(doc, "Swept_Flange")
    session.set_open_sketch(doc, None)
    out = features._report(
        doc, result, feature_type="swept_flange", profile=sketch.Label, path_edges=len(numbers)
    )
    if opts.get("flatten_along_path"):
        out["note"] = (
            "The unfolder flattens straight bends only; a flange swept along a curve is left as it is."
        )
    return out


def unique_label(doc, wanted: str) -> str:
    """``wanted``, numbered if the document already has it."""
    label, number = wanted, 1
    while doc.getObjectsByLabel(label):
        label, number = f"{wanted}{number:03d}", number + 1
    return label


def _band(wire, thickness: float, outer: bool):
    """The closed outline of a sheet along ``wire``, on one side of it."""
    import Part

    side = thickness if outer else -thickness
    if len(wire.Edges) == 1 and wire.Edges[0].Curve.TypeId == "Part::GeomLine":
        a, b = (v.Point for v in wire.OrderedVertexes)
        across = app().Vector(0, 0, 1).cross(b - a).normalize() * side
        return Part.makePolygon([a, b, b + across, a + across, a])
    try:
        face = wire.makeOffset2D(side, 0, True, True, False)
    except Exception:
        raise _fail("The sheet could not be offset from the profile.", "Use a larger bend_radius.") from None
    return face.OuterWire if face.Faces else face


# ---------------------------------------------------------------------------
# sketched bend
# ---------------------------------------------------------------------------


def _sketched_bend(session, doc, a: dict) -> dict:
    sketch = features._profile(session, doc)
    lines = [e for e in sketch.Shape.Edges if e.Curve.TypeId == "Part::GeomLine"]
    if not lines or len(lines) != len(sketch.Shape.Edges):
        raise ToolError("INVALID_PROFILE", "A bend sketch holds straight bend lines only.")
    normal = sketch.getGlobalPlacement().Rotation.multVec(app().Vector(0, 0, 1))
    face = _face_under(doc, lines[0], normal)
    body = features.wrap(session, doc, face.obj)
    sheet = _sheet(body)
    tools = _module("SheetMetalTools")
    thickness = tools.smGetThickness(body.Shape, face.shape)
    radius = a["length"](a["bend_radius"]) if a["bend_radius"] and not a["use_default_radius"] else None
    s = {
        "radius": radius or sheet.get("radius") or thickness,
        "angle": _angle(a["angle"]),
        "k": sheet.get("k", 0.5),
    }
    if a["position"] == "bend_tangent":
        raise ToolError("INVALID_PARAMETER", "A sketched bend has no 'bend_tangent' position.")
    fixed = _fixed_point(doc, face, lines, a)
    session.set_open_sketch(doc, None)
    names = []
    for line in lines:
        obj = _fold(doc, body, sketch, line, face, thickness, fixed, s, a, single=len(lines) == 1)
        names.append(obj.Label)
        if line is not lines[-1]:
            face = _face_under(doc, lines[len(names)], normal)
    hide(sketch)
    return features._report(
        doc, body.Tip, feature_type="sketched_bend", bends=names, bend_line_sketch=sketch.Label, angle=s["angle"],
        bend_position=a["position"], fixed_point=selection.rounded(fixed, 4),
    )  # fmt: skip


def _face_under(doc, line, normal):
    """The flat sheet face a bend line lies on."""
    point = line.valueAt(sum(line.ParameterRange) / 2)
    import Part

    vertex = Part.Vertex(point)
    for entity in selection.faces(doc):
        shape = entity.shape
        if shape.Surface.TypeId != "Part::GeomPlane" or shape.distToShape(vertex)[0] > 1e-4:
            continue
        if abs(abs(selection.normal_at(shape, point).dot(normal)) - 1) < 1e-6:
            return entity
    raise _fail("The bend line does not lie on a flat face of the sheet.", "Sketch it on the sheet's face.")


def _fixed_point(doc, face, lines: list, a: dict):
    """A point on the part of the sheet that stays: the one asked for, else the largest part."""
    if a["fixed_point"]:
        return vector(a["converter"].points_to_mm(a["fixed_point"][:3], a["unit"]))
    if a["fixed_face_index"] is not None:
        chosen = selection.by_index(selection.faces(doc), a["fixed_face_index"], "face")
        if not chosen.shape.isSame(face.shape):
            return selection.interior_point(chosen.shape)
    parts = _split(face.shape, lines)
    return selection.interior_point(max(parts, key=lambda f: f.Area))


def _split(face, lines: list) -> list:
    """The pieces the (lengthened) bend lines cut ``face`` into."""
    import Part
    from BOPTools import SplitAPI

    return SplitAPI.slice(face, [_long(line, face) for line in lines], "Split", 0.0).Faces or [
        Part.Face(face.Wires)
    ]


def _long(line, face):
    import Part

    a, b = (line.valueAt(p) for p in line.ParameterRange)
    reach = (b - a).normalize() * (face.BoundBox.DiagonalLength + 1)
    middle = (line.valueAt(line.FirstParameter) + line.valueAt(line.LastParameter)) * 0.5
    return Part.makeLine(middle - reach, middle + reach)


def _fold(doc, body, sketch, line, face, thickness: float, fixed, s: dict, a: dict, single: bool):
    """One bend along ``line``, keeping the side of ``fixed`` where it is."""
    normal = selection.normal_at(face.shape, line.valueAt(line.FirstParameter))
    start, end = (line.valueAt(p) for p in line.ParameterRange)
    away = normal.cross(end - start).normalize()
    if away.dot(fixed - start) > 0:
        away = away * -1  # from the fixed side towards the side that moves
    half = math.tan(math.radians(min(s["angle"], 179.0) / 2))
    shift = {"material_inside": s["radius"] + thickness, "material_outside": s["radius"]}.get(
        a["position"], 0.0
    ) * half
    crosses = single and shift == 0 and not any(
        face.shape.isInside(line.valueAt(p) + (line.valueAt(p) - middle).normalize() * 1e-3, 1e-6, True)
        for middle in [(start + end) * 0.5]
        for p in line.ParameterRange
    )  # fmt: skip
    if crosses:
        tool = sketch
    else:
        # The add-on needs the line to cross the whole face, and at the start of the bend.
        tool = features._new_like(None, doc, sketch, "Bend_Line")
        doc.recompute()
        whole = _long(line, face.shape)
        inverse = tool.getGlobalPlacement().inverse()
        import Part

        points = [inverse.multVec(v.Point - away * shift) for v in whole.Vertexes]
        tool.addGeometry(Part.LineSegment(*points), False)
        hide(tool)
        doc.recompute()
    position = {"centerline": "middle", "bend_sharp": "intersection of planes"}.get(a["position"], "forward")
    base = body.Tip

    def build(module, obj):
        module.SMFoldWall(obj, base, [face.sub], tool)
        obj.radius, obj.angle, obj.kfactor = s["radius"], s["angle"], s["k"]
        obj.Position, obj.invert, obj.unfold = position, bool(a["flip"]), False

    obj = _create(doc, body, "SheetMetalFoldCmd", "SMFoldViewProvider", "Sketched_Bend", build)
    probe = fixed - normal * (thickness / 2)
    for turned in (False, True):
        obj.invertbend = turned
        doc.recompute()
        if (
            obj.isValid()
            and obj.Shape.Solids
            and any(x.isInside(probe, 1e-6, True) for x in obj.Shape.Solids)
        ):
            break
    _finish(doc, obj, "The bend", "The line must cross the face, away from other bends.")
    return obj


# ---------------------------------------------------------------------------
# flat pattern
# ---------------------------------------------------------------------------


def _flat_object(doc):
    return next((o for o in doc.Objects if "UnfoldSketches" in o.PropertiesList), None)


def _sheet_body(session, doc):
    bodies = [b for b in session.bodies(doc) if _sheet(b)]
    active = session.active_body(doc, create=False)
    if active in bodies:
        return active
    if not bodies:
        raise ToolError(
            "NOT_SHEET_METAL",
            "This part has no sheet-metal body.",
            hint="Start one with sheet_metal_feature(feature_type='base_flange', thickness=...).",
        )
    return bodies[-1]


def _largest_flat_face(shape) -> int:
    flat = [(f.Area, n) for n, f in enumerate(shape.Faces, start=1) if f.Surface.TypeId == "Part::GeomPlane"]
    return max(flat)[1]


def _set_state(flat, flattened: bool) -> None:
    """Show either the flat pattern or the folded body as the model."""
    for name in ("NonConsuming", "McpHelper"):
        if name not in flat.PropertiesList:
            flat.addProperty("App::PropertyBool", name, "MCP", "Set while the part is shown folded")
        setattr(flat, name, not flattened)
    flat.Visibility = flattened
    flat.baseObject[0].Visibility = not flattened


def _flat_pattern(session, doc, a: dict, flatten: bool) -> dict:
    sketches.exit_sketch(session)
    flat = _flat_object(doc)
    if flat is None and not flatten:
        _sheet_body(session, doc)
        return {"feature_type": "fold", "state": "folded", "body": selection.body_summary(doc)}
    if flat is None:
        body = _sheet_body(session, doc)
        number = _largest_flat_face(body.Shape)
        if a["fixed_face_index"] is not None:
            number = int(selection.by_index(selection.faces(doc), a["fixed_face_index"], "face").sub[4:])
        module = _module("SheetMetalUnfoldCmd")
        flat = doc.addObject("Part::FeaturePython", "Flat_Pattern")
        module.SMUnfold(flat, body, [f"Face{number}"])
        flat.KFactorStandard, flat.KFactor = "ansi", _sheet(body)["k"]
        flat.GenerateSketch, flat.ManualRecompute, flat.MaterialSheet = False, False, "_manual"
        provide(flat, "SheetMetalUnfoldCmd", "SMUnfoldViewProvider")
    _set_state(flat, flatten)
    flat.touch()
    out = {"feature": flat.Label, "feature_type": "flat_pattern" if flatten else "fold"}
    if flatten:
        _finish(
            doc, flat, "The flat pattern", "Every wall must join the rest through a bend of one thickness."
        )
        out.update(state="flattened", **_flat_report(flat))
    else:
        doc.recompute()
        out["state"] = "folded"
    out["body"] = selection.body_summary(doc)
    return out


def _flat_report(flat) -> dict:
    """The blank's size, and every bend."""
    body, subs = flat.baseObject
    face = body.Shape.getElement(subs[0])
    normal = selection.normal_at(face, selection.interior_point(face))
    level = flat.Shape.copy()
    level.transformShape(sketches.frame_for(normal).inverse().toMatrix(), True)
    box = level.BoundBox
    out = {"blank_mm": [round(box.XLength, 4), round(box.YLength, 4)], "thickness_mm": round(box.ZLength, 4)}
    bends = bends_of(flat)
    if bends:
        out["bends"] = bends
    return out


def bends_of(flat) -> list[dict]:
    """Angle, inner radius, length and direction of every bend (for bend tables).

    ``up`` bends towards the side of the fixed face.
    """
    return [bend for bend, _line in _bends(flat)]


def bend_lines(flat) -> list[tuple]:
    """``(start, end, up)`` of every bend line on the flat pattern, in model space."""
    out = []
    for bend, line in _bends(flat):
        inside = flat.Shape.common(line)
        for edge in inside.Edges or [line]:
            out.append((edge.Vertexes[0].Point, edge.Vertexes[-1].Point, bend["direction"] == "up"))
    return out


def _bends(flat) -> list[tuple]:
    body, subs = flat.baseObject
    try:
        module = _module("SheetMetalNewUnfolder")
        rule = module.BendAllowanceCalculator.from_single_value(flat.KFactor, flat.KFactorStandard)
        shape = body.Shape.copy()
        shape.Placement = app().Placement()
        found = module.unfold(shape, int(subs[0][4:]) - 1, rule)[1]
    except Exception:
        return []  # the add-on's older unfolder does not report bends
    thickness = _sheet(body)["thickness"]
    round_faces = [f.Surface for f in body.Shape.Faces if f.Surface.TypeId == "Part::GeomCylinder"]
    out = []
    for bend in found:
        # The add-on gives the angle between the walls (negative when down), and the radius
        # on the fixed face's side.
        up = _has_partner(round_faces, bend.radius, bend.radius + thickness)
        info = {
            "angle": round(180 - bend.angle if up else 180 + bend.angle, 4),
            "radius_mm": round(bend.radius if up else bend.radius - thickness, 4),
            "length_mm": round(bend.line.Length, 4),
            "direction": "up" if up else "down",
        }
        out.append((info, bend.line.transformed(body.Shape.Placement.toMatrix())))
    return out


def _has_partner(surfaces: list, radius: float, other: float) -> bool:
    """Whether a cylinder of ``radius`` shares its axis with one of ``other``."""
    for a in surfaces:
        if abs(a.Radius - radius) > 1e-4:
            continue
        for b in surfaces:
            if abs(b.Radius - other) < 1e-4 and (b.Center - a.Center).cross(a.Axis).Length < 1e-4:
                return True
    return False


# ---------------------------------------------------------------------------
# tab and slot
# ---------------------------------------------------------------------------

_TAB_OPTIONS = {
    "slot_face_index": "int", "tab_length": "length", "tab_height": "length", "instances": "int",
    "slot_clearance": "length", "start_offset": "length", "end_offset": "length", "reverse": "bool",
}  # fmt: skip


def _tab_and_slot(session, doc, a: dict) -> dict:
    """Tabs on the end face of one body that go through slots in a face of another."""
    opts = parse_options(a["options"], _TAB_OPTIONS, "tab_and_slot", a["converter"], a["unit"])
    if "slot_face_index" not in opts:
        raise ToolError(
            "MISSING_PARAMETER", "tab_and_slot needs options.slot_face_index (the face to cut slots in)."
        )
    slotted = selection.by_index(selection.faces(doc), opts["slot_face_index"], "face")
    edges, body = a["edges"]()
    if len(edges) != 1:
        raise ToolError("INVALID_PARAMETER", "tab_and_slot takes one tab edge per call.")
    edge = edges[0]
    if slotted.obj is body:
        raise ToolError(
            "INVALID_PARAMETER",
            "The tab edge and the slot face belong to the same body.",
            hint="Make the second sheet a separate body: start it as its own base_flange on another plane.",
        )
    normal = selection.normal_at(slotted.shape, slotted.shape.CenterOfMass)
    if abs(normal.dot(edge.outward) + 1) > 1e-6 or slotted.shape.distToShape(edge.entity.shape)[0] > 1e-3:
        raise _fail("The tab edge must end square on the slot face.", "Move the sheets so that they touch.")
    through = _module("SheetMetalTools").smGetThickness(slotted.obj.Shape, slotted.shape)
    count = opts.get("instances", 2)
    first, last = opts.get("start_offset", 0.0), opts.get("end_offset", 0.0)
    room = edge.length - first - last
    length = opts.get("tab_length", room / (2 * count))
    if count < 1 or length * count >= room and count > 1 or length > room:
        raise ToolError("INVALID_PARAMETER", f"{count} tabs of {length:.4g} mm do not fit in {room:.4g} mm.")
    height = opts.get("tab_height", through)
    pitch = room / count
    centres = [first + pitch * (n + 0.5) for n in range(count)]
    if opts.get("reverse"):
        centres = [edge.length - c for c in centres]
    clearance = opts.get("slot_clearance", 0.0)
    target = features.wrap(session, doc, slotted.obj)
    tabs = _rectangles(doc, body, edge, centres, length, 0.0, "Tabs", height, cut=False)
    slots = _rectangles(doc, target, edge, centres, length, clearance, "Slots", through, cut=True)
    return features._report(
        doc, tabs, feature_type="tab_and_slot", slots=slots.Label, instances=count, tab_length_mm=round(length, 6),
        tab_height_mm=round(height, 6), slot_clearance_mm=clearance,
    )  # fmt: skip


def _rectangles(doc, body, edge: _Edge, centres, length, clearance, label: str, depth: float, cut: bool):
    """Pad or cut one sheet-thick rectangle per centre, outwards from the edge's end face."""
    fc = app()
    corner = edge.start - edge.up * (edge.thickness / 2)
    sketch = doc.addObject("Sketcher::SketchObject", label)
    body.addObject(sketch)
    sketch.Placement = fc.Placement(corner, fc.Rotation(edge.along, fc.Vector(), edge.outward, "ZXY"))
    builder = sketches._Builder(sketch, 1.0)
    for centre in centres:
        half, wide = length / 2 + clearance, edge.thickness / 2 + clearance
        builder.add_rectangle({"x1": centre - half, "y1": -wide, "x2": centre + half, "y2": wide}, False)
    builder.apply()
    # A pad runs along the sketch normal, a pocket against it.
    end = {"face": None, "draft": 0, "mid_plane": False, "through_all": False, "depth": depth, "reverse": cut}
    feature = features._extrude_in(doc, body, sketch, cut, end, None)
    if feature is None:
        raise ToolError("NULL_FEATURE", f"The {label.lower()} change nothing.")
    hide(sketch)
    feature.Label = unique_label(doc, "Slot_Cut" if cut else "Tab_Boss")
    return feature


# ---------------------------------------------------------------------------
# forming tool
# ---------------------------------------------------------------------------


def _forming_tool(session, doc, a: dict) -> dict:
    """Press a tool into the chosen face; the bump comes out on the other side."""
    opts = parse_options(
        a["options"],
        {
            "path": "str", "face_index": "int", "rotation": "angle", "configuration": "str", "link_to_part": "bool",
            "tool_face_index": "int", "sketch": "str",
        },
        "forming_tool",
        a["converter"],
        a["unit"],
    )  # fmt: skip
    for key in ("path", "face_index"):
        if key not in opts:
            raise ToolError("MISSING_PARAMETER", f"forming_tool needs options.{key}.")
    places = sketches.require_sketch_named(doc, opts["sketch"]) if opts.get("sketch") else None
    sketches.exit_sketch(session)
    face = selection.by_index(selection.faces(doc), opts["face_index"], "face")
    body = features.wrap(session, doc, face.obj)
    sub = _opposite(body.Shape, face.shape) if a["flip"] else face.sub
    shape = solid_from_file(opts["path"], opts.get("configuration", ""))
    tool = doc.addObject("Part::Feature", "Forming_Tool")
    tool.Shape = shape
    mark_helper(tool)
    number = opts.get("tool_face_index") or _largest_flat_face(shape)
    if not 1 <= number <= len(shape.Faces):
        raise ToolError("INVALID_INDEX", f"The tool has faces 1..{len(shape.Faces)}, not {number}.")
    base = body.Tip

    def build(module, obj):
        module.SMBendWall(obj, base, [sub], tool, [f"Face{number}"])
        obj.angle, obj.SuppressFeature = opts.get("rotation", 0.0), False
        obj.OffsetX = obj.OffsetY = 0.0
        if places is not None:
            obj.Sketch = places

    before = features._volume(body)
    obj = _create(doc, body, "SheetMetalFormingCmd", "SMFormingVP", "Forming", build)
    obj.addProperty("App::PropertyString", "McpTool", "MCP", "Forming tool file, for punch tables", 4)
    obj.McpTool = os.path.splitext(os.path.basename(opts["path"]))[0]
    if places is not None:
        hide(places)
    _finish(
        doc, obj, "The forming", "The tool must be a solid that fits on the face, with its flat base chosen."
    )
    if abs(features._volume(body) - before) < 1e-6:
        raise ToolError("NULL_FEATURE", "The forming tool changes nothing.")
    out = features._report(doc, obj, feature_type="forming_tool", tool=opts["path"], tool_face_index=number)
    if opts.get("link_to_part", True):
        out["note"] = "The tool is copied into this file, so later edits of the tool part do not follow."
    return out


def _opposite(shape, face) -> str:
    """The sheet's other side at ``face``."""
    tools = _module("SheetMetalTools")
    point = selection.interior_point(face)
    normal = selection.normal_at(face, point)
    import Part

    across = Part.Vertex(point - normal * tools.smGetThickness(shape, face))
    for number, other in enumerate(shape.Faces, start=1):
        if other.Surface.TypeId == "Part::GeomPlane" and other.distToShape(across)[0] < 1e-4:
            return f"Face{number}"
    raise _fail("The face has no opposite side.")


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


class _Picker:
    """Resolves the edge arguments when a feature type asks for them."""

    def __init__(self, session, doc, edge_indices, edge_index, edge_point, converter, unit):
        self.args = (session, doc)
        self.picked = (edge_indices, edge_index, edge_point)
        self.units = (converter, unit)
        self.default = None

    def numbers(self) -> list:
        indices, index, _ = self.picked
        return list(indices or []) or ([index] if index is not None else [])

    def __call__(self):
        indices, index, point = self.picked
        if not indices and index is None and not point:
            index = self.default
        return _edges(*self.args, indices, index, point, *self.units)


def _vent(session, doc, a: dict) -> dict:
    raise ToolError(
        "UNSUPPORTED_CAPABILITY",
        "There is no vent feature.",
        hint="Cut it in one step: a sketch with the vent's openings (the ribs stay between them), then "
        "extrude_feature(feature_type='cut', through_all=true).",
    )


_BUILDERS = {
    "base_flange": _base_flange,
    "edge_flange": _edge_flange,
    "edge_flange_sketch": _edge_flange_sketch,
    "edge_flange_finish": _edge_flange_finish,
    "sketched_bend": _sketched_bend,
    "flat_pattern": lambda session, doc, a: _flat_pattern(session, doc, a, True),
    "fold": lambda session, doc, a: _flat_pattern(session, doc, a, False),
    "hem": _hem,
    "miter_flange": _miter_flange,
    "swept_flange": _swept_flange,
    "tab_and_slot": _tab_and_slot,
    "forming_tool": _forming_tool,
    "vent": _vent,
}


def sheet_metal_feature(
    session,
    feature_type: str,
    *,
    thickness=None,
    bend_radius=None,
    k_factor=0.5,
    reverse_thickness=False,
    symmetric_thickness=False,
    edge_index=None,
    edge_point=None,
    flange_length=None,
    angle=90.0,
    bend_position="material_inside",
    use_default_radius=False,
    flip=False,
    fixed_face_index=None,
    fixed_point=None,
    clear_profile=True,
    edge_indices=None,
    options=None,
    unit=None,
    converter=None,
) -> dict:
    """Create or change sheet-metal geometry on the active part."""
    doc = session.require_doc("PART")
    kind = one_of(feature_type, "feature_type", set(FEATURE_TYPES))
    if kind not in ("vent", "tab_and_slot"):
        _module("SheetMetalTools")
    if options and kind not in ("hem", "miter_flange", "swept_flange", "tab_and_slot", "forming_tool"):
        parse_options(options, {}, kind, converter, unit)
    a = {
        "thickness": thickness, "bend_radius": bend_radius, "k_factor": k_factor,
        "reverse_thickness": reverse_thickness, "symmetric_thickness": symmetric_thickness,
        "flange_length": flange_length, "angle": angle,
        "position": one_of(bend_position, "bend_position", set(POSITIONS)),
        "use_default_radius": use_default_radius, "flip": bool(flip), "fixed_face_index": fixed_face_index,
        "fixed_point": fixed_point, "clear_profile": clear_profile, "options": options,
        "edges": _Picker(session, doc, edge_indices, edge_index, edge_point, converter, unit),
        "length": lambda value: converter.to_mm(value, unit), "converter": converter, "unit": unit,
    }  # fmt: skip
    if kind in ("flat_pattern", "fold", "vent"):
        return _BUILDERS[kind](session, doc, a)
    flat = _flat_object(doc)
    if flat is not None and flat.Visibility:
        raise ToolError(
            "PART_IS_FLATTENED",
            "The part shows its flat pattern; sheet features go on the folded part.",
            hint="Call sheet_metal_feature(feature_type='fold') first.",
        )
    return _BUILDERS[kind](session, doc, a)


def find_flat_pattern(doc, name: str | None = None):
    """The flat pattern object for exports and tables, or ``None``."""
    return find_object(doc, name) if name else _flat_object(doc)
