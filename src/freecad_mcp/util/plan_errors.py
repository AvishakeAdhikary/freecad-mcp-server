"""The plan error type, kept free of third-party imports.

Selectors are matched inside FreeCAD, whose Python may not have pydantic, so the
class lives here instead of in :mod:`freecad_mcp.dsl` (which re-exports it).
"""

from __future__ import annotations

from .result import ToolError


class DslError(ToolError):
    """A plan problem, with the location it was found at."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str = "",
        path: str | None = None,
        details: dict | None = None,
    ):
        payload = dict(details or {})
        if path:
            payload["path"] = path
        super().__init__(code, message, hint, payload)
        self.path = path

    def as_problem(self) -> dict:
        """The compact form ``inspect_cad_plan`` lists."""
        problem = {"code": self.code, "message": self.message}
        if self.path:
            problem["path"] = self.path
        if self.hint:
            problem["hint"] = self.hint
        return problem
