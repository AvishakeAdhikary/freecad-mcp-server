"""Standard holes: counterbores, countersinks, clearance and tapped holes, slots, and
holes stacked from several elements.

Thread sizes, clearance fits, tap drills and ISO/DIN screw heads come from FreeCAD's own
tables (the ones its Hole feature shows). Two inch-size tables FreeCAD lacks, socket head
cap and flat head screws, are below.
"""

from __future__ import annotations

import math
import re

from ...util.result import ToolError
from .. import selection
from ..session import app, body_of, set_enum, vector
from . import features, sketches

HOLE_TYPES = (
    "counterbore",
    "countersink",
    "hole",
    "pipe_tap",
    "tap",
    "legacy",
    "counterbore_slot",
    "countersink_slot",
    "hole_slot",
)
ADVANCED_ELEMENT_TYPES = ("counterbore", "countersink", "straight", "straight_tap", "taper_tap")
END_CONDITIONS = (
    "blind",
    "through_all",
    "through_next",
    "up_to_vertex",
    "up_to_surface",
    "offset_from_surface",
    "up_to_next",
)
#: Fit word -> FreeCAD's names for it, which differ between thread families.
FITS = {"close": ("Fine", "Close"), "normal": ("Medium", "Normal"), "loose": ("Coarse", "Loose", "Wide")}

#: ``options`` keys of :func:`create_hole_wizard` -> kind. Lengths are in the call's unit.
OPTION_KEYS = {
    "cbore_diameter": "length",
    "cbore_depth": "length",
    "csink_diameter": "length",
    "csink_angle": "angle",
    "head_clearance": "length",
    "near_csink_diameter": "length",
    "near_csink_angle": "angle",
    "far_csink_diameter": "length",
    "far_csink_angle": "angle",
    "tap_drill_diameter": "length",
    "thread_depth": "length",
    "thread_class": "text",
    "cosmetic_thread": "flag",
    "drill_angle": "angle",
    "reverse": "flag",
}

_METRIC = ("ISOMetricProfile", "ISOMetricFineProfile")
_INCH = ("UNC", "UNF", "UNEF")
#: Standard -> the FreeCAD thread tables searched for a size, in order. The national metric
#: standards share ISO's thread sizes and clearance holes.
STANDARDS: dict[str, tuple[str, ...]] = {
    "ISO": _METRIC,
    "ISOFine": _METRIC[::-1],
    "DIN": _METRIC,
    "AnsiMetric": _METRIC,
    "JIS": _METRIC,
    "GB": _METRIC,
    "KS": _METRIC,
    "IS": _METRIC,
    "AS": _METRIC,
    "BSI": _METRIC,
    "AnsiInch": _INCH,
    "UNC": ("UNC",),
    "UNF": ("UNF",),
    "UNEF": ("UNEF",),
    "NPT": ("NPT",),
    "BSP": ("BSP",),
    "BSW": ("BSW",),
    "BSF": ("BSF",),
    "ISOTyre": ("ISOTyre",),
}
#: Threads per inch, to read sizes written like ``1/4-20``.
_TPI = {
    "UNC": {"#1": 64, "#2": 56, "#3": 48, "#4": 40, "#5": 40, "#6": 32, "#8": 32, "#10": 24, "#12": 24, "1/4": 20,
            "5/16": 18, "3/8": 16, "7/16": 14, "1/2": 13, "9/16": 12, "5/8": 11, "3/4": 10, "7/8": 9, "1": 8,
            "1 1/8": 7, "1 1/4": 7, "1 3/8": 6, "1 1/2": 6, "1 3/4": 5, "2": 4.5},
    "UNF": {"#0": 80, "#1": 72, "#2": 64, "#3": 56, "#4": 48, "#5": 44, "#6": 40, "#8": 36, "#10": 32, "#12": 28,
            "1/4": 28, "5/16": 24, "3/8": 24, "7/16": 20, "1/2": 20, "9/16": 18, "5/8": 18, "3/4": 16, "7/8": 14,
            "1": 12, "1 1/8": 12, "1 1/4": 12, "1 3/8": 12, "1 1/2": 12},
    "UNEF": {"#12": 32, "1/4": 32, "5/16": 32, "3/8": 32, "7/16": 28, "1/2": 28, "9/16": 24, "5/8": 24,
             "11/16": 24, "3/4": 20, "13/16": 20, "7/8": 20, "15/16": 20, "1": 20},
}  # fmt: skip
#: Fastener name -> FreeCAD hole cut table, per hole type (metric).
_HEADS = {
    "counterbore": {
        "SocketHeadCap": "ISO 4762",
        "SocketHeadCapWithWasher": "ISO 4762 + 7089",
        "LowHeadSocketCap": "DIN 7984",
        "HexalobularPanHead": "ISO 14583",
        "HexalobularPanHeadPartial": "ISO 14583 (partial)",
        "FinePitchSocketHeadCap": "ISO 12474",
    },
    "countersink": {
        "SocketCTSKFlatHead": "ISO 10642",
        "CTSKFlatHead": "ISO 2009",
        "CrossRecessedFlatHead": "ISO 7046",
    },
}
#: Inch screws, in inches: socket head cap counterbore diameter (the depth is the screw
#: size), and flat head socket screw countersink diameter (82 degrees).
_INCH_COUNTERBORE = {
    "#0": 1 / 8, "#1": 5 / 32, "#2": 3 / 16, "#3": 7 / 32, "#4": 7 / 32, "#5": 1 / 4, "#6": 9 / 32, "#8": 5 / 16,
    "#10": 3 / 8, "1/4": 7 / 16, "5/16": 17 / 32, "3/8": 5 / 8, "7/16": 23 / 32, "1/2": 13 / 16, "5/8": 1.0,
    "3/4": 1 + 3 / 16, "7/8": 1 + 3 / 8, "1": 1 + 5 / 8, "1 1/4": 2.0, "1 1/2": 2 + 3 / 8,
}  # fmt: skip
_INCH_COUNTERSINK = {
    "#4": 0.255, "#5": 0.281, "#6": 0.307, "#8": 0.359, "#10": 0.411, "1/4": 0.531, "5/16": 0.656, "3/8": 0.781,
    "7/16": 0.844, "1/2": 0.938, "5/8": 1.188, "3/4": 1.438,
}  # fmt: skip
#: Fastener names per hole type that need no head table.
_PLAIN = {
    "hole": ("ScrewClearances", "DrillSizes", "TapDrills", "DowelHole"),
    "tap": ("TappedHole", "TappedHoleBottoming"),
    "pipe_tap": ("TaperedPipeTap", "PipeTap"),
    "legacy": (),
}
_PLAIN_ENDS = ("blind", "through_all", "through_next", "up_to_next")
#: Half the taper of a tapered pipe thread (1 in 16 on diameter), from the axis.
_PIPE_TAPER = 90 - math.degrees(math.atan(1 / 32))


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9+]", "", str(text).lower())


