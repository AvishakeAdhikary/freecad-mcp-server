"""Machining: a CAM job with stock, tools and operations, checked, and written as G-code.

One call makes the whole job. Every tool path is then run against a height map of the stock,
so the answer says whether it cuts into the part or leaves material (:mod:`..cam_check`).
The job stays in the document as an ordinary CAM workbench job. Lengths in mm, feeds per minute.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
from dataclasses import dataclass

from ...util.result import ToolError, one_of, require_positive
from .. import cam_check, cam_tools, selection
from ..fem_mesh import _selected
from ..options import parse_options
from ..session import app, gui, hide, is_type, user_path

_VERTICAL = 1e-6


@dataclass(frozen=True)
class Kind:
    """One operation type: FreeCAD's module, its own fields, and what it works on."""

    module: str
    fields: dict
    summary: str
    #: ``none``, ``faces``, ``faces?`` (optional), ``holes`` (optional, found by themselves) or ``edges``.
    on: str = "none"
    tools: tuple[str, ...] = ()


_MILLS = ("endmill", "ballend", "bullnose")
_COMMON = {
    "name": "text", "tool": "text", "step_down": "length", "start_z": "length", "final_z": "length", "extra_depth": "length",
    "coolant": "text",
}  # fmt: skip
OPERATIONS: dict[str, Kind] = {
    "face": Kind(
        "MillFacing", {"step_over": "number", "pattern": "text"}, "Level the top of the stock down to the part.", tools=_MILLS,
    ),
    "profile": Kind(
        "Profile",
        {"side": "text", "direction": "text", "leave": "length", "tabs": "int", "tab_width": "length", "tab_height": "length"},
        "Cut around the part, or around faces. tabs hold it in the stock.", "faces?", _MILLS,
    ),
    "pocket": Kind(
        "PocketShape", {"step_over": "number", "pattern": "text", "direction": "text", "leave": "length"},
        "Clear a pocket; faces are its floors.", "faces", _MILLS,
    ),
    "adaptive": Kind(
        "Adaptive", {"step_over": "number", "leave": "length", "side": "text"},
        "Clear a pocket with an even load and a spiral entry; best in metal.", "faces", _MILLS,
    ),
    "drill": Kind(
        "Drilling", {"peck": "length", "dwell": "number", "tip_through": "bool"},
        "Drill round holes; by default all of the drill's size.", "holes", ("drill",),
    ),
    "tap": Kind("Tapping", {"dwell": "number"}, "Tap round holes.", "holes", ("tap",)),
    "bore": Kind(
        "Helix", {"direction": "text", "leave": "length"}, "Mill round holes larger than the tool in a spiral.", "holes", _MILLS,
    ),
    "thread_mill": Kind(
        "ThreadMilling", {"major_diameter": "length", "pitch": "length", "passes": "int", "left_hand": "bool"},
        "Mill an inside thread in round holes.", "holes", ("thread_mill",),
    ),
    "deburr": Kind(
        "Deburr", {"width": "length", "tip_depth": "length"},
        "Chamfer edges with a pointed tool.", "edges", ("chamfer", "vbit"),
    ),
    "engrave": Kind(
        "Engrave", {"depth": "length"}, "Follow edges or a sketch (such as text) with the tool's centre.", "edges", (),
    ),
}  # fmt: skip
#: Operations that are meant to cut into the modelled part.
_INTO_PART = ("tap", "thread_mill", "deburr", "engrave")
_COOLANT = {"none": "None", "flood": "Flood", "mist": "Mist"}
_FACE_PATTERNS = {"zigzag": "ZigZag", "one_way": "Directional", "spiral": "Spiral Rectangular"}
#: The same for the facing operation before FreeCAD 26.3, which has no one-way passes.
_OLD_FACE_PATTERNS = {"zigzag": "ZigZag", "spiral": "Offset"}
_POCKET_PATTERNS = {"offset": "Offset", "zigzag": "ZigZag", "line": "Line", "grid": "Grid"}
#: side of the part that faces the spindle -> its outward normal.
SIDES = {
    "top": (0, 0, 1),
    "bottom": (0, 0, -1),
    "front": (0, -1, 0),
    "back": (0, 1, 0),
    "left": (-1, 0, 0),
    "right": (1, 0, 0),
}
ORIGINS = ("model", "stock_corner", "stock_center", "bottom_corner")
_STOCK = {
    "margin": "length",
    "top": "length",
    "bottom": "length",
    "length": "length",
    "width": "length",
    "height": "length",
    "diameter": "length",
}
SHOWS = ("path", "result")


def _module_of(kind: Kind) -> str:
    """FreeCAD's module for an operation. Before 26.3 facing was a pocket on the stock, ``MillFace``."""
    if kind.module == "MillFacing" and importlib.util.find_spec("Path.Op.MillFacing") is None:
        return "MillFace"
    return kind.module


