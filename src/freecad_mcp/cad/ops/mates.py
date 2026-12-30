"""Mates: how two components are held together, built from FreeCAD's assembly joints.

Each mate is one joint (some need a hidden helper or two) that carries its own record:
type, alignment, value and the entities it holds. Adding one works in three steps:

1. :mod:`..mate_solver` moves the loose component to the intended position, trying the
   requested alignment first, so the result does not depend on where the part started;
2. FreeCAD's own solver runs on the joints, which keeps dragging and simulation working;
3. every mate is measured on the real geometry. If one is not satisfied the whole step is
   undone and the error names it.

``value`` is measured from entity A along its outward normal: a distance mate of 5 puts B
5 mm outside A, and ``flip`` puts it on the other side.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from ...util.result import ToolError, one_of
from .. import components as parts
from .. import selection
from ..options import parse_options
from ..session import app, mark_helper
from ..window import provide

STANDARD = ("coincident", "concentric", "perpendicular", "parallel", "tangent", "distance", "angle", "lock")
ALIGNMENTS = {"aligned": 1, "anti_aligned": -1, "closest": 0}
#: Largest error, in mm, of a mate that counts as satisfied.
_SATISFIED = 1e-3
_SOLVER_CODES = {
    0: "ok",
    -1: "the solver found no solution",
    -2: "redundant joints",
    -3: "conflicting joints",
    -4: "over-constrained",
    -5: "a joint is incomplete",
    -6: "no component is fixed",
}


@dataclass(frozen=True)
class MateSpec:
    """An advanced or mechanical mate: how many entities it takes and its options."""

    entities: int
    #: option name -> (what it sets, kind)
    options: dict[str, tuple[str, str]] = field(default_factory=dict)
    alignment: bool = True
    roles: str = "two entities"
    max_entities: int | None = None


SPECS: dict[str, MateSpec] = {
    "gear": MateSpec(
        2,
        {
            "ratio_numerator": ("Distance", "number"),
            "ratio_denominator": ("Distance2", "number"),
            "reverse": ("JointType", "bool"),
        },
        alignment=False,
        roles="the cylindrical faces (or circular edges) of the two gears",
    ),
    "cam": MateSpec(2, roles="a cylindrical cam face and a flat or cylindrical follower face"),
    "slot": MateSpec(
        2,
        {"flip": ("Alignment", "bool")},
        roles="a flat side or a round end of the slot, and the pin's cylindrical face",
    ),
    "hinge": MateSpec(
        4,
        {"angle": ("Angle", "angle"), "max_angle": ("AngleMax", "angle"), "min_angle": ("AngleMin", "angle")},
        roles="a concentric pair (2 cylindrical faces), a coincident pair (2 flat faces), "
        "then optionally an angle pair (2 flat faces) for options.angle/min_angle/max_angle",
        max_entities=6,
    ),
    "rack_pinion": MateSpec(
        2,
        {"pitch_diameter": ("Distance", "length"), "reverse": ("Distance", "bool")},
        alignment=False,
        roles="a straight rack edge and a cylindrical pinion face",
    ),
    "screw": MateSpec(
        2,
        {"revolution_value": ("Distance", "length"), "reverse": ("Distance", "bool")},
        roles="the cylindrical faces of the nut and the screw",
    ),
    "universal_joint": MateSpec(2, alignment=False, roles="the cylindrical faces of two shafts"),
    "profile_center": MateSpec(
        2,
        {
            "offset": ("Offset2", "length"),
            "flip_dimension": ("Offset2", "bool"),
            "lock_rotation": ("JointType", "bool"),
        },
        roles="two flat faces or circular edges",
    ),
    "linear_coupler": MateSpec(
        2,
        {
            "ratio_numerator": ("Distance", "number"),
            "ratio_denominator": ("Distance", "number"),
            "reverse": ("Distance", "bool"),
        },
        alignment=False,
        roles="one flat face or straight edge on each of two components, giving the directions",
    ),
    "symmetric": MateSpec(
        2,
        {"plane": ("Plane", "text")},
        roles="two similar faces or edges mirrored about options.plane",
    ),
    "width": MateSpec(
        3,
        {
            "distance_from_end": ("Distance", "length"),
            "percent_from_end": ("Distance", "number"),
            "free": ("JointType", "bool"),
            "flip_dimension": ("Distance", "bool"),
        },
        alignment=False,
        roles="the two groove faces, then the tab: two faces, or one cylindrical face",
        max_entities=4,
    ),
}
ENGINE_TYPES = frozenset(SPECS) | {"path"}


# ---------------------------------------------------------------------------
# geometry of an entity
# ---------------------------------------------------------------------------


@dataclass
class Connector:
    """What a face or edge offers a mate, in its component's own coordinates."""

    component: object
    sub: str
    #: plane, axis (cylinder, cone, straight edge), circle (circular edge) or point (sphere).
    kind: str
    point: object
    direction: object = None
    radius: float = 0.0
    concave: bool = False
    shape: object = None

    @property
    def key(self) -> str:
        return self.component.Name

    def world(self, poses: dict) -> tuple:
        pose = poses[self.key]
        turned = pose[:3, :3] @ self.direction if self.direction is not None else None
        return pose[:3, :3] @ self.point + pose[:3, 3], turned


def _array(v):
    import numpy as np

    return np.array([v.x, v.y, v.z], dtype=float)


def connector(component, sub: str, shape) -> Connector:
    if shape.ShapeType == "Edge":
        return _edge_connector(component, sub, shape)
    surface = shape.Surface
    kind = surface.TypeId.replace("Part::Geom", "")
    middle = shape.CenterOfMass
    if kind == "Plane":
        return Connector(
            component, sub, "plane", _array(middle), _array(selection.normal_at(shape, middle)), shape=shape
        )
    if kind in ("Cylinder", "Cone", "Toroid", "Torus"):
        axis = surface.Axis
        base = getattr(surface, "Center", None) or surface.Apex
        on_axis = base + axis * (middle - base).dot(axis)
        point = selection.interior_point(shape)
        concave = (point - on_axis - axis * (point - on_axis).dot(axis)).dot(
            selection.normal_at(shape, point)
        ) < 0
        radius = surface.Radius if kind == "Cylinder" else 0.0
        return Connector(component, sub, "axis", _array(on_axis), _array(axis), radius, concave, shape)
    if kind == "Sphere":
        point = selection.interior_point(shape)
        concave = (point - surface.Center).dot(selection.normal_at(shape, point)) < 0
        return Connector(
            component, sub, "point", _array(surface.Center), None, surface.Radius, concave, shape
        )
    raise ToolError(
        "UNSUPPORTED_ENTITY",
        f"{sub} of '{component.Label}' is a free-form face ({kind}), which a mate cannot hold.",
        hint="Pick a flat, cylindrical, conical or spherical face, or a straight or circular edge.",
    )


def _edge_connector(component, sub: str, edge) -> Connector:
    curve = edge.Curve
    if curve.TypeId in ("Part::GeomLine", "Part::GeomLineSegment"):
        first, last = edge.ParameterRange
        a, b = edge.valueAt(first), edge.valueAt(last)
        return Connector(component, sub, "axis", _array((a + b) / 2), _array((b - a).normalize()), shape=edge)
    if curve.TypeId == "Part::GeomCircle":
        return Connector(
            component, sub, "circle", _array(curve.Center), _array(curve.Axis), curve.Radius, shape=edge
        )
    raise ToolError(
        "UNSUPPORTED_ENTITY",
        f"{sub} of '{component.Label}' is neither straight nor circular.",
        hint="Pick a straight or circular edge, or a face.",
    )


# ---------------------------------------------------------------------------
# what each mate demands, as errors in millimetres
# ---------------------------------------------------------------------------


def _sign(da, db) -> float:
    import numpy as np

    return 1.0 if float(np.dot(da, db)) >= 0 else -1.0


class Mate:
    """One mate: its record plus the connectors it holds."""

    def __init__(self, record: dict, connectors: list[Connector], joint=None):
        self.record = record
        self.connectors = connectors
        self.joint = joint
        self.sign = float(record.get("sign") or 0)

    @property
    def type(self) -> str:
        return self.record["type"]

    @property
    def keys(self) -> list[str]:
        return list(dict.fromkeys(c.key for c in self.connectors))

    def settle(self, poses: dict) -> None:
        """Fix the alignment a "closest" mate has in these poses."""
        if self.record.get("sign") or self.type == "joint":
            return
        a, b = self._pair()
        da, db = a.world(poses)[1], b.world(poses)[1]
        self.sign = _sign(da, db) if da is not None and db is not None else 1.0

    def _pair(self) -> tuple[Connector, Connector]:
        if self.type == "width":
            return self.connectors[0], self.connectors[2]
        return self.connectors[0], self.connectors[1]

    def errors(self, poses: dict, scale: float) -> list[float]:
        return [float(v) for v in _ERRORS[self.type](self, poses, scale)]

    def satisfied(self, poses: dict, scale: float) -> bool:
        return max((abs(e) for e in self.errors(poses, scale)), default=0.0) <= _SATISFIED


