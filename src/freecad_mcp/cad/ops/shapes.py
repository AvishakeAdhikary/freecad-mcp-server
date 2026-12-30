"""Ready-made solids: primitives, booleans between bodies, draft, text, gears and sprockets.

Everything becomes an ordinary PartDesign feature with its own sizes, so it can be edited,
patterned and linked to parameters like any other feature.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

from ...util.result import ToolError, one_of, require_positive
from .. import selection
from ..session import app, body_of, gui, hide, set_enum, user_path, vector
from ..window import provide
from . import features, sketches

#: Primitive -> its PartDesign type and the sizes it needs (``?`` marks optional ones).
PRIMITIVES: dict[str, tuple[str, tuple[str, ...]]] = {
    "box": ("Box", ("length", "width", "height")),
    "cylinder": ("Cylinder", ("radius", "height", "angle?")),
    "cone": ("Cone", ("radius", "top_radius?", "height", "angle?")),
    "sphere": ("Sphere", ("radius",)),
    "torus": ("Torus", ("radius", "tube_radius")),
    "prism": ("Prism", ("radius", "sides", "height")),
    "wedge": ("Wedge", ("length", "width", "height", "top_length?", "top_width?")),
}
BOOLEANS = {"union": "Fuse", "cut": "Cut", "common": "Common"}
ALIGNMENTS = {"center": "Middle-Center", "left": "Bottom-Left"}
_CENTRED = ("sphere", "torus")
_FONT = "Mod/TechDraw/Resources/fonts/osifont-lgpl3fe.ttf"


# ---------------------------------------------------------------------------
# where things go
# ---------------------------------------------------------------------------


class _Place:
    """A plane or face to build on, and the body the new feature belongs to."""

    def __init__(self, session, doc, *, plane, face_index, at, rotation, cut, merge, converter, unit):
        sketches.exit_sketch(session)
        self.doc = doc
        self.on_face = face_index is not None
        point = vector(converter.points_to_mm(list(at), unit)) if at else None
        support = None
        if self.on_face:
            entity = selection.by_index(selection.faces(doc), face_index, "face")
            face = entity.shape
            if face.Surface.TypeId != "Part::GeomPlane":
                raise ToolError(
                    "FACE_NOT_PLANAR", f"Face {entity.index} is not flat.", hint="Pick a planar face."
                )
            centre = face.CenterOfMass
            frame = sketches.frame_for(selection.normal_at(face, centre), centre)
            point = point or centre
            owner = entity.obj
        else:
            frame, support = sketches.plane_placement(doc, plane or "top")
            owner = None
        if point is not None and self.on_face:
            local = frame.inverse().multVec(point)
            frame.Base = frame.multVec(app().Vector(local.x, local.y, 0))
        elif point is not None:
            frame.Base = point
        if rotation:
            frame = frame.multiply(
                app().Placement(app().Vector(), app().Rotation(app().Vector(0, 0, 1), float(rotation)))
            )
        self.frame = frame
        self.body = self._body(session, owner, cut, merge)
        if self.on_face:
            self.support = (self.body.Tip, entity.sub)
        elif support is not None and body_of(support) is self.body:
            self.support = (support, "" if sketches._is_datum(support) else "Face1")
        else:
            self.support = (sketches.origin_plane(self.body, "XY_Plane"), "")

    def _body(self, session, owner, cut: bool, merge: bool):
        solids = selection.results(self.doc, sheets=False)
        if not cut and not merge and solids:
            return session.new_body(self.doc)
        if owner is not None:
            return features.wrap(session, self.doc, owner)
        if solids:
            active = session.active_body(self.doc, create=False)
            return features.wrap(session, self.doc, active if active in solids else solids[-1])
        if cut:
            raise ToolError("NO_SOLID_BODY", "There is no solid to cut yet.", hint="Create a solid first.")
        return session.active_body(self.doc)

    def attach(self, obj) -> None:
        sketches.attach(obj, self.support, self.frame)

    def extrude(self, profile, depth: float, cut: bool, name: str):
        """Pad or pocket a flat outline that is already placed."""
        feature = features._add(self.body, "PartDesign::" + ("Pocket" if cut else "Pad"), name)
        feature.Profile = profile
        feature.Length = depth
        hide(profile)
        return feature


def _finish(place: _Place, feature, before: float, what: str, cut: bool, hint: str = "") -> None:
    features.finish(place.doc, feature, what, hint)
    after = features._volume(place.body)
    if (cut and after >= before - 1e-6) or (not cut and after <= before + 1e-6):
        raise ToolError(
            "NULL_FEATURE",
            f"{what} {'removes no' if cut else 'adds no'} material.",
            hint="Check at, on and plane: it may lie " + ("outside the part." if cut else "inside the part."),
        )


# ---------------------------------------------------------------------------
# primitives
# ---------------------------------------------------------------------------


def primitive(
    session,
    shape: str,
    *,
    plane=None,
    face_index=None,
    at=None,
    rotation: float = 0.0,
    cut: bool = False,
    merge: bool = True,
    centered: bool = False,
    length=None,
    width=None,
    height=None,
    radius=None,
    top_radius=None,
    tube_radius=None,
    top_length=None,
    top_width=None,
    sides=None,
    angle=None,
    unit=None,
    converter=None,
) -> dict:
    """A box, cylinder, cone, sphere, torus, prism or wedge standing on a plane or face."""
    doc = session.require_doc("PART")
    kind = one_of(shape, "shape", tuple(PRIMITIVES))
    given = {
        "length": length, "width": width, "height": height, "radius": radius, "top_radius": top_radius,
        "tube_radius": tube_radius, "top_length": top_length, "top_width": top_width, "sides": sides, "angle": angle,
    }  # fmt: skip
    size = _sizes(kind, given, converter, unit)
    place = _Place(
        session, doc, plane=plane, face_index=face_index, at=at, rotation=rotation, cut=cut, merge=merge,
        converter=converter, unit=unit,
    )  # fmt: skip
    into = cut and place.on_face and kind not in _CENTRED  # a cut on a face goes into the material
    if into and kind == "cone":
        size["radius"], size["top_radius"] = size["top_radius"], size["radius"]
    shift = app().Vector(0, 0, -size["height"] if into else 0)
    turn = app().Rotation()
    if centered and kind == "box":
        shift += app().Vector(-size["length"] / 2, -size["width"] / 2, 0)
    if kind == "wedge":
        turn = app().Rotation(app().Vector(1, 0, 0), 90)  # FreeCAD's wedge stands along its Y axis
        shift += (
            app().Vector(-size["length"] / 2, size["width"] / 2, 0)
            if centered
            else app().Vector(0, size["width"], 0)
        )
    place.frame = place.frame.multiply(app().Placement(shift, turn))
    before = features._volume(place.body)
    feature = features._add(
        place.body,
        f"PartDesign::{'Subtractive' if cut else 'Additive'}{PRIMITIVES[kind][0]}",
        kind.capitalize(),
    )
    _apply(feature, kind, size)
    place.attach(feature)
    _finish(place, feature, before, f"The {kind}", cut)
    return features._report(doc, feature, shape=kind)


def _sizes(kind: str, given: dict, converter, unit) -> dict:
    wanted = PRIMITIVES[kind][1]
    names = [n.rstrip("?") for n in wanted]
    stray = [k for k, v in given.items() if v is not None and k not in names]
    if stray:
        raise ToolError(
            "INVALID_PARAMETER",
            f"{', '.join(stray)} does not apply to a {kind}.",
            hint=f"A {kind} takes {', '.join(names)}.",
        )
    out = {}
    for name in wanted:
        key, optional = name.rstrip("?"), name.endswith("?")
        value = given[key]
        if value is None:
            if not optional:
                raise ToolError(
                    "MISSING_PARAMETER", f"A {kind} needs {key}.", hint=f"It takes {', '.join(names)}."
                )
            continue
        if key in ("angle", "sides"):
            out[key] = value
        else:
            zero_ok = key.startswith("top_")
            out[key] = converter.to_mm(
                value if zero_ok and value == 0 else require_positive(value, key), unit
            )
    if kind == "cone":
        out.setdefault("top_radius", 0.0)
    if kind == "wedge":
        out.setdefault("top_length", out["length"])
        out.setdefault("top_width", 0.0)
    if kind == "prism" and int(out["sides"]) < 3:
        raise ToolError("INVALID_PARAMETER", "A prism needs 3 or more sides.")
    if kind == "torus" and out["tube_radius"] >= out["radius"]:
        raise ToolError("INVALID_PARAMETER", "tube_radius must be smaller than radius.")
    return out


def _apply(feature, kind: str, size: dict) -> None:
    if kind == "wedge":
        inset_x, inset_z = (size["length"] - size["top_length"]) / 2, (size["width"] - size["top_width"]) / 2
        values = {
            "Xmin": 0, "Xmax": size["length"], "Zmin": 0, "Zmax": size["width"], "Ymin": 0, "Ymax": size["height"],
            "X2min": inset_x, "X2max": size["length"] - inset_x, "Z2min": inset_z, "Z2max": size["width"] - inset_z,
        }  # fmt: skip
    else:
        names = {
            "length": "Length", "width": "Width", "height": "Height", "angle": "Angle", "sides": "Polygon",
            "radius": {"cone": "Radius1", "torus": "Radius1", "prism": "Circumradius"}.get(kind, "Radius"),
            "top_radius": "Radius2", "tube_radius": "Radius2",
        }  # fmt: skip
        values = {names[key]: int(value) if key == "sides" else value for key, value in size.items()}
    for name, value in values.items():
        setattr(feature, name, value)


# ---------------------------------------------------------------------------
# booleans
# ---------------------------------------------------------------------------


def boolean(
    session, operation: str, target_index: int, tool_indices: list, *, keep_tools: bool = False
) -> dict:
    """Join, subtract or intersect whole bodies. The target body carries the result."""
    doc = session.require_doc("PART")
    kind = one_of(operation, "operation", tuple(BOOLEANS))
    sketches.exit_sketch(session)
    everything = selection.bodies(doc)
    target = selection.by_index(everything, target_index, "body").obj
    tools = [selection.by_index(everything, i, "body").obj for i in tool_indices]
    tools = [t for t in dict.fromkeys(tools) if t is not target]
    if not tools:
        raise ToolError(
            "INVALID_PARAMETER",
            "The tool bodies are lumps of the target body itself.",
            hint="Lumps of one body are already one object. Build the tool with merge: false.",
        )
    tools = [features.wrap(session, doc, tool) for tool in tools]
    if keep_tools:
        tools = [_copy_of(doc, tool) for tool in tools]
    body = features.wrap(session, doc, target)
    before = features._volume(body)
    apart = kind == "cut" and all(body.Shape.common(t.Shape).Volume < 1e-9 for t in tools)
    feature = features._add(body, "PartDesign::Boolean", "Boolean")
    feature.setObjects(tools)
    set_enum(feature, "Type", BOOLEANS[kind])
    body.Tip = feature
    features.finish(doc, feature, f"The {kind}", "Check that the bodies overlap.")
    after = features._volume(body)
    if apart or after < 1e-9 or (kind != "union" and abs(after - before) < 1e-6 and kind == "cut"):
        raise ToolError("NULL_FEATURE", f"The {kind} changes nothing: the bodies do not overlap.")
    return features._report(doc, feature, operation=kind, target=body.Label, tools=[t.Label for t in tools])


def _copy_of(doc, body):
    copy = doc.addObject("PartDesign::Body", f"{body.Name}_Copy")
    copy.BaseFeature = body
    doc.recompute()
    return copy


# ---------------------------------------------------------------------------
# draft
# ---------------------------------------------------------------------------


def draft_angle(
    session, face_indices: list, angle: float, *, neutral_face=None, neutral_plane=None, reverse=False
) -> dict:
    """Taper faces for moulding. Sizes are kept where the faces meet the neutral plane."""
    doc = session.require_doc("PART")
    sketches.exit_sketch(session)
    if (neutral_face is None) == (neutral_plane is None):
        raise ToolError("MISSING_PARAMETER", "Give the neutral plane: a face or a plane name.")
    if not 0 < abs(float(angle)) < 89:
        raise ToolError("INVALID_PARAMETER", f"angle must be between 0 and 89 degrees, got {angle}.")
    everything = selection.faces(doc)
    chosen = [selection.by_index(everything, i, "face") for i in face_indices]
    neutral = selection.by_index(everything, neutral_face, "face") if neutral_face is not None else None
    feature, body = features._dress(session, doc, chosen, "PartDesign::Draft", "Draft", "face")
    before = features._volume(body)
    if neutral is not None:
        feature.NeutralPlane = (feature.Base[0], [neutral.sub])
    else:
        role = sketches.standard_plane(neutral_plane)
        plane = sketches.origin_plane(body, role) if role else sketches.plane_placement(doc, neutral_plane)[1]
        feature.NeutralPlane = (plane, [""])
    feature.Angle = abs(float(angle))
    feature.Reversed = bool(reverse) != (float(angle) < 0)
    features.finish(
        doc,
        feature,
        "The draft",
        "Pick faces that cross the neutral plane, and select tangent faces together.",
    )
    change = features._volume(body) - before
    if abs(change) < 1e-6:
        raise ToolError(
            "NULL_FEATURE",
            "The draft changes nothing.",
            hint="The faces may be parallel to the neutral plane.",
        )
    return features._report(doc, feature, faces=len(chosen), material="added" if change > 0 else "removed")


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------


def font_file(font: str | None) -> str:
    """A font path from a path, an installed font's file name, or the font FreeCAD ships."""
    if not font:
        return str(Path(app().getResourceDir()) / _FONT)
    direct = user_path(font)
    if direct.is_file():
        return str(direct)
    folders = [
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts",
        Path("/usr/share/fonts"), Path("/Library/Fonts"), Path("/System/Library/Fonts"), Path.home() / ".fonts",
        Path(app().getResourceDir()) / "Mod/TechDraw/Resources/fonts",
    ]  # fmt: skip
    wanted = Path(font).stem.lower()
    for folder in folders:
        if folder.is_dir():
            for path in folder.rglob("*"):
                if path.stem.lower() == wanted and path.suffix.lower() in (".ttf", ".otf"):
                    return str(path)
    raise ToolError(
        "FONT_NOT_FOUND",
        f"There is no font file '{font}'.",
        hint="Give a .ttf or .otf path, or an installed font's file name such as arial. Leave it out for FreeCAD's own font.",
    )


