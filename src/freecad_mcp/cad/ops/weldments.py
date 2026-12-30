"""Weldments: structural members, trims, end caps, gussets and weld beads.

FreeCAD has no weldment feature, so members are computed here from its profile table and
kept as one object per call, one solid per member. ``Members`` on that object records each
solid's profile and axis: trims and cut lists read it.
"""

from __future__ import annotations

import json
import math
import os

from ...util.result import ToolError, one_of, require_positive
from .. import selection
from ..session import app, hide, mark_helper, vector
from . import profiles as catalog
from . import sketches

CORNER_TREATMENTS = ("none", "end_miter", "end_butt1", "end_butt2")
TRIM_TYPES = ("end_trim", "end_miter", "end_butt1", "end_butt2")
GUSSET_PROFILES = ("triangular", "polygonal")
GUSSET_SIDES = ("left", "both", "right")
GUSSET_LOCATIONS = ("mid_point", "start", "end")
END_CAP_DIRECTIONS = ("outward", "inward")
WELD_SIDES = ("selected", "both")

_SAME = 1e-5


def _fail(message: str, hint: str = "") -> ToolError:
    return ToolError("WELDMENT_FAILED", message, hint=hint)


def profiles(session, standard=None, profile_type=None) -> dict:
    return catalog.browse(session, standard, profile_type)


# ---------------------------------------------------------------------------
# members
# ---------------------------------------------------------------------------


class Member:
    """One straight or curved member: its solid, and the axis it runs along."""

    def __init__(self, solid, start, end, profile: str, straight: bool = True):
        self.solid, self.start, self.end = solid, start, end
        self.profile, self.straight = profile, straight

    @property
    def along(self):
        return (self.end - self.start).normalize()

    def far_from(self, point):
        """The axis end away from ``point``, and the direction from it towards ``point``'s side."""
        if self.start.distanceToPoint(point) >= self.end.distanceToPoint(point):
            return self.start, self.along
        return self.end, self.along * -1

    def grown(self, point, reach: float):
        """The solid with a full, square section carried ``reach`` past ``point``."""
        import Part

        far, out = self.far_from(point)
        middle = (self.start + self.end) * 0.5
        wires = self.solid.slice(out, middle.dot(out))
        if not wires:
            raise _fail("The member has no section to extend.")
        section = Part.makeFace(wires, "Part::FaceMakerBullseye")
        size = self.solid.BoundBox.DiagonalLength * 2 + reach
        keep = _half_space(middle, out * -1, size).common(self.solid)
        run = max((point - middle).dot(out), 0.0) + reach
        return keep.fuse(section.extrude(out * run)).removeSplitter()

    def cut_at(self, solid, plane_point, towards_far):
        """``solid`` on the far side of a plane; ``towards_far`` is its normal."""
        size = solid.BoundBox.DiagonalLength * 3
        kept = solid.common(_half_space(plane_point, towards_far, size)).Solids
        if not kept:
            raise _fail(
                "Trimming leaves nothing of the member.", "Check the corner treatment or the boundary."
            )
        self.solid = max(kept, key=lambda s: s.Volume)

    @property
    def length(self) -> float:
        if not self.straight:
            return self.start.distanceToPoint(self.end)
        reach = [v.Point.dot(self.along) for v in self.solid.Vertexes]
        return max(reach) - min(reach)

    def record(self) -> dict:
        return {
            "profile": self.profile,
            "start": [round(c, 9) for c in self.start],
            "end": [round(c, 9) for c in self.end],
            "straight": self.straight,
        }


def _half_space(point, normal, size: float):
    """A block filling the side of the plane that ``normal`` points into."""
    import Part

    block = Part.makeBox(size * 2, size * 2, size * 2, app().Vector(-size, -size, 0))
    block.Placement = app().Placement(point, app().Rotation(app().Vector(0, 0, 1), normal))
    return block