def _parallel(da, db, sign, scale) -> list:
    return list((db - sign * da) * scale)


def _across(pa, da, pb):
    """The part of ``pb - pa`` perpendicular to ``da``."""
    gap = pb - pa
    return gap - (gap @ da) * da


def _offset(a: Connector, b: Connector, poses, sign, value: float, scale: float) -> list:
    """Errors of "b is ``value`` away from a", for any mix of planes, axes and points."""
    import numpy as np

    if a.kind != "plane" and b.kind == "plane":
        a, b = b, a
    (pa, da), (pb, db) = a.world(poses), b.world(poses)
    if a.kind == "plane":
        along = [(pb - pa) @ da - value]
        if b.kind == "plane" or b.kind == "circle":
            return _parallel(da, db, sign, scale) + along
        return along if b.kind == "point" else [(da @ db) * scale, *along]
    if a.kind == "point" and b.kind != "point":
        (pa, da), (pb, db) = (pb, db), (pa, da)
    if da is None:  # two points
        gap = pb - pa
        return list(gap) if not value else [np.linalg.norm(gap) - value]
    gap = _across(pa, da, pb)
    offset = list(gap) if not value else [np.linalg.norm(gap) - abs(value)]
    return offset if db is None else _parallel(da, db, sign, scale) + offset


def _coincident(m: Mate, poses, scale) -> list:
    a, b = m.connectors
    if a.kind == b.kind == "circle":
        (pa, da), (pb, db) = a.world(poses), b.world(poses)
        return _parallel(da, db, m.sign, scale) + list(pb - pa)
    return _offset(a, b, poses, m.sign, 0.0, scale)


def _touching(a: Connector, b: Connector) -> float:
    """Centre offset at which two entities are tangent."""
    if "plane" in (a.kind, b.kind):
        return a.radius + b.radius
    if a.concave != b.concave:
        return abs(a.radius - b.radius)
    return a.radius + b.radius


def _angle_between(da, db) -> float:
    import numpy as np

    return math.atan2(float(np.linalg.norm(np.cross(da, db))), float(da @ db))


def _directions(m: Mate, poses) -> tuple:
    a, b = m.connectors[:2]
    return a.world(poses)[1], b.world(poses)[1]


def _mixed(m: Mate) -> bool:
    """A flat face against an axis: directions relate the other way round."""
    return sorted((m.connectors[0].kind == "plane", m.connectors[1].kind == "plane")) == [False, True]


def _parallel_errors(m: Mate, poses, scale) -> list:
    da, db = _directions(m, poses)
    return [(da @ db) * scale] if _mixed(m) else _parallel(da, db, m.sign, scale)


def _perpendicular_errors(m: Mate, poses, scale) -> list:
    da, db = _directions(m, poses)
    return _parallel(da, db, m.sign, scale) if _mixed(m) else [(da @ db) * scale]


def _angle_errors(m: Mate, poses, scale) -> list:
    da, db = _directions(m, poses)
    wanted = math.radians(m.record["value"])
    if _mixed(m):
        wanted = math.pi / 2 - wanted
    return [(_angle_between(da, db) - wanted) * scale]


def _lock_errors(m: Mate, poses, scale) -> list:
    import numpy as np

    a, b = m.keys if len(m.keys) == 2 else (m.keys[0], m.keys[0])
    wanted = poses[a] @ np.array(m.record["pose"])
    off = poses[b] - wanted
    return [*off[:3, 3], *(off[:3, :3].flatten() * scale)]


def hinge_angle(m: Mate, poses) -> float:
    """Degrees from the first to the second angle face, counter-clockwise seen from outside face 3."""
    import numpy as np

    axis = m.connectors[2].world(poses)[1]
    da, db = m.connectors[4].world(poses)[1], m.connectors[5].world(poses)[1]
    da, db = da - (da @ axis) * axis, db - (db @ axis) * axis
    return math.degrees(math.atan2(float(axis @ np.cross(da, db)), float(da @ db)))


def _hinge_errors(m: Mate, poses, scale) -> list:
    shaft, hole, flat_a, flat_b = m.connectors[:4]
    out = _offset(shaft, hole, poses, m.sign, 0.0, scale)
    (pa, da), (pb, _db) = flat_a.world(poses), flat_b.world(poses)
    out.append((pb - pa) @ da)
    options = m.record.get("options", {})
    if len(m.connectors) == 6:
        angle = hinge_angle(m, poses)
        low, high = options.get("min_angle"), options.get("max_angle")
        if options.get("angle") is not None:
            low = high = options["angle"]
        out.append(math.radians(_outside(angle, low, high)) * scale)
    return out


def _outside(value: float, low, high) -> float:
    if low is not None and value < low:
        return value - low
    if high is not None and value > high:
        return value - high
    return 0.0


def _center_errors(m: Mate, poses, scale) -> list:
    if m.record.get("pose"):
        return _lock_errors(m, poses, scale)
    (pa, da), (pb, db) = (c.world(poses) for c in m.connectors)
    return _parallel(da, db, m.sign, scale) + list(pb - pa - m.record.get("value", 0.0) * da)


def _slot_errors(m: Mate, poses, scale) -> list:
    pin = m.connectors[1]
    frame = m.record["slot"]
    pose = poses[m.connectors[0].key]
    import numpy as np

    centre, axis, along = (np.array(frame[k]) for k in ("centre", "axis", "along"))
    centre = pose[:3, :3] @ centre + pose[:3, 3]
    axis, along = pose[:3, :3] @ axis, pose[:3, :3] @ along
    pb, db = pin.world(poses)
    gap = _across(centre, axis, pb)
    travel = float(gap @ along)
    return [
        *_parallel(axis, db, m.sign, scale),
        *(gap - travel * along),
        _outside(travel, -frame["half"], frame["half"]),
    ]


def _width_errors(m: Mate, poses, scale) -> list:
    first, second, *tab = m.connectors
    (pa, da), (pb, _db) = first.world(poses), second.world(poses)
    across = float((pb - pa) @ da)  # negative when the picked faces look away from each other
    gap = abs(across)
    points = [c.world(poses)[0] for c in tab]
    middle = sum((p - pa) @ da for p in points) / len(points) * (1 if across >= 0 else -1)
    direction = tab[0].world(poses)[1]
    square = [(da @ direction) * scale] if tab[0].kind != "plane" else _parallel(da, direction, m.sign, scale)
    if m.record["options"].get("free"):
        return [*square, _outside(float(middle), 0.0, gap)]
    return [*square, middle - m.record["target"]]


def _symmetric_errors(m: Mate, poses, scale) -> list:
    import numpy as np

    origin, normal = (np.array(v) for v in m.record["plane"])
    (pa, da), (pb, db) = (c.world(poses) for c in m.connectors)
    image = pa - 2 * ((pa - origin) @ normal) * normal
    if da is None:
        return list(pb - image)
    turned = da - 2 * (da @ normal) * normal
    first = m.connectors[0]
    if first.kind == "plane":
        return [*_parallel(turned, db, 1.0, scale), (pb - image) @ turned]
    return [*_parallel(turned, db, _sign(turned, db), scale), *_across(image, turned, pb)]


def _universal_errors(m: Mate, poses, scale) -> list:
    import numpy as np

    a, b = m.connectors
    xa, xb = (np.array(v) for v in m.record["centre"])
    pa, pb = poses[a.key], poses[b.key]
    return list(pa[:3, :3] @ xa + pa[:3, 3] - pb[:3, :3] @ xb - pb[:3, 3])


def _frames_errors(m: Mate, poses, scale) -> list:
    """A joint made in FreeCAD's window: compare its two coordinate systems."""
    import numpy as np

    (a, frame_a), (b, frame_b) = m.record["frames"]
    fa, fb = poses[a] @ np.array(frame_a), poses[b] @ np.array(frame_b)
    gap, za, zb = fb[:3, 3] - fa[:3, 3], fa[:3, 2], fb[:3, 2]
    kind = m.record["joint"]
    along = _parallel(za, zb, _sign(za, zb), scale)
    if kind == "Fixed":
        return [*gap, *along, (fa[:3, 0] @ fb[:3, 1]) * scale]
    if kind == "Revolute":
        return [*gap, *along]
    if kind in ("Cylindrical", "Slider"):
        return [*(gap - (gap @ za) * za), *along]
    if kind == "Ball":
        return list(gap)
    if kind == "Parallel":
        return along
    return [(za @ zb) * scale] if kind == "Perpendicular" else []


def _coupler_errors(m: Mate, poses, scale) -> list:
    """How far the second part is from the travel the first one asks of it."""
    import numpy as np

    if not m.record.get("travel"):
        return []
    moved = []
    for c, (along, start) in zip(m.connectors, m.record["travel"], strict=True):
        moved.append(float(c.world(poses)[0] @ np.array(along)) - start)
    return [moved[1] - m.record["ratio"] * moved[0]]


def _none(m: Mate, poses, scale) -> list:
    return []  # couples motion only; any position satisfies it


