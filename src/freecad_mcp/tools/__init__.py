"""The MCP tools, one module per area. Importing this package registers all of them.

Several SolidWorks-style commands share one tool on purpose: every tool's description is
read by the model in every session, so a new tool must do something no other one can.
"""

from . import (
    analysis,
    assemblies,
    catalogs,
    connection,
    documents,
    drawings,
    features,
    guidance,
    plans,
    rendering,
    scripting,
    sketching,
    studies,
)

__all__ = [
    "analysis",
    "assemblies",
    "catalogs",
    "connection",
    "documents",
    "drawings",
    "features",
    "guidance",
    "plans",
    "rendering",
    "scripting",
    "sketching",
    "studies",
]
