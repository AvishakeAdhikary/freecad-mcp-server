"""Script FreeCAD runs when the server launches it (``freecad startup.py``).

It loads this package from ``FREECAD_MCP_PACKAGE`` by file location, so the server's
own site-packages never leak into FreeCAD's Python.
"""

import importlib.util
import os
import sys


def _load_package():
    folder = os.environ.get("FREECAD_MCP_PACKAGE") or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )
    if "freecad_mcp" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "freecad_mcp", os.path.join(folder, "__init__.py"), submodule_search_locations=[folder]
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["freecad_mcp"] = module
        spec.loader.exec_module(module)
    return importlib.import_module("freecad_mcp.cad.host")


import importlib  # noqa: E402

_load_package().start(owner_pid=int(os.environ.get("FREECAD_MCP_OWNER", "0")) or None)