_ERRORS = {
    "coincident": _coincident,
    "concentric": lambda m, p, s: _offset(*m.connectors, p, m.sign, 0.0, s),
    "distance": lambda m, p, s: _offset(*m.connectors, p, m.sign, m.record["value"], s),
    "tangent": lambda m, p, s: _offset(*m.connectors, p, m.sign, m.record["value"], s),
    "cam": lambda m, p, s: _offset(*m.connectors, p, m.sign, m.record["value"], s),
    "parallel": _parallel_errors,
    "perpendicular": _perpendicular_errors,
    "angle": _angle_errors,
    "lock": _lock_errors,
    "hinge": _hinge_errors,
    "profile_center": _center_errors,
    "slot": _slot_errors,
    "width": _width_errors,
    "symmetric": _symmetric_errors,
    "universal_joint": _universal_errors,
    "gear": _none,
    "rack_pinion": _none,
    "screw": lambda m, p, s: _offset(*m.connectors, p, m.sign, 0.0, s),
    "linear_coupler": _coupler_errors,
    "joint": _frames_errors,
}


# ---------------------------------------------------------------------------
# reading mates back
# ---------------------------------------------------------------------------


def joints_of(assembly) -> list:
    from .assemblies import joint_group

    return [j for j in joint_group(assembly).Group if hasattr(j, "JointType") and not parts.is_helper(j)]


def read(assembly, joint) -> Mate | None:
    """The mate a joint stands for; ``None`` when one of its components is gone."""
    from ..mate_solver import matrix

    raw = getattr(joint, "McpMate", "")
    if raw:
        record = json.loads(raw)
        connectors = []
        for component, subs in joint.McpEntities:
            for sub in subs:
                shape = _element(component, sub)
                if shape is None:
                    return None
                connectors.append(connector(component, sub, shape))
        order = record.get("order")
        if order and max(order) < len(connectors):
            connectors = [connectors[i] for i in order]
        return Mate(record, connectors, joint)
    import UtilsAssembly

    frames = []
    for ref, placement in ((joint.Reference1, joint.Placement1), (joint.Reference2, joint.Placement2)):
        component = parts.top_level(assembly, ref[0]) if ref and ref[0] is not None else None
        if component is None:
            return None
        world = assembly.Placement.inverse() * UtilsAssembly.getJcsGlobalPlc(placement, ref)
        frames.append((component.Name, matrix(component.Placement.inverse() * world).tolist()))
    mate = Mate({"type": "joint", "joint": joint.JointType, "frames": frames}, [], joint)
    return mate


def _element(component, sub: str):
    path, _, name = sub.rpartition(".")
    path = f"{path}." if path else ""
    leaf = next((leaf for prefix, leaf in parts.leaves(component) if prefix == path), None)
    if leaf is None:
        return None
    try:
        return parts.local_shape(component, path, leaf).getElement(name)
    except Exception:  # noqa: BLE001 - FreeCAD raises several types for a lost element
        return None


def _keys(mate: Mate) -> list[str]:
    if mate.type == "joint":
        return [name for name, _frame in mate.record["frames"]]
    return mate.keys


class Situation:
    """Every component position and active mate of an assembly."""

    def __init__(self, assembly):
        from ..mate_solver import matrix
        from .assemblies import grounded

        self.assembly = assembly
        self.components = {c.Name: c for c in parts.children(assembly)}
        self.poses = {name: matrix(c.Placement) for name, c in self.components.items()}
        self.fixed = set(grounded(assembly)) & set(self.components)
        self.mates: list[Mate] = []
        self.broken: list = []
        for joint in joints_of(assembly):
            if getattr(joint, "Suppressed", False):
                continue
            mate = read(assembly, joint)
            if mate is None or any(k not in self.components for k in _keys(mate)):
                self.broken.append(joint)
            else:
                self.mates.append(mate)
        self.centres, self.scale = {}, 10.0
        for name, component in self.components.items():
            box = parts.global_shape(component).BoundBox
            if not box.isValid():
                self.centres[name] = _array(app().Vector())
                continue
            self.centres[name] = _array(component.Placement.inverse().multVec(box.Center))
            self.scale = max(self.scale, box.DiagonalLength)

    def groups(self) -> dict[str, set]:
        """component -> everything mates connect it to, itself included; fixed ones do not pass on."""
        links: dict[str, set] = {name: set() for name in self.components}
        for mate in self.mates:
            for a in _keys(mate):
                links[a] |= set(_keys(mate)) - {a}
        out = {}
        for name in self.components:
            seen, queue = {name}, [name]
            while queue:
                here = queue.pop()
                if here in self.fixed and here != name:
                    continue
                for other in links[here] - seen:
                    seen.add(other)
                    queue.append(other)
            out[name] = seen
        return out

    def held(self, name: str, groups: dict[str, set]) -> bool:
        return name in self.fixed or bool(groups[name] & self.fixed)

    def problem(self, mates: list[Mate], moving: list, poses: dict):
        from ..mate_solver import Problem

        def errors(at, scale):
            return [e for mate in mates for e in mate.errors(at, scale)]

        return Problem(poses, moving, errors, self.centres, self.scale)

    def settle(self, poses: dict) -> None:
        for mate in self.mates:
            mate.settle(poses)

    def apply(self, poses: dict) -> None:
        fc = app()
        for name, pose in poses.items():
            component = self.components[name]
            placement = fc.Placement(fc.Matrix(*[float(v) for v in pose.flatten()]))
            if not component.Placement.isSame(placement, 1e-12) and name not in self.fixed:
                component.Placement = placement
        for mate in self.mates:
            for helper in mate.record.get("helpers", []):
                host, carrier = (
                    self.components.get(helper["host"]),
                    self.assembly.Document.getObject(helper["name"]),
                )
                if host is not None and carrier is not None:
                    carrier.Placement = host.Placement * fc.Placement(fc.Matrix(*helper["pose"]))


# ---------------------------------------------------------------------------
# moving components into place
# ---------------------------------------------------------------------------


def _starts(new: Mate, name: str, situation: Situation):
    """Starting poses for ``name``: turned to the wanted alignment, then other quarter turns."""
    import numpy as np

    from ..mate_solver import align

    pose, centre = situation.poses[name], situation.centres[name]
    pair = new._pair() if new.connectors else ()
    first = pose
    aligned = [c for c in pair if c.direction is not None] if new.type != "universal_joint" else []
    if len(aligned) == 2 and name in (pair[0].key, pair[1].key) and pair[0].key != pair[1].key:
        mine, other = (pair[0], pair[1]) if pair[0].key == name else (pair[1], pair[0])
        now, target = mine.world(situation.poses)[1], other.world(situation.poses)[1]
        first = align(pose, centre, now, _wanted_direction(new, now, target))
    yield first
    for axis in range(3):
        for quarter in (2, 1, 3):
            spin = np.eye(4)
            from ..mate_solver import _spin

            vector = np.zeros(3)
            vector[axis] = quarter * math.pi / 2
            spin[:3, :3] = _spin(vector)
            world = first[:3, :3] @ centre + first[:3, 3]
            spin[:3, 3] = world - spin[:3, :3] @ world
            yield spin @ first


def _wanted_direction(new: Mate, now, target):
    """The direction entity ``now`` should get, given the other entity's direction."""
    import numpy as np

    square = _mixed(new) if len(new.connectors) >= 2 else False
    if new.type == "perpendicular":
        square = not square
    if new.type == "symmetric":
        normal = np.array(new.record["plane"][1])
        return target - 2 * (target @ normal) * normal
    if new.type == "angle":
        angle = math.radians(new.record["value"])
        if _mixed(new):
            angle = math.pi / 2 - angle
        axis = np.cross(target, now)
        if np.linalg.norm(axis) < 1e-9:
            axis = np.cross(target, np.eye(3)[int(np.argmin(np.abs(target)))])
        axis = axis / np.linalg.norm(axis) * (-1 if new.record.get("flip") else 1)
        return target * math.cos(angle) + np.cross(axis, target) * math.sin(angle)
    if square:
        flat = now - (now @ target) * target
        return (
            flat
            if np.linalg.norm(flat) > 1e-9
            else np.cross(target, np.eye(3)[int(np.argmin(np.abs(target)))])
        )
    if new.sign:
        return target * new.sign
    return target * _sign(now, target)


def _moving_sets(situation: Situation, new: Mate, groups: dict) -> list[list[str]]:
    """Which components to move, in order of preference: loose ones first, then more."""
    names = [k for k in reversed(_keys(new)) if k not in situation.fixed]
    loose = [n for n in names if not situation.held(n, groups)]
    first = loose or names
    sets = [[n] for n in first] + [[n] for n in names if n not in first]
    cluster = {n for name in names for n in groups[name]} - situation.fixed
    if len(cluster) > 1:
        sets.append(sorted(cluster))
    return sets