def _placed_section(face, edge, start, rotation: float, mirror):
    fc = app()
    first, last = edge.ParameterRange
    at_start = edge.valueAt(first).distanceToPoint(start) < edge.valueAt(last).distanceToPoint(start)
    tangent = edge.tangentAt(first) if at_start else edge.tangentAt(last) * -1
    section = face.copy()
    if mirror:
        section = section.mirror(
            fc.Vector(), fc.Vector(1, 0, 0) if mirror == "horizontal" else fc.Vector(0, 1, 0)
        )
    turn = sketches.frame_for(tangent).Rotation.multiply(
        fc.Rotation(fc.Vector(0, 0, 1), float(rotation or 0))
    )
    section.transformShape(fc.Placement(start, turn).toMatrix(), True)
    return section, tangent


def _build(face, edge, start, rotation, mirror, profile: str) -> Member:
    import Part

    ends = [edge.valueAt(p) for p in edge.ParameterRange]
    end = ends[1] if ends[0].distanceToPoint(start) < ends[1].distanceToPoint(start) else ends[0]
    section, tangent = _placed_section(face, edge, start, rotation, mirror)
    if edge.Curve.TypeId in ("Part::GeomLine", "Part::GeomLineSegment"):
        return Member(section.extrude(tangent * edge.Length), start, end, profile)
    path = Part.Wire([edge])
    outer = path.makePipeShell([section.OuterWire], True, False)
    solid = Part.Solid(outer) if outer.ShapeType != "Solid" else outer
    for wire in section.Wires:
        if not wire.isSame(section.OuterWire):
            bore = path.makePipeShell([wire], True, False)
            solid = solid.cut(bore)
    return Member(solid.Solids[0], start, end, profile, straight=False)


def _closest(a: Member, b: Member):
    """Where the two axis lines (extended) come closest: the corner point."""
    u, v, w = a.along, b.along, a.start - b.start
    uv = u.dot(v)
    base = 1 - uv * uv
    if base < 1e-9:
        return None
    s = (uv * v.dot(w) - u.dot(w)) / base
    t = (v.dot(w) - uv * u.dot(w)) / base
    return (a.start + u * s + b.start + v * t) * 0.5


def _half_depth(member: Member, direction, corner) -> float:
    """How far the member's section reaches from its axis along ``direction``."""
    across = direction - member.along * direction.dot(member.along)
    if across.Length < _SAME:
        return 0.0
    middle = (member.start + member.end) * 0.5
    wires = member.solid.slice(member.along, middle.dot(member.along))
    unit = across.normalize()
    return max((v.Point - middle).dot(unit) for w in wires for v in _dense(w)) / max(
        unit.dot(direction), 1e-6
    )


def _dense(wire):
    import Part

    return [Part.Vertex(p) for p in wire.discretize(48)] + wire.Vertexes


def join(a: Member, b: Member, treatment: str, gap: float) -> None:
    """Fit two members at their corner: mitred, or one butting against the other."""
    corner = _closest(a, b)
    if corner is None:
        return  # in line with each other: nothing to fit
    far_a, out_a = a.far_from(corner)
    far_b, out_b = b.far_from(corner)
    size = max(a.solid.BoundBox.DiagonalLength, b.solid.BoundBox.DiagonalLength)
    if treatment == "end_miter":
        normal = (out_a - out_b).normalize()
        reach = size * 0.5
        grown_a, grown_b = a.grown(corner, reach), b.grown(corner, reach)
        a.cut_at(grown_a, corner - normal * (gap / 2), normal * -1)
        b.cut_at(grown_b, corner + normal * (gap / 2), normal)
        return
    through, butting = (a, b) if treatment == "end_butt1" else (b, a)
    out_through = out_a if treatment == "end_butt1" else out_b
    out_butting = out_b if treatment == "end_butt1" else out_a
    past = _half_depth(butting, out_through, corner)
    grown = through.grown(corner, past + size)
    through.cut_at(grown, corner + out_through * past, out_through * -1)
    side = _half_depth(through, out_butting * -1, corner)
    # The butting member stops at the near side of the one running through.
    normal = out_butting - through.along * out_butting.dot(through.along)
    normal.normalize()
    near = corner - normal * (_half_depth(through, normal * -1, corner) + gap) if side else corner
    butting.cut_at(butting.grown(corner, size), near, normal * -1)


