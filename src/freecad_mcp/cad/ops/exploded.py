"""Exploded views of the assembly: create, steps, show and collapse.

Uses the Assembly workbench's own exploded views, so they open and edit in FreeCAD and
drawings can show them. A step moves components along a direction and may also turn them
about it. FreeCAD holds one position at a time: ``show`` moves the components apart and
``collapse`` puts them back exactly.
"""

from __future__ import annotations

import json

from ...util.result import ToolError, one_of, require
from .. import components as parts
from .. import selection
from ..session import app, is_type
from ..window import provide
from .motion import qt_names

ACTIONS = {
    "create",
    "list",
    "inspect",
    "add_step",
    "modify_step",
    "delete_step",
    "delete",
    "show",
    "collapse",
}
_AXES = {
    "x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1), "right": (1, 0, 0), "left": (-1, 0, 0),
    "back": (0, 1, 0), "front": (0, -1, 0), "top": (0, 0, 1), "bottom": (0, 0, -1),
}  # fmt: skip


def _module():
    with qt_names():
        import CommandCreateView
    return CommandCreateView


def views(assembly) -> list:
    out = []
    for group in assembly.OutList:
        if is_type(group, "Assembly::ViewGroup"):
            out += [v for v in group.Group if hasattr(v, "Group")]
    return out


def exploded_view(
    session, action: str, *, name=None, configuration=None, components=None, direction=None, distance=None,
    angle: float = 0.0, reverse: bool = False, step=None, parameters=None, unit=None, converter=None,
) -> dict:  # fmt: skip
    from .assemblies import assembly_of

    doc, assembly = assembly_of(session)
    verb = one_of(action, "action", ACTIONS)
    if configuration:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "FreeCAD's exploded views belong to the assembly, not to a configuration.",
        )
    if verb == "list":
        return {"action": verb, "views": [_summary(v) for v in views(assembly)]}
    if verb == "create":
        return _create(doc, assembly, name)
    view = _find(assembly, name)
    if verb == "collapse":
        return {"action": verb, "view": view.Label, "moved": collapse(assembly)}
    if verb == "show":
        show(assembly, view)
        return {"action": verb, "view": view.Label, "steps": len(view.Group)}
    if verb == "inspect":
        return {
            "action": verb,
            "view": view.Label,
            "shown": _shown(view),
            "steps": [_describe(s, session) for s in view.Group],
        }
    return _change(
        session,
        assembly,
        view,
        verb,
        components,
        direction,
        distance,
        angle,
        reverse,
        step,
        parameters,
        unit,
        converter,
    )


def _change(
    session,
    assembly,
    view,
    verb,
    components,
    direction,
    distance,
    angle,
    reverse,
    step,
    parameters,
    unit,
    converter,
) -> dict:
    """Steps are edited on the collapsed assembly, then the view is shown again if it was."""
    shown = _shown(view)
    collapse(assembly)
    if verb == "add_step":
        out = _add_step(assembly, view, components, direction, distance, angle, reverse, unit, converter)
    elif verb == "modify_step":
        out = _modify_step(view, step, parameters, unit, converter)
    elif verb == "delete_step":
        found = _step(view, step)
        out = {"deleted": found.Label}
        view.Document.removeObject(found.Name)
    else:
        name = view.Label
        for item in list(view.Group):
            view.Document.removeObject(item.Name)
        view.Document.removeObject(view.Name)
        return {"action": verb, "view": name, "deleted": True}
    _refresh(assembly, view)
    view.Document.recompute()
    if shown:
        show(assembly, view)
    return {"action": verb, "view": view.Label, **out, "steps": len(view.Group)}


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------


def _create(doc, assembly, name) -> dict:
    import UtilsAssembly

    module = _module()
    if name and doc.getObjectsByLabel(str(name)):
        raise ToolError("FEATURE_NAME_COLLISION", f"'{name}' already exists.", hint="Choose another name.")
    view = UtilsAssembly.getViewGroup(assembly).newObject("App::FeaturePython", "ExplodedView")
    module.ExplodedView(view)
    provide(view, "CommandCreateView", "ViewProviderExplodedView")
    if name:
        view.Label = str(name)
    return {"action": "create", "view": view.Label, "views": [v.Label for v in views(assembly)]}


