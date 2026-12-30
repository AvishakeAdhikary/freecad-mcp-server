"""Drawing sheets on TechDraw: paper, sheet format, scale, projection, title block, page export.

A sheet is a ``TechDraw::DrawPage``. Its format is an SVG template with editable text
fields; the ones the document knows (title, author, material, scale, date) are filled in
and the sample names FreeCAD ships in its templates are cleared.
"""

from __future__ import annotations

import datetime
import re
import tempfile
from pathlib import Path

from ...util.result import ToolError, one_of
from ..drawing_style import style, write_page
from ..session import DRAWING, app, gui, is_type

#: Paper words -> (width, height) in mm; ``custom`` takes its size from the call.
PAPER_MM = {
    "A4": (297.0, 210.0),
    "A4_portrait": (210.0, 297.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
    "ANSI_A": (279.4, 215.9),
    "ANSI_A_portrait": (215.9, 279.4),
    "ANSI_B": (431.8, 279.4),
    "ANSI_C": (558.8, 431.8),
    "ANSI_D": (863.6, 558.8),
    "ANSI_E": (1117.6, 863.6),
}
PAPER_SIZES = (*PAPER_MM, "custom")
PROJECTIONS = {"first": "First angle", "third": "Third angle"}
RESOURCE_KINDS = ("sheet_formats", "drawing_templates", "table_templates", "paper_sizes")

_STANDARD_FORMATS = {
    **{size: f"{size}_Landscape_ISO5457_minimal" for size in ("A4", "A3", "A2", "A1", "A0")},
    "A4_portrait": "A4_Portrait_ISO5457_minimal",
    **{f"ANSI_{letter}": f"ANSI{letter}_Landscape" for letter in "ABCDE"},
    "ANSI_A_portrait": "ANSIA_Portrait",
}
_BLANK = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<svg width="{w:g}mm" height="{h:g}mm" version="1.1" viewBox="0 0 {w:g} {h:g}" xmlns="http://www.w3.org/2000/svg">\n'
    '<rect x="0" y="0" width="{w:g}" height="{h:g}" fill="none" stroke="none"/>\n</svg>\n'
)
_FORMAT = "McpFormat"
_ACTIVE = "freecad_mcp.sheet"

#: Title-block field (as templates name it) -> the custom properties that fill it.
_FIELDS = {
    "title": ("title",),
    "fc-title": ("title",),
    "drawingtitle1": ("title",),
    "drawingtitle2": ("subtitle",),
    "subtitle": ("subtitle",),
    "supplementary_title_1": ("subtitle",),
    "drawing_number": ("drawing_number", "part_number", "partno", "part_no", "number"),
    "creator": ("creator", "drawn_by", "drawnby", "author", "createdby"),
    "authorname": ("creator", "drawn_by", "drawnby", "author", "createdby"),
    "drawnby": ("creator", "drawn_by", "drawnby", "author", "createdby"),
    "approval_person": ("approved_by", "approvedby", "approver", "checked_by"),
    "supervisorname": ("approved_by", "approvedby", "approver", "checked_by"),
    "approved1": ("approved_by", "approvedby", "approver"),
    "checkedby": ("checked_by", "checkedby"),
    "part_material": ("material",),
    "revision_index": ("revision", "rev"),
    "legal_owner_1": ("company", "organization"),
    "companyname": ("company", "organization"),
    "companyaddress": ("company_address", "address"),
    "general_tolerances": ("general_tolerances", "tolerances"),
    "document_type": ("document_type",),
    "document_status": ("status", "document_status"),
    "responsible_department": ("department",),
    "weight": ("weight", "mass"),
    "date_of_issue": ("date",),
    "creationdate": ("date",),
}
_SCALE_FIELDS = ("scale",)
_SHEET_FIELDS = ("sheet_number", "sheetnumber", "sheet")
_KEEP = ("language_code", "copyright")


# ---------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------


def pages(doc) -> list:
    return [o for o in doc.Objects if is_type(o, "TechDraw::DrawPage")]


def find_page(doc, name: str):
    return next((p for p in pages(doc) if name in (p.Label, p.Name)), None)


def active_page(doc):
    """The sheet later calls draw on: the last one set up, else the last one made."""
    found = pages(doc)
    if not found:
        raise ToolError(
            "NO_SHEET",
            f"'{doc.Label}' has no drawing sheet.",
            hint="new_document(doc_type='drawing') creates one.",
        )
    name = (doc.Meta or {}).get(_ACTIVE)
    return next((p for p in found if p.Name == name), found[-1])