def position(situation: Situation, new: Mate) -> dict | None:
    """Poses that satisfy every mate including ``new``, or ``None``."""
    groups = situation.groups()
    everything = [*situation.mates, new]
    explicit = new.sign
    for moving in _moving_sets(situation, new, groups):
        lead = moving[0] if len(moving) == 1 else next(k for k in reversed(_keys(new)) if k in moving)
        follow = groups[lead] - {lead} if not situation.held(lead, groups) and len(moving) == 1 else set()
        new.sign = explicit
        for start in list(_starts(new, lead, situation)):
            poses = dict(situation.poses)
            delta = start @ _inverse(poses[lead])
            for name in {lead, *follow}:
                poses[name] = delta @ poses[name]
            new.sign = explicit
            for mate in everything:
                mate.settle(poses)
            relevant = [m for m in everything if set(_keys(m)) & set(moving) and not set(_keys(m)) <= follow]
            if follow:
                relevant = [new]
            solved, _error = situation.problem(relevant, moving, poses).solve()
            if follow:
                shift = solved[lead] @ _inverse(poses[lead])
                for name in follow:
                    solved[name] = shift @ poses[name]
            if all(m.satisfied(solved, situation.scale) for m in everything):
                return solved
    return None


def _inverse(pose):
    import numpy as np

    return np.linalg.inv(pose)


# ---------------------------------------------------------------------------
# joints
# ---------------------------------------------------------------------------


class Builder:
    """Creates the FreeCAD joints (and hidden helpers) behind one mate."""

    def __init__(self, assembly, held: dict[str, bool]):
        self.assembly = assembly
        self.held = held
        self.helpers: list[dict] = []
        self.joints: list = []

    def joint(self, kind: str, a: tuple, b: tuple, **properties):
        """``a`` and ``b`` are ``(component, sub, frame or None)``; a frame is a world placement."""
        import JointObject

        from .assemblies import joint_group

        if self.held.get(b[0].Name) and not self.held.get(a[0].Name):
            a, b = b, a  # FreeCAD's solver wants the held component first
            properties = _swapped(properties)
        joint = joint_group(self.assembly).newObject("App::FeaturePython", kind)
        JointObject.Joint(joint, JointObject.JointTypes.index(kind))
        for name, value in properties.items():
            setattr(joint, name, value)
        for number, (component, sub, frame) in ((1, a), (2, b)):
            reference = [component, [sub, sub]]
            if frame is not None:
                wanted = self.assembly.Placement * frame
                if sub:
                    setattr(joint, f"Offset{number}", self._automatic(reference, kind).inverse() * wanted)
                else:
                    setattr(joint, f"Detach{number}", True)
                    setattr(
                        joint,
                        f"Placement{number}",
                        (self.assembly.Placement * component.Placement).inverse() * wanted,
                    )
        # References last: setting them earlier makes FreeCAD solve a half-built joint.
        joint.Reference1 = [a[0], [a[1], a[1]]]
        joint.Reference2 = [b[0], [b[1], b[1]]]
        joint.recompute()
        provide(joint, "JointObject", "ViewProviderJoint")
        self.joints.append(joint)
        return joint

    @staticmethod
    def _automatic(reference: list, kind: str):
        import UtilsAssembly

        local = UtilsAssembly.findPlacement(reference, kind == "Distance")
        return UtilsAssembly.getJcsGlobalPlc(local, reference)

    def helper(self, frame, host):
        """A hidden, empty component that rides on ``host`` between solves."""
        carrier = self.assembly.newObject("App::Part", "MateHelper")
        carrier.Placement = frame
        mark_helper(carrier)
        relative = host.Placement.inverse() * frame
        self.helpers.append({"name": carrier.Name, "host": host.Name, "pose": list(relative.toMatrix().A)})
        return carrier

    def remove(self) -> None:
        for joint in self.joints:
            self.assembly.Document.removeObject(joint.Name)
        for helper in self.helpers:
            _remove(self.assembly.Document, self.assembly.Document.getObject(helper["name"]))
        self.joints, self.helpers = [], []


def _swapped(properties: dict) -> dict:
    out = dict(properties)
    if "Distance2" in out:
        out["Distance"], out["Distance2"] = out["Distance2"], out["Distance"]
    return out


def _remove(doc, obj) -> None:
    if obj is None:
        return
    if hasattr(obj, "removeObjectsFromDocument"):
        obj.removeObjectsFromDocument()
    doc.removeObject(obj.Name)


def _frame(point, z, x=None):
    """A world placement at ``point`` whose Z axis is ``z`` (and X axis close to ``x``)."""
    fc = app()
    along = fc.Vector(*[float(v) for v in z]).normalize()
    side = fc.Vector(*[float(v) for v in x]) if x is not None else fc.Vector(1, 0, 0)
    if side.cross(along).Length < 1e-6:
        side = fc.Vector(0, 1, 0) if abs(along.y) < 0.9 else fc.Vector(0, 0, 1)
    side = (side - along * side.dot(along)).normalize()
    return fc.Placement(fc.Vector(*[float(v) for v in point]), fc.Rotation(side, fc.Vector(), along, "ZXY"))


def _world(c: Connector) -> tuple:
    from ..mate_solver import matrix

    return c.world({c.key: matrix(c.component.Placement)})


def _side(c: Connector, frame=None) -> tuple:
    return (c.component, c.sub, frame)


def _flat_of(c: Connector) -> Connector:
    """The flat face a circular edge bounds, so a circle can lie in a plane."""
    if c.kind != "circle":
        return c
    path, _, _name = c.sub.rpartition(".")
    for entity in parts.entities(c.component, "face"):
        if entity.sub.rpartition(".")[0] != path or entity.shape.Surface.TypeId != "Part::GeomPlane":
            continue
        if any(e.isPartner(c.shape) for e in entity.shape.Edges):
            return connector(c.component, entity.sub, entity.shape)
    raise ToolError(
        "UNSUPPORTED_ENTITY",
        f"No flat face ends at {c.sub} of '{c.component.Label}'.",
        hint="Pick a flat face of that component instead of the circular edge.",
    )


def _choices(b: Builder, m: Mate) -> list:
    """Ways to build the mate, tried in order until FreeCAD's solver keeps the position."""
    kind = m.type
    if kind in ("coincident", "distance", "tangent", "cam"):
        return _offset_choices(b, m)
    if kind in ("parallel", "perpendicular"):
        x, y = m.connectors
        parallel = (kind == "parallel") != _mixed(m)
        return [lambda: b.joint("Parallel" if parallel else "Perpendicular", _side(x), _side(y))]
    if kind == "angle":
        x, y = m.connectors
        value = m.record["value"]
        if _mixed(m):
            value = 90.0 - value
        return [
            lambda v=v: b.joint("Angle", _side(x), _side(y), Angle=v) for v in (value, 180.0 - value, -value)
        ]
    return [lambda: _SPECIAL[kind](b, m)]


def _offset_choices(b: Builder, m: Mate) -> list:
    x, y = m.connectors
    value = m.record.get("value", 0.0) if m.type != "coincident" else 0.0
    if m.type == "coincident" and x.kind == y.kind == "circle":
        return [lambda: b.joint("Revolute", _side(x), _side(y))]
    if "plane" in (x.kind, y.kind):
        x, y = _flat_of(x), _flat_of(y)
    elif not value and "point" not in (x.kind, y.kind):
        return [lambda: b.joint("Cylindrical", _side(x), _side(y))]
    elif not value and x.kind == y.kind == "point":
        return [lambda: b.joint("Ball", _side(x), _side(y))]
    radii = sum(c.radius for c in (x, y) if c.kind != "plane")
    wanted = dict.fromkeys((value - radii, -value - radii))
    return [lambda d=d: b.joint("Distance", _side(x), _side(y), Distance=d) for d in wanted]


def _concentric_joint(b: Builder, m: Mate):
    x, y = m.connectors
    if x.kind == y.kind == "point":
        return b.joint("Ball", _side(x), _side(y))
    if "point" in (x.kind, y.kind):
        return b.joint("Distance", _side(x), _side(y), Distance=-(x.radius + y.radius))
    return b.joint("Cylindrical", _side(x), _side(y))


def _lock_joint(b: Builder, m: Mate):
    x, y = m.connectors
    point, direction = _world(x)
    frame = _frame(point, direction if direction is not None else (0, 0, 1))
    return b.joint("Fixed", _side(x, frame), _side(y, frame))