def _summary(view) -> dict:
    return {"name": view.Label, "steps": len(view.Group), "shown": _shown(view)}


def _find(assembly, name):
    require(name, "name", hint="exploded_view(action='list') names the views.")
    found = next((v for v in views(assembly) if name in (v.Label, v.Name)), None)
    if found is None:
        raise ToolError(
            "EXPLODED_VIEW_NOT_FOUND",
            f"No exploded view '{name}'.",
            details={"views": [v.Label for v in views(assembly)]},
        )
    return found


def _shown(view) -> bool:
    return bool(getattr(view, "McpHome", ""))


def show(assembly, view) -> None:
    """Move the components apart, remembering where they belong."""
    collapse(assembly)
    _refresh(assembly, view)
    listed = parts.children(assembly)
    if "McpHome" not in view.PropertiesList:
        view.addProperty("App::PropertyString", "McpHome", "MCP", "Positions to return to when collapsed")
        view.setEditorMode("McpHome", 2)
    view.McpHome = json.dumps({c.Name: list(c.Placement.toMatrix().A) for c in listed})
    for step in view.Group:
        for sub in step.References[1] if step.References else []:
            component = assembly.Document.getObject(sub.split(".")[0])
            if component is not None:
                component.Placement = step.MovementTransform * component.Placement
                component.purgeTouched()


def collapse(assembly) -> list[str]:
    """Put every exploded component back; returns what moved."""
    fc = app()
    moved = []
    for view in views(assembly):
        if not _shown(view):
            continue
        for name, matrix in json.loads(view.McpHome).items():
            component = assembly.Document.getObject(name)
            home = fc.Placement(fc.Matrix(*matrix))
            if component is not None and not component.Placement.isSame(home, 1e-9):
                component.Placement = home
                component.purgeTouched()
                moved.append(component.Label)
        view.McpHome = ""
    return moved


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------


def _direction(assembly, direction, precision: int = 9):
    """Unit vector from a word, three numbers, or a component's face or edge."""
    fc = app()
    if isinstance(direction, str):
        word = direction.strip().lower().lstrip("+")
        sign = -1 if word.startswith("-") else 1
        if word.lstrip("-") in _AXES:
            return fc.Vector(*_AXES[word.lstrip("-")]) * sign
    elif isinstance(direction, (list, tuple)) and len(direction) == 3:
        vector = fc.Vector(*[float(v) for v in direction])
        if vector.Length > 1e-9:
            return vector.normalize()
    elif isinstance(direction, dict):
        from .mates import connector

        picked = parts.pick(
            assembly,
            {"kind": "face" if "normal" in direction or "select" in direction else "edge", **direction},
            precision,
        )
        c = connector(picked.component, picked.sub, picked.shape)
        if c.direction is not None:
            along = fc.Vector(*[float(v) for v in c.direction])
            return picked.component.Placement.Rotation.multVec(along).normalize()
    raise ToolError(
        "INVALID_PARAMETER",
        f"{direction!r} is not a direction.",
        hint='Use "top", "-x", [0, 0, 1], or {"component": "Base-1", "kind": "edge", "index": 4}.',
    )


