"""The fixed table of operations a client may call. Nothing outside it is reachable.

``READ_ONLY`` operations run outside a transaction, so they never add an undo step.
"""

from __future__ import annotations

import importlib

#: module -> its callable operations.
OPERATIONS: dict[str, tuple[str, ...]] = {
    "addins": ("add_addin", "capabilities", "list_addins", "remove_addin"),
    "analysis": ("analyze_model", "compare_documents", "get_selection", "select_entities"),
    "assemblies": ("analyze_assembly", "insert_component", "save_body_as_part"),
    "cam": ("cam_job",),
    "comments": ("review_comments",),
    "curves": ("create_curve",),
    "documents": (
        "activate_document",
        "close_document",
        "close_named",
        "close_saved",
        "doc_state",
        "export_document",
        "history",
        "inventory",
        "list_configurations",
        "list_documents",
        "new_document",
        "open_document",
        "rebuild_document",
        "save_document",
        "set_configuration",
        "set_custom_properties",
    ),
    "annotations": ("annotate",),
    "drawings": ("add_view", "analyze_drawing"),
    "exploded": ("exploded_view",),
    "fasteners": ("browse", "prepare_fastener"),
    "features": (
        "add_edge_feature",
        "add_reference_geometry",
        "create_hole",
        "create_pattern",
        "create_rib",
        "create_shell",
        "edit_feature",
        "extrude_feature",
        "modify_dimension",
        "set_material",
    ),
    "fem": ("fem_analysis",),
    "hole_catalog": ("browse",),
    "holes": ("create_advanced_hole", "create_hole_wizard"),
    "library": ("browse",),
    "mates": ("add_mate",),
    "parameters": ("parameters",),
    "refgeom": ("create",),
    "rendering": ("appearance", "decal", "get_view", "render", "scene"),
    "scripting": ("execute_python", "run_macro"),
    "shapes": ("boolean", "draft_angle", "gear", "mesh", "primitive", "sprocket", "text"),
    "sheetmetal": ("sheet_metal_feature",),
    "sheets": ("list_resources", "setup_sheet"),
    "sketch3d": ("create_sketch3d",),
    "sketches": (
        "add_constraint",
        "add_dimension",
        "add_entities",
        "create_sketch",
        "edit_sketch",
        "exit_sketch",
    ),
    "surfaces": ("create_surface", "edit_surface", "thicken"),
    "tables": ("insert_table",),
    "weldments": (
        "create_structural_member",
        "end_cap",
        "gusset",
        "profiles",
        "trim_extend",
        "weld_bead",
    ),
}

READ_ONLY = frozenset(
    {
        "addins.add_addin",
        "addins.capabilities",
        "addins.list_addins",
        "addins.remove_addin",
        "analysis.analyze_model",
        "analysis.compare_documents",
        "analysis.get_selection",
        "analysis.select_entities",
        "assemblies.analyze_assembly",
        "assemblies.save_body_as_part",
        "documents.activate_document",
        "documents.close_document",
        "documents.close_named",
        "documents.close_saved",
        "documents.doc_state",
        "documents.export_document",
        "documents.history",
        "documents.inventory",
        "documents.list_configurations",
        "documents.list_documents",
        "documents.new_document",
        "documents.open_document",
        "documents.save_document",
        "drawings.analyze_drawing",
        "fasteners.browse",
        "fasteners.prepare_fastener",
        "hole_catalog.browse",
        "library.browse",
        "rendering.get_view",
        "sheets.list_resources",
        "weldments.profiles",
    }
)


def names() -> set[str]:
    return {f"{module}.{function}" for module, functions in OPERATIONS.items() for function in functions}


def lookup(target: str):
    """The function for ``module.function``; ``KeyError`` for anything not in the table."""
    module, _, function = target.partition(".")
    if function not in OPERATIONS.get(module, ()):
        raise KeyError(target)
    return getattr(importlib.import_module(f"{__package__}.ops.{module}"), function)