def _round_type(hole_type: str) -> str:
    return hole_type.removesuffix("_slot")


# ---------------------------------------------------------------------------
# standards, fasteners, sizes
# ---------------------------------------------------------------------------


def resolve_standard(name: str) -> tuple[str, tuple[str, ...]]:
    """Match a standard name (case and punctuation ignored): ``iso`` -> ``("ISO", tables)``."""
    wanted = _key(name)
    for short, families in STANDARDS.items():
        if _key(short) == wanted:
            return short, families
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown hole standard {name!r}.",
        hint=f"One of: {', '.join(STANDARDS)}. browse_hole_standards lists them.",
    )


def fasteners(standard: str, hole_type: str) -> list[str]:
    """Fastener names a hole type of this standard takes."""
    kind = _round_type(hole_type)
    if kind not in _HEADS:
        return list(_PLAIN[kind])
    families = STANDARDS[standard]
    if families[0] in _METRIC:
        return list(_HEADS[kind])
    if families[0] in _INCH:
        return ["SocketHeadCap"] if kind == "counterbore" else ["SocketCTSKFlatHead"]
    return []


def resolve_fastener(standard: str, hole_type: str, name: str | None) -> str:
    """The fastener's name in this standard: exact, then a unique partial match."""
    known = fasteners(standard, hole_type)
    if not name:
        return known[0] if known else ""
    wanted = _key(name)
    heads = _HEADS.get(_round_type(hole_type), {})
    exact = [n for n in known if wanted in (_key(n), _key(heads.get(n, "")))]
    partial = exact or [n for n in known if wanted in _key(n)]
    if len(partial) == 1:
        return partial[0]
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown or ambiguous fastener {name!r} for a {hole_type} hole in standard {standard}.",
        hint=f"One of: {', '.join(known) or 'none'}. For any other screw, give the head's size in options "
        "(cbore_diameter and cbore_depth, or csink_diameter and csink_angle) and leave fastener out.",
    )


_PROBE: dict[tuple, dict] = {}


def probe(work):
    """Run ``work(hole)`` on a scratch Hole feature, leaving the user's documents alone."""
    fc = app()
    previous = fc.ActiveDocument
    doc = fc.newDocument("Hole_Tables", hidden=True, temp=True)
    try:
        body = doc.addObject("PartDesign::Body", "Body")
        return work(body.newObject("PartDesign::Hole", "Hole"))
    finally:
        fc.closeDocument(doc.Name)
        if previous is not None:
            fc.setActiveDocument(previous.Name)


def sizes(family: str) -> list[str]:
    key = ("sizes", family)
    if key not in _PROBE:

        def read(hole):
            hole.ThreadType = family
            return hole.getEnumerationsOfProperty("ThreadSize")

        _PROBE[key] = {"sizes": list(probe(read))}
    return _PROBE[key]["sizes"]


