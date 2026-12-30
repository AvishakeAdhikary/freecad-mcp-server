"""The geometry checks that run on every plan before FreeCAD is asked.

Only provable mistakes are refused. Whatever FreeCAD might accept must pass, so the second table
matters as much as the first. Both were compared with what FreeCAD 26.3 builds.
"""

from __future__ import annotations

import pytest

from freecad_mcp import dsl


def lines(*points, close=True):
    ring = [*points, points[0]] if close else list(points)
    return ", ".join(
        f"{{type: line, x1: {a[0]}, y1: {a[1]}, x2: {b[0]}, y2: {b[1]}}}" for a, b in zip(ring, ring[1:])
    )


def rectangle(x1, y1, x2, y2):
    return f"{{type: rectangle, x1: {x1}, y1: {y1}, x2: {x2}, y2: {y2}}}"


EXTRUDE = "op: extrude, profile: S, depth: 5"
REVOLVE = "op: revolve, profile: S, axis: [0, 0, 0, 10]"
SQUARE = rectangle(0, 0, 10, 10)


def problems(entities, feature=EXTRUDE, more=""):
    plan = f"features:\n  - {{id: S, op: sketch, plane: top, entities: [{entities}]}}\n  - {{id: E, {feature}}}\n"
    return dsl.inspect(plan + more).get("problems", [])


NEARLY = "{type: line, x1: 0, y1: 0, x2: 10, y2: 0}, {type: line, x1: 10, y1: 0.01, x2: 10, y2: 10}, " + (
    "{type: line, x1: 10, y1: 10, x2: 0, y2: 0}"
)
WRONG = {
    "open outline": (lines((0, 0), (10, 0), (10, 10), (0, 10), close=False), EXTRUDE, "PROFILE_NOT_CLOSED"),
    "ends almost touch": (NEARLY, EXTRUDE, "PROFILE_NOT_CLOSED"),
    "a line sticks out": (SQUARE + ", {type: line, x1: 10, y1: 5, x2: 20, y2: 5}", EXTRUDE, "PROFILE_NOT_CLOSED"),
    "same shape twice": (f"{SQUARE}, {SQUARE}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "axis through outline": (rectangle(-5, 0, 10, 10), REVOLVE, "DSL_GEOMETRY_INVALID"),
    "circle on the axis": ("{type: circle, cx: 0, cy: 5, radius: 3}", REVOLVE, "DSL_GEOMETRY_INVALID"),
    "flat rectangle": (rectangle(0, 0, 0, 10), EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "line without length": (SQUARE + ", {type: line, x1: 1, y1: 1, x2: 1, y2: 1}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "circle without radius": ("{type: circle, cx: 0, cy: 5, radius: 0}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "straight arc": ("{type: arc, x1: 0, y1: 0, x2: 10, y2: 0, xm: 5, ym: 0}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "two-sided polygon": ("{type: polygon, cx: 0, cy: 5, radius: 5, sides: 2}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "slot without length": ("{type: slot, x1: 0, y1: 0, x2: 0, y2: 0, radius: 3}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
    "flat ellipse": ("{type: ellipse, cx: 0, cy: 0, x1: 0, y1: 0, x2: 0, y2: 3}", EXTRUDE, "DSL_GEOMETRY_INVALID"),
}  # fmt: skip
FINE = {
    "closed lines": (lines((0, 0), (10, 0), (10, 10), (0, 10)), EXTRUDE),
    "ring": (f"{SQUARE}, {{type: circle, cx: 5, cy: 5, radius: 2}}", EXTRUDE),
    "overlapping outlines are joined": (f"{SQUARE}, {rectangle(5, 5, 15, 15)}", EXTRUDE),
    "outline touching the axis": (SQUARE, REVOLVE),
    "open outline of a thin wall": (lines((0, 0), (10, 0), (10, 10), close=False), EXTRUDE + ", thickness: 1"),
    "construction lines do not count": (SQUARE + ", {type: centerline, x1: 5, y1: -5, x2: 5, y2: 15}", EXTRUDE),
}  # fmt: skip


@pytest.mark.parametrize("name", WRONG)
def test_a_provable_mistake_is_refused_with_its_place(name):
    entities, feature, code = WRONG[name]
    found = problems(entities, feature)
    assert [p["code"] for p in found] == [code]
    assert found[0]["path"].startswith("features[")
    assert "'S'" in found[0]["message"]


@pytest.mark.parametrize("name", FINE)
def test_what_freecad_can_build_passes(name):
    assert problems(*FINE[name]) == []


def test_the_gap_is_named_when_two_ends_almost_meet():
    assert "0.01 mm apart" in problems(NEARLY)[0]["hint"]


def test_several_mistakes_come_in_one_answer():
    more = "  - {id: T, op: sketch, plane: top, entities: [{type: circle, cx: 0, cy: 0, radius: 0}]}\n"
    assert len(problems(rectangle(0, 0, 0, 10), more=more)) == 2
