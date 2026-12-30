"""The pure selector matcher: geometry dicts in, stable numbers out.

Works on the same dicts ``analyze_model`` reports (:mod:`freecad_mcp.cad.selection`),
so it is plain Python, unit-tested without FreeCAD, and runs inside FreeCAD without
third-party packages. The plan language builds the selectors in
:mod:`freecad_mcp.dsl.selectors`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..util.plan_errors import DslError

AXES: dict[str, tuple[float, float, float]] = {
    "+X": (1.0, 0.0, 0.0),
    "-X": (-1.0, 0.0, 0.0),
    "+Y": (0.0, 1.0, 0.0),
    "-Y": (0.0, -1.0, 0.0),
    "+Z": (0.0, 0.0, 1.0),
    "-Z": (0.0, 0.0, -1.0),
}
DIRECTION_WORDS = {
    "top": "+Z",
    "bottom": "-Z",
    "front": "-Y",
    "back": "+Y",
    "right": "+X",
    "left": "-X",
}
SIZE_WORDS = {"largest", "smallest"}
FACE_TYPES = {"planar", "cylindrical"}
EDGE_TYPES = {"straight", "circular"}
BODY_TYPES = {"solid", "sheet"}

#: Selector kinds. ``faces``/``edges`` resolve over solid bodies (the stable index
#: space every existing tool uses); the others were added for surfaces, weldments
#: and curves and resolve in their own spaces (see :mod:`freecad_mcp.cad.resolve`).
FACE_KINDS = frozenset({"faces", "any_faces"})
EDGE_KINDS = frozenset({"edges", "any_edges", "segments"})
KINDS = FACE_KINDS | EDGE_KINDS | {"bodies"}
NOUNS = {
    "faces": "face",
    "any_faces": "face",
    "edges": "edge",
    "any_edges": "edge",
    "segments": "sketch segment",
    "bodies": "body",
}

#: Parallelism tolerance (1 - cos of the allowed angle, about 11 degrees).
AXIS_TOLERANCE = 0.02
#: Positions closer than this (millimetres) are "the same level".
POSITION_TOLERANCE = 1e-3
#: Relative tolerance for radius and size ties.
RELATIVE_TOLERANCE = 1e-3
MAX_LISTED_CANDIDATES = 6


@dataclass(frozen=True)
class Selector:
    """A validated, unit-resolved selector (lengths in millimetres)."""

    kind: str  # "faces" or "edges"
    of: str | None = None
    pick: str | None = None  # an AXES key, "largest" or "smallest"
    type: str | None = None
    axis: tuple[float, float, float] | None = None
    near: tuple[float, float, float] | None = None
    radius: float | None = None
    index: int | None = None
    count: str | int = "one"

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    @property
    def ambiguity_code(self) -> str:
        if self.kind in FACE_KINDS:
            return "FACE_SELECTION_AMBIGUOUS"
        if self.kind == "bodies":
            return "BODY_SELECTION_AMBIGUOUS"
        return "EDGE_SELECTION_AMBIGUOUS"

    @property
    def noun(self) -> str:
        return NOUNS.get(self.kind, self.kind.rstrip("s"))


# ---------------------------------------------------------------------------
# Pure matching
# ---------------------------------------------------------------------------


def _dot(a, b) -> float:
    return sum(a[i] * b[i] for i in range(3))


def _unit(vector) -> list[float] | None:
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector] if length else None


def _position(geometry: dict) -> list[float] | None:
    return geometry.get("point") or geometry.get("mid") or geometry.get("start")


def _edge_points(geometry: dict) -> list[list[float]]:
    points = [geometry[key] for key in ("start", "end", "mid") if geometry.get(key)]
    circle = geometry.get("circle")
    if circle and circle.get("center"):
        points.append(circle["center"])
    return points


def _radius_of(geometry: dict) -> float | None:
    if geometry.get("radius") is not None:
        return geometry["radius"]
    circle = geometry.get("circle")
    return circle.get("radius") if circle else None


def matches_axis(geometry: dict, kind: str, axis, tolerance: float) -> bool:
    """Whether a face normal or an edge direction is parallel to ``axis`` (either sense)."""
    if kind == "faces":
        direction = geometry.get("normal")
    elif (geometry.get("circle") or {}).get("axis"):
        direction = geometry["circle"]["axis"]
    else:
        start, end = geometry.get("start"), geometry.get("end")
        direction = (
            [end[k] - start[k] for k in range(3)] if start and end and not geometry.get("circle") else None
        )
    unit, wanted = _unit(direction) if direction else None, _unit(axis)
    return unit is not None and wanted is not None and abs(_dot(unit, wanted)) >= 1.0 - tolerance


def _type_ok(selector: Selector, geometry: dict) -> bool:
    if selector.type == "planar":
        return bool(geometry.get("planar"))
    if selector.type == "cylindrical":
        return bool(geometry.get("cylindrical"))
    if selector.type == "circular":
        return bool(geometry.get("circle"))
    if selector.type == "straight":
        return not geometry.get("circle") and bool(geometry.get("start") and geometry.get("end"))
    if selector.type in BODY_TYPES:
        return geometry.get("body_type") == selector.type
    return True


def _axis_ok(selector: Selector, geometry: dict) -> bool:
    if selector.axis is None:
        return True
    if selector.kind in FACE_KINDS:
        normal = geometry.get("normal")
        if not normal:
            return False
        unit = _unit(normal)
        return unit is not None and _dot(unit, selector.axis) >= 1.0 - AXIS_TOLERANCE  # signed
    return matches_axis(geometry, "edges", list(selector.axis), AXIS_TOLERANCE)  # either sense


def _radius_ok(selector: Selector, geometry: dict) -> bool:
    if selector.radius is None:
        return True
    radius = _radius_of(geometry)
    if radius is None:
        return False
    return abs(radius - selector.radius) <= max(1e-6, RELATIVE_TOLERANCE * selector.radius)


def _extreme_along(selector: Selector, candidates: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """Faces facing ``pick`` at the outermost level, or edges lying entirely on that level."""
    axis = AXES[selector.pick]
    if selector.kind == "bodies":
        scored = [(i, g, _dot(g["point"], axis)) for i, g in candidates if g.get("point")]
        if not scored:
            return []
        level = max(score for *_, score in scored)
        return [(i, g) for i, g, score in scored if level - score <= POSITION_TOLERANCE]
    if selector.kind in FACE_KINDS:
        facing = [
            (i, g)
            for i, g in candidates
            if g.get("normal") and (u := _unit(g["normal"])) and _dot(u, axis) >= 1.0 - AXIS_TOLERANCE
        ]
        scored = [(i, g, _dot(_position(g), axis)) for i, g in facing if _position(g)]
        if not scored:
            return []
        level = max(score for *_, score in scored)
        return [(i, g) for i, g, score in scored if level - score <= POSITION_TOLERANCE]

    scored = []
    for i, g in candidates:
        points = _edge_points(g)
        if points:
            projections = [_dot(p, axis) for p in points]
            scored.append((i, g, min(projections), max(projections)))
    if not scored:
        return []
    level = max(high for *_, high in scored)
    return [(i, g) for i, g, low, _high in scored if level - low <= POSITION_TOLERANCE]


def _by_size(selector: Selector, candidates: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    if selector.kind == "bodies":
        sized = [(i, g, g.get("volume", g.get("area"))) for i, g in candidates]
        sized = [(i, g, s) for i, g, s in sized if s is not None]
    else:
        key = "area" if selector.kind in FACE_KINDS else "length"
        sized = [(i, g, g[key]) for i, g in candidates if g.get(key) is not None]
    if not sized:
        return []
    target = max(s for *_, s in sized) if selector.pick == "largest" else min(s for *_, s in sized)
    tolerance = max(1e-9, abs(target) * RELATIVE_TOLERANCE)
    return [(i, g) for i, g, s in sized if abs(s - target) <= tolerance]


def _nearest(selector: Selector, candidates: list[tuple[int, dict]], measure) -> list[tuple[int, dict]]:
    """The closest candidate, by the distance to the shape itself; its centre breaks a tie.

    Without ``measure`` (no live shapes) only the centre counts.
    """

    def distance(index, geometry) -> tuple[float, float]:
        point = _position(geometry)
        centre = math.inf if point is None else math.dist(point, selector.near)
        return (round(measure(index), 4) if measure else 0.0), centre

    scored = [(i, g, distance(i, g)) for i, g in candidates]
    finite = [d for *_, d in scored if measure or math.isfinite(d[1])]
    if not finite:
        return []
    best = min(finite)
    return [(i, g) for i, g, d in scored if d[0] == best[0] and d[1] - best[1] <= POSITION_TOLERANCE]


def _summary(index: int, geometry: dict) -> dict:
    item: dict = {"i": index}
    for key in ("normal", "point", "mid", "area", "length", "radius"):
        if geometry.get(key) is not None:
            item[key] = geometry[key]
    if geometry.get("circle", {}).get("radius") is not None:
        item["radius"] = geometry["circle"]["radius"]
    return item


_ANALYSIS = {"any_faces": "faces", "any_edges": "edges"}


def match(
    selector: Selector, candidates: list[tuple[int, dict]], *, label: str = "", measure=None
) -> list[int]:
    """Stable indices the selector picks from ``candidates``.

    Args:
        selector: The selector.
        candidates: ``(stable_index, geometry)`` pairs. With ``of``, only the
            entities of that feature; otherwise every entity of the part.
        label: Where the selector came from, for error messages.
        measure: ``measure(index)`` is the distance from ``near`` to that entity's shape.

    Raises:
        DslError: ``SELECTOR_NO_MATCH``, or ``*_SELECTION_AMBIGUOUS`` when the
            count requirement is not met exactly.
    """
    if selector.index is not None:
        known = {i for i, _ in candidates}
        if known and selector.index not in known:
            raise DslError(
                "SELECTOR_NO_MATCH",
                f"{label}: there is no {selector.noun} with index {selector.index}.",
                hint=f"Valid indices run {min(known)}..{max(known)}; analyze_model lists them.",
            )
        return [selector.index]

    pool = [(i, g) for i, g in candidates if _type_ok(selector, g)]
    pool = [(i, g) for i, g in pool if _axis_ok(selector, g) and _radius_ok(selector, g)]
    if selector.pick in AXES:
        pool = _extreme_along(selector, pool)
    elif selector.pick in SIZE_WORDS:
        pool = _by_size(selector, pool)
    if selector.near is not None:
        pool = _nearest(selector, pool, measure)

    noun = selector.noun
    if not pool:
        raise DslError(
            "SELECTOR_NO_MATCH",
            f"{label}: no {noun} matches {selector.to_dict()}.",
            hint="Check the selector against analyze_model(analysis_type="
            f"'{_ANALYSIS.get(selector.kind, selector.kind)}'), "
            "or loosen it (drop type/radius, or use count: all).",
            details={"candidates_considered": len(candidates)},
        )

    wanted = selector.count
    if wanted == "all" or (wanted == "one" and len(pool) == 1) or wanted == len(pool):
        return sorted(i for i, _ in pool)

    expected = 1 if wanted == "one" else wanted
    raise DslError(
        selector.ambiguity_code if len(pool) > expected else "SELECTOR_NO_MATCH",
        f"{label}: the selector matches {len(pool)} {selector.kind}, expected {expected}.",
        hint="Add near: [x, y, z], a type or radius, or use count: all (or the exact number). "
        "An explicit index: also works.",
        details={"candidates": [_summary(i, g) for i, g in pool[:MAX_LISTED_CANDIDATES]]},
    )
