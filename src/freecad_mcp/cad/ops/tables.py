"""Drawing tables: general, hole, BOM, revision, weldment cut list, weld, bend, punch, tolerance.

FreeCAD draws a spreadsheet on the sheet, so every table is a spreadsheet plus its view. The
request is stored with the view: rebuilding or exporting the drawing reads the model again and
rewrites the rows, so a bill of materials follows its assembly.
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path

from ...util.result import ToolError
from .. import components, selection
from ..session import ASSEMBLY, DRAWING, is_type, user_path
from ..view_frame import ViewFrame
from . import drawings, sheets

TABLE_TYPES = (
    "general",
    "hole",
    "bom",
    "revision",
    "weldment_cut_list",
    "weld",
    "bend",
    "punch",
    "general_tolerance",
)
ANCHORS = ("top_left", "top_right", "bottom_left", "bottom_right")
BOM_KINDS = ("top_level", "parts_only", "indented")

_RANGES = ("0.5 - 3", "3 - 6", "6 - 30", "30 - 120", "120 - 400", "400 - 1000", "1000 - 2000", "2000 - 4000")
#: ISO 2768-1 table 1, permissible deviations for linear dimensions.
ISO_2768_CLASSES = {
    "f": ("±0.05", "±0.05", "±0.1", "±0.15", "±0.2", "±0.3", "±0.5", "-"),
    "m": ("±0.1", "±0.1", "±0.2", "±0.3", "±0.5", "±0.8", "±1.2", "±2"),
    "c": ("±0.2", "±0.3", "±0.5", "±0.8", "±1.2", "±2", "±3", "±4"),
    "v": ("-", "±0.5", "±1", "±1.5", "±2.5", "±4", "±6", "±8"),
}
_CLASS_NAMES = {"f": "fine", "m": "medium", "c": "coarse", "v": "very coarse"}

_DEFAULT_ANCHOR = {
    "general": "top_left",
    "general_tolerance": "top_left",
    "hole": "top_left",
    "bend": "top_left",
}
_NEEDS_VIEW = ("hole", "bom", "weldment_cut_list", "weld", "bend", "punch")
_SPEC = "McpTableSpec"
_KIND = "McpTable"
_TEXT = 3.5  # mm
_ROW = 7.0  # mm
_MARGIN = 4.0  # mm of paper between the frame of the sheet and a table
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


# ---------------------------------------------------------------------------
# the rows of each table type
# ---------------------------------------------------------------------------


def _general(session, doc, view, spec: dict) -> list[list[str]]:
    data = [[_cell(c) for c in row] for row in spec["data"] or []]
    rows = max(spec["rows"] or 0, len(data))
    columns = max(spec["columns"] or 0, max((len(r) for r in data), default=0))
    if rows < 1 or columns < 1:
        raise ToolError("MISSING_PARAMETER", "A general table needs rows and columns, or data.")
    if (
        spec["rows"]
        and len(data) > spec["rows"]
        or spec["columns"]
        and any(len(r) > spec["columns"] for r in data)
    ):
        raise ToolError("INVALID_PARAMETER", "data does not fit the given rows and columns.")
    data += [[] for _ in range(rows - len(data))]
    return [row + [""] * (columns - len(row)) for row in data]


def _cell(value) -> str:
    if value is None:
        return ""
    return f"{value:g}" if isinstance(value, float) else str(value)


def _revision(session, doc, view, spec: dict) -> list[list[str]]:
    rows = [["REV", "DESCRIPTION", "DATE", "APPROVED"]]
    if spec["data"]:
        return rows + [([_cell(c) for c in row] + [""] * 4)[:4] for row in spec["data"]]
    known = {str(k).lower(): str(v) for k, v in _properties(doc).items()}
    revision = known.get("revision") or known.get("rev") or ""
    return [
        *rows,
        [
            revision,
            "",
            known.get("date", "") if revision else "",
            known.get("approved_by", "") if revision else "",
        ],
    ]


def _properties(doc) -> dict:
    from .documents import custom_properties

    return custom_properties(doc)


def _tolerance(session, doc, view, spec: dict) -> list[list[str]]:
    key = str(spec["tolerance_class"] or "m").lower()
    if key not in ISO_2768_CLASSES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown ISO 2768 class {key!r}.",
            hint=f"One of: {', '.join(ISO_2768_CLASSES)} (fine, medium, coarse, very coarse).",
        )
    spec["title"] = spec["title"] or f"GENERAL TOLERANCES ISO 2768-{key} ({_CLASS_NAMES[key]})"
    return [
        ["NOMINAL RANGE (mm)", "DEVIATION (mm)"],
        *(list(r) for r in zip(_RANGES, ISO_2768_CLASSES[key], strict=True)),
    ]


# -- bill of materials -------------------------------------------------------


def _bom(session, doc, view, spec: dict) -> list[list[str]]:
    model = drawings.source_document(view)
    kind = spec["bom_kind"]
    if session.doc_type(model) != ASSEMBLY:
        if kind in ("top_level", "indented"):
            raise ToolError(
                "TABLE_FAILED",
                f"bom_kind='{kind}' needs a view of an assembly.",
                hint="bom_kind='parts_only' works for a part.",
            )
        entries = [("1", _Entry(None, model, drawings.shown_configuration(view)), 1)]
    else:
        assembly = components.root(model)
        kind = kind or "top_level"
        if kind == "parts_only":
            counts = _group([leaf for c in components.children(assembly) for leaf in _parts(c)])
            entries = [(str(i), source, n) for i, (source, n) in enumerate(counts, start=1)]
        else:
            entries = _levels(components.children(assembly), "", kind == "indented")
    spec["bom_kind"] = kind or "parts_only"
    columns = _headings(spec, ["ITEM", "PART NUMBER", "DESCRIPTION", "MATERIAL", "QTY"])
    return [columns, *([_bom_cell(name, item, source, n) for name in columns] for item, source, n in entries)]


def _parts(component) -> list:
    if not components.is_subassembly(component):
        return [component]
    return [leaf for child in components.children(component) for leaf in _parts(child)]


def _group(items: list) -> list[tuple]:
    """``(document, quantity)`` of equal components, in tree order."""
    counts: dict[tuple, list] = {}
    for item in items:
        source = components.source_doc(item)
        key = (
            source.Name,
            getattr(item, "McpConfiguration", ""),
            "" if source is not item.Document else item.Name,
        )
        counts.setdefault(key, [_Entry(item, source), 0])[1] += 1
    return [(entry, n) for entry, n in counts.values()]


class _Entry:
    """A BOM line's part: its document plus the configuration in use."""

    def __init__(self, component, source, configuration: str = ""):
        self.component, self.doc = component, source
        self.configuration = configuration or getattr(component, "McpConfiguration", "")


