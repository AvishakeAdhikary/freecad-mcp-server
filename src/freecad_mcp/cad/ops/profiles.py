"""The structural-profile catalog: FreeCAD's own table of steel, aluminium and timber sections.

FreeCAD ships it for its BIM workbench (``Mod/BIM/Presets/profiles.csv``). Sections are
grouped here by standard; the tubes can also be made in sizes the table lacks.
"""

from __future__ import annotations

import csv
import math
import os
import re

from ...util.result import ToolError
from ..session import app

#: Standard -> its categories in FreeCAD's table.
STANDARDS: dict[str, tuple[str, ...]] = {
    "iso": ("RHS", "CHS", "HEA", "HEB", "HEM", "INP", "IPE", "UPE", "Eurocode timber"),
    "ansi": ("American Wide Flange", "Aluminium C Channel", "North America Lumber"),
    "bs": ("UB", "UC"),
    "is": ("IS Angle", "IS Beam", "IS Channel", "IS RHS", "IS SHS", "IS Tee"),
    "generic": ("T-slot",),
}
_STANDARD_ALIASES = {
    "en": "iso", "eu": "iso", "din": "iso", "ansi inch": "ansi", "ansi metric": "ansi", "aisc": "ansi", "us": "ansi",
    "uk": "bs", "bsi": "bs", "india": "is",
}  # fmt: skip
#: Everyday words for a profile type, per standard where they differ.
_TYPE_ALIASES = {
    "square tube": ("RHS", "IS SHS"),
    "rectangular tube": ("RHS", "IS RHS"),
    "tube": ("RHS", "IS RHS"),
    "hss": ("RHS", "IS RHS"),
    "shs": ("RHS", "IS SHS"),
    "pipe": ("CHS",),
    "round tube": ("CHS",),
    "c channel": ("UPE", "Aluminium C Channel", "IS Channel"),
    "channel": ("UPE", "Aluminium C Channel", "IS Channel"),
    "u channel": ("UPE", "Aluminium C Channel", "IS Channel"),
    "angle": ("IS Angle",),
    "angle iron": ("IS Angle",),
    "l angle": ("IS Angle",),
    "i beam": ("IPE", "American Wide Flange", "UB", "IS Beam"),
    "sb beam": ("IPE", "American Wide Flange", "UB", "IS Beam"),
    "h beam": ("HEA", "American Wide Flange", "UC", "IS Beam"),
    "w": ("American Wide Flange",),
    "wide flange": ("American Wide Flange",),
    "tee": ("IS Tee",),
    "lumber": ("North America Lumber",),
    "timber": ("Eurocode timber",),
    "tslot": ("T-slot",),
}
#: Section class -> how many dimensions it takes.
_DIMENSIONS = {"C": 2, "H": 4, "R": 2, "RH": 3, "U": 4, "L": 3, "T": 4, "TSLOT": 8}
#: Types that may be made in sizes the table does not list, and their class.
_ANY_SIZE = {"RHS": "RH", "IS RHS": "RH", "IS SHS": "RH", "CHS": "C", "IS Angle": "L", "Eurocode timber": "R"}

_TABLE: dict[str, list[dict]] = {}


def _key(text) -> str:
    return re.sub(r"[^a-z0-9.]", "", str(text).lower())


def table() -> dict[str, list[dict]]:
    if not _TABLE:
        path = os.path.join(app().getResourceDir(), "Mod", "BIM", "Presets", "profiles.csv")
        if not os.path.isfile(path):
            raise ToolError("PROFILE_NOT_FOUND", f"FreeCAD's profile table is missing ({path}).")
        with open(path, encoding="utf-8") as handle:
            for row in csv.reader(line for line in handle if line.strip() and not line.startswith("#")):
                if len(row) < 5:
                    continue
                values = [float(v) for v in row[3:] if v.strip()]
                _TABLE.setdefault(row[0], []).append({"size": row[1], "class": row[2], "dimensions": values})
    return _TABLE


