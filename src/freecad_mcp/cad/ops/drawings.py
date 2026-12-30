"""Drawing views: standard, section and flat-pattern views, and reading a drawing back.

A view links to the saved model file, so a drawing follows its model. Without a
``position`` a view goes where drafting practice puts it: aligned with the front view on
the side the sheet's projection angle asks for, pictorial views in a free corner.
"""

from __future__ import annotations

import math

from ...util.result import ToolError, one_of
from .. import components, selection
from ..drawing_style import settle, style
from ..session import ASSEMBLY, DRAWING, PART, app, is_type, require_gui, vector
from ..view_frame import ViewFrame
from . import documents, sheets

#: view type -> (direction towards the viewer, direction that points right on paper)
_STANDARD = {
    "front": ((0, -1, 0), (1, 0, 0)),
    "back": ((0, 1, 0), (-1, 0, 0)),
    "left": ((-1, 0, 0), (0, -1, 0)),
    "right": ((1, 0, 0), (0, 1, 0)),
    "top": ((0, 0, 1), (1, 0, 0)),
    "bottom": ((0, 0, -1), (1, 0, 0)),
}
#: pictorial views as (turn about vertical, tilt) in degrees from the front view.
_PICTORIAL = {"isometric": (45.0, 35.264389682755), "dimetric": (20.7048, 19.4712), "trimetric": (32.0, 24.0)}
VIEW_TYPES = (*_STANDARD, *_PICTORIAL, "current", "flat_pattern", "section")
DISPLAY_MODES = {
    "wireframe": "hidden edges drawn",
    "hlv": "hidden lines dashed",
    "hlr": "hidden lines removed",
    "shaded": "hlr",
    "shaded_edges": "hlr",
}
_KIND = "McpViewType"
_GAP = 25.0  # mm of paper between neighbouring views, room for dimensions


def model_views(page) -> list:
    return [v for v in sheets.views_on(page) if is_type(v, "TechDraw::DrawViewPart")]


def view_kind(view) -> str:
    return getattr(view, _KIND, "") or ("section" if is_type(view, "TechDraw::DrawViewSection") else "view")


def find_view(doc, name: str | None):
    """A model view by name, or the first one of the active sheet."""
    page = sheets.active_page(doc)
    if name:
        for candidate in (p for p in sheets.pages(doc)):
            for view in model_views(candidate):
                if name in (view.Label, view.Name):
                    return view
        raise ToolError(
            "NO_VIEW",
            f"There is no drawing view '{name}'.",
            details={"views": [v.Label for p in sheets.pages(doc) for v in model_views(p)][:50]},
        )
    views = model_views(page)
    if not views:
        raise ToolError(
            "NO_VIEW",
            f"The sheet '{page.Label}' has no model view.",
            hint="Add one with create_drawing_view first.",
        )
    return views[0]


# ---------------------------------------------------------------------------
# the model
# ---------------------------------------------------------------------------


def model_document(session, doc, model_path=None):
    """The document a view shows, opened in the background when it is not open."""
    if model_path:
        found = documents.find_document(str(model_path))
        if found is None:
            found = documents.load_hidden(session, documents._existing(model_path))
        if found is doc:
            raise ToolError(
                "INVALID_PARAMETER", "A drawing cannot show itself.", hint="Pass the part or assembly file."
            )
        if not documents.path_of(found):
            raise ToolError(
                "MODEL_NOT_FOUND", f"'{found.Label}' has never been saved.", hint="Save it first."
            )
        return found
    for candidate in documents.user_documents():
        if (
            candidate is not doc
            and session.doc_type(candidate) in (PART, ASSEMBLY)
            and documents.path_of(candidate)
        ):
            return candidate
    raise ToolError(
        "MODEL_NOT_FOUND",
        "No model_path was given and no saved part or assembly is open.",
        hint="Save the model, then pass its path or leave it open. A drawing view refers to a file.",
    )


