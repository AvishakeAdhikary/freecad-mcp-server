"""Finite element analysis: supports, loads, mesh, CalculiX, and the results as numbers and a picture.

One call sets the analysis up, solves it and reads it. Everything stays in the document as an
ordinary FEM workbench analysis, so it can be opened and changed there. Units: mm, N, MPa,
degrees Celsius.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile

from ...util.result import ToolError, one_of, require_positive
from .. import fem_mesh, fem_result, selection
from ..options import parse_options
from ..session import app, gui, hide, is_type, mark_helper, vector

#: analysis -> CalculiX analysis type.
ANALYSES = {"static": "static", "frequency": "frequency", "buckling": "buckling", "thermal": "thermomech"}
_VECTOR = "vector"
#: load -> (fields it takes, analyses it makes sense in). ``faces`` is checked separately.
LOADS: dict[str, dict[str, str]] = {
    "force": {"value": "number", "direction": _VECTOR},
    "pressure": {"value": "number"},
    "torque": {"value": "number", "axis": _VECTOR, "point": _VECTOR},
    "displacement": {"x": "length", "y": "length", "z": "length"},
    "gravity": {"value": "number", "direction": _VECTOR},
    "centrifugal": {"rpm": "number", "axis": _VECTOR, "point": _VECTOR},
    "temperature": {"value": "number"},
    "convection": {"value": "number", "ambient": "number"},
    "heat_flux": {"value": "number"},
}
#: What the numbers mean, for the documentation.
LOAD_UNITS = {
    "force": " (value in N; default direction: into the face)",
    "pressure": " (value in MPa, positive pushes)",
    "torque": " (value in N m; the faces turn as one rigid piece about axis, default a round face's own)",
    "displacement": " (0 holds a direction, a missing one stays free)",
    "gravity": " (value in g, default 1; direction default -z)",
    "centrifugal": "",
    "temperature": " (C)",
    "convection": " (value in W/m2K, ambient in C)",
    "heat_flux": " (W/m2)",
}
_EVERYWHERE = ("gravity", "centrifugal")
_THERMAL = ("temperature", "convection", "heat_flux")
_AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}
#: material field -> FreeCAD property and unit.
MATERIAL = {
    "youngs_modulus": ("YoungsModulus", "MPa"),
    "poisson_ratio": ("PoissonRatio", ""),
    "density": ("Density", "kg/m^3"),
    "yield_strength": ("YieldStrength", "MPa"),
    "thermal_conductivity": ("ThermalConductivity", "W/m/K"),
    "thermal_expansion": ("ThermalExpansionCoefficient", "1/K"),
    "specific_heat": ("SpecificHeat", "J/kg/K"),
}
_NEEDED = {
    "static": ("youngs_modulus", "poisson_ratio"),
    "frequency": ("youngs_modulus", "poisson_ratio", "density"),
    "buckling": ("youngs_modulus", "poisson_ratio"),
    "thermal": ("youngs_modulus", "poisson_ratio", "thermal_conductivity"),
}
_ZERO_CELSIUS = 273.15
_ROOM = 20.0
#: Movement beyond this many model sizes means the part was not held.
_ADRIFT = 5.0


def fem_analysis(
    session,
    action: str = "run",
    *,
    analysis: str = "static",
    fixed=None,
    loads=None,
    material=None,
    mesh_size: float | None = None,
    refine=None,
    modes: int = 6,
    report_faces=None,
    show: str | None = None,
    view="isometric",
    mode: int = 1,
    deformation_scale: float | None = None,
    output_path: str | None = None,
    width: int = 800,
    height: int = 600,
    name: str = "Analysis",
    time_limit: float = 240.0,
    unit: str | None = None,
    converter=None,
) -> dict:
    doc = session.require_doc("PART", "ASSEMBLY")
    action = one_of(action, "action", ("run", "results", "delete"))
    if action == "delete":
        return {"action": action, "deleted": _delete(doc, _require(doc, name))}
    if show is not None:
        show = one_of(show, "show", tuple(fem_result.FIELDS))
    if action == "run":
        job = _Job(session, doc, analysis, name, unit, converter, time_limit)
        group = job.run(fixed, loads, material, mesh_size, refine, modes)
    else:
        group = _require(doc, name)
    out = {"action": action, **_report(session, doc, group, report_faces)}
    if show or output_path:
        out |= _picture(group, show, view, mode, deformation_scale, output_path, width, height)
    return out


# ---------------------------------------------------------------------------
# setting up and solving
# ---------------------------------------------------------------------------


class _Job:
    def __init__(self, session, doc, analysis, name, unit, converter, time_limit):
        self.session, self.doc, self.unit, self.converter = session, doc, unit, converter
        self.kind = one_of(analysis, "analysis", tuple(ANALYSES))
        self.name = name
        self.clock = fem_mesh.Clock(require_positive(time_limit, "time_limit"))
        self.folder = tempfile.mkdtemp(prefix="freecad_mcp_fem_")
        self.group = None
        self.model = None
        self.supports: list[str] = []
        self.sets: dict[str, str] = {}
        self.loaded: list[str] = []
        self.held = self.weighs = False

    def run(self, fixed, loads, material, mesh_size, refine, modes):
        given = [self._checked_load(i, item) for i, item in enumerate(_items(loads, "loads"))]
        self._check(fixed, given)
        old = _find(self.doc, self.name)
        if old is not None:
            _delete(self.doc, old)
        import ObjectsFem

        self.make = ObjectsFem
        self.group = ObjectsFem.makeAnalysis(self.doc, _object_name(self.name))
        self.group.Label = self.name
        self.model = fem_mesh.subject(self.doc, self.group.Name)
        if self.model.obj.Name.startswith(self.group.Name):
            self.group.addObject(self.model.obj)
        try:
            yields = self._materials(material)
            if fixed:
                self._fix(fixed)
            for item in given:
                getattr(self, f"_{item['type']}")(item)
            self.doc.recompute()
            return self._solve(mesh_size, self._refinement(refine), modes, yields)
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)

    def _checked_load(self, number: int, item) -> dict:
        label = f"loads[{number}]"
        if not isinstance(item, dict):
            raise ToolError("INVALID_PARAMETER", f"{label} is an object such as {{'type': 'force', ...}}.")
        kind = one_of(item.get("type"), f"{label}.type", tuple(LOADS))
        allowed = LOADS[kind]
        plain = {k: v for k, v in item.items() if k not in ("type", "faces") and allowed.get(k) != _VECTOR}
        out = parse_options(
            plain, {k: v for k, v in allowed.items() if v != _VECTOR}, label, self.converter, self.unit
        )
        for key in ("direction", "axis", "point"):
            if key in allowed and item.get(key) is not None:
                out[key] = _vector(item[key], f"{label}.{key}")
        if "point" in out and self.converter:
            out["point"] = vector([self.converter.to_mm(v, self.unit) for v in out["point"]])
        if kind not in _EVERYWHERE and not item.get("faces"):
            raise ToolError("MISSING_PARAMETER", f"{label}: a {kind} needs faces.")
        main = "rpm" if kind == "centrifugal" else "value"
        if main in allowed and kind != "gravity" and main not in out:
            raise ToolError("MISSING_PARAMETER", f"{label}: a {kind} needs {main}.")
        return {"type": kind, "faces": item.get("faces"), "label": label, **out}

    def _check(self, fixed, loads: list[dict]) -> None:
        kinds = {item["type"] for item in loads}
        self.weighs = bool(kinds & set(_EVERYWHERE))
        self.held = bool(fixed) or "displacement" in kinds
        if self.kind == "thermal":
            if not kinds & set(_THERMAL):
                raise ToolError(
                    "MISSING_PARAMETER",
                    "A thermal analysis needs a temperature, convection or heat_flux load.",
                )
        elif kinds & set(_THERMAL):
            raise ToolError(
                "INVALID_PARAMETER", f"{', '.join(sorted(kinds & set(_THERMAL)))} needs analysis='thermal'."
            )
        if self.kind in ("static", "buckling"):
            if not self.held:
                raise ToolError(
                    "MISSING_PARAMETER",
                    "Nothing holds the part.",
                    hint="Give fixed faces, or a displacement load of 0 along an axis.",
                )
            if not loads:
                raise ToolError("MISSING_PARAMETER", f"A {self.kind} analysis needs at least one load.")

    # -- materials ---------------------------------------------------------------

    def _materials(self, wanted) -> list[float]:
        """One material object per different material; returns the yield strengths."""
        groups: dict[str, tuple[dict, list[str]]] = {}
        for solid in self.model.solids:
            values = _material_values(wanted, solid)
            missing = [n for n in _NEEDED[self.kind] if MATERIAL[n][0] not in values]
            if self.kind == "static" and "Density" not in values and self.weighs:
                missing.append("density")
            if missing:
                raise ToolError(
                    "MATERIAL_REQUIRED",
                    f"'{solid.label}' has no {', '.join(missing)}.",
                    hint="Give it a material with set_material, or pass material={'youngs_modulus': 210000, "
                    "'poisson_ratio': 0.3, 'density': 7850, 'yield_strength': 235} (MPa, kg/m3).",
                )
            key = json.dumps(values, sort_keys=True)
            groups.setdefault(key, (values, []))[1].append(solid.sub)
        for values, subs in groups.values():
            obj = self._add(self.make.makeMaterialSolid(self.doc, f"{self.group.Name}_Material"))
            obj.Material = values
            obj.Label = values["Name"]
            if len(groups) > 1:
                obj.References = [(self.model.obj, tuple(subs))]
        strengths = [
            app().Units.Quantity(v["YieldStrength"]).getValueAs("MPa")
            for v, _s in groups.values()
            if "YieldStrength" in v
        ]
        return [float(s) for s in strengths] if len(strengths) == len(groups) else []

    # -- supports and loads ------------------------------------------------------

    def _add(self, obj):
        self.group.addObject(obj)
        return obj

    def _names(self, faces) -> list[str]:
        return fem_mesh.face_names(self.session, self.doc, self.model, faces)

    def _on(self, obj, item: dict):
        names = self._names(item["faces"])
        self._add(obj).References = [(self.model.obj, tuple(names))]
        self.loaded += names
        return obj

    def _face(self, name: str):
        return self.model.obj.Shape.getElement(name)

    def _line(self, direction, point=None):
        """A hidden line: FreeCAD takes directions and axes from an edge only."""
        line = self._add(self.doc.addObject("Part::Line", f"{self.group.Name}_Direction"))
        start = point or app().Vector()
        end = start + app().Vector(direction).normalize() * max(
            1.0, self.model.obj.Shape.BoundBox.DiagonalLength / 10
        )
        line.X1, line.Y1, line.Z1 = start
        line.X2, line.Y2, line.Z2 = end
        mark_helper(line)
        line.recompute()
        return (line, ["Edge1"])

    def _axis(self, item: dict, names: list[str]):
        """Direction and a point of the axis: as given, else the axis of the first round face."""
        if "axis" in item:
            box = self.model.obj.Shape.BoundBox
            return item["axis"], item.get("point") or box.Center
        for name in names:
            surface = self._face(name).Surface
            if hasattr(surface, "Axis") and hasattr(surface, "Center"):
                return surface.Axis, surface.Center
        raise ToolError("MISSING_PARAMETER", f"{item['label']}: give axis, or a round face to take it from.")

    def _fix(self, faces) -> None:
        obj = self._add(self.make.makeConstraintFixed(self.doc, f"{self.group.Name}_Fixed"))
        names = self._names(faces)
        obj.References = [(self.model.obj, tuple(names))]
        self.supports += names
        self.sets[obj.Name.upper()] = "fixed"

    def _force(self, item: dict) -> None:
        obj = self._on(self.make.makeConstraintForce(self.doc, f"{self.group.Name}_Force"), item)
        direction = item.get("direction")
        if direction is None:
            face = self._face(obj.References[0][1][0])
            if face.Surface.TypeId != "Part::GeomPlane":
                raise ToolError(
                    "MISSING_PARAMETER", f"{item['label']}: a force on a curved face needs a direction."
                )
            direction = -selection.normal_at(face, selection.interior_point(face))
        value = item["value"]
        obj.Direction = self._line(direction if value >= 0 else -direction)
        obj.Force = f"{abs(value)} N"

    def _pressure(self, item: dict) -> None:
        obj = self._on(self.make.makeConstraintPressure(self.doc, f"{self.group.Name}_Pressure"), item)
        obj.Pressure = f"{abs(item['value'])} MPa"
        obj.Reversed = item["value"] < 0

    def _torque(self, item: dict) -> None:
        obj = self._on(self.make.makeConstraintRigidBody(self.doc, f"{self.group.Name}_Torque"), item)
        axis, point = self._axis(item, obj.References[0][1])
        obj.ReferenceNode = point
        moment = app().Vector(axis).normalize() * item["value"]
        for letter, value in zip("XYZ", moment, strict=True):
            setattr(obj, f"RotationalMode{letter}", "Load")
            setattr(obj, f"Moment{letter}", f"{value} N*m")

    def _displacement(self, item: dict) -> None:
        if not any(k in item for k in "xyz"):
            raise ToolError(
                "MISSING_PARAMETER",
                f"{item['label']}: a displacement needs x, y or z (0 holds that direction).",
            )
        obj = self._on(
            self.make.makeConstraintDisplacement(self.doc, f"{self.group.Name}_Displacement"), item
        )
        for letter in "xyz":
            if letter in item:
                setattr(obj, f"{letter}Free", False)
                setattr(obj, f"{letter}Displacement", item[letter])
        self.supports += obj.References[0][1]
        self.sets[obj.Name.upper()] = item["label"]

    def _gravity(self, item: dict) -> None:
        obj = self._add(self.make.makeConstraintSelfWeight(self.doc, f"{self.group.Name}_Gravity"))
        obj.GravityDirection = app().Vector(item.get("direction") or (0, 0, -1)).normalize()
        obj.GravityAcceleration = f"{9.80665 * item.get('value', 1.0)} m/s^2"

    def _centrifugal(self, item: dict) -> None:
        names = self._names(item["faces"]) if item["faces"] else []
        axis, point = self._axis(item, names)
        obj = self._add(self.make.makeConstraintCentrif(self.doc, f"{self.group.Name}_Rotation"))
        obj.RotationAxis = [self._line(axis, point)]
        obj.RotationFrequency = f"{item['rpm'] / 60.0} 1/s"

    def _temperature(self, item: dict) -> None:
        obj = self._on(self.make.makeConstraintTemperature(self.doc, f"{self.group.Name}_Temperature"), item)
        obj.ConstraintType = "Temperature"
        obj.Temperature = item["value"] + _ZERO_CELSIUS

    def _convection(self, item: dict) -> None:
        obj = self._on(self.make.makeConstraintHeatflux(self.doc, f"{self.group.Name}_Convection"), item)
        obj.ConstraintType = "Convection"
        obj.AmbientTemp = item.get("ambient", _ROOM) + _ZERO_CELSIUS
        obj.FilmCoef = f"{item['value']} W/m^2/K"

    def _heat_flux(self, item: dict) -> None:
        obj = self._on(self.make.makeConstraintHeatflux(self.doc, f"{self.group.Name}_HeatFlux"), item)
        obj.ConstraintType = "Flux"
        obj.DistributedHeatFlux = f"{item['value']} W/m^2"

    # -- mesh and solver ---------------------------------------------------------

    def _refinement(self, refine) -> list[tuple[list[str], float]]:
        out = []
        for i, item in enumerate(_items(refine, "refine")):
            if not isinstance(item, dict) or set(item) - {"faces", "size"} or not item.get("faces"):
                raise ToolError("INVALID_PARAMETER", f"refine[{i}] is an object with faces and size.")
            size = require_positive(item.get("size"), f"refine[{i}].size")
            out.append(
                (
                    self._names(item["faces"]),
                    self.converter.to_mm(size, self.unit) if self.converter else size,
                )
            )
        return out

    def _solve(self, mesh_size, refine, modes, yields):
        size = self.converter.to_mm(mesh_size, self.unit) if mesh_size and self.converter else mesh_size
        size = (
            require_positive(size, "mesh_size")
            if size is not None
            else fem_mesh.automatic_size(self.model.obj.Shape)
        )
        mesh, mesher = fem_mesh.build(
            self.session, self.doc, self.group, self.model, size, refine, self.folder, self.clock
        )
        if self.kind == "thermal":
            start = self._add(
                self.make.makeConstraintInitialTemperature(self.doc, f"{self.group.Name}_Start")
            )
            start.InitialTemperature = _ROOM + _ZERO_CELSIUS
        solver = self._add(self.make.makeSolverCalculiX(self.doc, f"{self.group.Name}_Solver"))
        solver.AnalysisType = ANALYSES[self.kind]
        solver.WorkingDirectory = self.folder
        if self.kind == "frequency":
            # A body nothing holds first shows its six rigid motions.
            solver.EigenmodesCount = int(modes) + (0 if self.held else 6)
        elif self.kind == "buckling":
            solver.BucklingFactors = int(modes)
        elif self.kind == "thermal" and not self.held:
            solver.ThermoMechType = "pure heat transfer"
        self._calculate(solver)
        mesh.WorkingDirectory = solver.WorkingDirectory = ""
        record = {
            "analysis": self.kind,
            "mesh": {
                "nodes": mesh.FemMesh.NodeCount,
                "elements": mesh.FemMesh.VolumeCount,
                "size": size,
                "mesher": mesher,
            },
            "yield": min(yields) if yields else None,
            "supports": self.supports,
            "sets": self.sets,
            "loaded": self.loaded,
            "subject": self.model.obj.Name,
            "warnings": self.model.warnings,
            "seconds": round(self.clock.spent, 1),
        }
        self.group.addProperty("App::PropertyString", "McpFem", "MCP", "What was analysed")
        self.group.McpFem = json.dumps(record)
        if gui():
            for obj in self.group.Group:
                hide(obj)
        return self.group

    def _calculate(self, solver) -> None:
        from femsolver import settings
        from femsolver.calculix.calculixtools import CalculiXTools

        program = settings.get_binary("Calculix", silent=True)
        if not program:
            raise ToolError(
                "SOLVER_NOT_FOUND",
                "CalculiX (ccx) was not found.",
                hint="Set its path in FreeCAD's FEM preferences.",
            )
        tool = CalculiXTools(solver)
        tool.prepare()
        env = {**os.environ, "OMP_NUM_THREADS": str(max(1, min(8, (os.cpu_count() or 2) // 2)))}
        done = fem_mesh.run_program(
            [program, "-i", tool.input_deck], self.clock, "The solver", self.folder, env
        )
        log = done.stdout + done.stderr
        try:
            tool.update_properties()
            pipeline = _pipeline(self.group)
            empty = pipeline is None or not fem_result.blocks(pipeline)
        except Exception:  # noqa: BLE001 - no result file: the solver's own words say why
            empty = True
        if done.returncode or empty:
            raise ToolError(
                "ANALYSIS_FAILED",
                f"CalculiX stopped without a result. {_reason(log)}".strip(),
                hint="Check that every body is held and connected, then try another mesh_size.",
                details={"log": log.strip()[-600:]},
            )


def _reason(log: str) -> str:
    lines = [ln.strip() for ln in log.splitlines()]
    found = [" ".join(lines[i : i + 2]) for i, ln in enumerate(lines) if ln.startswith("*ERROR")]
    return " ".join(found[:2])


# ---------------------------------------------------------------------------
# reading inputs
# ---------------------------------------------------------------------------


def _items(value, name: str) -> list:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ToolError("INVALID_PARAMETER", f"{name} is a list of objects.")
    return list(value)


def _vector(value, label: str):
    """``[x, y, z]``, or an axis name such as ``"-z"``."""
    if isinstance(value, str):
        text = value.strip().lower()
        letter = text.lstrip("+-")
        if letter in _AXES and len(text) - len(letter) <= 1:
            return vector(_AXES[letter]) * (-1 if text.startswith("-") else 1)
    elif isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            found = vector(value)
        except (TypeError, ValueError):
            found = None
        if found is not None and (found.Length > 0 or label.endswith("point")):
            return found
    raise ToolError("INVALID_PARAMETER", f"{label} is [x, y, z] or an axis such as '-z', not {value!r}.")


def _material_values(wanted, solid) -> dict:
    """FreeCAD's material map: the body's own material, a named one, or the numbers given."""
    if isinstance(wanted, dict):
        unknown = sorted(set(wanted) - set(MATERIAL))
        if unknown:
            raise ToolError(
                "INVALID_PARAMETER",
                f"material has no {', '.join(unknown)}.",
                hint=f"It takes {', '.join(MATERIAL)}.",
            )
        numbers = {k: require_positive(v, f"material.{k}") for k, v in wanted.items()}
        return {
            "Name": "Custom",
            **{MATERIAL[k][0]: f"{v:.9g} {MATERIAL[k][1]}".strip() for k, v in numbers.items()},
        }
    if wanted:
        from . import features

        found = features.find_material(str(wanted))
    else:
        found = getattr(solid.source, "ShapeMaterial", None)
    if found is None:
        return {"Name": "None"}
    out = {"Name": found.Name}
    for prop, unit in MATERIAL.values():
        try:
            if not found.hasPhysicalProperty(prop):
                continue
            value = found.getPhysicalValue(prop)
            number = (
                float(value.getValueAs(unit)) if hasattr(value, "getValueAs") and unit else float(value or 0)
            )
        except Exception:  # noqa: BLE001 - listed but empty on the card
            continue
        if number > 0 and math.isfinite(number):
            out[prop] = f"{number:.9g} {unit}".strip()
    return out


def _object_name(name: str) -> str:
    clean = "".join(c if c.isascii() and c.isalnum() else "_" for c in str(name)) or "Analysis"
    return clean if clean[0].isalpha() else f"A_{clean}"


def _find(doc, name: str):
    groups = [o for o in doc.Objects if is_type(o, "Fem::FemAnalysis") and getattr(o, "McpFem", "")]
    return next((o for o in groups if name in (o.Label, o.Name)), None)


def _require(doc, name: str):
    found = _find(doc, name)
    if found is None:
        known = [o.Label for o in doc.Objects if is_type(o, "Fem::FemAnalysis") and getattr(o, "McpFem", "")]
        raise ToolError(
            "ANALYSIS_NOT_FOUND",
            f"There is no finished analysis '{name}'.",
            hint="Run it first with action='run'.",
            details={"analyses": known},
        )
    return found


def _delete(doc, group) -> str:
    label = group.Label
    for _round in range(3):  # a group empties from the outside in
        for obj in list(group.Group):
            for inner in [*getattr(obj, "MeshRefinementList", []), obj]:
                if doc.getObject(inner.Name) is not None:
                    doc.removeObject(inner.Name)
    doc.removeObject(group.Name)
    return label


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


def _pipeline(group):
    return next((o for o in reversed(group.Group) if is_type(o, "Fem::FemPostPipeline")), None)


def _report(session, doc, group, report_faces) -> dict:
    record = json.loads(group.McpFem)
    text = next((o.Text for o in group.Group if is_type(o, "App::TextDocument")), "")
    out = {
        "name": group.Label,
        "analysis": record["analysis"],
        "mesh": record["mesh"],
        "seconds": record["seconds"],
    }
    warnings = list(record["warnings"])
    kind = record["analysis"]
    if kind == "frequency":
        found = fem_result.frequencies(text)
        out["frequencies_hz"] = found[_rigid(found) :]
        if not record["supports"]:
            warnings.append(
                "Nothing is held: these are the frequencies of the free body, without its rigid motions."
            )
        return _with(out, warnings)
    steps = fem_result.blocks(_pipeline(group))
    block = steps[0] if kind == "buckling" else steps[-1]
    if kind == "buckling":
        out["buckling_factors"] = factors = fem_result.buckling_factors(text)
        if factors and 0 < min(factors, key=abs) < 1:
            warnings.append("The part buckles under this load (factor below 1).")
    mesh = next(o for o in group.Group if is_type(o, "Fem::FemMeshObject"))
    subject = doc.getObject(record["subject"])
    _stress(out, warnings, record, block, mesh, subject)
    heat = block.scalar("Temperature") if kind == "thermal" else None
    if heat is not None:
        out["temperature_c"] = {"min": fem_result.rounded(heat.min()), **fem_result.peak(heat, block.points)}
    if forces := fem_result.reactions(text, record["sets"]):
        out["reaction_n"] = forces if len(forces) > 1 else next(iter(forces.values()))
    if report_faces:
        out["faces"] = _faces(session, doc, group, record, block, mesh, subject, report_faces)
    return _with(out, warnings)


def _rigid(frequencies: list[float]) -> int:
    """How many of the first modes are the body moving as a whole."""
    return sum(1 for f in frequencies if f < 1e-3 * frequencies[-1] and f < 1.0)


def _with(out: dict, warnings: list[str]) -> dict:
    return {**out, "warnings": warnings} if warnings else out


def _stress(out: dict, warnings: list, record: dict, block, mesh, subject) -> None:
    moved, stress = block.scalar("Displacement"), block.scalar("von Mises Stress")
    if moved is None or stress is None:
        return
    size = subject.Shape.BoundBox.DiagonalLength
    if not moved.max() < _ADRIFT * size:
        raise ToolError(
            "ANALYSIS_FAILED",
            "The part is not held: it moved many times its own size.",
            hint="Fix a face of every separate body, or stop the free direction with a displacement load of 0.",
        )
    out["max_displacement_mm"] = fem_result.peak(moved, block.points)
    out["max_von_mises_mpa"] = top = fem_result.peak(stress, block.points)
    limit = record["yield"]
    held = fem_result.nodes_on(mesh, subject, record["supports"], block.points) if record["supports"] else []
    away = fem_result.far_from(block.points, held, 2 * record["mesh"]["size"]) if len(held) else []
    if len(away) and stress[away].max() < 0.9 * top["max"]:
        # A rigid support makes a stress peak that grows with every finer mesh.
        out["max_von_mises_away_from_supports_mpa"] = fem_result.peak(stress, block.points, away)
    if limit:
        out["yield_strength_mpa"] = fem_result.rounded(limit)
        out["safety_factor"] = fem_result.rounded(limit / top["max"], 4) if top["max"] > 0 else None
        if top["max"] > limit:
            warnings.append(
                "The stress passes the yield strength, where this linear analysis no longer holds."
            )
    if moved.max() > 0.1 * size:
        warnings.append("The part bends far; a linear analysis is only exact for small movements.")


def _faces(session, doc, group, record, block, mesh, subject, wanted) -> list[dict]:
    from .. import components

    root = components.root(doc)
    assembly = root if root is not None and components.children(root) else None
    model = fem_mesh.Subject(subject, [], True, assembly)
    out = []
    for item in wanted if isinstance(wanted, (list, tuple)) else [wanted]:
        rows = fem_result.nodes_on(
            mesh, subject, fem_mesh.face_names(session, doc, model, item), block.points
        )
        entry: dict = {"face": item}
        for label, name in (
            ("displacement_mm", "Displacement"),
            ("von_mises_mpa", "von Mises Stress"),
            ("temperature_c", "Temperature"),
        ):
            values = (
                block.scalar(name) if label != "temperature_c" or record["analysis"] == "thermal" else None
            )
            if values is not None and len(rows):
                entry[label] = {
                    "max": fem_result.rounded(values[rows].max()),
                    "mean": fem_result.rounded(values[rows].mean()),
                }
        out.append(entry)
    return out


def _picture(group, show, view, mode, scale, output_path, width, height) -> dict:
    from . import rendering

    record = json.loads(group.McpFem)
    steps = fem_result.blocks(_pipeline(group))
    shapes = steps[1:] if record["analysis"] == "buckling" and len(steps) > 1 else steps
    modal = record["analysis"] in ("frequency", "buckling")
    if record["analysis"] == "frequency":
        text = next((o.Text for o in group.Group if is_type(o, "App::TextDocument")), "")
        shapes = steps[_rigid(fem_result.frequencies(text)) :]
    if modal and not 1 <= mode <= len(shapes):
        raise ToolError("INVALID_PARAMETER", f"mode runs from 1 to {len(shapes)}.")
    block = shapes[mode - 1] if modal else steps[-1]
    show = show or ("displacement" if modal else "von_mises")
    if block.scalar(fem_result.FIELDS[show][0]) is None:
        raise ToolError("INVALID_PARAMETER", f"A {record['analysis']} analysis has no {show} result.")
    size = rendering._size(width, height)
    pixels, legend = fem_result.paint(block, show, view, *size, scale, modal)
    if modal:  # the size of a mode shape means nothing, only its form
        legend = {"field": "mode shape", "mode": mode, "deformation_scale": legend["deformation_scale"]}
    return rendering._deliver(pixels, output_path, {"picture": legend})