def _hinge_joint(b: Builder, m: Mate):
    shaft, hole, flat = m.connectors[:3]
    (point, axis), (level, normal) = _world(shaft), _world(flat)
    if abs(float(axis @ normal)) < 1e-6:
        raise ToolError("INVALID_PARAMETER", "The coincident faces of a hinge must be square to its axis.")
    centre = point + axis * float((level - point) @ normal) / float(axis @ normal)
    axis = normal
    options = m.record["options"]
    if len(m.connectors) != 6:
        frame = _frame(centre, axis)
        return b.joint("Revolute", _side(shaft, frame), _side(hole, frame))
    frames = [_frame(centre, axis, _world(c)[1]) for c in m.connectors[4:6]]
    if options.get("angle") is not None:
        return b.joint("Fixed", _side(shaft, frames[0]), _side(hole, frames[0]))
    limits = {}
    for key, name in (("min_angle", "AngleMin"), ("max_angle", "AngleMax")):
        if options.get(key) is not None:
            limits[name], limits[f"Enable{name}"] = options[key], True
    swap = b.held.get(hole.key) and not b.held.get(shaft.key)
    if swap and limits:  # the joint measures the other way round when its sides swap
        low, high = options.get("min_angle"), options.get("max_angle")
        limits = {}
        if high is not None:
            limits.update(AngleMin=-high, EnableAngleMin=True)
        if low is not None:
            limits.update(AngleMax=-low, EnableAngleMax=True)
    return b.joint("Revolute", _side(shaft, frames[0]), _side(hole, frames[1]), **limits)


def _center_joint(b: Builder, m: Mate):
    x, y = m.connectors
    point, normal = _world(y)
    frame = _frame(point, normal)
    kind = "Fixed" if m.record["options"].get("lock_rotation") else "Revolute"
    return b.joint(kind, _side(x, frame), _side(y, frame))


def _slot_joint(b: Builder, m: Mate):
    """The pin's axis stays in the slot's middle plane and square to it."""
    import numpy as np

    slot, pin = m.connectors
    frame = m.record["slot"]
    side = connector(slot.component, frame["side"], _element(slot.component, frame["side"]))
    offset = float((np.array(frame["centre"]) - side.point) @ side.direction)
    end = connector(slot.component, frame["end"], _element(slot.component, frame["end"]))
    main = b.joint("Parallel", _side(end), _side(pin))
    placed = []
    for distance in (offset - pin.radius, -offset - pin.radius):
        if placed:
            b.assembly.Document.removeObject(placed.pop().Name)
            b.joints.pop()
        placed.append(b.joint("Distance", _side(side), _side(pin), Distance=distance))
        if _keeps_position(b.assembly):
            break
    return main


def _width_joint(b: Builder, m: Mate):
    first, _second, tab = m.connectors[:3]
    if m.record["options"].get("free"):
        return b.joint("Parallel" if tab.kind == "plane" else "Perpendicular", _side(first), _side(tab))
    (pa, da), (pb, _db) = _world(first), _world(tab)
    offset = float((pb - pa) @ da)
    joint = b.joint("Distance", _side(first), _side(tab), Distance=offset - tab.radius)
    if not _keeps_position(b.assembly):
        joint.Distance = -offset - tab.radius
    return joint


def _gear_joint(b: Builder, m: Mate):
    x, y = m.connectors
    (pa, da), (pb, _db) = _world(x), _world(y)
    first, second = m.record["radii"]
    kind = "Belt" if m.record["options"].get("reverse") else "Gears"
    return b.joint(kind, _side(x, _frame(pa, da)), _side(y, _frame(pb, da)), Distance=first, Distance2=second)


def _slider_on(b: Builder, c: Connector, frame) -> None:
    """FreeCAD couples a sliding part only when it has a slider joint; give it a hidden one."""
    carrier = b.helper(frame, c.component)
    b.joint("Slider", _side(c, frame), (carrier, "", frame))


def _rack_joint(b: Builder, m: Mate):
    rack, pinion = m.connectors
    (pa, da), (pb, db) = _world(rack), _world(pinion)
    along = _frame(pa, da)
    _slider_on(b, rack, along)
    return b.joint(
        "RackPinion", _side(rack, along), _side(pinion, _frame(pb, db)), Distance=m.record["value"]
    )


def _screw_joint(b: Builder, m: Mate):
    nut, screw = m.connectors
    (pa, da), _screw_world = _world(nut), _world(screw)
    frame = _frame(pa, da)
    b.joint("Cylindrical", _side(nut, frame), _side(screw, frame))
    _slider_on(b, nut if b.held.get(nut.key) or not b.held.get(screw.key) else screw, frame)
    return b.joint("Screw", _side(nut, frame), _side(screw, frame), Distance=m.record["value"])


def _universal_joint(b: Builder, m: Mate):
    import numpy as np

    x, y = m.connectors
    (_pa, da), (_pb, db) = _world(x), _world(y)
    centre = np.array(m.record["centre"][0])
    pose = x.component.Placement
    point = _array(pose.multVec(app().Vector(*centre)))
    cross = np.cross(da, db)
    if np.linalg.norm(cross) < 1e-6:
        cross = np.cross(da, np.eye(3)[int(np.argmin(np.abs(da)))])
    first = _frame(point, cross)
    second = _frame(point, np.cross(db, cross))
    spider = b.helper(_frame(point, da), x.component)
    b.joint("Revolute", _side(x, first), (spider, "", first))
    return b.joint("Revolute", (spider, "", second), _side(y, second))


def _couple(b: Builder, x: Connector, y: Connector, da, db, ratio: float):
    """y travels ``ratio`` times as far along ``db`` as x does along ``da`` (via a hidden pinion)."""
    import numpy as np

    from .assemblies import grounded

    fixed = next(iter(grounded(b.assembly)), None)
    base = b.assembly.Document.getObject(fixed) if fixed else None
    if base is None:
        raise ToolError(
            "NO_FIXED_COMPONENT", "This mate needs a fixed component.", hint="Fix one: fixed=true."
        )
    axis = np.cross(da, db)
    if np.linalg.norm(axis) < 1e-6:
        axis = np.cross(da, np.eye(3)[int(np.argmin(np.abs(da)))])
    (pa, _), (pb, _) = _world(x), _world(y)
    hub = _frame(pa, axis)
    pinion = b.helper(hub, base)
    b.joint("Revolute", (base, "", hub), (pinion, "", hub))
    unit = 10.0
    for c, point, along, radius in (
        (x, pa, da, unit),
        (y, pb, db * (1 if ratio > 0 else -1), unit * abs(ratio)),
    ):
        frame = _frame(point, along)
        _slider_on(b, c, frame)
        joint = b.joint("RackPinion", _side(c, frame), (pinion, "", hub), Distance=radius)
    return joint


def _coupler_joint(b: Builder, m: Mate):
    x, y = m.connectors
    return _couple(b, x, y, _world(x)[1], _world(y)[1], m.record["ratio"])


def _symmetric_joint(b: Builder, m: Mate):
    import numpy as np

    x, y = m.connectors
    normal = np.array(m.record["plane"][1])
    held = [c.key in b.held and b.held[c.key] == "fixed" for c in (x, y)]
    if any(held):
        point, direction = _world(y)
        frame = _frame(point, direction if direction is not None else (0, 0, 1))
        return b.joint("Cylindrical" if y.kind != "plane" else "Distance", _side(x, frame), _side(y, frame))
    return _couple(b, x, y, normal, normal, -1.0)


_SPECIAL = {
    "concentric": _concentric_joint,
    "lock": _lock_joint,
    "hinge": _hinge_joint,
    "profile_center": _center_joint,
    "slot": _slot_joint,
    "width": _width_joint,
    "gear": _gear_joint,
    "rack_pinion": _rack_joint,
    "screw": _screw_joint,
    "universal_joint": _universal_joint,
    "linear_coupler": _coupler_joint,
    "symmetric": _symmetric_joint,
}


def _placements(assembly) -> dict:
    return {o.Name: o.Placement for o in assembly.Group if hasattr(o, "Placement")}


def _restore(assembly, saved: dict) -> None:
    for name, placement in saved.items():
        obj = assembly.Document.getObject(name)
        if obj is not None and not obj.Placement.isSame(placement, 1e-12):
            obj.Placement = placement


def _keeps_position(assembly, tolerance: float = 1e-4) -> bool:
    """Run FreeCAD's solver from a satisfied position; whether nothing moved."""
    saved = _placements(assembly)
    code = assembly.solve()
    names = {c.Name for c in parts.children(assembly)}
    kept = code == 0 and all(
        assembly.Document.getObject(n).Placement.isSame(p, tolerance) for n, p in saved.items() if n in names
    )
    _restore(assembly, {n: p for n, p in saved.items() if not kept or n in names})  # drop its rounding too
    return kept


# ---------------------------------------------------------------------------
# add_mate
# ---------------------------------------------------------------------------


def _prepare(kind: str, connectors: list[Connector], opts: dict, alignment: str, flip: bool, value) -> dict:
    record = {"type": kind, "alignment": alignment, "options": opts, "flip": flip}
    record["sign"] = ALIGNMENTS[alignment]
    if kind in ("distance", "angle"):
        if value is None:
            raise ToolError("MISSING_PARAMETER", f"A {kind} mate needs value.")
        record["value"] = -value if flip and kind == "distance" else value
        if kind == "angle" and not 0 <= abs(value) <= 180:
            raise ToolError(
                "INVALID_PARAMETER", "An angle mate takes 0 to 180 degrees.", hint="flip reverses it."
            )
        if kind == "angle":
            record["value"] = abs(value)
            record["flip"] = flip != (value < 0)
    elif kind in ("tangent", "cam"):
        record["value"] = _tangent_value(kind, connectors, flip)
    if kind in _NEEDS_DIRECTION and any(c.direction is None for c in connectors[:2]):
        raise ToolError(
            "UNSUPPORTED_ENTITY", f"A {kind} mate needs faces or edges with a direction, not a sphere."
        )
    if kind == "concentric" and any(c.kind == "plane" for c in connectors):
        raise ToolError(
            "UNSUPPORTED_ENTITY",
            "A concentric mate takes cylindrical, conical or spherical faces and circular edges, not a flat face.",
            hint="analyze_assembly(analysis_type='faces') marks the cylindrical ones.",
        )
    if kind in _CHECKS:
        _CHECKS[kind](record, connectors, opts)
    return record