def _shape_string(draft):
    """FreeCAD 26.3 renamed this function; 28.3 drops the old name."""
    return draft.make_shape_string if hasattr(draft, "make_shape_string") else draft.make_shapestring


def text(
    session,
    string: str,
    height: float,
    depth: float,
    *,
    face_index=None,
    plane=None,
    at=None,
    rotation: float = 0.0,
    align: str = "center",
    cut: bool = True,
    font=None,
    unit=None,
    converter=None,
) -> dict:
    """Engraved (``cut``) or raised lettering on a flat face."""
    import Draft

    doc = session.require_doc("PART")
    if not str(string).strip():
        raise ToolError("MISSING_PARAMETER", "text is empty.")
    justify = ALIGNMENTS[one_of(align, "align", tuple(ALIGNMENTS))]
    size = converter.to_mm(require_positive(height, "height"), unit)
    deep = converter.to_mm(require_positive(depth, "depth"), unit)
    place = _Place(
        session, doc, plane=plane, face_index=face_index, at=at, rotation=rotation, cut=cut, merge=True,
        converter=converter, unit=unit,
    )  # fmt: skip
    before = features._volume(place.body)
    outline = _shape_string(Draft)(str(string), font_file(font), size)
    outline.Justification = justify
    outline.Label = "Text_Outline"
    place.body.addObject(outline)
    place.attach(outline)
    if outline.Shape.isNull() or not outline.Shape.Faces:
        raise ToolError(
            "INVALID_PARAMETER", "That font has no outlines for this text.", hint="Try another font."
        )
    feature = place.extrude(outline, deep, cut, "Text")
    _finish(place, feature, before, "The text", cut, "Try another font or a larger height.")
    box = outline.Shape.BoundBox
    return features._report(
        doc, feature, text=str(string), size=[round(v, 3) for v in (box.XLength, box.YLength, box.ZLength)]
    )