def _standard(name: str) -> str:
    wanted = str(name).strip().lower()
    found = _STANDARD_ALIASES.get(wanted, wanted)
    if found not in STANDARDS:
        raise ToolError(
            "PROFILE_NOT_FOUND",
            f"Unknown profile standard {name!r}.",
            hint=f"One of: {', '.join(STANDARDS)}.",
        )
    return found


def _type(standard: str, name: str) -> str:
    known = [t for t in STANDARDS[standard] if t in table()]
    exact = next((t for t in known if _key(t) == _key(name)), None)
    if exact:
        return exact
    words = re.sub(r"[\s_-]+", " ", str(name).lower()).strip()
    alias = next((t for t in _TYPE_ALIASES.get(words, ()) if t in known), None)
    if alias:
        return alias
    raise ToolError(
        "PROFILE_NOT_FOUND",
        f"Standard '{standard}' has no profile type {name!r}.",
        hint=f"One of: {', '.join(known)}.",
    )


def browse(session, standard=None, profile_type=None) -> dict:
    if profile_type is not None and standard is None:
        raise ToolError("MISSING_PARAMETER", "profile_type needs a standard.", hint="Pass standard too.")
    if standard is None:
        return {"standards": {s: [t for t in types if t in table()] for s, types in STANDARDS.items()}}
    found = _standard(standard)
    out: dict = {"standard": found, "profile_types": [t for t in STANDARDS[found] if t in table()]}
    if profile_type is not None:
        kind = _type(found, profile_type)
        rows = table()[kind]
        out = {"standard": found, "profile_type": kind, "dimensions": _MEANING[rows[0]["class"]]}
        if len(rows) > _LONG and rows[0]["class"] in ("RH", "C"):
            out["sizes"] = _by_wall(kind, rows)
            out["read_as"] = "outside size: walls; write the size as e.g. " + rows[0]["size"]
        else:
            out["sizes"] = {row["size"]: row["dimensions"] for row in rows}
        if kind in _ANY_SIZE:
            out["note"] = (
                "Other sizes work too: write the dimensions, e.g. " + _EXAMPLE[_ANY_SIZE[kind]] + "."
            )
    return out


#: More sizes than this are listed as one line per outside size.
_LONG = 60


def _by_wall(kind: str, rows: list[dict]) -> dict[str, str]:
    """``{"50x30": "3 4 5"}``: hundreds of tubes differ only in their wall."""
    found: dict[str, list[str]] = {}
    for row in rows:
        *outside, wall = row["dimensions"]
        found.setdefault("x".join(f"{v:g}" for v in outside), []).append(f"{wall:g}")
    return {outside: " ".join(walls) for outside, walls in found.items()}


_MEANING = {
    "C": "outside diameter, wall",
    "H": "width, height, web, flange",
    "R": "width, height",
    "RH": "width, height, wall",
    "U": "height, width, web, flange",
    "L": "width, height, thickness",
    "T": "width, height, web, flange",
    "TSLOT": "size, slot, wall, nut slot width, nut slot depth, core, hole, corner radius",
}
_EXAMPLE = {"RH": "40x40x4", "C": "48.3x3.2", "L": "50x50x5", "R": "50x100"}


