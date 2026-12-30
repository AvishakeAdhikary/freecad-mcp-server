"""Named parameters in a spreadsheet, dimensions linked to them, and configurations.

The spreadsheet ``Parameters`` holds one row per parameter: name, value, note. Dimensions refer
to it with FreeCAD expressions, so a person can edit the sheet by hand and the model follows.
``Configurations`` is a second sheet with one row per configuration; activating a
configuration copies its row into ``Parameters``.

A configuration of a part that is used elsewhere (assembly component, drawing view) is a copy of
the configured shape in the using document. It is refreshed when that document is rebuilt.
"""

from __future__ import annotations

import contextlib
import math
import re

from ...util import expressions
from ...util.expressions import ANGLE, LENGTH, Quantity
from ...util.result import ToolError, one_of
from .. import components, selection
from ..references import rebuild
from ..session import errors_in, find_object, is_type, mark_helper, require_object

SHEET = "Parameters"
TABLE = "Configurations"
ACTIVE = "freecad_mcp.configuration"
DEFAULT = "Default"
ACTIONS = ("list", "set", "link", "unlink", "delete", "add_configuration", "delete_configuration")

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
_REFERENCE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
#: Names FreeCAD's expression language reads as something else: cells, units, constants.
_TAKEN = re.compile(
    r"[A-Za-z]{1,2}[0-9]+$|(e|pi|nm|um|mm|cm|dm|m|km|in|ft|yd|thou|mil|g|mg|kg|t|s|ms|min|h|deg|rad|gon|A|K|N|Pa|J|W|V|l|ml)$"
)


# ---------------------------------------------------------------------------
# the sheet
# ---------------------------------------------------------------------------


class _Parameter:
    def __init__(self, sheet, row: int):
        self.sheet, self.row = sheet, row
        self.name = _text(sheet, f"A{row}")
        self.note = _text(sheet, f"C{row}")
        self.alias = sheet.getAlias(f"B{row}") or ""

    @property
    def quantity(self) -> Quantity:
        value = getattr(self.sheet, self.alias)
        if hasattr(value, "Unit"):
            kind = value.Unit.Type
            return Quantity(value.Value, {"Length": LENGTH, "Angle": ANGLE}.get(kind))
        return Quantity(float(value))

    @property
    def content(self) -> str:
        return self.sheet.getContents(f"B{self.row}").lstrip("=")

    @property
    def expression(self) -> str | None:
        """The formula, when the value is computed from other parameters."""
        return self.content if _is_formula(self.content) else None


def _is_formula(content: str) -> bool:
    return bool(re.search(r"[A-Za-z_]\w*", re.sub(r"\b(mm|deg)\b", "", content)))


def _text(sheet, cell: str) -> str:
    return str(sheet.getContents(cell) or "").lstrip("'").strip()


def _sheet(doc, label: str, create: bool = False, headings: tuple[str, ...] = ()):
    found = next((o for o in doc.getObjectsByLabel(label) if is_type(o, "Spreadsheet::Sheet")), None)
    if found is None and create:
        found = doc.addObject("Spreadsheet::Sheet", label)
        found.Label = label
        for letter, heading in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", headings, strict=False):
            found.set(f"{letter}1", f"'{heading}")
            found.setColumnWidth(letter, 130)
        found.setStyle("A1:Z1", "bold")
        found.recompute()
    return found


def _rows(sheet) -> list[int]:
    cells = {c for c in sheet.getUsedCells() if re.fullmatch(r"A[0-9]+", c)}
    return sorted(int(c[1:]) for c in cells if c != "A1" and _text(sheet, c))


def parameters_of(doc) -> dict[str, _Parameter]:
    sheet = _sheet(doc, SHEET)
    if sheet is None:
        return {}
    found = [_Parameter(sheet, row) for row in _rows(sheet)]
    return {p.name: p for p in found if p.alias}


def _alias_for(name: str) -> str:
    return f"p_{name}" if _TAKEN.match(name) else name


def _resolver(known: dict[str, _Parameter]):
    def resolve(name: str) -> Quantity:
        if name not in known:
            raise ToolError(
                "PARAMETER_NOT_FOUND",
                f"There is no parameter '{name}'.",
                hint=f"Defined: {', '.join(known) or 'none'}. parameters(action='set') adds one.",
            )
        return known[name].quantity

    return resolve


