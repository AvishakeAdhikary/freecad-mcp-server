"""The tool surface is pinned: names and arguments that agents rely on do not change by accident.

``SHARED`` lists the modelling tools that work the same way as in solidworks-mcp-server, as
(required arguments, optional arguments), so plans, prompts and habits carry over between the two
servers. New *optional* arguments are fine; renaming, removing or newly requiring one is not.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import pytest

SHARED: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "activate_document": (("title",), ()),
    "add_edge_feature": (
        ("feature_type", "size"),
        (
            "edge_indices",
            "edge_points",
            "face_indices",
            "chamfer_type",
            "angle",
            "distance2",
            "flip",
            "propagate",
            "unit",
        ),
    ),
    "add_mate": (("mate_type", "entity_a", "entity_b"), ("alignment", "flip", "value", "unit")),
    "add_reference_geometry": (
        ("geometry_type",),
        (
            "base_plane",
            "offset",
            "entity1",
            "entity1_type",
            "entity2",
            "entity2_type",
            "point",
            "hide",
            "unit",
        ),
    ),
    "add_sketch_constraint": (("constraint_type", "points"), ("entity_types", "unit")),
    "add_sketch_dimension": (("point", "value"), ("label_offset", "is_angle", "unit")),
    "add_sketch_entities": (("entities",), ("unit",)),
    "analyze_assembly": ((), ("analysis_type", "component")),
    "analyze_drawing": ((), ("include_geometry",)),
    "analyze_model": ((), ("analysis_type", "name", "near", "limit", "axis", "unit")),
    "annotate_drawing": (
        ("action",),
        (
            "all_views",
            "include_unmarked",
            "eliminate_duplicates",
            "include_slots",
            "extended_lines",
            "point",
            "value",
            "label_offset",
            "text",
            "unit",
        ),
    ),
    "close_document": ((), ("save", "close_all")),
    "compare_documents": (
        ("document_a", "document_b"),
        ("volume_tolerance_percent", "area_tolerance_percent"),
    ),
    "connect_freecad": ((), ("launch",)),
    "create_drawing_view": (
        ("view_type",),
        (
            "position",
            "scale",
            "model_path",
            "display_mode",
            "configuration",
            "hide_bend_lines",
            "flip",
            "section_line",
            "section_edge_point",
            "label",
            "unit",
        ),
    ),
    "create_hole": (("face_index", "position", "diameter"), ("depth", "through_all", "unit")),
    "create_pattern": (
        ("pattern_type", "features_list"),
        (
            "count",
            "spacing",
            "direction",
            "flip",
            "count2",
            "spacing2",
            "axis",
            "angle",
            "equal_spacing",
            "plane",
            "geometry_pattern",
            "unit",
        ),
    ),
    "create_rib": (
        ("thickness",),
        ("two_sided", "reverse_thickness", "reverse_material", "normal_to_sketch", "draft_angle", "unit"),
    ),
    "create_shell": (("thickness",), ("face_indices", "outward", "unit")),
    "create_sketch": ((), ("plane", "face_index", "face_point", "unit")),
    "edit_feature": (("action",), ("feature", "new_name")),
    "edit_sketch": (("sketch_name",), ()),
    "execute_python": (("code",), ()),
    "exit_sketch": ((), ()),
    "export_document": (("formats", "output_path"), ()),
    "extrude_feature": (
        (),
        (
            "feature_type",
            "depth",
            "angle",
            "axis",
            "path_sketch",
            "profiles",
            "reverse",
            "through_all",
            "mid_plane",
            "up_to_face_index",
            "draft_angle",
            "draft_outward",
            "thickness",
            "merge_result",
            "unit",
        ),
    ),
    "get_selection": ((), ()),
    "get_freecad_info": ((), ()),
    "insert_component": (("file_path",), ("position", "configuration", "fixed", "transform", "unit")),
    "list_documents": ((), ()),
    "modify_dimension": (("name", "value"), ("is_angle", "unit")),
    "new_document": ((), ("doc_type", "template_path", "sheet_width", "sheet_height")),
    "open_document": (("file_path",), ("read_only", "as_assembly", "configuration")),
    "rebuild_document": ((), ("force",)),
    "run_macro": (("file_path",), ("procedure", "arguments")),
    "save_body_as_part": (("body_index", "file_path"), ()),
    "save_document": ((), ("file_path",)),
    "set_configuration": (("name",), ()),
    "set_material": (("material",), ("library", "configuration")),
    "set_units": (("unit",), ()),
    "sheet_metal_feature": (
        ("feature_type",),
        (
            "thickness",
            "bend_radius",
            "k_factor",
            "reverse_thickness",
            "symmetric_thickness",
            "edge_index",
            "edge_point",
            "flange_length",
            "angle",
            "bend_position",
            "use_default_radius",
            "flip",
            "fixed_face_index",
            "fixed_point",
            "clear_profile",
            "unit",
        ),
    ),
}

#: Same names as in the SolidWorks server, except the two browse tools.
PLANS_AND_MORE = {
    "execute_cad_plan",
    "inspect_cad_plan",
    "describe_cad_ops",
    "run_batch",
    "exploded_view",
    "appearance",
    "scene",
    "decal",
    "render",
    "add_addin",
    "remove_addin",
    "manage_memory",
    "get_skill",
    "browse_hole_standards",
    "browse_fasteners",
    "browse_weldment_profiles",
    "list_drawing_resources",
}
#: What FreeCAD adds.
FREECAD_ONLY = {
    "get_view",
    "parameters",
    "fem_analysis",
    "cam_job",
    "review_comments",
    "browse_parts_library",
    "history",
}
#: The listing goes into the agent's context in every session.
MAX_LISTING_CHARS = 60_000


@pytest.fixture(scope="module")
def tools():
    from freecad_mcp.server import mcp

    return {tool.name: tool for tool in asyncio.run(mcp.list_tools())}


def test_the_surface_is_exactly_the_documented_one(tools):
    assert set(tools) == set(SHARED) | PLANS_AND_MORE | FREECAD_ONLY
    assert len(tools) == 65


@pytest.mark.parametrize("name", sorted(SHARED))
def test_shared_arguments_survive_and_none_became_required(tools, name):
    required, optional = SHARED[name]
    schema = tools[name].input_schema
    params = set(schema.get("properties", {}))
    now_required = set(schema.get("required", []))
    assert set(required) | set(optional) <= params, f"{name} lost {set(required) | set(optional) - params}"
    assert now_required == set(required), f"{name} now requires {sorted(now_required)}"


def test_no_tool_is_registered_twice():
    from freecad_mcp.server import mcp

    names = [tool.name for tool in asyncio.run(mcp.list_tools())]
    assert len(names) == len(set(names))


def test_every_tool_documents_itself(tools):
    for name, tool in tools.items():
        assert tool.description, name
        assert len(tool.description) > 40, name


def test_the_listing_stays_small(tools):
    size = sum(
        len(json.dumps({"n": t.name, "d": t.description, "s": t.input_schema}, separators=(",", ":")))
        for t in tools.values()
    )
    assert size < MAX_LISTING_CHARS, f"the tool listing grew to {size} characters"


def _module_level_imports(path: Path) -> set[str]:
    names = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return names


PACKAGE = Path(__file__).resolve().parents[1] / "src" / "freecad_mcp"
FREECAD_MODULES = {"FreeCAD", "FreeCADGui", "Part", "Sketcher", "PartDesign", "TechDraw", "Mesh", "PySide"}


def test_nothing_imports_freecad_at_module_level():
    """The server checks plans and starts without FreeCAD; it runs in its own Python."""
    offenders = [
        str(path.relative_to(PACKAGE))
        for path in PACKAGE.rglob("*.py")
        if "addon" not in path.parts and _module_level_imports(path) & FREECAD_MODULES
    ]
    assert not offenders


def test_code_that_runs_inside_freecad_needs_no_installed_packages():
    """FreeCAD's Python has neither mcp nor pydantic nor yaml."""
    offenders = []
    for folder in ("cad", "bridge", "util"):
        for path in (PACKAGE / folder).rglob("*.py"):
            if _module_level_imports(path) & {"mcp", "pydantic", "yaml", "anyio"}:
                offenders.append(str(path.relative_to(PACKAGE)))
    assert not offenders