#: Outside diameters (mm) of the smallest size of each table: FreeCAD never updates its
#: ThreadDiameter for the first entry, and keeps showing the size chosen before.
_SMALLEST = {
    ("ISOMetricProfile", "M1x0.25"): 1.0,
    ("ISOMetricFineProfile", "M1x0.2"): 1.0,
    ("UNC", "#1"): 1.854,
    ("UNF", "#0"): 1.524,
    ("UNEF", "#12"): 5.486,
    ("NPT", "1/16"): 7.938,
    ("BSP", "1/16"): 7.723,
    ("BSW", "1/8"): 3.175,
    ("BSF", "3/16"): 4.762,
}


def thread(family: str, size: str) -> dict:
    """Nominal, tap drill and clearance diameters (mm) of one thread size, and its screw heads."""
    key = (family, size)
    if key not in _PROBE:

        def read(hole):
            hole.ThreadType = family
            hole.ThreadSize = hole.getEnumerationsOfProperty("ThreadSize")[-1]
            hole.ThreadSize = size  # a change, so FreeCAD looks the values up
            out = {"size": size, "table": family, "clearance": {}}
            hole.Threaded = False
            for word in FITS:
                _set_fit(hole, word)
                out["clearance"][word] = round(hole.Diameter.Value, 6)
            _set_fit(hole, "normal")
            out["heads"] = {}
            for cut in hole.getEnumerationsOfProperty("HoleCutType")[4:]:
                if size not in _tabulated(cut):
                    continue  # FreeCAD would invent a head for it
                hole.HoleCutType = cut
                out["heads"][cut] = {
                    "diameter": round(hole.HoleCutDiameter.Value, 6),
                    "depth": round(hole.HoleCutDepth.Value, 6),
                    "angle": round(hole.HoleCutCountersinkAngle.Value, 6),
                }
            hole.HoleCutType = "None"
            hole.Threaded = True
            out["tap_drill"] = round(hole.Diameter.Value, 6)
            out["nominal"] = _SMALLEST.get(key) or round(hole.ThreadDiameter.Value, 6)
            return out

        _PROBE[key] = probe(read)
    return _PROBE[key]


def _tabulated(cut: str) -> set[str]:
    """The thread sizes a screw head table really lists."""
    import json
    import os

    if ("heads", "") not in _PROBE:
        found: dict[str, set] = {}
        folder = os.path.join(app().getResourceDir(), "Mod", "PartDesign", "Resources", "Hole")
        for name in os.listdir(folder):
            if name.endswith(".json"):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    table = json.load(handle)
                found.setdefault(table["name"], set()).update(row["thread"] for row in table["data"])
        _PROBE[("heads", "")] = found
    return _PROBE[("heads", "")].get(cut, set())


def _set_fit(hole, word: str) -> None:
    set_enum(hole, "ThreadFit", *FITS[word])


def _numbers(text: str) -> tuple[float, ...]:
    return tuple(float(n) for n in re.findall(r"\d+(?:\.\d+)?", text))


def find_size(families: tuple[str, ...], size: str) -> tuple[str, str]:
    """``("ISOMetricProfile", "M8x1.25")`` for ``M8``; ``("UNC", "1/4")`` for ``1/4-20``."""
    text = re.sub(r"\s+", " ", str(size)).strip().strip('"').removesuffix("in").strip()
    base, _, pitch = text.partition("-") if families[0] in _TPI else (text, "", "")
    base = base.strip()
    pitch = re.sub(r"[^\d.]", "", pitch)
    for family in families:
        known = sizes(family)
        if family.startswith("ISOMetric"):
            wanted = _numbers(base)
            matches = [s for s in known if _numbers(s)[: len(wanted)] == wanted] if wanted else []
            if matches and (len(wanted) > 1 or family == families[0]):
                # Several pitches: the coarsest is the common one.
                return family, max(matches, key=lambda s: _numbers(s)[1])
            continue
        if base in known and (not pitch or _TPI.get(family, {}).get(base) == float(pitch)):
            return family, base
    near = [s for s in sizes(families[0]) if _numbers(s)[:1] == _numbers(base)[:1]]
    raise ToolError(
        "INVALID_PARAMETER",
        f"There is no thread size {size!r} in {' or '.join(families)}.",
        hint=f"Closest: {', '.join(near)}." if near else "browse_hole_standards lists the sizes.",
    )


# ---------------------------------------------------------------------------
# the specification of one hole, in millimetres
# ---------------------------------------------------------------------------


def _check_options(options, converter, unit) -> dict:
    out = {}
    for key, value in (options or {}).items():
        kind = OPTION_KEYS.get(key)
        if kind is None:
            raise ToolError(
                "INVALID_PARAMETER",
                f"Unknown hole option {key!r}.",
                hint=f"Options: {', '.join(OPTION_KEYS)}.",
            )
        if kind == "length":
            out[key] = converter.to_mm(value, unit)
        else:
            out[key] = float(value) if kind == "angle" else bool(value) if kind == "flag" else str(value)
    return out


