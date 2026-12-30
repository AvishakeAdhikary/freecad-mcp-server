"""Geometry mistakes a plan's numbers alone prove, found before FreeCAD is started.

Only what cannot build is reported here. Everything that depends on the model is left to
FreeCAD: ``inspect_cad_plan(geometry=true)`` and the scan after a failed step.
"""

from __future__ import annotations

import math

from .errors import DslError, join_path
from .ir import FeatureNode, PlanIR

#: Ends closer than this are one point, as for the sketch operations (mm).
_SAME = 1e-6
#: Ends this close were probably meant to meet (mm).
_NEAR = 0.05
_CLOSED_PROFILES = ("extrude", "cut", "revolve", "base_flange")


def check(ir: PlanIR) -> list[DslError]:
    """Every provable geometry mistake of the plan."""
    problems: list[DslError] = []
    sketches = {n.id: n for n in ir.nodes if n.op == "sketch"}
    for node in sketches.values():
        problems += _entities(node)
    if problems:
        return problems  # outlines of broken entities would only repeat them
    for node in ir.nodes:
        where = join_path("features", node.position)
        profile = sketches.get(node.args.get("profile")) if node.op in _CLOSED_PROFILES else None
        # A constraint can still pull ends together, and moves what the numbers say.
        if profile is not None and not profile.args.get("constraints"):
            if not _may_be_open(node):
                problems += _twice(profile, where) or _open_ends(profile, node, where)
            if node.op == "revolve":
                problems += _axis(profile, node, where)
    return problems


def _problem(code: str, message: str, path: str, hint: str = "") -> DslError:
    return DslError(code, message, path=path, hint=hint)


# ---------------------------------------------------------------------------
# single entities
# ---------------------------------------------------------------------------


def _entities(node: FeatureNode) -> list[DslError]:
    out = []
    for index, entity in enumerate(node.args.get("entities") or ()):
        wrong = _wrong(entity)
        if wrong:
            where = join_path("features", node.position, "entities", index)
            out.append(_problem("DSL_GEOMETRY_INVALID", f"'{node.id}': {wrong}", where))
    return out


def _wrong(e) -> str:
    """Why an entity has no size, or an empty text."""
    kind = e["entity_type"]
    if "radius" in e and e["radius"] <= 0:
        return f"a {kind} needs a radius greater than 0, not {e['radius']:g}."
    if kind in ("line", "centerline", "slot") and _gap((e["x1"], e["y1"]), (e["x2"], e["y2"])) < _SAME:
        return f"the two ends of a {kind} are the same point."
    if kind == "rectangle" and (abs(e["x1"] - e["x2"]) < _SAME or abs(e["y1"] - e["y2"]) < _SAME):
        return "a rectangle needs corners that differ in x and in y."
    if kind == "center_rectangle" and (abs(e["x1"] - e["cx"]) < _SAME or abs(e["y1"] - e["cy"]) < _SAME):
        return "a center_rectangle needs a corner (x1, y1) that differs from its centre in x and in y."
    if kind == "ellipse":
        major, minor = (_gap((e[f"x{i}"], e[f"y{i}"]), (e["cx"], e["cy"])) for i in (1, 2))
        if min(major, minor) < _SAME:
            return "an ellipse needs two axis ends (x1, y1 and x2, y2) that differ from its centre."
    if kind == "polygon" and e["sides"] < 3:
        return "a polygon needs at least 3 sides."
    if kind == "arc":
        a, m, b = (e["x1"], e["y1"]), (e["xm"], e["ym"]), (e["x2"], e["y2"])
        if abs((m[0] - a[0]) * (b[1] - a[1]) - (m[1] - a[1]) * (b[0] - a[0])) < _SAME**2:
            return "the three points of an arc lie on a straight line."
    return ""


# ---------------------------------------------------------------------------
# outlines
# ---------------------------------------------------------------------------


def _may_be_open(node: FeatureNode) -> bool:
    """A wall along the outline, or a bent sheet along an open one."""
    return bool(node.args.get("thickness"))


