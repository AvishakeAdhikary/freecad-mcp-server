"""One error shape for failures reported from inside FreeCAD."""

from __future__ import annotations


def error_dict(exc: BaseException) -> dict:
    out: dict = {
        "code": str(getattr(exc, "code", None) or "STEP_FAILED"),
        "message": getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}",
    }
    for key in ("hint", "details"):
        value = getattr(exc, key, None)
        if value:
            out[key] = value
    return out
