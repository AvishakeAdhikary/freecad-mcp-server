"""The model and mesh of a finite element analysis: which shape is meshed, and by which mesher.

A part with one solid is meshed as it is. Several bodies, and assemblies, become one hidden
shape whose touching faces are shared, which bonds the bodies where they touch.

Gmsh is used where it runs. Some FreeCAD builds ship a Gmsh that cannot start (a missing
library), so it is tried once, and FreeCAD's built-in Netgen mesher steps in.
"""

from __future__ import annotations

import inspect
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from functools import lru_cache

from ..util.result import ToolError
from . import components, selection
from .session import app, mark_helper

#: The automatic element size aims below this many elements.
_AUTO_ELEMENTS = 60_000
#: A mesh beyond this needs more memory and time than a tool call should take.
_MAX_ELEMENTS = 1_500_000
_SOLID_TETRA = 0.1179  # volume of a regular tetrahedron with edge 1


@dataclass
class Solid:
    """One solid of the analysed shape and the object whose material it has."""

    sub: str
    source: object
    label: str


@dataclass
class Subject:
    """What is analysed: ``obj`` carries the meshed shape."""

    obj: object
    solids: list[Solid]
    whole: bool
    assembly: object = None
    warnings: list[str] = field(default_factory=list)


class Clock:
    """The time an analysis may still take."""

    def __init__(self, seconds: float):
        self.start, self.limit = time.monotonic(), seconds

    @property
    def left(self) -> float:
        return max(1.0, self.limit - self.spent)

    @property
    def spent(self) -> float:
        return time.monotonic() - self.start


