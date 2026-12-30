"""Documents, files, configurations, parameters."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, counted, tool
from ..util.result import one_of

documents = Operations(SESSION, "documents")
spreadsheet = Operations(SESSION, "parameters")


@tool()
def new_document(
    doc_type: str = "part",
    template_path: str | None = None,
    sheet_width: float | None = None,
    sheet_height: float | None = None,
):
    """Create an empty part, assembly or drawing and make it active.

    Args:
        doc_type: ``part``, ``assembly`` or ``drawing``.
        template_path: A ``.FCStd`` to start from, or an SVG sheet template for a drawing.
        sheet_width: Drawing sheet width. Default A3 landscape, 420 x 297 mm.
        sheet_height: Drawing sheet height.
    """
    kind = one_of(doc_type, "doc_type", {"part", "assembly", "drawing"})
    width = CONVERTER.to_mm(sheet_width) if sheet_width else 420.0
    height = CONVERTER.to_mm(sheet_height) if sheet_height else 297.0
    data = documents.new_document(SESSION, kind, template_path, width, height)
    return f"Created {kind} '{data['document']}'.", data


@tool()
def open_document(
    file_path: str, read_only: bool = False, as_assembly: bool = False, configuration: str | None = None
):
    """Open a file and make it active: ``.FCStd``, or an import (STEP, IGES, BREP, STL, 3MF, OBJ,
    DXF, SVG and other formats FreeCAD reads).

    Args:
        file_path: Absolute path.
        read_only: FreeCAD has no such mode; nothing is written until you save.
        as_assembly: STEP only: keep the structure as an assembly with a part file per component.
        configuration: Configuration to activate.
    """
    data = documents.open_document(SESSION, file_path, read_only, as_assembly, configuration)
    return f"Opened {data['type'].lower()} '{data['document']}'.", data


@tool()
def save_document(file_path: str | None = None):
    """Save the active document as ``.FCStd``. Other formats: ``export_document``.

    Args:
        file_path: Where to save (folders are created). Omit to save in place.
    """
    data = documents.save_document(SESSION, file_path)
    return f"Saved to {data['path']}.", data


@tool()
def close_document(save: bool = False, close_all: bool = False):
    """Close the active document, or all of them.

    Args:
        save: Save first. False discards unsaved changes.
        close_all: Close every open document.
    """
    data = documents.close_document(SESSION, save, close_all)
    return ("Closed all documents." if close_all else f"Closed '{data['closed']}'."), data


@tool()
def activate_document(title: str):
    """Switch to an open document.

    Args:
        title: Its title or file name.
    """
    data = documents.activate_document(SESSION, title)
    return f"'{data['document']}' is now active.", data


@tool(read_only=True)
def list_documents():
    """List the open documents, the active one and unsaved changes."""
    data = documents.list_documents(SESSION)
    return f"{data['count']} document(s) open.", data


@tool()
def rebuild_document(force: bool = False):
    """Recompute the active document and report every feature with an error.

    Args:
        force: Recompute everything, not only what changed.
    """
    data = documents.rebuild_document(SESSION, force)
    errors = data.get("feature_errors")
    return (f"Rebuilt with {errors} feature error(s)." if errors else "Rebuilt without errors."), data


@tool()
def export_document(formats: Any, output_path: str):
    """Export the active document.

    Args:
        formats: One format or a list. Models: ``STEP``, ``IGES``, ``BREP``, ``STL``, ``3MF``,
            ``OBJ``, ``PLY``, ``AMF``, ``GLTF``, ``PNG``, ``JPG``. Drawings: ``PDF``, ``SVG``,
            ``DXF``, ``DWG``, ``PNG``. A sheet-metal part also exports its flat pattern as ``DXF``.
        output_path: The file; for several formats, the path without an extension.
    """
    data = documents.export_document(SESSION, formats, output_path)
    return f"Exported {data['exported']}/{data['requested']} format(s).", data


@tool()
def set_configuration(name: str):
    """Switch to a configuration (size variant) of the active document.

    Args:
        name: From ``analyze_model(analysis_type='configurations')``. Make one with
            ``parameters(action='add_configuration')``.
    """
    return f"Configuration '{name}' is active.", documents.set_configuration(SESSION, name)


@tool()
def parameters(
    action: str = "list",
    values: dict[str, Any] | None = None,
    links: dict[str, str] | None = None,
    names: list[str] | None = None,
    configuration: str | None = None,
    unit: str | None = None,
):
    """Read and change the model's named parameters (its spreadsheet) and what they drive.

    A plan's ``parameters`` land here and stay linked, so changing one resizes the model.

    Args:
        action: ``list``; ``set`` (``values``, e.g. ``{"width": 80, "half": "$width / 2"}``);
            ``link`` a dimension to an expression (``links``, e.g. ``{"Length@Base": "$width / 4"}``);
            ``unlink`` or ``delete`` (``names``); ``add_configuration`` (``configuration``, with the
            ``values`` that differ); ``delete_configuration``.
        unit: Unit of plain numbers.
    """
    data = spreadsheet.parameters(
        SESSION, action, values=values, links=links, names=names, configuration=configuration, unit=unit,
        converter=CONVERTER,
    )  # fmt: skip
    return f"parameters {data['action']}. {counted(data)}".strip(), data


@tool()
def history(action: str = "list", steps: int = 1):
    """Undo or redo changes to the active document, the user's included.

    Args:
        action: ``list`` (latest first), ``undo`` or ``redo``.
        steps: How many.
    """
    data = documents.history(SESSION, action, steps)
    if action == "list":
        return f"{len(data['undo'])} step(s) to undo, {len(data['redo'])} to redo.", data
    return f"{action}: {', '.join(data['steps'])}.", data
