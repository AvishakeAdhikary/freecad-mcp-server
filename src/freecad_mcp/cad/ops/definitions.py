"""Read and change any object's own properties by name (``edit_feature`` inspect/modify)."""

from __future__ import annotations

import re

from ...util.result import ToolError
from .. import selection
from ..references import rebuild
from ..session import errors_in, find_object, status_text

_SKIP = {
    "ExpressionEngine", "Label2", "Shape", "AddSubShape", "PreviewShape", "SuppressedShape", "Proxy", "Visibility",
    "Placement", "ShapeMaterial", "Geometry", "Constraints", "ExternalGeometry", "Group", "Origin",
}  # fmt: skip


def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _settable(obj) -> dict[str, str]:
    """``{snake_case name: property}`` for the properties a person could edit."""
    out = {}
    for name in obj.PropertiesList:
        if name in _SKIP or name.startswith("_"):
            continue
        modes = obj.getEditorMode(name)
        if "Hidden" in modes or "ReadOnly" in modes:
            continue
        out[_snake(name)] = name
    return out


def _show(value, precision: int):
    if hasattr(value, "Value") and hasattr(value, "Unit"):
        return round(value.Value, precision)
    if isinstance(value, (bool, int, str, type(None))):
        return value
    if isinstance(value, float):
        return round(value, precision)
    if hasattr(value, "x") and hasattr(value, "z"):
        return selection.rounded(value, precision)
    if hasattr(value, "Label"):
        return value.Label
    if isinstance(value, (list, tuple)):
        return [_show(v, precision) for v in value][:50]
    return str(value)


def inspect(session, obj) -> dict:
    precision = session.config.precision
    parameters = {}
    for name, prop in _settable(obj).items():
        entry = {"value": _show(getattr(obj, prop), precision)}
        kind = obj.getTypeIdOfProperty(prop)
        if kind.endswith(("Length", "Distance", "QuantityConstraint")):
            entry["unit"] = "mm"
        elif kind.endswith("Angle"):
            entry["unit"] = "deg"
        choices = obj.getEnumerationsOfProperty(prop)
        if choices and len(choices) <= 20:
            entry["choices"] = [c for c in choices if not c.startswith("?")]
        parameters[name] = entry
    valid = obj.isValid()
    out = {
        "feature": obj.Label,
        "type": obj.TypeId,
        "suppressed": bool(getattr(obj, "Suppressed", False)),
        "valid": valid,
        "parameters": parameters,
        "uses": [o.Label for o in obj.OutList][:20],
        "used_by": [o.Label for o in obj.InList][:20],
    }
    if not valid:
        out["error"] = status_text(obj)
    return out


def modify(session, obj, parameters: dict, unit=None, converter=None) -> dict:
    doc = obj.Document
    known = _settable(obj)
    lower = {p.lower(): p for p in known.values()}
    changed = {}
    for name, value in parameters.items():
        prop = known.get(str(name)) or lower.get(str(name).lower())
        if prop is None:
            raise ToolError(
                "INVALID_PARAMETER",
                f"'{obj.Label}' has no editable parameter '{name}'.",
                hint=f"It has: {', '.join(known)}.",
            )
        write(obj, prop, value, unit, converter)
        changed[_snake(prop)] = _show(getattr(obj, prop), session.config.precision)
    rebuild(doc)
    problems = errors_in(doc)
    if problems:
        raise ToolError(
            "REBUILD_FAILED",
            f"The change breaks {', '.join(p['feature'] for p in problems[:5])}; it was rolled back.",
            hint="Try a value closer to the old one.",
            details={"errors": problems},
        )
    return changed


def write(obj, prop: str, value, unit=None, converter=None) -> None:
    kind = obj.getTypeIdOfProperty(prop)
    if isinstance(value, str) and value.startswith("="):
        obj.setExpression(prop, value[1:])
        return
    choices = obj.getEnumerationsOfProperty(prop)
    if choices:
        match = next((c for c in choices if c.lower() == str(value).lower()), None)
        if match is None:
            raise ToolError(
                "INVALID_PARAMETER", f"{prop} cannot be {value!r}.", hint=f"One of: {', '.join(choices)}."
            )
        value = match
    elif kind.endswith(("Length", "Distance", "QuantityConstraint")) and converter is not None:
        value = converter.to_mm(value, unit)
    elif kind.endswith("PropertyLink"):
        value = find_object(obj.Document, value)
    elif kind.endswith("PropertyVector"):
        from ..session import vector

        value = vector(converter.points_to_mm(value, unit) if converter is not None else value)
    try:
        setattr(obj, prop, value)
    except (TypeError, ValueError) as exc:
        raise ToolError("INVALID_PARAMETER", f"{prop} cannot be {value!r}: {exc}.") from None