def resolve(standard: str, profile_type: str, size: str) -> dict:
    """``{name, class, dimensions}`` of one section."""
    kind = _type(_standard(standard), profile_type)
    rows = table()[kind]
    wanted = _key(size)
    for row in rows:
        if wanted in (_key(row["size"]), _key(row["size"].removeprefix(kind))):
            return {"name": row["size"], "type": kind, "class": row["class"], "dimensions": row["dimensions"]}
    numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", str(size))]
    for row in rows:
        stem = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", row["size"])]
        if numbers and (
            numbers == stem or (len(numbers) == len(row["dimensions"]) and numbers == row["dimensions"])
        ):
            return {"name": row["size"], "type": kind, "class": row["class"], "dimensions": row["dimensions"]}
    section = _ANY_SIZE.get(kind)
    if section:
        if section == "RH" and len(numbers) == 2:
            numbers = [numbers[0], numbers[0], numbers[1]]
        if len(numbers) == _DIMENSIONS[section]:
            name = f"{kind}{'x'.join(f'{n:g}' for n in numbers)}"
            return {"name": name, "type": kind, "class": section, "dimensions": numbers, "custom": True}
    near = [r["size"] for r in rows if numbers and numbers[0] in r["dimensions"][:2]]
    raise ToolError(
        "PROFILE_NOT_FOUND",
        f"{kind} has no size {size!r}.",
        hint=f"For example: {', '.join((near or [r['size'] for r in rows])[:12])}.",
    )


# ---------------------------------------------------------------------------
# section faces, centred on the origin of the XY plane
# ---------------------------------------------------------------------------


def _polygon(points: list):
    import Part

    ring = [app().Vector(x, y, 0) for x, y in points]
    return Part.Face(Part.makePolygon([*ring, ring[0]]))


def _rounded_box(width: float, height: float, radius: float):
    import Part

    w, h = width / 2, height / 2
    box = Part.makePolygon([app().Vector(x, y, 0) for x, y in ((-w, -h), (w, -h), (w, h), (-w, h), (-w, -h))])
    if radius <= 0 or radius >= min(w, h):
        return box
    solid = Part.Face(box).extrude(app().Vector(0, 0, 1))
    upright = [e for e in solid.Edges if abs(e.Vertexes[0].Z - e.Vertexes[-1].Z) > 0.5]
    rounded = solid.makeFillet(radius, upright)
    return next(f for f in rounded.Faces if abs(f.CenterOfMass.z) < 1e-9).OuterWire


def section_face(profile: dict):
    """The flat section: hollow sections have the nominal EN 10210 corner radii."""
    import Part

    fc = app()
    kind, d = profile["class"], profile["dimensions"]
    if len(d) < _DIMENSIONS[kind] or min(d[: _DIMENSIONS[kind]]) <= 0:
        raise ToolError("INVALID_PARAMETER", f"Profile {profile['name']} needs {_MEANING[kind]}.")
    if kind == "C":
        outer, wall = d[0] / 2, d[1]
        if wall >= outer:
            return Part.Face(Part.Wire(Part.makeCircle(outer)))
        rings = [Part.Wire(Part.makeCircle(r)) for r in (outer, outer - wall)]
        return Part.makeFace(rings, "Part::FaceMakerBullseye")
    if kind == "R":
        return Part.Face(_rounded_box(d[0], d[1], 0))
    if kind == "RH":
        width, height, wall = d[:3]
        if 2 * wall >= min(width, height):
            raise ToolError("INVALID_PARAMETER", f"The wall of {profile['name']} fills the tube.")
        rings = [
            _rounded_box(width, height, 1.5 * wall),
            _rounded_box(width - 2 * wall, height - 2 * wall, wall),
        ]
        return Part.makeFace(rings, "Part::FaceMakerBullseye")
    if kind == "H":
        w, h, web, flange = d[0] / 2, d[1] / 2, d[2] / 2, d[3]
        return _polygon([(-w, -h), (w, -h), (w, -h + flange), (web, -h + flange), (web, h - flange),
                         (w, h - flange), (w, h), (-w, h), (-w, h - flange),
                         (-web, h - flange), (-web, -h + flange), (-w, -h + flange)])  # fmt: skip
    if kind == "T":
        w, h, web, flange = d[0] / 2, d[1] / 2, d[2] / 2, d[3]
        return _polygon([(-web, -h), (web, -h), (web, h - flange),
                         (w, h - flange), (w, h), (-w, h), (-w, h - flange),
                         (-web, h - flange)])  # fmt: skip
    if kind == "U":
        h, w, web, flange = d[0] / 2, d[1] / 2, d[2], d[3]
        return _polygon([(-w, -h), (w, -h), (w, -h + flange), (-w + web, -h + flange), (-w + web, h - flange),
                         (w, h - flange), (w, h), (-w, h)])  # fmt: skip
    if kind == "L":
        w, h, wall = d[0] / 2, d[1] / 2, d[2]
        return _polygon([(-w, -h), (w, -h), (w, -h + wall), (-w + wall, -h + wall), (-w + wall, h), (-w, h)])
    return _tslot(fc, profile)


