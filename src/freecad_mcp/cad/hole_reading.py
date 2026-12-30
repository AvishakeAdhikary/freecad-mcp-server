"""Read round holes back from a solid: size, depth, counterbore, countersink, thread.

Works on any solid, imported ones included, because it only looks at coaxial faces. A
thread is not in the geometry; it comes from the ``PartDesign::Hole`` that made the hole.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .session import app, is_type

_EPS = 1e-3


@dataclass
class Hole:
    centre: object  # a point on the axis, at the entry
    axis: object  # unit vector out of the hole's entry
    diameter: float
    depth: float
    through: bool
    counterbore: tuple[float, float] | None = None  # diameter, depth
    countersink: tuple[float, float] | None = None  # diameter, included angle
    thread: str = ""
    thread_depth: float | None = None
    faces: list[int] = field(default_factory=list)

    @property
    def key(self) -> tuple:
        return (
            round(self.diameter, 3), None if self.through else round(self.depth, 3), self.thread,
            _rounded(self.counterbore), _rounded(self.countersink),
        )  # fmt: skip

    def callout(self, count: int = 1) -> str:
        size = self.thread or f"⌀{_text(self.diameter)}"
        text = f"{count}x {size}" if count > 1 else size
        if self.through:
            text += " THRU"
        else:
            depth = self.thread_depth if self.thread and self.thread_depth else self.depth
            text += f" ↧{_text(depth)}"
        if self.counterbore:
            text += f" ⌴⌀{_text(self.counterbore[0])} ↧{_text(self.counterbore[1])}"
        if self.countersink:
            text += f" ⌵⌀{_text(self.countersink[0])} X {_text(self.countersink[1])}°"
        return text


def _rounded(pair):
    return tuple(round(v, 3) for v in pair) if pair else None


def _text(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


@dataclass
class _Round:
    index: int
    axis: object
    base: object
    low: float  # along the axis
    high: float
    radius_low: float
    radius_high: float

    @property
    def straight(self) -> bool:
        return abs(self.radius_low - self.radius_high) < _EPS


def _rounds(shape) -> list[_Round]:
    """Concave cylinders and cones, joined over split faces."""
    import Part

    found: list[_Round] = []
    for index, face in enumerate(shape.Faces, start=1):
        surface = face.Surface
        if surface.TypeId not in ("Part::GeomCylinder", "Part::GeomCone") or not _concave(face, surface):
            continue
        axis = _canonical(surface.Axis)
        base = surface.Center if surface.TypeId == "Part::GeomCylinder" else surface.Apex
        base = base - axis * base.dot(axis)  # the axis point nearest the origin
        stations = [
            (v.Point.dot(axis), (v.Point - base - axis * v.Point.dot(axis)).Length) for v in face.Vertexes
        ]
        stations.sort(key=lambda s: s[0])
        (low, r_low), (high, r_high) = stations[0], stations[-1]
        if surface.TypeId == "Part::GeomCylinder":
            r_low = r_high = surface.Radius
        for other in found:
            if (
                _same_axis(other, axis, base)
                and abs(other.radius_low - r_low) < _EPS
                and abs(other.radius_high - r_high) < _EPS
                and other.low - _EPS <= high
                and low <= other.high + _EPS
            ):
                other.low, other.high = min(other.low, low), max(other.high, high)
                break
        else:
            if high - low > _EPS and _full(
                shape, base + axis * ((low + high) / 2), axis, (r_low + r_high) / 2, Part
            ):
                found.append(_Round(index, axis, base, low, high, r_low, r_high))
    return found


def _concave(face, surface) -> bool:
    u0, u1, v0, v1 = face.ParameterRange
    u, v = (u0 + u1) / 2, (v0 + v1) / 2
    point = face.valueAt(u, v)
    axis = surface.Axis
    origin = surface.Center if surface.TypeId == "Part::GeomCylinder" else surface.Apex
    out = point - origin
    out = out - axis * out.dot(axis)
    return face.normalAt(u, v).dot(out) < 0


def _full(shape, centre, axis, radius: float, part) -> bool:
    """Whether material surrounds the axis here: a hole, not a fillet or a slot end."""
    ring = [centre + _around(axis, a) * (radius * 1.0 + 0.01) for a in range(0, 360, 45)]
    return all(shape.isInside(p, 1e-6, True) for p in ring)


def _around(axis, degrees: float):
    v = app().Vector
    side = axis.cross(v(1, 0, 0) if abs(axis.x) < 0.9 else v(0, 1, 0))
    side.normalize()
    other = axis.cross(side)
    a = math.radians(degrees)
    return side * math.cos(a) + other * math.sin(a)


def _canonical(axis):
    out = app().Vector(axis)
    out.normalize()
    lead = next(c for c in (out.z, out.y, out.x) if abs(c) > 1e-9)
    return out if lead > 0 else out * -1


def _same_axis(other: _Round, axis, base) -> bool:
    return other.axis.isEqual(axis, 1e-6) and other.base.isEqual(base, _EPS)


def holes_in(shape, doc=None) -> list[Hole]:
    """Every round hole of ``shape``, with threads from ``doc``'s hole features."""
    groups: list[list[_Round]] = []
    for item in _rounds(shape):
        for group in groups:
            touching = any(item.low <= g.high + _EPS and g.low <= item.high + _EPS for g in group)
            if touching and _same_axis(group[0], item.axis, item.base):
                group.append(item)
                break
        else:
            groups.append([item])
    threads = _threads(doc) if doc is not None else []
    out = [hole for group in groups if (hole := _read(shape, group, threads)) is not None]
    return sorted(out, key=lambda h: (round(-h.diameter, 3), round(h.centre.y, 3), round(h.centre.x, 3)))