# ---------------------------------------------------------------------------
# gears and sprockets
# ---------------------------------------------------------------------------


def _bore(place: _Place, diameter: float) -> None:
    sketch = place.doc.addObject("Sketcher::SketchObject", "Bore_Sketch")
    place.body.addObject(sketch)
    place.attach(sketch)
    builder = sketches._Builder(sketch, 1.0)
    builder.add_circle({"cx": 0, "cy": 0, "radius": diameter / 2}, False)
    builder.apply()
    feature = features._add(place.body, "PartDesign::Pocket", "Bore")
    feature.Profile = sketch
    set_enum(feature, "Type", "ThroughAll")
    feature.Reversed = True  # the wheel stands on the sketch plane
    hide(sketch)
    features.finish(place.doc, feature, "The bore")


def _wheel(place: _Place, outline, width: float, bore, root_diameter: float, name: str):
    if bore is not None and bore >= root_diameter:
        raise ToolError(
            "INVALID_PARAMETER",
            f"The bore ({bore:g} mm) is as large as the root circle ({root_diameter:g} mm).",
        )
    feature = place.extrude(outline, width, False, name)
    features.finish(
        place.doc, feature, f"The {name.lower()}", "Too few teeth or an unusual pressure angle can fail."
    )
    if bore:
        _bore(place, bore)
    return feature