def _check_end(end: str, depth) -> str:
    if end not in END_CONDITIONS:
        raise ToolError(
            "INVALID_PARAMETER", f"end {end!r} is not valid.", hint=f"One of: {', '.join(END_CONDITIONS)}."
        )
    if end not in _PLAIN_ENDS:
        raise ToolError(
            "UNSUPPORTED_CAPABILITY",
            f"end {end!r} needs a reference vertex or surface, which hole ops do not take.",
            hint=f"Use {', '.join(_PLAIN_ENDS)}, or cut the hole with a sketch and extrude up to the face.",
        )
    if end == "blind" and depth is None:
        raise ToolError("MISSING_PARAMETER", "end 'blind' needs depth.", hint="Or use end: through_all.")
    return end


def _plain_diameter(size) -> float | None:
    """The diameter a drill or dowel size names (``6``, ``6.0``, ``Ø6``, ``1/4``), in mm."""
    text = str(size or "").strip().lstrip("Øø⌀").strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    match = re.fullmatch(r"(?:(\d+)[ -])?(\d+)/(\d+)", text)
    if match:
        whole, top, bottom = match.groups()
        return (int(whole or 0) + int(top) / int(bottom)) * 25.4
    return None


def _describe_hole(hole_type: str, standard: str, fastener, size, fit, options: dict) -> dict:
    """Everything the standard says about a hole: ``diameter`` and a counterbore or countersink."""
    kind = _round_type(hole_type)
    short, families = resolve_standard(standard)
    if kind == "legacy":
        return {"type": kind}
    if kind == "pipe_tap" and families[0] not in ("NPT", "BSP"):
        families = ("BSP",) if fastener and _key(fastener) == "pipetap" else ("NPT",)
    custom_head = {"cbore_diameter", "csink_diameter"} & set(options)
    name = "" if custom_head and not fastener else resolve_fastener(short, hole_type, fastener)
    spec: dict = {"type": kind, "standard": short, "fastener": name}
    if name in ("DrillSizes", "DowelHole"):
        spec["diameter"] = _plain_diameter(size) or thread(*find_size(families, size))["nominal"]
        return spec
    family, exact = find_size(families, size)
    data = thread(family, exact)
    spec.update(family=family, size=exact, nominal=data["nominal"])
    if kind in ("tap", "pipe_tap") or name == "TapDrills":
        spec["diameter"] = data["tap_drill"]
        return spec
    spec["fit"] = fit or "normal"
    spec["diameter"] = data["clearance"][spec["fit"]]
    if name and kind in _HEADS:
        spec.update(_head(kind, family, exact, name, data))
    return spec


def _head(kind: str, family: str, size: str, fastener: str, data: dict) -> dict:
    if family in _INCH:
        table = _INCH_COUNTERBORE if kind == "counterbore" else _INCH_COUNTERSINK
        if size not in table:
            raise ToolError(
                "INVALID_PARAMETER",
                f"No {fastener} head is tabulated for {size}.",
                hint=f"Sizes: {', '.join(table)}; or give the head's size in options.",
            )
        if kind == "counterbore":
            return {"cbore": (table[size] * 25.4, data["nominal"])}
        return {"csink": (table[size] * 25.4, 82.0)}
    cut = _HEADS[kind][fastener]
    head = data["heads"].get(cut)
    if not head or not head["diameter"]:
        raise ToolError(
            "INVALID_PARAMETER",
            f"{fastener} ({cut}) has no size {size}.",
            hint="Give the head's size in options, or pick another fastener or size.",
        )
    if kind == "counterbore":
        return {"cbore": (head["diameter"], head["depth"]), "table": cut}
    return {"csink": (head["diameter"], head["angle"] or 90.0), "table": cut}


