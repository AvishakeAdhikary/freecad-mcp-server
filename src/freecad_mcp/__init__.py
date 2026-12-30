"""FreeCAD MCP server: CAD plans, projects and workflow skills for FreeCAD.

The same package runs in two places: the MCP server's own Python, and (only ``bridge``,
``cad`` and ``util``) FreeCAD's Python. Keep this file free of imports.
"""

__version__ = "1.0.0"

#: FreeCAD versions the server runs on, and the ones it was tested against live.
MINIMUM_FREECAD = (1, 0)
VERIFIED_FREECAD = ("26.3",)

__all__ = ["MINIMUM_FREECAD", "VERIFIED_FREECAD", "__version__"]
