"""Cutting tools and starting feeds for :mod:`freecad_mcp.cad.ops.cam`."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..util.result import ToolError, one_of, require_positive

#: tool type -> FreeCAD's shape file and shape name.
SHAPES = {
    "endmill": ("endmill", "Endmill"),
    "ballend": ("ballend", "Ballend"),
    "bullnose": ("bullnose", "Bullnose"),
    "chamfer": ("chamfer", "Chamfer"),
    "vbit": ("v-bit", "VBit"),
    "drill": ("drill", "Drill"),
    "tap": ("tap", "Tap"),
    "thread_mill": ("thread-mill", "ThreadMill"),
}
#: tool field -> kind, as :func:`..options.parse_options` reads them.
FIELDS = {
    "type": "text", "name": "text", "number": "int", "diameter": "length", "length": "length", "cutting_height": "length",
    "shank_diameter": "length", "angle": "angle", "corner_radius": "length", "tip_diameter": "length", "pitch": "length",
    "flutes": "int", "speed": "number", "feed": "length", "plunge": "length",
}  # fmt: skip
_POINTED = ("chamfer", "vbit", "drill")
_DEFAULT_ANGLE = {"chamfer": 90.0, "vbit": 60.0, "drill": 118.0}

#: Starting values for carbide tools: cutting speed (m/min), and feed per tooth and turn as a
#: share of the diameter, for milling and for drilling. On the careful side.
MATERIALS = {
    "aluminium": (180.0, 0.008, 0.015),
    "brass": (120.0, 0.007, 0.015),
    "steel": (80.0, 0.005, 0.010),
    "stainless": (50.0, 0.004, 0.008),
    "plastic": (200.0, 0.010, 0.020),
    "wood": (300.0, 0.012, 0.020),
}
_ALIASES = {"aluminum": "aluminium", "stainless steel": "stainless"}
#: A drill or tap runs slower than a milling cutter of the same size.
_SLOWER = {"drill": 0.4, "tap": 0.08}


@dataclass
class CutterSpec:
    kind: str
    number: int
    label: str
    values: dict
    speed: float
    feed: float
    plunge: float
    controller: object = None
    guessed: list[str] = field(default_factory=list)

    @property
    def diameter(self) -> float:
        return self.values["diameter"]

    @property
    def tip_angle(self) -> float:
        """Included angle of a pointed tool; 180 for a flat one."""
        return self.values.get("angle") or _DEFAULT_ANGLE.get(self.kind, 180.0)

    def profile(self, radius):
        """How far the tool's surface is above its tip, at ``radius`` from the axis."""
        import numpy as np

        if self.kind == "ballend":
            r = self.diameter / 2
            return r - np.sqrt(np.maximum(r * r - radius * radius, 0))
        if self.kind == "bullnose":
            corner = min(self.values.get("corner_radius", self.diameter / 8), self.diameter / 2)
            out = np.maximum(radius - (self.diameter / 2 - corner), 0)
            return corner - np.sqrt(np.maximum(corner * corner - out * out, 0))
        if self.kind in _POINTED:
            tip = self.values.get("tip_diameter", 0.0) / 2
            return np.maximum(radius - tip, 0) / math.tan(math.radians(self.tip_angle / 2))
        return np.zeros_like(radius)


def read(entry: dict, number: int, material: str | None, max_speed: float) -> CutterSpec:
    """A tool from its (already converted) fields, with starting feeds where none are given."""
    label = f"tools[{number - 1}]"
    kind = one_of(entry.get("type", "endmill"), f"{label}.type", tuple(SHAPES))
    diameter = require_positive(entry.get("diameter"), f"{label}.diameter")
    values = {
        k: v for k, v in entry.items() if k not in ("type", "name", "number", "speed", "feed", "plunge")
    }
    for key, value in values.items():
        require_positive(value, f"{label}.{key}")
    speed, feed, plunge = entry.get("speed"), entry.get("feed"), entry.get("plunge")
    guessed = [n for n, v in (("speed", speed), ("feed", feed), ("plunge", plunge)) if v is None]
    if guessed:
        speed, feed, plunge = _starting(kind, values, material, max_speed, speed, feed, plunge, label)
    pointed = f" {values.get('angle') or _DEFAULT_ANGLE[kind]:g} deg" if kind in ("vbit", "chamfer") else ""
    return CutterSpec(
        kind, entry.get("number") or number, entry.get("name") or f"{diameter:g} mm {kind.replace('_', ' ')}{pointed}",
        values, speed, feed, plunge, guessed=guessed,
    )  # fmt: skip