def _levels(children: list, prefix: str, deep: bool) -> list[tuple]:
    out = []
    for number, (entry, count) in enumerate(_group(children), start=1):
        item = f"{prefix}{number}"
        out.append((item, entry, count))
        if deep and components.is_subassembly(entry.component):
            out += _levels(components.children(entry.component), f"{item}.", True)
    return out


def _bom_cell(heading: str, item: str, source, quantity: int) -> str:
    doc = getattr(source, "doc", source)
    known = {str(k).lower().replace(" ", "_"): str(v) for k, v in _properties(doc).items()}
    word = heading.strip().lower().replace(" ", "_").rstrip(".")
    if word in ("item", "item_no", "pos", "no"):
        return item
    if word in ("qty", "quantity"):
        return str(quantity)
    if word in ("part_number", "part", "name", "number"):
        name = known.get("part_number") or known.get("partno") or doc.Label
        configuration = getattr(source, "configuration", "")
        return f"{name} ({configuration})" if configuration else name
    if word == "description":
        return known.get("description") or doc.Comment
    if word == "material":
        return known.get("material") or _material(doc)
    if word in ("mass", "weight", "mass_kg", "weight_kg"):
        from .parameters import with_configuration

        configuration = getattr(source, "configuration", "")
        if not configuration:
            return _mass(doc)
        with with_configuration(None, doc, configuration):
            return _mass(doc)
    return known.get(word, "")


def _material(doc) -> str:
    names = {getattr(getattr(o, "ShapeMaterial", None), "Name", "") for o in selection.results(doc)} - {
        "",
        "Default",
    }
    return ", ".join(sorted(names))