def _read(shape, group: list[_Round], threads: list) -> Hole | None:
    straight = [r for r in group if r.straight]
    if not straight:
        return None
    axis, base = group[0].axis, group[0].base
    low, high = min(r.low for r in group), max(r.high for r in group)
    core = min(straight, key=lambda r: r.radius_low)

    def open_at(level: float) -> bool:
        return not shape.isInside(base + axis * level, 1e-6, True)

    top_open, bottom_open = open_at(high + 0.01), open_at(low - 0.01)
    if not top_open and not bottom_open:
        return None  # an internal cavity
    # Enter from the open side; for a through hole, from the side with the wider mouth.
    wide_top = max(r.radius_high for r in group if abs(r.high - high) < _EPS)
    wide_low = max(r.radius_low for r in group if abs(r.low - low) < _EPS)
    from_top = top_open and (not bottom_open or wide_top >= wide_low - _EPS)
    entry, direction = (high, axis) if from_top else (low, axis * -1)
    hole = Hole(base + axis * entry, direction, 2 * core.radius_low, 0.0, top_open and bottom_open)
    hole.faces = sorted(r.index for r in group)
    end = core.low if from_top else core.high
    hole.depth = abs(entry - end)
    wider = [r for r in straight if r.radius_low > core.radius_low + _EPS]
    if wider:
        bore = max(wider, key=lambda r: r.radius_low)
        hole.counterbore = (2 * bore.radius_low, abs(entry - (bore.low if from_top else bore.high)))
    cones = [r for r in group if not r.straight and max(r.radius_low, r.radius_high) > core.radius_low + _EPS]
    if cones:
        cone = max(cones, key=lambda r: max(r.radius_low, r.radius_high))
        rise = abs(cone.radius_high - cone.radius_low) / (cone.high - cone.low)
        hole.countersink = (
            2 * max(cone.radius_low, cone.radius_high),
            round(2 * math.degrees(math.atan(rise)), 2),
        )
    for label, diameter, depth, centres, normal in threads:
        if abs(normal.dot(axis)) > 0.999 and any((c - base).cross(axis).Length < _EPS for c in centres):
            hole.thread, hole.thread_depth = label, None if hole.through else depth
            hole.diameter = max(hole.diameter, diameter) if hole.diameter < diameter else hole.diameter
            break
    return hole


def _threads(doc) -> list[tuple]:
    out = []
    for feature in doc.Objects:
        if not is_type(feature, "PartDesign::Hole") or not getattr(feature, "Threaded", False):
            continue
        sketch = feature.Profile[0] if isinstance(feature.Profile, tuple) else feature.Profile
        placement = sketch.getGlobalPlacement()
        centres = [placement.multVec(g.Center) for g in sketch.Geometry if g.TypeId == "Part::GeomCircle"]
        centres += _patterned(doc, feature, centres)
        size = str(feature.ThreadSize)
        pitch = float(getattr(feature, "ThreadPitch", 0) or 0)
        label = size if "x" in size.lower() or not size.upper().startswith("M") else f"{size}x{pitch:g}"
        grade = str(getattr(feature, "ThreadClass", "") or "")
        if grade and grade.lower() != "none":
            label += f" - {grade}"
        depth = float(getattr(feature, "ThreadDepth", 0) or 0) or float(feature.Depth)
        normal = placement.Rotation.multVec(app().Vector(0, 0, 1))
        out.append((label, float(feature.Diameter), depth, centres, normal))
    return out


def _patterned(doc, feature, centres: list) -> list:
    """The centres repeated by patterns of ``feature``, read from their transformations."""
    out = []
    for pattern in doc.Objects:
        if not is_type(pattern, "PartDesign::Transformed") or feature not in (pattern.Originals or []):
            continue
        out += [matrix.multVec(c) for matrix in _matrices(pattern) for c in centres]
    return out


def _matrices(pattern) -> list:
    found = getattr(pattern, "Transformations", None) or []
    if not is_type(pattern, "PartDesign::MultiTransform"):
        return list(found)
    out = [app().Matrix()]
    for step in found:  # each step repeats everything the steps before it made
        out = [matrix.multiply(before) for matrix in _matrices(step) for before in out]
    return out