def gear(
    session,
    teeth: int,
    module: float,
    width: float,
    *,
    bore=None,
    pressure_angle: float = 20.0,
    helix_angle: float = 0.0,
    profile_shift: float = 0.0,
    internal: bool = False,
    rim=None,
    plane=None,
    at=None,
    rotation: float = 0.0,
    merge: bool = False,
    unit=None,
    converter=None,
) -> dict:
    """An involute gear: spur, helical, or internal (a ring) with ``rim`` of material outside the teeth."""
    from InvoluteGearFeature import makeInvoluteGear

    doc = session.require_doc("PART")
    count = int(teeth)
    if count < 6:
        raise ToolError("INVALID_PARAMETER", f"A gear needs at least 6 teeth, got {teeth}.")
    if not 0 <= abs(helix_angle) < 60:
        raise ToolError("INVALID_PARAMETER", "helix_angle must be below 60 degrees.")
    size = converter.to_mm(require_positive(module, "module"), unit)
    wide = converter.to_mm(require_positive(width, "width"), unit)
    hole = converter.to_mm(require_positive(bore, "bore"), unit) if bore else None
    if internal and hole:
        raise ToolError("INVALID_PARAMETER", "An internal gear has no bore.", hint="Leave bore out.")
    if internal and helix_angle:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY", "Internal helical gears are not available.", hint="Use helix_angle 0."
        )
    # A helical gear is measured across the teeth, its outline lies in the plane of rotation.
    outline_module = size / math.cos(math.radians(helix_angle))
    pressure = math.degrees(
        math.atan(math.tan(math.radians(pressure_angle)) / math.cos(math.radians(helix_angle)))
    )
    pitch = outline_module * count
    place = _Place(
        session, doc, plane=plane, face_index=None, at=at, rotation=rotation, cut=False, merge=merge,
        converter=converter, unit=unit,
    )  # fmt: skip
    outline = makeInvoluteGear("Gear_Outline")
    owner = body_of(outline)
    if owner is not place.body:
        if owner is not None:
            owner.removeObject(outline)
        place.body.addObject(outline)
    outline.NumberOfTeeth = count
    outline.Modules = outline_module
    outline.PressureAngle = pressure
    outline.ExternalGear = not internal
    outline.ProfileShiftCoefficient = float(profile_shift)
    if internal:
        outline.AddendumCoefficient = 0.6
    place.attach(outline)
    tip = pitch + 2 * size * (1 + profile_shift)
    root = pitch - 2 * size * (1.25 - profile_shift)
    if internal:
        ring = converter.to_mm(require_positive(rim, "rim"), unit) if rim else 2.5 * size
        feature, tip, root = _ring(place, outline, pitch, size, wide, ring)
    elif helix_angle:
        feature = _helical(place, outline, pitch, wide, helix_angle)
        if hole:
            _bore(place, hole)
    else:
        feature = _wheel(place, outline, wide, hole, root, "Gear")
    return features._report(
        doc, feature, teeth=count, pitch_diameter=round(pitch, 6), outside_diameter=round(tip, 6),
        root_diameter=round(root, 6), centre_distance=f"({pitch:.6g} {'-' if internal else '+'} other pitch_diameter) / 2",
    )  # fmt: skip