_NEEDS_DIRECTION = {
    "parallel",
    "perpendicular",
    "angle",
    "gear",
    "rack_pinion",
    "screw",
    "universal_joint",
    "linear_coupler",
}


def _tangent_value(kind: str, connectors: list[Connector], flip: bool) -> float:
    a, b = connectors
    round_ones = [c for c in (a, b) if c.radius and c.kind != "circle"]
    if not round_ones:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY" if kind == "cam" else "UNSUPPORTED_ENTITY",
            "FreeCAD's assembly solver can only follow a cylindrical cam (an eccentric)."
            if kind == "cam"
            else "A tangent mate needs a cylindrical or spherical face.",
            hint="Use a round cam face, or place the follower with a distance mate per position."
            if kind == "cam"
            else "Two flat faces take a coincident mate.",
        )
    return _touching(a, b) * (-1 if flip and "plane" in (a.kind, b.kind) else 1)


def _need(connectors: list[Connector], kinds: tuple, what: str) -> None:
    for c in connectors:
        if c.kind not in kinds:
            raise ToolError("UNSUPPORTED_ENTITY", f"{what}; {c.sub} of '{c.component.Label}' is not.")


def _check_gear(record, connectors, opts) -> None:
    _need(connectors, ("axis", "circle"), "A gear mate takes round faces or circular edges")
    first, second = opts.get("ratio_numerator"), opts.get("ratio_denominator")
    if (first is None) != (second is None):
        raise ToolError("MISSING_PARAMETER", "Give both ratio_numerator and ratio_denominator, or neither.")
    if first is None:
        first, second = connectors[0].radius, connectors[1].radius
    if not (first and second and first > 0 and second > 0):
        raise ToolError(
            "MISSING_PARAMETER",
            "Give ratio_numerator and ratio_denominator: the entities have no radius to use.",
        )
    record["radii"] = [first, second]


def _check_rack(record, connectors, opts) -> None:
    rack, pinion = connectors
    if rack.radius or rack.kind == "circle":
        raise ToolError("INVALID_PARAMETER", "Give the straight rack edge first, then the pinion face.")
    diameter = opts.get("pitch_diameter") or 2 * pinion.radius
    if not diameter or diameter < 0:
        raise ToolError("MISSING_PARAMETER", "options.pitch_diameter must be a positive length.")
    record["value"] = diameter / 2 * (-1 if opts.get("reverse") else 1)


def _check_screw(record, connectors, opts) -> None:
    _need(connectors, ("axis", "circle"), "A screw mate takes round faces or circular edges")
    travel = opts.get("revolution_value", 1.0)
    if travel <= 0:
        raise ToolError(
            "INVALID_PARAMETER", "revolution_value is the travel per turn, above 0.", hint="Use reverse."
        )
    record["value"] = travel * (-1 if opts.get("reverse") else 1)


def _check_hinge(record, connectors, opts) -> None:
    if len(connectors) == 5:
        raise ToolError("INVALID_PARAMETER", "A hinge takes 4 entities, or 6 with the angle pair.")
    _need(connectors[:2], ("axis", "circle"), "The first hinge pair must be round")
    _need(connectors[2:], ("plane",), "The coincident and angle pairs of a hinge must be flat faces")
    if opts and len(connectors) != 6:
        raise ToolError(
            "MISSING_PARAMETER",
            f"options.{sorted(opts)[0]} needs the angle pair: two flat faces as entities 5 and 6.",
        )
    low, high = opts.get("min_angle"), opts.get("max_angle")
    if low is not None and high is not None and low > high:
        raise ToolError("INVALID_PARAMETER", "min_angle is above max_angle.")


def _check_center(record, connectors, opts) -> None:
    _need(connectors, ("plane", "circle"), "A profile center mate takes flat faces or circular edges")
    record["value"] = opts.get("offset", 0.0) * (-1 if opts.get("flip_dimension") else 1)


def _check_width(record, connectors, opts) -> None:
    import numpy as np

    if (
        sum(
            opts.get(k) is not None and opts.get(k) is not False
            for k in ("distance_from_end", "percent_from_end", "free")
        )
        > 1
    ):
        raise ToolError("INVALID_PARAMETER", "Give one of distance_from_end, percent_from_end or free.")
    first, second, *tab = connectors
    _need([first, second], ("plane",), "The groove faces of a width mate must be flat")
    if first.key != second.key or any(c.key != tab[0].key for c in tab):
        raise ToolError(
            "INVALID_PARAMETER", "Entities 1-2 belong to the groove part, the rest to the tab part."
        )
    if len(tab) == 2:
        _need(tab, ("plane",), "Two tab entities must both be flat faces")
    elif tab[0].kind not in ("axis", "circle"):
        raise ToolError("INVALID_PARAMETER", "A tab needs two flat faces, or one cylindrical face.")
    if abs(abs(float(first.direction @ second.direction)) - 1) > 1e-6:
        raise ToolError("INVALID_PARAMETER", "The groove faces are not parallel.")
    gap = abs(float((second.point - first.point) @ first.direction))
    half = (
        float(np.linalg.norm((tab[1].point - tab[0].point) @ tab[0].direction)) / 2
        if len(tab) == 2
        else tab[0].radius
    )
    if opts.get("distance_from_end") is not None:
        target = opts["distance_from_end"] + half
    elif opts.get("percent_from_end") is not None:
        target = gap * opts["percent_from_end"] / 100
    else:
        target = gap / 2
    record["target"] = gap - target if opts.get("flip_dimension") else target


def _check_slot(record, connectors, opts) -> None:
    """Find the slot's middle line from the picked face and its neighbours."""
    slot, pin = connectors
    _need([pin], ("axis", "circle"), "The second entity of a slot mate is the pin's round face")
    faces = parts.entities(slot.component, "face")
    path = slot.sub.rpartition(".")[0]
    near = [f for f in faces if f.sub.rpartition(".")[0] == path]

    def neighbours(shape):
        return [f for f in near if any(e.isPartner(x) for e in f.shape.Edges for x in shape.Edges)]

    ends = [slot] if slot.kind == "axis" else []
    sides = [slot] if slot.kind == "plane" else []
    for face in neighbours(slot.shape):
        kind = face.shape.Surface.TypeId
        if kind == "Part::GeomPlane" and slot.kind == "axis":
            c = connector(slot.component, face.sub, face.shape)
            if abs(float(c.direction @ slot.direction)) < 1e-6:
                sides.append(c)
        elif kind == "Part::GeomCylinder" and slot.kind == "plane":
            c = connector(slot.component, face.sub, face.shape)
            if abs(float(c.direction @ slot.direction)) < 1e-6 and c.concave:
                ends.append(c)
    if sides and len(ends) == 1:
        for face in neighbours(sides[0].shape):
            if face.sub != ends[0].sub and face.shape.Surface.TypeId == "Part::GeomCylinder":
                c = connector(slot.component, face.sub, face.shape)
                if c.concave and abs(float(c.direction @ sides[0].direction)) < 1e-6:
                    ends.append(c)
    if not sides or len(ends) < 2:
        raise ToolError(
            "UNSUPPORTED_ENTITY",
            f"{slot.sub} of '{slot.component.Label}' is not a side or end of a slot with two round ends.",
            hint="Pick a flat side face between the slot's two round ends.",
        )
    a, b = ends[:2]
    gap = b.point - a.point
    gap = gap - (gap @ a.direction) * a.direction
    length = float((gap @ gap) ** 0.5)
    record["slot"] = {
        "centre": list(a.point + gap / 2),
        "axis": list(a.direction),
        "along": list(gap / length),
        "half": length / 2,
        "side": sides[0].sub,
        "end": a.sub,
    }
    if opts.get("flip"):
        record["sign"] = -1 if record["sign"] >= 0 else 1


def _check_symmetric(record, connectors, opts) -> None:
    if not opts.get("plane"):
        raise ToolError(
            "MISSING_PARAMETER",
            "A symmetric mate needs options.plane.",
            hint='An assembly plane, e.g. "right".',
        )
    a, b = connectors
    if a.kind != b.kind or abs(a.radius - b.radius) > 1e-6:
        raise ToolError("UNSUPPORTED_ENTITY", "A symmetric mate takes two similar faces or edges.")