def _with_references(text: str, known: dict[str, _Parameter], own_sheet: bool = False) -> str:
    """``$width`` -> ``<<Parameters>>.width`` (or just the alias inside the sheet itself)."""

    def swap(match):
        alias = known[match[1]].alias if match[1] in known else _alias_for(match[1])
        return alias if own_sheet else f"<<{SHEET}>>.{alias}"

    return _REFERENCE.sub(swap, text)


def _write(doc, name: str, content: str, note: str | None = None) -> _Parameter:
    if not _NAME.match(name):
        raise ToolError(
            "INVALID_PARAMETER", f"{name!r} is not a parameter name.", hint="Letters, digits and _ only."
        )
    sheet = _sheet(doc, SHEET, True, ("Name", "Value", "Note"))
    known = parameters_of(doc)
    rows = _rows(sheet)
    row = known[name].row if name in known else (max(rows) + 1 if rows else 2)
    sheet.set(f"A{row}", f"'{name}")
    sheet.set(f"B{row}", f"={content}")
    if note is not None:
        sheet.set(f"C{row}", f"'{note}")
    if name not in known:
        try:
            sheet.setAlias(f"B{row}", _alias_for(name))
        except ValueError:
            sheet.setAlias(f"B{row}", f"p_{name}")
    sheet.recompute()
    return _Parameter(sheet, row)


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(1.0, abs(b))


def _used(doc, known: dict[str, _Parameter], name: str) -> bool:
    alias = known[name].alias
    return alias in _users(doc) or any(
        re.search(rf"\b{alias}\b", p.content) for p in known.values() if p.name != name
    )


def define(doc, wanted: list[dict]) -> dict[str, str]:
    """Write a plan's parameters. Returns ``{plan name: sheet name}``.

    A name that already holds another value gets a numbered twin: the features of an earlier
    plan must keep the size they were built with.
    """
    names: dict[str, str] = {}
    for item in wanted:
        content = _REFERENCE.sub(lambda m: f"${names.get(m[1], m[1])}", item["expression"])
        known = parameters_of(doc)
        name, number = item["name"], 2
        while (
            name in known and not _same(known[name].quantity.value, item["value"]) and _used(doc, known, name)
        ):
            name, number = f"{item['name']}_{number}", number + 1
        names[item["name"]] = name
        if name not in known or not _same(known[name].quantity.value, item["value"]):
            _write(doc, name, _with_references(content, known, own_sheet=True))
    return names


# ---------------------------------------------------------------------------
# linking dimensions
# ---------------------------------------------------------------------------

#: Last word of a plan field -> the dimensions it may have become.
_FIELD_DIMENSIONS = {
    "width": ("*_width", "Width", "Length"),
    "height": ("*_height", "Height"),
    "radius": ("*_radius", "Radius", "Radius1", "Circumradius"),
    "top_radius": ("Radius2",),
    "tube_radius": ("Radius2",),
    "sides": ("Polygon",),
    "teeth": ("NumberOfTeeth",),
    "module": ("Modules",),
    "pressure_angle": ("PressureAngle",),
    "pitch": ("Pitch",),
    "roller_diameter": ("RollerDiameter",),
    "diameter": ("Diameter", "*_diameter", "*_radius/2"),
    "depth": ("Length", "Depth"),
    "depth2": ("Length2",),
    "distance": ("Length", "Size", "Distance", "Offset"),
    "distance2": ("Size2",),
    "thickness": ("Value", "thickness", "Thickness"),
    "draft": ("TaperAngle",),
    "angle": ("Angle", "angle", "TaperAngle"),
    "count": ("Occurrences",),
    "count2": ("Occurrences2",),
    "spacing": ("Offset",),
    "spacing2": ("Offset2",),
    "length": ("Length", "length"),
    "value": ("Radius", "Size", "Value", "Distance", "Angle"),
    "x1": ("*_x",), "x2": ("*_x",), "cx": ("*_x",), "x": ("*_x",),
    "y1": ("*_y",), "y2": ("*_y",), "cy": ("*_y",), "y": ("*_y",),
}  # fmt: skip