def _gap(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _ends(e) -> list[tuple[float, float]] | None:
    """The two free ends of an entity; none for a closed one, ``None`` if it is not known here."""
    kind = e["entity_type"]
    if kind in ("line", "arc", "arc_center"):
        ends = [(e["x1"], e["y1"]), (e["x2"], e["y2"])]
        if kind == "arc_center":  # its end is projected onto the circle
            centre, radius = (e["cx"], e["cy"]), _gap(ends[0], (e["cx"], e["cy"]))
            far = _gap(ends[1], centre)
            if radius < _SAME or far < _SAME:
                return None
            ends[1] = tuple(c + (v - c) * radius / far for v, c in zip(ends[1], centre, strict=True))
        return [] if _gap(*ends) < _SAME else ends
    if kind == "spline":
        points = e["points"]
        ends = [tuple(points[:2]), tuple(points[-2:])]
        return [] if _gap(*ends) < _SAME else ends
    return []


def _twice(profile: FeatureNode, where: str) -> list[DslError]:
    seen: list[dict] = []
    for entity in profile.args["entities"]:
        if not entity.get("construction") and entity in seen:
            message = f"The outline '{profile.id}' has the same {entity['entity_type']} twice."
            return [
                _problem("DSL_GEOMETRY_INVALID", message, join_path(where, "profile"), "Remove one of them.")
            ]
        seen.append(dict(entity))
    return []


def _open_ends(profile: FeatureNode, node: FeatureNode, where: str) -> list[DslError]:
    points = []
    for entity in profile.args["entities"]:
        if entity.get("construction") or entity["entity_type"] == "centerline":
            continue
        ends = _ends(entity)
        if ends is None:
            return []
        points += ends
    loose = [
        p for i, p in enumerate(points) if not any(_gap(p, q) < _SAME for j, q in enumerate(points) if j != i)
    ]
    if not loose:
        return []
    shown = ", ".join(f"({x:g}, {y:g})" for x, y in loose[:6])
    close = min((_gap(a, b) for i, a in enumerate(loose) for b in loose[i + 1 :]), default=math.inf)
    hint = (
        f"Two of these ends are only {close:.3g} mm apart: use the same numbers for both."
        if close < _NEAR
        else "Join the ends"
        + (", or give thickness for a thin wall along the outline." if node.op == "extrude" else ".")
    )
    return [
        _problem(
            "PROFILE_NOT_CLOSED",
            f"The outline '{profile.id}' is not closed: loose ends at {shown} mm.",
            join_path(where, "profile"),
            hint,
        )
    ]


def _axis(profile: FeatureNode, node: FeatureNode, where: str) -> list[DslError]:
    """The outline of a revolve must stay on one side of its axis."""
    axis = node.args.get("axis") or ()
    if len(axis) != 4:
        return []
    x, y = axis[2] - axis[0], axis[3] - axis[1]
    length = math.hypot(x, y)
    if length < _SAME:
        return [
            _problem(
                "DSL_GEOMETRY_INVALID",
                "The two ends of the axis are the same point.",
                join_path(where, "axis"),
            )
        ]
    sides = [
        ((px - axis[0]) * y - (py - axis[1]) * x) / length
        for entity in profile.args["entities"]
        if not entity.get("construction") and entity["entity_type"] != "centerline"
        for px, py in _surely_on(entity)
    ]
    if sides and min(sides) < -1e-3 and max(sides) > 1e-3:
        return [
            _problem(
                "DSL_GEOMETRY_INVALID",
                f"The axis runs through the outline '{profile.id}': it reaches {max(sides):g} mm to one side and "
                f"{-min(sides):g} mm to the other.",
                join_path(where, "axis"),
                "Draw only the half on one side; it may touch the axis.",
            )
        ]
    return []


def _surely_on(e) -> list[tuple[float, float]]:
    """Points the entity certainly passes through."""
    kind = e["entity_type"]
    if kind in ("line", "slot"):
        return [(e["x1"], e["y1"]), (e["x2"], e["y2"])]
    if kind == "arc":
        return [(e["x1"], e["y1"]), (e["xm"], e["ym"]), (e["x2"], e["y2"])]
    if kind == "rectangle":
        return [(x, y) for x in (e["x1"], e["x2"]) for y in (e["y1"], e["y2"])]
    if kind == "center_rectangle":
        dx, dy = e["x1"] - e["cx"], e["y1"] - e["cy"]
        return [(e["cx"] + sx * dx, e["cy"] + sy * dy) for sx in (1, -1) for sy in (1, -1)]
    if kind == "circle":
        return [
            (e["cx"] + dx * e["radius"], e["cy"] + dy * e["radius"])
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
        ]
    if kind == "spline":
        points = e["points"]
        return list(zip(points[::2], points[1::2], strict=True))
    return []


__all__ = ["check"]