def _activate(doc, page) -> None:
    doc.Meta = {**doc.Meta, _ACTIVE: page.Name}


def views_on(page) -> list:
    """Every view on a page, including those inside view groups."""
    out, waiting = [], list(page.Views)  # getAllViews() returns objects without their own methods
    while waiting:
        view = waiting.pop(0)
        if view is not None and view not in out:
            out.append(view)
            waiting += getattr(view, "Views", None) or []
    return out


def page_size(page) -> tuple[float, float]:
    return float(page.PageWidth), float(page.PageHeight)


def _paper_word(width: float, height: float) -> str:
    for word, (w, h) in PAPER_MM.items():
        if abs(w - width) < 0.6 and abs(h - height) < 0.6:
            return word
    return "custom"


# ---------------------------------------------------------------------------
# templates
# ---------------------------------------------------------------------------


def _template_roots() -> list[Path]:
    from ..host import SESSION

    roots = [Path(app().getResourceDir()) / "Mod" / "TechDraw" / "Templates"]
    user = (
        app().ParamGet("User parameter:BaseApp/Preferences/Mod/TechDraw/Files").GetString("TemplateDir", "")
    )
    for extra in (user, SESSION.config.template_dir):
        if extra and Path(extra).is_dir():
            roots.append(Path(extra))
    return roots


def _template_files() -> list[Path]:
    found: dict[str, Path] = {}
    for root in _template_roots():
        for path in sorted(root.rglob("*.svg")):
            if path.parent.name != "titleblocks" and path.stem != "HowToExample":
                found[str(path.resolve()).lower()] = path
    return list(found.values())


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+[0-9]*|[0-9]+", text.lower().replace("ansi_", "ansi")))


def _resolve_format(name: str, size: str) -> Path:
    """A template file from a path, a file name or a loose name such as ``a3 - iso``."""
    direct = Path(name).expanduser()
    if direct.suffix.lower() == ".svg" and direct.is_file():
        return direct
    files = _template_files()
    stem = Path(name).stem.lower() if name.lower().endswith(".svg") else name.strip().lower()
    for path in files:
        if path.stem.lower() == stem:
            return path
    wanted = _words(name)
    close = [p for p in files if wanted and wanted <= _words(p.stem) | _words(p.parent.name)]
    if close:
        standard = _STANDARD_FORMATS.get(size, "")
        return min(
            close, key=lambda p: (p.stem != standard, "blank" in p.stem, "notitle" in p.stem, len(p.stem))
        )
    raise ToolError(
        "FILE_NOT_FOUND",
        f"No sheet format '{name}'.",
        hint="Give an .svg path, 'none', or a name from list_drawing_resources(kind='sheet_formats').",
        details={"examples": [p.stem for p in files][:12]},
    )


def _blank_template(width: float, height: float) -> Path:
    """FreeCAD copies the file into the document, so a temporary one is enough."""
    folder = Path(tempfile.gettempdir()) / "freecad-mcp-sheets"
    folder.mkdir(exist_ok=True)
    path = folder / f"blank_{width:g}x{height:g}.svg"
    path.write_text(_BLANK.format(w=width, h=height), encoding="utf-8")
    return path


def _apply_template(doc, page, path: Path) -> None:
    old = page.Template
    kept = dict(old.EditableTexts) if old is not None else {}
    template = doc.addObject("TechDraw::DrawSVGTemplate", "Template")
    template.Template = str(path)
    page.Template = template
    if old is not None:
        doc.removeObject(old.Name)
    doc.recompute()
    own = dict(template.EditableTexts)
    defaults = {} if old is not None else dict.fromkeys(own, "")
    template.EditableTexts = {k: kept.get(k, defaults.get(k, "")) if k not in _KEEP else own[k] for k in own}


def fill_title_block(doc, page=None) -> dict:
    """Write what the document knows into the title block; other fields stay as they are."""
    from .documents import custom_properties

    known = _by_field(custom_properties(doc))
    model = _model_shown(doc if page is None else page)
    if model is not None:
        known = {**_by_field(custom_properties(model)), **known}
    known.setdefault("title", known.get("description") or doc.Label)
    for name, value in (("company", doc.Company), ("creator", doc.CreatedBy)):
        if value:
            known.setdefault(name, value)
    known.setdefault("date", datetime.date.today().isoformat())
    material = _material_shown(page) if page is not None else None
    if material:
        known.setdefault("material", material)
    every = pages(doc)
    for sheet in [page] if page is not None else every:
        template = sheet.Template
        if template is None or not is_type(template, "TechDraw::DrawSVGTemplate"):
            continue
        texts = dict(template.EditableTexts)
        for field in texts:
            low = field.lower()
            if low in _SCALE_FIELDS:
                texts[field] = scale_text(sheet.Scale)
            elif low in _SHEET_FIELDS:
                texts[field] = f"{every.index(sheet) + 1} / {len(every)}"
            else:
                value = known.get(low) or next((known[k] for k in _FIELDS.get(low, ()) if known.get(k)), None)
                if value:
                    texts[field] = value
        template.EditableTexts = texts
    return known


