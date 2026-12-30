"""Errors raised while reading, validating and planning a CAD plan.

Every DSL failure is a :class:`~freecad_mcp.util.result.ToolError`, so the
server's envelope reports it with a code and a hint like any other tool error.
``path`` locates the problem in the plan (``features[2].depth``).
"""

from __future__ import annotations

from ..util.plan_errors import DslError

#: Error codes this package raises.
CODES = frozenset(
    {
        "DSL_YAML_INVALID",
        "DSL_SCHEMA_INVALID",
        "DSL_VERSION_UNSUPPORTED",
        "DSL_UNDEFINED_REFERENCE",
        "DSL_CIRCULAR_DEPENDENCY",
        "DSL_DUPLICATE_ID",
        "DSL_UNSUPPORTED_OP",
        "DSL_UNIT_INVALID",
        "DSL_EXPRESSION_INVALID",
        "DSL_SELECTOR_INVALID",
        "DSL_REFERENCE_KIND",
        "DSL_GEOMETRY_INVALID",
        "PROFILE_NOT_CLOSED",
        "FACE_SELECTION_AMBIGUOUS",
        "EDGE_SELECTION_AMBIGUOUS",
        "SELECTOR_NO_MATCH",
    }
)


def join_path(*parts) -> str:
    """``features``, ``2``, ``depth`` -> ``features[2].depth``."""
    out = ""
    for part in parts:
        if part is None or part == "":
            continue
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else str(part)
    return out


__all__ = ["CODES", "DslError", "join_path"]