def _apply_options(spec: dict, options: dict) -> None:
    """Overrides from ``options`` on top of the standard's values."""
    if spec["type"] == "counterbore":
        base = spec.get("cbore") or (None, None)
        cbore = (options.get("cbore_diameter", base[0]), options.get("cbore_depth", base[1]))
        if None in cbore:
            raise ToolError(
                "MISSING_PARAMETER", "A counterbore needs cbore_diameter and cbore_depth together."
            )
        spec["cbore"] = (cbore[0], cbore[1] + options.get("head_clearance", 0.0))
    elif spec["type"] == "countersink":
        base = spec.get("csink") or (None, 90.0)
        diameter = options.get("csink_diameter", base[0])
        if diameter is None:
            raise ToolError("MISSING_PARAMETER", "A countersink needs csink_diameter.")
        spec["csink"] = (diameter, options.get("csink_angle", base[1]))
        spec["recess"] = options.get("head_clearance", 0.0)
    elif spec["type"] == "legacy":
        if "cbore_diameter" in options:
            spec["cbore"] = (options["cbore_diameter"], options.get("cbore_depth") or 0.0)
            if not spec["cbore"][1]:
                raise ToolError("MISSING_PARAMETER", "cbore_diameter needs cbore_depth.")
        elif "csink_diameter" in options:
            spec["csink"] = (options["csink_diameter"], options.get("csink_angle", 90.0))
    if "near_csink_diameter" in options and "csink" not in spec and "cbore" not in spec:
        spec["csink"] = (options["near_csink_diameter"], options.get("near_csink_angle", 90.0))
    if "tap_drill_diameter" in options:
        spec["diameter"] = options["tap_drill_diameter"]
        spec["custom_drill"] = True
    for head in ("cbore", "csink"):
        if head in spec and spec[head][0] <= spec["diameter"]:
            raise ToolError(
                "INVALID_PARAMETER",
                f"The {'counterbore' if head == 'cbore' else 'countersink'} ({spec[head][0]:g} mm) is not wider "
                f"than the hole ({spec['diameter']:g} mm).",
            )


# ---------------------------------------------------------------------------
# where the holes go
# ---------------------------------------------------------------------------


class _Site:
    """The face the holes start on, their positions, and how thick the part is there."""

    def __init__(self, session, doc, face_index: int, positions, converter, unit):
        self.session, self.doc = session, doc
        self.face = selection.by_index(selection.faces(doc), face_index, "face")
        shape = self.face.shape
        if shape.Surface.TypeId != "Part::GeomPlane":
            raise ToolError("FACE_NOT_PLANAR", f"Face {face_index} is not flat.", hint="Pick a planar face.")
        if not positions:
            raise ToolError("INVALID_PARAMETER", "positions needs at least one [x, y, z].")
        for position in positions:
            if not isinstance(position, (list, tuple)) or len(position) != 3:
                raise ToolError("INVALID_PARAMETER", f"Each position is [x, y, z], got {position!r}.")
        self.points = [vector(converter.points_to_mm(p, unit)) for p in positions]
        self.normal = selection.normal_at(shape, shape.CenterOfMass)
        self.solid = self.face.obj.Shape.copy()
        self.made: list = []

    def _exits(self) -> list[list[float]]:
        """Per position: the depths at which a line into the part leaves material."""
        import Part

        reach = self.solid.BoundBox.DiagonalLength + 1
        out = []
        for point in self.points:
            line = Part.makeLine(point, point - self.normal * reach)
            inside = self.solid.common(line).Edges
            ends = sorted(max((point - v.Point).dot(self.normal) for v in e.Vertexes) for e in inside)
            if not ends:
                raise ToolError(
                    "NULL_FEATURE",
                    f"There is no material under [{point.x:g}, {point.y:g}, {point.z:g}] mm.",
                    hint="Positions are model coordinates on the face, over solid material.",
                )
            out.append(ends)
        return out

    def depth_to(self, which: str) -> float:
        """The common depth of the next exit (``next``) or the last one (``all``)."""
        depths = [e[0 if which == "next" else -1] for e in self._exits()]
        if max(depths) - min(depths) > 1e-4:
            raise ToolError(
                "INVALID_PARAMETER",
                "The part is not equally thick under all positions.",
                hint="Use one hole op per thickness, or end: through_all.",
                details={"depths_mm": [round(d, 6) for d in depths]},
            )
        return depths[0]

    def sketch(
        self, diameter: float, *, start: float = 0.0, from_far: float | None = None, slot: float = 0.0
    ):
        """Circles (or slots of overall length ``slot``) at every position, on a plane parallel
        to the face: ``start`` below it, or ``start`` above the far side at depth ``from_far``."""
        doc = self.doc
        body = features.wrap(self.session, doc, self.face.obj) if not self.made else body_of(self.made[0])
        if self.made:
            support = self.support
        else:
            support = self.support = (body.Tip, self.face.sub)
        shape = self.face.shape
        placement = sketches.frame_for(self.normal, shape.CenterOfMass)
        if from_far is None:
            shift = self.normal * -start
            normal = self.normal
        else:
            shift = self.normal * -(from_far - start)
            normal = self.normal * -1
        placement = sketches.frame_for(normal, shape.CenterOfMass + shift)
        sketch = doc.addObject("Sketcher::SketchObject", "Hole_Positions")
        body.addObject(sketch)
        sketches.attach(sketch, support, placement)
        builder = sketches._Builder(sketch, 1.0)
        inverse = placement.inverse()
        for point in self.points:
            local = inverse.multVec(point)
            if slot:
                half = (slot - self.slot_width) / 2
                builder.add_slot(
                    {
                        "x1": local.x - half,
                        "y1": local.y,
                        "x2": local.x + half,
                        "y2": local.y,
                        "radius": diameter / 2,
                    },
                    False,
                )
            else:
                builder.add_circle({"cx": local.x, "cy": local.y, "radius": diameter / 2}, False)
        builder.apply()
        features.hide(sketch)
        return sketch, body

    slot_width = 0.0

    def check(self, diameter: float) -> None:
        import Part

        for point in self.points:
            if self.face.shape.distToShape(Part.Vertex(point))[0] > max(1.0, diameter):
                raise ToolError(
                    "POSITION_OFF_FACE",
                    f"[{point.x:g}, {point.y:g}, {point.z:g}] mm is not on face {self.face.index}.",
                    hint="Positions are model coordinates on the face; analyze_model(faces) shows a point on it.",
                )

    def done(self, feature, what: str) -> None:
        self.made.append(feature)
        features.finish_hole(self.doc, feature, body_of(feature)) if what == "hole" else features.finish(
            self.doc, feature, f"The {what}"
        )


