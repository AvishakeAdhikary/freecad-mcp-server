"""Appearances, scene, decals, pictures of the model and studio renders.

Lights, cameras, backgrounds and display states are stored in the document and used by
``render`` and ``get_view``. They never touch FreeCAD's own window settings, which belong to
the user and apply to every document.
"""

from __future__ import annotations

import base64
import json
import math
import re
from pathlib import Path

from ...util.result import ToolError, one_of
from .. import components, looks, options, picture, raster, selection
from ..session import app, gui, is_type, require_object, user_path, vector

STORE = "freecad_mcp.scene"
TARGETS = ("part", "face", "body", "feature", "component")
IMAGE_SUFFIXES = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}
_MAX_SIDE = 4096
_MAX_SAMPLES = 14_000_000


# ---------------------------------------------------------------------------
# what the document remembers
# ---------------------------------------------------------------------------


def _load(doc) -> dict:
    state = json.loads((doc.Meta or {}).get(STORE) or "{}")
    return {"scene": {}, "lights": {}, "cameras": {}, "render": {}, "states": {}, "state": "Default", **state}


def _save(doc, state: dict) -> None:
    doc.Meta = {**doc.Meta, STORE: json.dumps(state, separators=(",", ":"))}


def _rgb(color, label: str = "color") -> tuple[float, float, float]:
    if isinstance(color, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", color.strip()):
        text = color.strip().lstrip("#")
        return tuple(int(text[i : i + 2], 16) / 255 for i in (0, 2, 4))
    numbers = isinstance(color, (list, tuple)) and all(
        type(c) in (int, float) and 0 <= c <= 255 for c in color
    )
    if numbers and len(color) == 3:
        return tuple(c / 255 for c in color)
    raise ToolError("INVALID_PARAMETER", f"{label} is [r, g, b] with 0-255 each, or '#rrggbb'.")


def _bytes(color) -> list[int]:
    return [round(c * 255) for c in color]


# ---------------------------------------------------------------------------
# appearance
# ---------------------------------------------------------------------------

APPEARANCE_ACTIONS = ("apply", "read", "remove", "copy", "paste", "list_materials")


def appearance(
    session,
    action: str,
    *,
    target: str = "part",
    index=None,
    name=None,
    color=None,
    transparency: float = 0.0,
    material=None,
) -> dict:
    """Colour a part, body, feature, component or single face."""
    doc = session.require_doc("PART", "ASSEMBLY")
    verb = one_of(action, "action", APPEARANCE_ACTIONS)
    if verb == "list_materials":
        return {"action": verb, "materials": sorted(_cards())}
    kind = one_of(target, "target", TARGETS)
    owners = _owners(doc, kind, index, name)
    out = {"action": verb, "target": kind}
    if verb == "read":
        return {**out, **_describe(_current(*owners[0]))}
    if verb == "copy":
        session.look_clipboard = _current(*owners[0])
        return {**out, **_describe(session.look_clipboard)}
    if verb == "remove":
        look = None
    elif verb == "paste":
        look = getattr(session, "look_clipboard", None)
        if look is None:
            raise ToolError(
                "MISSING_PARAMETER", "Nothing was copied yet.", hint="appearance(action='copy') first."
            )
    else:
        look = _wanted_look(color, transparency, material)
    for obj, numbers in owners:
        _paint(obj, numbers, look)
    return {**out, **_describe(_current(*owners[0])), "faces": sum(len(n or ()) for _o, n in owners) or None}


def _wanted_look(color, transparency, material) -> dict:
    if material:
        cards = _cards()
        found = cards.get(material) or next(
            (c for n, c in cards.items() if n.lower() == str(material).lower()), None
        )
        if found is None:
            near = [n for n in cards if str(material).lower().split()[0] in n.lower()]
            raise ToolError(
                "MATERIAL_NOT_FOUND",
                f"There is no appearance '{material}'.",
                hint="appearance(action='list_materials') lists them; color='#rrggbb' always works.",
                details={"suggestions": near[:15]} if near else None,
            )
        return {**looks.look_of_card(found), "material": found.Name}
    if color is None:
        raise ToolError("MISSING_PARAMETER", "apply needs color or material.")
    if not 0 <= float(transparency) <= 1:
        raise ToolError("INVALID_PARAMETER", "transparency runs from 0 (solid) to 1 (invisible).")
    return {"color": _rgb(color), "transparency": float(transparency), "shine": looks.PLAIN["shine"]}


def _cards() -> dict:
    import Materials

    return {m.Name: m for m in Materials.MaterialManager().Materials.values() if m.AppearanceModels}


def _describe(look: dict) -> dict:
    out = {"color": _bytes(look["color"]), "transparency": look.get("transparency", 0.0)}
    if look.get("material"):
        out["material"] = look["material"]
    return out


def _owners(doc, kind: str, index, name) -> list[tuple]:
    """``(object, face numbers or None for all of it)`` that the call is about."""
    if kind == "component":
        assembly = components.root(doc)
        if assembly is None or not name:
            raise ToolError(
                "MISSING_PARAMETER", "target='component' needs an assembly and the component's name."
            )
        component = components.require(assembly, name)
        if is_type(component, "App::Link"):
            return [(component, None)]
        return [(leaf, None) for _path, leaf in components.leaves(component)]
    if kind in ("face", "body"):
        entities = selection.faces(doc, True) if kind == "face" else selection.bodies(doc)
        entity = selection.by_index(entities, index, kind)
        if kind == "face":
            return [(entity.obj, [int(entity.sub[4:])])]
        if not entity.sub:
            return [(entity.obj, None)]
        return [(entity.obj, _face_numbers(entity.obj, entity.shape.Faces))]
    if kind == "feature":
        if not name:
            raise ToolError("MISSING_PARAMETER", "target='feature' needs the feature's name.")
        chosen: dict[str, tuple] = {}
        for entity in selection.of_feature(require_object(doc, name), selection.faces(doc, True)):
            chosen.setdefault(entity.obj.Name, (entity.obj, []))[1].append(int(entity.sub[4:]))
        if not chosen:
            raise ToolError("NOTHING_TO_SHOW", f"No face of the finished part comes from '{name}'.")
        return list(chosen.values())
    assembly = components.root(doc)
    if assembly is not None and components.children(assembly):
        return [
            owner for c in components.children(assembly) for owner in _owners(doc, "component", None, c.Label)
        ]
    found = selection.results(doc)
    if not found:
        raise ToolError("NO_SOLID_BODY", "There is no body to colour.")
    return [(obj, None) for obj in found]


def _face_numbers(obj, faces: list) -> list[int]:
    hashes = {f.hashCode() for f in faces}
    return [n for n, f in enumerate(obj.Shape.Faces, start=1) if f.hashCode() in hashes]


def _current(obj, numbers) -> dict:
    """The look of the first face concerned."""
    shape = getattr(obj, "Shape", None)
    look = looks.look_of(obj, len(shape.Faces) if shape is not None else 0)
    face = look["faces"].get(numbers[0]) if numbers else None
    return face or look["all"] or dict(looks.PLAIN)


def _paint(obj, numbers, look: dict | None) -> None:
    record = looks.record_of(obj)
    if numbers is None:
        record = {"all": look}
    else:
        faces = dict(record.get("faces") or {})
        for number in numbers:
            faces.pop(str(number), None)
            if look is not None:
                faces[str(number)] = look
        record["faces"] = faces
    looks.store(obj, record)


# ---------------------------------------------------------------------------
# scene
# ---------------------------------------------------------------------------

SCENE_ELEMENTS = {
    "scene": ("read", "update", "reset"),
    "light": ("list", "add", "delete"),
    "camera": ("list", "add", "update", "delete"),
    "display_state": ("list", "create", "apply", "delete", "rename"),
}
BACKGROUNDS = ("none", "plain", "graduated", "image")
_SCENE_FIELDS = {
    "background_type": "choice", "background_top_color": "color", "background_bottom_color": "color",
    "background_image": "file", "floor": "bool", "floor_offset": "length", "floor_shadows": "bool", "floor_color": "color",
}  # fmt: skip
_UNSUPPORTED_SCENE = {
    "environment_image": "FreeCAD has no environment lighting", "environment_rotation": "FreeCAD has no environment lighting",
    "floor_reflections": "the renderer draws shadows, not reflections",
}  # fmt: skip
LIGHT_TYPES = ("ambient", "directional", "point", "spot")


def scene(
    session,
    element: str,
    action: str,
    *,
    name=None,
    new_name=None,
    settings=None,
    file_path=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    kind = one_of(element, "element", tuple(SCENE_ELEMENTS))
    if file_path:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "FreeCAD has no scene files.",
            hint="scene(element='scene', action='update', settings=...).",
        )
    verb = one_of(action, "action", SCENE_ELEMENTS[kind])
    state = _load(doc)
    if kind == "scene":
        out = _scene(state, verb, settings, unit, converter)
    elif kind == "light":
        out = _light(state, verb, name, settings, unit, converter)
    elif kind == "camera":
        out = _camera(state, verb, name, settings, unit, converter)
    else:
        out = _display_state(doc, state, verb, name, new_name)
    if verb not in ("read", "list"):
        _save(doc, state)
    return {"element": kind, "action": verb, **out}


def _checked(settings, fields: dict, unit, converter) -> dict:
    settings = settings or {}
    for key in settings:
        if key in _UNSUPPORTED_SCENE and key not in fields:
            raise ToolError("UNSUPPORTED_CAPABILITY", f"{key}: {_UNSUPPORTED_SCENE[key]}.")
    kinds = {k: v if v in ("bool", "length", "number") else "text" for k, v in fields.items()}
    plain = {k: v for k, v in settings.items() if fields.get(k) not in ("color", "point")}
    out = options.parse_options(plain, kinds, "settings", converter, unit)
    for key, value in settings.items():
        if fields.get(key) == "color":
            out[key] = _rgb(value, key)
        elif fields.get(key) == "point":
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ToolError("INVALID_PARAMETER", f"{key} is [x, y, z].")
            out[key] = list(converter.points_to_mm(list(value), unit))
        elif fields.get(key) == "file":
            path = user_path(value)
            if picture.read_image(str(path)) is None:
                raise ToolError("FILE_NOT_FOUND", f"{key}: '{path}' is not an image that can be read.")
            out[key] = str(path)
    return out


def _scene(state: dict, verb: str, settings, unit, converter) -> dict:
    if verb == "reset":
        state["scene"] = {}
    elif verb == "update":
        given = _checked(settings, _SCENE_FIELDS, unit, converter)
        if not given:
            raise ToolError("MISSING_PARAMETER", "update needs settings.", hint=", ".join(_SCENE_FIELDS))
        if "background_type" in given:
            given["background_type"] = one_of(given["background_type"], "background_type", BACKGROUNDS)
        elif "background_image" in given:
            given["background_type"] = "image"
        state["scene"].update(given)
        if state["scene"].get("background_type") == "image" and not state["scene"].get("background_image"):
            raise ToolError("MISSING_PARAMETER", "background_type='image' needs background_image.")
    shown = {"background_type": "graduated", "floor": True, "floor_shadows": True, **state["scene"]}
    return {"settings": {k: _bytes(v) if k.endswith("color") else v for k, v in shown.items()}}


def _light(state: dict, verb: str, name, settings, unit, converter) -> dict:
    lights = state["lights"]
    if verb == "add":
        fields = {"type": "text", "color": "color", "position": "point", "target": "point", "direction": "text",
                  "intensity": "number", "cone_angle": "number", "shadows": "bool",
                  "x": "length", "y": "length", "z": "length"}  # fmt: skip
        direction = (settings or {}).get("direction")
        given = _checked(
            {k: v for k, v in (settings or {}).items() if k != "direction"}, fields, unit, converter
        )
        kind = one_of(given.pop("type", "directional"), "type", LIGHT_TYPES)
        if any(k in given for k in "xyz"):
            given["position"] = [given.pop(k, 0.0) for k in "xyz"]
        if kind in ("point", "spot") and "position" not in given:
            raise ToolError("MISSING_PARAMETER", f"A {kind} light needs position [x, y, z].")
        if direction is not None:
            given["direction"] = list(vector(direction).normalize())
        label = name or f"{kind.capitalize()}{sum(v['type'] == kind for v in lights.values()) + 1}"
        lights[label] = {"type": kind, **given}
    elif verb == "delete":
        _drop(lights, name, "light")
    return {
        "lights": [
            {"name": n, **{k: _bytes(v) if k == "color" else v for k, v in v.items()}}
            for n, v in lights.items()
        ],
        **({} if lights else {"note": "No own lights: the standard studio light follows the camera."}),
    }


def _drop(table: dict, name, noun: str) -> None:
    if name not in table:
        raise ToolError(
            f"{noun.upper().replace(' ', '_')}_NOT_FOUND",
            f"There is no {noun} '{name}'.",
            hint=f"Existing: {', '.join(table) or 'none'}.",
        )
    del table[name]


def _camera(state: dict, verb: str, name, settings, unit, converter) -> dict:
    cameras = state["cameras"]
    if verb in ("add", "update"):
        fields = {
            "type": "text",
            "position": "point",
            "target": "point",
            "field_of_view": "number",
            "height": "length",
        }
        given = _checked(settings, fields, unit, converter)
        label = name or (settings or {}).get("id") or f"Camera{len(cameras) + 1}"
        if verb == "update" and label not in cameras:
            raise ToolError(
                "CAMERA_NOT_FOUND",
                f"There is no camera '{label}'.",
                hint=f"Existing: {', '.join(cameras) or 'none'}.",
            )
        entry = {
            **cameras.get(label, {"type": "perspective", "target": [0, 0, 0], "field_of_view": 35.0}),
            **given,
        }
        entry["type"] = one_of(entry["type"], "type", ("perspective", "parallel"))
        if "position" not in entry:
            raise ToolError("MISSING_PARAMETER", "A camera needs position [x, y, z].")
        if math.dist(entry["position"], entry["target"]) < 1e-6:
            raise ToolError("INVALID_PARAMETER", "The camera's position and target are the same point.")
        if not 1 <= entry["field_of_view"] <= 120:
            raise ToolError("INVALID_PARAMETER", "field_of_view is 1 to 120 degrees.")
        cameras[label] = entry
    elif verb == "delete":
        _drop(cameras, name, "camera")
    return {"cameras": [{"name": n, **c} for n, c in cameras.items()], "unit": "mm"}


def _display_state(doc, state: dict, verb: str, name, new_name) -> dict:
    states = state["states"]
    states.setdefault("Default", None)
    if verb != "list" and not name:
        raise ToolError("MISSING_PARAMETER", "A display state needs a name.")
    if verb not in ("list", "create") and name not in states:
        raise ToolError(
            "STATE_NOT_FOUND", f"There is no display state '{name}'.", hint=f"Existing: {', '.join(states)}."
        )
    # The active state is whatever the document shows now, so remember it before leaving it.
    states[state["state"]] = _snapshot(doc)
    if verb == "create":
        if name in states:
            raise ToolError("ALREADY_EXISTS", f"There already is a display state '{name}'.")
        states[name] = _snapshot(doc)
        state["state"] = name
    elif verb == "apply":
        _restore(doc, states[name])
        state["state"] = name
    elif verb == "delete":
        if name == state["state"]:
            raise ToolError("STATE_ACTIVE", f"'{name}' is active.", hint="Apply another display state first.")
        del states[name]
    elif verb == "rename":
        if not new_name or new_name in states:
            raise ToolError("INVALID_PARAMETER", "rename needs a new_name that is not taken.")
        state["states"] = {new_name if k == name else k: v for k, v in states.items()}
        if state["state"] == name:
            state["state"] = new_name
    return {"display_states": list(state["states"]), "active": state["state"]}


def _snapshot(doc) -> dict:
    """Visibility and colour of everything that can be seen on its own."""
    assembly = components.root(doc)
    shown = components.children(assembly) if assembly is not None else selection.results(doc)
    return {o.Name: {"visible": bool(o.Visibility), "look": looks.record_of(o)} for o in shown}


def _restore(doc, snapshot: dict | None) -> None:
    for name, entry in (snapshot or {}).items():
        obj = doc.getObject(name)
        if obj is None:
            continue
        obj.Visibility = entry["visible"]
        if entry["look"] != looks.record_of(obj):
            looks.store(obj, entry["look"])


# ---------------------------------------------------------------------------
# decals
# ---------------------------------------------------------------------------

DECAL_ACTIONS = ("create", "list", "read", "update", "delete")
_DECAL_FIELDS = {
    "width": "length",
    "height": "length",
    "x": "length",
    "y": "length",
    "rotation": "angle",
    "hidden": "bool",
}
_ID = "McpDecal"


def decal(
    session,
    action: str,
    *,
    decal_id=None,
    image=None,
    face_indices=None,
    settings=None,
    unit=None,
    converter=None,
) -> dict:
    """Pictures lying on flat faces."""
    doc = session.require_doc("PART", "ASSEMBLY")
    verb = one_of(action, "action", DECAL_ACTIONS)
    if verb == "list":
        return {"action": verb, "decals": [_describe_decal(d) for d in _decals(doc)]}
    settings = dict(settings or {})
    for key in ("mask_type", "mask_file", "mask_invert"):
        if settings.pop(key, None) not in (None, "none", "image_alpha", False):
            raise ToolError(
                "UNSUPPORTED_CAPABILITY",
                f"FreeCAD decals have no {key}.",
                hint="Use a PNG with a transparent background.",
            )
    given = options.parse_options(settings, _DECAL_FIELDS, "a decal", converter, unit)
    if verb == "create":
        return {"action": verb, "decals": _create_decals(doc, image, face_indices, given)}
    found = next((d for d in _decals(doc) if getattr(d, _ID) == decal_id), None)
    if found is None:
        raise ToolError(
            "DECAL_NOT_FOUND", f"There is no decal {decal_id!r}.", hint="decal(action='list') lists the ids."
        )
    if verb == "delete":
        doc.removeObject(found.Name)
        return {"action": verb, "deleted": decal_id}
    if verb == "update":
        if not given:
            raise ToolError("MISSING_PARAMETER", "update needs settings.", hint=", ".join(_DECAL_FIELDS))
        _arrange(found, given)
    return {"action": verb, **_describe_decal(found)}


def _decals(doc) -> list:
    return [o for o in doc.Objects if is_type(o, "Image::ImagePlane") and _ID in o.PropertiesList]


def _create_decals(doc, image, face_indices, given: dict) -> list[dict]:
    path = user_path(image or "")
    if not image or not path.is_file():
        raise ToolError("FILE_NOT_FOUND", f"There is no image file '{image}'.")
    texture = picture.read_image(str(path))
    if texture is None:
        raise ToolError(
            "UNSUPPORTED_FORMAT", f"'{path.name}' is not an image that can be read.", hint="PNG or JPEG work."
        )
    if not face_indices:
        raise ToolError(
            "MISSING_PARAMETER", "A decal needs face_indices.", hint="analyze_model(faces) lists the faces."
        )
    aspect = texture.shape[1] / texture.shape[0]
    faces = selection.faces(doc, True)
    out = []
    for index in face_indices:
        entity = selection.by_index(faces, index, "face")
        if entity.shape.Surface.TypeId != "Part::GeomPlane":
            raise ToolError(
                "UNSUPPORTED_CAPABILITY", f"Face {index} is not flat; FreeCAD lays pictures on flat faces only.",
                hint="Put the decal on a flat face, or engrave it: the text op, or a sketch and a cut.",
            )  # fmt: skip
        out.append(_describe_decal(_place_decal(doc, entity, str(path), aspect, given)))
    return out


def _place_decal(doc, entity, path: str, aspect: float, given: dict):
    from .sketches import frame_for

    face = entity.shape
    point = (
        face.CenterOfMass if face.isInside(face.CenterOfMass, 1e-4, True) else selection.interior_point(face)
    )
    frame = frame_for(selection.normal_at(face, point), point)
    frame.Base = point
    local = face.copy()
    local.transformShape(frame.inverse().toMatrix(), True)
    room = (local.BoundBox.XLength, local.BoundBox.YLength)
    made = doc.addObject("Image::ImagePlane", "Decal")
    made.addProperty("App::PropertyInteger", _ID, "MCP", "Decal number", 4)
    made.addProperty("App::PropertyString", "McpFrame", "MCP", "Where the face is", 4)
    setattr(made, _ID, max([getattr(d, _ID) for d in _decals(doc)] + [0]) + 1)
    made.ImageFile = path
    width = given.get("width") or (
        given["height"] * aspect if given.get("height") else min(room[0], room[1] * aspect) * 0.8
    )
    made.McpFrame = json.dumps(
        {"frame": list(frame.toMatrix().A), "on": f"{entity.sub}@{entity.obj.Label}", "aspect": aspect}
    )
    _arrange(made, {"x": 0.0, "y": 0.0, "rotation": 0.0, **given, "width": width})
    return made


def _arrange(plane, given: dict) -> None:
    fc = app()
    record = json.loads(plane.McpFrame)
    if "height" in given and "width" not in given:
        given = {**given, "width": given["height"] * record["aspect"]}
    if any(given.get(k, 1) <= 0 for k in ("width", "height")):
        raise ToolError("INVALID_PARAMETER", "A decal's width and height must be above 0.")
    place = {
        **record.get("place", {"x": 0.0, "y": 0.0, "rotation": 0.0}),
        **{k: given[k] for k in ("x", "y", "rotation") if k in given},
    }
    if "width" in given:
        plane.XSize = given["width"]
        plane.YSize = given.get("height") or given["width"] / record["aspect"]
    record["place"] = place
    plane.McpFrame = json.dumps(record)
    turn = fc.Placement(
        fc.Vector(place["x"], place["y"], 0.02), fc.Rotation(fc.Vector(0, 0, 1), place["rotation"])
    )
    plane.Placement = fc.Placement(fc.Matrix(*record["frame"])) * turn
    if "hidden" in given:
        plane.Visibility = not given["hidden"]


def _describe_decal(plane) -> dict:
    record = json.loads(plane.McpFrame)
    return {
        "id": getattr(plane, _ID), "name": plane.Label, "on": record["on"], "hidden": not plane.Visibility,
        "width": round(plane.XSize.Value, 4), "height": round(plane.YSize.Value, 4), **record["place"], "unit": "mm, degrees",
    }  # fmt: skip


# ---------------------------------------------------------------------------
# pictures
# ---------------------------------------------------------------------------


def get_view(
    session, view="isometric", *, style="shaded_edges", labels="none", width=800, height=600, only=None, hide=None,
    focus=None, highlight=None, section=None, output_path=None, unit=None, converter=None,
) -> dict:  # fmt: skip
    """A picture of the active document; several views come as one picture."""
    doc = session.active_doc()
    width, height = _size(width, height)
    if session.doc_type(doc) == "DRAWING":
        return _deliver(_sheet_pixels(session, doc, width), output_path, {"sheet": _sheet_name(doc)})
    if view == "current":
        return _window_view(doc, width, height, output_path)
    labels = one_of(labels, "labels", picture.LABELS)
    style = one_of(style, "style", picture.STYLES)
    views = _views(doc, view)
    model = picture.collect(doc, only, tuple(hide or ()))
    normal = None
    if section:
        from .analysis import section_plane

        normal, point = section_plane(doc, section, unit, converter)
        picture.cut_away(model, normal, point)
        if view == "isometric":
            views = [("section", tuple(-normal * 1.0 + vector((-0.25, 0.25, -0.2))))]
    _highlight(model, highlight)
    picture.build(model, style, edge_numbers=labels == "edges")
    points = model.points()
    if not len(points):
        raise ToolError("NOTHING_TO_SHOW", f"'{doc.Label}' has nothing to show yet.")
    around = _focus_points(doc, focus, points)
    across = math.ceil(math.sqrt(len(views)))
    tile = (max(200, width // across), max(150, height // math.ceil(len(views) / across)))
    background = _backdrop(_load(doc)["scene"])
    tiles, cameras, shown = [], [], 0
    for _name, direction in views:
        camera = picture.camera_for(direction, around, tile[0] / tile[1])
        pixels, done = picture.paint(model, camera, *tile, background=background, labels=labels)
        tiles.append(pixels)
        cameras.append(camera)
        shown += done
    out: dict = {"views": [n for n, _d in views], "mm_per_pixel": round(cameras[0].height / tile[1], 5)}
    if labels != "none":
        out["labels"] = {"kind": labels, "shown": shown}
        if labels == "components":
            out["labels"]["names"] = model.legend
    return _deliver(picture.sheet(tiles), output_path, out)


def _size(width, height) -> tuple[int, int]:
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError):
        raise ToolError("INVALID_PARAMETER", "width and height are whole numbers of pixels.") from None
    if not (64 <= width <= _MAX_SIDE and 64 <= height <= _MAX_SIDE):
        raise ToolError("INVALID_PARAMETER", f"width and height run from 64 to {_MAX_SIDE} pixels.")
    return width, height


def _views(doc, view) -> list[tuple]:
    """``(name, direction or camera)`` per picture tile."""
    cameras = _load(doc)["cameras"]
    if view == "standard":
        view = ["front", "right", "top", "isometric"]
    wanted = (
        view
        if isinstance(view, (list, tuple)) and view and isinstance(view[0], (str, list, tuple))
        else [view]
    )
    if len(wanted) > 9:
        raise ToolError("INVALID_PARAMETER", "At most 9 views fit in one picture.")
    out = []
    for item in wanted:
        if isinstance(item, str) and item in cameras:
            out.append((item, _own_camera(cameras[item])))
        elif isinstance(item, str) and item not in picture.VIEWS and cameras:
            raise ToolError(
                "INVALID_PARAMETER",
                f"There is no view '{item}'.",
                hint=f"{', '.join(picture.VIEWS)}, {', '.join(cameras)}.",
            )
        else:
            out.append((item if isinstance(item, str) else str(list(item)), item))
    return out


def _own_camera(entry: dict) -> raster.Camera:
    eye, target = entry["position"], entry["target"]
    distance = math.dist(eye, target)
    direction = tuple(b - a for a, b in zip(eye, target, strict=True))
    if entry["type"] == "parallel":
        return raster.Camera(direction, (0, 0, 1), tuple(target), entry.get("height") or distance)
    angle = entry["field_of_view"]
    height = 2 * distance * math.tan(math.radians(angle) / 2)
    return raster.Camera(direction, (0, 0, 1), tuple(target), height, angle, distance)


def _highlight(model, numbers) -> None:
    if not numbers:
        return
    left = set(numbers)
    for item in model.items:
        inside = {n for n in numbers if item.first_face <= n < item.first_face + len(item.shape.Faces)}
        if inside and not item.number:
            faces = dict(item.look.get("faces") or {})
            for n in inside:
                faces[n - item.first_face + 1] = {
                    "color": (1.0, 0.55, 0.05),
                    "transparency": 0.0,
                    "shine": 0.1,
                }
            item.look = {**item.look, "faces": faces}
            left -= inside
    if left:
        raise ToolError(
            "INVALID_INDEX",
            f"There is no face {sorted(left)[0]!r}.",
            hint="highlight takes face numbers of a part.",
        )


def _focus_points(doc, focus, points):
    """What the camera frames: all of it, or one feature or component."""
    if not focus:
        return points
    import numpy as np

    assembly = components.root(doc)
    if assembly is not None:
        box = components.global_shape(components.require(assembly, focus)).BoundBox
    else:
        found = selection.of_feature(require_object(doc, focus), selection.faces(doc, True))
        if not found:
            raise ToolError("NOTHING_TO_SHOW", f"No face of the finished part comes from '{focus}'.")
        box = app().BoundBox()
        for entity in found:
            box.add(entity.shape.BoundBox)
    box.enlarge(box.DiagonalLength * 0.15 + 0.5)
    return np.array(
        [(x, y, z) for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax) for z in (box.ZMin, box.ZMax)]
    )


def _backdrop(settings: dict):
    kind = settings.get("background_type", "graduated")
    top = tuple(settings.get("background_top_color") or picture.PAPER[0])
    if kind == "none":
        return (1.0, 1.0, 1.0)
    if kind == "plain":
        return top
    if kind == "image":
        image = picture.read_image(settings["background_image"])
        if image is not None:
            return image
    return (top, tuple(settings.get("background_bottom_color") or picture.PAPER[1]))


def _deliver(pixels, output_path, out: dict) -> dict:
    """The picture as a file when a path was given, otherwise inside the answer."""
    out = {"width": pixels.shape[1], "height": pixels.shape[0], **out}
    if output_path:
        target = user_path(output_path)
        write_picture(pixels, target)
        return {**out, "path": str(target), "bytes": target.stat().st_size}
    return {**out, "png": base64.b64encode(raster.png(pixels)).decode()}


def write_picture(pixels, target: Path) -> None:
    kind = IMAGE_SUFFIXES.get(target.suffix.lower())
    if kind is None:
        raise ToolError(
            "UNSUPPORTED_FORMAT", f"Pictures end in {', '.join(IMAGE_SUFFIXES)}, not '{target.suffix}'."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "PNG":
        target.write_bytes(raster.png(pixels))
        return
    try:
        from PIL import Image
    except ImportError:
        raise ToolError(
            "UNSUPPORTED_FORMAT", "This FreeCAD has no Pillow, so only PNG works.", hint="Use a .png path."
        ) from None
    import numpy as np

    Image.fromarray((np.clip(pixels, 0, 1) * 255 + 0.5).astype(np.uint8)).save(
        str(target), kind, **({"quality": 92} if kind == "JPEG" else {})
    )


def _window_view(doc, width: int, height: int, output_path) -> dict:
    """Exactly what the user sees, from FreeCAD's window."""
    window = gui()
    if window is None:
        raise ToolError(
            "REQUIRES_GUI", "view='current' is what FreeCAD's window shows, and FreeCAD runs headless.",
            hint="Any other view works without a window.",
        )  # fmt: skip
    import tempfile

    view = next((v for v in window.getDocument(doc.Name).mdiViewsOfType("Gui::View3DInventor")), None)
    if view is None:
        raise ToolError(
            "REQUIRES_GUI", f"'{doc.Label}' has no 3D view open.", hint="Any other view works without one."
        )
    with tempfile.TemporaryDirectory(prefix="freecad-mcp-") as folder:
        path = Path(folder) / "view.png"
        view.saveImage(str(path), width, height, "Current")
        pixels = picture.read_image(str(path), _MAX_SIDE)
        if pixels is None:
            raise ToolError(
                "RENDER_FAILED",
                "FreeCAD's window gave no picture.",
                hint="Any other view is drawn without the window.",
            )
    return _deliver(pixels[:, :, :3], output_path, {"views": ["current"]})


def _sheet_name(doc) -> str:
    from .sheets import active_page

    return active_page(doc).Label


def _sheet_pixels(session, doc, width: int):
    """The active drawing sheet as a picture."""
    import tempfile

    from .documents import _write_pages

    with tempfile.TemporaryDirectory(prefix="freecad-mcp-") as folder:
        path = Path(folder) / "sheet.png"
        _write_pages(session, doc, [path])
        pixels = picture.read_image(str(path), max(width, 1000))
    if pixels is None:
        raise ToolError(
            "RENDER_FAILED",
            "The sheet could not be turned into a picture.",
            hint="export_document(formats=['PDF']).",
        )
    return pixels[:, :, :3]


def save_view(session, doc, target: Path, width: int, height: int) -> None:
    """The picture behind ``export_document(formats=['PNG'])``."""
    get_view(session, width=width, height=height, output_path=target)


# ---------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------

RENDER_ACTIONS = ("get_settings", "configure", "preview", "final")
QUALITIES = {"good": 1, "better": 2, "best": 3, "maximum": 4}
_RENDER_DEFAULTS = {
    "width": 1600,
    "height": 1200,
    "quality": "best",
    "view": "isometric",
    "field_of_view": 30.0,
    "edges": False,
}
_RENDER_FIELDS = {
    "width": "int", "height": "int", "quality": "text", "view": "text", "camera": "text", "field_of_view": "number",
    "edges": "bool",
}  # fmt: skip


def render(
    session, action: str, *, settings=None, output_path=None, width=0, height=0, converter=None
) -> dict:
    """A studio picture: perspective, shadows, a floor, and the document's own lights."""
    doc = session.require_doc("PART", "ASSEMBLY")
    verb = one_of(action, "action", RENDER_ACTIONS)
    state = _load(doc)
    given = dict(settings or {})
    for key in ("preview_quality", "final_quality"):
        if key in given:
            given["quality"] = given.pop(key)
    given = options.parse_options(given, _RENDER_FIELDS, "render", converter, None)
    if "quality" in given:
        given["quality"] = one_of(given["quality"], "quality", tuple(QUALITIES))
    wanted = {**_RENDER_DEFAULTS, **state["render"], **given}
    if verb == "configure":
        if not given:
            raise ToolError("MISSING_PARAMETER", "configure needs settings.", hint=", ".join(_RENDER_FIELDS))
        _size(wanted["width"], wanted["height"])
        state["render"].update(given)
        _save(doc, state)
    if verb in ("configure", "get_settings"):
        return {"action": verb, "settings": wanted}
    if verb == "preview":
        size, smooth = _size(width or 640, height or 480), 2
    else:
        if not output_path:
            raise ToolError(
                "MISSING_PARAMETER",
                "final needs output_path.",
                hint="action='preview' returns the picture directly.",
            )
        size, smooth = (
            _size(width or wanted["width"], height or wanted["height"]),
            QUALITIES[wanted["quality"]],
        )
    while smooth > 1 and size[0] * size[1] * smooth**2 > _MAX_SAMPLES:
        smooth -= 1
    pixels = _studio(doc, state, wanted, size, smooth)
    return {"action": verb, **_deliver(pixels, output_path, {"samples_per_pixel": smooth**2})}


def _studio(doc, state: dict, wanted: dict, size, smooth: int):
    model = picture.build(picture.collect(doc), "shaded_edges" if wanted["edges"] else "shaded")
    points = model.points()
    if not len(points):
        raise ToolError("NOTHING_TO_SHOW", f"'{doc.Label}' has nothing to render yet.")
    name = wanted.get("camera") or wanted["view"]
    _name, direction = _views(doc, name)[0]
    camera = picture.camera_for(direction, points, size[0] / size[1], wanted["field_of_view"])
    settings = state["scene"]
    shadows = settings.get("floor_shadows", True)
    lights = [_as_light(entry) for entry in state["lights"].values()] or _studio_lights(camera, shadows)
    if not any(light.kind == "ambient" for light in lights):
        lights.append(raster.Light("ambient", strength=0.30))
    if settings.get("floor", True) and camera.axes[2][2] < -0.05:
        _add_floor(model, points, settings)
    pixels, _shown = picture.paint(
        model, camera, *size, lights=lights, background=_backdrop(settings), smooth=smooth, axes=False
    )
    return pixels


def _studio_lights(camera, shadows: bool) -> list:
    right, up, forward = camera.axes
    key = forward * 0.6 + right * 0.55 - up * 0.9
    key[2] = min(key[2], -0.6)
    return [
        raster.Light("ambient", strength=0.42),
        raster.Light(direction=tuple(key), strength=0.62, shadows=shadows),
        raster.Light(direction=tuple(forward - right * 0.7), strength=0.18),
    ]


def _as_light(entry: dict):
    color, strength = tuple(entry.get("color") or (1.0, 1.0, 1.0)), entry.get("intensity", 0.6)
    if entry["type"] == "ambient":
        return raster.Light("ambient", color, strength=strength)
    position = entry.get("position")
    target = entry.get("target") or [0.0, 0.0, 0.0]
    direction = entry.get("direction") or (
        [b - a for a, b in zip(position, target, strict=True)] if position else [0.3, 0.5, -0.8]
    )
    far = entry["type"] == "directional"
    return raster.Light(
        entry["type"], color, tuple(direction), None if far else tuple(position), strength, entry.get("cone_angle", 45.0),
        entry.get("shadows", True),
    )  # fmt: skip


def _add_floor(model, points, settings: dict) -> None:
    import numpy as np

    low, high = points.min(axis=0), points.max(axis=0)
    size = float(np.linalg.norm(high - low))
    x, y = (low[:2] + high[:2]) / 2
    z = low[2] - settings.get("floor_offset", 0.0) - 1e-3 * size
    color = tuple(settings.get("floor_color") or (0.93, 0.94, 0.95))
    # Tiles, because those that reach behind the viewer are left out.
    along = np.linspace(-40 * size, 40 * size, 81)
    grid = np.array([(x + dx, y + dy, z) for dy in along for dx in along])
    corner = np.array([row * 81 + column for row in range(80) for column in range(80)])
    triangles = np.concatenate(
        [np.stack([corner, corner + 1, corner + 82], 1), np.stack([corner, corner + 82, corner + 81], 1)]
    )
    up = np.broadcast_to((0.0, 0.0, 1.0), grid.shape)
    model.surfaces.append(raster.Surface(grid, triangles, up, color, shine=0.0, casts_shadow=False))