def _by_field(properties: dict) -> dict:
    return {str(k).lower().replace(" ", "_"): str(v) for k, v in properties.items() if v not in (None, "")}


def _model_shown(owner):
    """The document of the first model a sheet (or any sheet of a drawing) shows."""
    for page in [owner] if is_type(owner, "TechDraw::DrawPage") else pages(owner):
        for view in views_on(page):
            for source in [*(getattr(view, "XSource", None) or []), *(getattr(view, "Source", None) or [])]:
                if source.Document is not page.Document:
                    return source.Document
    return None


def _material_shown(page) -> str | None:
    """The material shared by every body the sheet shows, or ``None``."""
    names = set()
    for view in views_on(page):
        for source in getattr(view, "XSource", None) or []:
            material = getattr(source, "ShapeMaterial", None)
            if material is not None and material.Name and material.Name != "Default":
                names.add(material.Name)
    return names.pop() if len(names) == 1 else None


def scale_text(scale: float) -> str:
    if scale >= 1:
        return f"{scale:.4g} : 1"
    return f"1 : {1 / scale:.4g}"


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------


def new_page(doc, template_path=None, width: float = 420.0, height: float = 297.0):
    """The first sheet of a new drawing document (called by ``new_document``)."""
    word = _paper_word(width, height)
    if template_path:
        source = _resolve_format(str(template_path), word)
    elif word in _STANDARD_FORMATS:
        source = _resolve_format(_STANDARD_FORMATS[word], word)
    else:
        source = _blank_template(width, height)
    page = _add_page(doc, "Sheet1", source, source.stem if word != "custom" or template_path else "none")
    page.ProjectionType = PROJECTIONS["first"]
    return page


def _add_page(doc, label: str, source: Path, format_name: str):
    page = doc.addObject("TechDraw::DrawPage", "Page")
    page.addProperty("App::PropertyString", _FORMAT, "MCP", "Sheet format in use", 4)
    page.Label = label
    page.KeepUpdated = True
    _apply_template(doc, page, source)
    setattr(page, _FORMAT, format_name)
    page.Scale = 1.0
    _activate(doc, page)
    fill_title_block(doc, page)
    return page


def _size_of(size: str, width, height, converter, unit) -> tuple[float, float]:
    if size != "custom":
        return PAPER_MM[size]
    if width is None or height is None:
        raise ToolError("MISSING_PARAMETER", "size='custom' needs width and height.")
    w, h = converter.to_mm(width, unit), converter.to_mm(height, unit)
    if w < 10 or h < 10:
        raise ToolError(
            "INVALID_PARAMETER", f"A {w:g} x {h:g} mm sheet is too small.", hint="Check the unit."
        )
    return w, h


def _scale_of(scale) -> float | None:
    if scale is None:
        return None
    values = [float(v) for v in scale] if isinstance(scale, (list, tuple)) else [float(scale), 1.0]
    if len(values) != 2 or min(values) <= 0:
        raise ToolError("INVALID_PARAMETER", "scale is [numerator, denominator], e.g. [1, 2].")
    return values[0] / values[1]