def _sources(session, model) -> list:
    if session.doc_type(model) == ASSEMBLY:
        assembly = components.root(model)
        if assembly is not None and components.children(assembly):
            return [assembly]
    else:
        found = selection.results(model)
        if found:
            return found
    raise ToolError("NOTHING_TO_SHOW", f"'{model.Label}' has no geometry to draw.")


def source_document(view):
    """The model document a view shows, or ``None``."""
    base = view.BaseView if is_type(view, "TechDraw::DrawViewSection") else view
    for source in [*(base.XSource or []), *(base.Source or [])]:
        copy_of = getattr(source, "McpModel", "")
        if copy_of:
            return documents.find_document(copy_of) or source.Document
        return components.linked(source).Document
    return None


def shown_configuration(view) -> str:
    """The part configuration a view was made of; empty for the one saved in the file."""
    base = view.BaseView if is_type(view, "TechDraw::DrawViewSection") else view
    copies = [s for s in [*(base.XSource or []), *(base.Source or [])] if is_type(s, "Part::Feature")]
    return next((s.McpVariant for s in copies if getattr(s, "McpVariant", "")), "")


def source_shape(view):
    import Part

    base = view.BaseView if is_type(view, "TechDraw::DrawViewSection") else view
    shapes = [Part.getShape(s) for s in [*(base.XSource or []), *(base.Source or [])]]
    return shapes[0] if len(shapes) == 1 else Part.makeCompound(shapes)


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------