def _members_object(doc, label: str, members: list[Member], sources=()):
    import Part

    result = doc.addObject("Part::Feature", label)
    result.Shape = Part.makeCompound([m.solid for m in members])
    result.addProperty(
        "App::PropertyString", "Members", "Weldment", "Profile and axis of each solid, as JSON", 1
    )
    result.Members = json.dumps([m.record() for m in members])
    if sources:
        result.addProperty("App::PropertyLinkList", "MadeFrom", "Weldment", "What this was computed from")
        result.MadeFrom = list(sources)
        for source in sources:
            hide(source)
    return result


def members_of(obj) -> list[Member]:
    """The members of a weldment object; any other solid is read as one along its longest side."""
    solids = obj.Shape.Solids
    if "Members" in obj.PropertiesList:
        records = json.loads(obj.Members)
        if len(records) == len(solids):
            return [
                Member(s, vector(r["start"]), vector(r["end"]), r["profile"], r["straight"])
                for s, r in zip(solids, records)
            ]
    return [_guess(solid, obj.Label) for solid in solids]


def _guess(solid, label: str) -> Member:
    longest = max(
        (e for e in solid.Edges if e.Curve.TypeId.startswith("Part::GeomLine")),
        key=lambda e: e.Length,
        default=None,
    )
    if longest is None:
        raise ToolError("INVALID_PARAMETER", f"'{label}' is not a straight member.")
    along = (longest.valueAt(longest.LastParameter) - longest.valueAt(longest.FirstParameter)).normalize()
    centre = solid.CenterOfMass
    reach = [(v.Point - centre).dot(along) for v in solid.Vertexes]
    return Member(solid, centre + along * min(reach), centre + along * max(reach), label)


def cut_list(doc) -> list[dict]:
    """Every member grouped by profile and length, for tables and mass reports."""
    rows: dict = {}
    for obj in selection.results(doc, sheets=False):
        if "Members" not in obj.PropertiesList:
            continue
        for member in members_of(obj):
            key = (member.profile, round(member.length, 3))
            row = rows.setdefault(key, {"profile": key[0], "length_mm": key[1], "quantity": 0})
            row["quantity"] += 1
    return [rows[k] for k in sorted(rows, key=str)]


# ---------------------------------------------------------------------------
# structural members
# ---------------------------------------------------------------------------


def _ordered(edges: list) -> list[tuple]:
    """``(edge, start point)`` in the order the segments follow each other."""
    import Part

    out = []
    for chain in Part.sortEdges(edges):
        for edge in chain:
            start = edge.valueAt(edge.FirstParameter if edge.Orientation == "Forward" else edge.LastParameter)
            out.append((edge, start))
    return out