def _ring(place: _Place, outline, pitch: float, size: float, wide: float, ring: float):
    root = pitch + 2 * 1.25 * size
    outside = root + 2 * ring
    sketch = place.doc.addObject("Sketcher::SketchObject", "Rim_Sketch")
    place.body.addObject(sketch)
    place.attach(sketch)
    builder = sketches._Builder(sketch, 1.0)
    builder.add_circle({"cx": 0, "cy": 0, "radius": outside / 2}, False)
    builder.apply()
    rim = place.extrude(sketch, wide, False, "Rim")
    features.finish(place.doc, rim, "The rim")
    feature = place.extrude(outline, wide, True, "Gear")
    feature.Reversed = True
    features.finish(place.doc, feature, "The internal teeth")
    return feature, outside, root


def _helical(place: _Place, outline, pitch: float, wide: float, helix_angle: float):
    feature = features._add(place.body, "PartDesign::AdditiveHelix", "Gear")
    feature.Profile = outline
    feature.ReferenceAxis = (outline, ["N_Axis"])
    set_enum(feature, "Mode", "pitch-height-angle")
    feature.Pitch = math.pi * pitch / math.tan(math.radians(abs(helix_angle)))
    feature.Height = wide
    feature.LeftHanded = helix_angle < 0
    hide(outline)
    features.finish(place.doc, feature, "The helical gear", "Try a smaller helix_angle or width.")
    return feature