def add_view(
    session,
    view_type: str,
    *,
    position=None,
    scale=None,
    model_path=None,
    display_mode=None,
    configuration=None,
    hide_bend_lines: bool = False,
    flip: bool = False,
    section_line=None,
    section_edge_point=None,
    label: str = "A",
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc(DRAWING)
    kind = one_of(view_type, "view_type", VIEW_TYPES)
    mode = one_of(display_mode, "display_mode", DISPLAY_MODES) if display_mode else None
    if scale is not None and float(scale) <= 0:
        raise ToolError("INVALID_PARAMETER", "scale must be positive.", hint="0.5 is 1:2.")
    place = None
    if position is not None:
        if len(position) < 2:
            raise ToolError("INVALID_PARAMETER", "position needs an x and a y.")
        place = converter.points_to_mm(position[:2], unit)
    page = sheets.active_page(doc)
    documents.stage(doc)
    detail: dict = {}
    if kind == "section":
        view, detail = _section(
            doc, page, section_line, section_edge_point, flip, label, scale, converter, unit
        )
    else:
        model = model_document(session, doc, model_path)
        if kind == "flat_pattern":
            sources, towards, right, detail = _flat_sources(session, model, flip)
        else:
            sources = _sources(session, model)
            towards, right = _directions(kind)
        if configuration:
            from .parameters import configured_copies

            sources = configured_copies(session, doc, model, sources, configuration)
            detail["configuration"] = configuration
        view = _new_view(doc, page, "TechDraw::DrawViewPart", kind, kind.capitalize())
        view.XSource = sources
        view.Direction, view.XDirection = towards, right
        detail["model"] = model.FileName
    if scale is not None:
        if len(model_views(page)) == 1 and page.Scale == 1.0:
            page.Scale = float(scale)  # the first view sets the sheet's scale, shown in the title block
        else:
            view.ScaleType, view.Scale = "Custom", float(scale)
    applied = _display(view, kind, mode)
    doc.recompute()
    settle()
    if not view.isValid() or not view.getVisibleEdges():
        raise ToolError(
            "SECTION_FAILED" if kind == "section" else "VIEW_CREATION_FAILED",
            f"The {kind} view shows nothing.",
            hint="The cut must pass through material."
            if kind == "section"
            else "Check that the model has a solid.",
        )
    if kind == "flat_pattern" and not hide_bend_lines:
        detail["bend_lines"] = _draw_bend_lines(session, view)
    if place is None:
        place = _auto_position(page, view, kind)
    view.X, view.Y = place
    sheets.fill_title_block(doc, page)
    doc.recompute()
    style(doc)
    frame = ViewFrame(view)
    out = {
        "view": view.Label,
        "view_type": kind,
        "sheet": page.Label,
        "position": [round(converter.from_mm(v), 4) for v in place],
        "scale": round(frame.scale, 6),
        "display_mode": applied,
        "area": [round(converter.from_mm(v), 3) for v in frame.sheet_box()],
        **detail,
    }
    notes = []
    if mode in ("shaded", "shaded_edges"):
        notes.append(
            "TechDraw draws lines only, so the view uses hidden lines removed; get_view gives shaded images."
        )
    if _outside(page, frame.sheet_box()):
        fit = _fitting_scale(page, frame)
        notes.append(f"The view reaches outside the sheet; scale {fit:g} would fit it.")
    if notes:
        out["note"] = " ".join(notes)
    return out


def _new_view(doc, page, type_id: str, kind: str, label: str):
    view = doc.addObject(type_id, "View")
    view.addProperty("App::PropertyString", _KIND, "MCP", "View type it was created as", 4)
    setattr(view, _KIND, kind)
    page.addView(view)
    view.ScaleType = "Page"
    names = {v.Label for v in doc.Objects if v is not view}
    wanted, number = label, 2
    while wanted in names:
        wanted, number = f"{label}{number}", number + 1
    view.Label = wanted
    return view


def _directions(kind: str):
    if kind == "current":
        camera = require_gui("A view of the current camera")
        active = camera.ActiveDocument.ActiveView if camera.ActiveDocument else None
        if active is None or not hasattr(active, "getCameraOrientation"):
            raise ToolError(
                "NO_3D_VIEW", "No 3D view is active.", hint="Activate the model, or name a standard view."
            )
        turn = active.getCameraOrientation()
        return turn.multVec(vector((0, 0, 1))), turn.multVec(vector((1, 0, 0)))
    if kind in _STANDARD:
        towards, right = _STANDARD[kind]
        return vector(towards), vector(right)
    turn, tilt = (math.radians(a) for a in _PICTORIAL[kind])
    towards = (math.sin(turn) * math.cos(tilt), -math.cos(turn) * math.cos(tilt), math.sin(tilt))
    return vector(towards), vector((math.cos(turn), math.sin(turn), 0))


def _display(view, kind: str, mode: str | None) -> str:
    if mode is None:
        mode = "hlv" if kind in _STANDARD else "hlr"
    if mode in ("shaded", "shaded_edges"):
        mode = "hlr"
    view.HardHidden = mode in ("hlv", "wireframe")
    view.SmoothHidden = view.SeamVisible = view.SeamHidden = mode == "wireframe"
    view.SmoothVisible = kind != "flat_pattern"
    return mode


# -- section ----------------------------------------------------------------


def _section(doc, page, line, edge_point, flip: bool, label: str, scale, converter, unit):
    bases = [v for v in model_views(page) if not is_type(v, "TechDraw::DrawViewSection")]
    if not bases:
        raise ToolError(
            "NO_VIEW", "The sheet has no model view to cut.", hint="Add a front or top view first."
        )
    if line:
        if len(line) < 4:
            raise ToolError("INVALID_PARAMETER", "section_line needs [x1, y1, x2, y2].")
        a, b = converter.points_to_mm(line[:2], unit), converter.points_to_mm(line[2:4], unit)
        base = _view_at(bases, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        frame = ViewFrame(base)
        start, end = frame.from_sheet(*a), frame.from_sheet(*b)
        cut = "along the given line"
    elif edge_point:
        if len(edge_point) < 2:
            raise ToolError("INVALID_PARAMETER", "section_edge_point needs an x and a y.")
        x, y = converter.points_to_mm(edge_point[:2], unit)
        base = _view_at(bases, x, y)
        frame = ViewFrame(base)
        edge = nearest_edge(frame, x, y, kinds=("line",))
        start, end = edge.start, edge.end
        cut = "along the picked edge"
    else:
        raise ToolError("MISSING_PARAMETER", "A section needs section_line or section_edge_point.")
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        raise ToolError("INVALID_PARAMETER", "The section line has no length.")
    # Looking to the left of the line's direction: upwards for a line drawn left to right.
    side = -1.0 if flip else 1.0
    look = (frame.x_axis * (-dy / length) + frame.y_axis * (dx / length)) * side
    # The view is centred on this point, so take the one on the cut nearest the part's middle.
    along = -(start[0] * dx + start[1] * dy) / length**2
    origin = frame.to_model(start[0] + along * dx, start[1] + along * dy)
    if not source_shape(base).slice(look, origin.dot(look)):
        raise ToolError(
            "SECTION_FAILED",
            f"The cut misses the material shown in '{base.Label}'.",
            hint=f"'{base.Label}' covers {[round(v, 1) for v in frame.sheet_box()]} mm on the sheet (x1, y1, x2, y2).",
        )
    view = _new_view(doc, page, "TechDraw::DrawViewSection", "section", f"Section_{label}")
    view.BaseView = base
    view.XSource, view.Source = base.XSource, base.Source
    view.SectionSymbol = str(label)
    view.Caption = f"SECTION {label}-{label}"
    view.SectionOrigin = origin
    view.SectionNormal = look * -1
    view.Direction = look * -1
    view.XDirection = (frame.x_axis * (dx / length) + frame.y_axis * (dy / length)) * side
    if scale is None and base.ScaleType == "Custom":
        view.ScaleType, view.Scale = "Custom", base.Scale
    detail = {
        "label": label,
        "section_label": f"SECTION {label}-{label}",
        "cut": cut,
        "base_view": base.Label,
    }
    detail["looking"] = [round(v, 4) + 0.0 for v in look]
    return view, detail


def _view_at(views: list, x: float, y: float):
    """The view whose drawn area holds the sheet point, else the closest one."""

    def distance(view):
        x0, y0, x1, y1 = ViewFrame(view).sheet_box()
        return math.hypot(max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1))

    return min(views, key=distance)


def nearest_edge(frame: ViewFrame, x: float, y: float, kinds: tuple[str, ...], reach: float = 5.0):
    """The projected edge closest to a sheet point, within ``reach`` mm of paper."""
    px, py = frame.from_sheet(x, y)
    found = [
        (e.distance(px, py) * frame.scale, not e.visible, e.index, e)
        for e in frame.edges()
        if e.kind in kinds
    ]
    if found:
        best = min(found, key=lambda f: f[:3])
        if best[0] <= reach:
            return best[3]
    raise ToolError(
        "EDGE_NOT_FOUND",
        f"No {' or '.join(kinds)} edge within {reach:g} mm of [{x:g}, {y:g}] on the sheet.",
        hint="analyze_drawing(include_geometry=true) lists the projected edges of every view.",
        details={"nearest_mm": round(min(found, key=lambda f: f[:3])[0], 3)} if found else None,
    )


# -- flat pattern -----------------------------------------------------------


def _flat_sources(session, model, flip: bool):
    from . import sheetmetal

    flat = sheetmetal.find_flat_pattern(model)
    detail = {}
    if flat is None:
        flat = _make_flat(session, model)
        detail["flat_pattern"] = f"added to {model.Label}"
    body, subs = flat.baseObject
    face = body.Shape.getElement(subs[0])
    normal = selection.normal_at(face, selection.interior_point(face))
    placement = _sketch_frame(normal)
    towards = placement.Rotation.multVec(vector((0, 0, 1)))
    right = placement.Rotation.multVec(vector((1, 0, 0)))
    if flip:
        towards, right = towards * -1, right * -1
    return [flat], towards, right, detail


def _sketch_frame(normal):
    from .sketches import frame_for

    return frame_for(normal)


def _make_flat(session, model):
    """Add the missing flat pattern to the part, and save the part if it had no other changes."""
    from . import sheetmetal

    drawing = app().ActiveDocument
    clean = not documents.is_dirty(model)
    session.activate(model)
    try:
        sheetmetal.sheet_metal_feature(session, "flat_pattern")
        sheetmetal.sheet_metal_feature(session, "fold")
    except ToolError as exc:
        raise ToolError(
            "VIEW_CREATION_FAILED",
            f"'{model.Label}' has no flat pattern: {exc.message}",
            hint="A flat_pattern view needs a sheet-metal part (sheet_metal ops).",
        ) from None
    finally:
        if clean:
            model.save()
            documents._mark_saved(model)
        session.activate(drawing)
    return sheetmetal.find_flat_pattern(model)


def _draw_bend_lines(session, view) -> int:
    from . import sheetmetal

    lines = sheetmetal.bend_lines(view.XSource[0])
    for start, end, up in lines:
        view.makeCosmeticLine3D(start, end, 2 if up else 4, 0.25, (0.0, 0.0, 0.0, 0.0))
    return len(lines)


# -- placement --------------------------------------------------------------


def _extent(view) -> tuple[float, float]:
    x0, y0, x1, y1 = ViewFrame(view).sheet_box()
    return x1 - x0, y1 - y0


def _outside(page, box) -> bool:
    w, h = sheets.page_size(page)
    return box[0] < -0.01 or box[1] < -0.01 or box[2] > w + 0.01 or box[3] > h + 0.01


def _fitting_scale(page, frame: ViewFrame) -> float:
    """The largest customary scale at which the view fits half the sheet."""
    w, h = sheets.page_size(page)
    x0, y0, x1, y1 = frame.box()
    limit = min(0.5 * w / max(x1 - x0, 1e-6), 0.5 * h / max(y1 - y0, 1e-6))
    steps = [m * 10**e for e in range(3, -5, -1) for m in (5.0, 2.0, 1.0)]
    return next((s for s in steps if s <= limit), limit)


def _auto_position(page, view, kind: str) -> tuple[float, float]:
    w, h = sheets.page_size(page)
    others = [v for v in model_views(page) if v is not view]
    from .tables import boxes_on

    boxes = [ViewFrame(v).sheet_box() for v in others] + boxes_on(page)
    width, height = _extent(view)
    base = next((v for v in others if view_kind(v) == "front"), None)
    if is_type(view, "TechDraw::DrawViewSection"):
        base = view.BaseView
    first = page.ProjectionType == "First angle"
    if base is not None:
        x0, y0, x1, y1 = ViewFrame(base).sheet_box()
        cx, cy = base.X.Value, base.Y.Value
        below = (cx, y0 - _GAP - height / 2)
        above = (cx, y1 + _GAP + height / 2)
        left = (x0 - _GAP - width / 2, cy)
        right = (x1 + _GAP + width / 2, cy)
        order = {
            "top": (below, above) if first else (above, below),
            "bottom": (above, below) if first else (below, above),
            "right": (left, right) if first else (right, left),
            "left": (right, left) if first else (left, right),
            "back": (right, left),
            "section": (right, below, above, left),
        }.get(kind, ())
        for spot in order:
            if _free(spot, width, height, boxes, w, h):
                return spot
    corners = {
        "front": [(0.4, 0.62), (0.34, 0.7), (0.5, 0.55)],
        "flat_pattern": [(0.4, 0.55), (0.5, 0.6)],
    }.get(kind, [(0.8, 0.78), (0.8, 0.5), (0.25, 0.3), (0.2, 0.75), (0.5, 0.3), (0.5, 0.75)])
    spots = [(fx * w, fy * h) for fx, fy in corners]
    spots += [(fx / 20 * w, fy / 20 * h) for fy in range(17, 3, -1) for fx in range(3, 18)]
    for spot in spots:
        if _free(spot, width, height, boxes, w, h):
            return spot
    return spots[0]


def _free(spot, width: float, height: float, boxes: list, w: float, h: float) -> bool:
    x0, y0, x1, y1 = spot[0] - width / 2, spot[1] - height / 2, spot[0] + width / 2, spot[1] + height / 2
    if x0 < 25 or y0 < 18 or x1 > w - 12 or y1 > h - 12:
        return False
    if x1 > w - 190 and y0 < 45:  # the title block
        return False
    return all(x1 + 18 < b[0] or b[2] + 18 < x0 or y1 + 18 < b[1] or b[3] + 18 < y0 for b in boxes)


# ---------------------------------------------------------------------------
# reading a drawing
# ---------------------------------------------------------------------------


def analyze_drawing(session, include_geometry: bool = False, converter=None) -> dict:
    doc = session.require_doc(DRAWING)
    precision = session.config.precision
    views, total, count = [], 0, 0
    for page in sheets.pages(doc):
        info = sheets.describe_sheet(page)
        everything = sheets.views_on(page)
        loose = [
            {"name": v.Label, "type": _annotation_kind(v), **_text_of(v)}
            for v in everything
            if not is_type(v, "TechDraw::DrawViewPart", "TechDraw::DrawViewDimension")
        ]
        views.append(
            {"index": len(views), "name": page.Label, "is_sheet": True, **info, "annotations": loose}
        )
        by_view: dict[str, list] = {}
        for item in everything:
            if is_type(item, "TechDraw::DrawViewDimension") and item.References2D:
                by_view.setdefault(item.References2D[0][0].Name, []).append(
                    _dimension(item, precision, converter)
                )
        for view in model_views(page):
            frame = ViewFrame(view)
            model = source_document(view)
            entry = {
                "index": len(views),
                "name": view.Label,
                "is_sheet": False,
                "sheet": page.Label,
                "type": view_kind(view),
                "model": model.Label if model is not None else None,
                "scale": round(frame.scale, precision),
                "position": [round(converter.from_mm(v), precision) for v in (view.X.Value, view.Y.Value)],
                "area": [round(converter.from_mm(v), 3) for v in frame.sheet_box()],
                "dimensions": by_view.get(view.Name, []),
            }
            total += len(entry["dimensions"])
            count += 1
            if include_geometry:
                entry["geometry"] = _geometry(frame, precision)
            views.append(entry)
    return {
        "document": doc.Label,
        "view_count": count,
        "dimension_count": total,
        "unit": converter.default.value,
        "views": views,
    }


def _annotation_kind(view) -> str:
    return {
        "TechDraw::DrawViewAnnotation": "note",
        "TechDraw::DrawViewSpreadsheet": "table",
        "TechDraw::DrawViewBalloon": "balloon",
        "TechDraw::DrawViewImage": "image",
    }.get(view.TypeId, view.TypeId.removeprefix("TechDraw::DrawView").lower())


def _text_of(view) -> dict:
    text = getattr(view, "Text", None)
    if isinstance(text, (list, tuple)):
        text = "\n".join(text)
    if is_type(view, "TechDraw::DrawViewSpreadsheet"):
        from .tables import read_table

        return {"table_type": getattr(view, "McpTable", "") or "general", "cells": read_table(view)}
    return {"text": text} if text else {}


def _dimension(item, precision: int, converter) -> dict:
    angular = item.Type in ("Angle", "Angle3Pt")
    value = item.getRawValue()
    out = {
        "name": item.Label,
        "type": item.Type,
        "value": round(value if angular else converter.from_mm(value), precision),
        "unit": "deg" if angular else converter.default.value,
    }
    if item.Arbitrary:
        out["text"] = item.FormatSpec
    source = getattr(item, "McpSource", "")
    if source:
        out["model_dimension"] = source
    return out


def _geometry(frame: ViewFrame, precision: int) -> dict:
    lines, circles, curves = [], [], []
    for edge in frame.edges():
        extra = {} if edge.visible else {"hidden": True}
        if edge.kind == "line":
            (x1, y1), (x2, y2) = ((round(a, 4) + 0.0, round(b, 4) + 0.0) for a, b in (edge.start, edge.end))
            lines.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, **extra})
        elif edge.radius is not None:
            centre = [round(v, 4) + 0.0 for v in edge.centre]
            entry = {"center": centre, "radius": round(edge.radius, 4), **extra}
            if edge.kind == "arc":
                entry["ends"] = [[round(v, 4) + 0.0 for v in p] for p in (edge.start, edge.end)]
            circles.append(entry)
        else:
            curves.append({"points": [[round(v, 4) + 0.0 for v in p] for p in edge.points(12)], **extra})
    return {
        "lines": lines,
        "circles": circles,
        "curves": curves,
        "units": "model mm, centred on the view, y up",
    }