def create_structural_member(
    session,
    groups: list,
    *,
    standard=None,
    profile_type=None,
    size=None,
    profile_file=None,
    transfer_material=None,
    rotation=None,
    mirror=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    sketches.exit_sketch(session)
    if not groups:
        raise ToolError("MISSING_PARAMETER", "groups needs at least one group of sketch segments.")
    if profile_file:
        face = catalog.section_from_file(str(profile_file))
        profile = {"name": os.path.splitext(os.path.basename(str(profile_file)))[0]}
    elif standard and profile_type and size:
        profile = catalog.resolve(standard, profile_type, size)
        face = catalog.section_face(profile)
    else:
        raise ToolError(
            "MISSING_PARAMETER",
            "A structural member needs a profile.",
            hint="Pass standard + profile_type + size (browse_weldment_profiles lists them), or profile_file.",
        )
    members: list[Member] = []
    for group in groups:
        members += _group(doc, group, face, profile["name"], rotation, mirror, unit, converter)
    result = _members_object(doc, "Structural_Member", members)
    doc.recompute()
    out = {
        "feature": result.Label,
        "profile": profile["name"],
        "section_area_mm2": round(face.Area, 6),
        "members": [{"length_mm": round(m.length, 6)} for m in members],
    }
    if profile.get("custom"):
        out["note"] = "This size is not in the catalog; it was made from the dimensions given."
    return {**out, "body": selection.body_summary(doc)}


def _group(doc, group: dict, face, name: str, rotation, mirror, unit, converter) -> list[Member]:
    sketch = sketches.find_object(doc, group["sketch"])
    if sketch is None:
        raise ToolError("SKETCH_NOT_FOUND", f"There is no sketch named '{group['sketch']}'.")
    known = dict(sketches.segments(sketch))
    edges = [known[n] for n in group["segments"] if n in known]
    if not edges:
        raise ToolError("EMPTY_SKETCH", f"'{group['sketch']}' has no such segments.")
    turn = group.get("rotation") if group.get("rotation") is not None else rotation
    flip = group.get("mirror") or mirror
    ordered = _ordered(edges)
    members = [_build(face, edge, start, turn, flip, name) for edge, start in ordered]
    treatment = one_of(group.get("corner_treatment") or "none", "corner_treatment", set(CORNER_TREATMENTS))
    if treatment != "none":
        gap = converter.to_mm(group["gap"], unit) if group.get("gap") else 0.0
        _treat_corners(members, treatment, gap)
        if group.get("merge_miter") and treatment == "end_miter":
            members = _merged(members)
    hide(sketch)
    return members


def _treat_corners(members: list[Member], treatment: str, gap: float) -> None:
    pairs = [(a, b) for i, a in enumerate(members) for b in members[i + 1 :] if a.straight and b.straight]
    for a, b in pairs:
        ends = [(p, q) for p in (a.start, a.end) for q in (b.start, b.end)]
        if any(p.distanceToPoint(q) < _SAME for p, q in ends):
            join(a, b, treatment, gap)


def _merged(members: list[Member]) -> list[Member]:
    whole = members[0].solid.multiFuse([m.solid for m in members[1:]]).removeSplitter()
    return [
        Member(s, members[0].start, members[-1].end, members[0].profile, straight=False) for s in whole.Solids
    ]


# ---------------------------------------------------------------------------
# trim / extend
# ---------------------------------------------------------------------------


def _picked(doc, numbers) -> list[tuple]:
    """``(object, position of the solid in it)`` for body numbers."""
    pool = selection.bodies(doc)
    out = []
    for number in numbers or ():
        entity = selection.by_index(pool, number, "body")
        if entity.shape.ShapeType != "Solid":
            raise ToolError("INVALID_PARAMETER", f"Body {number} is a surface, not a member.")
        out.append((entity.obj, int(entity.sub[5:] or 1) - 1 if entity.sub else 0))
    return out


def trim_extend(
    session,
    trim_type: str,
    bodies: list,
    *,
    boundary_bodies=None,
    boundary_faces=None,
    allow_extension: bool = True,
    gap=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    kind = one_of(trim_type, "trim_type", set(TRIM_TYPES))
    space = converter.to_mm(gap, unit) if gap else 0.0
    if not boundary_bodies and not boundary_faces:
        raise ToolError("MISSING_PARAMETER", "A trim needs boundary bodies or faces.")
    picked = list(_picked(doc, bodies))
    limits = [p for p in _picked(doc, boundary_bodies) if p not in picked]
    owners = {obj.Name: obj for obj, _ in picked + (limits if kind != "end_trim" else [])}
    members = {name: members_of(obj) for name, obj in owners.items()}
    trimmed = 0
    if boundary_faces:
        if kind != "end_trim":
            raise ToolError(
                "INVALID_PARAMETER", f"{kind} joins two members; give boundary bodies, not faces."
            )
        faces = [selection.by_index(selection.faces(doc), i, "face").shape for i in boundary_faces]
        for obj, i in picked:
            for face in faces:
                _trim_to_plane(members[obj.Name][i], face, space, allow_extension)
            trimmed += 1
    else:
        if not limits:
            raise ToolError("INVALID_PARAMETER", "The boundary is the same body as the one to trim.")
        for obj, i in picked:
            member = members[obj.Name][i]
            if kind == "end_trim":
                shapes = [other.Shape.Solids[j] for other, j in limits]
                _trim_to_bodies(member, shapes, space, allow_extension)
            else:
                for other, j in limits:
                    join(member, members[other.Name][j], kind, space)
            trimmed += 1
    made = [
        _members_object(doc, _relabel(obj.Label, "Trimmed"), members[name], [obj])
        for name, obj in owners.items()
    ]
    doc.recompute()
    return {
        "feature": made[0].Label,
        **({"features": [m.Label for m in made]} if len(made) > 1 else {}),
        "trim_type": kind,
        "trimmed": trimmed,
        "body": selection.body_summary(doc),
    }


def _relabel(label: str, suffix: str) -> str:
    return f"{label.split('_' + suffix)[0]}_{suffix}"


def _trim_to_plane(member: Member, face, gap: float, extend: bool) -> None:
    if face.Surface.TypeId != "Part::GeomPlane":
        raise ToolError("FACE_NOT_PLANAR", "A boundary face must be flat.")
    centre = face.CenterOfMass
    normal = selection.normal_at(face, centre)
    slope = member.along.dot(normal)
    if abs(slope) < 1e-6:
        raise ToolError("INVALID_PARAMETER", "The member runs parallel to that face, so it never meets it.")
    hit = member.start + member.along * ((centre - member.start).dot(normal) / slope)
    far, out = member.far_from(hit)
    side = normal if (far - centre).dot(normal) > 0 else normal * -1
    solid = member.grown(hit, member.solid.BoundBox.DiagonalLength) if extend else member.solid
    member.cut_at(solid, centre + side * gap, side)


def _trim_to_bodies(member: Member, boundaries: list, gap: float, extend: bool) -> None:
    """End the member where it first meets one of ``boundaries``; those it never meets are ignored."""
    import Part

    axis = Part.makeLine(member.start - member.along * 1e4, member.end + member.along * 1e4)
    middle = Part.Vertex((member.start + member.end) * 0.5)

    def distance(boundary) -> tuple:
        apart, pairs, _ = boundary.distToShape(axis)
        return round(apart, 3), middle.distToShape(Part.Vertex(pairs[0][0]))[0], pairs[0][0]

    found = sorted(((*distance(b), n) for n, b in enumerate(boundaries)), key=lambda f: (f[0], f[1]))
    _, _, hit, nearest = found[0]
    reach = boundaries[nearest].BoundBox.DiagonalLength
    solid = member.grown(hit, reach) if extend else member.solid
    tools = [b for b in boundaries if solid.distToShape(b)[0] < 1e-6]
    if gap:
        tools = [b.makeOffsetShape(gap, 1e-4, join=2) for b in tools]
    pieces = solid.cut(tools).Solids if tools else [solid]
    if not pieces:
        raise _fail("The boundary removes the whole member.")
    if len(pieces) == 1 and abs(pieces[0].Volume - solid.Volume) < 1e-6:
        raise ToolError(
            "NULL_FEATURE", "The member does not reach the boundary.", hint="Set allow_extension: true."
        )
    member.solid = max(pieces, key=lambda piece: piece.common(member.solid).Volume)


# ---------------------------------------------------------------------------
# end caps
# ---------------------------------------------------------------------------


def _wall(face) -> float:
    inner = [w for w in face.Wires if not w.isSame(face.OuterWire)]
    if inner:
        return face.OuterWire.distToShape(inner[0])[0]
    return 2 * face.Area / face.OuterWire.Length


def end_cap(
    session,
    faces: list,
    thickness: float,
    *,
    direction: str = "outward",
    offset=None,
    inset_ratio=None,
    corner=None,
    corner_size=None,
    unit=None,
    converter=None,
) -> dict:
    import Part

    doc = session.require_doc("PART")
    wall = converter.to_mm(require_positive(thickness, "thickness"), unit)
    one_of(direction, "direction", set(END_CAP_DIRECTIONS))
    inset = converter.to_mm(offset, unit) if offset else 0.0
    size = converter.to_mm(corner_size, unit) if corner_size else 0.0
    chosen = [selection.by_index(selection.faces(doc), i, "face") for i in faces]
    caps, shortened, notes = [], {}, []
    for entity in chosen:
        face = entity.shape
        if face.Surface.TypeId != "Part::GeomPlane":
            raise ToolError("FACE_NOT_PLANAR", f"Face {entity.index} is not a flat end face.")
        normal = selection.normal_at(face, face.CenterOfMass)
        shift = inset or float(inset_ratio or 0) * _wall(face)
        outline = Part.Face(face.OuterWire)
        if shift:
            try:
                outline = outline.makeOffset2D(-shift)
            except Part.OCCError:
                raise _fail("The cap's inset is larger than the profile.") from None
            outline = outline.Faces[0] if outline.Faces else Part.Face(outline.Wires[0])
        cap = outline.extrude(normal * wall)
        if direction == "inward":
            cap.translate(normal * -wall)
            shortened.setdefault(entity.obj.Name, (entity.obj, []))[1].append(
                (face.CenterOfMass - normal * wall, normal)
            )
        if corner and size:
            upright = [
                e for e in cap.Edges
                if e.Curve.TypeId.startswith("Part::GeomLine") and abs(abs(e.tangentAt(e.FirstParameter).dot(normal)) - 1) < 1e-6
            ]  # fmt: skip
            sharp = [e for e in upright if abs(e.Length - wall) < 1e-6 and _is_sharp(cap, e)]
            if sharp:
                cap = cap.makeFillet(size, sharp) if corner == "fillet" else cap.makeChamfer(size, sharp)
            else:
                notes.append(f"Face {entity.index} has rounded corners already; the cap follows them.")
        caps.append(cap.Solids[0])
    for obj, planes in shortened.values():
        _shorten(doc, obj, planes)
    result = doc.addObject("Part::Feature", "End_Cap")
    result.Shape = Part.makeCompound(caps)
    doc.recompute()
    out = {"feature": result.Label, "caps": len(caps), "body": selection.body_summary(doc)}
    if notes:
        out["warnings"] = notes
    return out


def _is_sharp(solid, edge) -> bool:
    """Whether the faces beside an edge meet at an angle, not smoothly."""
    point = edge.valueAt(sum(edge.ParameterRange) / 2)
    beside = [f for f in solid.Faces if any(e.isSame(edge) for e in f.Edges)]
    return (
        len(beside) == 2
        and selection.normal_at(beside[0], point).getAngle(selection.normal_at(beside[1], point)) > 0.1
    )


def _shorten(doc, obj, planes: list) -> None:
    """Take the caps' thickness off the members, so the overall length stays."""
    members = members_of(obj)
    for point, normal in planes:
        member = min(members, key=lambda m: min(m.solid.distToShape(f)[0] for f in [_probe(point)]))
        member.cut_at(member.solid, point, normal * -1)
    _members_object(doc, _relabel(obj.Label, "Trimmed"), members, [obj])


def _probe(point):
    import Part

    return Part.Vertex(point)


# ---------------------------------------------------------------------------
# gussets
# ---------------------------------------------------------------------------


def _gusset_corner(first, second, location: str, offset: float):
    """The point on the faces' common line, the line, and the two directions into the faces."""
    n1, n2 = (selection.normal_at(f, f.CenterOfMass) for f in (first, second))
    line = n1.cross(n2)
    if line.Length < 1e-6:
        raise ToolError("INVALID_PARAMETER", "The two faces are parallel; a gusset joins faces at an angle.")
    from .refgeom import _intersect_planes

    base, line = _intersect_planes(first.CenterOfMass, n1, second.CenterOfMass, n2)
    spans = [sorted((v.Point - base).dot(line) for v in f.Vertexes) for f in (first, second)]
    low, high = max(s[0] for s in spans), min(s[-1] for s in spans)
    if high - low < _SAME:
        raise ToolError("INVALID_PARAMETER", "The two faces do not lie next to each other.")
    at = {"mid_point": (low + high) / 2 + offset, "start": low + offset, "end": high - offset}[location]
    legs = []
    for face, normal in ((first, n1), (second, n2)):
        leg = normal.cross(line).normalize()
        legs.append(leg if (face.CenterOfMass - base).dot(leg) > 0 else leg * -1)
    return base + line * at, line, legs


def gusset(
    session,
    faces: list,
    *,
    profile: str = "triangular",
    d1: float,
    d2: float,
    d3=None,
    angle=None,
    thickness: float,
    side: str = "both",
    location: str = "mid_point",
    offset=None,
    chamfer=None,
    unit=None,
    converter=None,
) -> dict:
    import Part

    doc = session.require_doc("PART")
    one_of(profile, "profile", set(GUSSET_PROFILES))
    one_of(side, "side", set(GUSSET_SIDES))
    one_of(location, "location", set(GUSSET_LOCATIONS))
    if len(faces) != 2:
        raise ToolError("INVALID_PARAMETER", f"A gusset joins exactly two faces, got {len(faces)}.")
    shapes = [selection.by_index(selection.faces(doc), i, "face").shape for i in faces]
    if any(s.Surface.TypeId != "Part::GeomPlane" for s in shapes):
        raise ToolError("FACE_NOT_PLANAR", "A gusset joins two flat faces.")
    a, b, wall = (
        converter.to_mm(require_positive(v, n), unit)
        for v, n in ((d1, "d1"), (d2, "d2"), (thickness, "thickness"))
    )
    shift = converter.to_mm(offset, unit) if offset else 0.0
    corner, line, (u, v) = _gusset_corner(*shapes, location, shift)
    flat = [(0.0, 0.0), (a, 0.0), (0.0, b)]
    if profile == "polygonal":
        flat = _polygonal(a, b, converter.to_mm(d3, unit) if d3 else None, angle)
    if chamfer:
        c = converter.to_mm(chamfer, unit)
        if c >= min(a, b):
            raise ToolError("INVALID_PARAMETER", "chamfer must be smaller than d1 and d2.")
        flat = [(c, 0.0), *flat[1:], (0.0, c)]
    points = [corner + u * x + v * y for x, y in flat]
    plate = Part.Face(Part.makePolygon([*points, points[0]])).extrude(line * wall)
    along = (
        {"start": 0.0, "end": -wall}.get(location, -wall / 2)
        if side == "both"
        else {"left": -wall, "right": 0.0}[side]
    )
    plate.translate(line * along)
    result = doc.addObject("Part::Feature", "Gusset")
    result.Shape = plate
    doc.recompute()
    return {
        "feature": result.Label,
        "volume_mm3": round(plate.Volume, 6),
        "body": selection.body_summary(doc),
    }


def _polygonal(a: float, b: float, d3, angle) -> list:
    if (d3 is None) == (angle is None):
        raise ToolError("INVALID_PARAMETER", "A polygonal gusset needs exactly one of d3 or angle.")
    if d3 is not None:
        if d3 >= min(a, b):
            raise ToolError("INVALID_PARAMETER", "d3 must be smaller than d1 and d2.")
        return [(0.0, 0.0), (a, 0.0), (a, d3), (d3, b), (0.0, b)]
    rise = b - a * math.tan(math.radians(float(angle)))
    if not 0 < rise < b:
        raise ToolError("INVALID_PARAMETER", "With that angle the sloped edge misses the first leg's end.")
    return [(0.0, 0.0), (a, 0.0), (a, rise), (0.0, b)]


# ---------------------------------------------------------------------------
# weld beads
# ---------------------------------------------------------------------------


def _touches(edge, face) -> bool:
    import Part

    first, last = edge.ParameterRange
    return all(
        face.distToShape(Part.Vertex(edge.valueAt(first + (last - first) * t)))[0] < _SAME
        for t in (0.02, 0.5, 0.98)
    )


def _seams(first: list, second: list) -> list:
    """Edges along which a face of one set meets a face of the other."""
    found = []
    for a in first:
        for b in second:
            for edge in [e for e in a.Edges if _touches(e, b)] + [e for e in b.Edges if _touches(e, a)]:
                middle = edge.valueAt(sum(edge.ParameterRange) / 2)
                if all(f.valueAt(sum(f.ParameterRange) / 2).distanceToPoint(middle) > _SAME for f in found):
                    found.append(edge)
    return found


def _bead_profiles(edge, faces: list, solids: list, size: float) -> list:
    """The open corners along an edge that a fillet weld can fill, as triangles at its start."""
    import Part

    first, last = edge.ParameterRange
    middle = (first + last) / 2
    point, tangent = edge.valueAt(middle), edge.tangentAt(middle)
    legs: list = []
    for face in faces:
        if face.distToShape(Part.Vertex(point))[0] > _SAME:
            continue
        across = selection.normal_at(face, point).cross(tangent).normalize()
        for leg in (across, across * -1):
            on_face = face.distToShape(Part.Vertex(point + leg * size * 0.5))[0] < size * 0.05
            if on_face and all(leg.getAngle(other) > 0.05 for other in legs):
                legs.append(leg)

    def buried(at) -> bool:
        return any(s.isInside(at, _SAME, False) for s in solids)

    corners = []
    for i, u in enumerate(legs):
        for v in legs[i + 1 :]:
            if not 0.2 < u.getAngle(v) < math.pi - 0.2:
                continue
            if not buried(point + (u + v) * (size / 3)) and not buried(point + (u + v) * (size / 20)):
                corners.append((u, v))
    start, along = edge.valueAt(first), edge.tangentAt(first)
    turn = app().Rotation(tangent, along)
    return [[start, start + turn.multVec(u) * size, start + turn.multVec(v) * size] for u, v in corners]


def _bead(edge, triangle: list, spans: list) -> list:
    import Part

    beads = []
    ring = Part.makePolygon([*triangle, triangle[0]])
    straight = edge.Curve.TypeId.startswith("Part::GeomLine")
    for low, high in spans:
        if straight:
            along = edge.tangentAt(edge.FirstParameter)
            piece = Part.Face(ring).extrude(along * (high - low))
            piece.translate(along * low)
        else:
            whole = abs((high - low) - edge.Length) < _SAME
            piece = Part.Wire([edge]).makePipeShell([ring], True, True)
            if not whole:
                raise ToolError("UNSUPPORTED_CAPABILITY", "Intermittent welds work on straight edges only.")
            piece = Part.Solid(piece) if piece.ShapeType != "Solid" else piece
        beads.append(piece)
    return beads


def weld_bead(
    session,
    *,
    faces=None,
    second_faces=None,
    edges=None,
    size: float,
    sides: str = "selected",
    intermittent=None,
    unit=None,
    converter=None,
) -> dict:
    import Part

    doc = session.require_doc("PART")
    leg = converter.to_mm(require_positive(size, "size"), unit)
    one_of(sides, "sides", set(WELD_SIDES))
    everything = selection.faces(doc)
    if edges:
        seams = [selection.by_index(selection.edges(doc), i, "edge").shape for i in edges]
        near = [e.shape for e in everything]
    else:
        if not faces or not second_faces:
            raise ToolError("MISSING_PARAMETER", "A weld bead needs faces and second_faces, or edges.")
        sets = [
            [selection.by_index(everything, i, "face").shape for i in group]
            for group in (faces, second_faces)
        ]
        seams = _seams(*sets)
        near = [e.shape for e in everything] if sides == "both" else sets[0] + sets[1]
        if not seams:
            raise _fail("Those faces do not touch, so there is nothing to weld.", "Pick faces that meet.")
    solids = [b.shape for b in selection.bodies(doc) if b.shape.ShapeType == "Solid"]
    beads, total, unused = [], 0.0, 0
    for seam in seams:
        corners = _bead_profiles(seam, near, solids, leg)
        if not corners:
            unused += 1
            continue
        spans = _spans(seam.Length, intermittent, unit, converter)
        for triangle in corners if sides == "both" else corners[:1]:
            beads += _bead(seam, triangle, spans)
            total += sum(high - low for low, high in spans)
    if not beads:
        raise _fail(
            "No open corner of that size lies along those edges.",
            "Pick the inside corner, or a smaller size.",
        )
    result = doc.addObject("Part::Feature", "Weld_Bead")
    result.Shape = Part.makeCompound(beads)
    mark_helper(result)  # like a cosmetic weld: visible, but not part of the mass or bodies
    result.Visibility = True
    result.addProperty("App::PropertyLength", "WeldLength", "Weldment", "Total length of weld")
    result.addProperty("App::PropertyLength", "WeldSize", "Weldment", "Leg length")
    result.WeldLength, result.WeldSize = total, leg
    doc.recompute()
    out = {"feature": result.Label, "beads": len(beads), "length_mm": round(total, 6), "size_mm": leg}
    if unused:
        out["warnings"] = [f"{unused} of the edges have no open corner to weld."]
    return out


def _spans(length: float, intermittent, unit, converter) -> list:
    if not intermittent:
        return [(0.0, length)]
    run, pitch = (converter.to_mm(intermittent[k], unit) for k in ("length", "pitch"))
    if not 0 < run < pitch:
        raise ToolError("INVALID_PARAMETER", "An intermittent weld needs 0 < length < pitch.")
    out, at = [], 0.0
    while at < length - _SAME:
        out.append((at, min(at + run, length)))
        at += pitch
    return out