def _sprocket_outline(doc):
    """FreeCAD's sprocket object. Its own maker needs a window; the object itself does not."""
    from SprocketFeature import Sprocket

    if gui() is not None:
        from SprocketFeature import makeSprocket

        return makeSprocket("Sprocket_Outline")
    obj = doc.addObject("Part::Part2DObjectPython", "Sprocket_Outline")
    proxy = Sprocket.__new__(Sprocket)
    proxy.Type = "Sprocket"
    proxy._ensure_properties(obj, is_restore=False)
    obj.addProperty(
        "App::PropertyEnumeration", "SprocketReference", "Sprocket", "Sprocket Reference", locked=True
    )
    obj.SprocketReference = [row[3] for row in Sprocket.SprocketReferenceRollerTable.values()]
    obj.Proxy = proxy
    provide(obj, "SprocketFeature", "ViewProviderSprocket")
    return obj


def chains() -> dict[str, tuple[float, float, float]]:
    """Chain name -> pitch, roller diameter and sprocket width in millimetres."""
    from SprocketFeature import Sprocket

    return {
        name: tuple(round(v * 25.4, 6) for v in (pitch, roller, wide))
        for pitch, roller, wide, name in Sprocket.SprocketReferenceRollerTable.values()
    }


def sprocket(
    session,
    teeth: int,
    *,
    chain=None,
    pitch=None,
    roller_diameter=None,
    width=None,
    bore=None,
    plane=None,
    at=None,
    rotation: float = 0.0,
    merge: bool = False,
    unit=None,
    converter=None,
) -> dict:
    """A roller chain sprocket, from a standard chain or its pitch and roller diameter."""
    doc = session.require_doc("PART")
    if int(teeth) < 6:
        raise ToolError("INVALID_PARAMETER", f"A sprocket needs at least 6 teeth, got {teeth}.")
    known = chains()
    if chain:
        words = str(chain).lower().split()
        name = next((n for n in known if n.lower() == str(chain).lower()), None)
        name = name or next((n for n in known if all(w in n.lower().split() for w in words)), None)
        if name is None:
            raise ToolError(
                "CHAIN_NOT_FOUND", f"Unknown chain '{chain}'.", hint=f"One of: {', '.join(known)}."
            )
        step, roller, wide = known[name]
    elif pitch and roller_diameter:
        name = None
        step, roller = converter.to_mm(pitch, unit), converter.to_mm(roller_diameter, unit)
        wide = None
    else:
        raise ToolError(
            "MISSING_PARAMETER",
            "Give chain, or pitch and roller_diameter.",
            hint=f"Chains: {', '.join(known)}.",
        )
    if width:
        wide = converter.to_mm(require_positive(width, "width"), unit)
    if not wide:
        raise ToolError("MISSING_PARAMETER", "A sprocket without a standard chain needs width.")
    place = _Place(
        session, doc, plane=plane, face_index=None, at=at, rotation=rotation, cut=False, merge=merge,
        converter=converter, unit=unit,
    )  # fmt: skip
    outline = _sprocket_outline(doc)
    if body_of(outline) is not place.body:
        place.body.addObject(outline)
    if name:
        outline.SprocketReference = name
    outline.NumberOfTeeth = int(teeth)
    outline.Pitch, outline.RollerDiameter, outline.Thickness = step, roller, wide
    place.attach(outline)
    diameter = step / math.sin(math.pi / int(teeth))
    hole = converter.to_mm(require_positive(bore, "bore"), unit) if bore else None
    feature = _wheel(place, outline, wide, hole, diameter - roller, "Sprocket")
    return features._report(
        doc, feature, teeth=int(teeth), chain=name, pitch_diameter=round(diameter, 6), width=wide,
        outside_diameter=round(max(getattr(outline.Shape.BoundBox, f"{axis}Length") for axis in "XYZ"), 3),
    )  # fmt: skip