def _mass(doc) -> str:
    from .features import density_of

    total = 0.0
    for obj in selection.results(doc):
        density = density_of(obj)
        if not density:
            return ""
        total += obj.Shape.Volume * 1e-9 * density
    return f"{total:.3g}" if total else ""


# -- tables of one view --------------------------------------------------------


def _holes(session, doc, view, spec: dict) -> list[list[str]]:
    from .annotations import holes_of_view

    frame = ViewFrame(view)
    holes = [(h, c) for h, c in holes_of_view(view) if h.axis.dot(frame.normal) > 0 or h.through]
    if spec["faces"]:
        holes = _holes_on(view, holes, spec["faces"])
    if not holes:
        raise ToolError(
            "TABLE_FAILED",
            f"'{view.Label}' shows no hole face on.",
            hint="Use a view that looks into the holes.",
        )
    ox, oy = _datum(view, frame, spec["datum"])
    letters: dict[tuple, str] = {}
    counts: dict[str, int] = {}
    rows, tags = [["TAG", "X LOC", "Y LOC", "SIZE"]], []
    ordered = sorted(holes, key=lambda e: (e[0].key[0], str(e[0].key), round(e[1][0], 3), round(e[1][1], 3)))
    for hole, (x, y) in ordered:
        letter = letters.setdefault(hole.key, _LETTERS[len(letters) % 26])
        counts[letter] = counts.get(letter, 0) + 1
        tag = f"{letter}{counts[letter]}"
        rows.append([tag, _number(x - ox), _number(y - oy), hole.callout()])
        tags.append((tag, x, y, hole))
    spec["_tags"] = tags
    return rows


def _number(value: float) -> str:
    return f"{round(value, 2) + 0.0:.2f}"


def _model_faces(view) -> list:
    return selection.faces(drawings.source_document(view))


def _holes_on(view, holes: list, numbers) -> list:
    """Holes that open on, or are made of, the given faces of the model."""
    import Part

    faces = [selection.by_index(_model_faces(view), n, "face").shape for n in numbers]
    out = []
    for hole, at in holes:
        on = False
        for face in faces:
            if face.Surface.TypeId == "Part::GeomPlane":
                near = face.Surface.projectPoint(hole.centre).distanceToPoint(hole.centre) < 1e-3
                rim = Part.Circle(hole.centre, hole.axis, _mouth(hole) / 2).toShape()
                on = on or (near and face.distToShape(rim)[0] < 1e-3)
            elif hasattr(face.Surface, "Axis") and abs(face.Surface.Axis.dot(hole.axis)) > 0.9999:
                centre = getattr(face.Surface, "Center", None) or face.Surface.Apex
                on = on or (centre - hole.centre).cross(hole.axis).Length < 1e-3
        if on:
            out.append((hole, at))
    return out


def _mouth(hole) -> float:
    wider = [pair[0] for pair in (hole.counterbore, hole.countersink) if pair]
    return max(wider, default=hole.diameter)


def _datum(view, frame: ViewFrame, datum) -> tuple[float, float]:
    """The table's origin in view space; default the lower left corner of the part."""
    if datum is None:
        x0, y0, _x1, _y1 = frame.box()
        return x0, y0
    if not isinstance(datum, dict) or set(datum) not in ({"vertex"}, {"edges"}):
        raise ToolError(
            "INVALID_PARAMETER", f"datum must be {{'vertex': i}} or {{'edges': [i, j]}}, got {datum!r}."
        )
    model = drawings.source_document(view)
    if "vertex" in datum:
        points = [v.Point for body in selection.results(model) for v in body.Shape.Vertexes]
        number = int(datum["vertex"])
        if not 1 <= number <= len(points):
            raise ToolError("INVALID_INDEX", f"The model has vertices 1..{len(points)}, not {number}.")
        return frame.to_view(points[number - 1])
    if len(datum["edges"]) != 2:
        raise ToolError("INVALID_PARAMETER", "datum edges needs exactly two edge numbers.")
    lines = []
    for number in datum["edges"]:
        edge = selection.by_index(selection.edges(model), number, "edge").shape
        a, b = (frame.to_view(v.Point) for v in (edge.Vertexes[0], edge.Vertexes[-1]))
        lines.append((a, (b[0] - a[0], b[1] - a[1])))
    (p, u), (q, v) = lines
    cross = u[0] * v[1] - u[1] * v[0]
    if abs(cross) < 1e-9 * max(1.0, math.hypot(*u) * math.hypot(*v)):
        raise ToolError("INVALID_PARAMETER", "The two datum edges do not cross in this view.")
    t = ((q[0] - p[0]) * v[1] - (q[1] - p[1]) * v[0]) / cross
    return p[0] + t * u[0], p[1] + t * u[1]


