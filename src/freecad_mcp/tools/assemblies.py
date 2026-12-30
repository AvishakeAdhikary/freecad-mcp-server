"""Assemblies: components, mates, exploded views."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, counted, entity, tool

assemblies = Operations(SESSION, "assemblies")
mates = Operations(SESSION, "mates")
exploded = Operations(SESSION, "exploded")


@tool()
def insert_component(
    file_path: str,
    position: list[float] | None = None,
    configuration: str | None = None,
    fixed: bool | None = None,
    transform: list[float] | None = None,
    unit: str | None = None,
):
    """Insert a part or sub-assembly file into the active assembly.

    Args:
        position: ``[x, y, z]`` for the centre of its bounding box. Default: its origin on the
            assembly's origin.
        fixed: Fix it in place, or let mates move it. Default: only the first one is fixed.
        transform: 12 or 13 numbers instead of ``position``: rotation matrix by rows, translation in
            mm, scale 1.
    """
    data = assemblies.insert_component(
        SESSION, file_path, position=position, configuration=configuration, fixed=fixed, transform=transform,
        unit=unit, converter=CONVERTER,
    )  # fmt: skip
    return f"Inserted '{data['component']}' ({'fixed' if data['fixed'] else 'free'}).", data


@tool()
def add_mate(
    mate_type: str,
    entity_a: dict[str, Any],
    entity_b: dict[str, Any],
    alignment: str = "closest",
    flip: bool = False,
    value: float | None = None,
    entities: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
    unit: str | None = None,
):
    """Mate two components.

    An entity is ``{"component": "Shaft_1", "kind": "face", "index": 3}`` (numbers from
    ``analyze_assembly``), or selector fields instead of the index, in the component's own
    coordinates: ``{"component": "Shaft_1", "type": "cylindrical", "radius": 5}``.

    Args:
        mate_type: ``coincident``, ``concentric``, ``perpendicular``, ``parallel``, ``tangent``,
            ``distance``, ``angle``, ``lock``, ``symmetric``, ``width``, ``gear``, ``cam``, ``slot``,
            ``hinge``, ``rack_pinion``, ``screw``, ``universal_joint``, ``profile_center``,
            ``linear_coupler``.
        alignment: ``closest``, ``aligned`` or ``anti_aligned``.
        flip: Put a distance or angle on the other side.
        value: Distance, or angle in degrees.
        entities: More after A and B. hinge: a concentric pair, a coincident pair, optionally an angle
            pair. width: two slot faces, then two tab faces (or one cylinder). cam: the cam face first.
        options: symmetric: plane. width: distance_from_end, percent_from_end or free. gear and
            linear_coupler: ratio_numerator, ratio_denominator, reverse. hinge: angle, min_angle,
            max_angle. rack_pinion: pitch_diameter, reverse. screw: revolution_value, reverse.
            profile_center: offset, lock_rotation.

    Returns the mate and where both components ended up.
    """
    data = mates.add_mate(
        SESSION, mate_type, entity(entity_a, unit), entity(entity_b, unit), alignment=alignment, flip=flip,
        value=value, entities=[entity(e, unit) for e in entities or ()] or None, options=options, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"Added {data['mate_type']} mate '{data['mate']}'.", data


@tool(read_only=True)
def analyze_assembly(
    analysis_type: str = "components", component: str | None = None, options: dict[str, Any] | None = None
):
    """Read the active assembly, check it, or move its mechanism.

    Args:
        analysis_type: ``components`` (placement, fixed, configuration), ``components_flat`` (all levels),
            ``mates``, ``mate_diagnostics`` (errors, redundant mates, free motions), ``faces`` or
            ``edges`` (of ``component``, numbered for ``add_mate``), ``interference`` (overlapping
            volumes) or ``motion`` (drive a mate and watch the others).
        component: Instance name, e.g. ``Shaft_1``.
        options: motion: mate (name), start, end, steps, direction, check_interference, keep (leave
            the parts at the end position).
    """
    data = assemblies.analyze_assembly(
        SESSION, analysis_type, component=component, options=options, converter=CONVERTER
    )
    return f"{analysis_type}: {counted(data) or 'done'}.", data


@tool()
def exploded_view(
    action: str,
    name: str | None = None,
    configuration: str | None = None,
    components: list[str] | None = None,
    direction: Any = None,
    distance: float | None = None,
    angle: float = 0.0,
    reverse: bool = False,
    step: str | None = None,
    parameters: dict[str, Any] | None = None,
    unit: str | None = None,
):
    """Exploded views of the active assembly.

    Args:
        action: ``create``, ``list``, ``inspect``, ``add_step`` (``components``, ``direction`` and
            ``distance`` or ``angle``), ``modify_step`` / ``delete_step`` (``step``), ``delete``, ``show``
            or ``collapse``.
        direction: ``x``, ``-z``, ``top`` ... or a component's face or edge as in ``add_mate``.
        parameters: modify_step: distance, angle, reverse_direction, reverse_rotation.
    """
    if isinstance(direction, dict):
        direction = entity(direction, unit)
    data = exploded.exploded_view(
        SESSION, action, name=name, configuration=configuration, components=components, direction=direction,
        distance=distance, angle=angle, reverse=reverse, step=step, parameters=parameters, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"exploded_view {data['action']}: {data.get('view') or len(data.get('views', []))}.", data


@tool()
def save_body_as_part(body_index: int, file_path: str):
    """Write one body of a multibody part to its own part file, in the same position.

    Args:
        body_index: From ``analyze_model(analysis_type='bodies')``.
    """
    data = assemblies.save_body_as_part(SESSION, body_index, file_path)
    return f"Saved body {body_index} to {data['path']}.", data
