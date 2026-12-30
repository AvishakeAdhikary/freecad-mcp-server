"""Reading models: numbers, selections, comparisons and pictures."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, counted, entity, selector, tool

analysis = Operations(SESSION, "analysis")
comments = Operations(SESSION, "comments")
rendering = Operations(SESSION, "rendering")


@tool(read_only=True)
def analyze_model(
    analysis_type: str = "summary",
    name: str | None = None,
    near: list[float] | None = None,
    limit: int | None = None,
    axis: list[float] | None = None,
    unit: str | None = None,
    select: dict[str, Any] | None = None,
    references: list[Any] | None = None,
    plane: dict[str, Any] | None = None,
):
    """Inspect the active part. Its face, edge and body numbers are what other tools take
    (face 6 is FreeCAD's ``Face6``).

    Args:
        analysis_type: ``summary`` (start here: bodies, volume, mass, size, material),
            ``mass_properties``, ``geometry`` (counts), ``bodies``, ``faces``, ``edges``, ``any_faces`` /
            ``any_edges`` (surface bodies too), ``features`` (tree, states, dimension names), ``sketch``
            (one sketch's geometry; ``name``), ``configurations``, ``measure`` (``references``),
            ``section`` (area at ``plane``) or ``check`` (is the solid valid and printable).
        near: ``[x, y, z]``: only the faces or edges closest to it, ``limit`` of them.
        axis: ``[x, y, z]``: only faces or edges along this direction.
        select: The plan language's selector; returns just the matches. Fields: ``of`` (a feature),
            ``select`` (top, bottom, front, back, left, right, largest, smallest), ``type`` (planar,
            cylindrical, linear, circular ...), ``normal`` or ``direction``, ``near``, ``radius``,
            ``count`` (a number or ``all``).
        references: One or two of ``{"face": 3}``, ``{"edge": 5}``, ``{"body": 1}``,
            ``{"point": [x, y, z]}`` or a feature's name: size, distance and angle.
        plane: ``{"plane": "front", "offset": 5}`` or ``{"normal": [x, y, z], "point": [x, y, z]}``.
    """
    if select:
        data = analysis.select_entities(
            SESSION, analysis_type, selector(analysis_type, select, unit), unit=unit, converter=CONVERTER
        )
        return f"{analysis_type}: {len(data['indices'])} match(es) {data['indices']}.", data
    data = analysis.analyze_model(
        SESSION, analysis_type, name=name, near=near, limit=limit, axis=axis, unit=unit, references=references,
        plane=plane, converter=CONVERTER,
    )  # fmt: skip
    return f"{analysis_type}: {counted(data) or 'done'}.", data


@tool(read_only=True)
def get_view(
    view: Any = "isometric",
    style: str = "shaded_edges",
    labels: str = "none",
    width: int = 800,
    height: int = 600,
    only: list[str] | None = None,
    hide: list[str] | None = None,
    focus: str | None = None,
    highlight: list[int] | None = None,
    section: dict[str, Any] | None = None,
    output_path: str | None = None,
    unit: str | None = None,
):
    """See the active model or drawing as a picture, also when FreeCAD has no window.

    One picture costs far less than a long ``faces`` dump: use ``labels`` to read numbers off it.

    Args:
        view: ``isometric``, ``front``, ``back``, ``left``, ``right``, ``top``, ``bottom``, ``dimetric``,
            ``trimetric``, ``standard`` (front, top, right and isometric in one), a saved camera, a
            direction ``[x, y, z]``, a list of these, or ``current`` (what the user sees now).
        style: ``shaded_edges``, ``shaded``, ``wireframe``, ``hidden_line`` or ``xray``.
        labels: Print the numbers of ``faces``, ``edges`` or ``components``.
        only: Show only these features, bodies or components.
        hide: Leave these out.
        focus: Zoom in on this feature or component.
        highlight: Face numbers to colour.
        section: Cut the model open, as ``plane`` in ``analyze_model``.
        output_path: Save to this file instead of returning the picture.
    """
    data = rendering.get_view(
        SESSION, view, style=style, labels=labels, width=width, height=height, only=only, hide=hide, focus=focus,
        highlight=highlight, section=section, output_path=output_path, unit=unit, converter=CONVERTER,
    )  # fmt: skip
    return (f"Saved {data['path']}." if "path" in data else "Picture attached."), data


@tool(read_only=True)
def get_selection():
    """What the user has selected in FreeCAD's window, by the numbers other tools take."""
    data = analysis.get_selection(SESSION)
    return f"{data['selected_count']} item(s) selected.", data


@tool(read_only=True)
def compare_documents(
    document_a: str,
    document_b: str,
    volume_tolerance_percent: float = 1.0,
    area_tolerance_percent: float = 1.0,
):
    """Compare two parts or assemblies: volume, area, size and topology.

    Args:
        document_a: The reference: a file path, or an open document's title.
        document_b: The candidate.
    """
    data = analysis.compare_documents(
        SESSION, document_a, document_b, volume_tolerance_percent=volume_tolerance_percent,
        area_tolerance_percent=area_tolerance_percent,
    )  # fmt: skip
    verdict = "PASS" if data["passed"] else "FAIL"
    same = "same" if data["topology_matches"] else "different"
    return f"{verdict}: {same} topology, volume differs by {data['volume_delta_percent']}%.", data


@tool()
def review_comments(
    action: str = "list",
    comment: str | None = None,
    text: str | None = None,
    reply: str | None = None,
    on: Any = None,
    at: list[float] | None = None,
    include_done: bool = False,
    unit: str | None = None,
):
    """Comments pinned to the model. The user right-clicks a face in FreeCAD and types what should
    change; read them here with the face each is about, do the work, then ``resolve`` with a reply.

    Args:
        action: ``list``, ``add``, ``resolve`` (turns it green for the user to check), ``reopen`` or ``delete``.
        comment: Its name, e.g. ``Comment1``.
        on: For add: a face number, a tree name, a selector such as ``{"select": "top"}``, or in an
            assembly ``{"component": "Shaft-1", "index": 3}``.
        at: For add: a point instead of a face.
        include_done: List resolved ones too.
    """
    if isinstance(on, dict):
        kind = on.get("kind", "face")
        rest = {k: v for k, v in on.items() if k != "kind"}
        on = (
            entity(on, unit)
            if "component" in on and len(on) > 1
            else on
            if "component" in on
            else selector(f"{kind}s", rest, unit)
        )
    data = comments.review_comments(
        SESSION, action, comment=comment, text=text, reply=reply, on=on, at=at, include_done=include_done, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    if action == "list":
        return f"{len(data['comments'])} comment(s).", data
    return f"{action}: {data['comment']}.", data
