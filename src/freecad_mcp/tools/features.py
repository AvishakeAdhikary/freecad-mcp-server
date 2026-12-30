"""Solid features, reference geometry, patterns, sheet metal, dimensions."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, tool

features = Operations(SESSION, "features")
sheetmetal = Operations(SESSION, "sheetmetal")


@tool()
def extrude_feature(
    feature_type: str = "boss",
    depth: float | None = None,
    angle: float = 360.0,
    axis: list[float] | None = None,
    path_sketch: str | None = None,
    profiles: list[str] | None = None,
    reverse: bool = False,
    through_all: bool = False,
    mid_plane: bool = False,
    up_to_face_index: int | None = None,
    draft_angle: float = 0.0,
    draft_outward: bool = False,
    thickness: float | None = None,
    merge_result: bool = True,
    unit: str | None = None,
):
    """Turn the open (or last) sketch into a solid feature.

    Args:
        feature_type: ``boss``, ``cut``, ``revolve``, ``sweep``, ``loft`` or ``thin`` (a wall along an
            open or closed profile).
        depth: For boss, cut and thin, unless ``through_all`` or ``up_to_face_index``.
        angle: Revolve angle.
        axis: Revolve: the axis in the sketch, ``[x1, y1, x2, y2]``. Default: its construction line.
        path_sketch: Sweep: the path sketch. Draw the profile sketch last.
        profiles: Loft: two or more sketch names in order.
        reverse: Go the other way. A cut that finds no material tries that by itself.
        mid_plane: Half of ``depth`` to each side of the sketch.
        up_to_face_index: Stop at this face.
        draft_angle: Taper, inward unless ``draft_outward``.
        thickness: Wall thickness for ``thin``.
        merge_result: False starts a new body.
    """
    data = features.extrude_feature(
        SESSION, feature_type, depth, angle=angle, axis=axis, path_sketch=path_sketch, profiles=profiles,
        reverse=reverse, through_all=through_all, mid_plane=mid_plane, up_to_face_index=up_to_face_index,
        draft_angle=draft_angle, draft_outward=draft_outward, thickness=thickness, merge_result=merge_result,
        unit=unit, converter=CONVERTER,
    )  # fmt: skip
    return f"Created {data['feature']} ({data['feature_type']}).", data


@tool()
def add_edge_feature(
    feature_type: str,
    size: float,
    edge_indices: list[int] | None = None,
    edge_points: list[list[float]] | None = None,
    face_indices: list[int] | None = None,
    chamfer_type: str = "distance_angle",
    angle: float = 45.0,
    distance2: float | None = None,
    flip: bool = False,
    propagate: bool = True,
    unit: str | None = None,
):
    """Fillet or chamfer edges.

    Args:
        feature_type: ``fillet`` or ``chamfer``.
        size: Fillet radius, or the chamfer's distance on the first face.
        edge_indices: Edge numbers from ``analyze_model(analysis_type='edges')`` (preferred).
        edge_points: ``[[x, y, z], ...]``, a point on each edge.
        face_indices: Every edge of these faces.
        chamfer_type: ``distance_angle``, ``distance_distance`` or ``equal_distance``.
        angle: For ``distance_angle``.
        distance2: For ``distance_distance``.
        flip: Swap the two faces' distances.
        propagate: Continue along tangent edges.
    """
    data = features.add_edge_feature(
        SESSION, feature_type, size, edge_indices=edge_indices, edge_points=edge_points, face_indices=face_indices,
        chamfer_type=chamfer_type, angle=angle, distance2=distance2, flip=flip, propagate=propagate, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"Created {data['feature']} on {data['selected']}.", data


@tool()
def create_rib(
    thickness: float,
    two_sided: bool = True,
    reverse_thickness: bool = False,
    reverse_material: bool = False,
    normal_to_sketch: bool = False,
    draft_angle: float = 0.0,
    unit: str | None = None,
):
    """Create a rib from the open sketch: one open profile, extended to the walls it meets.

    Args:
        two_sided: Half the thickness to each side of the sketch.
        reverse_thickness: With ``two_sided=false``, the other side.
        reverse_material: Fill the other way. A way without walls is retried by itself.
        normal_to_sketch: Extrude across the sketch plane instead of along it.
    """
    data = features.create_rib(
        SESSION, thickness, two_sided=two_sided, reverse_thickness=reverse_thickness,
        reverse_material=reverse_material, normal_to_sketch=normal_to_sketch, draft_angle=draft_angle, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"Created rib {data['feature']}.", data


@tool()
def create_shell(
    thickness: float, face_indices: list[int] | None = None, outward: bool = False, unit: str | None = None
):
    """Hollow the body to an even wall.

    Args:
        face_indices: Faces to open. Omit for a closed hollow body.
        outward: Put the wall outside.
    """
    data = features.create_shell(
        SESSION, thickness, face_indices=face_indices, outward=outward, unit=unit, converter=CONVERTER
    )
    return f"Created {data['feature']} ({data['faces_removed']} face(s) removed).", data


@tool()
def create_hole(
    face_index: int,
    position: list[float],
    diameter: float,
    depth: float | None = None,
    through_all: bool = False,
    unit: str | None = None,
):
    """Drill a plain hole into a face. Threaded, countersunk or counterbored holes: the
    ``hole_wizard`` plan op.

    Args:
        position: ``[x, y, z]`` of its centre in the model, on the face.
        depth: Needed unless ``through_all``.
    """
    data = features.create_hole(
        SESSION,
        face_index,
        position,
        diameter,
        depth=depth,
        through_all=through_all,
        unit=unit,
        converter=CONVERTER,
    )
    return f"Created {data['feature']}.", data


@tool()
def add_reference_geometry(
    geometry_type: str,
    base_plane: str | None = None,
    offset: float = 0.0,
    entity1: str | None = None,
    entity1_type: str = "PLANE",
    entity2: str | None = None,
    entity2_type: str = "PLANE",
    point: list[float] | None = None,
    hide: bool = True,
    unit: str | None = None,
    reference_type: str | None = None,
    references: list[Any] | None = None,
    constraints: list[str] | None = None,
    distance: float | None = None,
    angle: float | None = None,
    percent: float | None = None,
    count: int | None = None,
    flip: bool | None = None,
    axis_flip: list[bool] | None = None,
    rotation: list[float] | None = None,
):
    """Create a reference plane, axis, point or coordinate system.

    Short forms: an offset plane (``base_plane``, signed ``offset``), an axis where two planes
    meet (``entity1``, ``entity2``), a point on a vertex (``point``). Everything else takes
    ``reference_type`` and ``references``: tree names, ``{"face": i}``, ``{"edge": i}``,
    ``{"segment": i, "sketch": name}`` or ``{"vertex": [x, y, z]}``.

    Args:
        geometry_type: ``plane``, ``axis``, ``point`` or ``coordinate_system``.
        entity1_type: ``PLANE`` or ``EDGE``.
        hide: Hide it; it can still be used by name.
        reference_type: Plane: ``offset``, ``angle``, ``parallel``, ``perpendicular``,
            ``normal_to_curve``, ``midplane``, ``three_point``, ``tangent``, ``coincident``. Axis:
            ``two_planes``, ``edge``, ``cylinder``, ``two_points``, ``point_face``. Point: ``arc_center``,
            ``face_center``, ``on_edge``, ``projection``, ``intersection``, ``coordinates``.
        references: One to three. For a coordinate system each also has ``role``: origin, x, y or z.
        constraints: Plane: another constraint per reference (parallel, perpendicular, coincident,
            distance, angle, tangent, midplane).
        distance: Plane distance, or a point's distance along its edge.
        percent: ``on_edge``: position along the edge, 0-100.
        count: ``on_edge``: this many evenly spaced points.
        flip: Plane on the other side.
        axis_flip: Coordinate system: reverse ``[x, y, z]``.
        rotation: Coordinate system at ``point``: degrees about X, Y, Z.
    """
    data = features.add_reference_geometry(
        SESSION, geometry_type, base_plane=base_plane, offset=offset, entity1=entity1, entity1_type=entity1_type,
        entity2=entity2, entity2_type=entity2_type, point=point, hide=hide, unit=unit, converter=CONVERTER,
        reference_type=reference_type, references=references, constraints=constraints, distance=distance, angle=angle,
        percent=percent, count=count, flip=bool(flip), axis_flip=axis_flip, rotation=rotation,
    )  # fmt: skip
    return f"Created {data['geometry_type']} '{data['feature']}'.", data


@tool()
def create_pattern(
    pattern_type: str,
    features_list: list[str],
    count: int = 2,
    spacing: float | None = None,
    direction: str = "X",
    flip: bool = False,
    count2: int = 1,
    spacing2: float | None = None,
    axis: str | None = None,
    angle: float = 90.0,
    equal_spacing: bool = True,
    plane: str = "right",
    geometry_pattern: bool = False,
    unit: str | None = None,
):
    """Repeat features in rows or a circle, or mirror them.

    Args:
        pattern_type: ``linear``, ``circular`` or ``mirror``.
        features_list: Tree names of the features to repeat.
        count: Instances including the original.
        direction: ``X``, ``Y`` or ``Z`` (linear).
        flip: Towards the negative axis.
        count2: Second row direction, with ``spacing2``.
        axis: Circular: a reference axis's name, or ``X``, ``Y``, ``Z``.
        angle: Circular: the total angle with ``equal_spacing``, else the step between instances.
        plane: Mirror plane: ``front``, ``top``, ``right`` or a plane's name.
        geometry_pattern: Repeat the result's shape without recomputing each feature.
    """
    data = features.create_pattern(
        SESSION, pattern_type, features=features_list, count=count, spacing=spacing, direction=direction, flip=flip,
        count2=count2, spacing2=spacing2, axis=axis, angle=angle, equal_spacing=equal_spacing, plane=plane,
        geometry_pattern=geometry_pattern, unit=unit, converter=CONVERTER,
    )  # fmt: skip
    return f"Created {data['pattern_type']} pattern {data['feature']}.", data


@tool()
def set_material(material: str, library: str = "", configuration: str = ""):
    """Give the part a material, which mass properties, FEM and pictures use.

    Args:
        material: A FreeCAD material card, e.g. ``Steel-S235JR``, ``Aluminum-6061-T6``, ``ABS-Generic``.
            A wrong name is answered with the closest ones.
        library: Only search this material library.
        configuration: Only for this configuration.
    """
    data = features.set_material(SESSION, material, library, configuration)
    return f"The material is '{data['material']}'.", data


@tool()
def modify_dimension(name: str, value: float, is_angle: bool = False, unit: str | None = None):
    """Set one named dimension and rebuild. For values that belong together, use ``parameters``.

    Args:
        name: e.g. ``Length@Base``, from ``analyze_model(analysis_type='features')``.
        value: In degrees with ``is_angle``.
    """
    data = features.modify_dimension(SESSION, name, value, is_angle=is_angle, unit=unit, converter=CONVERTER)
    return f"Set {name} to {value}.", data


@tool()
def edit_feature(
    action: str,
    feature: str | None = None,
    new_name: str | None = None,
    parameters: dict[str, Any] | None = None,
    unit: str | None = None,
):
    """Change, suppress, delete or rename a feature or mate, or move the rollback bar.

    Face and edge numbers can change afterwards.

    Args:
        action: ``inspect`` (state, error, parameters), ``modify`` (``parameters`` by the names
            ``inspect`` gives), ``suppress``, ``unsuppress``, ``delete``, ``rename`` (``new_name``),
            ``rollback_to`` (just before ``feature``) or ``rollback_end``.
        feature: Its tree name.
    """
    data = features.edit_feature(
        SESSION,
        action,
        feature=feature,
        new_name=new_name,
        parameters=parameters,
        unit=unit,
        converter=CONVERTER,
    )
    return f"{data['action']}: '{feature or 'tree'}'.", data


@tool()
def sheet_metal_feature(
    feature_type: str,
    thickness: float | None = None,
    bend_radius: float | None = None,
    k_factor: float = 0.5,
    reverse_thickness: bool = False,
    symmetric_thickness: bool = False,
    edge_index: int | None = None,
    edge_point: list[float] | None = None,
    flange_length: float | None = None,
    angle: float = 90.0,
    bend_position: str = "material_inside",
    use_default_radius: bool = False,
    flip: bool = False,
    fixed_face_index: int | None = None,
    fixed_point: list[float] | None = None,
    clear_profile: bool = True,
    edge_indices: list[int] | None = None,
    options: dict[str, Any] | None = None,
    unit: str | None = None,
):
    """Sheet-metal features. Needs the ``sheetmetal`` add-on, except ``tab_and_slot``.

    Args:
        feature_type: ``base_flange`` (from the open sketch; ``thickness``), ``edge_flange`` (an edge and
            ``flange_length``), ``edge_flange_sketch`` then ``edge_flange_finish`` (own outline, same
            edge both times), ``sketched_bend`` (bend lines in the open sketch, and the fixed face),
            ``hem``, ``miter_flange``, ``swept_flange``, ``tab_and_slot``, ``forming_tool``,
            ``flat_pattern`` (unfold), ``fold``.
        bend_radius: Default: the thickness.
        k_factor: Bend allowance.
        symmetric_thickness: Half to each side of the sketch.
        edge_index: The edge to attach to; ``edge_point`` ``[x, y, z]`` when the number is not known.
        edge_indices: The edges for hem, miter_flange, swept_flange and tab_and_slot.
        bend_position: ``material_inside``, ``material_outside``, ``bend_outside``, ``centerline``,
            ``bend_sharp`` or ``bend_tangent``.
        flip: Bend the other way.
        fixed_face_index: The face that stays put; or ``fixed_point``.
        clear_profile: ``edge_flange_sketch``: start with an empty outline.
        options: hem: type (open, closed, tear_drop, rolled), position (inside, outside), length, gap,
            angle, radius. miter_flange: sketch, gap, start_offset, end_offset. swept_flange: sketch,
            reverse, material_inside. tab_and_slot: slot_face_index, tab_length, tab_height, instances,
            slot_clearance, start_offset, end_offset, reverse. forming_tool: path, face_index, rotation.
    """
    data = sheetmetal.sheet_metal_feature(
        SESSION, feature_type, thickness=thickness, bend_radius=bend_radius, k_factor=k_factor,
        reverse_thickness=reverse_thickness, symmetric_thickness=symmetric_thickness, edge_index=edge_index,
        edge_point=edge_point, flange_length=flange_length, angle=angle, bend_position=bend_position,
        use_default_radius=use_default_radius, flip=flip, fixed_face_index=fixed_face_index, fixed_point=fixed_point,
        clear_profile=clear_profile, edge_indices=edge_indices, options=options, unit=unit, converter=CONVERTER,
    )  # fmt: skip
    return f"{data['feature_type']}: {data.get('feature') or data.get('sketch')}.", data
