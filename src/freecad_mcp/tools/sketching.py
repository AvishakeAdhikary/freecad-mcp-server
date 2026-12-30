"""Sketches."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, tool

sketches = Operations(SESSION, "sketches")


@tool()
def create_sketch(
    plane: str | None = None,
    face_index: int | None = None,
    face_point: list[float] | None = None,
    unit: str | None = None,
):
    """Open a sketch on a plane or a flat face. An open sketch is closed first.

    Args:
        plane: ``front`` (XZ), ``top`` (XY), ``right`` (YZ), or a plane's tree name.
        face_index: A face number from ``analyze_model(analysis_type='faces')`` (6 is ``Face6``).
        face_point: ``[x, y, z]`` on the face, when the number is not known.
    """
    data = sketches.create_sketch(SESSION, plane, face_index, face_point, unit, CONVERTER)
    return f"Sketch '{data['sketch']}' is open on {data['on']}.", data


@tool()
def edit_sketch(sketch_name: str):
    """Reopen a sketch.

    Args:
        sketch_name: Its tree name.
    """
    data = sketches.edit_sketch(SESSION, sketch_name)
    return f"Editing '{data['sketch']}'.", data


@tool()
def exit_sketch():
    """Close the open sketch. Feature tools do this themselves."""
    data = sketches.exit_sketch(SESSION)
    return (f"Closed sketch '{data['sketch']}'." if data["was_open"] else "No sketch was open."), data


@tool()
def add_sketch_entities(entities: list[dict[str, Any]], unit: str | None = None):
    """Draw in the open sketch, any number of entities in one call.

    Records by ``entity_type`` (sketch coordinates; ``"construction": true`` for helper lines):
    ``line``/``centerline`` x1 y1 x2 y2; ``rectangle`` x1 y1 x2 y2 (corners);
    ``center_rectangle`` cx cy x1 y1; ``circle`` cx cy radius; ``arc`` x1 y1 x2 y2 xm ym (through a
    point); ``arc_center`` cx cy x1 y1 x2 y2 direction (1 = counter-clockwise);
    ``ellipse`` cx cy x1 y1 (major) x2 y2 (minor); ``spline`` points [[x, y], ...];
    ``polyline`` points [[x, y], ...] closed (best for outlines);
    ``polygon`` cx cy radius sides inscribed; ``slot`` x1 y1 x2 y2 radius; ``point`` x y;
    ``fillet`` vx vy radius; ``chamfer`` vx vy distance (at a corner).

    Args:
        entities: e.g. ``[{"entity_type": "circle", "cx": 0, "cy": 0, "radius": 25}]``.
    """
    data = sketches.add_entities(SESSION, entities, unit, CONVERTER)
    summary = ", ".join(f"{count} {name}" for name, count in data["counts"].items())
    return f"Drew {summary} in '{data['sketch']}'.", data


@tool()
def add_sketch_constraint(
    constraint_type: str,
    points: list[list[float]],
    entity_types: list[str] | None = None,
    unit: str | None = None,
):
    """Constrain entities of the open sketch, each picked by a point on it.

    Args:
        constraint_type: One entity: ``horizontal``, ``vertical``, ``fix``. Two: ``coincident``,
            ``parallel``, ``perpendicular``, ``tangent``, ``equal``, ``concentric``, ``collinear``,
            ``midpoint``. Three: ``symmetric`` (two entities, then the line).
        points: ``[[x, y], ...]``, one per entity.
        entity_types: Per entity ``segment`` (default) or ``point`` for an end point.
    """
    data = sketches.add_constraint(SESSION, constraint_type, points, entity_types, unit, CONVERTER)
    return f"Applied {data['constraint']}; the sketch is {data['fully_defined']}.", data


@tool()
def add_sketch_dimension(
    point: list[float],
    value: float,
    label_offset: list[float] | None = None,
    is_angle: bool = False,
    unit: str | None = None,
):
    """Give the sketch segment nearest a point a driving size.

    Args:
        point: ``[x, y]`` on the segment: a line gets a length, a circle a diameter.
        value: The size, in degrees with ``is_angle``.
        label_offset: ``[dx, dy]`` of the dimension's text.
    """
    data = sketches.add_dimension(SESSION, point, value, label_offset, unit, is_angle, CONVERTER)
    return f"Dimension '{data['dimension']}' set; the sketch is {data['fully_defined']}.", data
