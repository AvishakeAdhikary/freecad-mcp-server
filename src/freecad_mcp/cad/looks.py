"""Colours of objects and faces, with or without a FreeCAD window.

FreeCAD keeps colours in its window layer, which a headless FreeCAD does not have. They are
therefore recorded on the object as well (``McpLook``) and copied to the window layer whenever
there is one. With a window, the window's own colours are the truth.
"""

from __future__ import annotations

import json

from .session import app, is_type

PROPERTY = "McpLook"
#: What an object looks like when nobody chose a colour.
PLAIN = {"color": (0.74, 0.77, 0.81), "transparency": 0.0, "shine": 0.25}


def record_of(obj) -> dict:
    """``{"all": look, "faces": {number: look}}`` as stored; empty when nothing was chosen."""
    if PROPERTY not in obj.PropertiesList or (is_type(obj, "App::Link") and not _own(obj)):
        return {}
    return json.loads(getattr(obj, PROPERTY) or "{}")


def _own(link) -> bool:
    """Whether a link carries the property itself instead of passing on its target's."""
    target = link.getLinkedObject(True)
    return (
        target is link
        or PROPERTY not in target.PropertiesList
        or getattr(target, PROPERTY) != getattr(link, PROPERTY)
    )


def store(obj, record: dict) -> None:
    if PROPERTY not in obj.PropertiesList or (is_type(obj, "App::Link") and not _own(obj)):
        obj.addProperty("App::PropertyString", PROPERTY, "MCP", "Colours chosen through FreeCAD MCP", 4)
        obj.setEditorMode(PROPERTY, 2)
    record = {k: v for k, v in record.items() if v}
    setattr(obj, PROPERTY, json.dumps(record, separators=(",", ":")) if record else "")
    show(obj)


def look_of(obj, count: int) -> dict:
    """``{"all": look or None, "faces": {number: look}}`` as it is seen now."""
    view = getattr(obj, "ViewObject", None)
    if view is None:
        record = record_of(obj)
        material = _material_look(obj)
        return {
            "all": record.get("all") or material,
            "faces": {int(k): v for k, v in record.get("faces", {}).items()},
        }
    if is_type(obj, "App::Link"):
        return {"all": _from_material(view.ShapeMaterial) if view.OverrideMaterial else None, "faces": {}}
    shown = list(getattr(_face_view(obj), "ShapeAppearance", None) or [])
    if not shown:
        return {"all": None, "faces": {}}
    looks = [_from_material(m) for m in shown]
    if len(looks) == count > 1:
        return {
            "all": looks[0] if all(x == looks[0] for x in looks) else None,
            "faces": dict(enumerate(looks, start=1)),
        }
    return {"all": None if _is_default(shown[0]) else looks[0], "faces": {}}


def _is_default(material) -> bool:
    """FreeCAD's own grey; nobody picked it."""
    r, g, b = material.DiffuseColor[:3]
    return max(r, g, b) - min(r, g, b) < 0.03 and material.Transparency < 0.01


def _from_material(material) -> dict:
    return {
        "color": tuple(round(c, 4) for c in material.DiffuseColor[:3]),
        "transparency": round(float(material.Transparency), 4),
        "shine": round(min(1.0, float(material.Shininess)), 4),
    }


def _material_look(obj) -> dict | None:
    material = getattr(obj, "ShapeMaterial", None)
    if material is None or material.Name in ("", "Default") or not material.AppearanceModels:
        return None
    return look_of_card(material)


def look_of_card(material) -> dict:
    """The look a card of FreeCAD's material library describes."""
    values = material.AppearanceProperties
    color = (
        [float(c) for c in values["DiffuseColor"].strip("()").split(",")[:3]]
        if values.get("DiffuseColor")
        else None
    )
    look = dict(PLAIN)
    if color and max(color) < 0.35 and values.get("SpecularColor"):
        # A metal: most of its colour is in the reflection, and there is nothing to reflect here.
        shine = [float(c) for c in values["SpecularColor"].strip("()").split(",")[:3]]
        color = [min(1.0, c + 0.65 * s) for c, s in zip(color, shine, strict=True)]
    if color:
        look["color"] = tuple(round(c, 4) for c in color)
    look["transparency"] = float(values.get("Transparency") or 0)
    look["shine"] = min(1.0, float(values.get("Shininess") or 0.25))
    return look


def _face_view(obj):
    """The window object that holds per-face colours: a PartDesign body shows its last feature."""
    tip = getattr(obj, "Tip", None) if is_type(obj, "PartDesign::Body") else None
    return (tip or obj).ViewObject


def _to_material(look: dict):
    material = app().Material()
    r, g, b = look["color"]
    material.DiffuseColor = (r, g, b, 1.0)
    material.AmbientColor = (r * 0.4, g * 0.4, b * 0.4, 1.0)
    material.SpecularColor = (0.5, 0.5, 0.5, 1.0)
    material.Transparency = look.get("transparency", 0.0)
    material.Shininess = look.get("shine", 0.25)
    return material


def show(obj) -> None:
    """Copy the recorded look to the window layer, when there is one."""
    view = getattr(obj, "ViewObject", None)
    if view is None:
        return
    record = record_of(obj)
    whole = record.get("all")
    if is_type(obj, "App::Link"):
        view.OverrideMaterial = bool(whole)
        if whole:
            view.ShapeMaterial = _to_material(whole)
        return
    base = _to_material(whole or PLAIN)
    faces = record.get("faces") or {}
    target = _face_view(obj)
    if is_type(obj, "PartDesign::Body"):
        view.ShapeAppearance = (base,)
    if not faces:
        target.ShapeAppearance = (base,)
        return
    count = len(obj.Shape.Faces)
    target.ShapeAppearance = tuple(
        _to_material(faces[str(n)]) if str(n) in faces else base for n in range(1, count + 1)
    )


def show_all(doc) -> None:
    """After a document made headless is opened with a window."""
    for obj in doc.Objects:
        if record_of(obj):
            show(obj)