def _cut_list(session, doc, view, spec: dict) -> list[list[str]]:
    from .weldments import cut_list

    found = cut_list(drawings.source_document(view))
    if not found:
        raise ToolError("TABLE_FAILED", "The model in this view has no structural members.")
    rows = [["ITEM", "QTY", "DESCRIPTION", "LENGTH (mm)"]]
    return rows + [
        [str(i), str(r["quantity"]), r["profile"], _number(r["length_mm"])]
        for i, r in enumerate(found, start=1)
    ]


def _welds(session, doc, view, spec: dict) -> list[list[str]]:
    model = drawings.source_document(view)
    groups: dict[tuple, list] = {}
    for obj in _with_components(session, model):
        if "WeldLength" in obj.PropertiesList:
            entry = groups.setdefault((round(obj.WeldSize.Value, 3), round(obj.WeldLength.Value, 3)), [0])
            entry[0] += 1
    if not groups:
        raise ToolError("TABLE_FAILED", "The model in this view has no weld beads.")
    rows = [["ITEM", "QTY", "WELD SIZE (mm)", "SYMBOL", "WELD LENGTH (mm)"]]
    ordered = sorted(groups.items())
    return rows + [
        [str(i), str(n), f"{size:g}", "Fillet", _number(length)]
        for i, ((size, length), (n,)) in enumerate(ordered, 1)
    ]


def _with_components(session, model) -> list:
    if session.doc_type(model) != ASSEMBLY:
        return list(model.Objects)
    docs = [
        components.source_doc(leaf) for c in components.children(components.root(model)) for leaf in _parts(c)
    ]
    return [o for d in [model, *docs] for o in d.Objects]


def _flat_of(view):
    from . import sheetmetal

    flat = sheetmetal.find_flat_pattern(drawings.source_document(view))
    if flat is None:
        raise ToolError("TABLE_FAILED", "This table needs a view of a sheet-metal part's flat pattern.")
    return flat


def _bends(session, doc, view, spec: dict) -> list[list[str]]:
    from .sheetmetal import bends_of

    bends = bends_of(_flat_of(view))
    if not bends:
        raise ToolError("TABLE_FAILED", "The flat pattern has no bends.")
    rows = [["TAG", "DIRECTION", "ANGLE", "INNER RADIUS"]]
    return rows + [
        [_LETTERS[i % 26], b["direction"].upper(), f"{b['angle']:g}°", _number(b["radius_mm"])]
        for i, b in enumerate(bends)
    ]


def _punches(session, doc, view, spec: dict) -> list[list[str]]:
    groups: dict[tuple, int] = {}
    for obj in drawings.source_document(view).Objects:
        if "toolObject" not in obj.PropertiesList:
            continue
        name = getattr(obj, "McpTool", "") or "Forming tool"
        places = getattr(obj, "Sketch", None)
        count = (
            len([g for g in places.Geometry if g.TypeId in ("Part::GeomCircle", "Part::GeomPoint")])
            if places
            else 1
        )
        key = (name, round(obj.angle.Value, 3))
        groups[key] = groups.get(key, 0) + max(count, 1)
    if not groups:
        raise ToolError(
            "TABLE_FAILED", "The part has no forming tool (punch).", hint="Holes belong in a hole table."
        )
    rows = [["PUNCH ID", "QTY", "ANGLE"]]
    return rows + [[name, str(n), f"{angle:g}°"] for (name, angle), n in sorted(groups.items())]


_CONTENT = {
    "general": _general,
    "hole": _holes,
    "bom": _bom,
    "revision": _revision,
    "weldment_cut_list": _cut_list,
    "weld": _welds,
    "bend": _bends,
    "punch": _punches,
    "general_tolerance": _tolerance,
}


