"""Escape hatches: Python and macros inside FreeCAD."""

from __future__ import annotations

from typing import Any

from ..bridge.client import Operations
from ..runtime import CONVERTER, SESSION, tool

scripting = Operations(SESSION, "scripting")


@tool()
def execute_python(code: str):
    """Run Python inside FreeCAD, only for what no tool or plan op covers.

    If it raises, its changes to the document are undone. Names: ``App``, ``Gui`` (None without
    a window), ``doc``, ``Part``, ``Vector``, ``sel`` (``sel.faces(doc)``, ``sel.edges(doc)``: numbered
    as in ``analyze_model``), ``session``, ``uc``, ``math``, ``json``, ``os``. Units are mm.

    Args:
        code: Set ``result``, or print; both come back.
    """
    return "Script completed.", scripting.execute_python(SESSION, code, CONVERTER)


@tool()
def run_macro(file_path: str, procedure: str | None = None, arguments: dict[str, Any] | None = None):
    """Run a FreeCAD macro (``.FCMacro`` or ``.py``).

    Args:
        file_path: Its path, or its name in the user's macro folder.
        procedure: Then call this function of it.
        arguments: Keyword arguments for ``procedure``.
    """
    data = scripting.run_macro(SESSION, file_path, procedure, arguments, CONVERTER)
    return f"Ran {file_path}.", data