def link_step(session, doc, tree_name, links: dict, geometry: list[int] | None = None) -> list[str]:
    """Bind what a plan step created to the parameters its fields were written with.

    A link is made only where the dimension already has the value the plan computed, so linking
    never changes the geometry. Fields that became no dimension stay plain numbers.
    ``geometry`` holds the first curve number of each sketch entity.
    """
    from .features import dimension_host, dimensions_of

    obj = find_object(doc, tree_name) if tree_name else None
    if obj is None:
        return []
    known = parameters_of(doc)
    names = links.get("names") or {}
    done: list[str] = []
    for path, link in links["fields"].items():
        field = re.sub(r"\[\d+\]$", "", path).rsplit(".", 1)[-1]
        text = _REFERENCE.sub(lambda m: f"${names.get(m[1], m[1])}", link["expression"])
        text = _with_references(text, known)
        entry = _matching(_of_entity(dimensions_of(obj), path, geometry), field, link["value"])
        if entry is None:
            continue
        dimension, factor = entry
        bound = text if factor == 1 else f"({text}) * {factor:g}"
        now = obj.evalExpression(bound)
        if _same(float(getattr(now, "Value", now)), dimension["value"]):
            dimension_host(obj).setExpression(_expression_path(obj, dimension), bound)
            done.append(dimension["name"])
    if done:
        rebuild(doc)
        broken = errors_in(doc)
        if broken:  # a link must never cost a feature
            for name in done:
                entry = next(d for d in dimensions_of(obj) if d["name"] == name)
                dimension_host(obj).setExpression(_expression_path(obj, entry), None)
            doc.recompute()
            return []
    return done


def _of_entity(dimensions: list[dict], path: str, geometry: list[int] | None) -> list[dict]:
    """The dimensions of the sketch entity a field path such as ``entities[2].radius`` is about."""
    position = re.match(r"entities\[(\d+)\]", path)
    if position is None or not geometry or int(position[1]) >= len(geometry):
        return dimensions
    first = geometry[int(position[1])]
    after = min((g for g in geometry if g > first), default=math.inf)
    return [
        d for d in dimensions if (found := re.match(r"g(\d+)_", d["name"])) and first <= int(found[1]) < after
    ]


def _matching(dimensions: list[dict], field: str, value: float):
    for pattern in _FIELD_DIMENSIONS.get(field, ()):
        pattern, half, _ = pattern.partition("/2")
        for dimension in dimensions:
            if dimension.get("expression"):
                continue
            name = dimension["name"].split("@")[0]
            if not (name.endswith(pattern[1:]) if pattern.startswith("*") else name == pattern):
                continue
            for factor in (0.5,) if half else (1, -1):
                if value and abs(dimension["value"] - value * factor) < 1e-7 * max(1.0, abs(value)):
                    return dimension, factor
    return None


def _expression_path(obj, dimension: dict) -> str:
    path = dimension["path"]
    if path.startswith("Constraints["):
        name = obj.Constraints[int(path[12:-1])].Name
        if name:
            return f"Constraints.{name}"
    return path


def _dimension(doc, name: str):
    from .features import dimensions_of

    short, _, owner = str(name).partition("@")
    obj = require_object(doc, owner.split("@")[0]) if owner else None
    entries = dimensions_of(obj) if obj is not None else []
    entry = next((e for e in entries if short in (e["name"].split("@")[0], e["alias"].split("@")[0])), None)
    if entry is None or entry["path"] == "McpMate":
        raise ToolError(
            "DIMENSION_NOT_FOUND",
            f"'{name}' is not a dimension that can be linked.",
            hint="analyze_model(features) lists names such as Length@Base.",
            details={"dimensions": [e["name"] for e in entries]} if entries else None,
        )
    return obj, entry


# ---------------------------------------------------------------------------
# the parameters tool
# ---------------------------------------------------------------------------