def _tslot(fc, profile: dict):
    import Arch

    previous = fc.ActiveDocument
    doc = fc.newDocument("Profile", hidden=True, temp=True)
    fc.setActiveDocument(doc.Name)
    try:
        made = Arch.makeProfile([0, profile["type"], profile["name"], "TSLOT", *profile["dimensions"]])
        doc.recompute()
        shape = made.Shape.copy()
    finally:
        fc.closeDocument(doc.Name)
        if previous is not None:
            fc.setActiveDocument(previous.Name)
    shape.translate(shape.BoundBox.Center * -1)
    return shape.Faces[0]


def _open_file(path: str, read):
    """``read(doc)`` on a FreeCAD file that is opened hidden and closed again."""
    from .documents import open_native

    fc = app()
    previous = fc.ActiveDocument
    doc = open_native(path, hidden=True, temporary=True)
    try:
        return read(doc)
    finally:
        fc.closeDocument(doc.Name)
        if previous is not None:
            fc.setActiveDocument(previous.Name)


def solid_from_file(path: str, configuration: str = ""):
    """One shape with every solid of a part file (FreeCAD, STEP, IGES or BREP)."""
    import Part

    from .. import selection

    if not os.path.isfile(path):
        raise ToolError("FILE_NOT_FOUND", f"{path!r} does not exist.")

    def read(doc):
        if configuration:
            from . import parameters

            parameters.activate_configuration(None, configuration, doc)
        return [s.copy() for o in selection.results(doc, sheets=False) for s in o.Shape.Solids]

    solids = _open_file(path, read) if path.lower().endswith(".fcstd") else Part.read(path).Solids
    if not solids:
        raise ToolError("INVALID_PARAMETER", f"{path!r} holds no solid.")
    return solids[0] if len(solids) == 1 else Part.makeCompound(solids)


def section_from_file(path: str):
    """A section from the first closed sketch or flat face of a FreeCAD or STEP file."""
    import Part

    if not os.path.isfile(path):
        raise ToolError("PROFILE_NOT_FOUND", f"Profile file {path!r} does not exist.")
    fc = app()

    def read(doc):
        flat = [
            o.Shape.copy() for o in doc.Objects if o.isDerivedFrom("Sketcher::SketchObject") and o.Shape.Wires
        ]
        return flat or [o.Shape.copy() for o in doc.Objects if getattr(o, "Shape", None) and o.Shape.Faces]

    shapes = _open_file(path, read) if path.lower().endswith(".fcstd") else [Part.read(path)]
    if not shapes:
        raise ToolError("PROFILE_NOT_FOUND", f"{path!r} holds no sketch or face to use as a profile.")
    shape = shapes[0]
    face = shape.Faces[0] if shape.Faces else Part.makeFace(shape.Wires, "Part::FaceMakerBullseye")
    from .. import selection
    from . import sketches

    centre = face.CenterOfMass
    flat = face.copy()
    frame = sketches.frame_for(selection.normal_at(face, centre), centre)
    flat.transformShape(fc.Placement(centre, frame.Rotation).inverse().toMatrix(), True)
    if not math.isclose(flat.BoundBox.ZLength, 0, abs_tol=1e-6):
        raise ToolError("INVALID_PARAMETER", "The profile is not flat.")
    return flat