# ---------------------------------------------------------------------------
# templates: a CSV file whose first row holds the column headings
# ---------------------------------------------------------------------------


def _template(session, name) -> str | None:
    if not name:
        return None
    path = user_path(name)
    folder = session.config.template_dir
    choices = [path, *(sorted(Path(folder).rglob("*.csv")) if folder and Path(folder).is_dir() else [])]
    for choice in choices:
        if (
            choice.suffix.lower() == ".csv"
            and choice.is_file()
            and (choice == path or choice.stem.lower() == path.stem.lower())
        ):
            return str(choice)
    raise ToolError(
        "FILE_NOT_FOUND",
        f"No table template '{name}'.",
        hint="A template is a .csv file whose first row holds the column headings; list_drawing_resources lists them.",
    )


def _headings(spec: dict, default: list[str]) -> list[str]:
    if not spec["template"]:
        return default
    with open(spec["template"], newline="", encoding="utf-8-sig") as handle:
        first = next((row for row in csv.reader(handle) if any(cell.strip() for cell in row)), None)
    if not first:
        raise ToolError("TABLE_FAILED", f"'{spec['template']}' has no heading row.")
    return [cell.strip() for cell in first]


# ---------------------------------------------------------------------------
# drawing the table
# ---------------------------------------------------------------------------


def insert_table(
    session,
    table_type: str,
    *,
    view=None,
    at=None,
    anchor=None,
    template=None,
    rows=None,
    columns=None,
    data=None,
    title=None,
    bom_kind=None,
    configuration=None,
    datum=None,
    faces=None,
    tolerance_class=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc(DRAWING)
    key = str(table_type).lower()
    if key not in TABLE_TYPES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown table_type {table_type!r}.",
            hint=f"One of: {', '.join(TABLE_TYPES)}.",
        )
    for word, given, allowed in (("anchor", anchor, ANCHORS), ("bom_kind", bom_kind, BOM_KINDS)):
        if given is not None and given not in allowed:
            raise ToolError(
                "INVALID_PARAMETER", f"Unknown {word} {given!r}.", hint=f"One of: {', '.join(allowed)}."
            )
    page = sheets.active_page(doc)
    target = drawings.find_view(doc, view) if (key in _NEEDS_VIEW or view) else None
    spec = {
        "type": key, "view": target.Name if target is not None else None, "template": _template(session, template),
        "rows": rows, "columns": columns, "data": data, "title": title, "bom_kind": bom_kind,
        "configuration": configuration, "datum": datum, "faces": faces, "tolerance_class": tolerance_class,
    }  # fmt: skip
    content = _content(session, doc, target, spec)
    sheet = doc.addObject("Spreadsheet::Sheet", "Table_Data")
    shown = doc.addObject("TechDraw::DrawViewSpreadsheet", "Table")
    page.addView(shown)
    for name in (_SPEC, _KIND):
        shown.addProperty("App::PropertyString", name, "MCP", "What this table shows", 4)
    setattr(shown, _KIND, key)
    shown.Label = _free_label(doc, shown, f"{key.title().replace('_', '')}_Table")
    shown.Source = sheet
    size = _fill(sheet, shown, spec["title"], content)
    corner = anchor or _DEFAULT_ANCHOR.get(key, "top_right")
    spot = converter.points_to_mm(at[:2], unit) if at else _free_corner(page, corner, size)
    spec["corner"], spec["spot"], spec["size"] = corner, list(spot), list(size)
    _place(shown, size, corner, spot)
    if key == "hole":
        spec["tag_objects"] = _tag_holes(doc, page, target, spec.pop("_tags"))
    if key == "general_tolerance":
        letter = str(tolerance_class or "m").lower()
        doc.Meta = {
            **doc.Meta,
            "general_tolerances": doc.Meta.get("general_tolerances") or f"ISO 2768-{letter}",
        }
        sheets.fill_title_block(doc, page)
    setattr(shown, _SPEC, json.dumps(spec))
    doc.recompute()
    out = {
        "table": shown.Label,
        "table_type": key,
        "rows": len(content),
        "columns": len(content[0]),
        "view": target.Label if target is not None else None,
        "area": [round(converter.from_mm(v), 3) for v in _box(shown, size)],
    }
    if key == "bom":
        out["bom_kind"] = spec["bom_kind"]
    if key != "general":
        out["content"] = content[:40]
    covered = [
        v.Label for v in drawings.model_views(page) if _hits(ViewFrame(v).sheet_box(), _box(shown, size))
    ]
    if covered:
        out["note"] = f"The table covers {', '.join(covered)}; pass at=[x, y] or another anchor."
    return out