def _add_step(assembly, view, components, direction, distance, angle, reverse, unit, converter) -> dict:
    require(components, "components", "The instance names to move, e.g. ['Cap-1'].")
    require(
        direction, "direction", 'For example "top", or {"component": "Base-1", "kind": "face", "index": 6}.'
    )
    if distance is None and not angle:
        raise ToolError("MISSING_PARAMETER", "add_step needs distance (or angle).")
    targets = [parts.require(assembly, str(n)) for n in components]
    along = _direction(assembly, direction)
    module = _module()
    item = view.Document.addObject("App::FeaturePython", "Move")
    module.ExplodedViewStep(item, 0)
    view.addObject(item)
    provide(item, "CommandCreateView", "ViewProviderExplodedViewStep")
    item.References = [assembly, [f"{t.Name}." for t in targets]]
    record = {
        "along": list(along),
        "distance": converter.to_mm(float(distance or 0), unit),
        "angle": float(angle or 0),
        "reverse_direction": bool(reverse),
        "reverse_rotation": False,
    }
    item.addProperty(
        "App::PropertyString", "McpStep", "MCP", "Settings of this step, as given to exploded_view"
    )
    item.setEditorMode("McpStep", 2)
    item.McpStep = json.dumps(record)
    item.Label = _step_name(view, item)
    return {"step": item.Label}


def _step_name(view, item) -> str:
    taken = {s.Label for s in view.Group if s is not item}
    number = 1
    while f"Step{number}" in taken:
        number += 1
    return f"Step{number}"


def _refresh(assembly, view) -> None:
    """Work out every step's movement; a turn is about where earlier steps left the components."""
    fc = app()
    centres = {f"{c.Name}.": parts.global_shape(c).BoundBox.Center for c in parts.children(assembly)}
    for item in view.Group:
        subs = [s for s in (item.References[1] if item.References else []) if s in centres]
        if getattr(item, "McpStep", "") and subs:
            record = json.loads(item.McpStep)
            along = fc.Vector(*record["along"])
            shift = along * record["distance"] * (-1 if record["reverse_direction"] else 1)
            turn = record["angle"] * (-1 if record["reverse_rotation"] else 1)
            middle = fc.Vector()
            for sub in subs:
                middle += centres[sub] * (1 / len(subs))
            item.MovementTransform = fc.Placement(shift, fc.Rotation()) * fc.Placement(
                fc.Vector(), fc.Rotation(along, turn), middle
            )
        for sub in subs:
            centres[sub] = item.MovementTransform.multVec(centres[sub])


_FIELDS = {"distance": "length", "angle": "angle", "reverse_direction": "bool", "reverse_rotation": "bool"}


def _step(view, name):
    require(name, "step", hint="exploded_view(action='inspect') names the steps.")
    found = next((s for s in view.Group if name in (s.Label, s.Name)), None)
    if found is None:
        raise ToolError(
            "EXPLODE_STEP_NOT_FOUND",
            f"No step named '{name}' in '{view.Label}'.",
            details={"steps": [s.Label for s in view.Group]},
        )
    return found


def _modify_step(view, step, parameters, unit, converter) -> dict:
    from ..options import parse_options

    item = _step(view, step)
    require(parameters, "parameters", f"Any of {', '.join(_FIELDS)}.")
    changed = parse_options(parameters, _FIELDS, "a step", converter, unit)
    if not getattr(item, "McpStep", ""):
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"'{item.Label}' was made in FreeCAD's window and has no direction to change.",
            hint="delete_step it, then add_step.",
        )
    item.McpStep = json.dumps({**json.loads(item.McpStep), **changed})
    return {"step": item.Label, "applied": sorted(changed)}


def _describe(item, session) -> dict:
    precision = session.config.precision
    names = [
        obj.Label
        for obj in (
            item.Document.getObject(s.split(".")[0]) for s in (item.References[1] if item.References else [])
        )
        if obj is not None
    ]
    out = {"name": item.Label, "type": item.MoveType.lower(), "components": names}
    if getattr(item, "McpStep", ""):
        record = json.loads(item.McpStep)
        out.update(
            direction=selection.rounded(record["along"], precision),
            distance_mm=round(record["distance"], precision),
            angle_deg=record["angle"],
            reverse_direction=record["reverse_direction"],
            reverse_rotation=record["reverse_rotation"],
        )
    else:
        out["move_mm"] = selection.rounded(item.MovementTransform.Base, precision)
    return out
