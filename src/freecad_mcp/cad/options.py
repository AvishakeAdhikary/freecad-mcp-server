"""Typed ``options`` objects for tools whose settings vary by type."""

from __future__ import annotations

from ..util.result import ToolError


def parse_options(options: dict | None, allowed: dict[str, str], what: str, converter, unit) -> dict:
    """Check ``options`` against ``allowed`` (name -> kind); lengths become millimetres.

    An unknown key is an error, so a typo never produces a feature with defaults.
    """
    options = options or {}
    if not isinstance(options, dict):
        raise ToolError("INVALID_PARAMETER", "options must be an object.")
    unknown = sorted(set(options) - set(allowed))
    if unknown:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Unknown option(s) for {what}: {', '.join(unknown)}.",
            hint=f"Allowed: {', '.join(sorted(allowed)) or 'none'}.",
        )
    out: dict = {}
    for key, value in options.items():
        if value is None:
            continue
        try:
            out[key] = _convert(value, allowed[key], converter, unit)
        except (TypeError, ValueError) as exc:
            raise ToolError("INVALID_PARAMETER", f"options.{key}={value!r}: {exc}.") from None
    return out


def _convert(value, kind: str, converter, unit):
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError("expected true or false")
        return value
    if kind == "int":
        if isinstance(value, bool) or int(value) != value:
            raise ValueError("expected a whole number")
        return int(value)
    if kind == "length":
        return converter.to_mm(float(value), unit)
    if kind in ("angle", "number"):
        return float(value)
    return str(value)