def _content(session, doc, view, spec: dict) -> list[list[str]]:
    wanted = spec.get("configuration")
    if wanted and view is not None:
        from .parameters import with_configuration

        with with_configuration(session, drawings.source_document(view), wanted):
            return _headed(_CONTENT[spec["type"]](session, doc, view, spec), spec)
    return _headed(_CONTENT[spec["type"]](session, doc, view, spec), spec)


def _headed(content: list[list[str]], spec: dict) -> list[list[str]]:
    """Template headings replace the standard ones; a BOM has already picked its columns by them."""
    if spec["template"] and spec["type"] not in ("bom", "general"):
        custom = _headings(spec, content[0])
        content[0] = [custom[i] if i < len(custom) else old for i, old in enumerate(content[0])]
    return content


def _free_label(doc, own, wanted: str) -> str:
    label, number = wanted, 2
    while any(o is not own for o in doc.getObjectsByLabel(label)):
        label, number = f"{wanted}{number}", number + 1
    return label


def _fill(sheet, shown, title, content: list[list[str]]) -> tuple[float, float]:
    """Write the cells; returns the table's size on paper in mm."""
    sheet.clearAll()
    count = len(content[0])
    heads = [len(title and str(title) or "")]
    first = 1
    if title:
        first = 2
        sheet.set("A1", f"'{title}")
        if count > 1:
            sheet.mergeCells(f"A1:{_column(count)}1")
        sheet.setStyle("A1", "bold")
    for r, row in enumerate(content, start=first):
        for c, text in enumerate(row, start=1):
            sheet.set(f"{_column(c)}{r}", f"'{text or ' '}")
    last = first + len(content) - 1
    sheet.setStyle(f"A{first}:{_column(count)}{first}", "bold")
    sheet.setAlignment(f"A1:{_column(count)}{last}", "center|vcenter")
    widths = [max(max(len(row[c]) for row in content) * _TEXT * 0.72 + 5, 12.0) for c in range(count)]
    missing = heads[0] * _TEXT * 0.72 + 5 - sum(widths)
    if missing > 0:
        widths = [w + missing / count for w in widths]
    for c, width in enumerate(widths, start=1):
        sheet.setColumnWidth(_column(c), round(width * 10))
    for r in range(1, last + 1):
        sheet.setRowHeight(str(r), round(_ROW * 10))
    sheet.recompute()
    shown.CellStart, shown.CellEnd = "A1", f"{_column(count)}{last}"
    shown.TextSize = _TEXT * 10
    shown.LineWidth = 1.0
    shown.ScaleType, shown.Scale = "Custom", 0.1 * _UNITS
    shown.recompute()
    return sum(round(w * 10) / 10 for w in widths), last * _ROW


#: Scale at which one SVG unit of a table prints as one millimetre (FreeCAD assumes 96 dpi).
_UNITS = 96 / 25.4


def _column(number: int) -> str:
    out = ""
    while number:
        number, rest = divmod(number - 1, 26)
        out = _LETTERS[rest] + out
    return out


def _corner_of(page, corner: str) -> tuple[float, float]:
    """The inside of the sheet's frame at a corner, above the title block."""
    w, h = sheets.page_size(page)
    framed = getattr(page, "McpFormat", "none") != "none"
    left, other = (20.0, 10.0) if framed else (0.0, 0.0)
    y = h - other - _MARGIN if corner.startswith("top") else other + _MARGIN
    if corner == "bottom_right" and framed:
        y += 55.0
    return (left + _MARGIN if corner.endswith("left") else w - other - _MARGIN), y


