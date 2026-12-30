"""Reading a tool path: arcs, drilling cycles and rapid moves become straight pieces."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from freecad_mcp.cad.cam_check import moves

TOOL = SimpleNamespace(feed=600.0, plunge=200.0)


def read(*commands):
    return moves([SimpleNamespace(Name=name, Parameters=p) for name, p in commands], TOOL)


def test_rapid_and_feed_moves_are_told_apart():
    found = read(("G0", {"X": 0, "Y": 0, "Z": 5}), ("G1", {"Z": -1}), ("G1", {"X": 10, "F": 5}))
    assert found.cut == [True, True]
    assert found.feed == [200.0, 300]  # the tool's plunge rate; F is per second in FreeCAD
    assert found.end[-1] == (10, 0, -1)


def test_an_arc_keeps_its_radius_and_ends_where_it_should():
    found = read(("G0", {"X": 10, "Y": 0, "Z": 0}), ("G3", {"X": 0, "Y": 10, "I": -10, "J": 0}))
    assert found.end[-1] == (0, 10, 0)
    assert all(math.hypot(*p[:2]) == pytest.approx(10) for p in found.end)
    assert all(p[0] >= -1e-9 and p[1] >= -1e-9 for p in found.end)  # the short way round


def test_a_full_circle_is_not_taken_for_no_move():
    found = read(("G0", {"X": 10, "Y": 0, "Z": 0}), ("G2", {"X": 10, "Y": 0, "I": -10, "J": 0}))
    length = sum(math.dist(a, b) for a, b in zip(found.start, found.end))
    assert length == pytest.approx(2 * math.pi * 10, rel=0.01)


def test_a_drilling_cycle_goes_down_at_feed_and_back_at_rapid():
    found = read(("G0", {"X": 0, "Y": 0, "Z": 10}), ("G81", {"X": 5, "Y": 5, "Z": -8, "R": 2}))
    assert found.end[-3:] == [(5, 5, 2), (5, 5, -8), (5, 5, 2)]
    assert found.cut[-3:] == [False, True, False]


def test_other_commands_are_ignored():
    assert read(("M3", {"S": 1000}), ("(comment)", {}), ("T1", {})).start == []