def parameters(
    session,
    action: str = "list",
    *,
    values=None,
    links=None,
    names=None,
    configuration=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.active_doc()
    verb = one_of(action, "action", ACTIONS)
    factor = converter.to_mm(1.0, unit)
    changed: dict = {}
    if verb == "set":
        changed = {"set": _set(doc, _given(values, "values"), factor)}
    elif verb == "link":
        changed = {"linked": _link(doc, _given(links, "links"), factor)}
    elif verb == "unlink":
        changed = {"unlinked": _unlink(doc, _given(names, "names"))}
    elif verb == "delete":
        changed = {"deleted": _delete(doc, _given(names, "names"))}
    elif verb == "add_configuration":
        changed = _add_configuration(doc, _given(configuration, "configuration"), values or {}, factor)
    elif verb == "delete_configuration":
        changed = _delete_configuration(doc, _given(configuration, "configuration"))
    if verb != "list":
        rebuild(doc)
        _refuse_broken(doc)
    if verb == "set" and changed["set"] and _table(doc):
        _store_active(doc)
    out = {"action": verb, **changed, **_listing(session, doc, converter)}
    if verb in ("set", "link") and session.doc_type(doc) == "PART":
        out["body"] = selection.body_summary(doc)
    return out


def _given(value, name: str):
    if not value:
        raise ToolError("MISSING_PARAMETER", f"This action needs {name}.")
    return value


#: Dimensions that only exist above zero. FreeCAD takes a negative one from an expression silently.
_POSITIVE = re.compile(
    r"(Length2?|Width|Height|Radius[12]?|Diameter|Size2?|Depth|Value|Thickness)$|.*_(width|height|radius|diameter)$"
)


def _refuse_impossible(doc) -> None:
    """Expressions bypass the limits a dimension has when it is typed in, so check them here."""
    for obj in doc.Objects:
        for path, text in obj.ExpressionEngine:
            if SHEET not in text or is_type(obj, "Spreadsheet::Sheet"):
                continue
            short = path.removeprefix(".").removeprefix("Constraints.")
            wanted, value = _expected_unit(obj, short, path), obj.evalExpression(text)
            unit = value.Unit.Type if hasattr(value, "Unit") else ""
            number = float(getattr(value, "Value", value))
            if wanted is None:
                continue
            if unit and unit != wanted:
                raise ToolError(
                    "UNIT_MISMATCH",
                    f"{short}@{obj.Label} needs {'a plain number' if not wanted else 'a ' + wanted.lower()}, "
                    f"but {text.replace(f'<<{SHEET}>>.', '')} is {'an ' if unit[0] in 'AEIOU' else 'a '}{unit.lower()}.",
                    hint="Nothing was changed.",
                )
            if number <= 0 and (wanted == "" or _POSITIVE.match(short)):
                raise ToolError(
                    "INVALID_DIMENSION",
                    f"{short}@{obj.Label} would become {number:g}; it must be above 0.",
                    hint="Nothing was changed.",
                )


def _expected_unit(obj, short: str, path: str) -> str | None:
    if "Constraints" in path:
        found = next((c for c in obj.Constraints if c.Name == short), None)
        if found is None:
            return None
        return "Angle" if found.Type == "Angle" else "Length"
    if short not in obj.PropertiesList:
        return None
    kind = obj.getTypeIdOfProperty(short)
    if "Integer" in kind:
        return ""
    if kind.endswith("Angle"):
        return "Angle"
    return "Length" if kind.endswith(("Length", "Distance", "QuantityConstraint")) else None


def _refuse_broken(doc) -> None:
    _refuse_impossible(doc)
    broken = errors_in(doc)
    if broken:
        raise ToolError(
            "REBUILD_FAILED",
            f"With these values {', '.join(p['feature'] for p in broken[:5])} cannot be rebuilt.",
            hint="Nothing was changed. Try values closer to the old ones.",
            details={"errors": broken},
        )


def _content(value, known: dict, factor: float) -> str:
    """A cell formula from a number (a length), a text expression or ``{value, kind}``."""
    kind = "length"
    if isinstance(value, dict):
        kind = one_of(value.get("kind", "length"), "kind", ("length", "angle", "count", "scalar"))
        value = value.get("value")
    elif isinstance(value, str) and expressions.names_in(value) == set():
        kind = "scalar"  # "4" is a plain number, "4mm" a length
    if value is None:
        raise ToolError("MISSING_PARAMETER", "A parameter needs a value.")
    if isinstance(value, str) and expressions.names_in(value):
        kind = "scalar"  # takes the kind of what it is computed from
    return _with_references(
        expressions.to_freecad(value, _resolver(known), factor, kind), known, own_sheet=True
    )


def _set(doc, values: dict, factor: float) -> list[str]:
    for name, value in values.items():
        note = value.get("note") if isinstance(value, dict) else None
        known = parameters_of(doc)
        if name in known and not isinstance(value, (dict, str)):
            dim = known[name].quantity.dim  # a new number keeps the parameter's kind
            value = {"value": value, "kind": {LENGTH: "length", ANGLE: "angle"}.get(dim, "scalar")}
        if isinstance(value, str) and name in expressions.names_in(value):
            raise ToolError("INVALID_PARAMETER", f"'{name}' cannot be computed from itself.")
        _write(doc, name, _content(value, known, factor), note)
    return list(values)


def _link(doc, links: dict, factor: float) -> list[str]:
    from .features import dimension_host

    known = parameters_of(doc)
    out = []
    for name, value in links.items():
        obj, entry = _dimension(doc, name)
        kind = {"mm": "length", "deg": "angle"}.get(entry["unit"], "scalar")
        text = _with_references(expressions.to_freecad(str(value), _resolver(known), factor, kind), known)
        dimension_host(obj).setExpression(_expression_path(obj, entry), text)
        out.append(entry["name"])
    return out


def _unlink(doc, names: list) -> list[str]:
    from .features import dimension_host

    out = []
    for name in names:
        obj, entry = _dimension(doc, name)
        dimension_host(obj).setExpression(_expression_path(obj, entry), None)
        out.append(entry["name"])
    return out


def _users(doc) -> dict[str, list[str]]:
    """``{alias: [what refers to it]}`` for every expression in the document."""
    out: dict[str, list[str]] = {}
    for obj in doc.Objects:
        for path, text in obj.ExpressionEngine:
            for alias in re.findall(rf"(?:<<{SHEET}>>|{SHEET})\.([A-Za-z_]\w*)", text):
                short = path.removeprefix(".").removeprefix("Constraints.")
                out.setdefault(alias, []).append(f"{short}@{obj.Label}")
    return out


def _delete(doc, names: list) -> list[str]:
    known = parameters_of(doc)
    users = _users(doc)
    for name in names:
        if name not in known:
            _resolver(known)(name)
        needed = users.get(known[name].alias, [])
        needed += [
            p.name
            for p in known.values()
            if p.name not in names and re.search(rf"\b{known[name].alias}\b", p.content)
        ]
        if needed:
            raise ToolError(
                "PARAMETER_IN_USE",
                f"'{name}' drives {', '.join(needed[:8])}.",
                hint="parameters(action='unlink') first.",
            )
    for name in names:
        row = parameters_of(doc)[name].row
        sheet = _sheet(doc, SHEET)
        sheet.setAlias(f"B{row}", None)
        sheet.removeRows(str(row), 1)
        sheet.recompute()
    return list(names)


def _listing(session, doc, converter) -> dict:
    precision = session.config.precision
    users = _users(doc)
    entries = []
    for parameter in parameters_of(doc).values():
        quantity = parameter.quantity
        entry: dict = {"name": parameter.name}
        if quantity.dim == LENGTH:
            entry.update(
                value=round(converter.from_mm(quantity.value), precision), unit=converter.default.value
            )
        else:
            entry["value"] = round(quantity.value, precision)
            if quantity.dim == ANGLE:
                entry["unit"] = "deg"
        if parameter.expression:
            entry["expression"] = parameter.expression
        if parameter.note:
            entry["note"] = parameter.note
        if users.get(parameter.alias):
            entry["drives"] = users[parameter.alias]
        entries.append(entry)
    out: dict = {"parameters": entries}
    table = _table(doc)
    if table:
        out["configurations"], out["active_configuration"] = list(table), active_configuration(doc)
    return out


# ---------------------------------------------------------------------------
# configurations
# ---------------------------------------------------------------------------


def _column(number: int) -> str:
    out = ""
    while number:
        number, rest = divmod(number - 1, 26)
        out = chr(65 + rest) + out
    return out


def _table(doc) -> dict[str, dict[str, str]]:
    """``{configuration: {parameter: cell formula}}``."""
    sheet = _sheet(doc, TABLE)
    if sheet is None:
        return {}
    heads = {}
    for number in range(2, 200):
        name = _text(sheet, f"{_column(number)}1")
        if not name:
            break
        heads[name] = _column(number)
    return {
        _text(sheet, f"A{row}"): {n: _text(sheet, f"{c}{row}").lstrip("=") for n, c in heads.items()}
        for row in _rows(sheet)
    }


def _write_table(doc, table: dict[str, dict[str, str]]) -> None:
    sheet = _sheet(doc, TABLE, True, ("Configuration",))
    sheet.clearAll()
    names = list(dict.fromkeys(n for row in table.values() for n in row))
    sheet.set("A1", "'Configuration")
    for c, name in enumerate(names, start=2):
        sheet.set(f"{_column(c)}1", f"'{name}")
    for r, (configuration, row) in enumerate(table.items(), start=2):
        sheet.set(f"A{r}", f"'{configuration}")
        for c, name in enumerate(names, start=2):
            if row.get(name):
                # A formula refers to names of the other sheet, so here it is kept as text.
                mark = "'=" if _is_formula(row[name]) else "="
                sheet.set(f"{_column(c)}{r}", f"{mark}{row[name]}")
    sheet.setStyle(f"A1:{_column(len(names) + 1)}1", "bold")
    sheet.recompute()


def active_configuration(doc) -> str:
    return (doc.Meta or {}).get(ACTIVE) or DEFAULT


def _add_configuration(doc, name: str, values: dict, factor: float) -> dict:
    known = parameters_of(doc)
    if not known:
        raise ToolError(
            "NO_PARAMETERS",
            "A configuration needs parameters, and this document has none.",
            hint="parameters(action='set') defines them, action='link' ties dimensions to them.",
        )
    current = {p.name: p.content for p in known.values()}
    for wanted in values:
        _resolver(known)(wanted)
    table = _table(doc) or {active_configuration(doc): dict(current)}
    row = dict(table.get(name) or current)
    for parameter, value in values.items():
        if not isinstance(value, (dict, str)):
            dim = known[parameter].quantity.dim
            value = {"value": value, "kind": {LENGTH: "length", ANGLE: "angle"}.get(dim, "scalar")}
        row[parameter] = _content(value, known, factor)
    table[name] = row
    _write_table(doc, table)
    if name == active_configuration(doc):
        _apply(doc, name)
    return {"configuration": name}


def _delete_configuration(doc, name: str) -> dict:
    table = _table(doc)
    if name not in table:
        raise _unknown(name, table)
    if name == active_configuration(doc):
        raise ToolError(
            "CONFIGURATION_ACTIVE", f"'{name}' is active.", hint="Activate another configuration first."
        )
    del table[name]
    _write_table(doc, table)
    return {"deleted_configuration": name}


def _unknown(name: str, table: dict) -> ToolError:
    return ToolError(
        "CONFIGURATION_NOT_FOUND",
        f"There is no configuration '{name}'.",
        hint=f"Existing: {', '.join(table) or DEFAULT}. parameters(action='add_configuration') adds one.",
    )


def _store_active(doc) -> None:
    """Keep the active configuration's row equal to the values just set by hand."""
    table = _table(doc)
    row = table.setdefault(active_configuration(doc), {})
    row.update({p.name: p.content for p in parameters_of(doc).values()})
    _write_table(doc, table)


def _apply(doc, name: str) -> None:
    table = _table(doc)
    if name not in table:
        if name == active_configuration(doc):
            return
        raise _unknown(name, table)
    known = parameters_of(doc)
    for parameter, content in table[name].items():
        if content and parameter in known:
            _write(doc, parameter, content)
    doc.Meta = {**doc.Meta, ACTIVE: name}
    rebuild(doc)


def activate_configuration(session, name: str, doc=None) -> dict:
    doc = doc or session.active_doc()
    previous = active_configuration(doc)
    _apply(doc, name)
    _refuse_broken(doc)
    out = {"configuration": name, "previous": previous}
    if session is not None:
        out["body"] = selection.body_summary(doc)
    return out


def configurations(session) -> dict:
    doc = session.active_doc()
    return {"configurations": list(_table(doc)) or [DEFAULT], "active": active_configuration(doc)}


@contextlib.contextmanager
def with_configuration(session, doc, name: str):
    """``doc`` in another configuration, put back afterwards."""
    previous = active_configuration(doc)
    if name == previous:
        yield doc
        return
    _apply(doc, name)
    try:
        yield doc
    finally:
        _apply(doc, previous)


# ---------------------------------------------------------------------------
# configured copies for assemblies and drawings
# ---------------------------------------------------------------------------


def _copies(doc) -> list:
    return [o for o in doc.Objects if is_type(o, "Part::Feature") and getattr(o, "McpModel", "")]


def configured_copies(session, doc, model, sources: list, name: str) -> list:
    """The bodies of ``model`` in configuration ``name``, as hidden copies in ``doc``."""
    from .documents import _mark_saved, is_dirty

    existing = [o for o in _copies(doc) if o.McpModel == model.FileName and o.McpVariant == name]
    if existing:
        return existing
    clean = not is_dirty(model)
    out = []
    with with_configuration(session, model, name):
        _refuse_broken(model)
        for number, source in enumerate(sources):
            copy = doc.addObject("Part::Feature", f"{model.Name}_{re.sub(r'[^A-Za-z0-9]', '_', name)}")
            copy.addProperty("App::PropertyString", "McpModel", "MCP", "File this is a configuration of", 4)
            copy.addProperty("App::PropertyString", "McpVariant", "MCP", "Configuration shown", 4)
            copy.addProperty("App::PropertyInteger", "McpBody", "MCP", "Which body of the file", 4)
            copy.McpModel, copy.McpVariant, copy.McpBody = model.FileName, name, number
            _copy_state(copy, source)
            mark_helper(copy)
            out.append(copy)
    if clean:
        _mark_saved(model)
    return out


def _copy_state(copy, source) -> None:
    import Part

    # Plain face numbers: names built from the part's history mean nothing in this document.
    copy.Shape = Part.getShape(source, noElementMap=True)
    if hasattr(source, "ShapeMaterial"):
        copy.ShapeMaterial = source.ShapeMaterial


def refresh_copies(session, doc) -> int:
    """Rebuild every configured copy in ``doc`` from its file."""
    from .documents import _existing, _mark_saved, find_document, is_dirty, load_hidden
    from .mates import renew_references

    groups: dict[tuple, list] = {}
    for obj in _copies(doc):
        groups.setdefault((obj.McpModel, obj.McpVariant), []).append(obj)
    for (path, name), copies in groups.items():
        model = find_document(path) or load_hidden(session, _existing(path))
        clean = not is_dirty(model)
        with with_configuration(session, model, name):
            found = selection.results(model)
            for copy in copies:
                if copy.McpBody < len(found):
                    _copy_state(copy, found[copy.McpBody])
        if clean:
            _mark_saved(model)
    assembly = components.root(doc) if groups else None
    if assembly is not None:
        doc.recompute()
        for component in components.children(assembly):
            if getattr(component, "McpConfiguration", ""):
                renew_references(assembly, component)
        assembly.solve()
    return len(groups)


def configure_component(session, component, name: str) -> None:
    """Show a component in another configuration of its part file."""
    if components.is_subassembly(component):
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "A sub-assembly has no configurations in FreeCAD.",
            hint="Configure the parts inside it, or insert a second assembly file.",
        )
    from .documents import whole
    from .mates import renew_references

    doc = component.Document
    model = whole(components.source_doc(component))
    if name not in (_table(model) or {active_configuration(model): 0}):
        raise _unknown(name, _table(model))
    links = [leaf for _path, leaf in components.leaves(component)]
    sources = selection.results(model)
    copies = configured_copies(session, doc, model, sources, name)
    for number, link in enumerate(links):
        link.LinkedObject = copies[number]
    if "McpConfiguration" not in component.PropertiesList:
        component.addProperty("App::PropertyString", "McpConfiguration", "MCP", "Configuration shown", 4)
    component.McpConfiguration = name
    doc.recompute()
    renew_references(components.root(doc), component)
    session.activate(doc)