def cam_job(
    session,
    action: str = "create",
    *,
    operations=None,
    tools=None,
    stock=None,
    material: str | None = None,
    side: str = "top",
    origin: str = "model",
    post: str = "grbl",
    output_path: str | None = None,
    inches: bool = False,
    max_speed: float = 24000,
    show: str | None = None,
    view="isometric",
    picture_path: str | None = None,
    width: int = 800,
    height: int = 600,
    name: str = "Job",
    unit: str | None = None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART")
    action = one_of(action, "action", ("create", "results", "delete"))
    if action == "delete":
        return {"action": action, "deleted": _delete(doc, _require(doc, name))}
    if show is not None:
        show = one_of(show, "show", SHOWS)
    if action == "create":
        job = _Builder(session, doc, unit, converter).build(
            name,
            operations,
            tools,
            stock,
            material,
            one_of(side, "side", SIDES),
            one_of(origin, "origin", ORIGINS),
            max_speed,
        )
    else:
        job = _require(doc, name)
    out = {"action": action, "name": job.Label}
    paths, piece = _report(job, out)
    if output_path:
        out["gcode"] = _export(job, post, output_path, inches)
    if show or picture_path:
        from . import rendering

        size = rendering._size(width, height)
        if (show or "path") == "path":
            pixels = cam_check.path_picture([m.Shape for m in job.Model.Group], paths, view, *size)
        else:
            pixels = cam_check.result_picture(piece, view, *size)
        out |= rendering._deliver(pixels, picture_path, {})
    return out


# ---------------------------------------------------------------------------
# building the job
# ---------------------------------------------------------------------------


class _Builder:
    def __init__(self, session, doc, unit, converter):
        self.session, self.doc, self.unit, self.converter = session, doc, unit, converter
        self.job = None
        self.tools: list[cam_tools.CutterSpec] = []
        self.warnings: list[str] = []
        self.record: list[dict] = []

    def build(self, name, operations, tools, stock, material, side, origin, max_speed):
        if not isinstance(operations, (list, tuple)) or not operations:
            raise ToolError(
                "MISSING_PARAMETER",
                "operations is a list of what to machine.",
                hint=f"Types: {', '.join(OPERATIONS)}.",
            )
        given = [self._checked(i, item) for i, item in enumerate(operations)]
        if not isinstance(tools, (list, tuple)) or not tools:
            raise ToolError(
                "MISSING_PARAMETER", "tools is a list such as [{'type': 'endmill', 'diameter': 6}]."
            )
        self.tools = [
            cam_tools.read(
                self._options(t, cam_tools.FIELDS, f"tools[{i}]"),
                i + 1,
                material,
                require_positive(max_speed, "max_speed"),
            )
            for i, t in enumerate(tools)
        ]
        bodies = selection.results(self.doc, sheets=False)
        if not bodies:
            raise ToolError("NO_SOLID_BODY", "There is no solid to machine.")
        old = _find(self.doc, name)
        if old is not None:
            _delete(self.doc, old)
        self.faces, self.edges = selection.faces(self.doc), selection.edges(self.doc)

        from Path.Main import Job

        self.job = Job.Create("Job", bodies)
        self.job.Label = str(name)
        first = list(self.job.Tools.Group)
        self.clones = dict(zip([b.Name for b in bodies], self.job.Model.Group, strict=True))
        self._place(side, origin, stock)
        for spec in self.tools:
            cam_tools.make(self.doc, self.job, spec)
        for controller in first:  # FreeCAD's example tool
            _remove(self.doc, [controller, *_tool_parts(controller)])
        self.doc.recompute()
        for item in given:
            self._operation(item)
        self._remember(side, origin)
        return self.job

    def _options(self, given, kinds: dict, label: str) -> dict:
        if not isinstance(given, dict):
            raise ToolError("INVALID_PARAMETER", f"{label} is an object.")
        return parse_options(given, kinds, label, self.converter, self.unit)

    def _checked(self, number: int, item) -> dict:
        label = f"operations[{number}]"
        if not isinstance(item, dict):
            raise ToolError("INVALID_PARAMETER", f"{label} is an object such as {{'type': 'profile'}}.")
        if item.get("type") in ("surface", "waterline"):
            raise ToolError(
                "UNSUPPORTED_CAPABILITY",
                "Free 3D surfacing needs the OpenCAMLib library, which FreeCAD does not include.",
                hint="Pockets at several depths (step_down) come close.",
            )
        kind = one_of(item.get("type"), f"{label}.type", tuple(OPERATIONS))
        spec = OPERATIONS[kind]
        plain = {k: v for k, v in item.items() if k not in ("type", "faces", "edges", "sketch")}
        out = self._options(plain, {**_COMMON, **spec.fields}, label)
        targets = {k: item[k] for k in ("faces", "edges", "sketch") if item.get(k) is not None}
        allowed = {"none": (), "edges": ("edges", "sketch") if kind == "engrave" else ("edges",)}.get(
            spec.on, ("faces",)
        )
        stray = sorted(set(targets) - set(allowed))
        if stray:
            raise ToolError("INVALID_PARAMETER", f"{label}: a {kind} takes no {', '.join(stray)}.")
        if spec.on in ("faces", "edges") and not targets:
            raise ToolError("MISSING_PARAMETER", f"{label}: a {kind} needs {' or '.join(allowed)}.")
        return {"type": kind, "label": label, "targets": targets, **out}

    # -- where the part lies -----------------------------------------------------

    def _place(self, side: str, origin: str, stock) -> None:
        """Turn the chosen side up, move the zero point, and put the stock around the part."""
        from Path.Main import Stock

        vector, still = app().Vector, app().Rotation()
        turn = app().Placement(vector(), app().Rotation(vector(*SIDES[side]), vector(0, 0, 1)))
        self._move(turn)
        given = self._options(stock or {}, _STOCK, "stock")
        low, high = self._blank(given)
        middle = (low + high) * 0.5
        zero = {
            "model": vector(),
            "stock_corner": vector(low.x, low.y, high.z),
            "stock_center": vector(middle.x, middle.y, high.z),
            "bottom_corner": low,
        }[origin]
        self._move(app().Placement(zero * -1, still))
        low, high = low - zero, high - zero
        size, old = high - low, self.job.Stock
        if "diameter" in given:
            foot = vector((low.x + high.x) / 2, (low.y + high.y) / 2, low.z)
            blank = Stock.CreateCylinder(
                self.job, given["diameter"] / 2, size.z, app().Placement(foot, still)
            )
        else:
            blank = Stock.CreateBox(self.job, size, app().Placement(low, still))
        self.job.Stock = blank
        if old is not None and old is not blank and self.doc.getObject(old.Name) is not None:
            self.doc.removeObject(old.Name)
        self.doc.recompute()
        self.bounds = self._model_box()

    def _move(self, placement) -> None:
        for model in self.job.Model.Group:
            model.Placement = placement * model.Placement
        self.doc.recompute()

    def _model_box(self):
        box = app().BoundBox()
        for model in self.job.Model.Group:
            box.add(model.Shape.BoundBox)
        return box

    def _blank(self, given: dict):
        """The lowest and highest corner of the stock: a margin, a box of a given size, or a round bar."""
        vector, box = app().Vector, self._model_box()
        sized = {k for k in ("length", "width", "height") if k in given}
        tall = given.get("height", box.ZLength)
        if "diameter" in given:
            wide = given["diameter"]
            self._fits(
                wide,
                (box.XLength**2 + box.YLength**2) ** 0.5 if self._cornered() else box.XLength,
                "diameter",
            )
            half = vector(wide / 2, wide / 2, 0)
        elif sized:
            if len(sized) < 3:
                raise ToolError(
                    "INVALID_PARAMETER",
                    "stock needs length, width and height together (or margin, or diameter).",
                )
            self._fits(given["length"], box.XLength, "length")
            self._fits(given["width"], box.YLength, "width")
            half = vector(given["length"] / 2, given["width"] / 2, 0)
        else:
            margin = given.get("margin", 0.0)
            return (
                vector(box.XMin - margin, box.YMin - margin, box.ZMin - given.get("bottom", 0.0)),
                vector(box.XMax + margin, box.YMax + margin, box.ZMax + given.get("top", 0.0)),
            )
        self._fits(tall, box.ZLength, "height")
        foot = vector(box.Center.x, box.Center.y, box.ZMin)
        return foot - half, foot + half + vector(0, 0, tall)

    def _cornered(self) -> bool:
        return any(
            f.Surface.TypeId == "Part::GeomPlane" and abs(f.normalAt(0, 0).z) < 0.5
            for m in self.job.Model.Group
            for f in m.Shape.Faces
        )

    @staticmethod
    def _fits(value: float, need: float, key: str) -> None:
        if value < need - 1e-6:
            raise ToolError(
                "INVALID_PARAMETER", f"stock.{key} {value:g} mm is smaller than the part ({need:.4g} mm)."
            )

    # -- one operation -----------------------------------------------------------

    def _operation(self, item: dict) -> None:
        kind = OPERATIONS[item["type"]]
        spec = self._tool(item, kind)
        for base, depths, extra in self._targets(item, kind, spec):
            name = _module_of(kind)
            module = importlib.import_module(f"Path.Op.{name}")
            label = item.get("name") or item["type"]
            op = self._create(module, label, spec)
            if gui():
                _dress(op, name)
            op.Label = label
            op.ToolController = spec.controller
            if base:
                op.Base = base
            if extra and hasattr(op, "BaseShapes"):
                op.BaseShapes = extra
            if "step_down" in item:
                _set(op, "StepDown", require_positive(item["step_down"], f"{item['label']}.step_down"))
            if "coolant" in item:
                op.CoolantMode = _COOLANT[one_of(item["coolant"], f"{item['label']}.coolant", _COOLANT)]
            self._depths(op, item, depths)
            getattr(self, f"_{item['type']}", lambda *_: None)(op, item, spec)
            self.doc.recompute()
            self._verify(op, item, spec)
            shown = self._tabs(op, item, spec) if item.get("tabs") else op
            self.record.append(
                {"operation": shown.Name, "type": item["type"], "tool": self.tools.index(spec)}
            )

    def _create(self, module, label: str, spec):
        """A new operation. The job shows FreeCAD only the tool it will use.

        With several to choose from, FreeCAD would ask in its window, and before 26.3 it fails without one.
        """
        tools = list(self.job.Tools.Group)
        self.job.Tools.Group = [spec.controller]
        try:
            return module.Create(label, parentJob=self.job)
        finally:
            self.job.Tools.Group = tools

    def _tool(self, item: dict, kind: Kind) -> cam_tools.CutterSpec:
        wanted = item.get("tool")
        if wanted is None:
            fitting = [t for t in self.tools if not kind.tools or t.kind in kind.tools]
            if len(fitting) == 1:
                return fitting[0]
            raise ToolError(
                "MISSING_PARAMETER",
                f"{item['label']} needs tool: "
                + (
                    f"{len(fitting)} of the tools could do a {item['type']}."
                    if fitting
                    else f"none of them is a {' or '.join(kind.tools)}."
                ),
                hint=f"Tools by number: {', '.join(f'{t.number} = {t.label}' for t in self.tools)}.",
            )
        found = next((t for t in self.tools if str(wanted) in (str(t.number), t.label)), None)
        if found is None:
            raise ToolError(
                "INVALID_PARAMETER", f"{item['label']}: there is no tool '{wanted}'.",
                hint=f"Tools by number: {', '.join(f'{t.number} = {t.label}' for t in self.tools)}.",
            )  # fmt: skip
        if kind.tools and found.kind not in kind.tools:
            raise ToolError(
                "INVALID_PARAMETER",
                f"{item['label']}: a {item['type']} needs a {' or '.join(kind.tools)}, not a {found.kind}.",
            )
        return found

    def _targets(self, item: dict, kind: Kind, spec):
        """``(Base, (top, bottom) or None, sketch shapes)`` per FreeCAD operation.

        Holes of different depths become separate operations: FreeCAD would drill them all to
        the deepest one.
        """
        targets = item["targets"]
        if "sketch" in targets:
            from ..session import require_object

            if self.job.Model.Group[0].Placement != app().Placement():
                raise ToolError(
                    "INVALID_PARAMETER", "A sketch can only be engraved with side='top' and origin='model'."
                )
            return [([], None, [require_object(self.doc, targets["sketch"], "sketch")])]
        if kind.on == "holes":
            groups: dict[tuple, list] = {}
            for entity in self._holes(item, spec):
                box = self._machined(entity).BoundBox
                groups.setdefault((round(box.ZMax, 4), round(box.ZMin, 4)), []).append(entity)
            return [
                (self._base(entities), depths, None)
                for depths, entities in sorted(groups.items(), reverse=True)
            ]
        if not targets:
            return [([], None, None)]
        noun = "face" if "faces" in targets else "edge"
        return [(self._base(self._entities(targets[f"{noun}s"], noun)), None, None)]

    def _entities(self, wanted, noun: str) -> list:
        everything = self.faces if noun == "face" else self.edges
        if isinstance(wanted, (int, dict)) and not isinstance(wanted, bool):
            wanted = [wanted]
        if not isinstance(wanted, (list, tuple)) or not wanted:
            raise ToolError("INVALID_PARAMETER", f"{noun}s is a list of {noun} numbers.")
        numbers: list = []
        for one in wanted:
            numbers += _selected(self.session, one) if isinstance(one, dict) else [one]
        return [selection.by_index(everything, n, noun) for n in dict.fromkeys(numbers)]

    def _base(self, entities: list) -> list:
        """Entities of the model as FreeCAD's ``Base``: the same names on the job's copies."""
        out: dict[str, list[str]] = {}
        for entity in entities:
            out.setdefault(entity.obj.Name, []).append(entity.sub)
        return [(self.clones[name], tuple(subs)) for name, subs in out.items()]

    def _machined(self, entity):
        return self.clones[entity.obj.Name].Shape.getElement(entity.sub)

    def _holes(self, item: dict, spec) -> list:
        """The named round faces, or every upright hole of the tool's size."""
        chosen = self._entities(item["targets"]["faces"], "face") if "faces" in item["targets"] else None
        upright = [e for e in chosen or self.faces if self._is_hole(self._machined(e)) and self._open(e)]
        if chosen:
            if len(upright) < len(chosen):
                raise ToolError(
                    "INVALID_PARAMETER", f"{item['label']}: only round holes that open towards the spindle can be used.",
                    hint="Pick the cylindrical face of each hole, and set side when they open on another side.",
                )  # fmt: skip
            return upright
        sizes = {round(2 * self._machined(e).Surface.Radius, 3) for e in upright}
        if item["type"] == "drill":
            upright = [
                e
                for e in upright
                if abs(2 * self._machined(e).Surface.Radius - spec.diameter) < 0.02 * spec.diameter + 0.05
            ]
        elif item["type"] == "bore":
            upright = [e for e in upright if 2 * self._machined(e).Surface.Radius > spec.diameter * 1.01]
        elif len(sizes) > 1:
            raise ToolError(
                "MISSING_PARAMETER",
                f"{item['label']}: name the faces; there are holes of {len(sizes)} sizes.",
            )
        if not upright:
            raise ToolError(
                "ENTITY_NOT_FOUND",
                f"{item['label']}: there is no hole for the {spec.label}.",
                hint=f"Hole diameters on this side: {', '.join(f'{s:g}' for s in sorted(sizes)) or 'none'}.",
            )
        return upright

    def _open(self, entity) -> bool:
        """Whether a tool from above reaches the hole: a blind hole of the other side is closed."""
        face = self._machined(entity)
        axis = face.Surface.Center
        above = app().Vector(axis.x, axis.y, face.BoundBox.ZMax + 0.01)
        return not any(m.Shape.isInside(above, 1e-6, True) for m in self.job.Model.Group)

    @staticmethod
    def _is_hole(face) -> bool:
        if face.Surface.TypeId != "Part::GeomCylinder" or abs(abs(face.Surface.Axis.z) - 1) > _VERTICAL:
            return False
        point = selection.interior_point(face)
        axis = face.Surface.Center
        inward = app().Vector(axis.x - point.x, axis.y - point.y, 0)
        full = abs((face.ParameterRange[1] - face.ParameterRange[0]) - 6.283185307) < 1e-3
        return full and selection.normal_at(face, point).dot(inward) > 0

    def _depths(self, op, item: dict, depths) -> None:
        if depths and "start_z" not in item and hasattr(op, "StartDepth"):
            pass  # from the top of the stock, which is always safe
        if "start_z" in item:
            _set(op, "StartDepth", item["start_z"])
        final = item.get("final_z", depths[1] if depths else None)
        if final is None and item.get("extra_depth"):
            self.doc.recompute()
            final = op.OpFinalDepth.Value if hasattr(op, "OpFinalDepth") else None
        if final is not None and hasattr(op, "FinalDepth"):
            _set(op, "FinalDepth", final - item.get("extra_depth", 0.0))

    # -- the fields of each type ---------------------------------------------------

    def _face(self, op, item, spec) -> None:
        pattern = one_of(item.get("pattern", "zigzag"), "pattern", _FACE_PATTERNS)
        if hasattr(op, "BoundaryShape"):
            self._old_face(op, item, pattern, spec)
        else:
            op.ClearingPattern = _FACE_PATTERNS[pattern]
        op.StepOver = int(_share(item, 60))
        if "final_z" not in item:
            _set(op, "FinalDepth", self.bounds.ZMax)

    def _old_face(self, op, item, pattern: str, spec) -> None:
        """``MillFace``: it clears the outline of the stock, but does nothing without a face as base."""
        if pattern not in _OLD_FACE_PATTERNS:
            raise ToolError(
                "UNSUPPORTED_CAPABILITY",
                f"{item['label']}: facing with pattern '{pattern}' needs FreeCAD 26.3 or later.",
                hint="Use pattern 'zigzag'.",
            )
        tops = [
            ((round(face.BoundBox.ZMax, 4), face.BoundBox.ZMin), model, number)  # a flat top before a wall
            for model in self.job.Model.Group
            for number, face in enumerate(model.Shape.Faces, start=1)
        ]
        _, model, number = max(tops, key=lambda top: top[0])
        op.Base = [(model, (f"Face{number}",))]
        op.BoundaryShape = "Stock"
        op.ClearingPattern = _OLD_FACE_PATTERNS[pattern]
        op.ZigZagAngle = 0.0
        # Past the edge, or the round tool leaves the corners. Rings fail from half the diameter on.
        op.ExtraOffset = spec.diameter / (4 if pattern == "spiral" else 2)

    def _profile(self, op, item, spec) -> None:
        side = one_of(item.get("side", "outside"), "side", ("outside", "inside"))
        op.Side = side.capitalize()
        climb = one_of(item.get("direction", "climb"), "direction", ("climb", "conventional")) == "climb"
        op.Direction = "CW" if climb == (side == "outside") else "CCW"
        op.OffsetExtra = item.get("leave", 0.0)
        if item["targets"]:
            op.processHoles = op.processCircles = side == "inside"
            op.processPerimeter = side == "outside" or op.processPerimeter

    def _pocket(self, op, item, spec) -> None:
        op.ClearingPattern = _POCKET_PATTERNS[
            one_of(item.get("pattern", "offset"), "pattern", _POCKET_PATTERNS)
        ]
        op.CutMode = one_of(
            item.get("direction", "climb"), "direction", ("climb", "conventional")
        ).capitalize()
        op.StepOver = int(_share(item, 50))
        op.ExtraOffset = item.get("leave", 0.0)

    def _adaptive(self, op, item, spec) -> None:
        op.StepOverPercent = _share(item, 20)
        op.StockToLeave = item.get("leave", 0.0)
        op.Side = one_of(item.get("side", "inside"), "side", ("inside", "outside")).capitalize()

    def _drill(self, op, item, spec) -> None:
        if item.get("peck"):
            op.PeckEnabled = True
            _set(op, "PeckDepth", item["peck"])
        if item.get("dwell"):
            op.DwellEnabled, op.DwellTime = True, item["dwell"]
        if item.get("tip_through", True) and abs(op.FinalDepth.Value - self.bounds.ZMin) < 1e-4:
            op.ExtraOffset = _tip_option(op)

    def _tap(self, op, item, spec) -> None:
        if item.get("dwell"):
            op.DwellEnabled, op.DwellTime = True, item["dwell"]

    def _bore(self, op, item, spec) -> None:
        op.CutMode = one_of(
            item.get("direction", "climb"), "direction", ("climb", "conventional")
        ).capitalize()
        op.RadialStockToLeaveOuter = item.get("leave", 0.0)

    def _thread_mill(self, op, item, spec) -> None:
        for field in ("major_diameter", "pitch"):
            require_positive(item.get(field), f"{item['label']}.{field}")
        op.ThreadType = "CustomInternal"
        op.MajorDiameter = item["major_diameter"]
        op.MinorDiameter = item["major_diameter"] - 1.0825 * item["pitch"]
        op.Pitch = item["pitch"]
        op.Passes = item.get("passes", 1)
        op.ThreadOrientation = "LeftHand" if item.get("left_hand") else "RightHand"

    def _deburr(self, op, item, spec) -> None:
        op.Width = require_positive(item.get("width", 0.5), f"{item['label']}.width")
        op.ExtraDepth = item.get("tip_depth", 0.3)

    def _engrave(self, op, item, spec) -> None:
        depth = require_positive(item.get("depth", 0.2), f"{item['label']}.depth")
        self.doc.recompute()
        top = max(
            [s.Shape.BoundBox.ZMax for s in op.BaseShapes]
            + [m.Shape.getElement(sub).BoundBox.ZMax for m, subs in op.Base for sub in subs]
        )
        _set(op, "StartDepth", top)
        _set(op, "FinalDepth", top - depth)

    def _tabs(self, op, item: dict, spec):
        """Bridges of material that keep the part in the stock."""
        from Path.Dressup import Tags

        made = Tags.Create(op, f"{op.Label}_tabs")
        made.Width = item.get("tab_width", max(4.0, spec.diameter))
        made.Height = item.get("tab_height", min(2.0, self.bounds.ZLength / 3))
        made.Positions = _tab_positions(op, item["tabs"])
        made.Disabled = []
        label = op.Label
        op.Label = f"{label}_full"
        made.Label = label
        # FreeCAD leaves the profile in the program next to the copy with tabs; it would cut them off.
        group = [o for o in self.job.Operations.Group if o is not op]
        self.job.Operations.Group = group
        self.doc.recompute()
        self._verify(made, item, spec)
        return made

    def _verify(self, op, item: dict, spec) -> None:
        found = cam_check.moves(op.Path.Commands, spec)
        if op.isValid() and any(found.cut):
            return
        hints = {
            "pocket": "The tool may be wider than the pocket, or the face is not its flat floor.",
            "adaptive": "The tool may be wider than the pocket, or the face is not its flat floor.",
            "bore": "The holes must be wider than the tool.",
            "face": "The stock needs material above the part: stock={'top': 1}.",
        }
        raise ToolError(
            "CAM_EMPTY_PATH",
            f"{item['label']}: the {item['type']} with the {spec.label} cuts nothing.",
            hint=hints.get(item["type"], "Check the tool's size and the faces or edges."),
        )

    def _remember(self, side: str, origin: str) -> None:
        tools = [{"kind": t.kind, "number": t.number, "label": t.label, "values": t.values, "speed": t.speed, "feed": t.feed,
                  "plunge": t.plunge, "guessed": t.guessed} for t in self.tools]  # fmt: skip
        self.job.addProperty("App::PropertyString", "McpCam", "MCP", "How the job was set up")
        self.job.McpCam = json.dumps(
            {"tools": tools, "operations": self.record, "side": side, "origin": origin}
        )
        if gui():
            hide(self.job.Stock)


def _tip_option(op) -> str:
    """The choice that drills deeper by the length of the tip. Before 26.3 it was called "Drill Tip"."""
    choices = op.getEnumerationsOfProperty("ExtraOffset")
    return "Tool Tip" if "Tool Tip" in choices else "Drill Tip"


def _set(op, prop: str, value: float) -> None:
    """A fixed value: FreeCAD drives depths and step-downs by formulas that would win."""
    op.setExpression(prop, None)
    setattr(op, prop, value)


def _share(item: dict, default: float) -> float:
    value = float(item.get("step_over", default))
    if not 1 <= value <= 100:
        raise ToolError(
            "INVALID_PARAMETER", f"{item['label']}.step_over is 1 to 100 percent of the tool's diameter."
        )
    return value


def _dress(op, module: str) -> None:
    """The window's side of an operation, which its own command would add."""
    try:
        side = importlib.import_module(f"Path.Op.Gui.{module}")
        resources = side.Command.res
        op.ViewObject.Proxy = importlib.import_module("Path.Op.Gui.Base").ViewProvider(
            op.ViewObject, resources
        )
        op.ViewObject.Proxy.deleteOnReject = False
    except Exception:  # noqa: BLE001 - only the look in the tree depends on it
        op.ViewObject.Proxy = 0


def _tab_positions(op, count: int) -> list:
    """Evenly spread places along the lowest pass, away from its corners."""
    import math

    require_positive(count, "tabs")
    commands = [c for c in op.Path.Commands if c.Name in ("G1", "G2", "G3")]
    low = min(c.Parameters["Z"] for c in commands if "Z" in c.Parameters)
    lines, at = [], None
    for command in op.Path.Commands:
        p = command.Parameters
        to = (
            p.get("X", at[0] if at else 0.0),
            p.get("Y", at[1] if at else 0.0),
            p.get("Z", at[2] if at else 0.0),
        )
        if (
            at
            and command.Name == "G1"
            and abs(to[2] - low) < 1e-3
            and abs(at[2] - low) < 1e-3
            and math.dist(at, to) > 1
        ):
            lines.append((at, to))
        at = to
    if not lines:
        raise ToolError("INVALID_PARAMETER", "tabs need straight sides to sit on.")
    total = sum(math.dist(a, b) for a, b in lines)
    out = []
    for i in range(int(count)):
        wanted = total * (i + 0.5) / count
        for a, b in lines:
            length = math.dist(a, b)
            if wanted <= length:
                share = min(max(wanted / length, 0.15), 0.85)
                out.append(app().Vector(a[0] + (b[0] - a[0]) * share, a[1] + (b[1] - a[1]) * share, low))
                break
            wanted -= length
    return out


# ---------------------------------------------------------------------------
# finding and deleting jobs
# ---------------------------------------------------------------------------


def _jobs(doc) -> list:
    return [o for o in doc.Objects if getattr(o, "McpCam", "")]


def _find(doc, name: str):
    return next((o for o in _jobs(doc) if str(name) in (o.Label, o.Name)), None)


def _require(doc, name: str):
    found = _find(doc, name)
    if found is None:
        raise ToolError(
            "JOB_NOT_FOUND", f"There is no CAM job '{name}'.", details={"jobs": [o.Label for o in _jobs(doc)]},
            hint="Create it first with action='create'.",
        )  # fmt: skip
    return found


def members(job) -> list:
    """Everything that belongs to a job, itself left out."""
    out: list = []
    for group in (job.Operations, job.Tools, job.Model, getattr(job, "Workplanes", None)):
        if group is None:
            continue
        for obj in group.Group:
            out += [
                obj,
                getattr(obj, "Tool", None),
                getattr(obj, "Base", None) if is_type(obj, "Path::Feature") else None,
            ]
        out.append(group)
    out += [job.Stock, job.SetupSheet]
    for controller in job.Tools.Group:
        out += _tool_parts(controller)
    seen: dict[str, object] = {}
    for obj in out:
        if obj is not None and hasattr(obj, "Name") and obj.Name != job.Name:
            seen.setdefault(obj.Name, obj)
    return list(seen.values())


def _tool_parts(controller) -> list:
    """A controller's tool and the hidden body that gives it its shape."""
    tool = getattr(controller, "Tool", None)
    return [tool, *tool.OutListRecursive] if tool is not None else []


def _remove(doc, objects: list) -> None:
    for name in [o.Name for o in objects]:
        if doc.getObject(name) is not None:
            doc.removeObject(name)


def _delete(doc, job) -> str:
    label = job.Label
    _remove(doc, [job, *members(job)])
    return label


# ---------------------------------------------------------------------------
# answers
# ---------------------------------------------------------------------------


def _report(job, out: dict):
    """Fill ``out`` with what every operation does; returns the paths and the machined piece."""
    record = json.loads(job.McpCam)
    specs = [
        cam_tools.CutterSpec(
            t["kind"],
            t["number"],
            t["label"],
            t["values"],
            t["speed"],
            t["feed"],
            t["plunge"],
            guessed=t["guessed"],
        )
        for t in record["tools"]
    ]
    shapes = [m.Shape for m in job.Model.Group]
    piece = cam_check.Workpiece(job.Stock.Shape, shapes)
    paths, listed, removed, warnings, deepest = [], [], 0.0, [], 0.0
    for entry in record["operations"]:
        op, spec = job.Document.getObject(entry["operation"]), specs[entry["tool"]]
        if op is None:
            continue
        found = cam_check.moves(op.Path.Commands, spec)
        paths.append(found)
        volume, gouge = piece.remove(found, spec, into_part=entry["type"] in _INTO_PART)
        removed += volume
        listed.append(
            {"name": op.Label, "type": entry["type"], "tool": spec.number, **cam_check.summary(found)}
        )
        if gouge:
            deepest = max(deepest, gouge)
            warnings.append(f"'{op.Label}' cuts {gouge} mm into the part.")
    box = job.Stock.Shape.BoundBox
    out["zero"] = record["origin"]
    out["stock_mm"] = {
        "min": [round(v, 4) for v in (box.XMin, box.YMin, box.ZMin)],
        "max": [round(v, 4) for v in (box.XMax, box.YMax, box.ZMax)],
    }
    out["tools"] = [
        {
            "number": t.number,
            "tool": t.label,
            "speed": t.speed,
            "feed": t.feed,
            "plunge": t.plunge,
            **({"estimated": t.guessed} if t.guessed else {}),
        }
        for t in specs
    ]
    out["operations"] = listed
    out["minutes"] = round(sum(o["minutes"] for o in listed), 2)
    out["check"] = check = {"removed_mm3": round(removed, 1), **piece.compare(), "cut_into_part_mm": deepest}
    if check.get("rapid_through_material_mm"):
        warnings.append("A rapid move goes through material.")
    lowest = min(o["lowest_z"] for o in listed)
    if lowest < box.ZMin - 1e-3:
        warnings.append(f"The tools reach {box.ZMin - lowest:.3g} mm below the stock: put a board under it.")
    if warnings:
        out["warnings"] = warnings
    return paths, piece


def _export(job, post: str, output_path: str, inches: bool) -> dict:
    """Write the G-code file with one of FreeCAD's post processors."""
    from Path.Post.Processor import PostProcessorFactory

    known = _posts()
    name = str(post).strip().lower()
    if name not in known:
        raise ToolError(
            "INVALID_PARAMETER",
            f"There is no post processor '{post}'.",
            hint=f"Choose one of: {', '.join(sorted(known))}.",
        )
    path = user_path(output_path)
    if not path.suffix:
        path = path.with_suffix(".nc")
    path.parent.mkdir(parents=True, exist_ok=True)
    job.PostProcessorOutputFile = str(path)
    job.PostProcessorArgs = "--no-show-editor" + (" --inches" if inches else "")
    try:
        sections = PostProcessorFactory.get_post_processor(job, known[name]).export()
        text = "\n".join(str(code) for _part, code in sections or () if code)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - post processors are scripts of very different age
        raise ToolError(
            "POST_FAILED", f"FreeCAD's '{name}' post processor failed: {exc}",
            hint="The job itself is fine; try post='linuxcnc' or 'grbl'.",
        ) from None  # fmt: skip
    if not text.strip():
        raise ToolError(
            "POST_FAILED",
            f"The '{name}' post processor wrote nothing.",
            hint="Try post='linuxcnc' or 'grbl'.",
        )
    path.write_text(text, encoding="utf-8", newline="\n")
    lines = text.splitlines()
    out = {"path": str(path), "post": name, "lines": len(lines), "bytes": path.stat().st_size}
    notes = []
    code = [re.sub(r"\(.*?\)|;.*", "", ln).upper() for ln in lines]
    if not any(re.search(r"\bM0?(2|30)\b", ln) for ln in code[-15:]) and name not in ("marlin", "svg", "dxf"):
        notes.append("This post processor writes no program end (M2 or M30).")
    if any(re.search(r"\bM0?3\b", ln) for ln in code) and not any(
        re.search(r"\bM0?5\b|\bM30\b|\bM0?2\b", ln) for ln in code[-15:]
    ):
        notes.append("The spindle is not stopped at the end (M5).")
    if notes:
        out["notes"] = notes
    return out


def _posts() -> dict[str, str]:
    """Post processors by plain name. The long-proven ones that need no machine file win."""
    import os

    import Path

    found: dict[str, str] = {}
    for folder in Path.Preferences.searchPathsPost():
        for file in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            if file.endswith("_post.py") and file not in ("test_post.py",):
                stem = file[: -len("_post.py")]
                plain = stem.removesuffix("_legacy").lower()
                if stem.endswith("_legacy") or plain not in found:
                    found[plain] = stem
    return found