# ---------------------------------------------------------------------------
# meshes
# ---------------------------------------------------------------------------


def mesh(
    session,
    file_path: str,
    *,
    scale: float = 1.0,
    at=None,
    repair: bool = True,
    tolerance=None,
    unit=None,
    converter=None,
) -> dict:
    """Bring a triangle mesh in as a solid that other features can cut and join."""
    import Mesh
    import Part

    doc = session.require_doc("PART")
    sketches.exit_sketch(session)
    path = user_path(file_path)
    if not path.is_file():
        raise ToolError("FILE_NOT_FOUND", f"No mesh file at '{path}'.")
    data = Mesh.Mesh(str(path))
    if data.CountFacets == 0:
        raise ToolError("IMPORT_FAILED", "The mesh file holds no triangles.")
    fixed = _repair(data) if repair else []
    if not data.isSolid():
        raise ToolError(
            "MESH_NOT_CLOSED",
            "The mesh has holes, so it is not a solid.",
            hint="Close it in a mesh tool, or bring it in as a surface: surface type from_mesh.",
            details={"triangles": data.CountFacets, "repaired": fixed},
        )
    if scale != 1.0:
        matrix = app().Matrix()
        matrix.scale(scale, scale, scale)
        data.transform(matrix)
    shape = Part.Shape()
    shape.makeShapeFromMesh(data.Topology, converter.to_mm(tolerance, unit) if tolerance else 0.05)
    solid = Part.makeSolid(shape).removeSplitter()
    if solid.Volume < 0:
        solid.reverse()
    if at:
        solid.translate(vector(converter.points_to_mm(list(at), unit)))
    raw = doc.addObject("Part::Feature", path.stem)
    raw.Shape = solid
    doc.recompute()
    body = features.wrap(session, doc, raw)
    out = {"feature": body.Label, "triangles": data.CountFacets, "faces": len(solid.Faces), "linked": False}
    if fixed:
        out["repaired"] = fixed
    return {**out, "body": selection.body_summary(doc)}


def _repair(data) -> list[str]:
    done = []
    for problem, check, fix in (
        ("wrong triangle directions", data.hasNonUniformOrientedFacets, data.harmonizeNormals),
        ("doubled points", lambda: True, data.removeDuplicatedPoints),
        ("doubled triangles", data.hasInvalidPoints, data.removeDuplicatedFacets),
        ("non-manifold edges", data.hasNonManifolds, data.removeNonManifolds),
        ("self-intersections", data.hasSelfIntersections, data.fixSelfIntersections),
    ):
        before = data.CountFacets, data.CountPoints
        if check():
            fix()
            if problem == "wrong triangle directions" or before != (data.CountFacets, data.CountPoints):
                done.append(problem)
    if not data.isSolid():
        data.fillupHoles(500)
        if data.isSolid():
            done.append("holes")
    return done


__all__ = [
    "BOOLEANS",
    "PRIMITIVES",
    "boolean",
    "chains",
    "draft_angle",
    "gear",
    "mesh",
    "primitive",
    "sprocket",
    "text",
]