# ---------------------------------------------------------------------------
# cutting
# ---------------------------------------------------------------------------


def _drill(site: _Site, spec: dict, depth: float | None, options: dict, **where):
    """One PartDesign Hole: plain, threaded, counterbored or countersunk; ``depth=None`` is through."""
    sketch, body = site.sketch(spec["diameter"], **where)
    hole = features._add(body, "PartDesign::Hole", "Hole")
    hole.Profile = sketch
    threaded = spec["type"] in ("tap", "pipe_tap", "straight_tap", "taper_tap")
    if spec.get("family"):
        hole.ThreadType, hole.ThreadSize = spec["family"], spec["size"]
    if spec.get("fit"):
        _set_fit(hole, spec["fit"])
    hole.Threaded = threaded and not spec.get("custom_drill")
    if spec["type"] in ("pipe_tap", "taper_tap") and spec["family"] == "NPT":
        if depth is None:  # "through all" is so long that the taper would close
            depth = site.depth_to("all") + 1.0 - where.get("start", 0.0)
            options = {**options, "drill_angle": 180.0}
        hole.Tapered = True
        hole.TaperedAngle = _PIPE_TAPER
    if threaded and not spec.get("custom_drill"):
        _threads(hole, spec, options)
    else:
        hole.ThreadType = "None" if spec.get("custom_drill") else hole.ThreadType
        hole.Diameter = spec["diameter"]
        if abs(hole.Diameter.Value - spec["diameter"]) > 1e-6:  # a table still drives it
            hole.ThreadType = "None"
            hole.Diameter = spec["diameter"]
    _head_cut(hole, spec)
    set_enum(hole, "DepthType", "ThroughAll" if depth is None else "Dimension")
    if depth is not None:
        hole.Depth = depth
    angle = options.get("drill_angle", 0.0 if spec["type"] == "straight" else 118.0)
    set_enum(hole, "DrillPoint", "Angled" if 0 < angle < 180 else "Flat")
    if 0 < angle < 180:
        hole.DrillPointAngle = angle
    hole.Reversed = bool(options.get("reverse"))
    site.done(hole, "hole")
    return hole


def _threads(hole, spec: dict, options: dict) -> None:
    if "thread_class" in options:
        known = hole.getEnumerationsOfProperty("ThreadClass") or []
        if options["thread_class"] not in known:
            raise ToolError(
                "INVALID_PARAMETER",
                f"Thread class {options['thread_class']!r} does not exist for {spec['family']}.",
                hint=f"One of: {', '.join(known)}.",
            )
        hole.ThreadClass = options["thread_class"]
    elif "6H" in (hole.getEnumerationsOfProperty("ThreadClass") or []):
        hole.ThreadClass = "6H"
    elif "2B" in (hole.getEnumerationsOfProperty("ThreadClass") or []):
        hole.ThreadClass = "2B"
    if "thread_depth" in options:
        set_enum(hole, "ThreadDepthType", "Dimension")
        hole.ThreadDepth = options["thread_depth"]
    if "CosmeticThread" in hole.PropertiesList:
        hole.CosmeticThread = bool(options.get("cosmetic_thread", True))


def _head_cut(hole, spec: dict) -> None:
    if "cbore" in spec:
        diameter, depth = spec["cbore"]
        set_enum(hole, "HoleCutType", "Counterbore")
    elif "csink" in spec:
        diameter, angle = spec["csink"]
        depth = spec.get("recess", 0.0)
        set_enum(hole, "HoleCutType", "Counterdrill" if depth else "Countersink")
    else:
        return
    hole.HoleCutCustomValues = True
    hole.HoleCutDiameter = diameter
    if "csink" in spec:
        hole.HoleCutCountersinkAngle = angle
    if depth:
        hole.HoleCutDepth = depth


