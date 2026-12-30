"""What names and sizes the plan ops accept: holes, sheets, profiles, fasteners."""

from __future__ import annotations

from ..bridge.client import Operations
from ..runtime import SESSION, tool
from ..util.result import ToolError

hole_catalog = Operations(SESSION, "hole_catalog")
sheets = Operations(SESSION, "sheets")
weldments = Operations(SESSION, "weldments")
fasteners = Operations(SESSION, "fasteners")
library = Operations(SESSION, "library")


def _in_order(tool_name: str, **levels) -> None:
    """Each level of a catalog needs the one before it."""
    given = list(levels.items())
    for (earlier, before), (name, value) in zip(given, given[1:], strict=False):
        if value is not None and before is None:
            raise ToolError(
                "INVALID_PARAMETER",
                f"{name} needs {earlier}.",
                hint=f"Call {tool_name}() for the first level.",
            )


@tool(read_only=True)
def browse_hole_standards(
    hole_type: str | None = None,
    standard: str | None = None,
    fastener_type: str | None = None,
    limit: int = 300,
):
    """Standards, fasteners and sizes for the ``hole_wizard`` and ``advanced_hole`` plan ops.

    Args:
        hole_type: counterbore, countersink, hole, tap, pipe_tap, or a ``*_slot``.
        standard: e.g. ``ISO``: adds its fasteners.
        fastener_type: Needs ``standard``: adds its sizes and a plan snippet.
        limit: Most sizes to list.
    """
    data = hole_catalog.browse(SESSION, hole_type, standard, fastener_type, limit=limit)
    if "sizes" in data:
        return f"{len(data['sizes'])} size(s) for {data['standard']} {data['fastener_type']}.", data
    if "fastener_types" in data:
        return f"Fastener types for {data['standard']}.", data
    return "Hole types and standards.", data


@tool(read_only=True)
def list_drawing_resources(kind: str | None = None):
    """Names for the ``sheet`` and ``table`` plan ops.

    Args:
        kind: ``sheet_formats``, ``drawing_templates``, ``table_templates`` or ``paper_sizes``. Default all.
    """
    data = sheets.list_resources(SESSION, kind)
    return f"Drawing resources: {', '.join(data)}.", data


@tool(read_only=True)
def browse_weldment_profiles(standard: str | None = None, profile_type: str | None = None):
    """Steel profiles for the ``structural_member`` plan op, one level at a time.

    Args:
        standard: Adds its profile types.
        profile_type: Needs ``standard``: adds its sizes.
    """
    _in_order("browse_weldment_profiles", standard=standard, profile_type=profile_type)
    data = weldments.profiles(SESSION, standard, profile_type)
    if "sizes" in data:
        return f"{len(data['sizes'])} size(s) of {standard} / {profile_type}.", data
    if "profile_types" in data:
        return f"{len(data['profile_types'])} profile type(s) in {standard}.", data
    return f"{len(data.get('standards', []))} standard(s).", data


@tool(read_only=True)
def browse_fasteners(
    standard: str | None = None, category: str | None = None, part: str | None = None, size: str | None = None
):
    """Screws, nuts, washers and pins for the ``fastener`` plan op, one level at a time. Never model
    a standard fastener by hand. Needs the ``fasteners`` add-on.

    Args:
        standard: e.g. ``ISO``: adds its categories.
        category: e.g. ``Hex head``: adds its parts.
        part: e.g. ``ISO 4017``: adds its sizes.
        size: e.g. ``M8``: adds its lengths and a plan snippet.
    """
    _in_order("browse_fasteners", standard=standard, category=category, part=part, size=size)
    data = fasteners.browse(SESSION, standard, category, part, size)
    for key in ("lengths", "sizes", "parts", "categories", "standards"):
        if key in data:
            return f"{len(data[key] or ())} {key}.", data
    return "Fastener found.", data


@tool(read_only=True)
def browse_parts_library(folder: str | None = None, query: str | None = None, limit: int = 50):
    """Ready-made part files for the ``component`` plan op: the user's library folder
    (``FREECAD_MCP_PARTS_LIBRARY``) and FreeCAD's parts library add-on. Screws and nuts: ``browse_fasteners``.

    Args:
        folder: Look inside it, e.g. ``Mechanical Parts/Bearings``. Default the first level.
        query: Words the part's path must contain, at any depth.
    """
    data = library.browse(SESSION, folder, query, limit=limit)
    return f"{data['part_count']} part(s), {len(data.get('folders', ()))} folder(s).", data