def _free_corner(page, corner: str, size: tuple[float, float]) -> tuple[float, float]:
    """The sheet corner, moved along the edge past views and tables that are already there."""
    x, y = _corner_of(page, corner)
    taken = [ViewFrame(v).sheet_box() for v in drawings.model_views(page)] + boxes_on(page)
    height = sheets.page_size(page)[1]
    down = corner.startswith("top")
    x0 = x if corner.endswith("left") else x - size[0]
    for step in range(int(height / 3)):
        top = y - step * 3 if down else y + step * 3 + size[1]
        if top - size[1] < 12 or top > height - 12:
            break
        area = (x0 - 3, top - size[1] - 3, x0 + size[0] + 3, top + 3)
        if not any(_hits(area, box) for box in taken):
            return x, top if down else top - size[1]
    return x, y


def boxes_on(page) -> list[tuple]:
    """Paper covered by the tables made here."""
    out = []
    for view in sheets.views_on(page):
        spec = json.loads(getattr(view, _SPEC, "") or "{}")
        if spec.get("size"):
            out.append(_box(view, spec["size"]))
    return out


def _place(shown, size: tuple[float, float], corner: str, spot) -> None:
    width, height = size
    shown.X = spot[0] + (width / 2 if corner.endswith("left") else -width / 2)
    shown.Y = spot[1] + (-height / 2 if corner.startswith("top") else height / 2)


def _box(shown, size) -> tuple[float, float, float, float]:
    x, y = shown.X.Value, shown.Y.Value
    return x - size[0] / 2, y - size[1] / 2, x + size[0] / 2, y + size[1] / 2


def _hits(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _tag_holes(doc, page, view, tags: list) -> list[str]:
    """Put each hole's tag beside it on the sheet."""
    names = []
    frame = ViewFrame(view)
    for tag, x, y, hole in tags:
        note = doc.addObject("TechDraw::DrawViewAnnotation", "Hole_Tag")
        page.addView(note)
        note.Text = [tag]
        note.TextSize = _TEXT
        note.ScaleType, note.Scale = "Custom", 1.0
        reach = _mouth(hole) / 2 * 0.71
        px, py = frame.to_sheet(x + reach, y + reach)
        note.X, note.Y = px + 3.0, py + 2.0
        names.append(note.Name)
    return names


def refresh(session, doc) -> list[str]:
    """Read the models again and rewrite every table that shows one."""
    changed = []
    for shown in [
        o for o in doc.Objects if is_type(o, "TechDraw::DrawViewSpreadsheet") and getattr(o, _SPEC, "")
    ]:
        spec = json.loads(getattr(shown, _SPEC))
        if spec["type"] in ("general", "general_tolerance"):
            continue
        view = doc.getObject(spec["view"]) if spec["view"] else None
        if spec["view"] and view is None:
            continue
        before = _read(shown.Source)
        content = _content(session, doc, view, spec)
        tags = spec.pop("_tags", None)
        size = _fill(shown.Source, shown, spec["title"], content)
        if tags is not None:  # the view may have moved even when the rows are the same
            for name in spec.get("tag_objects", []):
                if doc.getObject(name) is not None:
                    doc.removeObject(name)
            spec["tag_objects"] = _tag_holes(doc, _page_of(doc, shown), view, tags)
            setattr(shown, _SPEC, json.dumps(spec))
        if _read(shown.Source) == before:
            continue
        _place(shown, size, spec["corner"], spec["spot"])
        spec["size"] = list(size)
        setattr(shown, _SPEC, json.dumps(spec))
        changed.append(shown.Label)
    return changed


def _page_of(doc, view):
    return next(p for p in sheets.pages(doc) if view in sheets.views_on(p))


def _read(sheet) -> dict:
    return {cell: sheet.getContents(cell) for cell in sheet.getUsedCells()}


def read_table(shown) -> list[list[str]]:
    """The visible text of a table, row by row."""
    sheet = shown.Source
    if sheet is None:
        return []
    rows: dict[int, dict[int, str]] = {}
    for cell in sheet.getUsedCells():
        letters = cell.rstrip("0123456789")
        column = 0
        for letter in letters:
            column = column * 26 + _LETTERS.index(letter) + 1
        rows.setdefault(int(cell[len(letters) :]), {})[column] = (
            str(sheet.getContents(cell)).lstrip("'").strip()
        )
    return [[row.get(c, "") for c in range(1, max(row) + 1)] for _n, row in sorted(rows.items())]
