"""Semantic face and edge selectors.

A selector names geometry by meaning instead of by index::

    on: {of: base, select: top}                   # the top face of feature "base"
    up_to: {of: boss, select: "+Z"}
    edges: {of: base, select: top, count: all}    # every edge on the top face's level
    edges: {of: base, type: circular, radius: 4mm, count: all}
    on: {index: 7}                                # FreeCAD's Face7

This module validates selector mappings; the matching itself is the pure
:mod:`freecad_mcp.cad.matching`, which runs inside FreeCAD.

Direction words follow FreeCAD's standard views: ``top`` = +Z, ``bottom`` = -Z,
``front`` = -Y, ``back`` = +Y, ``right`` = +X, ``left`` = -X.

When a selector would match several entities and ``count`` asks for one, that
is an error (``FACE_SELECTION_AMBIGUOUS`` / ``EDGE_SELECTION_AMBIGUOUS``) that
lists the candidates, never a silent first pick.
"""

from __future__ import annotations

import math

from ..cad.matching import (
    AXES,
    BODY_TYPES,
    DIRECTION_WORDS,
    EDGE_KINDS,
    EDGE_TYPES,
    FACE_KINDS,
    FACE_TYPES,
    KINDS,
    SIZE_WORDS,
    Selector,
    match,
)
from .errors import DslError

#: Other CAD programs' words for the same shapes, and FreeCAD's own.
TYPE_SYNONYMS = {
    "line": "straight",
    "linear": "straight",
    "circle": "circular",
    "arc": "circular",
    "plane": "planar",
    "flat": "planar",
    "cylinder": "cylindrical",
}


def resolve_axis(word, path: str) -> tuple[float, float, float]:
    """``"top"``/``"+Y"``/``"y"``/``[0, 1, 0]`` -> a unit vector."""
    if isinstance(word, (list, tuple)):
        size = math.hypot(*word)
        if not math.isfinite(size) or size < 1e-9:
            raise DslError("DSL_SELECTOR_INVALID", f"{list(word)} has no direction.", path=path)
        return tuple(value / size for value in word)
    key = str(word).strip()
    key = DIRECTION_WORDS.get(key.lower(), key).upper()
    if key in {"X", "Y", "Z"}:
        key = "+" + key
    if key not in AXES:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"Unknown direction {word!r}.",
            hint="Use +X -X +Y -Y +Z -Z, top bottom front back left right, or a vector like [0, 0, 1].",
            path=path,
        )
    return AXES[key]


def build(kind: str, spec: dict, *, near=None, radius=None, path: str = "") -> Selector:
    """Validate a selector mapping (already schema-checked) into a :class:`Selector`.

    ``near`` and ``radius`` arrive already converted to millimetres by the normalizer.
    """
    pick = None
    raw_pick = spec.get("select")
    if raw_pick is not None:
        word = str(raw_pick).strip().lower()
        if word in SIZE_WORDS:
            pick = word
        else:
            axis = resolve_axis(raw_pick, f"{path}.select")
            pick = next(name for name, vec in AXES.items() if vec == axis)

    entity_type = spec.get("type")
    entity_type = TYPE_SYNONYMS.get(str(entity_type).lower(), entity_type)
    if kind in FACE_KINDS:
        allowed_types = FACE_TYPES
    elif kind == "bodies":
        allowed_types = BODY_TYPES
    else:
        allowed_types = EDGE_TYPES
    if entity_type is not None and entity_type not in allowed_types:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"type {entity_type!r} does not apply to {kind}.",
            hint=f"Use one of: {', '.join(sorted(allowed_types))}.",
            path=f"{path}.type",
        )

    axis_key = "normal" if kind in FACE_KINDS else "direction"
    other_key = "direction" if kind in FACE_KINDS else "normal"
    if kind == "bodies" and (spec.get("normal") is not None or spec.get("direction") is not None):
        raise DslError(
            "DSL_SELECTOR_INVALID",
            "normal/direction do not apply to bodies.",
            hint="Pick bodies with of, near, type (solid|sheet), select or index.",
            path=path,
        )
    if spec.get(other_key) is not None:
        raise DslError(
            "DSL_SELECTOR_INVALID",
            f"'{other_key}' does not apply to {kind}; use '{axis_key}'.",
            path=f"{path}.{other_key}",
        )
    axis = resolve_axis(spec[axis_key], f"{path}.{axis_key}") if spec.get(axis_key) is not None else None

    index = spec.get("index")
    if index is not None:
        # A segment index counts within its sketch, so segments keep ``of``.
        keys = ("select", "type", "normal", "direction", "near", "radius")
        others = [k for k in (keys if kind == "segments" else ("of", *keys)) if spec.get(k)]
        if others:
            raise DslError(
                "DSL_SELECTOR_INVALID",
                f"index cannot be combined with {', '.join(others)}.",
                hint="index is the stable-index fallback from analyze_model; use it alone.",
                path=path,
            )
        if index < 1:
            raise DslError(
                "DSL_SELECTOR_INVALID", "index starts at 1 (6 is FreeCAD's Face6).", path=f"{path}.index"
            )

    count = spec.get("count", "one")
    if isinstance(count, int) and not isinstance(count, bool) and count < 1:
        raise DslError("DSL_SELECTOR_INVALID", "count must be at least 1.", path=f"{path}.count")

    selector = Selector(
        kind=kind,
        of=spec.get("of"),
        pick=pick,
        type=entity_type,
        axis=axis,
        near=tuple(near) if near is not None else None,
        radius=radius,
        index=index,
        count=count,
    )
    if index is None and not any((selector.of, pick, entity_type, axis, near, radius is not None)):
        raise DslError(
            "DSL_SELECTOR_INVALID",
            "The selector names nothing to select.",
            hint="Give at least one of of, select, type, normal/direction, near, radius, or index.",
            path=path,
        )
    return selector


__all__ = [
    "DIRECTION_WORDS",
    "EDGE_KINDS",
    "FACE_KINDS",
    "KINDS",
    "Selector",
    "build",
    "match",
    "resolve_axis",
]
