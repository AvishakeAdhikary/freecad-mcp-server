"""Drawings."""

from __future__ import annotations

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, tool

drawings = Operations(SESSION, "drawings")
annotations = Operations(SESSION, "annotations")


@tool()
def create_drawing_view(
    view_type: str,
    position: list[float] | None = None,
    scale: float | None = None,
    model_path: str | None = None,
    display_mode: str | None = None,
    configuration: str | None = None,
    hide_bend_lines: bool = False,
    flip: bool = False,
    section_line: list[float] | None = None,
    section_edge_point: list[float] | None = None,
    label: str = "A",
    unit: str | None = None,
):
    """Place a view on the active drawing. The model must be saved first.

    Args:
        view_type: ``front``, ``back``, ``left``, ``right``, ``top``, ``bottom``, ``isometric``,
            ``trimetric``, ``dimetric``, ``flat_pattern`` (unfolded sheet metal) or ``section``.
        position: ``[x, y]`` of its centre on the sheet, from the lower left corner.
        scale: Default: the sheet's scale.
        model_path: Default: the last saved open model.
        display_mode: ``wireframe``, ``hlv`` (hidden lines dashed) or ``hlr`` (hidden lines removed).
        flip: Mirror a flat pattern, or look at the section from the other side.
        section_line: ``[x1, y1, x2, y2]`` on the sheet, across an existing view.
        section_edge_point: ``[x, y]`` on an edge of a view to cut along, instead.
        label: Section letter.
    """
    data = drawings.add_view(
        SESSION, view_type, position=position, scale=scale, model_path=model_path, display_mode=display_mode,
        configuration=configuration, hide_bend_lines=hide_bend_lines, flip=flip, section_line=section_line,
        section_edge_point=section_edge_point, label=label, unit=unit, converter=CONVERTER,
    )  # fmt: skip
    return f"Added {data['view_type']} view '{data['view']}'.", data


@tool()
def annotate_drawing(
    action: str,
    all_views: bool = True,
    include_unmarked: bool = False,
    eliminate_duplicates: bool = True,
    include_slots: bool = True,
    extended_lines: bool = True,
    point: list[float] | None = None,
    value: float | None = None,
    label_offset: list[float] | None = None,
    text: str | None = None,
    unit: str | None = None,
):
    """Annotate the active drawing. Tolerances, weld symbols, balloons and tables: plan ops.

    Args:
        action: ``model_dimensions`` (the model's own sizes, placed automatically; start here),
            ``center_marks`` (every hole), ``hole_callout`` (hole nearest ``point``), ``dimension``
            (edge nearest ``point``) or ``note`` (``text`` at ``point``).
        all_views: model_dimensions: use every view, not only the first.
        include_unmarked: model_dimensions: also minor sizes.
        eliminate_duplicates: model_dimensions: each size once.
        include_slots: center_marks: slots too.
        extended_lines: center_marks: full centre lines, not small crosses.
        point: ``[x, y]`` on the sheet.
        value: dimension: show this value instead of the measured one.
        label_offset: ``[dx, dy]`` of the text.
    """
    data = annotations.annotate(
        SESSION, action, all_views=all_views, include_unmarked=include_unmarked,
        eliminate_duplicates=eliminate_duplicates, include_slots=include_slots, extended_lines=extended_lines,
        point=point, value=value, label_offset=label_offset, text=text, unit=unit, converter=CONVERTER,
    )  # fmt: skip
    placed = data.get("inserted", data.get("center_marks"))
    return f"{data['action']}" + (f": {placed} placed." if placed is not None else " done."), data


@tool(read_only=True)
def analyze_drawing(include_geometry: bool = False):
    """Read the active drawing: sheets, views, dimensions and annotations. ``get_view`` shows it.

    Args:
        include_geometry: Also each view's projected edges, in model units about its centre.
    """
    data = drawings.analyze_drawing(SESSION, include_geometry, CONVERTER)
    return f"{data['view_count']} view(s), {data['dimension_count']} dimension(s).", data