def run_program(
    command: list[str], clock: Clock, what: str, folder: str | None = None, env: dict | None = None
):
    flags = {}
    if os.name == "nt":
        import ctypes

        flags["creationflags"] = subprocess.CREATE_NO_WINDOW
        # The program inherits this: one that cannot start fails instead of opening a dialog.
        ctypes.windll.kernel32.SetErrorMode(ctypes.windll.kernel32.GetErrorMode() | 0x0001 | 0x0002)
    try:
        return subprocess.run(
            command,
            cwd=folder,
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=clock.left,
            **flags,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(
            "ANALYSIS_TIMEOUT",
            f"{what} was still running after {clock.limit:.0f} s and was stopped.",
            hint="Use a larger mesh_size, or raise time_limit.",
        ) from None


# ---------------------------------------------------------------------------
# the shape
# ---------------------------------------------------------------------------


def subject(doc, name: str) -> Subject:
    assembly = components.root(doc)
    if assembly is not None and components.children(assembly):
        parts = []
        for component in components.children(assembly):
            if getattr(component, "SuppressedByMcp", False):
                continue
            for path, leaf in components.leaves(component):
                shape = components.local_shape(component, path, leaf)
                shape.Placement = component.Placement * shape.Placement
                parts += [(solid, components.linked(leaf), component.Label) for solid in shape.Solids]
        return _bonded(doc, name, parts, assembly)
    owners = list(selection.results(doc, sheets=False))
    parts = [(solid, o, o.Label) for o in owners for solid in o.Shape.Solids]
    if len(parts) == 1:
        return Subject(owners[0], [Solid("Solid1", owners[0], owners[0].Label)], True)
    return _bonded(doc, name, parts, None)


def _bonded(doc, name: str, parts: list, assembly) -> Subject:
    if not parts:
        raise ToolError(
            "NO_SOLID_BODY",
            "There is no solid to analyse.",
            hint="Surface bodies need a thickness first (thicken).",
        )
    first, *rest = [p[0] for p in parts]
    pieces = [[first]]
    fused = first
    if rest:
        fused, pieces = first.generalFuse(rest)
    obj = doc.addObject("Part::Feature", f"{name}_Shape")
    obj.Shape = fused
    mark_helper(obj)
    solids = []
    for number, solid in enumerate(obj.Shape.Solids, start=1):
        owner = next(
            (
                i
                for i, made in enumerate(pieces)
                if any(solid.isSame(s) or _same_solid(solid, s) for m in made for s in m.Solids)
            ),
            0,
        )
        solids.append(Solid(f"Solid{number}", parts[owner][1], parts[owner][2]))
    out = Subject(obj, solids, len(solids) == 1, assembly)
    groups = _groups(obj.Shape)
    if groups > 1:
        out.warnings.append(
            f"The bodies form {groups} groups that do not touch each other; each needs its own support."
        )
    if len(solids) > len(parts):
        out.warnings.append(
            "Some bodies overlap. The shared volume counts once, with the first body's material."
        )
    return out


def _same_solid(a, b) -> bool:
    return (
        abs(a.Volume - b.Volume) < 1e-6 * max(a.Volume, 1)
        and a.CenterOfMass.distanceToPoint(b.CenterOfMass) < 1e-6
    )


def _groups(shape) -> int:
    """How many separate lumps the solids make, counting shared faces as joints."""
    solids = shape.Solids
    parent = list(range(len(solids)))

    def top(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    owner: dict[int, int] = {}
    for i, solid in enumerate(solids):
        for face in solid.Faces:
            other = owner.setdefault(face.hashCode(), i)
            if other != i:
                parent[top(i)] = top(other)
    return len({top(i) for i in range(len(solids))})


def face_names(session, doc, model: Subject, wanted) -> list[str]:
    """``FaceN`` names on the analysed shape for face numbers, or component faces in an assembly."""
    if isinstance(wanted, (int, dict)) and not isinstance(wanted, bool):
        wanted = [wanted]
    if not isinstance(wanted, (list, tuple)) or not wanted:
        raise ToolError("INVALID_PARAMETER", "faces is a list of face numbers.")
    names: list[str] = []
    everything = None if model.assembly else selection.faces(doc)
    for item in wanted:
        if model.assembly:
            shape = _component_face(session, model.assembly, item)
        elif isinstance(item, dict):
            names += face_names(session, doc, model, _selected(session, item))
            continue
        else:
            entity = selection.by_index(everything, item, "face")
            if entity.obj is model.obj:
                names.append(entity.sub)
                continue
            shape = entity.shape
        found = _matching(model.obj.Shape, shape)
        if not found:
            raise ToolError(
                "ENTITY_NOT_FOUND", f"Face {item} is covered by another body, so nothing can act on it."
            )
        names += found
    return list(dict.fromkeys(names))


def _selected(session, spec: dict) -> list[int]:
    from .ops.analysis import selector_from
    from .resolve import resolve

    return resolve(session, selector_from(spec), {}, label="faces")


def _component_face(session, assembly, item):
    if not isinstance(item, dict):
        raise ToolError(
            "INVALID_PARAMETER",
            f"In an assembly a face names its component, not {item!r}.",
            hint='Example: {"component": "Shaft-1", "index": 3}.',
        )
    entity = components.pick(assembly, {**item, "kind": "face"}, session.config.precision)
    shape = entity.shape.copy()
    shape.Placement = entity.component.Placement * shape.Placement
    return shape


def _matching(whole, face) -> list[str]:
    out = []
    for number, candidate in enumerate(whole.Faces, start=1):
        if selection._same_surface(candidate, face, selection.interior_point(candidate)):
            out.append(f"Face{number}")
    return out


# ---------------------------------------------------------------------------
# the mesh
# ---------------------------------------------------------------------------


def automatic_size(shape) -> float:
    """Small enough for the walls, large enough to stay quick."""
    volume, area = shape.Volume, max(shape.Area, 1e-9)
    size = min(shape.BoundBox.DiagonalLength / 15, 1.5 * 2 * volume / area)
    smallest = (volume / (_SOLID_TETRA * _AUTO_ELEMENTS)) ** (1 / 3)
    return float(f"{max(size, smallest):.3g}")


@lru_cache(maxsize=4)
def gmsh_program(configured: str) -> str | None:
    """A Gmsh that really starts: the configured one, FreeCAD's own setting, or the bundled one."""
    preferred = (
        app().ParamGet("User parameter:BaseApp/Preferences/Mod/Fem/Gmsh").GetString("gmshBinaryPath", "")
    )
    beside = os.path.join(app().getHomePath(), "bin", "gmsh" + (".exe" if os.name == "nt" else ""))
    for path in dict.fromkeys((configured, preferred, beside, shutil.which("gmsh"))):
        if not path or not os.path.isfile(path):
            continue
        try:
            if run_program([path, "--version"], Clock(20), "Gmsh").returncode == 0:
                return path
        except (OSError, ToolError):
            continue
    return None


def build(
    session,
    doc,
    analysis,
    model: Subject,
    size: float,
    refine: list[tuple[list[str], float]],
    folder: str,
    clock: Clock,
):
    """The mesh object, and which mesher made it."""
    expected = model.obj.Shape.Volume / (_SOLID_TETRA * size**3)
    if expected > _MAX_ELEMENTS:
        raise ToolError(
            "MESH_TOO_FINE",
            f"mesh_size {size:g} mm would make about {expected:,.0f} elements.",
            hint=f"Use {automatic_size(model.obj.Shape):g} mm and refine only the faces that matter.",
        )
    import ObjectsFem

    mesh = ObjectsFem.makeMeshGmsh(doc, f"{analysis.Name}_Mesh")
    analysis.addObject(mesh)
    mesh.Shape = model.obj
    mesh.ElementOrder = "2nd"
    mesh.CharacteristicLengthMax = size
    mesh.WorkingDirectory = folder
    for number, (names, length) in enumerate(refine, start=1):
        region = ObjectsFem.makeMeshRegion(doc, mesh, length, f"{analysis.Name}_Refine{number}")
        region.References = [(model.obj, tuple(names))]
    program = gmsh_program(getattr(session.config, "gmsh_path", ""))
    if program:
        mesher = "gmsh"
        _with_gmsh(mesh, program, clock)
    else:
        mesher = "netgen"
        if refine:
            model.warnings.append(
                "refine was ignored: it needs Gmsh, which does not start here (see fem_mesher)."
            )
        _with_netgen(doc, mesh, model.obj, size)
    if not mesh.FemMesh.VolumeCount:
        raise ToolError(
            "MESH_FAILED",
            f"The mesher ({mesher}) could not fill the shape with elements.",
            hint="Try another mesh_size, and remove tiny faces and fillets that do not matter to the result.",
        )
    return mesh, mesher


def _input_file(tool) -> str:
    """What Gmsh reads. FreeCAD 26.3 renamed the attribute."""
    return tool.model_file if hasattr(tool, "model_file") else tool.temp_file_geo


def _keep_in(tool, folder: str) -> None:
    """Before 26.3 the files go where the user's FEM settings say, such as beside the document."""
    choose = tool.get_tmp_file_paths
    if "param_working_dir" in inspect.signature(choose).parameters:
        tool.get_tmp_file_paths = lambda: choose(folder)


def _with_gmsh(mesh, program: str, clock: Clock) -> None:
    from femmesh.gmshtools import GmshTools

    tool = GmshTools(mesh)
    tool.get_gmsh_command = lambda: setattr(tool, "gmsh_bin", program)
    _keep_in(tool, mesh.WorkingDirectory)
    tool.prepare()
    command = [program, "-v", "2", "-", _input_file(tool)]
    done = run_program(command, clock, "The mesher", mesh.WorkingDirectory)
    try:
        tool.update_properties()
    except Exception:  # noqa: BLE001 - no mesh file: what Gmsh said is the reason
        lines = [ln.strip() for ln in (done.stdout + done.stderr).splitlines() if "rror" in ln][:3]
        raise ToolError(
            "MESH_FAILED",
            f"Gmsh could not mesh the shape. {' '.join(lines)}".strip(),
            hint="Try another mesh_size, and remove tiny faces and fillets that do not matter to the result.",
        ) from None


def _with_netgen(doc, mesh, source, size: float) -> None:
    """Mesh in a passing object: it would mesh again on every later change of the model."""
    maker = doc.addObject("Fem::FemMeshShapeNetgenObject", "McpNetgen")
    try:
        maker.Shape = source
        maker.MaxSize = size
        maker.Fineness = "Moderate"
        maker.SecondOrder = True
        maker.recompute()
        mesh.FemMesh = maker.FemMesh
    finally:
        doc.removeObject(maker.Name)