def _starting(
    kind, values, material, max_speed, speed, feed, plunge, label: str
) -> tuple[float, float, float]:
    name = _ALIASES.get(str(material).lower(), str(material).lower()) if material else None
    if name not in MATERIALS:
        raise ToolError(
            "MISSING_PARAMETER",
            f"{label} needs speed (rpm), feed and plunge (per minute)"
            + (f"; there are no values for '{material}'." if material else "."),
            hint=f"Or give material ({', '.join(MATERIALS)}) to start from careful values.",
        )
    cutting, per_tooth, per_turn = MATERIALS[name]
    diameter = values["diameter"]
    if speed is None:
        speed = min(max_speed, cutting * _SLOWER.get(kind, 1.0) * 1000 / (math.pi * diameter))
        speed = float(round(speed, -2) if speed > 1000 else round(speed, -1) or 10)
    if kind == "tap":
        feed = plunge = speed * values.get("pitch", diameter * 0.15)
        return speed, feed, plunge
    along = speed * per_turn * diameter
    if feed is None:
        feed = along if kind == "drill" else speed * values.get("flutes", 2) * per_tooth * diameter
        feed = float(max(1, round(feed, -1) or round(feed)))
    if plunge is None:
        plunge = float(max(1, round(along if kind == "drill" else feed / 3)))
    return speed, feed, plunge


def make(doc, job, spec: CutterSpec):
    """The tool and its controller in the job."""
    from Path.Tool import Controller
    from Path.Tool.toolbit import ToolBit

    shape, kind = SHAPES[spec.kind]
    v, d = spec.values, spec.diameter
    length = v.get("length") or max(50.0, 4 * d)
    parameters = {"Diameter": f"{d} mm", "Length": f"{length} mm", "Flutes": v.get("flutes", 2)}
    if spec.kind != "drill":
        parameters["ShankDiameter"] = f"{v.get('shank_diameter', d)} mm"
    if spec.kind in ("endmill", "ballend", "bullnose"):
        parameters["CuttingEdgeHeight"] = f"{v.get('cutting_height') or min(4 * d, length * 0.6)} mm"
    if spec.kind == "bullnose":
        parameters["CornerRadius"] = f"{v.get('corner_radius', d / 8)} mm"
    if spec.kind in ("chamfer", "vbit"):
        tip = v.get("tip_diameter", 0.0 if spec.kind == "vbit" else d / 10)
        spec.values["tip_diameter"] = tip
        parameters |= {"CuttingEdgeAngle": f"{spec.tip_angle} deg", "TipDiameter": f"{tip} mm"}
        parameters["CuttingEdgeHeight"] = f"{(d - tip) / 2 / math.tan(math.radians(spec.tip_angle / 2))} mm"
    if spec.kind == "drill":
        parameters["TipAngle"] = f"{spec.tip_angle} deg"
    if spec.kind == "tap" and "pitch" in v:
        parameters["Pitch"] = f"{v['pitch']} mm"
    if spec.kind == "thread_mill":
        neck = v.get("shank_diameter", d) * 0.6
        parameters |= {"NeckDiameter": f"{neck} mm", "NeckLength": f"{length * 0.5} mm"}
    bit = ToolBit.from_dict(
        {
            "version": 2,
            "name": spec.label,
            "shape": f"{shape}.fcstd",
            "shape-type": kind,
            "parameter": parameters,
            "attribute": {},
        }
    )
    tool = bit.attach_to_doc(doc)
    controller = Controller.Create(f"T{spec.number} {spec.label}", tool=tool, toolNumber=spec.number)
    controller.HorizFeed = f"{spec.feed} mm/min"
    controller.VertFeed = f"{spec.plunge} mm/min"
    controller.SpindleSpeed = spec.speed
    job.Proxy.addToolController(controller)
    spec.controller = controller
    return controller