def setup_sheet(
    session,
    *,
    name=None,
    size: str = "A3",
    width=None,
    height=None,
    format=None,
    show_format=None,
    scale=None,
    projection: str | None = None,
    new: bool = False,
    unit=None,
    converter=None,
) -> dict:
    """Change the active sheet, or add one with ``new``."""
    doc = session.require_doc(DRAWING)
    word = next((p for p in PAPER_SIZES if p.lower() == str(size).lower()), None)
    if word is None:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown paper size {size!r}.", hint=f"One of: {', '.join(PAPER_SIZES)}."
        )
    before = describe_sheet(active_page(doc))["projection"] if pages(doc) else "first"
    projection = one_of(projection or before, "projection", PROJECTIONS)
    angle = PROJECTIONS[projection]
    paper = _size_of(word, width, height, converter, unit)
    ratio = _scale_of(scale)
    wanted = str(format).strip() if format else _STANDARD_FORMATS.get(word, "none")
    hidden = wanted.lower() == "none" or show_format is False
    source = _blank_template(*paper) if hidden else _resolve_format(wanted, word)
    if name and find_page(doc, name) not in (None, None if new else active_page(doc)):
        raise ToolError(
            "SHEET_SETUP_FAILED", f"There already is a sheet '{name}'.", hint="Choose another name."
        )
    if new or not pages(doc):
        page = _add_page(
            doc, name or f"Sheet{len(pages(doc)) + 1}", source, "none" if hidden else source.stem
        )
        for other in pages(doc):
            fill_title_block(doc, other)
    else:
        page = active_page(doc)
        _apply_template(doc, page, source)
        setattr(page, _FORMAT, "none" if hidden else source.stem)
        if name:
            page.Label = name
    page.ProjectionType = angle
    if ratio is not None:
        page.Scale = ratio
        for view in views_on(page):
            view.touch()
    fill_title_block(doc, page)
    doc.recompute()
    out = describe_sheet(page)
    if not hidden and word != "custom" and out["size"] != word:
        out["note"] = (
            f"The format '{source.stem}' fixes the paper at {out['size']} ({out['width']:g} x {out['height']:g} mm)."
        )
    if projection == "third" and "ISO5457" in source.stem and not hidden:
        out["note"] = (
            "This ISO format prints the first-angle symbol; use an ANSI format or format='none' for third angle."
        )
    outside = [v.Label for v in views_on(page) if _off_sheet(v, page)]
    if outside:
        out["views_outside_sheet"] = outside
    return out


def _off_sheet(view, page) -> bool:
    if is_type(view, "TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon") or not hasattr(view, "X"):
        return False
    w, h = page_size(page)
    return not (0 <= view.X.Value <= w and 0 <= view.Y.Value <= h)


def describe_sheet(page) -> dict:
    w, h = page_size(page)
    return {
        "sheet": page.Label,
        "size": _paper_word(w, h),
        "width": round(w, 3),
        "height": round(h, 3),
        "format": getattr(page, _FORMAT, None)
        or (Path(page.Template.Template).stem if page.Template else "none"),
        "scale": round(float(page.Scale), 6),
        "projection": next(
            (k for k, v in PROJECTIONS.items() if v == page.ProjectionType), page.ProjectionType
        ),
    }


def list_resources(session, kind=None) -> dict:
    if kind is not None and kind not in RESOURCE_KINDS:
        raise ToolError(
            "INVALID_PARAMETER", f"Unknown kind {kind!r}.", hint=f"One of: {', '.join(RESOURCE_KINDS)}."
        )
    out: dict = {}
    for item in [kind] if kind else RESOURCE_KINDS:
        if item == "paper_sizes":
            out[item] = [{"name": n, "width_mm": w, "height_mm": h} for n, (w, h) in PAPER_MM.items()]
        elif item == "table_templates":
            folder = session.config.template_dir
            found = sorted(Path(folder).rglob("*.csv")) if folder and Path(folder).is_dir() else []
            out[item] = [{"name": p.stem, "path": str(p)} for p in found]
        elif item == "sheet_formats" or kind:
            out[item] = [{"name": p.stem, "path": str(p)} for p in _template_files()]
        else:  # both kinds are the same files here; do not list them twice
            out[item] = "same files as sheet_formats"
    return out


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------


def export_pages(doc, page, targets: list[Path]) -> None:
    """Write the active sheet to each target; other sheets become ``name-<sheet>`` files."""
    doc.recompute()
    every = [page, *(p for p in pages(doc) if p is not page)]
    jobs = [
        (p.Name, target if p is page else target.with_name(f"{target.stem}-{_safe(p.Label)}{target.suffix}"))
        for target in targets
        for p in every
    ]
    if gui() is not None:
        style(doc)
        for page_name, path in jobs:
            sheet = doc.getObject(page_name)
            sheet.ViewObject.doubleClicked()  # FreeCAD's PDF export crashes unless the sheet's tab is open
            write_page(sheet, str(path))
        return
    from ..offscreen import export_pages as export

    export(doc, jobs)


def _safe(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text) or "sheet"


def export_dxf(session, doc, target: Path) -> None:
    """A drawing sheet, the flat pattern of a sheet-metal part, or the active sketch or flat face."""
    if session.doc_type(doc) == DRAWING:
        import TechDraw

        doc.recompute()
        TechDraw.writeDXFPage(active_page(doc), str(target))
        return
    from .flat_export import write_flat_dxf

    write_flat_dxf(session, doc, target)