def _bore(site: _Site, diameter: float, depth: float | None, **where):
    """A flat-bottomed cylinder or slot; ``depth=None`` cuts through everything."""
    sketch, body = site.sketch(diameter, **where)
    cut = features._add(body, "PartDesign::Pocket", "Bore")
    cut.Profile = sketch
    set_enum(cut, "Type", "ThroughAll" if depth is None else "Length")
    if depth is not None:
        cut.Length = depth
    site.done(cut, "bore")
    return cut


def _cone(site: _Site, wide: float, narrow: float, angle: float, **where):
    """A conical recess, ``wide`` at its start and ``narrow`` at its bottom."""
    depth = (wide - narrow) / 2 / math.tan(math.radians(angle / 2))
    sketch, body = site.sketch(wide, **where)
    cut = features._add(body, "PartDesign::Pocket", "Countersink")
    cut.Profile = sketch
    set_enum(cut, "Type", "Length")
    cut.Length = depth
    cut.TaperAngle = -angle / 2
    site.done(cut, "countersink")
    return cut


def _slots(site: _Site, spec: dict, depth: float | None, length: float) -> list:
    site.slot_width = spec["diameter"]
    if length <= spec["diameter"]:
        raise ToolError(
            "INVALID_PARAMETER",
            f"slot_length is the overall length, so it must exceed the slot's width of {spec['diameter']:g} mm.",
        )
    made = [_bore(site, spec["diameter"], depth, slot=length)]
    if "cbore" in spec:
        made.append(_bore(site, *spec["cbore"], slot=length))
    if "csink" in spec:
        recess = spec.get("recess", 0.0)
        if recess:
            made.append(_bore(site, spec["csink"][0], recess, slot=length))
        made.append(
            _cone(site, spec["csink"][0], spec["diameter"], spec["csink"][1], slot=length, start=recess)
        )
    return made