_CHECKS = {
    "gear": _check_gear,
    "rack_pinion": _check_rack,
    "screw": _check_screw,
    "hinge": _check_hinge,
    "profile_center": _check_center,
    "width": _check_width,
    "slot": _check_slot,
    "symmetric": _check_symmetric,
}


def _validate(mate_type: str, given: int, flip: bool, value, options, converter, unit) -> tuple[str, dict]:
    kind = one_of(mate_type, "mate_type", set(STANDARD) | ENGINE_TYPES)
    if kind == "path":
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            "FreeCAD's assembly solver has no joint that follows a curved path.",
            hint="A straight path is a concentric or slot mate; for a curve, place the component per position.",
        )
    spec = SPECS.get(kind)
    needed = spec.entities if spec else 2
    most = (spec.max_entities or needed) if spec else 2
    if not needed <= given <= most:
        count = str(needed) if needed == most else f"{needed} to {most}"
        roles = f": {spec.roles}" if spec else ""
        raise ToolError("INVALID_PARAMETER", f"A {kind} mate takes {count} entities{roles}; got {given}.")
    if spec is None:
        if options:
            raise ToolError(
                "INVALID_PARAMETER", f"A {kind} mate takes no options.", hint="Use value, flip, alignment."
            )
        if value is not None and kind not in ("distance", "angle"):
            raise ToolError("INVALID_PARAMETER", f"A {kind} mate takes no value.")
        return kind, {}
    if flip or value is not None:
        allowed = ", ".join(spec.options) or "none"
        raise ToolError(
            "INVALID_PARAMETER",
            f"A {kind} mate takes options, not value or flip.",
            hint=f"Options: {allowed}.",
        )
    allowed = {k: kind_ for k, (_prop, kind_) in spec.options.items()}
    return kind, parse_options(options, allowed, f"a {kind} mate", converter, unit)


def add_mate(
    session,
    mate_type: str,
    entity_a,
    entity_b,
    *,
    alignment: str = "closest",
    flip: bool = False,
    value=None,
    entities=None,
    options=None,
    unit=None,
    converter=None,
) -> dict:
    from .assemblies import assembly_of
    from .exploded import collapse

    doc, assembly = assembly_of(session)
    collapse(assembly)
    given = [e for e in (entity_a, entity_b) if e] + list(entities or [])
    kind, opts = _validate(mate_type, len(given), flip, value, options, converter, unit)
    side = one_of(alignment, "alignment", set(ALIGNMENTS))
    if value is not None:
        value = float(value) if kind == "angle" else converter.to_mm(float(value), unit)
    doc.recompute()
    picked = [parts.pick(assembly, e, session.config.precision) for e in given]
    connectors = [connector(p.component, p.sub, p.shape) for p in picked]
    if len({c.key for c in connectors}) < 2:
        raise ToolError("INVALID_PARAMETER", "A mate joins two different components.")
    if kind == "slot" and connectors[0].kind in ("axis", "circle") and not connectors[0].concave:
        picked, connectors = picked[::-1], connectors[::-1]  # the pin was named first
    record = _prepare(kind, connectors, opts, side, flip, value)
    if kind == "symmetric":
        record["plane"] = _plane(session, doc, opts["plane"])
    new = Mate(record, connectors)
    situation = Situation(assembly)
    solved = _solve(situation, new)
    situation.apply(solved)
    _freeze(new, solved)
    joint, code = _build(assembly, situation, new)
    joint.Label = _next_label(doc, kind)
    _record(joint, new, picked)
    doc.recompute()
    return _report(session, assembly, situation, new, joint, picked, code)


def _plane(session, doc, name: str) -> list:
    from . import refgeom

    origin, normal = refgeom.resolve(session, doc, name, None, None).plane()
    return [list(_array(origin)), list(_array(normal))]


def _solve(situation: Situation, new: Mate) -> dict:
    keys = _keys(new)
    if new.type == "lock":
        poses = situation.poses
        new.record["pose"] = (_inverse(poses[keys[0]]) @ poses[keys[1]]).tolist()
        return poses
    if new.type in ("joint", "linear_coupler") or _ERRORS[new.type] is _none:
        return situation.poses
    if new.type == "universal_joint":
        new.record["centre"] = _joint_centre(*new.connectors, situation.poses)
    if all(k in situation.fixed for k in keys):
        new.settle(situation.poses)
        if new.satisfied(situation.poses, situation.scale):
            return situation.poses
        raise ToolError(
            "MATE_ERROR", "Both components are fixed.", hint="Insert one of them with fixed=false."
        )
    solved = position(situation, new)
    if solved is not None:
        return solved
    raise ToolError(
        "MATE_ERROR",
        f"This {new.type} mate cannot be met together with the mates already there; nothing was changed.",
        hint="Check the entity numbers and the alignment (aligned or anti_aligned), or remove a conflicting mate.",
        details={
            "components": [situation.components[k].Label for k in keys],
            "existing_mates": [
                m.joint.Label for m in situation.mates if m.joint is not None and set(_keys(m)) & set(keys)
            ][:20],
        },
    )


def _freeze(new: Mate, poses: dict) -> None:
    """Record what later checks compare against, once the position is known."""

    keys = _keys(new)
    if new.type == "profile_center" and new.record["options"].get("lock_rotation"):
        new.record["pose"] = (_inverse(poses[keys[0]]) @ poses[keys[1]]).tolist()
    if new.type == "linear_coupler":
        options = new.record["options"]
        ratio = options.get("ratio_denominator", 1.0) / options.get("ratio_numerator", 1.0)
        new.record["ratio"] = -ratio if options.get("reverse") else ratio
        new.record["travel"] = [
            [list(direction), float(point @ direction)]
            for point, direction in (c.world(poses) for c in new.connectors)
        ]


def _joint_centre(a: Connector, b: Connector, poses: dict) -> list:
    """Where two shafts meet, in each one's own frame: their axes' closest approach."""
    import numpy as np

    (pa, da), (pb, db) = a.world(poses), b.world(poses)
    cross = np.cross(da, db)
    size = float(cross @ cross)
    if size > 1e-4:
        gap = pb - pa
        on_a = pa + da * float(np.cross(gap, db) @ cross) / size
        on_b = pb + db * float(np.cross(gap, da) @ cross) / size
    else:  # parallel shafts meet end to end
        ends = [
            [c.world(poses)[0] + d * side * _half_length(c) for side in (-1, 1)]
            for c, d in ((a, da), (b, db))
        ]
        on_a, on_b = min(
            ((x, y) for x in ends[0] for y in ends[1]), key=lambda pair: np.linalg.norm(pair[0] - pair[1])
        )
    return [list(poses[c.key][:3, :3].T @ (p - poses[c.key][:3, 3])) for c, p in ((a, on_a), (b, on_b))]


def _half_length(c: Connector) -> float:
    along = [float(_array(v.Point) @ c.direction) for v in c.shape.Vertexes]
    return (max(along) - min(along)) / 2 if along else 0.0


def _build(assembly, situation: Situation, new: Mate) -> tuple:
    groups = situation.groups()
    held = {n: "fixed" if n in situation.fixed else situation.held(n, groups) for n in situation.components}
    builder = Builder(assembly, held)
    code = None
    choices = _choices(builder, new)
    for number, choice in enumerate(choices, start=1):
        joint = choice()
        if _keeps_position(assembly):
            code = 0
            break
        if number < len(choices):
            builder.remove()
    if code is None:
        code = assembly.solve()
    new.record["helpers"] = builder.helpers
    extra = [j for j in builder.joints if j is not joint]
    for other in extra:
        mark_helper(other)
    new.record["joints"] = [j.Name for j in extra]
    new.joint = joint
    return joint, code


def _record(joint, new: Mate, picked: list) -> None:
    joint.addProperty(
        "App::PropertyString", "McpMate", "MCP", "What this mate is, as recorded by FreeCAD MCP"
    )
    joint.setEditorMode("McpMate", 2)
    joint.addProperty("App::PropertyXLinkSubList", "McpEntities", "MCP", "Faces and edges this mate holds")
    joint.setEditorMode("McpEntities", 2)
    joint.McpEntities = [(p.component, (p.sub,)) for p in picked]
    stored = [
        (c.Name, sub) for c, subs in joint.McpEntities for sub in subs
    ]  # FreeCAD groups them by component
    new.record["order"] = [stored.index((p.component.Name, p.sub)) for p in picked]
    joint.McpMate = json.dumps(new.record, separators=(",", ":"))


def _next_label(doc, kind: str) -> str:
    stem = "".join(word.capitalize() for word in kind.split("_"))
    number = 1
    while doc.getObjectsByLabel(f"{stem}{number}"):
        number += 1
    return f"{stem}{number}"