def create_hole_wizard(
    session,
    hole_type: str,
    face_index: int,
    positions: list,
    *,
    standard: str = "ISO",
    fastener=None,
    size=None,
    end: str = "blind",
    depth=None,
    diameter=None,
    fit=None,
    slot_length=None,
    options=None,
    unit=None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    if hole_type not in HOLE_TYPES:
        raise ToolError(
            "INVALID_PARAMETER", f"hole_type {hole_type!r} is not valid.", hint=", ".join(HOLE_TYPES)
        )
    if fit is not None and fit not in FITS:
        raise ToolError("INVALID_PARAMETER", f"fit {fit!r} is not valid.", hint=f"One of: {', '.join(FITS)}.")
    end = _check_end(end, depth)
    options = _check_options(options, converter, unit)
    spec = _describe_hole(hole_type, standard, fastener, size, fit, options)
    if diameter is not None:
        spec["diameter"] = converter.to_mm(diameter, unit)
        spec["custom_drill"] = spec["type"] in ("tap", "pipe_tap")
    if not spec.get("diameter"):
        raise ToolError("MISSING_PARAMETER", f"A {hole_type} hole needs size or diameter.")
    _apply_options(spec, options)
    site = _Site(session, doc, face_index, positions, converter, unit)
    site.check(spec["diameter"])
    blind = converter.to_mm(depth, unit) if end == "blind" else None
    if end in ("through_next", "up_to_next"):
        blind = site.depth_to("next")
        options.setdefault("drill_angle", 180.0)  # flat, so it stops at the next face
    far = site.depth_to("all") if "far_csink_diameter" in options else None
    if hole_type.endswith("_slot"):
        if slot_length is None:
            raise ToolError("MISSING_PARAMETER", f"A {hole_type} needs slot_length.")
        made = _slots(site, spec, blind, converter.to_mm(slot_length, unit))
    else:
        made = [_drill(site, spec, blind, options)]
    if far is not None:
        made.append(
            _cone(
                site,
                options["far_csink_diameter"],
                spec["diameter"],
                options.get("far_csink_angle", 90.0),
                from_far=far,
            )
        )
    return _hole_report(doc, made, spec, len(positions))


def _hole_report(doc, made: list, spec: dict, count: int) -> dict:
    out = {"feature": made[0].Label, "holes": count, "diameter_mm": round(spec["diameter"], 6)}
    if len(made) > 1:
        out["features"] = [m.Label for m in made]
    for key in ("standard", "fastener", "size", "family", "fit"):
        if spec.get(key):
            out["thread_table" if key == "family" else key] = spec[key]
    if "cbore" in spec:
        out["cbore_mm"] = [round(v, 6) for v in spec["cbore"]]
    if "csink" in spec:
        out["csink_mm_deg"] = [round(v, 6) for v in spec["csink"]]
    return {**out, "body": selection.body_summary(doc)}


# ---------------------------------------------------------------------------
# holes stacked from elements
# ---------------------------------------------------------------------------

_ELEMENT_HOLE = {
    "counterbore": "counterbore",
    "countersink": "countersink",
    "straight": "hole",
    "straight_tap": "tap",
    "taper_tap": "pipe_tap",
}


def _element(raw: dict, converter, unit) -> dict:
    kind = raw.get("type")
    if kind not in ADVANCED_ELEMENT_TYPES:
        raise ToolError(
            "INVALID_PARAMETER",
            f"Element type {kind!r} is not valid.",
            hint=", ".join(ADVANCED_ELEMENT_TYPES),
        )
    custom = _check_options(
        {
            **(raw.get("custom") or {}),
            **({"thread_class": raw["thread_class"]} if raw.get("thread_class") else {}),
        },
        converter,
        unit,
    )
    spec: dict = {"type": _ELEMENT_HOLE[kind]}
    if raw.get("size") is not None:
        head = {"cbore_diameter": 1, "csink_diameter": 1} if raw.get("diameter") is not None else custom
        spec = _describe_hole(
            _ELEMENT_HOLE[kind],
            raw.get("standard") or "ISO",
            raw.get("fastener"),
            raw["size"],
            raw.get("fit"),
            head,
        )
    diameter = converter.to_mm(raw["diameter"], unit) if raw.get("diameter") is not None else None
    depth = converter.to_mm(raw["depth"], unit) if raw.get("depth") is not None else None
    if kind == "counterbore":
        given = spec.get("cbore", (None, None))
        spec["diameter"] = diameter or custom.get("cbore_diameter") or given[0]
        depth = depth if depth is not None else custom.get("cbore_depth") or given[1]
    elif kind == "countersink":
        given = spec.get("csink", (None, 90.0))
        spec["diameter"] = diameter or custom.get("csink_diameter") or given[0]
        spec["angle"] = float(raw.get("angle") or custom.get("csink_angle") or given[1])
    elif diameter is not None:
        spec["diameter"] = diameter
        spec["custom_drill"] = kind != "straight"
    if not spec.get("diameter"):
        raise ToolError("MISSING_PARAMETER", f"A {kind} element needs size or diameter.")
    end = raw.get("end") or ("blind" if depth is not None else "through_all")
    if kind != "countersink":
        _check_end(end, depth)
    spec.update(kind=kind, depth=depth, end=end, options=custom)
    return spec


def _stack(site: _Site, elements: list[dict], far: float | None) -> list:
    """Cut one side's elements in order, each starting where the one before it ended."""
    made, start = [], 0.0
    for position, spec in enumerate(elements):
        where = {"start": start, "from_far": far}
        following = elements[position + 1]["diameter"] if position + 1 < len(elements) else None
        through = spec["end"] != "blind"
        if through and position + 1 < len(elements):
            raise ToolError("INVALID_PARAMETER", "Only the last element of a stack can go through.")
        depth = None if through else spec["depth"]
        if spec["end"] in ("through_next", "up_to_next"):
            depth = site.depth_to("next") - start
        if spec["kind"] == "countersink":
            narrow = following or 0.0
            if spec["depth"] is not None:
                narrow = spec["diameter"] - 2 * spec["depth"] * math.tan(math.radians(spec["angle"] / 2))
            if not 0 <= narrow < spec["diameter"]:
                raise ToolError(
                    "INVALID_PARAMETER",
                    "A countersink must be wider than the element after it.",
                    hint="Swap them.",
                )
            made.append(_cone(site, spec["diameter"], max(narrow, 0.02), spec["angle"], **where))
            depth = (spec["diameter"] - narrow) / 2 / math.tan(math.radians(spec["angle"] / 2))
        elif spec["kind"] in ("straight_tap", "taper_tap"):
            made.append(
                _drill(
                    site,
                    {**spec, "type": spec["type"]},
                    depth,
                    {"drill_angle": 180.0, **spec["options"]},
                    **where,
                )
            )
        else:
            made.append(_bore(site, spec["diameter"], depth, **where))
        start += depth or 0.0
    return made


def create_advanced_hole(
    session, face_index: int, positions: list, near: list, far=None, *, unit=None, converter=None
) -> dict:
    doc = session.require_doc("PART")
    if not near:
        raise ToolError("MISSING_PARAMETER", "near lists at least one element.")
    near_specs = [_element(e, converter, unit) for e in near]
    far_specs = [_element(e, converter, unit) for e in far or ()]
    site = _Site(session, doc, face_index, positions, converter, unit)
    site.check(near_specs[0]["diameter"])
    thickness = site.depth_to("all") if far_specs else None
    made = _stack(site, near_specs, None)
    if far_specs:
        made += _stack(site, far_specs, thickness)
    return {
        "feature": made[0].Label,
        "features": [m.Label for m in made],
        "holes": len(positions),
        "elements": [
            {
                "type": s["kind"],
                "diameter_mm": round(s["diameter"], 6),
                **({"size": s["size"]} if s.get("size") else {}),
            }
            for s in near_specs + far_specs
        ],
        "body": selection.body_summary(doc),
    }