def _report(session, assembly, situation: Situation, new: Mate, joint, picked: list, code: int) -> dict:
    after = Situation(assembly)
    after.settle(after.poses)
    failed = [m.joint.Label for m in after.mates if not m.satisfied(after.poses, after.scale)]
    if failed or after.broken:
        raise ToolError(
            "MATE_ERROR",
            f"The mate was added but {', '.join(failed) or 'a reference'} is no longer satisfied; nothing was changed.",
            hint="Check the entity numbers and alignment.",
            details={"solver": _SOLVER_CODES.get(code, code)},
        )
    out = {
        "mate": joint.Label,
        "mate_type": new.type,
        "status": "ok",
        "alignment": "aligned" if new.sign > 0 else "anti_aligned",
        "entities": [
            {"component": p.component.Label, "kind": "edge" if "Edge" in p.sub else "face", "index": p.index}
            for p in picked
        ],
        "transforms": {
            after.components[k].Label: parts.transform_of(after.components[k], session.config.precision)
            for k in _keys(new)
        },
    }
    if new.record.get("value") is not None and new.type in ("distance", "angle"):
        out["value"] = new.record["value"]
        out["unit"] = "deg" if new.type == "angle" else "mm"
    moving = [k for k in _keys(new) if k not in after.fixed]
    out["free_motions"] = {after.components[k].Label: _freedoms(after, k) for k in moving}
    warnings = []
    if not after.fixed:
        warnings.append(
            "No component is fixed, so FreeCAD's solver stays idle. Insert the base with fixed=true."
        )
    elif code != 0:
        warnings.append(
            f"The position is right, but FreeCAD's solver reports: {_SOLVER_CODES.get(code, code)}."
        )
    if new.type == "width" and new.record["options"].get("free"):
        warnings.append(
            "FreeCAD keeps the tab parallel to the groove but does not stop it at the groove walls."
        )
    if warnings:
        out["warnings"] = warnings
    return out


def _freedoms(situation: Situation, name: str) -> int:
    mates = [m for m in situation.mates if name in _keys(m)]
    return situation.problem(mates, [name], situation.poses).freedoms()


# ---------------------------------------------------------------------------
# reading, diagnosing, editing
# ---------------------------------------------------------------------------


def list_mates(session, assembly, component=None) -> dict:
    wanted = parts.require(assembly, component).Name if component else None
    out = [
        describe(joint)
        for joint in joints_of(assembly)
        if wanted is None or any(c.Name == wanted for c, _sub in _held_by(joint))
    ]
    return {"mate_count": len(out), "mates": out, "unit": "mm, degrees"}


def renew_references(assembly, component) -> None:
    """Point the mates of ``component`` at the same element numbers of its new shape.

    FreeCAD remembers how a face came about; another configuration is another shape to it, and
    without this it reports every reference as broken.
    """
    inside = {component.Name, *(leaf.Name for _path, leaf in parts.leaves(component))}
    for joint in joints_of(assembly):
        entities = getattr(joint, "McpEntities", None)
        if entities and any(c.Name in inside for c, _subs in entities):
            joint.McpEntities = [(c, tuple(subs)) for c, subs in entities]
        for name in ("Reference1", "Reference2"):
            reference = getattr(joint, name)
            if reference and reference[0] is not None and reference[0].Name in inside:
                setattr(joint, name, [reference[0], [sub.lstrip("?") for sub in reference[1]]])


def _held_by(joint) -> list[tuple]:
    """``(component, element)`` pairs of a mate, in the order they were given."""
    if not getattr(joint, "McpMate", ""):
        return [(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2) if ref and ref[0]]
    stored = [(c, s) for c, subs in joint.McpEntities for s in subs]
    return [stored[i] for i in json.loads(joint.McpMate)["order"]]


def describe(joint) -> dict:
    raw = getattr(joint, "McpMate", "")
    record = json.loads(raw) if raw else {"type": joint.JointType.lower()}
    entry = {"name": joint.Label, "type": record["type"]}
    if raw:
        entry["alignment"] = record["alignment"]
    entry["entities"] = [{"component": c.Label, "element": s} for c, s in _held_by(joint)]
    if record["type"] in ("distance", "angle"):
        entry["value"] = given_value(record)
    if record.get("flip"):
        entry["flip"] = True
    if record.get("options"):
        entry["options"] = record["options"]
    if joint.Suppressed:
        entry["suppressed"] = True
    return entry


def given_value(record: dict) -> float:
    """The value as it was asked for (a flipped distance is stored negative)."""
    return -record["value"] if record.get("flip") and record["type"] == "distance" else record["value"]


def modify(session, joint, changes: dict, unit, converter) -> dict:
    """Rebuild a mate with some settings changed: value, flip, alignment or any of its options."""
    raw = getattr(joint, "McpMate", "")
    if not raw:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"'{joint.Label}' was made in FreeCAD's window.",
            hint="Delete it and add it again with add_mate, or edit it in FreeCAD.",
        )
    record = json.loads(raw)
    options = dict(record["options"])
    settings = {"alignment": record["alignment"], "flip": record["flip"], "value": None}
    if record["type"] in ("distance", "angle"):
        settings["value"] = given_value(record)
    known = SPECS[record["type"]].options if record["type"] in SPECS else {}
    lengths = {k for k, (_prop, kind) in known.items() if kind == "length"}
    for key, value in changes.items():
        if key in settings:
            settings[key] = (
                converter.to_mm(value, unit) if key == "value" and record["type"] == "distance" else value
            )
        elif key in known:
            options[key] = converter.to_mm(value, unit) if key in lengths and value is not None else value
        else:
            allowed = ["alignment", "flip", *(["value"] if settings["value"] is not None else []), *known]
            raise ToolError(
                "INVALID_PARAMETER", f"A {record['type']} mate has no '{key}'.", hint=", ".join(allowed)
            )
    entities = [_entity_of(c, sub) for c, sub in _held_by(joint)]
    label = joint.Label
    delete(joint)
    result = add_mate(
        session, record["type"], entities[0], entities[1], entities=entities[2:], options=options or None,
        unit="mm", converter=converter, **settings,
    )  # fmt: skip
    session.active_doc().getObjectsByLabel(result["mate"])[0].Label = label
    result["mate"] = label
    return result


def _entity_of(component, sub: str) -> dict:
    noun = "edge" if "Edge" in sub else "face"
    index = next(e.index for e in parts.entities(component, noun) if e.sub == sub)
    return {"component": component.Label, "kind": noun, "index": index}


def diagnostics(session, assembly) -> dict:
    """Each mate measured on the geometry, redundant ones, and what can still move."""
    from ..mate_solver import rank

    saved = _placements(assembly)
    code = assembly.solve()
    _restore(assembly, saved)
    situation = Situation(assembly)
    situation.settle(situation.poses)
    out, stack, reached = [], [], 0
    moving = [n for n in situation.components if n not in situation.fixed]
    for mate in situation.mates:
        entry = {"name": mate.joint.Label, "type": mate.type, "status": "ok"}
        errors = mate.errors(situation.poses, situation.scale)
        worst = max((abs(e) for e in errors), default=0.0)
        if worst > _SATISFIED:
            entry.update(status="error", error="NotSatisfied", off_by=round(worst, 4))
        elif errors and moving:
            stack.append(mate)
            problem = situation.problem(stack, moving, situation.poses)
            now = rank(problem.jacobian(situation.poses, problem._errors(situation.poses)))
            if now == reached:
                entry.update(status="redundant", note="Adds nothing the earlier mates do not already hold.")
            reached = now
        out.append(entry)
    out += [{"name": j.Label, "status": "error", "error": "LostReference"} for j in situation.broken]
    out += [{"name": j.Label, "status": "suppressed"} for j in joints_of(assembly) if j.Suppressed]
    return {
        "mate_count": len(out),
        "mates": out,
        "error_count": sum(m["status"] == "error" for m in out),
        "solver": _SOLVER_CODES.get(code, str(code)),
        "free_motions": {situation.components[n].Label: _freedoms(situation, n) for n in moving},
        "assembly_free_motions": 6 * len(moving) - reached,
    }


def is_mate(obj) -> bool:
    return hasattr(obj, "JointType") and hasattr(obj, "Reference1")


def companions(joint) -> list:
    """Hidden joints and helper parts that exist only for this mate."""
    record = json.loads(getattr(joint, "McpMate", "") or "{}")
    names = [*record.get("joints", []), *(h["name"] for h in record.get("helpers", []))]
    return [o for o in (joint.Document.getObject(n) for n in names) if o is not None]


def delete(joint) -> None:
    doc = joint.Document
    extra = companions(joint)
    doc.removeObject(joint.Name)
    for obj in extra:
        _remove(doc, obj)


def suppress(joint, state: bool) -> None:
    for obj in (joint, *companions(joint)):
        if "Suppressed" in obj.PropertiesList:
            obj.Suppressed = state


def delete_component(assembly, component) -> list[str]:
    """Remove a component with the mates that hold it; returns the mates' names."""
    from .assemblies import grounded

    gone = []
    for joint in joints_of(assembly):
        mate = read(assembly, joint)
        if mate is not None and component.Name in _keys(mate):
            gone.append(joint.Label)
            delete(joint)
    fixed = grounded(assembly).get(component.Name)
    if fixed is not None:
        assembly.Document.removeObject(fixed.Name)
    _remove(assembly.Document, component)
    return gone
